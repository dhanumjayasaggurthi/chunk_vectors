"""Regression checks for source-only inventory and bounded capture recycling."""
import configparser
import unittest
from unittest.mock import Mock, patch
from source_intake import (SourceError, source_settings, iter_postgres,
                           resolve_postgres_reference, document_id)
from streaming_ingestion import _RecyclingPool


class ReleaseHardeningTests(unittest.TestCase):
    def test_path_only_config_and_prefix_requires_name(self):
        cfg=configparser.ConfigParser()
        cfg.read_dict({"PATHS":{"source_type":"postgres"},"S3":{"temp_dir":"/tmp/ingest-spool"},
            "POSTGRES":{"schema":"regulatory","host":"localhost","database":"inventory","user":"reader"},
            "POSTGRES_SOURCE":{"schema":"upstream","table":"docs","path_column":"s3_uri","path_mode":"uri"}})
        self.assertEqual(source_settings(cfg)["inventory"]["filename_column"],"")
        for key in ("schema","table","path_column"):
            value=cfg["POSTGRES_SOURCE"].pop(key)
            with self.assertRaisesRegex(ValueError,key):
                source_settings(cfg)
            cfg["POSTGRES_SOURCE"][key]=value
        cfg["POSTGRES_SOURCE"]["path_mode"]="bucket_key"
        self.assertEqual(source_settings(cfg)["inventory"]["filename_column"],"")
        cfg["POSTGRES_SOURCE"]["path_mode"]="prefix"
        with self.assertRaisesRegex(ValueError,"filename_column"):
            source_settings(cfg)

    def test_path_only_cursor_preserves_opaque_key_and_row_id(self):
        cursor=Mock()
        cursor.__enter__=Mock(return_value=cursor)
        cursor.__exit__=Mock(return_value=False)
        cursor.__iter__=Mock(return_value=iter([("s3://example-bucket/a//report%20#?.PDF",7), (None,8)]))
        conn=Mock(); conn.cursor.return_value=cursor
        inv={"schema":"upstream","table":"inventory","path_column":"s3_uri","filename_column":"",
             "row_id_column":"id","path_mode":"uri","fetch_size":2,
             "connection":{"host":"localhost","database":"source","port":5432}}
        rows=list(iter_postgres({"inventory":inv},connect=lambda _:conn))
        self.assertEqual(rows[0]["path"],"s3://example-bucket/a//report%20#?.PDF")
        self.assertEqual(rows[0]["file_name"],"report%20#?.PDF")
        self.assertEqual(rows[0]["inventory_row_id"],"7")
        self.assertIn("source_error",rows[1])

    def test_bucket_key_and_optional_filename(self):
        expected="s3://example-bucket/landing/a//report%20#?.PDF"
        for path,mode in ((expected,"uri"),("/example-bucket/landing/a//report%20#?.PDF","bucket_key"),
                          ("example-bucket/landing/a//report%20#?.PDF","bucket_key")):
            for name in (None,"","090abc","incorrect.docx","incorrect.txt"):
                self.assertEqual(resolve_postgres_reference(path,name,mode),
                                 (expected,"report%20#?.PDF","pdf"))
            self.assertEqual(resolve_postgres_reference(path,"original.PDF",mode),
                             (expected,"original.PDF","pdf"))
        for path in ("/example-bucket/landing/data.xlsx","/example-bucket/landing/","/example-bucket"):
            with self.assertRaises(SourceError):
                resolve_postgres_reference(path,None,"bucket_key")
        with self.assertRaises(SourceError):
            resolve_postgres_reference("/example-bucket/a.pdf",None,"uri")
        self.assertEqual(resolve_postgres_reference("s3://example-bucket/prefix","a.docx","prefix"),
                         ("s3://example-bucket/prefix/a.docx","a.docx","docx"))

    def test_bucket_key_inventory_handles_missing_names_and_ids(self):
        cursor=Mock()
        cursor.__enter__=Mock(return_value=cursor)
        cursor.__exit__=Mock(return_value=False)
        cursor.__iter__=Mock(return_value=iter([
            ("/example-bucket/landing/a.pdf","090abc",1),
            ("/example-bucket/landing/b.docx",None,2),
            ("/example-bucket/landing/c.pdf","",3),
            ("/example-bucket/landing/d.xlsx","d.pdf",4),
            (None,"e.pdf",5)]))
        conn=Mock(); conn.cursor.return_value=cursor
        inv={"schema":"upstream","table":"inventory","path_column":"path",
             "filename_column":"name","row_id_column":"id","path_mode":"bucket_key",
             "fetch_size":2,"connection":{"host":"localhost","database":"source","port":5432}}
        rows=list(iter_postgres({"inventory":inv},connect=lambda _:conn))
        self.assertEqual([r.get("format") for r in rows],["pdf","docx","pdf",None,None])
        self.assertEqual(rows[0]["file_name"],"a.pdf")
        self.assertEqual(rows[0]["r_object_id"],"090abc")
        self.assertEqual(rows[0]["doc_id"],document_id("s3://example-bucket/landing/a.pdf","pdf"))
        self.assertEqual(rows[3]["source_error"],"UNSUPPORTED_FORMAT")
        self.assertEqual(rows[4]["source_error"],"EMPTY_SOURCE_PATH")

    def test_recycle_drains_old_pool_before_new_pool(self):
        old,new=Mock(),Mock()
        events=[]
        old.shutdown.side_effect=lambda **kwargs: events.append(("shutdown",kwargs))
        with patch.object(_RecyclingPool,"_new",side_effect=lambda: (events.append(("new",{})) or (old if len(events)==1 else new))):
            with _RecyclingPool(2,1) as pool:
                pool.submit(str,1)
                pool.submit(str,2)
        self.assertEqual(events,[("new",{}),("shutdown",{"wait":True}),("new",{})])
        new.shutdown.assert_called_once_with(wait=True)
