"""Streaming production intake using the existing native process and finish pools.

The only admission window is derived from worker budgets, never corpus size.
PostgreSQL publications are the checkpoints. A small on-disk owner journal
protects shared content-addressed temporary evidence across failures/restarts.
"""
from __future__ import annotations

import concurrent.futures as futures
from concurrent.futures.process import BrokenProcessPool
from collections import Counter, defaultdict
import contextlib
import hashlib
import json
import logging
import multiprocessing
import os
from pathlib import Path
import queue
import shutil
import stat
import threading
import time

LOG=logging.getLogger(__name__)
DONE=object()


class _AdmissionWait:
    """Expire only an uninterrupted idle resource stall, never useful in-flight work."""
    def __init__(self,timeout):
        self.timeout=timeout
        self.reset()

    def reset(self):
        self.started=self.idle_since=self.last_log=self.last_reason=None

    def observe(self,now,*,busy,reason):
        if self.started is None:
            self.started=now
        if busy:
            self.idle_since=None
        elif self.idle_since is None:
            self.idle_since=now
        expired=self.idle_since is not None and now-self.idle_since>=self.timeout
        log_due=(self.last_log is None or reason!=self.last_reason
                 or now-self.last_log>=30 or expired)
        if log_due:
            self.last_log,self.last_reason=now,reason
        return expired,log_due


def _admission_blocker(*,duplicate,admitted,capacity,transfers,download_workers,pending,limit,sequential,active):
    if duplicate:
        return "ACTIVE_DUPLICATE"
    if admitted>=capacity:
        return "PIPELINE_CAPACITY"
    if transfers>=download_workers:
        return "DOWNLOAD_SLOTS"
    if limit==0:
        return "RESOURCE_GUARD_PAUSED"
    if pending+transfers>=limit:
        return "CAPTURE_SLOTS"
    if sequential and not pending and active:
        return "FINISHING_BARRIER"
    return None


class _RecyclingPool:
    """Drain the old process pool before replacing it; no overlapping worker budgets."""
    def __init__(self,workers,recycle_after):
        self.workers,self.recycle_after=workers,recycle_after
        self.submitted=0
        self.generation=0
        self.pool=self._new()

    def _new(self):
        return futures.ProcessPoolExecutor(max_workers=self.workers,mp_context=multiprocessing.get_context("spawn"))

    def _replace(self):
        self.pool.shutdown(wait=True)
        self.pool=self._new()
        self.generation+=1
        self.submitted=0

    def submit(self,*args,**kwargs):
        if self.recycle_after and self.submitted>=self.recycle_after:
            self._replace()
        try:
            future=self.pool.submit(*args,**kwargs)
        except BrokenProcessPool:
            LOG.warning("Capture pool unavailable at submission; replacing it")
            self._replace()
            future=self.pool.submit(*args,**kwargs)
        self.submitted+=1
        future._capture_pool_generation=self.generation
        return future

    def retry_broken(self,failed,*args,**kwargs):
        # Several futures can fail together. Never replace a healthy successor
        # merely because another future from the old generation failed.
        if failed._capture_pool_generation==self.generation:
            self._replace()
        return self.submit(*args,**kwargs)

    def __enter__(self):
        return self

    def __exit__(self,*exc):
        self.pool.shutdown(wait=True)
        return False


def _hash(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(",",":"),ensure_ascii=False).encode()).hexdigest()


def identity(d,row):
    from visual_evidence import capture_identity,_capture_id,_source_state,digest_file,_json_bytes,_sha
    from docx_evidence import SCHEMA
    remote=row.get("source_type") in ("s3","postgres")
    if remote:
        source=row["source_sha256"]
        fmt=row["format"]
        doc=row["doc_id"]
        resolved=row["path"]
        relative=row["source_relative_path"]
    else:
        path=Path(row["path"])
        root=d["source"].resolve(strict=True)
        resolved=path.resolve(strict=True)
        if path.is_symlink() or not resolved.is_file() or not resolved.is_relative_to(root):
            raise ValueError("Source outside configured tree or not a regular file")
        state=_source_state(resolved)
        source=digest_file(resolved)
        if _source_state(resolved)!=state or row.get("source_sha256",source)!=source:
            raise ValueError("Source version changed or inventory hash mismatch")
        fmt=path.suffix.lower()[1:]
        doc=hashlib.sha256(str(resolved).encode()).hexdigest()
        relative=resolved.relative_to(root).as_posix()
    retained=d["capture"]["extraction"]["retained_evidence"]
    if fmt=="pdf":
        cid=_capture_id(capture_identity(source,retained["visual_settings"],retained["policy_id"],retained["renderer"]))
    else:
        if not remote:
            doc="docx:"+doc
        cid=_sha(_json_bytes({"schema":SCHEMA,"source_docx_sha256":source,"policy_id":retained["policy_id"]}))
    return {"path":str(resolved),"format":fmt,"doc_id":doc,"source_sha256":source,"capture_id":cid,
            "source_relative_path":relative}


def semantics(d):
    from page_stage import extraction_fingerprint
    from deferred_ocr import ocr_fingerprint,settings
    return _hash({"version":1,**({"mode":"native_only"} if d.get("native_only") else {}),"retrieval":d["retrieval"]["_fingerprint"],
                  "native":extraction_fingerprint(d["capture"]),
                  "ocr":ocr_fingerprint(settings(d["capture"])),
                  "visual_model":d["visual_llm"][0] if d["visual_llm"] else None,
                  "docx":d["docx"]})


class EvidenceOwners:
    """One small journal per unresolved capture, shared across dataset owners.

    Called under the exclusive evidence-root session. Register BEFORE a worker
    can write. Keep failed owners durable. Never adopt unknown preexisting
    directories for deletion. No root-wide scan or corpus-sized owner map.
    """
    def __init__(self,d):
        self.root=d["evidence"].resolve(strict=True)
        self.receipts=d["receipts"].resolve(strict=True)
        root_state=self.root.stat()
        self.journal=self.receipts/".stream-owners"/_hash([str(self.root),root_state.st_dev,root_state.st_ino])
        self.dataset=d["retrieval"]["_fingerprint"]
        self.lock=threading.RLock()
        self.reclaimed_bytes=0

    def paths(self,row):
        cid=row["capture_id"]
        if len(cid)!=64 or any(c not in "0123456789abcdef" for c in cid):
            raise ValueError("Invalid capture ID")
        fmt=row["format"]
        if fmt not in ("pdf","docx"):
            raise ValueError("Invalid capture format")
        rel=Path(cid[:2],cid) if fmt=="pdf" else Path("docx",cid[:2],cid)
        folder=self.journal/fmt/cid
        owner=folder/(_hash([self.dataset,row["doc_id"]])+".json")
        return self.root/rel,folder,owner

    @staticmethod
    def _sync(path):
        from evidence_lifecycle import _sync_dir
        _sync_dir(path)

    @staticmethod
    def _validate_path(path,root):
        for parent in (path,*path.parents):
            if parent==root:
                break
            if parent.is_symlink():
                raise ValueError("Symlink in capture or ownership path")
            if parent.exists() and (not parent.is_dir() or parent.stat().st_dev!=root.stat().st_dev):
                raise ValueError("Unsafe directory or foreign filesystem")
        else:
            raise ValueError("Path outside managed root")

    def register(self,row):
        from visual_evidence import _write_once
        target,folder,owner=self.paths(row)
        with self.lock:
            self._validate_path(target,self.root)
            self._validate_path(folder,self.receipts)
            if not folder.exists():
                # A preexisting untracked capture might belong to a previous
                # workflow or dataset. It is reusable, but not ours to delete.
                folder.mkdir(parents=True)
                for parent in (folder,*folder.parents):
                    if parent==self.receipts:
                        break
                    self._sync(parent.parent)
                if not target.exists() and not target.is_symlink():
                    _write_once(folder/"managed",b"stream-created capture")
                    self._sync(folder)
            if folder.is_symlink() or owner.is_symlink():
                raise ValueError("Unsafe ownership journal")
            _write_once(owner,json.dumps({"dataset":self.dataset,"doc_id":row["doc_id"],
                                          "source_sha256":row["source_sha256"]},sort_keys=True).encode())
            self._sync(folder)

    def release(self,row):
        """Release managed evidence after verified publication or failed work stops."""
        target,folder,owner=self.paths(row)
        with self.lock:
            self._validate_path(target,self.root)
            self._validate_path(folder,self.receipts)
            if not folder.exists():
                return "NOT_TRACKED"
            if folder.is_symlink() or owner.is_symlink():
                raise ValueError("Unsafe ownership journal")
            # Remove only this completed owner. Other failed/active owners
            # remain; a later successful retry can release its own marker.
            if owner.exists():
                owner.unlink()
                self._sync(folder)
            managed=folder/"managed"
            if not managed.is_file() or managed.is_symlink():
                return "RETAINED_SHARED_OR_UNMANAGED"
            with os.scandir(folder) as entries:
                if any(e.name!="managed" for e in entries):
                    return "RETAINED_SHARED_OR_UNMANAGED"
            # An empty journal means all known owners passed. It remains
            # until unlink finishes, allowing recovery after an interruption.
            if target.exists() or target.is_symlink():
                if not shutil.rmtree.avoids_symlink_attacks:
                    raise RuntimeError("Safe fd-relative cleanup unavailable")
                if target.is_symlink() or not target.is_dir():
                    raise ValueError("Invalid capture directory")
                if any(p.is_symlink() for p in target.parents if p!=self.root and self.root in p.parents):
                    raise ValueError("Symlink in evidence path")
                device=self.root.stat().st_dev
                if target.stat().st_dev!=device:
                    raise ValueError("Foreign filesystem at capture root")
                def fail(exc):
                    raise exc
                reclaimed=0
                for base,dirs,files in os.walk(target,followlinks=False,onerror=fail):
                    for name in dirs+files:
                        info=(Path(base)/name).lstat()
                        if (info.st_dev!=device or stat.S_ISLNK(info.st_mode)
                                or not (stat.S_ISDIR(info.st_mode) or
                                        (stat.S_ISREG(info.st_mode) and info.st_nlink==1 and Path(name).suffix in (".json",".png",".bin",".tmp")))):
                            raise ValueError("Unsafe capture contents")
                        if stat.S_ISREG(info.st_mode):
                            reclaimed+=info.st_size
                fd=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                try:
                    shutil.rmtree(target.name,dir_fd=fd)
                    os.fsync(fd)
                    self.reclaimed_bytes+=reclaimed
                finally:
                    os.close(fd)
            managed.unlink()
            folder.rmdir()
            self._sync(folder.parent)
            return "REMOVED"


def _checkpoint(d,row,semantic):
    """Read the current publication, not a path/mtime-only checkpoint."""
    from db import get_conn
    from reuse_materialize import identifiers
    n=identifiers(d["retrieval"])
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT s.source_binding,s.translation_state,c.document_metadata
                FROM {n['status']} s JOIN {n['table']} c ON c.doc_id=s.doc_id AND c.chunk_index=0
                WHERE s.doc_id=%s AND s.profile_hash=%s""",(row["doc_id"],d["retrieval"]["_fingerprint"]))
            found=cur.fetchone()
    finally:
        conn.rollback()
        conn.close()
    if not found:
        return None
    binding,state,metadata=found
    if not isinstance(binding,dict) or not isinstance(metadata,dict) or metadata.get("ingestion_checkpoint")!=semantic:
        return None
    if row.get("source_type") in ("s3","postgres"):
        version=row["source_version"]
        previous=metadata.get("source_version") or {}
        if any(previous.get(k)!=version.get(k) for k in ("etag","size","last_modified")):
            return None
        if version.get("version_id") and version["version_id"]!=previous.get("version_id"):
            return None
        if not binding.get("source_sha256") or not binding.get("capture_id"):
            return None
        if row.get("source_sha256",binding["source_sha256"])!=binding["source_sha256"]:
            return None
        row={**row,"source_sha256":binding["source_sha256"],"capture_id":binding["capture_id"],
             "source_version":{**version,"version_id":version.get("version_id") or previous.get("version_id")}}
    elif (binding.get("source_sha256")!=row["source_sha256"]
            or binding.get("capture_id")!=row["capture_id"]
            or metadata.get("source_relative_path")!=row["source_relative_path"]):
        return None
    candidate={**row,"status":"LOCAL_CAPTURE_VERIFIED","local_content_verified":True,
               "pages":binding.get("physical_pages")}
    from production import source_completion_audit
    if not source_completion_audit(d,candidate,text_only=True)["mechanical_proof_current"]:
        return None
    return candidate,state


def _mark_path(d,row,semantic,*,complete):
    """Store source hierarchy and checkpoint in existing retrieval metadata."""
    from db import get_conn
    from reuse_materialize import identifiers
    n=identifiers(d["retrieval"])
    metadata={"source_relative_path":row["source_relative_path"],"source_format":row["format"],
              "ingestion_checkpoint":semantic if complete else None,
              "ingestion_mode":"native_only" if d.get("native_only") else "full",
              "ocr_visual_status":"NOT_REQUESTED" if d.get("native_only") else ("PROCESSED" if complete else "REVIEW_REQUIRED"),
              "source_type":row.get("source_type","nas"),"canonical_source_uri":row["path"]}
    for field in ("source_version","source_table","r_object_id","reference_id","inventory_row_id"):
        if field in row:
            metadata[field]=row[field]
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""UPDATE {n['table']} c SET document_metadata=c.document_metadata||%s::jsonb,
                file_path=%s FROM {n['status']} s WHERE c.doc_id=s.doc_id AND s.doc_id=%s
                AND s.profile_hash=%s AND s.source_binding->>'source_sha256'=%s
                AND s.source_binding->>'capture_id'=%s""",
                (json.dumps(metadata),row["path"],row["doc_id"],d["retrieval"]["_fingerprint"],
                 row["source_sha256"],row["capture_id"]))
            if complete and not cur.rowcount:
                raise ValueError("Publication changed before checkpoint")
        conn.commit()
    finally:
        conn.rollback()
        conn.close()


def run(d,receipt,*,policy,published=None):
    from ingestion_control import stop_requested
    stop_seen=False

    def stopping():
        nonlocal stop_seen
        if not stop_seen and stop_requested():
            stop_seen=True
            LOG.warning("Graceful stop requested: stop source admission and drain accepted work")
        return stop_seen

    from production import finish_captured,_overlap_batch,_enrichment_admission,source_completion_audit
    from retention_batch import iter_source_files,iter_inventory,_expired,_receipt,capture_one
    from page_stage import require_initialized
    from visual_evidence import check_staging_space,StagingSpaceLow
    from evidence_lifecycle import validate_isolation
    validate_isolation(d,policy,fresh=False,text_only=True)
    # Always bound the handoff: even when legacy overlap_enrichment was off,
    # stream to finish rather than staging the entire corpus.
    native_only=d.get("native_only",False)
    if d["overlap_enrichment"] and not native_only:
        try:
            cfg,readers=_overlap_batch(d)
        except ValueError:
            cfg,readers=dict(d["batch"]),0
    else:
        cfg,readers=dict(d["batch"]),0
    cfg["staging_min_free_gib"]=cfg.get("staging_min_free_gib") or d["limits"]["preflight_min_free_gib"]
    floor=cfg["staging_min_free_gib"]*1024**3
    n=require_initialized(d["capture"])
    checkpoint=semantics(d)
    owners=EvidenceOwners(d)
    guard=None
    if cfg.get("resource_guard"):
        from resource_guard import ResourceGuard
        guard=ResourceGuard(cfg["resource_guard"],cfg["workers"])
    # Capture + finishing document slots include every queued receipt.
    capacity=cfg["workers"]+d["limits"]["finish_workers"]
    active=set()
    pending={}
    sequential=not bool(readers or native_only)
    capture_buffer=[]
    inbox=queue.Queue(maxsize=capacity)
    condition=threading.Condition()
    counts=Counter()
    by_format=defaultdict(Counter)
    outcomes=Counter()
    retrieval=Counter()
    disposal=Counter()
    started=time.monotonic()
    peak=0
    source_config=d.get("source_config",{"type":"nas"})
    remote=source_config["type"]!="nas"
    root=d["source"].resolve(strict=True) if not remote else None
    from source_intake import iter_source_rows,SourceError,inspect_remote,init_reference_store,record_reference
    from source_spool import DownloadSpool
    spool=None
    if source_config["type"]=="postgres":
        if native_only:
            from source_intake import require_reference_store
            require_reference_store(d["retrieval"])
        else:
            init_reference_store(d["retrieval"])
    active_docs=set()
    receipt=Path(receipt)
    with receipt.open("x",encoding="utf-8") as output:
        def account(row,result,final,*,capture_status=None,cleanup=None,release_active=True,write_reference=True):
            nonlocal peak
            if write_reference and source_config["type"]=="postgres":
                record_reference(d["retrieval"],row,final,result)
            fmt=row.get("format") or Path(row["path"]).suffix.lower()[1:]
            with condition:
                record={**result,"format":fmt,"publication_status":final,
                        "ingestion_mode":"native_only" if native_only else "full",
                        "ocr_visual_status":"NOT_REQUESTED" if native_only else ("PROCESSED" if final in ("SUCCESS","SKIPPED") else "REVIEW_REQUIRED")}
                if row.get("doc_id"):
                    record.update(doc_id=row["doc_id"],capture_id=row.get("capture_id"),
                                  source_sha256=row.get("source_sha256"))
                for field in ("source_type","source_table","reference_id","inventory_row_id","inventory_row_number","source_error"):
                    if field in row:
                        record[field]=row[field]
                if cleanup:
                    record["temporary_evidence"]=cleanup
                    disposal[cleanup]+=1
                output.write(json.dumps(record,sort_keys=True,ensure_ascii=True,allow_nan=False)+"\n")
                output.flush()
                # Durable checkpoint/audit record before another admission.
                os.fsync(output.fileno())
                outcomes[capture_status or result["status"]]+=1
                counts["processed"]+=1
                by_format[fmt]["processed"]+=1
                key={"SUCCESS":"successful","SKIPPED":"skipped","INVALID":"invalid","UNSUPPORTED":"unsupported",
                     "OCR_RETRY_DEFERRED":"deferred","STOP_DEFERRED":"deferred"}.get(final,"failed")
                counts[key]+=1
                by_format[fmt][key]+=1
                if release_active and row.get("capture_id"):
                    active_docs.discard(row.get("doc_id"))
                if counts["processed"]%cfg["receipt_flush_every"]==0:
                    LOG.info("stream progress discovered=%s processed=%s successful=%s skipped=%s invalid=%s unsupported=%s failed=%s deferred=%s active=%s",
                             counts["discovered"],counts["processed"],counts["successful"],counts["skipped"],counts["invalid"],counts["unsupported"],counts["failed"],counts["deferred"],len(active))
                if capture_status in ("LOCAL_CAPTURE_VERIFIED","SKIPPED_CURRENT_PUBLICATION"):
                    retrieval[final]+=1
                if release_active:
                    active.discard((fmt,row.get("capture_id")))
                condition.notify_all()

        def defer_unadmitted(row,folder=None):
            # A lookahead row has no evidence owner. Do not release another
            # active document's ownership or overwrite a prior source outcome.
            if spool is not None:
                download_dir=folder or row.get("download_dir")
                if download_dir:
                    spool.release({"download_dir":str(download_dir)})
            account(row,_receipt(row,"NOT_ADMITTED_STOP_REQUESTED"),"STOP_DEFERRED",
                    release_active=False,write_reference=False)

        def dispose_failed(row):
            if d["limits"].get("retain_failed_evidence",False) or d["limits"].get("retain_capture_evidence",False):
                return "RETAINED_FOR_RETRY"
            try:
                return "FAILED_"+owners.release(row)
            except (OSError,ValueError,RuntimeError) as exc:
                LOG.error("Failed derivative cleanup doc=%s code=%s",row["doc_id"][:12],type(exc).__name__)
                return "FAILED_CLEANUP_REQUIRES_REVIEW"

        def complete(row,final):
            cleanup=None
            try:
                if final in ("SUCCESS","SKIPPED"):
                    proof=source_completion_audit(d,row,text_only=True)
                    if not proof["mechanical_proof_current"]:
                        final="PUBLICATION_PROOF_FAILED"
                    else:
                        _mark_path(d,row,checkpoint,complete=True)
                        cleanup=("RETAINED_BY_POLICY" if d["limits"].get("retain_capture_evidence",False) else owners.release(row))
                        if published is not None:
                            published(row["doc_id"])
                elif final=="REVIEW_REQUIRED":
                    _mark_path(d,row,checkpoint,complete=False)
            except Exception as exc:
                LOG.error("Completion/cleanup failed doc=%s code=%s",row["doc_id"][:12],type(exc).__name__)
                final="COMPLETION_FAILED"
            if final not in ("SUCCESS","SKIPPED") and cleanup is None:
                cleanup=dispose_failed(row)
            account(row,{k:v for k,v in row.items() if not k.startswith("_") and k not in ("path","source_relative_path","translate_existing","local_path","download_dir","file_name","r_object_id")},
                    final,capture_status=row.get("capture_status","LOCAL_CAPTURE_VERIFIED"),cleanup=cleanup)

        def records():
            while True:
                try:
                    row=inbox.get(timeout=.2)
                except queue.Empty:
                    yield None
                    continue
                if row is DONE:
                    return
                yield json.dumps(row)

        def discovery_error(exc):
            LOG.error("Directory discovery error: %s",type(exc).__name__)
            counts["discovery_errors"]+=1

        def collect(timeout=None):
            if not pending:
                return
            done,_=futures.wait(pending,timeout=timeout,return_when=futures.FIRST_COMPLETED)
            for future in done:
                row=pending.pop(future)
                try:
                    result=future.result()
                except BrokenProcessPool:
                    attempts=row.get("_capture_crash_retries",0)
                    if attempts<cfg.get("capture_crash_retries",1) and not _expired(row,cfg):
                        row={**row,"_capture_crash_retries":attempts+1}
                        LOG.warning("Capture worker crashed doc=%s; retry=%s from verified checkpoints",row["doc_id"][:12],attempts+1)
                        try:
                            replacement=pool.retry_broken(future,capture_one,row,d["capture"],n,d["docx"],cfg)
                        except BrokenProcessPool:
                            result=_receipt(row,"FAILED",error_type="CAPTURE_POOL_UNAVAILABLE")
                        else:
                            pending[replacement]=row
                            continue  # keep the spool lease and evidence owner until retry finishes
                    else:
                        result=_receipt(row,"FAILED",error_type="CAPTURE_WORKER_CRASH")
                except Exception as exc:
                    result=_receipt(row,"FAILED",error_type=type(exc).__name__)
                if row.get("_capture_crash_retries"):
                    result={**result,"capture_crash_retries":row["_capture_crash_retries"]}
                if spool is not None:
                    spool.release(row)
                    row={k:v for k,v in row.items() if k not in ("local_path","download_dir")}
                if (result["status"]=="LOCAL_CAPTURE_VERIFIED" and result.get("capture_id")==row["capture_id"]
                        and result.get("doc_id")==row["doc_id"] and result.get("source_sha256")==row["source_sha256"]):
                    ready={**result,**row,"status":"LOCAL_CAPTURE_VERIFIED"}
                    if sequential:
                        capture_buffer.append(ready)
                    else:
                        send(ready)
                else:
                    account(row,result,"FAILED",cleanup=dispose_failed(row))
            if not pending and capture_buffer:
                for ready in capture_buffer:
                    send(ready)
                capture_buffer.clear()

        with contextlib.ExitStack() as stack:
            if remote:
                spool=stack.enter_context(DownloadSpool(source_config,floor=floor,excluded=(d["evidence"],d["receipts"])))
                from s3_crawler import make_source_client
                client=make_source_client(source_config)
                stack.callback(client.close)
            else:
                client=None
            source_rows=iter_inventory(stack.enter_context(d["inventory"].open("rb")),cfg) if d["inventory"] else (
                iter_source_rows(source_config,root=root,on_error=discovery_error,client=client))
            if hasattr(source_rows,"close"):
                stack.callback(source_rows.close)
            fin=stack.enter_context(futures.ThreadPoolExecutor(max_workers=1))
            finished=fin.submit(finish_captured,d,receipt,records=records(),admit=_enrichment_admission(cfg),completed=complete)
            pool=stack.enter_context(_RecyclingPool(cfg["workers"],cfg.get("pool_recycle_documents")))
            def send(row):
                while not finished.done():
                    try:
                        inbox.put(row,timeout=.2)
                        return
                    except queue.Full:
                        pass
                finished.result()
                raise RuntimeError("Finishing coordinator stopped before handoff")

            def progress():
                if finished.done():
                    finished.result()
                    raise RuntimeError("Finishing coordinator stopped before discovery completed")
                if pending:
                    collect(.2)
                else:
                    with condition:
                        condition.wait(.2)

            shard_count=d["limits"].get("shard_count",1)
            shard_index=d["limits"].get("shard_index",0)

            def checked_entries():
                for entry in source_rows:
                    if stopping():
                        return
                    if shard_count>1 and int(hashlib.sha256(str(entry["path"]).encode()).hexdigest()[:12],16)%shard_count!=shard_index:
                        continue
                    fmt=entry.get("format") or Path(entry["path"]).suffix.lower()[1:]
                    with condition:
                        counts["discovered"]+=1
                        by_format[fmt]["discovered"]+=1
                    if entry.get("source_error"):
                        error=entry["source_error"]
                        final="UNSUPPORTED" if error in ("UNSUPPORTED_FORMAT","SOURCE_DIRECTORY_MARKER") else "INVALID"
                        account(entry,_receipt(entry,error),final)
                        continue
                    if _expired(entry,cfg):
                        account(entry,_receipt(entry,"NOT_ADMITTED_DEADLINE"),"FAILED")
                        continue
                    if fmt=="docx" and not cfg["authorized_docx_derivatives"]:
                        account(entry,_receipt(entry,"NOT_ADMITTED_DOCX_POLICY"),"FAILED")
                        continue
                    yield entry

            def local_rows():
                for entry in checked_entries():
                    try:
                        row={**entry,**identity(d,entry)}
                    except (OSError,ValueError) as exc:
                        account(entry,_receipt(entry,"FAILED",error_type=type(exc).__name__),"FAILED")
                        continue
                    yield row,None

            def remote_rows(executor):
                """One lookahead descriptor, reserved download slots, no corpus queue.
                Native/finish ownership stays in the existing coordinator.
                """
                nonlocal peak
                entries=iter(checked_entries())
                transfers={}
                transferring_docs=set()
                waiting=None
                exhausted=False
                wait=_AdmissionWait(source_config["admission_timeout_seconds"])
                # Bound expensive storage/checkpoint probes without slowing the healthy path.
                probe_interval=min(source_config["admission_timeout_seconds"],
                                   (cfg.get("resource_guard") or {}).get("poll_seconds",5))
                next_probe=0
                storage_reason=None

                def fetch(entry,folder):
                    row=spool.download(entry,folder,client)
                    return {**row,**identity(d,row)}

                def failure(entry,exc,folder=None,**details):
                    if folder is not None:
                        spool.release({"download_dir":str(folder)})
                    code=exc.code if isinstance(exc,SourceError) else type(exc).__name__
                    account(entry,_receipt(entry,code,**details),"FAILED")
                    from psycopg2 import OperationalError,InterfaceError
                    if (isinstance(exc,SourceError) and exc.systemic) or isinstance(exc,(OperationalError,InterfaceError,TimeoutError)):
                        raise exc

                try:
                    while transfers or waiting is not None or not exhausted:
                        if stopping():
                            break
                        # Fill available native reservations first, up to the
                        # configured network pool. A download occupies a native
                        # slot and a pipeline slot until handed to capture.
                        if waiting is None and not exhausted and len(transfers)<source_config["download_workers"]:
                            try:
                                waiting=next(entries)
                                wait.reset()
                                next_probe=0
                                storage_reason=None
                            except StopIteration:
                                exhausted=True
                        if stopping():
                            break
                        reason=None
                        if waiting is not None:
                            with condition:
                                blocked=waiting["doc_id"] in active_docs or waiting["doc_id"] in transferring_docs
                                active_count=len(active)
                            limit=guard.poll() if guard else cfg["workers"]
                            reason=_admission_blocker(duplicate=blocked,admitted=active_count+len(transfers),
                                capacity=capacity,transfers=len(transfers),download_workers=source_config["download_workers"],
                                pending=len(pending),limit=limit,sequential=sequential,active=active_count)
                            if reason is None and time.monotonic()<next_probe:
                                reason=storage_reason or "RESOURCE_RECHECK"
                            if reason is None:
                                entry=waiting
                                folder=None
                                try:
                                    entry=inspect_remote(entry,client)
                                    waiting=entry
                                    current=_checkpoint(d,entry,checkpoint)
                                    if stopping():
                                        break
                                    if current is not None:
                                        waiting=None
                                        yield current[0],current
                                        continue
                                    try:
                                        reason="EVIDENCE_DISK_FLOOR"
                                        check_staging_space(d["evidence"],floor)
                                        reason="RECEIPT_DISK_FLOOR"
                                        check_staging_space(receipt.parent,floor)
                                        reason="DOWNLOAD_STORAGE_BUDGET"
                                        folder=spool.reserve(entry["source_version"]["size"])
                                    except StagingSpaceLow:
                                        folder=None
                                    if folder is None:
                                        storage_reason=reason
                                        next_probe=time.monotonic()+probe_interval
                                    if folder is not None:
                                        transfers[executor.submit(fetch,entry,folder)]=(entry,folder)
                                        transferring_docs.add(entry["doc_id"])
                                        with condition:
                                            peak=max(peak,len(active)+len(transfers))
                                        waiting=None
                                        continue
                                except Exception as exc:
                                    waiting=None
                                    failure(entry,exc,folder)
                                    continue
                        done=[f for f in transfers if f.done()]
                        if done:
                            for future in done:
                                entry,folder=transfers.pop(future)
                                transferring_docs.remove(entry["doc_id"])
                                try:
                                    row=future.result()
                                except Exception as exc:
                                    failure(entry,exc,folder)
                                    continue
                                yield row,None
                            wait.reset()
                            next_probe=0
                            continue
                        if waiting is not None:
                            with condition:
                                active_count=len(active)
                            busy=bool(active_count or transfers or pending)
                            now=time.monotonic()
                            expired,log_due=wait.observe(now,busy=busy,reason=reason)
                            if log_due:
                                def free_bytes(path):
                                    try:
                                        return shutil.disk_usage(path).free
                                    except OSError:
                                        return None
                                try:
                                    storage=spool.report()
                                except OSError:
                                    storage={}
                                LOG.warning("source admission %s reason=%s waited_seconds=%.1f idle_seconds=%.1f "
                                    "active=%s capture_pending=%s downloads=%s capture_limit=%s guard=%s "
                                    "evidence_free_bytes=%s receipt_free_bytes=%s spool_free_bytes=%s "
                                    "reserved_bytes=%s orphan_bytes=%s spool_budget_bytes=%s floor_bytes=%s object_bytes=%s guard_metrics=%s",
                                    "STALLED" if expired else "WAITING",reason,now-wait.started,
                                    0 if wait.idle_since is None else now-wait.idle_since,
                                    active_count,len(pending),len(transfers),limit,guard.last_reason if guard else "DISABLED",
                                    free_bytes(d["evidence"]),free_bytes(receipt.parent),storage.get("free_bytes"),
                                    storage.get("reserved_bytes"),storage.get("orphan_active_bytes"),storage.get("temp_max_bytes"),floor,
                                    waiting.get("source_version",{}).get("size"),getattr(guard,"last_measurement",{}))
                            if expired:
                                entry,waiting=waiting,None
                                failure(entry,SourceError("SOURCE_ADMISSION_TIMEOUT",systemic=True),admission_reason=reason)
                        if transfers or pending or waiting is not None:
                            progress()
                finally:
                    # Cancel queued network work, drain active GETs before
                    # releasing their leases. Account every admitted input.
                    for future,(entry,folder) in transfers.items():
                        future.cancel()
                        try:
                            future.result()
                        except Exception:
                            pass
                        if stopping():
                            defer_unadmitted(entry,folder)
                        else:
                            spool.release({"download_dir":str(folder)})
                            account(entry,_receipt(entry,"NOT_ADMITTED_INTERRUPTED"),"FAILED",
                                    release_active=False)
                    if waiting is not None:
                        if stopping():
                            defer_unadmitted(waiting)
                        else:
                            account(waiting,_receipt(waiting,"NOT_ADMITTED_INTERRUPTED"),"FAILED",
                                    release_active=False)

            prepared=remote_rows(stack.enter_context(futures.ThreadPoolExecutor(
                max_workers=source_config["download_workers"],thread_name_prefix="source-get"))) if remote else local_rows()
            try:
                for row,current in prepared:
                    fmt=row["format"]
                    key=(fmt,row["capture_id"])
                    # Same-byte files may share capture paths; serialize
                    # their admission through publication and cleanup.
                    while (key in active or len(active)>=capacity) and not stopping():
                        progress()
                    if stopping():
                        defer_unadmitted(row)
                        break
                    if current is None and not remote:
                        current=_checkpoint(d,row,checkpoint)
                    if stopping():
                        defer_unadmitted(row)
                        break
                    if current is not None:
                        candidate,state=current
                        if spool is not None and row.get("download_dir"):
                            spool.release(row)
                            candidate={k:v for k,v in candidate.items() if k not in ("download_dir","local_path")}
                        if not d["enable_translation"] or state=="COMPLETE":
                            with condition:
                                active.add(key)
                            # No recapture or provider call on a current DB publication.
                            candidate.update(status="SKIPPED_CURRENT_PUBLICATION",capture_status="SKIPPED_CURRENT_PUBLICATION")
                            try:
                                if remote:
                                    _mark_path(d,candidate,checkpoint,complete=True)
                                cleanup=("RETAINED_BY_POLICY" if d["limits"].get("retain_capture_evidence",False) else owners.release(candidate))
                                if published is not None:
                                    published(candidate["doc_id"])
                                account(candidate,{**_receipt(candidate,"SKIPPED_CURRENT_PUBLICATION"),"local_content_verified":False},
                                        "SKIPPED",capture_status="SKIPPED_CURRENT_PUBLICATION",cleanup=cleanup)
                            except Exception as exc:
                                account(candidate,_receipt(candidate,"FAILED",error_type=type(exc).__name__),"COMPLETION_FAILED")
                            continue
                        if sequential:
                            while active and not stopping():
                                progress()
                        if stopping():
                            defer_unadmitted(candidate)
                            break
                        with condition:
                            active.add(key)
                            peak=max(peak,len(active))
                            active_docs.add(candidate["doc_id"])
                        candidate.update(translate_existing=True,capture_status="SKIPPED_CURRENT_PUBLICATION")
                        send(candidate)
                        continue
                    paused=None
                    rejected=None
                    while True:
                        if stopping():
                            break
                        if sequential and not pending and active:
                            progress()
                            continue
                        limit=guard.poll() if guard else cfg["workers"]
                        if len(pending)<limit:
                            try:
                                check_staging_space(d["evidence"],floor)
                                check_staging_space(receipt.parent,floor)
                                break
                            except StagingSpaceLow:
                                if not active:
                                    rejected="NOT_ADMITTED_STORAGE"
                                    break
                        if limit==0 and not active:
                            if paused is None:
                                paused=time.monotonic()
                            if time.monotonic()-paused>=cfg["resource_guard"]["max_pause_seconds"]:
                                rejected="NOT_ADMITTED_RESOURCE"
                                break
                        else:
                            paused=None
                        progress()
                    if stopping():
                        defer_unadmitted(row)
                        break
                    if rejected:
                        if spool is not None:
                            spool.release(row)
                        account(row,_receipt(row,rejected),"FAILED")
                        continue
                    try:
                        owners.register(row)
                    except (OSError,ValueError,RuntimeError) as exc:
                        if spool is not None:
                            spool.release(row)
                        account(row,_receipt(row,"FAILED",error_type=type(exc).__name__),"FAILED")
                        continue
                    with condition:
                        active.add(key)
                        peak=max(peak,len(active))
                        active_docs.add(row["doc_id"])
                    try:
                        future=pool.submit(capture_one,row,d["capture"],n,d["docx"],cfg)
                    except BrokenProcessPool:
                        if spool is not None:
                            spool.release(row)
                        account(row,_receipt(row,"FAILED",error_type="CAPTURE_POOL_UNAVAILABLE"),"FAILED",cleanup=dispose_failed(row))
                        continue
                    pending[future]=row
                if stopping():
                    # Cancel queued GETs and release their leases before draining
                    # the accepted capture/finish work. Close is idempotent.
                    prepared.close()
                while pending:
                    progress()
            finally:
                # All accepted capture workers are drained before the sentinel.
                try:
                    prepared.close()
                    while pending and not finished.done():
                        collect(.2)
                finally:
                    # Even an exception in cleanup/accounting must wake the
                    # finishing consumer; otherwise executor shutdown hangs.
                    while not finished.done():
                        try:
                            inbox.put(DONE,timeout=.2)
                            break
                        except queue.Full:
                            pass
                    finished.result()
        if active or counts["processed"]!=counts["discovered"]:
            raise RuntimeError("Streaming intake accounting mismatch")
    stopped=stopping()
    summary={**{k:counts[k] for k in ("discovered","processed","successful","skipped","invalid","unsupported","failed","deferred","discovery_errors")},
             "by_format":{fmt:{k:by_format[fmt][k] for k in ("discovered","processed","successful","skipped","invalid","unsupported","failed","deferred")}
                          for fmt in ("pdf","docx")}}
    current=not stopped and not counts["failed"] and not counts["invalid"] and not counts["deferred"] and not counts["discovery_errors"]
    return {**summary,"streaming":True,"native_only":native_only,"stop_requested":stopped,"discovery_complete":not stopped,
            "inventory_documents":counts["discovered"],"receipts":counts["processed"],
            "outcomes":dict(outcomes),"retrieval":dict(retrieval),"max_in_flight_observed":peak,
            "in_flight_capacity":capacity,"elapsed_seconds":round(time.monotonic()-started,3),
            "resource_guard":guard.report() if guard else None,
            "overlap":{"native_worker_max":cfg["workers"],"reserved_reader_processes":readers,
                       "enrichment_documents_in_flight":d["limits"]["finish_workers"]},
            "all_local_capture_verified":bool(not stopped and counts["discovered"] and outcomes["LOCAL_CAPTURE_VERIFIED"]==counts["discovered"]),
            "all_documents_accounted":not counts["discovery_errors"] and counts["processed"]==counts["discovered"],
            "all_publications_current":current and not native_only,
            "all_native_publications_current":bool(current and counts["discovered"] and not counts["unsupported"]) if native_only else None,
            "temporary_downloads":spool.report() if spool is not None else None,
            "disposal":{"status":"INCREMENTAL","outcomes":dict(disposal),"reclaimed_bytes":owners.reclaimed_bytes,"purge_safe":False},
            "purge_safe":False,"durable_storage_verified":False}
