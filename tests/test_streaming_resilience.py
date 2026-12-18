"""Cloud/DB-free regression tests for admission, checkpoints and process recovery."""
import concurrent.futures as futures
from concurrent.futures.process import BrokenProcessPool
from contextlib import ExitStack
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import streaming_ingestion as stream


def _crash():
    os._exit(7)


class StreamingResilienceTests(unittest.TestCase):
    def test_native_only_checkpoint_is_distinct_from_full(self):
        d={"retrieval":{"_fingerprint":"profile"},"capture":{},"visual_llm":None,"docx":{}}
        modules={"page_stage":SimpleNamespace(extraction_fingerprint=lambda _:"native"),
                 "deferred_ocr":SimpleNamespace(settings=lambda _:{},ocr_fingerprint=lambda _:"ocr")}
        with patch.dict(sys.modules,modules):
            self.assertEqual(stream.semantics(d),stream.semantics({**d,"native_only":False}))
            self.assertNotEqual(stream.semantics(d),stream.semantics({**d,"native_only":True}))

    def test_native_only_finisher_never_calls_providers(self):
        import production
        publish=Mock(return_value={"status":"SUCCESS"})
        ocr=Mock()
        visual=Mock()
        translate=Mock()
        modules={
            "deferred_ocr":SimpleNamespace(enqueue=ocr,run=ocr,retrieval_results=ocr),
            "reuse_materialize":SimpleNamespace(run_one=publish,run_docx=Mock(),verify_output=lambda _:{"source_binding":True}),
            "visual_enrichment":SimpleNamespace(run_pages=visual,LocalQuota=Mock(),safe_failure_code=lambda exc:type(exc).__name__,visual_runtime=Mock()),
            "translation_stage":SimpleNamespace(GoogleTranslation=translate),
            "page_stage":SimpleNamespace(extraction_fingerprint=lambda _:"fingerprint"),
            "visual_evidence":SimpleNamespace(capture_identity=lambda *a:{},_capture_id=lambda _:"c"*64)}
        d={"native_only":True,"capture":{"extraction":{"retained_evidence":{"visual_settings":{},"policy_id":"test","renderer":"test"}}},
           "retrieval":{"output":{"text_contract":"multilingual_v1"}},"visual_llm":None,
           "enable_translation":False,"authorized_ocr":False,"limits":{}}
        row={"doc_id":"d"*64,"format":"pdf","source_sha256":"a"*64,"capture_id":"c"*64,"status":"LOCAL_CAPTURE_VERIFIED"}
        with patch.dict(sys.modules,modules):
            self.assertEqual(production.finish_captured(d,None,records=[json.dumps(row)]),{"SUCCESS":1})
        publish.assert_called_once()
        self.assertIsNone(publish.call_args.kwargs["enrichment"])
        self.assertTrue(publish.call_args.kwargs["protect_existing_vectors"])
        self.assertEqual(publish.call_args.kwargs["expected_capture_id"],"c"*64)
        ocr.assert_not_called()
        visual.assert_not_called()
        translate.assert_not_called()

    def test_finishing_longer_than_timeout_starts_fresh_idle_budget(self):
        wait=stream._AdmissionWait(10)
        for now in (0,10,100,1000):
            self.assertFalse(wait.observe(now,busy=True,reason="EVIDENCE_DISK_FLOOR")[0])
        self.assertFalse(wait.observe(1001,busy=False,reason="EVIDENCE_DISK_FLOOR")[0])
        self.assertFalse(wait.observe(1010,busy=False,reason="EVIDENCE_DISK_FLOOR")[0])
        self.assertTrue(wait.observe(1011,busy=False,reason="EVIDENCE_DISK_FLOOR")[0])

    def test_active_work_resets_idle_clock_and_logs_are_bounded(self):
        wait=stream._AdmissionWait(60)
        self.assertEqual(wait.observe(0,busy=False,reason="DOWNLOAD_STORAGE_BUDGET"),(False,True))
        self.assertEqual(wait.observe(1,busy=False,reason="DOWNLOAD_STORAGE_BUDGET"),(False,False))
        self.assertEqual(wait.observe(30,busy=False,reason="DOWNLOAD_STORAGE_BUDGET"),(False,True))
        self.assertFalse(wait.observe(59,busy=True,reason="PIPELINE_CAPACITY")[0])
        self.assertFalse(wait.observe(100,busy=False,reason="RESOURCE_GUARD_PAUSED")[0])
        self.assertTrue(wait.observe(160,busy=False,reason="RESOURCE_GUARD_PAUSED")[0])
        wait.reset()
        self.assertEqual(wait.observe(1000,busy=False,reason="RESOURCE_GUARD_PAUSED"),(False,True))

    def test_blocker_classification(self):
        base=dict(duplicate=False,admitted=0,capacity=2,transfers=0,download_workers=1,pending=0,limit=1,sequential=False,active=0)
        cases=[({},None),({"duplicate":True},"ACTIVE_DUPLICATE"),({"admitted":2},"PIPELINE_CAPACITY"),
               ({"transfers":1},"DOWNLOAD_SLOTS"),({"limit":0},"RESOURCE_GUARD_PAUSED"),
               ({"pending":1},"CAPTURE_SLOTS"),({"sequential":True,"active":1},"FINISHING_BARRIER")]
        for overrides,expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(stream._admission_blocker(**{**base,**overrides}),expected)

    def test_actual_spawned_worker_crash_recovery(self):
        with stream._RecyclingPool(1,None) as pool:
            dead=pool.submit(_crash)
            with self.assertRaises(BrokenProcessPool):
                dead.result(timeout=15)
            healthy=pool.retry_broken(dead,abs,-12)
            self.assertEqual(healthy.result(timeout=15),12)
            generation=pool.generation
            self.assertEqual(pool.retry_broken(dead,abs,-7).result(timeout=15),7)
            self.assertEqual(pool.generation,generation)

    def test_pool_recycling_still_drains_previous_executor(self):
        old,new=Mock(),Mock()
        with patch.object(stream._RecyclingPool,"_new",side_effect=[old,new]):
            with stream._RecyclingPool(2,1) as pool:
                pool.submit(str,1)
                pool.submit(str,2)
                old.shutdown.assert_called_once_with(wait=True)
        new.shutdown.assert_called_once_with(wait=True)

    def _simulate(self,root,*,persistent=False,crash=False,crash_budget=1,current=False):
        """Exercise the real run/remote_rows/collect loop, with synthetic external boundaries."""
        class SourceError(Exception):
            def __init__(self,code,*,systemic=False):
                super().__init__(code)
                self.code,self.systemic=code,systemic
        class StagingSpaceLow(RuntimeError):
            pass
        class Spool:
            def __init__(self):
                self.live=set()
                self.releases=0
                self.downloads=0
                self.probes=0
            def __enter__(self):return self
            def __exit__(self,*_):return False
            def reserve(self,size):
                self.probes+=1
                if persistent or (self.downloads and not finished_first.is_set() and not current and not (crash and crash_budget==0)):return None
                folder=root/str(self.probes)
                self.live.add(str(folder))
                return folder
            def download(self,row,folder,client):
                self.downloads+=1
                return {**row,"download_dir":str(folder),"local_path":str(folder/"source.pdf"),"source_sha256":row["doc_id"]}
            def release(self,row):
                self.live.remove(row["download_dir"])
                self.releases+=1
            def report(self):return {"free_bytes":100,"reserved_bytes":len(self.live),"temp_max_bytes":100,"orphan_active_bytes":0}
        class Clock:
            def __init__(self):self.now=0
            def monotonic(self):
                self.now+=1
                return self.now
        def row(n):
            return {"doc_id":str(n)*64,"format":"pdf","path":f"s3://example-bucket/{n}.pdf","source_type":"s3",
                    "source_version":{"size":1},"source_relative_path":f"{n}.pdf"}
        def capture(r,*_):
            return {"status":"LOCAL_CAPTURE_VERIFIED","capture_id":r["capture_id"],"doc_id":r["doc_id"],"source_sha256":r["source_sha256"]}
        class Pool:
            def __init__(self,*_):
                self.executor=futures.ThreadPoolExecutor(1)
                self.attempts={}
            def __enter__(self):return self
            def __exit__(self,*_):self.executor.shutdown(wait=True)
            def submit(self,fn,r,*args):
                self.attempts[r["doc_id"]]=self.attempts.get(r["doc_id"],0)+1
                if crash and r["doc_id"]=="1"*64 and self.attempts[r["doc_id"]]==1:
                    f=futures.Future();f.set_exception(BrokenProcessPool("synthetic worker death"));return f
                return self.executor.submit(fn,r,*args)
            def retry_broken(self,failed,*args):return self.submit(*args)
        def finish(d,receipt,*,records,admit,completed):
            for line in records:
                if line is None:continue
                r=json.loads(line)
                if r["doc_id"]=="1"*64:
                    # Native capture is drained; finishing is still active for
                    # multiple admission polls, past the tiny synthetic timeout.
                    time.sleep(0.65)
                    finished_first.set()
                completed(r,"SUCCESS")
        finished_first=threading.Event()
        spool=Spool()
        owners=Mock(reclaimed_bytes=0)
        owners.release.return_value="REMOVED"
        rows=[row(1),row(2)]
        receipt=root/"receipt.jsonl"
        d={"evidence":root,"receipts":root,"inventory":None,"overlap_enrichment":True,"batch":{"workers":1,"receipt_flush_every":1,"authorized_docx_derivatives":False,"capture_crash_retries":crash_budget},
           "limits":{"preflight_min_free_gib":1,"finish_workers":1,"retain_failed_evidence":True},"capture":{},"retrieval":{},"docx":{},"enable_translation":False,
           "source_config":{"type":"s3","download_workers":1,"admission_timeout_seconds":2}}
        modules={
            "production":SimpleNamespace(finish_captured=finish,_overlap_batch=lambda d:(dict(d["batch"]),1),_enrichment_admission=lambda _:None,source_completion_audit=lambda *a,**k:{"mechanical_proof_current":True}),
            "retention_batch":SimpleNamespace(iter_source_files=None,iter_inventory=None,_expired=lambda *a:False,_receipt=lambda r,status,**fields:{"status":status,**fields},capture_one=capture),
            "page_stage":SimpleNamespace(require_initialized=lambda _:None),
            "visual_evidence":SimpleNamespace(check_staging_space=lambda *a:None,StagingSpaceLow=StagingSpaceLow),
            "evidence_lifecycle":SimpleNamespace(validate_isolation=lambda *a,**k:None),
            "source_intake":SimpleNamespace(iter_source_rows=lambda *a,**k:iter(rows),SourceError=SourceError,inspect_remote=lambda r,c:r,init_reference_store=lambda _:None,record_reference=lambda *a:None),
            "source_spool":SimpleNamespace(DownloadSpool=lambda *a,**k:spool),
            "s3_crawler":SimpleNamespace(make_source_client=lambda _:Mock()),
            "psycopg2":SimpleNamespace(OperationalError=type("OperationalError",(Exception,),{}),InterfaceError=type("InterfaceError",(Exception,),{})),
        }
        with ExitStack() as stack:
            stack.enter_context(patch.dict(sys.modules,modules))
            for key,value in {"_RecyclingPool":Pool,"EvidenceOwners":lambda _:owners,"identity":lambda d,r:{"capture_id":r["doc_id"]},"semantics":lambda _:"unchanged","_checkpoint":lambda d,r,s: ({**r,"capture_id":r["doc_id"],"source_sha256":r["doc_id"]},"COMPLETE") if current and r["doc_id"]=="1"*64 else None,"_mark_path":lambda *a,**k:None,"time":Clock()}.items():
                stack.enter_context(patch.object(stream,key,value))
            with self.assertLogs(stream.LOG,level="INFO") as logs:
                if persistent:
                    with self.assertRaisesRegex(SourceError,"SOURCE_ADMISSION_TIMEOUT"):
                        stream.run(d,receipt,policy="test")
                    result=None
                else:
                    result=stream.run(d,receipt,policy="test")
        return result,[json.loads(l) for l in receipt.read_text().splitlines()],spool,logs.output

    def test_real_coordinator_finishing_backpressure_recovers(self):
        with tempfile.TemporaryDirectory() as tmp:
            result,rows,spool,logs=self._simulate(Path(tmp))
        self.assertEqual((result["successful"],result["failed"]),(2,0))
        self.assertTrue(result["all_documents_accounted"])
        self.assertEqual(spool.releases,2)
        self.assertFalse(spool.live)
        self.assertTrue(any("WAITING" in log and "DOWNLOAD_STORAGE_BUDGET" in log for log in logs))
        self.assertFalse(any("STALLED" in log for log in logs))

    def test_real_coordinator_persistent_idle_pressure_fails_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            _,rows,spool,logs=self._simulate(Path(tmp),persistent=True)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["status"],"SOURCE_ADMISSION_TIMEOUT")
        self.assertEqual(rows[0]["admission_reason"],"DOWNLOAD_STORAGE_BUDGET")
        self.assertEqual(spool.downloads,0)
        self.assertTrue(any("STALLED" in log for log in logs))

    def test_real_coordinator_retries_crash_without_redownload(self):
        with tempfile.TemporaryDirectory() as tmp:
            result,rows,spool,logs=self._simulate(Path(tmp),crash=True)
        self.assertEqual((result["successful"],result["failed"]),(2,0))
        self.assertEqual(spool.downloads,2)
        self.assertEqual(spool.releases,2)
        self.assertEqual(rows[0]["capture_crash_retries"],1)
        self.assertTrue(any("Capture worker crashed" in log for log in logs))

    def test_crash_retry_disabled_isolates_document_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            result,rows,spool,logs=self._simulate(Path(tmp),crash=True,crash_budget=0)
        self.assertEqual((result["successful"],result["failed"]),(1,1))
        self.assertEqual(rows[0]["error_type"],"CAPTURE_WORKER_CRASH")
        self.assertEqual(spool.downloads,2)
        self.assertEqual(spool.releases,2)

    def test_current_checkpoint_is_skipped_without_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            result,rows,spool,logs=self._simulate(Path(tmp),current=True)
        self.assertEqual((result["successful"],result["skipped"],result["failed"]),(1,1,0))
        self.assertEqual(spool.downloads,1)
        self.assertEqual(spool.releases,1)
        self.assertEqual(rows[0]["publication_status"],"SKIPPED")


if __name__=="__main__":unittest.main()
