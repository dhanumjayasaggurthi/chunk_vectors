"""Pinned BALATON local diagnostic: render and reconcile actual outline OCR.

Requires local Tesseract English data and the normal native parser deps.
No cloud or database call. This is not provider/accuracy/read-order approval.
The JSON records hashes and counts, never raw recognized text.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

SHA256="3f05089d21bbb632d07c43f24b42182132b3feec555748d2d2738959d9ba933d"
PAGES=range(132,146)
DPI=200


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def recognize(path):
    """Capture both actual outputs from a single recognition pass."""
    base=path.with_suffix("")
    env={**os.environ,"OMP_THREAD_LIMIT":"1"}
    subprocess.run(["tesseract",str(path),str(base),"-l","eng","txt","tsv"],
                   env=env,check=True,capture_output=True,timeout=120)
    raw=base.with_suffix(".txt").read_text(encoding="utf-8").strip()
    regs=[]
    # TSV text is a literal field, not quoted CSV. A literal quote can
    # otherwise swallow multiple word rows and corrupt source geometry.
    for line in base.with_suffix(".tsv").read_text(encoding="utf-8").splitlines()[1:]:
        a=line.split("\t",11)
        if len(a)!=12 or a[0]!="5" or not a[11].strip():
            continue
        x,y,w,h=map(int,a[6:10])
        regs.append({"kind":"word","text":a[11],"confidence":float(a[10])/100,
                     "polygon":[[x,y],[x+w,y],[x+w,y+h],[x,y+h]]})
    return raw,regs


def audit(pdf,report):
    import fitz
    import pdfplumber
    import yaml
    from deferred_ocr import render_clipped
    from ocr_reconciliation import reconcile_outline_words,DETECTOR
    from page_stage import _page_row
    from pdf_processor import PDFProcessor
    import tiktoken

    report["source_sha256"]=digest(pdf)
    if report["source_sha256"]!=SHA256:
        raise ValueError("Pinned original SHA-256 mismatch")
    report["source_bytes"]=pdf.stat().st_size
    report["versions"]={"pymupdf":fitz.VersionBind,"pdfplumber":pdfplumber.__version__,
                        "tiktoken":tiktoken.__version__,
                        "tesseract":subprocess.check_output(["tesseract","--version"],text=True).splitlines()[0]}
    cfg=yaml.safe_load((ROOT/"profiles/regulatory_strict_prose.example.yml").read_text())["extraction"]
    fields=("capture_table_structure","capture_rich_text","empty_table_policy",
            "empty_table_boundary_word_evidence","table_cell_x_tolerance",
            "table_ignore_white_fill_edges","numeric_ruled_tables","vector_outline_ocr",
            "table_symbol_maps")
    processor=PDFProcessor(str(pdf),"public_diag",pdf.name,strict=True,
        preserve_uninterpreted_visuals=True,**{key:cfg[key] for key in fields})
    struct=SimpleNamespace(doc_id="public_diag",toc=[],file_path=str(pdf),file_name=pdf.name)
    report["pages"]=[]
    with tempfile.TemporaryDirectory(prefix="outline-ocr-audit-") as temp, \
            fitz.open(pdf) as doc,pdfplumber.open(pdf) as pl, \
            ThreadPoolExecutor(max_workers=4) as pool:
        if len(doc)!=145:
            raise AssertionError("Unexpected pinned page count")
        staged=[]
        for page in PAGES:
            pc=processor._process_page(doc,page-1,plumb_page=pl.pages[page-1])
            if pc.error:
                raise ValueError("native page processing failed")
            row=_page_row(pc,struct,SHA256,"local_diag")
            elements=json.loads(row[9])
            candidates=[e for e in elements if (e.get("unresolved_region") or {}).get("detector")==DETECTOR]
            if len(candidates)!=1:
                raise AssertionError("Expected one retained outline region on page")
            candidate=candidates[0]
            png=render_clipped(doc,page,candidate["bbox"],
                               {"render_dpi":DPI,"max_render_pixels":50_000_000})
            image=Path(temp)/f"p{page}.png"
            image.write_bytes(png)
            staged.append((page,pc,row,elements,candidate,sha_bytes(png),pool.submit(recognize,image)))
        for page,pc,row,els,el,raster_hash,work in staged:
            raw,regs=work.result()
            projected,meta=reconcile_outline_words(raw,regs,el["unresolved_region"],el["bbox"],
                page=page,width=pc.width,height=pc.height,rotation=pc.rotation,elements=els,dpi=DPI)
            native_blocks=[e for e in els if e.get("type")=="text" and e.get("text")]
            if len(native_blocks)!=2 or len(meta["suppressed_native_blocks"])!=2:
                raise AssertionError(f"Page {page}: expected exactly two matched native blocks")
            if sum(1 for e in els if e.get("unresolved_region"))!=1:
                raise AssertionError("Original unresolved source reference must remain")
            if not projected.strip() or meta["retained_word_count"]<=0:
                raise AssertionError("No new outlined OCR content")
            for span in meta["retained_raw_spans"]:
                if (raw[span["raw_char_start"]:span["raw_char_end"]]
                        != projected[span["projection_char_start"]:span["projection_char_end"]]):
                    raise AssertionError("Projected OCR origin mismatch")
            report["pages"].append({"page":page,"render_sha256":raster_hash,
                "native_content_sha256":row[-1],"native_text_blocks":len(native_blocks),
                "raw_ocr_words":meta["raw_word_count"],
                "retained_ocr_words":meta["retained_word_count"],
                "suppressed_native_blocks":len(meta["suppressed_native_blocks"]),
                "raw_ocr_sha256":meta["raw_text_sha256"],
                "projected_ocr_sha256":meta["projection_text_sha256"],
                "exact_text_geometry_parity":True,"unresolved_region_retained":True})
            print(f"Page {page}: diagnostic passed",flush=True)
    report["source_unchanged"]=digest(pdf)==SHA256
    if not report["source_unchanged"]:
        raise AssertionError("Original bytes changed")
    report["raw_ocr_words"]=sum(p["raw_ocr_words"] for p in report["pages"])
    report["retained_ocr_words"]=sum(p["retained_ocr_words"] for p in report["pages"])
    report["suppressed_native_blocks"]=sum(p["suppressed_native_blocks"] for p in report["pages"])
    report["status"]="PASSED_LOCAL_DIAGNOSTIC"


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local-pdf",required=True,type=Path)
    parser.add_argument("--report",required=True,type=Path)
    args=parser.parse_args()
    report={"case":"BALATON vector outline OCR","status":"FAILED","render_dpi":DPI,
            "expected_source_sha256":SHA256,"cloud_provider_executed":False,
            "ocr_accuracy_verified":False,"reading_order_verified":False,
            "source_facts_verified":False,"database_writes":False}
    try:
        audit(args.local_pdf.resolve(strict=True),report)
        return 0
    except Exception as exc:
        report["error"]=type(exc).__name__+": "+str(exc)
        return 1
    finally:
        args.report.write_text(json.dumps(report,indent=2)+"\n",encoding="utf-8")
        print(report["status"],flush=True)


if __name__=="__main__":
    raise SystemExit(main())
