"""Optional translation of already-published native-first chunks.

No new staging table, no PDF reads, no loss of existing retrieval on failure.
An atomic document update preserves chunk IDs and invalidates only changed
embedding inputs. The existing translation runtime handles batching and quota.
"""
import concurrent.futures
import json
import logging
from collections import Counter
from datetime import datetime


def translate_one(profile, output, doc, translator):
    from db import get_conn
    from profile_store import profile_document_lock
    from reuse_materialize import _native_publication_version
    from psycopg2.extras import execute_values

    with profile_document_lock(doc,profile["_fingerprint"]) as acquired:
        if not acquired:
            return "BUSY"
        marker=None
        try:
            conn=get_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    cur.execute(f"""SELECT source_hash,source_binding,chunk_count,translation_state
                        FROM {output['status']} WHERE doc_id=%s AND profile_hash=%s""",
                        (doc,profile["_fingerprint"]))
                    marker=cur.fetchone()
                    if marker is None or marker[3]=="COMPLETE":
                        return "SKIPPED"
                    digest,binding,expected,state=marker
                    if not binding:
                        raise ValueError("Missing source-bound publication")
                    version=None
                    if binding.get("format")=="pdf":
                        version=(binding["source_sha256"],binding["extraction_hash"],binding["physical_pages"],
                                 datetime.fromisoformat(binding["native_completed_at"]))
                        if _native_publication_version(cur,profile,doc)!=version:
                            raise ValueError("Stale native publication")
                    cur.execute(f"""SELECT chunk_id,doc_id,profile_hash,chunk_index,file_path,file_name,
                        native_text,chunk_text,page_start,page_end,section_title,headers::text,
                        document_metadata::text,chunk_metadata::text,content_types::text,metadata_evidence::text
                        FROM {output['table']} WHERE doc_id=%s ORDER BY chunk_index""",(doc,))
                    rows=cur.fetchall()
                    if len(rows)!=expected or not rows:
                        raise ValueError("Published chunk coverage mismatch")
                    prepared=[]
                    for i,row in enumerate(rows):
                        meta=json.loads(row[13])
                        derived=meta.get("source_kind") in ("visual_model","table_summary")
                        if row[1:4]!=(doc,profile["_fingerprint"],i) or "translation" in meta:
                            raise ValueError("Unexpected existing translation or row identity")
                        if derived:
                            if row[6] is not None or meta.get("text_status")!="DERIVED_ONLY":
                                raise ValueError("Derived text provenance mismatch")
                        elif row[6]!=row[7] or meta.get("text_status")!="NATIVE_ONLY":
                            raise ValueError("Native text provenance mismatch")
                        prepared.append(row[:6]+(row[7],row[7])+row[8:])
            finally:
                conn.rollback()
                conn.close()
            translated=translator.apply_rows(prepared,profile,{})
            if len(translated)!=len(rows):
                raise ValueError("Translation row count mismatch")
            values=[]
            for old,new in zip(rows,translated):
                meta=json.loads(new[13])
                if (new[:6]!=old[:6] or new[6]!=old[6] or new[8:13]!=old[8:13]
                        or new[14:]!=old[14:] or not isinstance(new[7],str) or not new[7].strip()
                        or meta.get("translation",{}).get("target_language")!="en"):
                    raise ValueError("Translation changed source identity or metadata")
                values.append((old[0],old[7],new[7],old[13],new[13]))
            conn=get_conn()
            try:
                with conn.cursor() as cur:
                    if version is not None and _native_publication_version(cur,profile,doc,lock=True)!=version:
                        raise ValueError("Native publication changed during translation")
                    cur.execute(f"""SELECT source_hash,source_binding,chunk_count,translation_state
                        FROM {output['status']} WHERE doc_id=%s AND profile_hash=%s FOR UPDATE""",
                        (doc,profile["_fingerprint"]))
                    if cur.fetchone()!=marker:
                        raise ValueError("Publication changed during translation")
                    # Lock only changed rows during the short DB transaction.
                    # The embedding engine fences its commits by input hash.
                    updated=execute_values(cur,f"""UPDATE {output['table']} c SET
                        chunk_vector=CASE WHEN c.chunk_text IS DISTINCT FROM v.english THEN NULL ELSE c.chunk_vector END,
                        embedding_processing_note=CASE WHEN c.chunk_text IS DISTINCT FROM v.english THEN NULL ELSE c.embedding_processing_note END,
                        chunk_text=v.english,chunk_metadata=v.new_metadata
                        FROM (VALUES %s) v(chunk_id,old_text,english,old_metadata,new_metadata)
                        WHERE c.chunk_id=v.chunk_id AND c.chunk_text=v.old_text
                        AND c.chunk_metadata=v.old_metadata
                        RETURNING c.chunk_id""",values,
                        template="(%s,%s,%s,%s::jsonb,%s::jsonb)",page_size=200,fetch=True)
                    if len(updated)!=expected:
                        raise ValueError("Translation publication reconciliation failed")
                    cur.execute(f"UPDATE {output['status']} SET translation_state='COMPLETE' WHERE doc_id=%s",(doc,))
                conn.commit()
            finally:
                conn.rollback()
                conn.close()
            return "SUCCESS"
        except Exception as exc:
            logging.getLogger(__name__).error("Published translation failed doc=%s code=%s",doc[:12],type(exc).__name__)
            if marker is not None and marker[3]!="COMPLETE":
                conn=get_conn()
                try:
                    with conn.cursor() as cur:
                        cur.execute(f"""UPDATE {output['status']} SET translation_state='FAILED'
                            WHERE doc_id=%s AND profile_hash=%s AND source_hash=%s
                            AND translation_state=%s""",(doc,profile["_fingerprint"],marker[0],marker[3]))
                    conn.commit()
                finally:
                    conn.close()
            return "FAILED"


def run(profile,translator,*,workers,max_docs,retry_failed=False):
    from db import get_conn
    from reuse_materialize import verify_output
    output=verify_output(profile)
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT doc_id FROM {output['status']} WHERE profile_hash=%s
                AND (translation_state='PENDING' OR (%s AND translation_state='FAILED'))
                ORDER BY doc_id LIMIT %s""",(profile["_fingerprint"],retry_failed,max_docs))
            ids=[r[0] for r in cur.fetchall()]
    finally:
        conn.rollback()
        conn.close()
    counts=Counter()
    iterator=iter(ids)
    with translator.shared_runtime(),concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        active=set()
        def refill():
            while len(active)<workers:
                doc=next(iterator,None)
                if doc is None:
                    break
                active.add(pool.submit(translate_one,profile,output,doc,translator))
        refill()
        while active:
            done,active=concurrent.futures.wait(active,return_when=concurrent.futures.FIRST_COMPLETED)
            for future in done:
                counts[future.result()]+=1
            refill()
    return {"selected_documents":len(ids),"outcomes":dict(counts),
            "retrieval_available_during_translation":True}
