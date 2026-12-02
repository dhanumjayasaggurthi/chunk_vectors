"""Regression checks for source-only inventory and bounded capture recycling."""
import configparser
import unittest
from unittest.mock import Mock, patch
from source_intake import source_settings, iter_postgres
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
