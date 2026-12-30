"""Qualification-only native JSON integration; no database writes."""
from __future__ import annotations

import copy
import json
import re
import unittest
from pathlib import Path
from unittest.mock import patch

from extracted_source import load_extracted_document
from open_sided_evidence import PAGE_RECORD_TYPE
from open_sided_grid import recover_open_sided_grid
from page_stage import _page_row, extraction_fingerprint
from pdf_processor import BBox, DocumentStructure, ElementType, PageContent, PageElement
from processing_profile import load_profile
from test_open_sided_grid import fixture

SOURCE="a"*64
ROOT=Path(__file__).resolve().parents[1]
COLUMNS=("doc_id","source_hash","extraction_hash","page_number","page_end",
         "page_width","page_height","page_rotation","chunk_text","elements",
         "section_title","file_path","file_name","content_sha256")


def profile():
    return load_profile(str(ROOT/"profiles/regulatory_semantic_v2_example.yml"),
                        ['extracted_content.source_hash_column="source_hash"'])


def reload_rows(rows,p):
    """Mock only the DB cursor; real SQL projection, JSON loader and chunker run."""
    records=[dict(zip(COLUMNS,row)) for row in rows]

    class Cursor:
        def __enter__(self): return self
        def __exit__(self,*args): return False
        def execute(self,sql,params):
            names=re.findall(r'"([^"]+)"',sql.split(" FROM ",1)[0])
            self.rows=[tuple(row[n] for n in names) for row in records]
        def fetchmany(self,count):
            batch,self.rows=self.rows[:count],self.rows[count:]
            return batch

    class Connection:
        def cursor(self): return Cursor()
        def close(self): pass

    with patch("extracted_source.get_conn",return_value=Connection()):
        return load_extracted_document(p,records[0]["doc_id"])


def replace_payload(row,payload):
    row=list(row); row[9]=json.dumps(payload); return tuple(row)


class OpenSidedPageIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.profile=profile()
        self.page=PageContent(1,100,100,elements=[
            PageElement(ElementType.TEXT,BBox(0,0,100,10),text="Existing prose"),
        ])
        self.doc=DocumentStructure("sample.pdf","sample.pdf","test-doc",1)
        self.base=_page_row(self.page,self.doc,SOURCE,"base")
        _,self.page.open_sided_candidate=recover_open_sided_grid(fixture())
        self.new=_page_row(self.page,self.doc,SOURCE,"new")

    def test_evidence_only_roundtrip_preserves_original_elements_and_text(self):
        original=json.loads(self.base[9])
        new=json.loads(self.new[9])
        self.assertEqual(new[:-1],original)
        self.assertEqual(new[-1]["type"],PAGE_RECORD_TYPE)
        self.assertEqual(self.new[8],self.base[8])
        before,_=reload_rows([self.base],self.profile)
        after,_=reload_rows([self.new],self.profile)
        self.assertEqual(before.pages[0].elements,after.pages[0].elements)
        self.assertEqual(after.pages[0].open_sided_band_evidence,new[-1]["evidence"])

    def test_source_hash_required_and_bound(self):
        p=copy.deepcopy(self.profile)
        p["extracted_content"].pop("source_hash_column")
        with self.assertRaisesRegex(ValueError,"source-bound"):
            reload_rows([self.new],p)
        row=list(self.new); row[1]="b"*64
        with self.assertRaisesRegex(ValueError,"binding"):
            reload_rows([tuple(row)],self.profile)

    def test_geometry_and_page_range_bound(self):
        for i,v in [(3,2),(4,2),(5,101),(7,90)]:
            row=list(self.new); row[i]=v
            with self.subTest(column=i),self.assertRaises(ValueError):
                reload_rows([tuple(row)],self.profile)

    def test_duplicate_misplaced_and_text_record_rejected(self):
        payload=json.loads(self.new[9])
        for new in (payload+[payload[-1]],list(reversed(payload)),
                    payload[:-1]+[{**payload[-1],"text":"Do not index"}]):
            with self.assertRaisesRegex(ValueError,"record"):
                reload_rows([replace_payload(self.new,new)],self.profile)

    def test_content_tampering_rejected(self):
        payload=json.loads(self.new[9])
        payload[-1]["evidence"]["candidate"]["bands"][0]["cells"][0]["text"]="Tampered"
        with self.assertRaisesRegex(ValueError,"integrity"):
            reload_rows([replace_payload(self.new,payload)],self.profile)

    def test_fingerprint_isolated_and_explicit_optin(self):
        p=profile(); off=extraction_fingerprint(p)
        p["extraction"]["native_open_sided_evidence"]=False
        self.assertEqual(off,extraction_fingerprint(p))
        p["extraction"]["native_open_sided_evidence"]=True
        self.assertNotEqual(off,extraction_fingerprint(p))
        with self.assertRaisesRegex(ValueError,"reader mappings"):
            load_profile(str(ROOT/"profiles/regulatory_semantic_v2_example.yml"),
                         ["extraction.native_open_sided_evidence=true"])
        enabled=load_profile(str(ROOT/"profiles/regulatory_semantic_v2_example.yml"),
                             ["extraction.native_open_sided_evidence=true",
                              'extracted_content.source_hash_column="source_hash"'])
        self.assertTrue(enabled["extraction"]["native_open_sided_evidence"])


if __name__=="__main__":
    unittest.main()
