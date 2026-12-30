"""Selected-page real-original regression for intact table publication.

No credentials, live database, embeddings, AI calls or generated PDF substitutes.
The independent row-mark oracle is deliberately separate from extraction.
Unpinned public acquisitions are exploratory until their recorded SHA-256 is
independently confirmed. Projection parity does not certify detector recall.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source,"sha256").hexdigest()


def acquire(url, target, settings):
    import requests
    size=0
    with requests.get(url,stream=True,timeout=(settings["connect_timeout"],settings["read_timeout"])) as response:
        response.raise_for_status()
        with target.open("xb") as out:
            for data in response.iter_content(65536):
                size+=len(data)
                if size>settings["max_download_bytes"]:
                    raise ValueError("PUBLIC_SOURCE_BYTE_LIMIT")
                out.write(data)


def norm(value):
    return " ".join(str(value or "").split())


def label_identity(value):
    # Identity only, not a correction to native text. Spacing loss is reported
    # independently and still blocks the fidelity gate.
    return re.sub(r"\s+","",norm(value)).casefold()


def check_oracle(page, spec):
    """Check exact marked and blank physical cells, never infer a mark."""
    matches=[]
    for element in page.elements:
        grid=getattr(element,"source_table",None)
        if not grid or grid["max_columns"]!=spec["columns"]:
            continue
        if all(sum(label_identity(row[0]).startswith(label_identity(item["label_prefix"]))
                   for row in grid["source_cells"] if row)==1 for item in spec["rows"]):
            matches.append(grid)
    if len(matches)!=1:
        raise AssertionError("Expected exactly one source grid matching independent labels and column count")
    grid=matches[0]
    checks=[]
    for expected in spec["rows"]:
        i=next(i for i,row in enumerate(grid["source_cells"])
               if row and label_identity(row[0]).startswith(label_identity(expected["label_prefix"])))
        row,boxes=grid["source_cells"][i],grid["cell_bboxes"][i]
        if len(row)!=spec["columns"] or any(b is None for b in boxes[1:]):
            raise AssertionError(f"Missing physical body cell: {expected['label_prefix']}")
        marks=[j for j,value in enumerate(row) if j and norm(value).casefold()=="x"]
        others=[j for j,value in enumerate(row) if j and
                (value is None or norm(value).casefold() not in ("","x"))]
        if marks!=expected["marked_columns"] or others:
            raise AssertionError(f"Incorrect mark/blank association: {expected['label_prefix']}; marks={marks}, unresolved={others}")
        checks.append({"label":expected["label_prefix"],"observed_label":row[0],
                       "strict_label_spacing_match":norm(row[0]).startswith(expected["label_prefix"]),
                       "marked_columns":marks,
                       "blank_columns":[j for j in range(1,spec["columns"]) if j not in marks]})
    return {"columns":grid["max_columns"],"rows":checks,"grid_sha256":grid["sha256"]}


def audit(path, spec, profile_path, report, preview_dir=None):
    import fitz
    import pdfplumber
    from configurable_chunking import chunk_with_profile
    from pdf_processor import PDFProcessor, DocumentStructure
    from processing_profile import load_profile
    from reuse_materialize import prepare_document, quality_summary
    from table_extractor import inject_table_text_into_elements, validate_source_table, normalized_source_cells
    from table_continuity import iter_logical_table_rows
    from public_table_region_audit import audited_glyphs

    start=time.monotonic()
    profile=load_profile(profile_path)
    from public_chunk_preview import source_processor
    proc=source_processor(path,report["sha256"],path.name,profile)
    report["table_cell_x_tolerance"]=profile.get("extraction",{}).get("table_cell_x_tolerance")
    pages=[]
    note_probe_pages=[]
    grids=[]
    with fitz.open(path) as pdf, pdfplumber.open(path) as plumber:
        report["physical_pages"]=pdf.page_count
        report["renderer"]=str(fitz.VersionBind)
        report["pdfplumber"]=str(pdfplumber.__version__)
        if not pdf.is_pdf or pdf.is_encrypted or pdf.page_count!=spec["expected_pages"]:
            raise AssertionError("Unexpected original PDF format/page count")
        for number in spec["selected_pages"]:
            source_page=plumber.pages[number-1]
            # Public-only diagnostics for source whitespace and symbol mapping.
            from config import TABLE_SETTINGS
            for grid in source_page.find_tables(TABLE_SETTINGS):
                variants={str(x):grid.extract(x_tolerance=x) for x in (0.5,1.0,1.5,2.0,3.0)}
                report.setdefault("cell_spacing_diagnostics",[]).append({"page":number,
                    "first_column":{key:[row[0] for row in cells if row] for key,cells in variants.items()},
                    "private_use_fonts":sorted({(ch.get("fontname",""),ch["text"]) for ch in source_page.chars
                        if any(0xe000<=ord(c)<=0xf8ff for c in ch["text"])})})
            page=proc._analyse_page(pdf[number-1],number,plumb_page=source_page)
            if page.error:
                raise AssertionError(f"Native page error {number}")
            tables=getattr(page,"staged_table_results",None) or []
            if tables:
                inject_table_text_into_elements(page.elements,tables,strict=True)
            for el in page.elements:
                data=getattr(el,"source_table",None)
                if data:
                    validate_source_table(data)
                    boxes=[b for row in data["cell_bboxes"] for b in row if b is not None]
                    bbox=[el.bbox.x0,el.bbox.y0,el.bbox.x1,el.bbox.y1]
                    grids.append({"page":number,"columns":data["max_columns"],
                                  "rows":data["row_count"],"grid_sha256":data["sha256"],
                                  "bbox":bbox,
                                  "source_cells":data["source_cells"],
                                  "normalized_cells":normalized_source_cells(data),
                                  "symbol_normalization":data.get("symbol_normalization"),
                                  "source_cell_bboxes":data["cell_bboxes"],
                                  "page_dimensions":[page.width,page.height],
                                  "native_text_above_grid":[x.text for x in page.elements
                                      if getattr(getattr(x,"element_type",None),"value","")=="text"
                                      and x.bbox.y1<=el.bbox.y0],
                                  "detected_region_coverage":audited_glyphs(source_page.chars,bbox,boxes)})
            pages.append(page)
            source_page.close()
        if spec.get("note_oracle"):
            # Same public original and native extractor; keep probe pages
            # separate from the existing table projection/mark gate.
            for number in spec["note_oracle"]["probe_pages"]:
                source_page=plumber.pages[number-1]
                try:
                    native=proc._analyse_page(pdf[number-1],number,plumb_page=source_page)
                    if native.error:
                        raise AssertionError(f"Note probe page error {number}")
                    if getattr(native,"staged_table_results",None):
                        inject_table_text_into_elements(native.elements,native.staged_table_results,strict=True)
                    note_probe_pages.append(native)
                finally:
                    source_page.close()
    report["selected_pages"]=spec["selected_pages"]
    report["detected_grids"]=grids
    report["native_seconds"]=round(time.monotonic()-start,3)
    struct=DocumentStructure(str(path),path.name,report["sha256"],
                             spec["expected_pages"],pages=pages)
    baseline=copy.deepcopy(profile["chunking"])
    baseline.pop("whole_table_max_bytes")
    baseline.pop("table_text_dedup_mode",None)
    baseline.pop("table_text_dedup_tolerance_pt",None)
    baseline["table_storage_mode"]="row_chunks"
    if baseline["table_continuation"]=="captioned_multirow_v1":
        baseline["table_continuation"]="conservative"
        for key in ("table_caption_pattern","table_continued_pattern","table_max_header_rows"):
            baseline.pop(key,None)
    report["legacy_row_projection_chunks"]=len(chunk_with_profile(struct,baseline))
    start=time.monotonic()
    rows=prepare_document(struct,profile)
    report["materialize_seconds"]=round(time.monotonic()-start,3)
    report["quality"]=quality_summary(rows,profile["chunking"])
    if report["quality"]["structural_errors"]:
        raise AssertionError("Publication ordering, link or budget invariant failed")
    sources={}
    for page in pages:
        for element in page.elements:
            if getattr(element,"source_table",None):
                info=getattr(element,"table_continuity",None)
                if info:
                    sources.setdefault(info["table_id"],[]).append(element)
    whole_rows={}
    for row in rows:
        meta=json.loads(row[13])
        if meta.get("table_storage_mode")!="whole_v1":
            continue
        tid=meta["table_id"]
        if tid in whole_rows:
            raise AssertionError("Duplicate whole table")
        # Independent comparison of every projected line against original
        # ordered cell values. Empty physical slots and marks are retained.
        lines=[line for line in row[6].splitlines() if line.startswith("| ")]
        data_lines=lines[2:]  # neutral positional headings and separator
        source_rows=[values for _,_,values in iter_logical_table_rows(sources[tid],normalized=True)]
        width=meta["table_columns"]
        def expected_line(values):
            cells=[str(value if value is not None else "") for value in values]
            cells+=[""]*(width-len(cells))
            return "| "+" | ".join(v.replace("|",r"\|").replace("\n"," ").replace("\r"," ") for v in cells)+" |"
        if data_lines!=[expected_line(values) for values in source_rows]:
            raise AssertionError("Projected grid differs from ordered original source cells")
        whole_rows[tid]=len(source_rows)
    if set(whole_rows)!=set(sources):
        raise AssertionError("Detected source grids missing from whole-table projection")
    report["projected_grids"]=len(whole_rows)
    report["projected_source_rows"]=sum(whole_rows.values())
    if spec["oracle"] is not None:
        page=next(p for p in pages if p.page_number==spec["oracle"]["physical_page"])
        report["independent_mark_oracle"]=check_oracle(page,spec["oracle"])
        symbol_cells=spec["oracle"].get("symbol_cells",[])
        if symbol_cells:
            grid=next(el.source_table for el in page.elements if getattr(el,"source_table",None)
                      and el.source_table["sha256"]==report["independent_mark_oracle"]["grid_sha256"])
            normalized=normalized_source_cells(grid)
            for cell in symbol_cells:
                actual="".join(normalized[cell["row"]][cell["column"]].split())
                if actual!=cell["expected"]:
                    raise AssertionError(f"Independent scientific symbol mismatch: {cell}, observed={actual}")
            report["independent_symbol_cells_passed"]=len(symbol_cells)
            report["symbol_source_evidence_retained"]=bool(grid.get("symbol_normalization"))
            assert report["symbol_source_evidence_retained"]
        expected_pages=spec["oracle"].get("logical_table_pages")
        if expected_pages is not None:
            candidates=[row for row in rows if json.loads(row[13]).get("table_storage_mode")=="whole_v1"
                        and json.loads(row[13]).get("table_source_pages")==expected_pages]
            report["independent_continuation_oracle"]={"expected_pages":expected_pages,"matching_tables":len(candidates)}
        report["strict_label_spacing_gate_met"]=all(row["strict_label_spacing_match"]
            for row in report["independent_mark_oracle"]["rows"])
        if expected_pages is not None and len(candidates)!=1:
            raise AssertionError("Expected exactly one intact logical table spanning independently identified continuation pages")
        if not report["strict_label_spacing_gate_met"]:
            raise AssertionError("Native label spacing differs from independently reviewed original")
        report["scope"]="selected native cell/mark and projection regression only"
    else:
        report["scope"]="diagnostic only; no independent cell/mark oracle"
    report["status"]="PASS_SELECTED_ORACLE" if spec["oracle"] else "DIAGNOSTIC_ONLY"
    if spec.get("note_oracle"):
        from table_note_evidence import (collect_note_scope,cell_marker_evidence,
                                         definition_candidates,link_marker_candidates)
        spec_notes=spec["note_oracle"]
        note_profile=json.loads(Path(spec_notes["profile"]).read_text(encoding="utf-8"))
        linked=[fragments for fragments in sources.values()
                if fragments[0].table_continuity["source_pages"]==spec["oracle"]["logical_table_pages"]]
        if len(linked)!=1:
            raise AssertionError("Note probe requires one already-qualified table group")
        fragments=linked[0]
        scope=collect_note_scope(pages+note_probe_pages,fragments,note_profile)
        got=[p["physical_page"] for p in scope["note_pages"]]
        markers=[]
        for p,fragment in zip(pages,fragments):
            if p.page_number in spec["oracle"]["logical_table_pages"]:
                markers.append(cell_marker_evidence(p,fragment,note_profile))
        refs=[r for item in markers for r in item["references"]]
        selected=[]
        for oracle in spec_notes["selected_markers"]:
            matches=[r for r in refs if r["physical_page"]==oracle["page"] and
                r["column"]==oracle["column"] and r["marker"]==oracle["marker"] and
                next(p for p in pages if p.page_number==r["physical_page"]).page_number==oracle["page"] and
                next(el for el in fragments if el.table_continuity["source_pages"][el.table_continuity["fragment_index"]]==r["physical_page"]
                    ).source_table["source_cells"][r["row"]][r["column"]].startswith(oracle["label_prefix"])]
            selected.append({**oracle,"matched":len(matches)==1})
        # Diagnostic includes exact public-source notes and parser flags, not
        # a production assertion of complete note-body/marker semantics.
        report["note_evidence"]={"scope":scope,"expected_note_pages":spec_notes["expected_note_pages"],
            "actual_note_pages":got,"caption_scope_gate_met":got==spec_notes["expected_note_pages"] and scope["status"]=="NEXT_DIFFERENT_CAPTION",
            "selected_marker_checks":selected,"selected_marker_gate_met":all(x["matched"] for x in selected),
            "marker_diagnostics":markers,"note_body_ranges_verified":False}
        definitions=definition_candidates(scope,note_profile)
        links=link_marker_candidates(refs,definitions,note_profile)
        expected_definitions=spec_notes["expected_definitions"]
        actual_definitions={str(p):[] for p in spec_notes["expected_note_pages"]}
        for definition in definitions["definitions"]:
            actual_definitions.setdefault(str(definition["physical_page"]),[]).append(definition["marker"])
        body_checks=[]
        for expected in spec_notes["selected_definition_boundaries"]:
            matching=[d for d in definitions["definitions"] if d["marker"]==expected["marker"]
                      and d["physical_page"]==expected["page"]]
            text=" ".join(matching[0]["source_text"].split()) if len(matching)==1 else ""
            body_checks.append({**expected,"matched":text.startswith(expected["starts_with"])
                                                and text.endswith(expected["ends_with"])})
        report["note_evidence"].update({"definitions":definitions,"reference_links":links,
            "actual_definition_markers":actual_definitions,"expected_definition_markers":expected_definitions,
            "selected_definition_boundary_checks":body_checks,
            "definition_structure_gate_met":definitions["status"]=="STRUCTURAL_CANDIDATE"
                and actual_definitions==expected_definitions and all(c["matched"] for c in body_checks)
                and definitions["all_source_blocks_accounted"] and not links["unresolved"]})
        if not all(report["note_evidence"][key] for key in
                   ("caption_scope_gate_met","selected_marker_gate_met","definition_structure_gate_met")):
            report["status"]="FAILED_NOTE_EVIDENCE"
            raise AssertionError("Explicit caption scope, selected marker or note boundary evidence did not match original")
        # Replay the actual retained page rows and reconstruct note evidence
        # using the existing reader. No new note persistence format or table.
        from public_chunk_preview import staged_replay,write_preview
        from table_continuity import link_tables
        from urllib.parse import urlsplit
        replay_pages=sorted(pages+note_probe_pages,key=lambda p:p.page_number)
        replay_struct=DocumentStructure(spec["url"],Path(urlsplit(spec["url"]).path).name,
            struct.doc_id,spec["expected_pages"],pages=replay_pages)
        restored,replay=staged_replay(replay_pages,replay_struct,profile,report["sha256"])
        restored_groups=link_tables(restored,profile["chunking"])
        restored_fragments=[group for group in restored_groups.values()
             if group[0].table_continuity["source_pages"]==spec["oracle"]["logical_table_pages"]]
        if len(restored_fragments)!=1:
            raise AssertionError("Staged note replay lost source table")
        restored_fragments=restored_fragments[0]
        restored_scope=collect_note_scope(restored.pages,restored_fragments,note_profile)
        restored_by_page={p.page_number:p for p in restored.pages}
        restored_markers=[cell_marker_evidence(restored_by_page[n],el,note_profile)
                          for n,el in zip(spec["oracle"]["logical_table_pages"],restored_fragments)]
        restored_defs=definition_candidates(restored_scope,note_profile)
        restored_links=link_marker_candidates(
            [r for item in restored_markers for r in item["references"]],restored_defs,note_profile)
        replay.update(scope_equal=restored_scope==scope,markers_equal=restored_markers==markers,
                      definitions_equal=restored_defs==definitions,links_equal=restored_links==links)
        replay["gate_met"]=all(replay[k] for k in
            ("scope_equal","markers_equal","definitions_equal","links_equal"))
        report["note_evidence"]["staged_replay"]=replay
        if not replay["gate_met"]:
            report["status"]="FAILED_NOTE_REPLAY"
            raise AssertionError("Staged note reconstruction differs from native evidence")
        if preview_dir is not None:
            report["chunk_preview"]=write_preview(restored,profile,preview_dir,len(restored.pages),
                "selected_pages_native_preview",report["sha256"],focus_pages=spec["selected_pages"])
            evidence=report["chunk_preview"]["table_duplicate_evidence"]
            selected=[item for item in evidence if item["physical_page"] in spec["selected_pages"]]
            report["chunk_preview"]["flattened_table_dedup_gate_met"]=(
                len(selected)==len(spec["selected_pages"]) and
                all(item["status"]=="GRID_GLYPH_PARITY" for item in selected))
            if not report["chunk_preview"]["flattened_table_dedup_gate_met"]:
                report["status"]="FAILED_TABLE_DUPLICATE_GATE"
                raise AssertionError("Flattened table duplicate glyph parity not established")



def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest",default="tests/public_table_retrieval_sources.json")
    parser.add_argument("--case",required=True)
    parser.add_argument("--local-pdf",type=Path)
    parser.add_argument("--expected-sha256")
    parser.add_argument("--report",type=Path,required=True)
    parser.add_argument("--preview-dir",type=Path)
    args=parser.parse_args()
    settings=json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    spec=next(item for item in settings["cases"] if item["name"]==args.case)
    expected=args.expected_sha256 or spec.get("source_sha256")
    report={"case":args.case,"url":spec["url"],"expected_sha256":expected,
            "status":"FAILED","stage":"acquisition","independently_pinned":bool(expected)}
    try:
        with tempfile.TemporaryDirectory(prefix="public-table-audit-") as dirname:
            path=args.local_pdf or (Path(dirname)/"source.pdf")
            if args.local_pdf is not None and not expected:
                raise ValueError("Local original requires an independently verified SHA-256")
            if not args.local_pdf:
                acquire(spec["url"],path,settings)
            report["source_bytes"]=path.stat().st_size
            report["sha256"]=digest(path)
            if expected and report["sha256"]!=expected:
                raise ValueError("Original SHA-256 mismatch")
            report["stage"]="native_projection_and_oracle"
            audit(path,spec,settings["profile"],report,args.preview_dir)
        return 0
    except Exception as exc:
        report["error"]=type(exc).__name__+": "+str(exc)
        return 1
    finally:
        args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(json.dumps(report,ensure_ascii=False),flush=True)


if __name__=="__main__":
    raise SystemExit(main())
