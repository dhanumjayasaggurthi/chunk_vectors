"""Independent, resumable OCR of native preserved PDF visual regions.

Native published pages remain immutable. One additive versioned job/result
table is explicitly initialized; source refs and original PDF bytes remain
authoritative. Shared GCP Vision quotas and the existing batched OCR function
are reused. No cloud calls except an explicit 'run --apply'.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import multiprocessing
import hashlib
import json
import logging
import math
import os
import threading
import time
import uuid
from collections import Counter
from pathlib import Path

LOG=logging.getLogger("epod.deferred_ocr")
_DEFAULTS={
    "workers":4, "batch_images":8, "max_batch_bytes":6_000_000,
    "render_dpi":200, "max_render_pixels":50_000_000,
    "max_attempts":3, "max_api_retries":4,
    "timeout_seconds":90, "quota_wait_seconds":600,
    "lease_seconds":3600, "retry_delay_seconds":60,
    "confidence_min":0.60, "bbox_detail":"word",
    "rpm":1500, "ipm":1500,
    "retained_evidence":None,
    "full_page_ocr_min_native_chars":0,
    "ocr_jpeg_quality":0,
}
_INT_LIMITS={
    "workers":(1,32),"batch_images":(1,16),
    "max_batch_bytes":(100_000,8_500_000),
    "render_dpi":(72,400),"max_render_pixels":(1_000_000,75_000_000),
    "max_attempts":(1,20),"max_api_retries":(1,10),
    "timeout_seconds":(5,600),"quota_wait_seconds":(1,3600),
    "lease_seconds":(120,7200),"retry_delay_seconds":(1,3600),
    "rpm":(1,100_000),"ipm":(16,100_000),
    "full_page_ocr_min_native_chars":(0,10000),"ocr_jpeg_quality":(0,100),
}
_TERMINAL=("TEXT_READY","VISUAL_PENDING","FAILED_TERMINAL")


def settings(profile):
    from page_stage import settings as native
    native_cfg=native(profile)
    if native_cfg["visual_processing"]!="preserve_defer":
        raise ValueError("Deferred OCR requires a native preserve_defer source")
    opt=profile.get("deferred_ocr",{})
    if not isinstance(opt,dict):
        raise ValueError("deferred_ocr must be a mapping")
    if unknown:=set(opt)-set(_DEFAULTS):
        raise ValueError("Unknown deferred_ocr options: "+",".join(sorted(unknown)))
    cfg={**_DEFAULTS,**opt}
    for field,(minimum,maximum) in _INT_LIMITS.items():
        value=cfg[field]
        if type(value) is not int or not minimum<=value<=maximum:
            raise ValueError(f"deferred_ocr.{field} must be {minimum}..{maximum}")
    if cfg["batch_images"]*1024>cfg["max_batch_bytes"]:
        raise ValueError("Deferred OCR byte budget is too small for configured batch")
    value=cfg["confidence_min"]
    if type(value) not in (int,float) or not 0<=value<=1:
        raise ValueError("deferred_ocr.confidence_min must be 0..1")
    if cfg["bbox_detail"] not in ("word","block"):
        raise ValueError("deferred_ocr.bbox_detail must be word or block")
    if cfg["lease_seconds"]<=cfg["max_api_retries"]*(cfg["quota_wait_seconds"]+cfg["timeout_seconds"])+60:
        raise ValueError("OCR lease must exceed worst-case one cloud batch retry budget")
    if cfg["retained_evidence"] is not None:
        cfg["retained_evidence"] = _retained_config(cfg["retained_evidence"], cfg["render_dpi"])
    if (cfg["full_page_ocr_min_native_chars"] or cfg["ocr_jpeg_quality"]) and cfg["retained_evidence"] is None and profile["extraction"].get("retained_evidence") is not None:
        raise ValueError("Full-page OCR and JPEG input require retained OCR evidence")
    return cfg


def _retained_config(value, dpi):
    from visual_evidence import _settings, capture_identity
    if (not isinstance(value,dict) or set(value) !=
            {"root","policy_id","renderer","visual_settings","read_workers"}):
        raise ValueError("retained_evidence requires root, policy_id, renderer, visual_settings, read_workers")
    root=value["root"]
    if not isinstance(root,str) or not root.strip() or not Path(root).is_absolute():
        raise ValueError("retained_evidence.root must be an absolute approved storage path")
    workers=value["read_workers"]
    if type(workers) is not int or not 1<=workers<=32:
        raise ValueError("retained_evidence.read_workers must be 1..32")
    visual=_settings(value["visual_settings"])
    if visual["dpi"] != dpi:
        raise ValueError("Retained evidence DPI must equal deferred OCR render_dpi")
    capture_identity("0"*64,visual,value["policy_id"],value["renderer"])
    return {**value,"visual_settings":visual}


def tables(profile):
    from page_stage import names as stage_names
    from profile_store import _safe_identifier
    n=stage_names(profile)
    source=profile["extraction"]["table"]
    table=source+"_visual_ocr"
    if len(table)>63:
        raise ValueError("OCR output table identifier exceeds PostgreSQL limit")
    n["ocr"]=n["schema"]+"."+_safe_identifier(table)
    n["ocr_table_name"]=table
    return n


def _canonical(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,
                      separators=(",",":"),allow_nan=False)


def ocr_fingerprint(cfg):
    """Version recognition semantics, NOT retry budget or throttle settings."""
    payload={
        "version":1,
        "provider":"google_vision_document_text_detection",
        "render_dpi":cfg["render_dpi"],
        "confidence_min":cfg["confidence_min"],
        "bbox_detail":cfg["bbox_detail"],
    }
    retained=cfg.get("retained_evidence")
    if cfg["full_page_ocr_min_native_chars"] or cfg["ocr_jpeg_quality"]:
        payload.update(full_page_ocr_min_native_chars=cfg["full_page_ocr_min_native_chars"],
                       ocr_jpeg_quality=cfg["ocr_jpeg_quality"])
    if retained is not None:
        from visual_evidence import capture_identity
        payload["input_evidence"] = capture_identity(
            "0"*64,retained["visual_settings"],retained["policy_id"],retained["renderer"])
        payload["input_mode"] = "retained_page_crop_v1"
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def asset_id(doc_id,source_hash,extraction_hash,page_number,position,element,ocr_hash):
    ref=element.get("visual_asset") or element.get("unresolved_region")
    return hashlib.sha256(
        _canonical([doc_id,source_hash,extraction_hash,ocr_hash,page_number,position,
                    element.get("type"),element.get("bbox"),ref]).encode("utf-8")
    ).hexdigest()


def discover_element(doc_id,source,version,page_number,position,element,ocr_hash):
    """Fail closed on malformed source evidence; never infer image content."""
    from pdf_processor import validate_unresolved_region,validate_visual_asset
    if not isinstance(element,dict):
        raise ValueError("Malformed published page element")
    visual=element.get("visual_asset")
    unresolved=element.get("unresolved_region")
    if bool(visual)==bool(unresolved):
        return None
    kind=element.get("type")
    if visual:
        if kind not in ("image","chart"):
            raise ValueError("Visual source reference has wrong element type")
        ref=validate_visual_asset(visual,page_number=page_number)
    else:
        if kind!="vector_region":
            raise ValueError("Unresolved source reference has wrong element type")
        ref=validate_unresolved_region(unresolved,page_number=page_number)
    bbox=element.get("bbox")
    if (not isinstance(bbox,list) or len(bbox)!=4
            or any(type(v) not in (float,int) or not math.isfinite(v)
                   for v in bbox)
            or bbox[0]>=bbox[2] or bbox[1]>=bbox[3]):
        raise ValueError("Malformed preserved source geometry")
    return (
        asset_id(doc_id,source,version,page_number,position,element,ocr_hash),
        doc_id,source,version,ocr_hash,page_number,kind,
        _canonical(bbox),_canonical(ref),
    )


def iter_documents(profile,doc_id=None,max_docs=1):
    """Keyset document scan; release the DB lease BEFORE yielding a batch.

    Generator suspension must never retain a PostgreSQL connection. Enqueue
    may acquire a separate connection for writes with pool_max_connections=2.
    """
    from db import get_conn
    n=tables(profile)
    last=""
    count=0
    while count<max_docs:
        conn=get_conn()
        try:
            with conn.cursor() as cur:
                if doc_id:
                    cur.execute(f"""
                        SELECT doc_id,source_hash,extraction_hash,page_count
                        FROM {n['docs']} WHERE doc_id=%s
                    """,(doc_id,))
                else:
                    cur.execute(f"""
                        SELECT doc_id,source_hash,extraction_hash,page_count
                        FROM {n['docs']} WHERE doc_id>%s
                        ORDER BY doc_id LIMIT %s
                    """,(last,min(64,max_docs-count)))
                batch=cur.fetchall()
        finally:
            conn.rollback()
            conn.close()

        if not batch:
            break
        for doc in batch:
            yield doc
            count+=1
        last=batch[-1][0]
        if doc_id:
            break


def iter_assets(profile,doc):
    """Keyset pagination with bounded page JSON and NO leased yield.

    Keep only 32 published source pages in memory. Release the read-only
    PostgreSQL lease before yielding any visual assets to the caller; an
    upsert or other downstream consumer never nests a third pool lease.
    """
    from db import get_conn
    n=tables(profile)
    doc_id,source,version,page_count=doc
    last=0
    seen=0
    cfg=settings(profile)
    ocr_hash=ocr_fingerprint(cfg)
    while True:
        conn=get_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"""
                    SELECT page_number,source_hash,extraction_hash,elements
                    FROM {n['published']}
                    WHERE doc_id=%s AND page_number>%s
                    ORDER BY page_number LIMIT 32
                """,(doc_id,last))
                pages=cur.fetchall()
        finally:
            conn.rollback()
            conn.close()

        if not pages:
            break
        for page_number,row_source,row_version,elements in pages:
            if (row_source,row_version)!=(source,version):
                raise ValueError("Published page source/extraction version mismatch")
            if not isinstance(elements,list):
                raise ValueError("Published page geometry is not JSONB array")
            seen+=1
            if any(not isinstance(el,dict) for el in elements):
                raise ValueError("Malformed source JSONB element")
            threshold=cfg["full_page_ocr_min_native_chars"]
            candidates=any(el.get("visual_asset") or el.get("unresolved_region") for el in elements)
            native_chars=sum(len(el.get("text") or "") for el in elements
                             if el.get("type")=="text"
                             and el.get("semantic_role")!="form_widget")
            if threshold and candidates and native_chars<threshold:
                if cfg["retained_evidence"] is None:
                    raise ValueError("Full page OCR requires retained evidence")
                ref={"source":"retained_full_page","source_page":page_number,
                     "reason":"LOW_NATIVE_TEXT_WITH_VISUAL_EVIDENCE"}
                aid=hashlib.sha256(_canonical([doc_id,source,version,ocr_hash,
                                    page_number,"page_scan",ref]).encode()).hexdigest()
                # The exact full-page image is authoritative; do not duplicate
                # regional OCR on the same predominantly scanned page.
                yield (aid,doc_id,source,version,ocr_hash,page_number,"page_scan","null",_canonical(ref))
                continue
            for position,element in enumerate(elements):
                if not isinstance(element,dict):
                    raise ValueError("Malformed source JSONB element")
                if "visual_asset" not in element and "unresolved_region" not in element:
                    continue
                candidate=discover_element(
                    doc_id,source,version,page_number,position,element,ocr_hash)
                if candidate is None:
                    raise ValueError("Ambiguous source visual provenance")
                yield candidate
        last=pages[-1][0]

    if seen!=page_count:
        raise ValueError(f"Only {seen}/{page_count} original published pages")


def init(profile,apply=False):
    n=tables(profile)
    if not apply:
        return {"writes":False,"output":n["ocr"],"note":"DDL requires init --apply"}
    from db import get_conn
    from profile_store import _safe_identifier
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            # Published-page schema already exists; no new schemas or
            # cloud/provider calls are made here.
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS {n['ocr']} (
                  asset_id text PRIMARY KEY,
                  doc_id text NOT NULL,
                  source_hash text NOT NULL,
                  extraction_hash text NOT NULL,
                  ocr_hash text NOT NULL,
                  page_number integer NOT NULL,
                  kind text NOT NULL,
                  bbox jsonb NOT NULL,
                  source_ref jsonb NOT NULL,
                  status text NOT NULL DEFAULT 'PENDING',
                  attempts integer NOT NULL DEFAULT 0,
                  lease_token text,
                  lease_until timestamptz,
                  next_attempt_at timestamptz NOT NULL DEFAULT now(),
                  ocr_text text NOT NULL DEFAULT '',
                  ocr_regions jsonb NOT NULL DEFAULT '[]'::jsonb,
                  confidence double precision,
                  language text NOT NULL DEFAULT '',
                  error_code text,
                  error_message text,
                  updated_at timestamptz NOT NULL DEFAULT now()
                )
            """)
            cur.execute(f"""
                CREATE INDEX IF NOT EXISTS {_safe_identifier(n['ocr_table_name']+'_claim_idx')}
                ON {n['ocr']}(ocr_hash,status,next_attempt_at,lease_until,page_number)
            """)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"initialized":n["ocr"],"native_source_unchanged":True}


def enqueue(profile,doc_id=None,max_docs=1,apply=False):
    from db import get_conn
    from psycopg2.extras import execute_values
    n=tables(profile)
    results={"documents":0,"candidates":0,"inserted":0,"writes":bool(apply)}
    if apply:
        conn_check=get_conn()
        try:
            with conn_check.cursor() as cur:
                cur.execute("SELECT to_regclass(%s)",(n["ocr"],))
                if cur.fetchone()[0] is None:
                    raise ValueError("OCR output not initialized; run init --apply")
        finally:
            conn_check.rollback()
            conn_check.close()
    digest=hashlib.sha256()
    page_ids=[]
    current_page=None
    def flush_digest():
        for aid in sorted(page_ids):
            digest.update(aid.encode("ascii"))
        page_ids.clear()
    for doc in iter_documents(profile,doc_id=doc_id,max_docs=max_docs):
        results["documents"]+=1
        group=[]
        for asset in iter_assets(profile,doc):
            results["candidates"]+=1
            if doc_id:
                if current_page!=asset[5]:
                    flush_digest()
                    current_page=asset[5]
                page_ids.append(asset[0])
            if not apply:
                continue
            group.append(asset)
            if len(group)>=128:
                results["inserted"]+=_insert_assets(n,group)
                group.clear()
        if group:
            results["inserted"]+=_insert_assets(n,group)
    if doc_id:
        flush_digest()
        results["candidate_digest"]=digest.hexdigest()
    return results


def _insert_assets(n,group):
    from db import get_conn
    from psycopg2.extras import execute_values
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            execute_values(cur,f"""
                INSERT INTO {n['ocr']} (
                  asset_id,doc_id,source_hash,extraction_hash,ocr_hash,
                  page_number,kind,bbox,source_ref
                ) VALUES %s ON CONFLICT (asset_id) DO NOTHING
            """,group,template="(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb)",
            page_size=128)
            changed=cur.rowcount
        conn.commit()
        return changed
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def claim(profile,limit,max_attempts,lease_seconds,*,doc_id=None,retry_only=False):
    """Global SKIP LOCKED claim; no DB connection held during OCR RPCs."""
    from db import get_conn
    n=tables(profile)
    token=str(uuid.uuid4())
    ocr_hash=ocr_fingerprint(settings(profile))
    if type(retry_only) is not bool:
        raise ValueError("retry_only must be boolean")
    if retry_only and not doc_id:
        raise ValueError("Retry-only OCR requires an explicit document ID")
    if doc_id is not None and (not isinstance(doc_id,str) or len(doc_id)!=64
                               or any(c not in "0123456789abcdef" for c in doc_id)):
        raise ValueError("Invalid document ID for scoped OCR claim")
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            # Without this, a worker crash on its final allowed attempt
            # leaves a RUNNING row forever after its lease expires.
            cur.execute(f"""
                UPDATE {n['ocr']} AS j
                SET status='FAILED_TERMINAL',lease_token=NULL,
                    lease_until=NULL,error_code='OCR_ATTEMPT_LIMIT',
                    error_message='Retry allowance exhausted after expired lease',
                    updated_at=now()
                WHERE j.ocr_hash=%s AND (%s IS NULL OR j.doc_id=%s)
                  AND j.attempts >= %s
                  AND (j.status IN ('PENDING','RETRY_WAIT')
                       OR (j.status='RUNNING' AND j.lease_until<now()))
                  AND EXISTS (
                    SELECT 1 FROM {n['docs']} AS d WHERE d.doc_id=j.doc_id
                    AND d.source_hash=j.source_hash
                    AND d.extraction_hash=j.extraction_hash
                  )
            """,(ocr_hash,doc_id,doc_id,max_attempts))
            cur.execute(f"""
                WITH picked AS (
                  SELECT j.asset_id FROM {n['ocr']} AS j
                  JOIN {n['docs']} AS d ON d.doc_id=j.doc_id
                    AND d.source_hash=j.source_hash
                    AND d.extraction_hash=j.extraction_hash
                  WHERE j.ocr_hash=%s
                    AND (%s IS NULL OR j.doc_id=%s)
                    AND (NOT %s::boolean OR j.status='RETRY_WAIT') AND (
                    (j.status IN ('PENDING','RETRY_WAIT')
                       AND j.next_attempt_at<=now())
                    OR (j.status='RUNNING' AND j.lease_until<now())
                  )
                  AND j.attempts<%s
                  ORDER BY j.next_attempt_at,j.page_number,j.asset_id
                  LIMIT %s FOR UPDATE OF j SKIP LOCKED
                )
                UPDATE {n['ocr']} AS j
                SET status='RUNNING', attempts=j.attempts+1,
                    lease_token=%s,
                    lease_until=now()+(%s*interval '1 second'),
                    updated_at=now()
                FROM picked
                WHERE j.asset_id=picked.asset_id
                RETURNING j.asset_id,j.doc_id,j.source_hash,
                  j.extraction_hash,j.page_number,j.kind,
                  j.bbox,j.attempts,j.lease_token
            """,(ocr_hash,doc_id,doc_id,retry_only,max_attempts,limit,token,lease_seconds))
            rows=cur.fetchall()
        conn.commit()
        return rows
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def renew_leases(profile,jobs,lease_seconds):
    """Refresh only still-owned, unexpired claims before a cloud batch.

    When a bounded job group needs multiple sequential Vision requests, this
    prevents the next subgroup from expiring while the previous one waits for
    shared quota. An overwritten/expired lease fails closed.
    """
    if not jobs:
        return
    token=jobs[0][8]
    if any(job[8]!=token for job in jobs):
        raise RuntimeError("OCR claim group has mixed lease owners")
    ids=[job[0] for job in jobs]
    from db import get_conn
    n=tables(profile)
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""
                UPDATE {n['ocr']}
                SET lease_until=now()+(%s*interval '1 second'),
                    updated_at=now()
                WHERE asset_id=ANY(%s) AND lease_token=%s
                  AND status='RUNNING' AND lease_until>now()
                RETURNING asset_id
            """,(lease_seconds,ids,token))
            updated={row[0] for row in cur.fetchall()}
            if updated!=set(ids):
                raise RuntimeError("OCR lease expired or stolen before cloud call")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def complete(profile,job,*,status,text="",regions=None,confidence=None,
             language="",error_code=None,error_message="",delay_seconds=60):
    from db import get_conn
    n=tables(profile)
    asset_id,doc_id,source,version,page,kind,bbox,attempts,token=job
    if status not in ("TEXT_READY","VISUAL_PENDING","RETRY_WAIT","FAILED_TERMINAL"):
        raise ValueError("Invalid OCR result state")
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""
                UPDATE {n['ocr']}
                SET status=%s,ocr_text=%s,ocr_regions=%s::jsonb,
                    confidence=%s,language=%s,error_code=%s,
                    error_message=%s,lease_token=NULL,lease_until=NULL,
                    next_attempt_at=CASE WHEN %s='RETRY_WAIT'
                       THEN now()+(%s*interval '1 second') ELSE now() END,
                    updated_at=now()
                WHERE asset_id=%s AND lease_token=%s
                  AND status='RUNNING' AND lease_until>now()
            """,(status,text,_canonical(regions or []),confidence,language,
                 error_code,error_message[:500],status,delay_seconds,
                 asset_id,token))
            if cur.rowcount!=1:
                raise RuntimeError("OCR lease ownership lost; stale result rejected")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def complete_recognition_batch(profile,entries):
    """Commit one bounded successful provider response, with per-asset leases.

    A lost lease rolls back the whole response; no stale result is published.
    The existing single-result path remains available for isolated failures.
    """
    if not 1<=len(entries)<=16:
        raise ValueError("Invalid OCR result batch size")
    ids=[job[0] for job,_ in entries]
    if len(set(ids))!=len(ids):
        raise ValueError("Duplicate OCR result asset")
    if len(entries)==1:
        job,fields=entries[0]
        complete(profile,job,**fields)
        return
    from db import get_conn
    n=tables(profile)
    params=[]
    for job,fields in entries:
        if fields["status"] not in ("TEXT_READY","VISUAL_PENDING"):
            raise ValueError("Invalid OCR recognition batch state")
        params.extend((job[0],job[8],fields["status"],fields.get("text",""),
                       _canonical(fields.get("regions") or []),fields.get("confidence"),
                       fields.get("language",""),fields.get("error_code")))
    values=",".join(["(%s::text,%s::text,%s::text,%s::text,%s::jsonb,%s::float8,%s::text,%s::text)"]*len(entries))
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""UPDATE {n['ocr']} AS j
                SET status=v.status,ocr_text=v.ocr_text,ocr_regions=v.ocr_regions,
                    confidence=v.confidence,language=v.language,error_code=v.error_code,
                    error_message='',lease_token=NULL,lease_until=NULL,
                    next_attempt_at=now(),updated_at=now()
                FROM (VALUES {values}) AS v(asset_id,lease_token,status,ocr_text,
                    ocr_regions,confidence,language,error_code)
                WHERE j.asset_id=v.asset_id AND j.lease_token=v.lease_token
                    AND j.status='RUNNING' AND j.lease_until>now()
                RETURNING j.asset_id""",tuple(params))
            if {row[0] for row in cur.fetchall()}!=set(ids):
                raise RuntimeError("OCR lease ownership lost; stale batch rejected")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


class _OcrPersistenceError(RuntimeError):
    """A database failure is not an OCR or rendering failure."""


def render_clipped(pdf,page_number,bbox,cfg):
    """Raster only the authoritative source clip; never alter native pages."""
    import fitz
    if type(page_number) is not int or not 1<=page_number<=pdf.page_count:
        raise ValueError("OCR page index out of source bounds")
    page=pdf[page_number-1]
    if (not isinstance(bbox,list) or len(bbox)!=4
            or not all(type(v) in (float,int) and math.isfinite(v)
                       for v in bbox)):
        raise ValueError("Malformed source bbox")
    rect=fitz.Rect(*bbox)
    if (rect.is_empty or rect.is_infinite or rect.x0<-1 or rect.y0<-1
            or rect.x1>page.rect.width+1 or rect.y1>page.rect.height+1):
        raise ValueError("OCR source bbox outside page")
    scale=cfg["render_dpi"]/72
    if math.ceil(rect.width*scale)*math.ceil(rect.height*scale)>cfg["max_render_pixels"]:
        raise ValueError("OCR clipped raster exceeds pixel budget")
    pix=page.get_pixmap(matrix=fitz.Matrix(scale,scale),
                        clip=rect,alpha=False)
    try:
        return pix.tobytes("png")
    finally:
        pix=None


def _file_path(profile,doc_id,source,version):
    from db import get_conn
    n=tables(profile)
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT file_path FROM {n['published']}
                WHERE doc_id=%s AND source_hash=%s
                  AND extraction_hash=%s AND page_number=1
            """,(doc_id,source,version))
            row=cur.fetchone()
            if row is None:
                raise ValueError("Published source PDF missing or version changed")
            source_path=Path(row[0])
            try:
                return source_path.resolve(strict=True)
            except FileNotFoundError:
                # Only an explicitly configured, fully SHA-verified archive
                # may replace the purged intake location. Never search for
                # similarly named files or infer credentials/cloud storage.
                archive_root=os.getenv("SOURCE_EVIDENCE_ARCHIVE_ROOT")
                if not archive_root:
                    raise FileNotFoundError(
                        "Original PDF purged/unavailable and no authorized "
                        "SOURCE_EVIDENCE_ARCHIVE_ROOT configured"
                    )
                from source_evidence_archive import verify as verify_archive
                preserved=verify_archive(archive_root,source,suffix=".pdf")
                return Path(preserved["archive_path"]).resolve(strict=True)
    finally:
        conn.rollback()
        conn.close()


class _SourceVerifier:
    def __init__(self):
        self._guard=threading.Lock()
        self._seen={}

    def verify(self,path,doc_id,source):
        from page_stage import source_hash as hash_pdf
        path=Path(path)
        if hashlib.sha256(str(path).encode("utf-8")).hexdigest()!=doc_id:
            archive_root=os.getenv("SOURCE_EVIDENCE_ARCHIVE_ROOT")
            if not archive_root:
                raise ValueError("Source PDF doc_id/path mismatch")
            from source_evidence_archive import verify as verify_archive
            preserved=verify_archive(archive_root,source,suffix=".pdf")
            if Path(preserved["archive_path"]).resolve(strict=True)!=path.resolve(strict=True):
                raise ValueError("OCR source is not the authorized archived PDF")
        stat=path.stat()
        key=(str(path),source,stat.st_size,stat.st_mtime_ns)
        with self._guard:
            if key not in self._seen:
                if hash_pdf(str(path))!=source:
                    raise ValueError("Original PDF byte hash differs from published source")
                self._seen[key]=True
        return stat

    def ensure_unchanged(self,path,stat):
        now=Path(path).stat()
        if (now.st_size,now.st_mtime_ns)!=(stat.st_size,stat.st_mtime_ns):
            raise ValueError("Original PDF changed while rendering OCR")


def _group_jobs(jobs,batch_size):
    """One PDF handle per task; keep claims and batches bounded."""
    buckets={}
    for job in jobs:
        buckets.setdefault((job[1],job[2],job[3]),[]).append(job)
    groups=[]
    for bucket in buckets.values():
        for start in range(0,len(bucket),batch_size):
            groups.append(bucket[start:start+batch_size])
    return groups


def _mark_failure(profile,job,cfg,exc,terminal=False):
    status=("FAILED_TERMINAL" if terminal or job[7]>=cfg["max_attempts"]
            else "RETRY_WAIT")
    delay=min(3600,cfg["retry_delay_seconds"]*(2**min(8,job[7]-1)))
    complete(profile,job,status=status,error_code=type(exc).__name__,
             error_message=str(exc),delay_seconds=delay)
    return status


def _retained_png(job,cfg):
    """Executed in a separate process in production; no database/cloud access."""
    from visual_evidence import capture_identity, _capture_id, read_region
    retained=cfg["retained_evidence"]
    identity=capture_identity(job[2],retained["visual_settings"],
                              retained["policy_id"],retained["renderer"])
    capture_id=_capture_id(identity)
    png, meta=read_region(retained["root"],capture_id,job[4],job[6],
                          settings=retained["visual_settings"])
    return _validate_ocr_png(job,cfg,png,meta)


def _validate_ocr_png(job,cfg,png,meta):
    if meta["source_pdf_sha256"]!=job[2] or meta["source_page"]!=job[4] or meta["dpi"]!=cfg["render_dpi"]:
        raise ValueError("Retained OCR evidence source/page/DPI mismatch")
    x0,y0,x1,y1=meta["pixel_bbox"]
    if (x1-x0)*(y1-y0)>cfg["max_render_pixels"]:
        raise ValueError("Retained OCR clip exceeds pixel budget")
    if len(png)>cfg["max_batch_bytes"] and cfg["ocr_jpeg_quality"]:
        # Original lossless PNG stays unchanged. Convert only the provider
        # request, at the same pixel dimensions; no silent resampling.
        from PIL import Image
        import io
        with Image.open(io.BytesIO(png)) as image:
            out=io.BytesIO()
            image.convert("RGB").save(out,format="JPEG",quality=cfg["ocr_jpeg_quality"])
            png=out.getvalue()
    if len(png)>cfg["max_batch_bytes"]:
        raise ValueError("OCR image exceeds request byte budget")
    return png


def recover_boundary_crops(profile,doc_id,*,apply=False,limit=1000):
    """Requeue only exact historical boundary failures after local crop proof.

    No original PDF or provider call. Keep attempt count and previous error
    until the next normal OCR result replaces it. Reject the whole selected
    batch if any crop cannot be recovered without material truncation.
    """
    from db import get_conn
    if not isinstance(doc_id,str) or len(doc_id)!=64 or any(c not in "0123456789abcdef" for c in doc_id):
        raise ValueError("Crop recovery requires one full document ID")
    if type(limit) is not int or not 1<=limit<=1000:
        raise ValueError("Crop recovery limit must be 1..1000")
    cfg=settings(profile)
    if cfg["retained_evidence"] is None:
        raise ValueError("Crop recovery requires verified retained evidence")
    n=tables(profile)
    fingerprint=ocr_fingerprint(cfg)
    reason="Region outside retained page; refusing to truncate"
    report={"selected":0,"verified":0,"requeued":0,"errors":[],
            "writes":False,"cloud_calls":False,"limit":limit}
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT j.asset_id,j.doc_id,j.source_hash,j.extraction_hash,
                       j.page_number,j.kind,j.bbox,j.attempts,j.lease_token
                FROM {n['ocr']} j JOIN {n['docs']} d ON d.doc_id=j.doc_id
                  AND d.source_hash=j.source_hash AND d.extraction_hash=j.extraction_hash
                WHERE j.doc_id=%s AND j.ocr_hash=%s AND j.status='FAILED_TERMINAL'
                  AND j.error_code='ValueError' AND j.error_message=%s
                  AND j.attempts<%s AND j.lease_token IS NULL
                ORDER BY j.page_number,j.asset_id LIMIT %s""",
                (doc_id,fingerprint,reason,cfg["max_attempts"],limit))
            jobs=cur.fetchall()
        conn.rollback()
    finally:
        conn.close()
    report["selected"]=len(jobs)
    for job in jobs:
        try:
            _retained_png(job,cfg)
            report["verified"]+=1
        except Exception as exc:
            report["errors"].append({"page":job[4],"asset_id":job[0],"code":type(exc).__name__})
    if not apply or report["errors"] or not jobs:
        return report
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            for job in jobs:
                cur.execute(f"""UPDATE {n['ocr']} j
                    SET status='RETRY_WAIT',next_attempt_at=now(),updated_at=now()
                    WHERE j.asset_id=%s AND j.doc_id=%s AND j.source_hash=%s
                      AND j.extraction_hash=%s AND j.ocr_hash=%s
                      AND j.status='FAILED_TERMINAL' AND j.attempts=%s
                      AND j.lease_token IS NULL AND j.error_code='ValueError'
                      AND j.error_message=%s AND EXISTS (
                        SELECT 1 FROM {n['docs']} d WHERE d.doc_id=j.doc_id
                        AND d.source_hash=j.source_hash AND d.extraction_hash=j.extraction_hash
                      )""",(job[0],doc_id,job[2],job[3],fingerprint,job[7],reason))
                if cur.rowcount!=1:
                    raise ValueError("Crop recovery state changed; no jobs requeued")
        conn.commit()
        report.update(requeued=len(jobs),writes=True)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return report


def _retained_page_pngs(jobs,cfg):
    """One verified page per bounded task; preserve individual crop failures.

    Return only as many encoded inputs as fit the existing request-byte budget.
    A caller may request the remainder in a later task. No persistent cache.
    """
    from visual_evidence import capture_identity, _capture_id, _load_region_page, _read_loaded_region
    if not 1 <= len(jobs) <= cfg["batch_images"]:
        raise ValueError("Invalid retained OCR page group")
    first=jobs[0]
    key=lambda j:(j[1],j[2],j[3],j[4])
    if any(key(j)!=key(first) for j in jobs):
        raise ValueError("Mixed retained OCR page group")
    retained=cfg["retained_evidence"]
    identity=capture_identity(first[2],retained["visual_settings"],
                              retained["policy_id"],retained["renderer"])
    loaded=_load_region_page(retained["root"],_capture_id(identity),first[4],
                             retained["visual_settings"])
    results={}
    used=0
    for job in jobs:
        try:
            png,meta=_read_loaded_region(loaded,job[6])
            png=_validate_ocr_png(job,cfg,png,meta)
            if used+len(png)>cfg["max_batch_bytes"]:
                break
            results[job[0]]=png
            used+=len(png)
        except Exception as exc:
            # Preserve terminal geometry/validation vs retryable runtime failure.
            results[job[0]]=exc
    return results


@contextlib.contextmanager
def _ocr_input(profile,group,cfg,verifier,reader_pool):
    if cfg.get("retained_evidence") is not None:
        # Strict mode: never consult original paths or archive fallback.
        # Production run() supplies a single shared process pool. The direct
        # path is for synchronous unit tests and other single-thread callers.
        pending={j[0]:j for j in group}
        prepared={}
        def render(job):
            aid=job[0]
            if aid not in prepared:
                # Same-page crops share verification and decode only within
                # this claim group. Prefer the current asset first.
                # Do not prefetch a second page while prior outputs are held.
                if prepared:
                    pending.pop(aid,None)
                    if reader_pool is None:
                        return _retained_png(job,cfg)
                    return reader_pool.submit(_retained_png,job,cfg).result()
                peers=[job]+[j for j in pending.values()
                             if j[0]!=aid and j[1:5]==job[1:5]]
                try:
                    if len(peers)==1:
                        if reader_pool is None:
                            return _retained_png(job,cfg)
                        return reader_pool.submit(_retained_png,job,cfg).result()
                    found=(_retained_page_pngs(peers,cfg) if reader_pool is None else
                           reader_pool.submit(_retained_page_pngs,peers,cfg).result())
                    prepared.update(found)
                    for completed in found:
                        pending.pop(completed,None)
                finally:
                    pending.pop(aid,None)
            result=prepared.pop(aid)
            if isinstance(result,Exception):
                raise result
            return result
        yield render, lambda: None
        return
    import fitz
    path=_file_path(profile,group[0][1],group[0][2],group[0][3])
    state=verifier.verify(path,group[0][1],group[0][2])
    with fitz.open(str(path)) as pdf:
        yield (lambda job:render_clipped(pdf,job[4],job[6],cfg),
               lambda:verifier.ensure_unchanged(path,state))


def run_group(profile,group,cfg,limiter,verifier,reader_pool=None):
    """Own one PDF handle per thread and complete every claimed asset.

    Persist successful recognitions once per bounded provider batch; keep
    independent asset identities and lease checks. Database failures escape
    the OCR error handlers; uncommitted claims remain recoverable.
    """
    from vision_ocr import batch_document_text_detection
    counts=Counter()
    finished=set()

    def fail(job,exc,terminal=False):
        if job[0] in finished:
            return
        try:
            status=_mark_failure(profile,job,cfg,exc,terminal=terminal)
        except Exception as db_exc:
            raise _OcrPersistenceError("OCR failure persistence failed") from db_exc
        finished.add(job[0])
        counts[status]+=1

    def recognition_fields(result):
        if result.success and result.text.strip() and not result.error:
            status="TEXT_READY"
            error=None
        elif result.success and (
                not result.text.strip() or result.error.startswith((
                    "low_confidence_","missing_word_confidence"))):
            status="VISUAL_PENDING"
            error=result.error or "NO_OCR_TEXT"
        else:
            return None
        return dict(status=status,text=result.text,regions=result.regions,
                    confidence=result.confidence,language=result.language,error_code=error)

    try:
        with _ocr_input(profile,group,cfg,verifier,reader_pool) as (render,ensure_unchanged):
            current=[]
            byte_count=0

            def flush():
                nonlocal current,byte_count
                if not current:
                    return
                batch=current
                current=[]
                byte_count=0
                ensure_unchanged()
                try:
                    renew_leases(profile,[j for j in group if j[0] not in finished],
                                 cfg["lease_seconds"])
                except Exception as exc:
                    raise _OcrPersistenceError("OCR lease renewal failed") from exc
                # Exact byte equality only, scoped to the current bounded
                # batch. Same pixels/encoding => same OCR input coordinates.
                # Each source occurrence still owns its original asset ID,
                # page, bbox, lease and independent durable result.
                by_image={}
                for job,png in batch:
                    by_image.setdefault(png,[]).append(job)
                try:
                    responses=batch_document_text_detection(
                        list(by_image),
                        limiter=limiter,
                        max_retries=cfg["max_api_retries"],
                        timeout_seconds=cfg["timeout_seconds"],
                        min_confidence=cfg["confidence_min"],
                        bbox_detail=cfg["bbox_detail"],
                    )
                    if len(responses)!=len(by_image):
                        raise RuntimeError("OCR response count mismatch")
                except Exception as exc:
                    for job,_ in batch:
                        fail(job,exc)
                    return
                recognized=[]
                rejected=[]
                for occurrences,result in zip(by_image.values(),responses):
                    fields=recognition_fields(result)
                    for job in occurrences:
                        if fields is None:
                            rejected.append((job,RuntimeError(result.error or "OCR unsuccessful")))
                        else:
                            recognized.append((job,fields))
                if recognized:
                    try:
                        complete_recognition_batch(profile,recognized)
                    except Exception as exc:
                        raise _OcrPersistenceError("OCR recognition batch persistence failed") from exc
                    for job,fields in recognized:
                        finished.add(job[0])
                        counts[fields["status"]]+=1
                for job,exc in rejected:
                    fail(job,exc)

            for job in group:
                try:
                    png=render(job)
                    if len(png)>cfg["max_batch_bytes"]:
                        raise ValueError("OCR PNG exceeds request byte budget")
                    if current and byte_count+len(png)>cfg["max_batch_bytes"]:
                        flush()
                    current.append((job,png))
                    byte_count+=len(png)
                except _OcrPersistenceError:
                    raise
                except ValueError as exc:
                    fail(job,exc,terminal=True)
                except Exception as exc:
                    fail(job,exc)
            flush()
    except _OcrPersistenceError:
        raise
    except Exception as exc:
        # Persist failures only for leases not already completed. If DB
        # persistence itself is down this must propagate to the caller.
        for job in group:
            if job[0] not in finished:
                fail(job,exc,terminal=isinstance(
                    exc,(ValueError,FileNotFoundError)))
    return counts


def _refill_claimed_groups(executor, counters, max_jobs, workers, batch_size,
                           claim_jobs, process_group):
    """Refill free slots after first completion, not after an entire wave.

    Count claimed but unfinished assets against max_jobs and the original
    workers * batch_size claim window. Cross-document grouping can split
    a window into extra small groups; their total asset count is bounded.
    A claim miss while work is active is not an end-of-run condition.
    Persistence errors still escape; leases on unfinished work remain
    recoverable under the existing ledger contract.
    """
    pending = {}
    reserved = 0
    while True:
        slots = max(0, workers - len(pending))
        limit = min(max_jobs - sum(counters.values()) - reserved,
                    slots * batch_size,
                    workers * batch_size - reserved)
        if limit > 0:
            jobs = claim_jobs(limit)
            if jobs:
                for group in _group_jobs(jobs, batch_size):
                    future = executor.submit(process_group, group)
                    pending[future] = len(group)
                    reserved += len(group)
        if not pending:
            break
        completed, _ = concurrent.futures.wait(
            pending, return_when=concurrent.futures.FIRST_COMPLETED)
        for future in completed:
            reserved -= pending.pop(future)
            counters.update(future.result())


def _shared_scope(executor, slots, max_jobs, batch_size, claim_jobs, process_group):
    """Per-document controller; reserve a global slot *before* claiming work.

    At most one batch is leased for each global slot. Other document
    controllers can use idle slots, but cannot multiply readers, RPC workers
    or the outstanding asset budget. Only the controller waits on its own
    futures, never a network worker waiting on the same executor.
    """
    counters=Counter()
    pending={}
    reserved=0
    try:
        while True:
            remaining=max_jobs-sum(counters.values())-reserved
            while remaining>0:
                # If we already own work, wait for its completion rather
                # than holding any additional resource while waiting for slots.
                if not slots.acquire(blocking=not pending):
                    break
                submitted=False
                try:
                    jobs=claim_jobs(min(remaining,batch_size))
                    if not jobs:
                        break
                    groups=_group_jobs(jobs,batch_size)
                    # A scoped claim should be one current document/version.
                    # If split, still process every lease under this one slot.
                    def work(groups=groups):
                        counts=Counter()
                        for group in groups:
                            counts.update(process_group(group))
                        return counts
                    future=executor.submit(work)
                    future.add_done_callback(lambda _:slots.release())
                    submitted=True
                    pending[future]=len(jobs)
                    reserved+=len(jobs)
                    remaining-=len(jobs)
                finally:
                    if not submitted:
                        slots.release()
            if not pending:
                return counters
            done,_=concurrent.futures.wait(pending,
                       return_when=concurrent.futures.FIRST_COMPLETED)
            for future in done:
                reserved-=pending.pop(future)
                counters.update(future.result())
    finally:
        # Persistence errors propagate, but don't return while our own
        # admitted jobs are still reading evidence or committing results.
        if pending:
            concurrent.futures.wait(pending)


@contextlib.contextmanager
def shared_ocr_runtime(profile):
    """One retained-evidence reader pool, network pool and quota per intake."""
    from ocr_quota import PostgresOcrLimiter,detect_project_id,init_quota
    cfg=settings(profile)
    retained=cfg.get("retained_evidence")
    if retained is None:
        raise ValueError("Shared OCR requires retained evidence")
    workers=cfg["workers"]
    key=init_quota(detect_project_id(),rpm=cfg["rpm"],ipm=cfg["ipm"])
    limiter=PostgresOcrLimiter(key,rpm=cfg["rpm"],ipm=cfg["ipm"],
                               max_wait_seconds=cfg["quota_wait_seconds"])
    verifier=_SourceVerifier()
    slots=threading.BoundedSemaphore(workers)
    with concurrent.futures.ProcessPoolExecutor(
            max_workers=retained["read_workers"],
            mp_context=multiprocessing.get_context("spawn")) as readers:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as network:
            def run_document(*,doc_id,max_jobs):
                if (not isinstance(doc_id,str) or len(doc_id)!=64
                        or any(ch not in "0123456789abcdef" for ch in doc_id)):
                    raise ValueError("Shared OCR requires a full document ID")
                if type(max_jobs) is not int or max_jobs<1:
                    raise ValueError("Invalid OCR job limit")
                counts=_shared_scope(network,slots,max_jobs,cfg["batch_images"],
                    lambda limit:claim(profile,limit,cfg["max_attempts"],
                                       cfg["lease_seconds"],doc_id=doc_id),
                    lambda group:run_group(profile,group,cfg,limiter,verifier,readers))
                return {"processed":sum(counts.values()),"statuses":dict(counts),
                        "cloud_calls_possible":True}
            yield run_document


def run(profile,max_jobs=100,workers=None,*,doc_id=None,retry_only=False):
    from ocr_quota import (PostgresOcrLimiter,detect_project_id,init_quota)
    cfg=settings(profile)
    workers=cfg["workers"] if workers is None else workers
    if type(workers) is not int or not 1<=workers<=32:
        raise ValueError("Invalid OCR workers")
    project=detect_project_id()
    key=init_quota(project,rpm=cfg["rpm"],ipm=cfg["ipm"])
    limiter=PostgresOcrLimiter(
        key,rpm=cfg["rpm"],ipm=cfg["ipm"],
        max_wait_seconds=cfg["quota_wait_seconds"])
    verifier=_SourceVerifier()
    counters=Counter()
    retained=cfg.get("retained_evidence")
    # One shared bounded process pool, not a pool per document/cloud worker.
    with contextlib.ExitStack() as stack:
        reader_pool=(stack.enter_context(concurrent.futures.ProcessPoolExecutor(
            max_workers=retained["read_workers"],mp_context=multiprocessing.get_context("spawn")))
            if retained is not None else None)
        executor=stack.enter_context(concurrent.futures.ThreadPoolExecutor(max_workers=workers))
        _refill_claimed_groups(
            executor, counters, max_jobs, workers, cfg["batch_images"],
            lambda limit: claim(profile,limit,cfg["max_attempts"],cfg["lease_seconds"],
                                doc_id=doc_id,retry_only=retry_only),
            lambda group: run_group(profile,group,cfg,limiter,verifier,reader_pool),
        )
    return {"processed":sum(counters.values()),"statuses":dict(counters),
            "cloud_calls_possible":True}


def retrieval_results(profile,doc_id,source_hash,expected_candidates,expected_asset_digest=None):
    """Read only current completed OCR rows. Never convert OCR to table cells.

    Return exact OCR transcriptions plus pages requiring visual interpretation.
    No publication if any expected candidate is missing, pending or failed.
    """
    from db import get_conn
    n=tables(profile)
    cfg=settings(profile)
    fingerprint=ocr_fingerprint(cfg)
    from ocr_reconciliation import MODE, reconcile_outline_words
    reconcile=profile.get("chunking",{}).get("ocr_native_reconciliation")==MODE
    provider_lines=profile.get("chunking",{}).get("ocr_context_mode")=="provider_lines_v1"
    if provider_lines and (reconcile or cfg["bbox_detail"]!="word"):
        raise ValueError("Provider-line OCR requires raw word-level OCR")
    outline_columns=""
    outline_join=""
    if reconcile:
        if cfg["bbox_detail"]!="word" or cfg["full_page_ocr_min_native_chars"]:
            raise ValueError("Outline reconciliation requires uncoalesced word-level OCR")
        # Only load persisted word geometry/page JSON for detected full-page
        # outlines. Other OCR assets and legacy SQL/result contracts unchanged.
        outline_columns=""",
            CASE WHEN j.source_ref->>'detector'='vector_outline_density_v1' THEN j.source_ref END,
            CASE WHEN j.source_ref->>'detector'='vector_outline_density_v1' THEN j.ocr_regions END,
            p.page_width,p.page_height,p.page_rotation,p.elements"""
        outline_join=f"""LEFT JOIN {n['published']} p ON p.doc_id=j.doc_id
              AND p.page_number=j.page_number AND p.source_hash=j.source_hash
              AND p.extraction_hash=j.extraction_hash
              AND j.source_ref->>'detector'='vector_outline_density_v1'"""
    geometry_columns=",j.ocr_regions" if provider_lines else ""
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT j.asset_id,j.page_number,j.kind,j.bbox,j.status,
                    j.ocr_text,j.confidence,j.language,j.error_code{outline_columns}{geometry_columns}
                FROM {n['ocr']} j JOIN {n['docs']} d ON d.doc_id=j.doc_id
                  AND d.source_hash=j.source_hash AND d.extraction_hash=j.extraction_hash
                {outline_join}
                WHERE j.doc_id=%s AND j.source_hash=%s AND j.ocr_hash=%s
                ORDER BY j.page_number,j.asset_id""",(doc_id,source_hash,fingerprint))
            rows=cur.fetchall()
    finally:
        conn.rollback()
        conn.close()
    if len(rows)!=expected_candidates or any(x[4] not in ("TEXT_READY","VISUAL_PENDING") for x in rows):
        raise ValueError("OCR coverage incomplete; retry before enriched publication")
    if expected_asset_digest is not None:
        digest=hashlib.sha256()
        for row in rows:
            digest.update(row[0].encode("ascii"))
        if digest.hexdigest()!=expected_asset_digest:
            raise ValueError("OCR asset identity mismatch")
    parts=[]
    visual=set()
    for row in rows:
        aid,page,kind,bbox,status,text,confidence,language,error=row[:9]
        reconciliation=None
        if reconcile:
            ref,regions,width,height,rotation,elements=row[9:]
            if ref is not None:
                if kind!="vector_region" or status!="TEXT_READY" or not text.strip():
                    raise ValueError("Outline OCR transcription incomplete; review before publication")
                text,reconciliation=reconcile_outline_words(
                    text,regions,ref,bbox,page=page,width=width,height=height,
                    rotation=rotation,elements=elements,dpi=cfg["render_dpi"])
        if kind in ("chart","vector_region") or status=="VISUAL_PENDING":
            visual.add(page)
        if status=="TEXT_READY" and text.strip():
            provenance={"asset_id":aid,"ocr_hash":fingerprint,"bbox":bbox,
                        "confidence":confidence,"language":language,"source_facts_verified":False}
            if provider_lines:
                provenance["ocr_word_regions"]=row[9]
            if reconciliation is not None:
                provenance.update({"native_ocr_reconciliation":reconciliation,
                                   "text_offset_reference":"reconciled_ocr_projection"})
            parts.append({"page":page,"kind":"ocr","text":text,"provenance":provenance})
    return parts,sorted(visual)


def coverage_state(profile,doc_id,source_hash,expected_candidates):
    """Read current durable queue eligibility; never reset terminal attempts."""
    from db import get_conn
    n=tables(profile)
    fingerprint=ocr_fingerprint(settings(profile))
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT j.status,j.error_code,count(*),
                MIN(CASE WHEN j.status IN ('PENDING','RETRY_WAIT') THEN
                    GREATEST(0,EXTRACT(EPOCH FROM j.next_attempt_at-now()))
                  WHEN j.status='RUNNING' THEN
                    GREATEST(0,EXTRACT(EPOCH FROM COALESCE(j.lease_until,now())-now()))
                  ELSE NULL END)
                FROM {n['ocr']} j JOIN {n['docs']} d ON d.doc_id=j.doc_id
                  AND d.source_hash=j.source_hash AND d.extraction_hash=j.extraction_hash
                WHERE j.doc_id=%s AND j.source_hash=%s AND j.ocr_hash=%s
                GROUP BY j.status,j.error_code""",(doc_id,source_hash,fingerprint))
            rows=cur.fetchall()
    finally:
        conn.rollback()
        conn.close()
    statuses=Counter()
    errors=Counter()
    delays=[]
    for status,error,count,delay in rows:
        statuses[status]+=count
        if error:
            errors[str(error)]+=count
        if delay is not None:
            delays.append(float(delay))
    if sum(statuses.values())!=expected_candidates:
        code="OCR_ASSET_SET_MISMATCH"
    elif statuses["FAILED_TERMINAL"]:
        code="OCR_TERMINAL_ASSET_FAILURE"
    elif not delays:
        code="OCR_COVERAGE_STATE_MISMATCH"
    else:
        code=None
    return {"statuses":dict(statuses),"errors":dict(errors),"terminal_code":code,
            "next_delay_seconds":max(.2,min(delays)) if delays else None}


def visual_plan(profile,*,doc_id=None):
    """Current-version visual workload, not a claim of semantic coverage.

    Classify pages by why the existing policy escalates them. A chart with
    OCR text still needs interpretation; no-text regions are not discarded.
    """
    from db import get_conn
    if doc_id is not None and (not isinstance(doc_id,str) or len(doc_id)!=64
                              or any(c not in "0123456789abcdef" for c in doc_id)):
        raise ValueError("Full document ID required")
    n=tables(profile)
    fingerprint=ocr_fingerprint(settings(profile))
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""WITH per_page AS (
                SELECT j.doc_id,j.source_hash,j.page_number,COUNT(*) AS assets,
                       BOOL_OR(j.kind='vector_region') AS vector,
                       BOOL_OR(j.status='VISUAL_PENDING') AS pending,
                       BOOL_OR(j.kind='chart') AS chart
                FROM {n['ocr']} j JOIN {n['docs']} d ON d.doc_id=j.doc_id
                    AND d.source_hash=j.source_hash AND d.extraction_hash=j.extraction_hash
                WHERE j.ocr_hash=%s AND (%s IS NULL OR j.doc_id=%s)
                  AND (j.kind IN ('chart','vector_region') OR j.status='VISUAL_PENDING')
                  AND j.status IN ('TEXT_READY','VISUAL_PENDING')
                GROUP BY j.doc_id,j.source_hash,j.page_number
            ) SELECT doc_id,source_hash,COUNT(*),SUM(assets),MIN(page_number),
                     COUNT(*) FILTER (WHERE vector),
                     COUNT(*) FILTER (WHERE pending AND NOT vector),
                     COUNT(*) FILTER (WHERE chart AND NOT pending AND NOT vector)
              FROM per_page GROUP BY doc_id,source_hash ORDER BY doc_id""",
              (fingerprint,doc_id,doc_id))
            rows=cur.fetchall()
        documents=[{"doc_id":r[0],"source_hash":r[1],"pages":int(r[2]),"assets":int(r[3]),
                    "first_page":r[4],"vector_region_pages":int(r[5]),
                    "other_visual_pending_pages":int(r[6]),"chart_text_ready_only_pages":int(r[7])}
                   for r in rows]
        return {"documents":documents,"pages":sum(r["pages"] for r in documents),
                "writes":False,"cloud_calls":False,"coverage_verified":False}
    finally:
        conn.rollback()
        conn.close()


def visual_page_selected(profile,doc_id,source_hash,page):
    """The probe may only send an asset page selected by the existing policy."""
    from db import get_conn
    n=tables(profile)
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT EXISTS (
                SELECT 1 FROM {n['ocr']} j JOIN {n['docs']} d ON d.doc_id=j.doc_id
                  AND d.source_hash=j.source_hash AND d.extraction_hash=j.extraction_hash
                WHERE j.doc_id=%s AND j.source_hash=%s AND j.page_number=%s AND j.ocr_hash=%s
                  AND j.status IN ('TEXT_READY','VISUAL_PENDING')
                  AND (j.kind IN ('chart','vector_region') OR j.status='VISUAL_PENDING'))""",
                (doc_id,source_hash,page,ocr_fingerprint(settings(profile))))
            return cur.fetchone()[0]
    finally:
        conn.rollback()
        conn.close()


def status(profile,*,doc_id=None):
    from db import get_conn
    n=tables(profile)
    ocr_hash=ocr_fingerprint(settings(profile))
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT j.status,count(*)
                FROM {n['ocr']} AS j
                JOIN {n['docs']} AS d ON d.doc_id=j.doc_id
                    AND d.source_hash=j.source_hash
                    AND d.extraction_hash=j.extraction_hash
                WHERE j.ocr_hash=%s
                  AND (%s IS NULL OR j.doc_id=%s)
                GROUP BY j.status ORDER BY j.status
            """,(ocr_hash,doc_id,doc_id))
            rows=cur.fetchall()
        return {"statuses":dict(rows),"writes":False}
    finally:
        conn.rollback()
        conn.close()


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("validate","init","discover",
                                            "enqueue","run","status"))
    parser.add_argument("--profile",required=True)
    parser.add_argument("--doc-id")
    parser.add_argument("--all-docs",action="store_true",
                        help="Explicitly allow OCR execution across all queued documents")
    parser.add_argument("--max-docs",type=int,default=1)
    parser.add_argument("--max-jobs",type=int,default=100)
    parser.add_argument("--workers",type=int)
    parser.add_argument("--retry-only",action="store_true",
                        help="Run eligible RETRY_WAIT jobs only; requires --doc-id")
    parser.add_argument("--apply",action="store_true",
                        help="Required before any DDL, enqueue, or cloud OCR calls")
    args=parser.parse_args(argv)
    if args.retry_only and (args.command!="run" or not args.doc_id
                            or args.all_docs):
        parser.error("--retry-only requires run --doc-id, never --all-docs")
    if not 1<=args.max_docs<=100000 or not 1<=args.max_jobs<=1000000:
        parser.error("Invalid bounded run limits")
    from processing_profile import load_profile
    profile=load_profile(args.profile)
    cfg=settings(profile)
    if args.command=="validate":
        answer={"valid":True,"writes":False,"source":tables(profile)["published"],
                "output":tables(profile)["ocr"],"options":cfg}
    elif args.command=="init":
        answer=init(profile,apply=args.apply)
    elif args.command in ("discover","enqueue"):
        answer=enqueue(profile,doc_id=args.doc_id,max_docs=args.max_docs,
                       apply=args.command=="enqueue" and args.apply)
    elif args.command=="status":
        answer=status(profile,doc_id=args.doc_id)
    else:
        if not args.apply:
            parser.error("OCR run requires --apply; no implicit cloud calls")
        if bool(args.doc_id)==bool(args.all_docs):
            parser.error("OCR run requires exactly one of --doc-id or --all-docs")
        answer=run(profile,max_jobs=args.max_jobs,workers=args.workers,
                   doc_id=args.doc_id,retry_only=args.retry_only)
    print(json.dumps(answer,indent=2,ensure_ascii=False))
    failed=answer.get("statuses",{})
    return int(failed.get("FAILED_TERMINAL",0)>0
               or (args.command=="run" and failed.get("RETRY_WAIT",0)>0))


if __name__=="__main__":
    raise SystemExit(main())

