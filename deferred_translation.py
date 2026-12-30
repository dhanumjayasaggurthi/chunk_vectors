"""Source-versioned PDF translation staging; never an embedding input table."""
import concurrent.futures
import hashlib
import json
from collections import Counter
from datetime import datetime


def names(profile):
    from reuse_materialize import identifiers
    from profile_store import _safe_identifier
    n=identifiers(profile)
    return {k:n["schema"]+"."+_safe_identifier(n["table_name"]+s)
            for k,s in (("docs","_trans_docs"),("rows","_trans_rows"))}


def init(profile):
    from db import get_conn
    n=names(profile)
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""CREATE TABLE IF NOT EXISTS {n['docs']} (
                doc_id text PRIMARY KEY,profile_hash text NOT NULL,source_hash text NOT NULL,
                source_binding jsonb NOT NULL,chunk_count integer NOT NULL CHECK(chunk_count>0),
                state text NOT NULL DEFAULT 'PENDING' CHECK(state IN ('PENDING','FAILED')))""")
            cur.execute(f"""CREATE TABLE IF NOT EXISTS {n['rows']} (
                doc_id text NOT NULL REFERENCES {n['docs']}(doc_id) ON DELETE CASCADE,
                chunk_index integer NOT NULL,native_text text,model_text text,prepared_row jsonb NOT NULL,
                PRIMARY KEY(doc_id,chunk_index),CHECK((native_text IS NULL) <> (model_text IS NULL)))""")
        conn.commit()
    finally:
        conn.close()


def require_initialized(profile):
    from db import get_conn
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            for relation in names(profile).values():
                cur.execute("SELECT to_regclass(%s)",(relation,))
                if cur.fetchone()[0] is None:
                    raise ValueError("Translation staging missing; run init --apply with enable_translation=false")
    finally:
        conn.rollback()
        conn.close()


def stage(profile,output,doc,digest,binding,version,rows):
    from db import get_conn
    from psycopg2.extras import execute_values
    from reuse_materialize import _native_publication_version
    if not binding or binding.get("format")!="pdf" or not version or not rows:
        raise ValueError("Deferred translation requires bound PDF chunks")
    n=names(profile)
    values=[]
    for i,row in enumerate(rows):
        if len(row)!=16 or row[1:4]!=(doc,profile["_fingerprint"],i) or not isinstance(row[6],str) or not row[6].strip():
            raise ValueError("Invalid staged chunk")
        meta=json.loads(row[13])
        if "translation" in meta:
            raise ValueError("Staged input already translated")
        model=meta.get("source_kind")=="visual_model"
        payload=list(row);payload[6]=None
        values.append((doc,i,None if model else row[6],row[6] if model else None,json.dumps(payload,ensure_ascii=False)))
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            if _native_publication_version(cur,profile,doc,lock=True)!=version:
                raise ValueError("Native version changed before staging")
            cur.execute(f"SELECT 1 FROM {output['status']} WHERE doc_id=%s",(doc,))
            if cur.fetchone():
                raise ValueError("Deferred staging refuses existing English publication")
            cur.execute(f"SELECT source_hash,source_binding,chunk_count,profile_hash FROM {n['docs']} WHERE doc_id=%s FOR UPDATE",(doc,))
            if cur.fetchone()==(digest,binding,len(rows),profile["_fingerprint"]):
                cur.execute(f"SELECT count(*) FROM {n['rows']} WHERE doc_id=%s",(doc,))
                if cur.fetchone()[0]!=len(rows):
                    raise ValueError("Staged count mismatch")
                return "SKIPPED"
            cur.execute(f"DELETE FROM {n['docs']} WHERE doc_id=%s",(doc,))
            cur.execute(f"""INSERT INTO {n['docs']}(doc_id,profile_hash,source_hash,source_binding,chunk_count)
                VALUES(%s,%s,%s,%s::jsonb,%s)""",(doc,profile["_fingerprint"],digest,json.dumps(binding),len(rows)))
            execute_values(cur,f"INSERT INTO {n['rows']} (doc_id,chunk_index,native_text,model_text,prepared_row) VALUES %s",
                           values,template="(%s,%s,%s,%s,%s::jsonb)",page_size=200)
        conn.commit()
        return "SUCCESS"
    finally:
        conn.rollback()
        conn.close()


def read(profile,doc):
    from db import get_conn
    n=names(profile)
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cur.execute(f"SELECT source_hash,source_binding,chunk_count,profile_hash FROM {n['docs']} WHERE doc_id=%s",(doc,))
            marker=cur.fetchone()
            if marker is None:
                return None,[]
            digest,binding,count,fingerprint=marker
            if fingerprint!=profile["_fingerprint"] or binding.get("format")!="pdf":
                raise ValueError("Pending profile mismatch")
            cur.execute(f"SELECT chunk_index,native_text,model_text,prepared_row FROM {n['rows']} WHERE doc_id=%s ORDER BY chunk_index",(doc,))
            rows=[]
            for i,native,model,payload in cur:
                if i!=len(rows) or len(payload)!=16 or payload[1:4]!=[doc,fingerprint,i] or payload[6] is not None:
                    raise ValueError("Pending chunk identity mismatch")
                is_model=json.loads(payload[13]).get("source_kind")=="visual_model"
                if is_model!=(native is None) or (native is None)==(model is None):
                    raise ValueError("Pending provenance mismatch")
                payload[6]=model if is_model else native
                rows.append(tuple(payload))
            if len(rows)!=count or not rows:
                raise ValueError("Pending chunk coverage mismatch")
            return marker,rows
    finally:
        conn.rollback()
        conn.close()


def translate_one(profile,output,doc,translator):
    from db import get_conn
    from profile_store import profile_document_lock
    from reuse_materialize import save_document,_native_publication_version
    n=names(profile)
    with profile_document_lock(doc,profile["_fingerprint"]) as acquired:
        if not acquired:
            return "BUSY"
        marker,rows=read(profile,doc)
        if marker is None:
            return "SKIPPED"
        digest,binding,count,fingerprint=marker
        version=(binding["source_sha256"],binding["extraction_hash"],binding["physical_pages"],
                 datetime.fromisoformat(binding["native_completed_at"]))
        try:
            conn=get_conn()
            try:
                with conn.cursor() as cur:
                    if _native_publication_version(cur,profile,doc)!=version:
                        raise ValueError("Stale native source")
                    cur.execute(f"SELECT 1 FROM {output['status']} WHERE doc_id=%s",(doc,))
                    if cur.fetchone():
                        raise ValueError("Existing final publication")
            finally:
                conn.rollback()
                conn.close()
            result=translator.apply_rows(rows,profile,{})
            final_digest=hashlib.sha256((digest+"|deferred-v1|"+translator.identity).encode()).hexdigest()
            save_document(doc,final_digest,profile,output,result,expected_native_version=version,
                          source_binding=binding,pending_marker=marker)
            return "SUCCESS"
        except Exception:
            conn=get_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(f"UPDATE {n['docs']} SET state='FAILED' WHERE doc_id=%s AND source_hash=%s",(doc,digest))
                conn.commit()
            finally:
                conn.close()
            return "FAILED"


def run(profile,translator,*,workers,max_docs,retry_failed=False):
    from db import get_conn
    from reuse_materialize import verify_output
    output=verify_output(profile)
    require_initialized(profile)
    if not output.get("source_binding"):
        raise ValueError("Source binding required")
    n=names(profile)
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT doc_id FROM {n['docs']} WHERE profile_hash=%s
                AND (state='PENDING' OR (%s AND state='FAILED')) ORDER BY doc_id LIMIT %s""",
                (profile["_fingerprint"],retry_failed,max_docs))
            ids=[x[0] for x in cur.fetchall()]
    finally:
        conn.rollback()
        conn.close()
    counts=Counter()
    source=iter(ids)
    with translator.shared_runtime(),concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        pending=set()
        def refill():
            while len(pending)<workers:
                doc=next(source,None)
                if doc is None:break
                pending.add(pool.submit(translate_one,profile,output,doc,translator))
        refill()
        while pending:
            done,pending=concurrent.futures.wait(pending,return_when=concurrent.futures.FIRST_COMPLETED)
            for f in done:counts[f.result()]+=1
            refill()
    return {"selected_documents":len(ids),"outcomes":dict(counts)}
