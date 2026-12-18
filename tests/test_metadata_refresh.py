import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from metadata_refresh import Collector, chunk_locator, load_rules, refresh_one

PROFILE=Path(__file__).resolve().parents[1]/"profiles"/"metadata_identifiers.example.json"


class MetadataRefreshTests(unittest.TestCase):
    def setUp(self):
        self.p,self.digest=load_rules(PROFILE)

    def test_multiple_values_across_5000_pages_and_dedup(self):
        c=Collector(self.p["document"],256)
        for i in range(1,5001):
            text="Protocol Number: A-001\nIND 123456" if i==1 or i==4999 else "ordinary source text"
            if i==5000:
                text="Protocol Number: B-002\nNDA 234567\nIndication Code: SLE"
            c.add(text,{"page":i,"source_kind":"native"})
        values,evidence=c.result()
        self.assertEqual(values["protocol_numbers"],["A-001","B-002"])
        self.assertEqual(values["applications"],[{"type":"IND","number":"123456"},{"type":"NDA","number":"234567"}])
        self.assertEqual([e["page"] for e in evidence["protocol_numbers"]],[1,5000])

    def test_fda_application_labels_and_multiple_pairs_on_one_line(self):
        # Small transcription fixtures from FDA NDA 214120 and 204677 reviews.
        c=Collector(self.p["document"],256)
        c.add("Application Number NDA 214120",{"page":2})
        c.add("NDA # and Supplement # NDA 204677 (sequence 031, 032), IND 78868",{"page":3})
        values,evidence=c.result()
        self.assertEqual(values["applications"],[
            {"type":"NDA","number":"214120"},{"type":"NDA","number":"204677"},
            {"type":"IND","number":"78868"}])
        self.assertEqual([e["page"] for e in evidence["applications"]],[2,3,3])

    def test_same_number_different_application_type_keeps_pair(self):
        c=Collector(self.p["document"],256)
        c.add("IND 123456\nNDA 123456",{"page":1})
        self.assertEqual(c.result()[0]["applications"],[{"type":"IND","number":"123456"},{"type":"NDA","number":"123456"}])

    def test_generic_new_field_and_unique(self):
        c=Collector({"sponsors":{"method":"label","label":"Sponsor","match_policy":"all"},"title":{"method":"label","label":"Title","match_policy":"unique"}},10)
        text="Sponsor: Example A\nSponsor: Example B\nTitle: One\nTitle: Two"
        c.add(text,{"page":2})
        values,evidence=c.result()
        self.assertEqual(values,{"sponsors":["Example A","Example B"]})
        first=evidence["sponsors"][0]
        self.assertEqual(text[first["text_start"]:first["text_end"]],"Example A")

    def test_scope_and_required(self):
        c=Collector({"title":{"method":"label","label":"Title","first_pages":2,"required":True}},10)
        c.add("Title: Outside",{"page":3})
        c.add("Title: Logical",{"page":None})
        with self.assertRaisesRegex(ValueError,"Required metadata"):
            c.result()

    def test_cap_fails_without_truncation(self):
        c=Collector(self.p["document"],1)
        with self.assertRaisesRegex(ValueError,"distinct-value limit"):
            c.add("Protocol Number: A-001\nProtocol Number: B-002",{"page":1})

    def test_derived_excluded_ocr_evidence_and_logical_locators(self):
        self.assertIsNone(chunk_locator("c","pdf",1,1,{"source_kind":"visual_model"},None))
        self.assertIsNone(chunk_locator("c","pdf",1,1,{"source_kind":"table_summary"},"not source"))
        loc=chunk_locator("c","pdf",7,7,{"source_kind":"ocr","source_provenance":{"asset_id":"a","ocr_hash":"h","confidence":0.8}},"OCR")
        self.assertEqual(loc["page"],7)
        self.assertFalse(loc["source_facts_verified"])
        self.assertEqual(chunk_locator("c","pdf",2,4,{},"text")["page_end"],4)
        self.assertIsNone(chunk_locator("c","docx",None,None,{"logical_spans":[{}]},"text")["page"])
        with self.assertRaises(ValueError):
            chunk_locator("c","pdf",7,8,{"source_kind":"ocr","source_provenance":{"asset_id":"a","ocr_hash":"h"}},"OCR")

    def test_invalid_profile_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"p.json"
            p=json.loads(PROFILE.read_text())
            p["document"]["applications"]["groups"]["number"]=99
            path.write_text(json.dumps(p))
            with self.assertRaisesRegex(ValueError,"paired capture"):
                load_rules(path)

    def simulated(self,*,apply=False,stale=False,prior=False,busy=False,bad_count=False,docx=False):
        now=datetime(2026,1,1,tzinfo=timezone.utc)
        binding={"format":"docx" if docx else "pdf","source_sha256":"source","extraction_hash":"extract","physical_pages":2,"native_completed_at":now.isoformat()}
        marker=("publication",binding,3)
        p=self.p;digest=self.digest
        class Cursor:
            def __init__(self):self.result=[];self.writes=[];self.rowcount=0;self.sql=[]
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def execute(self,sql,args=()):
                self.sql.append(sql)
                if sql.startswith("SELECT source_hash,source_binding"):
                    self.result=[marker]
                elif sql.startswith("SELECT source_hash,extraction_hash,page_count"):
                    self.result=[("other" if stale else "source","extract",2,now)]
                elif sql.startswith("SELECT metadata_evidence #>"):
                    self.result=[({"profile_sha256":digest,"publication_source_hash":"publication"} if prior else None,)]
                elif sql.startswith("SELECT page_number,chunk_text"):
                    self.result=[(1,"Protocol Number: A-001\nIND 123456","source","extract"),(2,"Protocol Number: B-002","source","extract")]
                elif sql.startswith("SELECT chunk_id,chunk_index"):
                    native={"logical_spans":[{}]} if docx else {}
                    self.result=[("c1",0,"fp","Protocol Number: A-001",None if docx else 1,None if docx else 1,native,None,None),
                        ("c2",1,"fp","Protocol Number: C-003",None if docx else 2,None if docx else 2,native if docx else {"source_kind":"ocr","source_provenance":{"asset_id":"a","ocr_hash":"h"}},None,None),
                        ("c3",2,"fp",None,None if docx else 2,None if docx else 2,{"source_kind":"visual_model"},None,None)]
                elif sql.startswith("UPDATE"):
                    self.writes.append((sql,args));self.rowcount=2 if bad_count else 3
                else:self.result=[]
            def fetchone(self):return self.result.pop(0) if self.result else None
            def fetchmany(self,n):out=self.result[:n];self.result=self.result[n:];return out
        class Conn:
            def __init__(self):self.cur=Cursor();self.commits=0;self.rollbacks=0
            def cursor(self):return self.cur
            def commit(self):self.commits+=1
            def rollback(self):self.rollbacks+=1
            def close(self):pass
        conn=Conn()
        modules={"db":SimpleNamespace(get_conn=lambda:conn),"profile_store":SimpleNamespace(profile_document_lock=lambda *args:contextlib.nullcontext(not busy))}
        with patch.dict(sys.modules,modules):
            try:
                result=refresh_one({"retrieval":{"_fingerprint":"fp"}},{"docs":"native_docs","published":"native_pages"},{"status":"chunk_status","table":"chunks"},"doc",p,digest,apply=apply,show=True)
            except ValueError as exc:
                result={"status":"FAILED","error":str(exc)}
        return result,conn

    def test_preview_is_read_only_and_uses_ocr(self):
        result,conn=self.simulated()
        self.assertEqual(result["values"]["protocol_numbers"],["A-001","B-002","C-003"])
        self.assertFalse(result["evidence"]["protocol_numbers"][-1]["source_facts_verified"])
        self.assertEqual(conn.commits,0)
        self.assertFalse(conn.cur.writes)
        self.assertIn("READ ONLY",conn.cur.sql[0])

    def test_apply_only_updates_jsonb_and_commits(self):
        result,conn=self.simulated(apply=True)
        self.assertEqual(result["status"],"UPDATED")
        self.assertEqual(conn.commits,1)
        sql,args=conn.cur.writes[0]
        self.assertNotIn("chunk_vector",sql)
        self.assertNotIn("chunk_text",sql)
        self.assertNotIn("native_text",sql)
        self.assertIn("jsonb_to_recordset",sql)
        self.assertEqual(json.loads(args[2])["protocol_numbers"],["A-001","B-002","C-003"])
        local=json.loads(args[8])
        self.assertEqual(local[2]["payload"],{"values":{},"evidence":{}})

    def test_stale_native_rejected_without_write(self):
        result,conn=self.simulated(apply=True,stale=True)
        self.assertEqual(result["status"],"FAILED")
        self.assertFalse(conn.cur.writes)
        self.assertEqual(conn.commits,0)

    def test_write_count_mismatch_rolls_back(self):
        result,conn=self.simulated(apply=True,bad_count=True)
        self.assertEqual(result["status"],"FAILED")
        self.assertEqual(conn.commits,0)
        self.assertEqual(conn.rollbacks,1)

    def test_resume_and_busy(self):
        result,conn=self.simulated(apply=True,prior=True)
        self.assertEqual(result["status"],"SKIPPED")
        self.assertFalse(conn.cur.writes)
        result,conn=self.simulated(apply=True,busy=True)
        self.assertEqual(result["status"],"BUSY")
        self.assertFalse(conn.cur.writes)

    def test_docx_mentions_from_native_logical_chunks(self):
        result,conn=self.simulated(docx=True)
        self.assertEqual(result["values"]["protocol_numbers"],["A-001","C-003"])
        self.assertIsNone(result["evidence"]["protocol_numbers"][0]["page"])
        self.assertFalse(any(sql.startswith("SELECT page_number") for sql in conn.cur.sql))


if __name__=="__main__":unittest.main()
