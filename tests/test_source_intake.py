"""Source transport/queue mechanics; not regulatory extraction qualification."""
import configparser
import datetime
import hashlib
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from source_intake import (SourceError, classify_s3_error, parse_s3_uri, reference_uri, document_id,
                           iter_s3, iter_postgres, inspect_remote, source_settings)
from source_spool import DownloadSpool, source_reader


NOW = datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc)


class SourceTests(unittest.TestCase):
    def test_exact_s3_keys_and_explicit_prefix(self):
        self.assertEqual(parse_s3_uri("s3://example-bucket/a//b%20#?.PDF"),
                         ("example-bucket", "a//b%20#?.PDF"))
        self.assertEqual(reference_uri("s3://example-bucket/a//", "R.DOCX", "prefix"),
                         "s3://example-bucket/a//R.DOCX")
        self.assertEqual(reference_uri("s3://example-bucket/a.pdf", "other.PDF", "uri"),
                         "s3://example-bucket/a.pdf")
        for path in ("", "https://example.com/a.pdf", "s3://example-bucket/"):
            with self.assertRaises(SourceError):
                reference_uri(path, "a.pdf", "uri")

    def test_paginated_lazy_listing_and_unsupported(self):
        client = Mock()
        seen = []
        def pages(**kwargs):
            seen.append(1)
            yield {"Contents": [{"Key": "nested/a.PDF", "Size": 1, "ETag": '"a"', "LastModified": NOW}]}
            seen.append(2)
            yield {"Contents": [{"Key": "nested/b.DoCx", "Size": 2, "ETag": '"b"', "LastModified": NOW},
                                {"Key": "nested/c.txt", "Size": 3, "ETag": '"c"', "LastModified": NOW}]}
        client.get_paginator.return_value.paginate.side_effect = pages
        stream = iter_s3({"bucket": "example-bucket", "prefix": "nested/"}, client)
        first = next(stream)
        self.assertEqual(seen, [1])
        self.assertEqual(first["doc_id"], document_id("s3://example-bucket/nested/a.PDF", "pdf"))
        self.assertEqual([r.get("format") or r["source_error"] for r in stream],
                         ["docx", "UNSUPPORTED_FORMAT"])
        client.get_object.assert_not_called()
        client.head_object.assert_not_called()
        self.assertIs(inspect_remote(first, client), first)

    def test_postgres_cursor_bounded_and_readonly(self):
        cursor = Mock()
        cursor.__enter__ = Mock(return_value=cursor)
        cursor.__exit__ = Mock(return_value=False)
        cursor.__iter__ = Mock(return_value=iter([("s3://example-bucket/a.pdf", "a.PDF", 1),
                                                  ("", "b.pdf", 2),
                                                  ("s3://example-bucket/a.pdf", "a.PDF", 3)]))
        conn = Mock()
        conn.cursor.return_value = cursor
        inv = {"schema":"upstream","table":"inventory","path_column":"file_path",
               "filename_column":"r_object_id","row_id_column":"id","path_mode":"uri",
               "fetch_size":2,"connection":{"host":"localhost","database":"source","port":5432}}
        rows = list(iter_postgres({"inventory":inv}, connect=lambda _:conn))
        conn.set_session.assert_called_once_with(readonly=True, autocommit=False)
        self.assertEqual(cursor.itersize, 2)
        self.assertEqual(rows[0]["doc_id"], rows[2]["doc_id"])
        self.assertNotEqual(rows[0]["reference_id"], rows[2]["reference_id"])
        self.assertEqual(rows[1]["source_error"], "EMPTY_SOURCE_PATH")
        conn.rollback.assert_called_once()
        conn.close.assert_called_once()

    def test_distinct_remote_error_codes(self):
        class Error(Exception):
            def __init__(self,code):
                self.response={"Error":{"Code":code}}
        self.assertEqual(classify_s3_error(Error("NoSuchKey")).code,"SOURCE_OBJECT_MISSING")
        self.assertEqual(classify_s3_error(Error("AccessDenied")).code,
                         "SOURCE_OBJECT_ACCESS_DENIED_OR_UNDISCLOSED")
        self.assertTrue(classify_s3_error(Error("ExpiredToken")).systemic)
        self.assertEqual(classify_s3_error(Error("SlowDown")).code,"SOURCE_TRANSIENT")

    @unittest.skipUnless(os.getenv("INGESTION_REUSE_TEST_DB")=="1" and
                         os.getenv("PGDATABASE")=="embedding_test","Disposable CI database required")
    def test_real_postgresql_inventory_exceeds_fetch_batch(self):
        import psycopg2
        from psycopg2 import sql
        from psycopg2.extras import execute_values
        import uuid
        schema="source_ci_"+uuid.uuid4().hex[:12]
        conn=psycopg2.connect()
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
                    relation=sql.SQL("{}.inventory").format(sql.Identifier(schema))
                    cur.execute(sql.SQL("CREATE TABLE {} (id int PRIMARY KEY,file_path text,r_object_id text)").format(relation))
                    execute_values(cur,sql.SQL("INSERT INTO {} VALUES %s").format(relation).as_string(conn),
                                   [(i,"s3://example-bucket/shared.pdf","shared.PDF") for i in range(2507)])
                    cur.execute(sql.SQL("INSERT INTO {} VALUES (2507,NULL,'missing.pdf'),(2508,'s3://example-bucket/a.txt','a.txt')").format(relation))
            inv={"schema":schema,"table":"inventory","path_column":"file_path","filename_column":"r_object_id",
                 "row_id_column":"id","path_mode":"uri","fetch_size":37,
                 "connection":{"host":"localhost","port":5432,"database":"embedding_test"}}
            count=valid=0
            ref_ids=set()
            for row in iter_postgres({"inventory":inv},connect=lambda _:psycopg2.connect()):
                count+=1
                ref_ids.add(row["reference_id"])
                valid+=int("source_error" not in row)
            self.assertEqual((count,valid,len(ref_ids)),(2509,2507,2509))
            with conn.cursor() as cur:
                cur.execute(sql.SQL("SELECT count(*) FROM {}").format(relation))
                self.assertEqual(cur.fetchone()[0],2509)
        finally:
            conn.rollback()
            with conn:
                with conn.cursor() as cur:
                    cur.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
            conn.close()

    @unittest.skipUnless(os.name == "posix", "POSIX spool locks")
    def test_conditional_download_reservation_and_reader_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings={"temp_dir":tmp,"temp_max_bytes":64,"download_chunk_bytes":4}
            payload=b"transport bytes, not a document fixture"
            version={"etag":'"opaque"',"size":len(payload),"last_modified":NOW.isoformat(),"version_id":None}
            client=Mock()
            client.get_object.return_value={"ETag":'"opaque"',"ContentLength":len(payload),
                                            "LastModified":NOW,"Body":io.BytesIO(payload)}
            row={"path":"s3://example-bucket/a.pdf","format":"pdf","source_version":version}
            with DownloadSpool(settings,floor=0) as spool:
                folder=spool.reserve(len(payload))
                self.assertIsNone(spool.reserve(len(payload)))
                captured=spool.download(row,folder,client)
                client.get_object.assert_called_once_with(Bucket="example-bucket",Key="a.pdf",IfMatch='"opaque"')
                self.assertEqual(captured["source_sha256"],hashlib.sha256(payload).hexdigest())
                with source_reader(captured):
                    self.assertEqual(Path(captured["local_path"]).read_bytes(),payload)
                    with self.assertRaises(BlockingIOError):
                        spool.release(captured)
                spool.release(captured)
                spool.release(captured)
                self.assertFalse(folder.exists())
                self.assertEqual(spool.report()["reserved_bytes"],0)

    @unittest.skipUnless(os.name == "posix", "POSIX spool locks")
    def test_orphan_reconciliation_and_original_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=root/"original.pdf"
            source.write_bytes(b"original")
            settings={"temp_dir":tmp,"temp_max_bytes":64,"download_chunk_bytes":4}
            spool=DownloadSpool(settings,floor=0)
            folder=spool.root/"download-orphan"
            folder.mkdir(mode=0o700)
            (folder/"source.part").write_bytes(b"partial")
            with spool:
                self.assertFalse(folder.exists())
                self.assertEqual(spool.report()["reclaimed_bytes"],7)
            self.assertEqual(source.read_bytes(),b"original")


if __name__ == "__main__":
    unittest.main()
