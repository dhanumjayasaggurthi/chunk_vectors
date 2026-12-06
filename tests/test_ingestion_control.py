"""Linux subprocess and coordinator shutdown regression checks (no cloud or DB)."""
import concurrent.futures as futures
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import streaming_ingestion as stream

ROOT=Path(__file__).resolve().parents[1]


@unittest.skipUnless(sys.platform.startswith("linux"),"Linux process controls")
class LauncherTests(unittest.TestCase):
    def test_real_process_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for name in ("start.sh","ingestion_control.py"):
                shutil.copyfile(ROOT/name,root/name)
            (root/"production.py").write_text('''import os,sys,time
from pathlib import Path
if sys.argv[1]=="init": sys.exit(0)
if sys.argv[1]=="run":
    p=Path(os.environ["CHUNK_VECTORS_INGEST_STOP_FILE"])
    print("ACTIVE",flush=True)
    while not p.exists(): time.sleep(.02)
    time.sleep(.5)
    Path("checkpoint").touch()
    sys.exit(75)
print("INDEPENDENT",flush=True)
''')
            env={**os.environ,"PY":sys.executable,"INGEST_STOP_TIMEOUT_SECONDS":"5"}
            def call(*args,override=None):
                return subprocess.run(["bash","start.sh",*args],cwd=root,env={**env,**(override or {})},
                                      capture_output=True,text=True,timeout=15)
            def launch(name,command="--ingest"):
                with (root/name).open("w") as log:
                    return subprocess.Popen(["bash","start.sh",command],cwd=root,env=env,stdout=log,stderr=subprocess.STDOUT)
            def ready(name):
                deadline=time.monotonic()+10
                while time.monotonic()<deadline:
                    if "ACTIVE" in (root/name).read_text(): return
                    time.sleep(.05)
                self.fail((root/name).read_text())
            active=[]
            try:
                first=launch("one.log");active.append(first);ready("one.log")
                self.assertIn("RUNNING",call("--status").stdout)
                self.assertNotEqual(call("--ingest").returncode,0)
                self.assertEqual(call("--embed","--once").returncode,0)
                self.assertNotEqual(call("--stop",override={"INGEST_STOP_TIMEOUT_SECONDS":"0"}).returncode,0)
                self.assertEqual(first.wait(timeout=15),75)
                self.assertTrue((root/"checkpoint").exists())
                self.assertIn("stopped",call("--status").stdout)
                second=launch("two.log","--restart");active.append(second);ready("two.log")
                if hasattr(os,"pidfd_open") and hasattr(signal,"pidfd_send_signal"):
                    self.assertEqual(call("--force-stop").returncode,0)
                    self.assertEqual(second.wait(timeout=15),137)
                else:
                    self.assertEqual(call("--stop").returncode,0)
                    self.assertEqual(second.wait(timeout=15),75)
                self.assertIn("stopped",call("--status").stdout)
            finally:
                if any(p.poll() is None for p in active):
                    call("--stop")
                for p in active:
                    p.wait(timeout=15)


class CoordinatorStopTests(unittest.TestCase):
    def simulate(self,phase):
        stop=threading.Event()
        if phase=="before":stop.set()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            class SourceError(Exception):
                def __init__(self,code,*,systemic=False):
                    super().__init__(code);self.code=code;self.systemic=systemic
            class Spool:
                def __init__(self):self.live=set();self.downloads=0;self.releases=0
                def __enter__(self):return self
                def __exit__(self,*_):return False
                def reserve(self,size):
                    if self.downloads:return None
                    folder=root/"download";self.live.add(str(folder));return folder
                def download(self,row,folder,client):
                    self.downloads+=1
                    if phase=="download":stop.set()
                    return {**row,"download_dir":str(folder),"local_path":str(folder/"source.pdf"),"source_sha256":row["doc_id"]}
                def release(self,row):self.live.remove(row["download_dir"]);self.releases+=1
                def report(self):return {}
            def row(n):return {"doc_id":str(n)*64,"format":"pdf","path":f"s3://example-bucket/{n}.pdf","source_type":"postgres","source_version":{"size":1},"source_relative_path":f"{n}.pdf"}
            def capture(r,*_):return {"status":"LOCAL_CAPTURE_VERIFIED","capture_id":r["capture_id"],"doc_id":r["doc_id"],"source_sha256":r["source_sha256"]}
            class Pool:
                def __init__(self,*_):self.executor=futures.ThreadPoolExecutor(1)
                def __enter__(self):return self
                def __exit__(self,*_):self.executor.shutdown(wait=True)
                def submit(self,*args):return self.executor.submit(*args)
            def finish(d,receipt,*,records,admit,completed):
                for line in records:
                    if line is None:continue
                    r=json.loads(line)
                    if phase=="finishing":stop.set()
                    completed(r,"SUCCESS")
            spool=Spool();owners=Mock(reclaimed_bytes=0);owners.release.return_value="REMOVED"
            refs=Mock();receipt=root/"receipt.jsonl"
            d={"evidence":root,"receipts":root,"inventory":None,"overlap_enrichment":True,
               "batch":{"workers":1,"receipt_flush_every":1,"authorized_docx_derivatives":False},
               "limits":{"preflight_min_free_gib":1,"finish_workers":1,"retain_failed_evidence":True},
               "capture":{},"retrieval":{},"docx":{},"enable_translation":False,
               "source_config":{"type":"postgres","download_workers":1,"admission_timeout_seconds":60}}
            modules={
                "production":SimpleNamespace(finish_captured=finish,_overlap_batch=lambda d:(dict(d["batch"]),1),_enrichment_admission=lambda _:None,source_completion_audit=lambda *a,**k:{"mechanical_proof_current":True}),
                "retention_batch":SimpleNamespace(iter_source_files=None,iter_inventory=None,_expired=lambda *a:False,_receipt=lambda r,status,**fields:{"status":status,**fields},capture_one=capture),
                "page_stage":SimpleNamespace(require_initialized=lambda _:None),
                "visual_evidence":SimpleNamespace(check_staging_space=lambda *a:None,StagingSpaceLow=type("StagingSpaceLow",(Exception,),{})),
                "evidence_lifecycle":SimpleNamespace(validate_isolation=lambda *a,**k:None),
                "source_intake":SimpleNamespace(iter_source_rows=lambda *a,**k:iter([row(1),row(2)]),SourceError=SourceError,inspect_remote=lambda r,c:r,init_reference_store=lambda _:None,record_reference=refs),
                "source_spool":SimpleNamespace(DownloadSpool=lambda *a,**k:spool),
                "s3_crawler":SimpleNamespace(make_source_client=lambda _:Mock()),
            }
            with ExitStack() as stack:
                stack.enter_context(patch.dict(sys.modules,modules))
                stack.enter_context(patch("ingestion_control.stop_requested",side_effect=stop.is_set))
                for key,value in {"_RecyclingPool":Pool,"EvidenceOwners":lambda _:owners,"identity":lambda d,r:{"capture_id":r["doc_id"]},"semantics":lambda _:"same","_checkpoint":lambda *a:None,"_mark_path":lambda *a,**k:None}.items():
                    stack.enter_context(patch.object(stream,key,value))
                result=stream.run(d,receipt,policy="test")
            receipts=[json.loads(l) for l in receipt.read_text().splitlines()]
            self.assertTrue(result["stop_requested"])
            self.assertFalse(result["discovery_complete"])
            self.assertFalse(result["all_publications_current"])
            self.assertTrue(result["all_documents_accounted"])
            self.assertEqual(result["failed"],0)
            self.assertFalse(spool.live)
            self.assertEqual(spool.releases,spool.downloads)
            return result,receipts,owners,refs

    def test_stop_before_discovery(self):
        result,receipts,owners,refs=self.simulate("before")
        self.assertEqual(result["discovered"],0)
        self.assertEqual(receipts,[])
        owners.register.assert_not_called();refs.assert_not_called()

    def test_stop_during_download_defers_without_evidence_ownership(self):
        result,receipts,owners,refs=self.simulate("download")
        self.assertEqual(result["successful"],0)
        self.assertGreaterEqual(result["deferred"],1)
        self.assertTrue(all(r["publication_status"]=="STOP_DEFERRED" for r in receipts))
        owners.register.assert_not_called();owners.release.assert_not_called();refs.assert_not_called()

    def test_stop_during_finishing_publishes_accepted_document(self):
        result,receipts,owners,refs=self.simulate("finishing")
        self.assertEqual(result["successful"],1)
        self.assertEqual(result["discovered"],result["processed"])
        owners.register.assert_called_once();owners.release.assert_called_once();refs.assert_called_once()


if __name__=="__main__":unittest.main()
