"""Reconcile native page JSON and embedding input with opt-in evidence.

Real original, parser, table injection, serializers, reload, semantic chunker;
only the DB cursor is mocked. Does not write a database or embed anything.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from configurable_chunking import chunk_with_profile
from open_sided_evidence import PAGE_RECORD_TYPE
from page_stage import _page_row, extraction_fingerprint
from pdf_processor import PDFProcessor, DocumentStructure
from table_extractor import inject_table_text_into_elements
from test_open_sided_page_integration import profile, reload_rows


def audit(path,annotation):
    import fitz
    import pdfplumber
    with path.open("rb") as f:
        sha=hashlib.file_digest(f,"sha256").hexdigest()
    if sha!=annotation["source_sha256"]:
        raise ValueError("Original source SHA mismatch")
    expectations={c["page"]:c["status"]=="PHYSICAL_BANDS_ONLY" for c in annotation["cases"]}
    expectations.update({n:True for n in (415,416,417,418,419)})
    p=profile()
    enabled=profile()
    enabled["extraction"]["native_open_sided_evidence"]=True
    hashes=[extraction_fingerprint(x) for x in (p,enabled)]
    rows=[[],[]]
    checks=[]
    with fitz.open(path) as source,pdfplumber.open(path) as plumber:
        if source.page_count!=annotation["source_pages"]:
            raise ValueError("Original page count mismatch")
        struct=DocumentStructure(str(path),path.name,"public-cfr-integration",source.page_count)
        processors=[PDFProcessor(str(path),struct.doc_id,path.name,strict=True,
                                 capture_rich_text=True,capture_table_structure=True,
                                 preserve_uninterpreted_visuals=True,empty_table_policy="preserve_defer",
                                 capture_open_sided_evidence=flag) for flag in (False,True)]
        for number,wanted in sorted(expectations.items()):
            data=[]
            for i,proc in enumerate(processors):
                page=plumber.pages[number-1]
                try:
                    native=proc._process_page(source,number-1,plumb_page=page)
                    if native.error:
                        raise RuntimeError(f"Native page {number}: {native.error}")
                    if native.has_tables:
                        inject_table_text_into_elements(native.elements,native.staged_table_results,strict=True)
                    row=_page_row(native,struct,sha,hashes[i])
                    rows[i].append(row)
                    data.append(row)
                finally:
                    page.close()
            a,b=data
            old,new=json.loads(a[9]),json.loads(b[9])
            evidence=[el for el in new if el.get("type")==PAGE_RECORD_TYPE]
            regular=[el for el in new if el.get("type")!=PAGE_RECORD_TYPE]
            checks.append({"page":number,"expected_evidence":wanted,"actual_evidence":bool(evidence),
                           "element_array_unchanged":old==regular,
                           "native_text_unchanged":a[8]==b[8],
                           "content_digest_changed":a[13]!=b[13],
                           "evidence_bytes":len(json.dumps(evidence,ensure_ascii=False).encode("utf-8")) if evidence else 0,
                           "gate_met":old==regular and a[8]==b[8] and bool(evidence)==wanted
                               and len(evidence)<=1 and (a[13]!=b[13])==wanted})
    docs=[reload_rows(r,p)[0] for r in rows]
    reloaded=[page.page_number for page in docs[1].pages if getattr(page,"open_sided_band_evidence",None)]
    expected=sorted(n for n,wanted in expectations.items() if wanted)
    chunks=[chunk_with_profile(doc,p["chunking"]) for doc in docs]
    def snapshot(items):
        return [{"db":c.to_db_dict(),"headers":getattr(c,"headers",None),
                 "metadata":getattr(c,"chunk_metadata",None)} for c in items]
    snapshots=[snapshot(items) for items in chunks]
    same=snapshots[0]==snapshots[1]
    def digest(value):
        return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
                                         separators=(",",":")).encode("utf-8")).hexdigest()
    return {"source_sha256":sha,"source_pages":annotation["source_pages"],
            "renderer":fitz.VersionBind,"pdfplumber":pdfplumber.__version__,
            "sample_pages":len(checks),"pages":checks,
            "reloaded_evidence_pages":reloaded,"expected_evidence_pages":expected,
            "chunk_counts":[len(x) for x in chunks],"chunk_snapshot_sha256":[digest(x) for x in snapshots],
            "semantic_chunk_snapshot_unchanged":same,"extraction_fingerprints":hashes,
            "gate_met":all(c["gate_met"] for c in checks) and reloaded==expected
                and bool(chunks[0]) and same and hashes[0]!=hashes[1],
            "scope":"Sampled native serializer/reload and chunk parity; evidence is not indexed. DB cursor mocked.",
            "database_persistence_verified":False,"full_source_to_chunk_fidelity_verified":False}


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
    print(json.dumps({k:v for k,v in result.items() if k!="pages"}))
    return int(not result["gate_met"])


if __name__=="__main__":
    raise SystemExit(main())
