"""Public-source layout survey and evidence-envelope roundtrip; no production writes."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from open_sided_grid import recover_open_sided_grid
from open_sided_evidence import build_evidence, validate_evidence
from public_table_region_audit import audited_glyphs


def audit(path, annotation):
    import fitz
    import pdfplumber
    with path.open("rb") as f:
        sha=hashlib.file_digest(f,"sha256").hexdigest()
    if sha!=annotation["source_sha256"]:
        raise ValueError("Source SHA-256 mismatch")
    cases={c["page"]:c for c in annotation["cases"]}
    if len(cases)!=len(annotation["cases"]) or any(type(n) is not int or not 1<=n<=annotation["source_pages"] for n in cases):
        raise ValueError("Invalid annotated page selection")
    with fitz.open(path) as source:
        if source.page_count!=annotation["source_pages"]:
            raise ValueError("Source page count mismatch")
        selected={p.number+1 for p in source if p.get_drawings()}
        renderer=fitz.VersionBind
    results=[]
    with pdfplumber.open(path) as source:
        for n in sorted(selected|cases.keys()):
            page=source.pages[n-1]
            try:
                status,candidate=recover_open_sided_grid(page)
                result={"physical_page":n,"selected_by_vector_drawings":n in selected,"status":status}
                if candidate is not None:
                    identity={"source_sha256":sha,"physical_page":n,"page_bbox":list(page.bbox)}
                    evidence=build_evidence(candidate,**identity)
                    roundtrip=validate_evidence(json.loads(json.dumps(evidence)),**identity)
                    coverage=audited_glyphs(page.chars,candidate["bbox"],
                                             [c["bbox"] for b in candidate["bands"] for c in b["cells"]])
                    result["candidate_region_membership_verified"]=(
                        coverage["all_glyph_centers_uniquely_covered"]
                        and coverage["source_nonspace_glyphs"]==candidate["source_nonspace_glyphs"])
                    result.update(columns=len(candidate["column_boundaries"])-1,
                                  bands=len(candidate["bands"]),glyphs=candidate["source_nonspace_glyphs"],
                                  evidence_sha256=evidence["sha256"],evidence_roundtrip=roundtrip==evidence,
                                  empty_leading_bands=len(evidence["diagnostics"]["empty_leading_bands"]),
                                  empty_bands=len(evidence["diagnostics"]["empty_bands"]),
                                  row_associations=evidence["diagnostics"]["row_associations"])
                if n in cases:
                    case=cases[n]
                    checks=[]
                    if candidate is not None:
                        for cell in case.get("cells",[]):
                            try:
                                value=candidate["bands"][cell["band"]]["cells"][cell["column"]]["text"]
                            except IndexError:
                                value=None
                            checks.append(value is not None and re.sub(r"\s+"," ",value).strip()==cell["text"])
                    result.update(layout=case["layout"],expected_status=case["status"],
                                  selected_cell_checks=checks,case_passed=(
                                      status==case["status"] and
                                      ((candidate is None and "columns" not in case)
                                       or (candidate is not None and result["columns"]==case["columns"]
                                           and bool(result["empty_leading_bands"])==case["empty_leading_expected"]
                                           and bool(checks) and all(checks) and result["evidence_roundtrip"]))))
                results.append(result)
            finally:
                page.close()
    survey=[r for r in results if r["selected_by_vector_drawings"]]
    annotated=[r for r in results if "case_passed" in r]
    candidates=[r for r in results if r["status"]=="PHYSICAL_BANDS_ONLY"]
    return {"source_sha256":sha,"source_pages":annotation["source_pages"],"renderer":renderer,
            "pdfplumber":pdfplumber.__version__,"vector_selected_pages":len(survey),
            "survey_status_counts":dict(Counter(r["status"] for r in survey)),
            "annotated_cases":len(annotated),"annotated_passed":sum(r["case_passed"] for r in annotated),
            "candidate_evidence_roundtrips":sum(r["evidence_roundtrip"] for r in candidates),
            "candidate_region_membership_passed":sum(r["candidate_region_membership_verified"] for r in candidates),
            "candidates_with_empty_leading_bands":sum(bool(r["empty_leading_bands"]) for r in candidates),
            "gate_met":bool(annotated) and all(r["case_passed"] for r in annotated)
                and all(r["evidence_roundtrip"] and r["candidate_region_membership_verified"] for r in candidates),
            "full_detector_precision_recall_verified":False,"production_persistence_verified":False,
            "production_chunking_verified":False,"results":results}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pdf",type=Path,required=True)
    p.add_argument("--annotation",type=Path,required=True)
    p.add_argument("--report",type=Path,required=True)
    a=p.parse_args()
    if a.report.resolve() in {a.pdf.resolve(),a.annotation.resolve()}:
        p.error("Report cannot overwrite input")
    result=audit(a.pdf,json.loads(a.annotation.read_text(encoding="utf-8")))
    a.report.write_text(json.dumps(result,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    print(json.dumps({k:v for k,v in result.items() if k!="results"}))
    return int(not result["gate_met"])


if __name__=="__main__":
    raise SystemExit(main())
