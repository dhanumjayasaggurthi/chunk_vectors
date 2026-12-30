"""Test-only continuation and row-association oracle for a pinned original.

The annotation is independently transcribed from rendered source pages.
Repeated codes remain separate occurrences. Whitespace and dot leaders are
normalized solely in comparisons; extracted candidate strings are untouched.
No production row reconstruction, linking or persistence is performed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from open_sided_grid import recover_open_sided_grid
from public_table_region_audit import audited_glyphs


def normalize(text):
    return re.sub(r"\s+", " ", text).strip()


def strip_leader(text):
    return re.sub(r"\s*\.{2,}$", "", normalize(text)).strip()


def compact(text):
    return re.sub(r"\s+", "", text)


def compare_bands(candidate, annotation, header):
    """Compare physical-band row membership/order with the visual oracle."""
    bands = candidate["bands"]
    actual_header = ([normalize(c["text"]) for c in bands[0]["cells"]]
                     if bands and bands[0]["kind"] == "segmented" else [])
    rows = []
    tokens = []
    shape_valid = True
    for band in bands[1:]:
        values = [c["text"] for c in band["cells"]]
        if band["kind"] == "spanning" and len(values) == 1:
            tokens.append("|" + normalize(values[0]) + "|")
        elif band["kind"] == "segmented" and len(values) == 3:
            code = strip_leader(values[0])
            tokens.append(code)
            rows.append((code, values))
        else:
            shape_valid = False
    expected = re.findall(r"\|[^|]+\||[^\s|]+", annotation["ordered_rows"])
    checks = []
    for item in annotation["selected_rows"]:
        matched = [values for code, values in rows if code == item["code"]]
        occurrence = item["occurrence"]
        values = matched[occurrence-1] if 1 <= occurrence <= len(matched) else None
        actual = None if values is None else {
            "product": strip_leader(values[1]),
            "source": normalize(values[2]),
            "product_lines": len(values[1].splitlines()),
            "source_lines": len(values[2].splitlines()),
        }
        passed = actual is not None and all(actual[key] == value for key, value in item.items()
                                             if key not in {"code", "occurrence"})
        checks.append({"code": item["code"], "occurrence": occurrence,
                       "actual": actual, "matched": passed})
    return {"header_matches": actual_header == header,
            "expected_ordered_tokens": expected, "actual_ordered_tokens": tokens,
            "ordered_row_and_span_tokens_match": shape_valid and tokens == expected,
            "data_rows": len(rows), "spans": len(tokens)-len(rows),
            "selected_rows": checks,
            "selected_rows_match": bool(checks) and all(c["matched"] for c in checks)}


def audit_staged(pdf,annotation,profile_path):
    """Run actual staged extractor -> serializer -> reader -> linkage on original."""
    import fitz
    import pdfplumber
    from pdf_processor import PDFProcessor,DocumentStructure
    from page_stage import _page_row,extraction_fingerprint
    from processing_profile import load_profile
    from table_extractor import inject_table_text_into_elements
    from table_continuity import link_tables,iter_logical_table_rows
    from test_open_sided_page_integration import reload_rows
    profile=load_profile(profile_path)
    opts=profile["extraction"]
    sha=annotation["source_sha256"]
    with pdf.open("rb") as stream:
        if hashlib.file_digest(stream,"sha256").hexdigest()!=sha:
            raise ValueError("Source SHA-256 mismatch")
    numbers=[item["physical_page"] for item in annotation["pages"]]
    if not numbers or numbers!=list(range(numbers[0],numbers[0]+len(numbers))) or not all(
            type(n) is int and 1<=n<=annotation["source_pages"] for n in numbers):
        raise ValueError("Expected consecutive annotated physical pages")
    doc=DocumentStructure(str(pdf),pdf.name,"public-staged-continuation",annotation["source_pages"])
    proc=PDFProcessor(str(pdf),doc.doc_id,pdf.name,strict=True,capture_rich_text=True,
        capture_table_structure=True,preserve_uninterpreted_visuals=True,empty_table_policy="preserve_defer",
        capture_open_sided_evidence=opts["native_open_sided_evidence"],
        open_sided_key_column=opts["native_open_sided_key_column"])
    fingerprint=extraction_fingerprint(profile)
    rows=[]
    checks=[]
    with fitz.open(pdf) as source,pdfplumber.open(pdf) as plumber:
        if source.page_count!=annotation["source_pages"] or len(plumber.pages)!=source.page_count:
            raise ValueError("Original page count mismatch")
        for item in annotation["pages"]:
            n=item["physical_page"]
            page=plumber.pages[n-1]
            try:
                native=proc._process_page(source,n-1,plumb_page=page)
                if native.error:
                    raise RuntimeError(native.error)
                if native.has_tables:
                    inject_table_text_into_elements(native.elements,native.staged_table_results,strict=True)
                rows.append(_page_row(native,doc,sha,fingerprint))
                grids=[el.source_table for el in native.elements if getattr(el,"source_table",None)]
                keyed=[g for g in grids if g["format"]=="open_sided_ruled_cells_v1"]
                if len(grids)!=1 or len(keyed)!=1:
                    checks.append({"physical_page":n,"gate_met":False,"reason":"EXPECTED_ONE_KEYED_GRID"})
                    continue
                grid=keyed[0]
                boxes=[box for row in grid["cell_bboxes"] for box in row if box is not None]
                coverage=audited_glyphs(page.chars,item["bbox"],boxes)
                checks.append({"physical_page":n,"grid_sha256":grid["sha256"],**coverage,
                    "gate_met":coverage["all_glyph_centers_uniquely_covered"]})
            finally:
                page.close()
    loaded,_=reload_rows(rows,profile)
    by_page={p.page_number:p for p in loaded.pages}
    for item,check in zip(annotation["pages"],checks):
        if not check["gate_met"]:
            continue
        p=by_page[item["physical_page"]]
        grid=next(el.source_table for el in p.elements if getattr(el,"source_table",None))
        # Compare the actual reloaded sparse source cells, not the detector
        # output. The reader already validated the physical evidence binding.
        candidate={"bands":[{"kind":"spanning" if any(v is None for v in row) else "segmented",
                             "cells":[{"text":v} for v in row if v is not None]}
                            for row in grid["source_cells"]]}
        comparison=compare_bands(candidate,item,annotation["header"])
        check.update(comparison,staged_grid_hash_matches=grid["sha256"]==check["grid_sha256"])
        check["gate_met"]=bool(check["gate_met"] and check["staged_grid_hash_matches"]
            and comparison["header_matches"] and comparison["ordered_row_and_span_tokens_match"]
            and comparison["selected_rows_match"])
    groups=link_tables(loaded,profile["chunking"])
    linked=[]
    for fragments in groups.values():
        info=fragments[0].table_continuity
        if not all((el.source_table or {}).get("format")=="open_sided_ruled_cells_v1" for el in fragments):
            continue
        projected=list(iter_logical_table_rows(fragments))
        # Source row identity and original order survive; skip exactly one
        # repeated header per linked continuation, never deduplicate body keys.
        expected=[(n,i,values) for n,el in zip(info["source_pages"],fragments)
                  for i,values in enumerate(el.source_table["source_cells"])
                  if i>0 or n==info["source_pages"][0]]
        linked.append({"source_pages":info["source_pages"],"method":info["method"],
            "source_rows":info["source_row_count"],"projected_rows":len(projected),
            "exact_row_provenance":projected==expected,
            "logical_rows_verified":info.get("logical_rows_verified"),
            "native_caption_candidates":[[el.text for el in by_page[n].elements
                if getattr(el.element_type,"value","")=="text" and el.bbox.y1<=fragment.bbox.y0]
                for n,fragment in zip(info["source_pages"],fragments)]})
    gate=bool(checks) and all(c["gate_met"] for c in checks) and len(linked)==1 and (
        linked[0]["source_pages"]==numbers and linked[0]["method"]=="captioned_keyed_physical_v1"
        and linked[0]["exact_row_provenance"] and linked[0]["logical_rows_verified"] is False)
    return {"source_sha256":sha,"source_pages":annotation["source_pages"],"extraction_fingerprint":fingerprint,
            "pages":checks,"linked_groups":linked,"staged_continuation_gate_met":gate,
            "full_cell_text_verified":False,"logical_rows_universally_verified":False,
            "live_database_verified":False,"source_to_chunk_verified":False}


def audit(pdf, annotation):
    import pdfplumber

    with pdf.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    if sha != annotation["source_sha256"]:
        raise ValueError("Source SHA-256 mismatch")
    pages = annotation["pages"]
    numbers = [a["physical_page"] for a in pages]
    if (not numbers or any(type(n) is not int or not 1 <= n <= annotation["source_pages"]
                           for n in numbers)
            or numbers != list(range(numbers[0], numbers[0]+len(numbers)))):
        raise ValueError("Annotation must list adjacent physical pages once in order")
    results = []
    with pdfplumber.open(pdf) as source:
        if len(source.pages) != annotation["source_pages"]:
            raise ValueError("Source page count mismatch")
        for item in pages:
            page = source.pages[item["physical_page"]-1]
            try:
                status, candidate = recover_open_sided_grid(page)
                caption = page.crop(item["caption_bbox"]).extract_text() or ""
                result = {"physical_page": item["physical_page"], "probe_status": status,
                          "caption_matches": compact(caption) == compact(annotation["caption"]),
                          "gate_met": False}
                if candidate is not None:
                    boxes = [c["bbox"] for b in candidate["bands"] for c in b["cells"]]
                    coverage = audited_glyphs(page.chars, item["bbox"], boxes)
                    comparison = compare_bands(candidate, item, annotation["header"])
                    result.update(coverage, **comparison)
                    result["gate_met"] = (
                        result["caption_matches"] and comparison["header_matches"]
                        and comparison["ordered_row_and_span_tokens_match"]
                        and comparison["selected_rows_match"]
                        and coverage["all_glyph_centers_uniquely_covered"]
                        and coverage["source_nonspace_glyphs"] == candidate["source_nonspace_glyphs"])
                results.append(result)
            finally:
                page.close()
    return {"source_sha256": sha, "source_pages": annotation["source_pages"],
            "pdfplumber": pdfplumber.__version__, "pages": results,
            "sample_continuation_gate_met": bool(results) and all(r["gate_met"] for r in results),
            "full_cell_text_verified": False, "production_linkage_verified": False,
            "source_to_chunk_verified": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--annotation", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--keyed-profile", help="Qualify actual staged and reloaded keyed grids")
    args = parser.parse_args()
    if args.report.resolve() in {args.pdf.resolve(), args.annotation.resolve()}:
        parser.error("Report cannot overwrite source or annotation")
    annotation=json.loads(args.annotation.read_text(encoding="utf-8"))
    if args.keyed_profile:
        result=audit_staged(args.pdf,annotation,args.keyed_profile)
        args.report.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
        print(json.dumps(result,ensure_ascii=False))
        return int(not result["staged_continuation_gate_met"])
    result = audit(args.pdf,annotation)
    args.report.write_text(json.dumps(result, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    print(json.dumps({"source_sha256": result["source_sha256"],
                      "sample_continuation_gate_met": result["sample_continuation_gate_met"],
                      "pages": [{k: r.get(k) for k in ("physical_page", "gate_met", "data_rows",
                              "spans", "source_nonspace_glyphs", "covered_once",
                              "selected_rows_match", "ordered_row_and_span_tokens_match")}
                                for r in result["pages"]]}, ensure_ascii=False))
    return int(not result["sample_continuation_gate_met"])


if __name__ == "__main__":
    raise SystemExit(main())
