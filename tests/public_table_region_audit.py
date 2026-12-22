"""Read-only source-region fidelity audit; intentionally not a table detector.

The independent annotation names the original hash and physical page geometry.
Count source glyph centers covered by actual persisted-grid cell geometry, not
merely a table bbox or page success. Explicit row/column annotations can verify
physical cell text without asserting logical row reconstruction.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def contains(box, x, y):
    return box[0] <= x < box[2] and box[1] <= y < box[3]


def audited_glyphs(chars, region, cell_boxes):
    counts = {"source_nonspace_glyphs": 0, "covered_once": 0,
              "uncovered": 0, "multiply_covered": 0}
    for char in chars:
        if not char["text"].strip():
            continue
        x = (char["x0"] + char["x1"]) / 2
        y = (char["top"] + char["bottom"]) / 2
        if not contains(region, x, y):
            continue
        counts["source_nonspace_glyphs"] += 1
        hits = sum(contains(box, x, y) for box in cell_boxes)
        counts["covered_once" if hits == 1 else
               "uncovered" if hits == 0 else "multiply_covered"] += 1
    counts["all_glyph_centers_uniquely_covered"] = (
        counts["source_nonspace_glyphs"] > 0 and counts["uncovered"] == 0
        and counts["multiply_covered"] == 0)
    return counts


def physical_cells(chars, xs, ys):
    """Extract explicitly annotated physical cells, not inferred logical rows."""
    from pdfplumber.utils import extract_text
    if len(xs) < 2 or len(ys) < 2 or any(
            not math.isfinite(v) for v in [*xs, *ys]) or any(
            b <= a for axis in (xs, ys) for a, b in zip(axis, axis[1:])):
        raise ValueError("Invalid annotation boundaries")
    cells = []
    for y0, y1 in zip(ys, ys[1:]):
        row = []
        for x0, x1 in zip(xs, xs[1:]):
            selected = [ch for ch in chars
                        if contains((x0, y0, x1, y1),
                                    (ch["x0"] + ch["x1"]) / 2,
                                    (ch["top"] + ch["bottom"]) / 2)]
            row.append(extract_text(selected) if selected else "")
        cells.append(row)
    return cells


def audit(path, annotation, *, probe_open_sided=False, keyed_profile=None):
    import fitz
    import pdfplumber
    from pdf_processor import PDFProcessor
    from table_extractor import inject_table_text_into_elements

    with open(path, "rb") as f:
        actual = hashlib.file_digest(f, "sha256").hexdigest()
    if actual != annotation["source_sha256"]:
        raise ValueError("Source SHA-256 mismatch; annotation is not transferable")
    proc = PDFProcessor(str(path), "public-region-audit", Path(path).name,
                        strict=True, capture_rich_text=True, capture_table_structure=True,
                        preserve_uninterpreted_visuals=True, empty_table_policy="preserve_defer")
    if keyed_profile is not None:
        from processing_profile import load_profile
        profile=load_profile(keyed_profile)
        opts=profile["extraction"]
        proc=PDFProcessor(str(path),"public-region-audit",Path(path).name,
            strict=True,capture_rich_text=True,capture_table_structure=True,
            preserve_uninterpreted_visuals=True,empty_table_policy="preserve_defer",
            capture_open_sided_evidence=opts["native_open_sided_evidence"],
            open_sided_key_column=opts["native_open_sided_key_column"])
        from page_stage import _page_row,extraction_fingerprint
        from pdf_processor import DocumentStructure
        from test_open_sided_page_integration import reload_rows
        fingerprint=extraction_fingerprint(profile)
        document=DocumentStructure(str(path),Path(path).name,"public-region-audit",annotation["source_pages"])
    results = []
    with fitz.open(path) as source, pdfplumber.open(path) as plumber:
        if source.page_count != annotation["source_pages"]:
            raise ValueError("Original page count mismatch")
        for entry in annotation["regions"]:
            number = entry["physical_page"]
            if type(number) is not int or not 1 <= number <= source.page_count:
                raise ValueError("Physical page outside source")
            box = entry["bbox"]
            page = plumber.pages[number - 1]
            try:
                if (len(box) != 4 or not all(math.isfinite(v) for v in box)
                        or not 0 <= box[0] < box[2] <= page.width
                        or not 0 <= box[1] < box[3] <= page.height
                        or source[number - 1].rotation
                        or any(abs(a-b) > .1 for a,b in zip(source[number - 1].rect, page.bbox))):
                    raise ValueError("Annotation not aligned with native page")
                native = proc._process_page(source, number - 1, plumb_page=page)
                if native.error:
                    raise RuntimeError(native.error)
                if native.has_tables:
                    inject_table_text_into_elements(native.elements, native.staged_table_results, strict=True)
                grids = [el.source_table for el in native.elements if el.source_table is not None]
                boxes = [cell for grid in grids for row in grid["cell_bboxes"]
                         for cell in row if cell is not None]
                metrics = audited_glyphs(page.chars, box, boxes)
                result = {"physical_page": number, "annotated_bbox": box,
                          "native_page_success": True,
                          "detected_grids": [{"rows": g["row_count"], "columns": g["max_columns"]}
                                             for g in grids], **metrics}
                if keyed_profile is not None:
                    row=_page_row(native,document,actual,fingerprint)
                    loaded,_=reload_rows([row],profile)
                    restored=[el.source_table for el in loaded.pages[0].elements if el.source_table is not None]
                    assert restored==grids
                    keyed=[g for g in restored if g["format"]=="open_sided_ruled_cells_v1"]
                    result["keyed_grid_count"]=len(keyed)
                    result["keyed_rows"]=sum(g["row_count"] for g in keyed)
                    result["staged_cell_evidence_roundtrip"]=bool(keyed)
                    result["all_keyed_logical_rows_unverified"]=all(not g["open_sided_grid"]["logical_rows_verified"] for g in keyed)
                    if not keyed:
                        result["keyed_status"]=proc.open_sided_keyed_stats
                if "physical_cell_annotation" in entry:
                    fixture = entry["physical_cell_annotation"]
                    actual_cells = physical_cells(page.chars, fixture["xs"], fixture["ys"])
                    result["annotated_physical_cells"] = actual_cells
                    result["annotated_cells_match"] = actual_cells == fixture["expected"]
                    if not result["annotated_cells_match"]:
                        raise ValueError("Independent physical-cell annotation mismatch")
                if probe_open_sided:
                    from open_sided_grid import recover_open_sided_grid
                    status, candidate = recover_open_sided_grid(page)
                    probe = {"status": status, "logical_rows_verified": False,
                             "geometry_gate_met": False}
                    if candidate is not None:
                        bands = candidate["bands"]
                        candidate_boxes = [cell["bbox"] for band in bands for cell in band["cells"]]
                        coverage = audited_glyphs(page.chars, box, candidate_boxes)
                        probe.update(coverage, candidate_bbox=candidate["bbox"],
                                     column_boundaries=candidate["column_boundaries"],
                                     physical_bands=len(bands),
                                     spanning_bands=sum(b["kind"]=="spanning" for b in bands),
                                     candidate_nonspace_glyphs=candidate["source_nonspace_glyphs"])
                        matched = True
                        if "physical_cell_annotation" in entry:
                            fixture = entry["physical_cell_annotation"]
                            candidate_cells = []
                            for y0,y1 in zip(fixture["ys"],fixture["ys"][1:]):
                                matching = [b for b in bands if y0 <=
                                            (b["cells"][0]["bbox"][1]+b["cells"][0]["bbox"][3])/2 < y1]
                                candidate_cells.append([c["text"] for c in matching[0]["cells"]]
                                              if len(matching)==1 else None)
                            matched = candidate_cells == fixture["expected"]
                            probe.update(candidate_annotated_cells=candidate_cells,
                                         candidate_annotated_cells_match=matched)
                        probe["geometry_gate_met"] = (
                            coverage["all_glyph_centers_uniquely_covered"] and matched
                            and coverage["source_nonspace_glyphs"]==candidate["source_nonspace_glyphs"])
                    result["open_sided_probe"] = probe
                results.append(result)
            finally:
                page.close()
    return {"source_sha256": actual, "source_pages": annotation["source_pages"],
            "renderer": fitz.VersionBind, "regions": results,
            "geometry_coverage_gate_met": bool(results) and all(
                r["all_glyph_centers_uniquely_covered"] for r in results),
            **({"open_sided_probe_gate_met": bool(results) and all(
                r["open_sided_probe"]["geometry_gate_met"] for r in results)}
               if probe_open_sided else {}),
            **({"keyed_extraction_gate_met":bool(results) and all(r.get("staged_cell_evidence_roundtrip")
                and r["all_glyph_centers_uniquely_covered"] for r in results)} if keyed_profile else {}),
            "logical_row_semantics_verified": False,
            "source_to_chunk_verified": False,
            "scope": "Annotated original glyph-center coverage by structured source cells only. "
                     "Unique coverage is necessary, not sufficient for correct text or logical rows."}


def gate_exit_code(result, *, require_complete=False, require_probe_complete=False, keyed_profile=None):
    """An optional unset profile is not a failure and never returns None."""
    return int(any((
        require_complete and not result["geometry_coverage_gate_met"],
        require_probe_complete and not result["open_sided_probe_gate_met"],
        bool(keyed_profile) and not result["keyed_extraction_gate_met"],
    )))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", required=True, type=Path)
    parser.add_argument("--annotation", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--require-complete", action="store_true",
                        help="Fail the geometry coverage gate if any annotated glyph is missed or duplicated")
    parser.add_argument("--keyed-profile", help="Opt-in extraction profile for staged keyed grid qualification")
    parser.add_argument("--probe-open-sided", action="store_true",
                        help="Run experimental recovery independently of production cells")
    parser.add_argument("--require-probe-complete", action="store_true",
                        help="Fail if experimental candidate coverage or annotated text is incomplete")
    args = parser.parse_args()
    if args.require_probe_complete and not args.probe_open_sided:
        parser.error("--require-probe-complete requires --probe-open-sided")
    if args.report.resolve() in {args.pdf.resolve(), args.annotation.resolve()}:
        parser.error("Report cannot overwrite original or annotation")
    result = audit(args.pdf, json.loads(args.annotation.read_text(encoding="utf-8")),
                   probe_open_sided=args.probe_open_sided,keyed_profile=args.keyed_profile)
    args.report.write_text(json.dumps(result, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return gate_exit_code(result,require_complete=args.require_complete,
                          require_probe_complete=args.require_probe_complete,
                          keyed_profile=args.keyed_profile)


if __name__ == "__main__":
    raise SystemExit(main())

