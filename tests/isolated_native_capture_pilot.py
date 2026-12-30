"""Actual public-document, capture-only qualification against an ephemeral database.

Run only with the dedicated CI service/config in isolated-native-capture-pilot.yml.
No source deletion, provider clients, materialization, embeddings or durable-storage
claims. A controlled exception after a real checkpoint tests resume; a second
whole-inventory run verifies persisted evidence and that database rows do not change.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SOURCES = [
    ("balaton", "https://cdn.clinicaltrials.gov/large-docs/05/NCT04740905/Prot_000.pdf",
     "3f05089d21bbb632d07c43f24b42182132b3feec555748d2d2738959d9ba933d", 145),
    ("cioms", "https://cioms.ch/wp-content/uploads/2017/05/cioms-form1.pdf",
     "e6f6bad7ad09225e30d8b0e4dec1f033732260db0464439ff94d0e17e8a805dc", 1),
    ("medwatch_archive_2015", "https://www.reginfo.gov/public/do/DownloadDocument?objectID=56071801",
     "a1b6cb25b605d02a94110286dacf935ed3124130a701a9e1f4ddbb2d97073c39", 3),
    ("glass_charts", "https://www.spectrex.com/html_files2/pdf/ChemicalDurabilityOfGlassUsedInThePharmaceuticalIndustry1.pdf",
     "ca92d3cb964907857698c27735ccdfd38d802304ba750550e7c343116b23d906", 10),
]
EXPECTED_PAGES = sum(row[3] for row in SOURCES)
MAX_ORIGINAL_BYTES = 100 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":"), default=lambda obj: obj.isoformat())


def digest(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def write_json(path, value):
    path.write_text(canonical(value) + "\n", encoding="utf-8")


def write_jsonl(path, records):
    with path.open("w", encoding="utf-8") as output:
        for record in records:
            output.write(canonical(record) + "\n")


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def acquire_sources(directory):
    import fitz
    import requests
    rows = []
    for name, url, sha, pages in SOURCES:
        path = directory / (name + ".pdf")
        # No deadline is invented: these are disposable qualification inputs, not a
        # production retention inventory. Pin bytes and page count before capture.
        with requests.get(url, stream=True, timeout=(30, 90),
                          headers={"User-Agent": "Mozilla/5.0 (compatible; public-document-capture-qualification)"}) as response:
            response.raise_for_status()
            total = 0
            with path.open("xb") as output:
                for block in response.iter_content(chunk_size=1024 * 1024):
                    total += len(block)
                    require(total <= MAX_ORIGINAL_BYTES, f"{name}: source exceeds pilot bound")
                    output.write(block)
        require(file_sha(path) == sha, f"{name}: pinned source hash mismatch")
        with fitz.open(path) as pdf:
            require(not pdf.is_encrypted and pdf.page_count == pages,
                    f"{name}: source page count/encryption mismatch")
        rows.append({"name": name, "url": url, "sha256": sha, "pages": pages,
                     "bytes": total, "path": str(path),
                     "doc_id": hashlib.sha256(str(path).encode()).hexdigest()})
        logging.info("Pinned source verified: %s, %s bytes, %s pages", name, total, pages)
    return rows


def verify_isolated_connection():
    # Refuse before a database connection if run outside the designated service.
    require(os.environ.get("CAPTURE_PILOT_TEST_DB") == "1",
            "Explicit disposable capture-pilot database required")
    from config import POSTGRES
    require((POSTGRES["host"], POSTGRES["port"], POSTGRES["database"], POSTGRES["user"],
             POSTGRES["schema"]) == ("localhost", 5432, "capture_pilot", "postgres", "pilot_ci"),
            "Refusing any database except the dedicated loopback pilot service")
    from db import get_conn
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT current_database(), current_user, inet_server_addr()::text")
            database, user, address = cur.fetchone()
            address = (address or "").split("/", 1)[0]
            require(database == "capture_pilot" and user == "postgres" and
                    address in ("127.0.0.1", "::1",
                                # GitHub service exposes a mapped port to localhost.
                                # Its server address can be the Docker bridge IP.
                                os.environ.get("CAPTURE_PILOT_SERVICE_ADDRESS")),
                    "Unexpected resolved database identity")
    finally:
        conn.close()


def query(statement, parameters=()):
    from db import get_conn
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(statement, parameters)
            names = [column.name for column in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()]
    finally:
        conn.close()


def profile_for(temp, schema, evidence):
    import fitz
    from processing_profile import load_profile
    from visual_evidence import load_visual_profile
    profile = load_profile(str(ROOT / "profiles/regulatory_strict_prose.example.yml"))
    profile.pop("_fingerprint")
    settings = load_visual_profile(ROOT / "profiles/visual_evidence_native.example.json")
    require(settings["selection_mode"] == "all_pages" and settings["dpi"] == 300 and
            settings["workers"] == 1 and all(settings[k] for k in
            ("capture_rasters", "capture_vectors", "capture_figures")),
            "Pilot requires full-page and object evidence, not selective capture")
    profile["extraction"].update(
        schema=schema, table="pages", page_batch_size=16, capture_form_widgets=True,
        ocr_enabled=False, chart_descriptions_enabled=False, table_summaries_enabled=False,
        visual_processing="preserve_defer", worker_backend="processes",
        profile_stage_timings=True,
        retained_evidence={"root": str(evidence), "policy_id": "public-capture-pilot-ci-only",
                           "renderer": str(fitz.VersionBind), "visual_settings": settings,
                           "authorized_page_derivatives": True},
    )
    profile["extracted_content"].update(schema=schema, table="pages")
    profile["output"].update(schema=schema, table="unused_chunks")
    profile["embedding"]["enabled"] = False
    path = temp / "isolation-profile.json"
    write_json(path, profile)
    return load_profile(str(path)), settings


def assert_tables(schema):
    rows = query("SELECT tablename FROM pg_catalog.pg_tables WHERE schemaname=%s ORDER BY tablename",
                 (schema,))
    require([row["tablename"] for row in rows] == ["pages", "pages_docs", "pages_errors", "pages_work"],
            "Unexpected tables: capture-only pilot must not create chunk or provider tables")


def db_snapshot(n):
    cols = """doc_id,page_number,page_end,page_width,page_height,page_rotation,chunk_text,
              elements,section_title,file_path,file_name,content_sha256,source_hash,extraction_hash"""
    return {
        "pages": query(f"SELECT {cols} FROM {n['published']} ORDER BY doc_id,page_number"),
        "docs": query(f"SELECT * FROM {n['docs']} ORDER BY doc_id"),
        "work": query(f"SELECT {cols} FROM {n['work']} ORDER BY doc_id,page_number"),
        "errors": query(f"SELECT * FROM {n['errors']} ORDER BY event_id"),
    }


class ControlledInterruption(RuntimeError):
    """Raised only by the harness after a successful real database COMMIT."""


def interrupted_checkpoint(profile, n, source, evidence):
    import page_stage
    from visual_evidence import capture_identity, _capture_id
    single = copy.deepcopy(profile)
    single["extraction"]["page_batch_size"] = 1
    require(page_stage.extraction_fingerprint(single) == page_stage.extraction_fingerprint(profile),
            "Runtime batching unexpectedly changes native identity")
    persist = page_stage._persist_window

    def commit_then_interrupt(rows, errors, *args):
        require(len(rows) == 1 and not errors and rows[0][3] == 1,
                "Expected first physical page to be valid before controlled interruption")
        persist(rows, errors, *args)
        raise ControlledInterruption("controlled interruption after committed page 1")

    start = time.monotonic()
    try:
        with patch.object(page_stage, "_persist_window", commit_then_interrupt):
            page_stage.stage_one(source["path"], single, n,
                                 expected_source_sha256=source["sha256"])
    except ControlledInterruption:
        pass
    else:
        raise RuntimeError("Controlled checkpoint interruption did not occur")
    snap = db_snapshot(n)
    require(not snap["pages"] and not snap["docs"] and not snap["errors"] and len(snap["work"]) == 1,
            "Interrupted extraction must have one work checkpoint, no completed publication")
    work = snap["work"][0]
    require(work["doc_id"] == source["doc_id"] and work["source_hash"] == source["sha256"]
            and work["page_number"] == 1,
            "Checkpoint identity mismatch")
    ev = profile["extraction"]["retained_evidence"]
    cid = _capture_id(capture_identity(source["sha256"], ev["visual_settings"],
                                       ev["policy_id"], ev["renderer"]))
    folder = evidence / cid[:2] / cid
    manifests = sorted(folder.glob("[0-9][0-9][0-9][0-9][0-9][0-9].json"))
    # Page iterator may have captured the next page before yielding a window.
    require(1 <= len(manifests) < source["pages"] and manifests[0].stem == "000001",
            "Expected committed page and a bounded evidence prefix")
    partial = {str(p.relative_to(evidence)): file_sha(p) for p in manifests}
    return {"doc_id": source["doc_id"], "source_sha256": source["sha256"],
            "capture_id": cid, "committed_work_pages": 1, "published_pages": 0,
            "evidence_prefix_pages": len(manifests), "manifests": partial,
            "work_row_sha256": digest(work), "work_content_sha256": work["content_sha256"],
            "elapsed_seconds": round(time.monotonic() - start, 3)}, work


def checked_receipts(records, sources, phase, interruption):
    expected = {s["sha256"]: s for s in sources}
    require(len(records) == len(expected), f"{phase}: wrong receipt count")
    seen = set()
    for row in records:
        sha = row.get("source_sha256")
        require(sha in expected and sha not in seen, f"{phase}: missing/duplicate/unpinned source receipt")
        seen.add(sha)
        source = expected[sha]
        pages = source["pages"]
        require(row["doc_id"] == source["doc_id"] and row["status"] == "LOCAL_CAPTURE_VERIFIED"
                and row["native_status"] == ("SKIPPED" if phase == "replay" else "SUCCESS")
                and row["pages"] == row["verified_pages"] == pages
                and row["local_content_verified"] is True and row["purge_safe"] is False
                and row["durable_storage_verified"] is False
                and row["native_reconciliation_required"] is False,
                f"{phase}: capture receipt failed verification for {source['name']}: {row}")
        skipped = pages if phase == "replay" else (
            interruption["evidence_prefix_pages"] if sha == interruption["source_sha256"] else 0)
        require(row["rendered_pages"] == pages - skipped and row["skipped_verified_pages"] == skipped,
                f"{phase}: page evidence render/reuse counts do not reconcile for {source['name']}")
        if phase != "replay":
            reused = int(sha == interruption["source_sha256"])
            require(row["new_pages"] == pages - reused and row["reused_pages"] == reused
                    and row.get("failed_pages", 0) == 0,
                    f"{phase}: native checkpoint reuse did not reconcile")
        require(re.fullmatch(r"[0-9a-f]{64}", row["capture_id"]) and row["evidence_image_bytes"] > 0,
                f"{phase}: missing evidence identity/bytes")
    return {row["source_sha256"]: row for row in records}


def verify_snapshot(snapshot, sources, profile, work):
    import page_stage
    require(len(snapshot["docs"]) == len(sources) and len(snapshot["pages"]) == EXPECTED_PAGES
            and not snapshot["errors"] and not snapshot["work"],
            "Expected complete native cohort with no remaining work or errors")
    fingerprint = page_stage.extraction_fingerprint(profile)
    summaries = []
    for source in sources:
        rows = [p for p in snapshot["pages"] if p["doc_id"] == source["doc_id"]]
        docs = [d for d in snapshot["docs"] if d["doc_id"] == source["doc_id"]]
        require(len(docs) == 1 and docs[0]["page_count"] == source["pages"]
                and docs[0]["source_hash"] == source["sha256"] and docs[0]["extraction_hash"] == fingerprint,
                f"{source['name']}: completion record mismatch")
        require([row["page_number"] for row in rows] == list(range(1, source["pages"] + 1)),
                f"{source['name']}: physical page sequence mismatch")
        counts = Counter()
        for row in rows:
            require(row["source_hash"] == source["sha256"] and row["extraction_hash"] == fingerprint
                    and row["page_number"] == row["page_end"] and row["page_width"] > 0
                    and row["page_height"] > 0 and re.fullmatch(r"[0-9a-f]{64}", row["content_sha256"])
                    and isinstance(row["elements"], list), "Invalid native physical page row")
            for element in row["elements"]:
                require("vector_preview" not in element, "Retained evidence mode must not store DB vector previews")
                counts[element["type"]] += 1
                counts["structured_tables"] += int(bool(element.get("source_table")))
                counts["deferred_regions"] += int(bool(element.get("unresolved_region")))
                counts["form_widgets"] += int(element.get("semantic_role") == "form_widget")
            if row["doc_id"] == work["doc_id"] and row["page_number"] == work["page_number"]:
                require(digest(row) == digest(work), "Interrupted native page content changed on resume")
        summaries.append({"name": source["name"], "doc_id": source["doc_id"],
                          "pages": len(rows), "native_elements": dict(counts),
                          "page_rows_sha256": digest(rows)})
    return summaries


def verify_evidence(evidence, settings, sources, receipts):
    from visual_evidence import verify, _paths
    results = []
    for source in sources:
        receipt = receipts[source["sha256"]]
        cid = receipt["capture_id"]
        checked = verify(evidence, cid, 1, source["pages"], settings=settings)
        require(checked["verified_pages"] == checked["verified_image_pages"] == source["pages"]
                and checked["image_bytes"] == receipt["evidence_image_bytes"]
                and checked["local_content_verified"] is True
                and not checked["native_reconciliation_required"], "Independent evidence verification mismatch")
        for number in range(1, source["pages"] + 1):
            png, manifest = _paths(evidence, cid, number)
            row = json.loads(manifest.read_text(encoding="utf-8"))
            require(row["identity"]["source_pdf_sha256"] == source["sha256"] and
                    row["source_page"] == number and row["source_page_count"] == source["pages"]
                    and row["image_sha256"] == file_sha(png),
                    "Actual retained page evidence identity/hash mismatch")
            results.append({"name": source["name"], "capture_id": cid, "physical_page": number,
                            "manifest_sha256": file_sha(manifest), "image_sha256": row["image_sha256"],
                            "image_bytes": row["image_bytes"]})
    return results


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    os.chdir(ROOT)
    output = ROOT / "pilot-output"
    output.mkdir(exist_ok=False)
    report = {"status": "FAILED", "scope": "isolated capture only", "expected_pages": EXPECTED_PAGES,
              "durable_storage_verified": False, "purge_safe": False,
              "source_deletion": False, "provider_calls": False, "materialization": False,
              "embedding": False}
    try:
        verify_isolated_connection()
        import page_stage
        from retention_batch import run_batch
        with tempfile.TemporaryDirectory(prefix="native-capture-pilot-") as dirname:
            temp = Path(dirname)
            source_dir = temp / "sources"
            source_dir.mkdir()
            evidence = temp / "evidence"
            evidence.mkdir()
            sources = acquire_sources(source_dir)
            write_json(output / "source-inventory.json", sources)
            schema = "capture_pilot_" + uuid.uuid4().hex[:12]
            profile, settings = profile_for(temp, schema, evidence)
            require(not query("SELECT nspname FROM pg_namespace WHERE nspname=%s", (schema,)),
                    "Pilot schema already exists")
            page_stage.init(profile, apply=True)
            n = page_stage.names(profile)
            assert_tables(schema)
            write_json(output / "profile.json", profile)
            report["schema"] = schema
            archive = next(s for s in sources if s["name"] == "medwatch_archive_2015")
            interruption, work = interrupted_checkpoint(profile, n, archive, evidence)
            write_json(output / "interrupted-checkpoint.json", interruption)
            report["controlled_interruption"] = interruption
            inventory = temp / "inventory.jsonl"
            write_jsonl(inventory, [{"path": s["path"]} for s in sources])
            # Paths-only admission is the supported no-purge-deadline policy;
            # verify pinned input bytes before/after and from capture receipts.
            batch = {"workers": 2, "admission_margin_seconds": 60,
                     "max_inventory_line_bytes": 16384, "receipt_flush_every": 1,
                     "authorized_receipt_storage": True, "authorized_docx_derivatives": False}
            from docx_evidence import _load_profile
            docx_config = _load_profile(ROOT / "profiles/docx_evidence_example.json")
            start = time.monotonic()
            report["capture_batch"] = run_batch(inventory, output / "capture-receipts.jsonl", profile,
                                                docx_config=docx_config, config=batch, stream_receipts=True)
            report["capture_seconds"] = round(time.monotonic() - start, 3)
            first = checked_receipts(read_jsonl(output / "capture-receipts.jsonl"), sources, "capture", interruption)
            snap = db_snapshot(n)
            report["documents"] = verify_snapshot(snap, sources, profile, work)
            write_jsonl(output / "native-pages.jsonl", snap["pages"])
            write_json(output / "native-completion-records.json", snap["docs"])
            first_evidence = verify_evidence(evidence, settings, sources, first)
            write_jsonl(output / "page-evidence-inventory.jsonl", first_evidence)
            for relpath, sha in interruption["manifests"].items():
                require(file_sha(evidence / relpath) == sha, "Previously retained manifest rewritten on resume")
            start = time.monotonic()
            report["replay_batch"] = run_batch(inventory, output / "replay-receipts.jsonl", profile,
                                               docx_config=docx_config, config=batch, stream_receipts=True)
            report["replay_seconds"] = round(time.monotonic() - start, 3)
            replay = checked_receipts(read_jsonl(output / "replay-receipts.jsonl"), sources, "replay", interruption)
            for sha, row in first.items():
                require(replay[sha]["capture_id"] == row["capture_id"] and
                        replay[sha]["evidence_image_bytes"] == row["evidence_image_bytes"],
                        "Replay changed evidence identity or bytes")
            after = db_snapshot(n)
            require(digest(snap) == digest(after), "Replay changed actual native database contents or completion timestamps")
            require(first_evidence == verify_evidence(evidence, settings, sources, replay),
                    "Replay changed retained evidence checksums")
            assert_tables(schema)
            for source in sources:
                require(file_sha(Path(source["path"])) == source["sha256"], "Original source bytes changed")
            report.update(status="PASS", actual_documents=len(snap["docs"]), actual_native_pages=len(snap["pages"]),
                          actual_verified_image_pages=len(first_evidence),
                          actual_verified_image_bytes=sum(row["image_bytes"] for row in first_evidence),
                          native_errors=len(snap["errors"]), remaining_work_pages=len(snap["work"]),
                          checkpoint_resume_verified=True, repeat_database_unchanged=True,
                          repeat_evidence_unchanged=True, originals_unchanged=True,
                          replay_rendered_pages=sum(row["rendered_pages"] for row in replay.values()),
                          native_db_sha256=digest(snap),
                          limitations=["Only four pinned public PDFs, no live destination or providers.",
                                       "Raster derivatives were read and verified in ephemeral staging; only their inventory hashes and native rows are retained as CI artifacts.",
                                       "The controlled interruption is a post-commit exception, not an OS crash.",
                                       "No production throughput or durability claim."])
    except Exception as exc:
        report["error_type"] = type(exc).__name__
        report["error"] = str(exc)
        raise
    finally:
        write_json(output / "pilot-report.json", report)
        print(canonical(report), flush=True)


if __name__ == "__main__":
    main()
