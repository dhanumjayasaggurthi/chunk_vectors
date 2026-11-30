"""Actual official public PDF texts + adversarial mixed-language routing.

No translation API calls, no confidential data. Publisher document language
is a document-level label, not independently annotated block-level truth.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from language_routing import make_router,ContextualCandidate
import fitz
import requests


def native_chunks(raw,lang):
    from pdf_processor import PDFProcessor
    from processing_profile import load_profile
    from page_stage import _tables
    from reuse_materialize import prepare_document
    repo=Path(__file__).resolve().parents[1]
    p=load_profile(str(repo/"profiles/deployment_policy.example.yml"),[
        'extraction.schema="intake_ci"','extraction.table="language_pages"',
        'extracted_content.schema="intake_ci"','extracted_content.table="language_pages"',
        'output.schema="intake_ci"','output.table="language_chunks"',
        'output.text_contract="english_v1"'])
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/(lang+".pdf")
        path.write_bytes(raw)
        proc=PDFProcessor(str(path),hashlib.sha256(raw).hexdigest(),path.name,
            strict=True,capture_rich_text=True,capture_table_structure=True,
            preserve_uninterpreted_visuals=True,empty_table_policy="preserve_defer")
        struct=None
        all_pages=[]
        for window in proc.iter_page_batches(batch_pages=32):
            assert all(not page.error for page in window.pages),"Native extraction failed"
            assert not _tables(window.pages,str(path),{"table_summaries_enabled":False}),"Table validation failed"
            all_pages.extend(window.pages)
            if struct is None:
                struct=window
        assert struct is not None and len(all_pages)==struct.page_count
        struct.pages=all_pages
        rows=prepare_document(struct,p)
        assert rows and all(isinstance(row[6],str) and row[6].strip() for row in rows)
        return [row[6] for row in rows]


def measure(router,rows):
    start=time.monotonic()
    accepted=[x for x in rows if router.is_english(x)]
    return {"rows":len(rows),"characters":sum(map(len,rows)),
            "routed_english_rows":len(accepted),"routed_english_characters":sum(map(len,accepted)),
            "elapsed_seconds":round(time.monotonic()-start,3)},accepted

URL="https://www.ema.europa.eu/{lang}/documents/product-information/balversa-epar-product-information_{lang}.pdf"


def main():
    router=make_router()
    report={"detector":router.fingerprint,"results":[],"mixed":[],"contextual_mixed":[]}
    alternative=ContextualCandidate(router)
    english=None
    contextual_english=[]
    for lang in ("en","fr","es"):
        url=URL.format(lang=lang)
        response=requests.get(url,timeout=90)
        response.raise_for_status()
        raw=response.content
        with fitz.open(stream=raw,filetype="pdf") as pdf:
            # Full-document coverage: measure each native text block, including
            # appendices. Block label is nominal, not semantic gold truth.
            rows=[" ".join(b[4].split()) for p in pdf for b in p.get_text("blocks")
                  if b[6]==0 and b[4].strip()]
            pages=len(pdf)
        start=time.monotonic()
        accepted=[x for x in rows if router.is_english(x)]
        report["results"].append({"language":lang,"source_sha256":hashlib.sha256(raw).hexdigest(),
            "pages":pages,"blocks":len(rows),"characters":sum(map(len,rows)),
            "routed_english_blocks":len(accepted),"routed_english_characters":sum(map(len,accepted)),
            "elapsed_seconds":round(time.monotonic()-start,3)})
        chunks=native_chunks(raw,lang)
        chunk_metrics,chunk_accepted=measure(router,chunks)
        report["results"][-1]["retrieval_chunks"]=chunk_metrics
        tick=time.monotonic()
        prior=alternative.document_prior(chunks)
        context_accepted=[x for x in chunks if alternative.is_english(x,prior)]
        report["results"][-1]["contextual_candidate"]={"english_prior":prior,
            "rows":len(context_accepted),"characters":sum(map(len,context_accepted)),
            "elapsed_seconds":round(time.monotonic()-tick,3)}
        if lang=="en":
            contextual_english=context_accepted
        if lang=="en":
            assert accepted,"No useful English routing on public English PDF"
            english=max(accepted,key=len)
        else:
            # Some multilingual PDFs contain legitimate English sections;
            # any candidate requires actual review, not automatic acceptance.
            assert not accepted, f"Review English candidate(s) in nominal {lang} PDF: {len(accepted)}"
    for phrase in ("Nicht anwenden","Nicht zur Anwendung bei Kindern bestimmt.",
                   "Le traitement doit être interrompu si le patient présente des effets indésirables.",
                   "No administrar el medicamento si el paciente presenta alguna reacción adversa.",
                   "不得用于儿童"):
        for separator in ("\n"," "):
            value=english+separator+phrase
            decision=router.is_english(value)
            report["mixed"].append({"separator":repr(separator),"phrase":phrase,"routed_english":decision})
    # Stress candidate with actual accepted retrieval chunks, including
    # brief ASCII-only foreign clinical notes that a document prior can miss.
    for value in sorted(contextual_english,key=len,reverse=True)[:5]:
        for phrase in ("Nicht anwenden","Nebenwirkungen","Keine Behandlung erforderlich",
                       "Ne pas administrer","Grossesse","No administrar","Sin tratamiento",
                       "Non usare","Gravidanza","不得用于儿童"):
            for pos in ("prefix","middle","suffix"):
                split=len(value)//2
                if pos=="prefix":
                    mixed=phrase+"\n"+value
                elif pos=="middle":
                    mixed=value[:split]+" "+phrase+" "+value[split:]
                else:
                    mixed=value+" "+phrase
                report["contextual_mixed"].append({"position":pos,"phrase":phrase,
                    "routed_english":alternative.is_english(mixed,True)})
    mixed_false_bypass=sum(x["routed_english"] for x in report["contextual_mixed"])
    report["contextual_summary"]={"english_candidates":len(contextual_english),
        "mixed_cases":len(report["contextual_mixed"]),
        "mixed_false_bypass":mixed_false_bypass,
        "useful_candidate":bool(contextual_english and report["contextual_mixed"] and not mixed_false_bypass),
        "scope":"Experimental contextual candidate only; not enabled in production"}
    report["scope"]="Nominal document language, native retrieval chunker and explicit adversarial mixed text; not independently annotated chunk-level semantic ground truth"
    Path(sys.argv[1]).write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report),flush=True)
    assert not any(x["routed_english"] for x in report["mixed"]),"Mixed-language false bypass"


if __name__=="__main__":
    main()
