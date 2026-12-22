"""Public regulatory PDF regression: actual native parser, metadata and chunks."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import requests
from pdf_processor import PDFProcessor
from processing_profile import load_profile
from page_stage import _tables
from reuse_materialize import prepare_document,native_publication_rows,quality_summary
from metadata_refresh import Collector, load_rules
from chunker import _page_full_text

REPO=Path(__file__).resolve().parents[1]
SOURCES=[
    ("FDA SCR-016","https://cdn.clinicaltrials.gov/large-docs/89/NCT06192589/Prot_000.pdf","SCR-016"),
    ("FDA SCR-012","https://cdn.clinicaltrials.gov/large-docs/65/NCT05470465/Prot_000.pdf","SCR-012"),
]


def main():
    p=load_profile(str(REPO/"profiles/deployment_policy.pilot.yml"),[
        'extraction.schema="intake_ci"','extraction.table="public_meta_pages"',
        'extracted_content.schema="intake_ci"','extracted_content.table="public_meta_pages"',
        'output.schema="intake_ci"','output.table="public_meta_chunks"',
        'output.text_contract="multilingual_v1"'])
    reports=[]
    extension,_=load_rules(REPO/"profiles/metadata_identifiers.example.json")
    for name,url,expected in SOURCES:
        start=time.monotonic()
        response=requests.get(url,timeout=(15,90))
        response.raise_for_status()
        raw=response.content
        assert raw.startswith(b"%PDF") and len(raw)<50_000_000
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"public.pdf"
            path.write_bytes(raw)
            proc=PDFProcessor(str(path),hashlib.sha256(raw).hexdigest(),path.name,
                strict=True,capture_rich_text=True,capture_table_structure=True,
                preserve_uninterpreted_visuals=True,empty_table_policy="preserve_defer")
            struct=None
            pages=[]
            for window in proc.iter_page_batches(batch_pages=32):
                assert all(not page.error for page in window.pages),"Native extraction failed"
                assert not _tables(window.pages,str(path),{"table_summaries_enabled":False})
                pages.extend(window.pages)
                if struct is None:
                    struct=window
            assert struct is not None and len(pages)==struct.page_count
            struct.pages=pages
            collector=Collector(extension["document"],extension["max_values_per_field"])
            for page in pages:
                collector.add(_page_full_text(page),{"page":page.page_number,"source_kind":"native"})
            values,evidence=collector.result()
            assert expected in values.get("protocol_numbers",[]),(name,expected,values)
            for item in evidence["protocol_numbers"]:
                source_text=_page_full_text(pages[item["page"]-1])
                assert source_text[item["text_start"]:item["text_end"]].strip()==item["value"]
            prepared=prepare_document(struct,p)
            quality=quality_summary(prepared,p["chunking"])
            assert not quality["structural_errors"],quality["structural_errors"]
            rows=native_publication_rows(prepared)
            protocol=json.loads(rows[0][12]).get("protocol_number")
            assert protocol==expected,(name,protocol,expected)
            summaries=[r for r in rows if json.loads(r[13]).get("source_kind")=="table_summary"]
            assert summaries and all(r[6] is None and r[7].strip() for r in summaries)
            assert all(r[6]==r[7] for r in rows if r not in summaries)
            reports.append({"source":name,"source_sha256":hashlib.sha256(raw).hexdigest(),
                "pages":len(pages),"protocol_number":protocol,"retrieval_chunks":len(rows),
                "searchable_table_summary_chunks":len(summaries),
                "multi_value_protocol_numbers":values["protocol_numbers"],
                "multi_value_protocol_evidence_verified":True,
                "elapsed_seconds":round(time.monotonic()-start,3)})
            print("PUBLIC_REGULATORY_METADATA="+json.dumps(reports[-1]),flush=True)
    Path("public-regulatory-metadata-report.json").write_text(json.dumps(reports,indent=2))

if __name__=="__main__":
    main()
