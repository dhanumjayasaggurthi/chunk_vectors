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

from language_routing import make_router
import fitz
import requests

URL="https://www.ema.europa.eu/{lang}/documents/product-information/balversa-epar-product-information_{lang}.pdf"


def main():
    router=make_router()
    report={"detector":router.fingerprint,"results":[],"mixed":[]}
    english=None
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
    report["scope"]="Nominal document language and explicit adversarial mixed text; not chunk-level semantic ground truth"
    Path(sys.argv[1]).write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report),flush=True)
    assert not any(x["routed_english"] for x in report["mixed"]),"Mixed-language false bypass"


if __name__=="__main__":
    main()
