"""Public regulatory source-mode integration and bounded discovery stress.

Real PostgreSQL, real PDF/DOCX adapters, local HTTP S3 emulator.
No cloud OCR, visual, translation or embedding calls. Unapproved enrichment
remains blocked, never replaced by fabricated successful text. Test uploads
are fixture setup, never ingestion operations.
"""
from __future__ import annotations
import argparse
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
from urllib.parse import urlsplit
import uuid
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/"tests"))

def save_report(path,data):
    tmp=path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data,indent=2,sort_keys=True,default=str),encoding="utf-8")
    tmp.replace(path)

def acquire(item,manifest,root):
    import requests
    import fitz
    target=root/item["name"]
    digest=hashlib.sha256()
    size=0
    hosts={"www.govinfo.gov","govinfo.gov","assets.publishing.service.gov.uk"}
    if urlsplit(item["url"]).hostname not in hosts:
        raise ValueError("Unapproved regulatory source host")
    for attempt in range(3):
        try:
            digest=hashlib.sha256()
            size=0
            with requests.get(item["url"],stream=True,timeout=(manifest["connect_timeout"],manifest["read_timeout"])) as response:
                response.raise_for_status()
                if urlsplit(response.url).hostname not in hosts:
                    raise ValueError("Unapproved redirect")
                with target.open("wb") as out:
                    for block in response.iter_content(1024*1024):
                        size+=len(block)
                        if size>manifest["max_download_bytes"]:
                            raise ValueError("Public download byte budget exceeded")
                        out.write(block)
                        digest.update(block)
            if target.suffix.lower()==".pdf":
                with fitz.open(target) as pdf:
                    if not pdf.is_pdf or pdf.is_encrypted or not pdf.page_count:
                        raise ValueError("Invalid public PDF")
                    pages=pdf.page_count
            else:
                with zipfile.ZipFile(target) as docx:
                    if "word/document.xml" not in docx.namelist():
                        raise ValueError("Invalid public DOCX")
                pages=None
            return {**item,"sha256":digest.hexdigest(),"bytes":size,"pages":pages}
        except Exception:
            target.unlink(missing_ok=True)
            if attempt==2:
                raise
            time.sleep(2**attempt)

def execute(d,name):
    from evidence_lifecycle import evidence_session,configured_reference
    from streaming_ingestion import run
    with evidence_session(d["evidence"],exclusive=True):
        return run(d,d["receipts"]/(name+".jsonl"),policy=configured_reference(d))

def snapshot(d):
    from db import get_conn
    from page_stage import names
    from reuse_materialize import identifiers
    native=names(d["capture"])
    retrieval=identifiers(d["retrieval"])
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT file_name,source_hash,page_number,content_sha256,file_path
                FROM {native['published']} ORDER BY file_name,page_number""")
            pages={}
            for filename,source,page,digest,uri in cur:
                if d["source_config"]["type"]!="nas":
                    assert uri.startswith("s3://"),uri
                pages.setdefault(filename,[]).append((source,page,digest))
            cur.execute(f"""SELECT c.file_name,c.chunk_index,c.native_text,c.chunk_text,
                c.page_start,c.page_end,c.section_title,c.file_path,s.source_binding
                FROM {retrieval['table']} c JOIN {retrieval['status']} s ON s.doc_id=c.doc_id
                ORDER BY c.file_name,c.chunk_index""")
            chunks={}
            for filename,index,native_text,text,start,end,section,uri,binding in cur:
                if d["source_config"]["type"]!="nas":
                    assert uri.startswith("s3://"),uri
                value=json.dumps([index,native_text,text,start,end,section,binding.get("source_sha256")],
                                 ensure_ascii=False,sort_keys=True,default=str).encode()
                chunks.setdefault(filename,[]).append(hashlib.sha256(value).hexdigest())
            return {"native_pages":pages,"retrieval_chunks":chunks}
    finally:
        conn.rollback()
        conn.close()

def config_for(root,source,mode,endpoint,workers,download_workers,upstream,bucket):
    from test_production import fixture,save
    from production import resolve_configuration
    from retention_batch import settings
    from page_stage import init
    from reuse_materialize import init_output
    from deferred_ocr import init as init_ocr
    root.mkdir()
    path,c=fixture(root)
    # fixture's synthetic setup document is never ingested. The actual source
    # root contains only the checksum-verified official public corpus.
    shutil.rmtree(root/"source")
    (root/"downloads").mkdir()
    token=uuid.uuid4().hex[:10]
    c["POSTGRES"].update(native_table="native_"+token,chunk_table="chunks_"+token,pool_max_connections="16")
    c["PIPELINE"].update(text_contract="multilingual_v1",enable_translation="false",enable_embeddings="false")
    c["DEPLOYMENT"].update(source_root=str(source),inventory="",overlap_enrichment="true",
        authorized_translation="false",authorized_ocr="false",authorized_visual_llm="false",
        shared_ocr_runtime="false",shared_visual_runtime="false",finish_workers="2",ocr_read_workers="1")
    c["RETENTION"]["authorized_docx_derivatives"]="true"
    c["PATHS"]["source_type"]=mode
    c["S3"].update(bucket=bucket,prefix="regulatory/",endpoint_url=endpoint,region="us-east-1",
        profile="",access_key_id="testing",secret_access_key="testing",session_token="",
        temp_dir=str(root/"downloads"),temp_max_bytes=str(128*1024**2),
        download_workers=str(download_workers),list_page_size="7",read_timeout_seconds="30",
        retry_mode="standard",request_attempts="3",download_attempts="2")
    c["POSTGRES_SOURCE"].update(schema="intake_ci",table=upstream,path_column="file_path",
        filename_column="r_object_id",row_id_column="id",path_mode="uri",fetch_size="7")
    # All worker budgets are fed through the real configuration resolver.
    batch=json.loads(Path(c["DEPLOYMENT"]["batch_profile"]).read_text())
    batch["workers"]=workers
    batch_file=root/"batch.json"
    batch_file.write_text(json.dumps(batch))
    c["DEPLOYMENT"]["batch_profile"]=str(batch_file)
    save(path,c)
    d=resolve_configuration(path)
    init(d["capture"],apply=True)
    init_output(d["retrieval"],apply=True)
    init_ocr(d["capture"],apply=True)
    return d

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest",default=str(ROOT/"tests/unified_public_50_sources.json"))
    parser.add_argument("--report",required=True)
    parser.add_argument("--workers",type=int,default=4)
    parser.add_argument("--download-workers",type=int,default=3)
    parser.add_argument("--inventory-rows",type=int,default=100000)
    args=parser.parse_args()
    if os.getenv("INGESTION_REUSE_TEST_DB")!="1" or os.getenv("PGDATABASE")!="embedding_test":
        raise RuntimeError("Disposable CI database only")
    import boto3
    from botocore.config import Config
    from moto.server import ThreadedMotoServer
    from db import get_conn
    from profile_store import _safe_identifier
    from source_intake import iter_postgres
    from psycopg2.extras import execute_values
    import logging
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    report_path=Path(args.report).resolve()
    manifest=json.loads(Path(args.manifest).read_text())
    assert len(manifest["sources"])==50
    report={"scope":"real native and retrieval processing, PostgreSQL, local HTTP S3 emulator",
            "live_provider_calls":False,"live_aws_verified":False,"requested_documents":50,
            "workers":args.workers,"download_workers":args.download_workers,"modes":{},
            "complete":False,"full_publication_qualified":False}
    save_report(report_path,report)
    server=ThreadedMotoServer(ip_address="127.0.0.1",port=0,verbose=False)
    server.start()
    try:
        host,port=server.get_host_and_port()
        endpoint=f"http://{host}:{port}"
        client=boto3.client("s3",endpoint_url=endpoint,region_name="us-east-1",
            aws_access_key_id="testing",aws_secret_access_key="testing",
            config=Config(s3={"addressing_style":"path"}))
        bucket="regulatory-test-"+uuid.uuid4().hex[:12]
        client.create_bucket(Bucket=bucket)
        with tempfile.TemporaryDirectory(prefix="regulatory-unified-") as tmp:
            root=Path(tmp)
            source=root/"official"/"nested"
            source.mkdir(parents=True)
            tick=time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(max_workers=manifest["download_workers"]) as pool:
                items=list(pool.map(lambda item:acquire(item,manifest,source),manifest["sources"]))
            assert len({item["sha256"] for item in items})==50,"Duplicate public document bytes"
            report.update(sources=items,acquisition_seconds=time.monotonic()-tick,
                          input_bytes=sum(x["bytes"] for x in items),input_pdf_pages=sum(x["pages"] or 0 for x in items))
            save_report(report_path,report)
            for item in items:
                with (source/item["name"]).open("rb") as body:
                    client.put_object(Bucket=bucket,Key="regulatory/nested/"+item["name"],Body=body)
            conn=get_conn()
            upstream="public_inventory_"+uuid.uuid4().hex[:10]
            relation="intake_ci."+_safe_identifier(upstream)
            rows=[(i,"s3://"+bucket+"/regulatory/nested/"+item["name"],item["name"]) for i,item in enumerate(items)]
            extra=[(50,"s3://"+bucket+"/regulatory/missing.pdf","missing.pdf"),(51,None,"empty.pdf"),
                   (52,"s3://"+bucket+"/regulatory/invalid.txt","invalid.txt"),(53,rows[0][1],rows[0][2])]
            with conn:
                with conn.cursor() as cur:
                    cur.execute("CREATE SCHEMA IF NOT EXISTS intake_ci")
                    cur.execute(f"CREATE TABLE {relation}(id bigint PRIMARY KEY,file_path text,r_object_id text)")
                    execute_values(cur,f"INSERT INTO {relation} VALUES %s",rows+extra)
            conn.close()
            snapshots={}
            for mode in ("nas","s3","postgres"):
                d=config_for(root/mode,root/"official",mode,endpoint,args.workers,args.download_workers,upstream,bucket)
                started=time.monotonic()
                cold=execute(d,"cold")
                snapshots[mode]=snapshot(d)
                report["modes"][mode]={"cold":cold,"wall_seconds":time.monotonic()-started,
                    "native_documents":len(snapshots[mode]["native_pages"]),
                    "native_pages":sum(len(x) for x in snapshots[mode]["native_pages"].values()),
                    "retrieval_documents":len(snapshots[mode]["retrieval_chunks"]),
                    "retrieval_chunks":sum(len(x) for x in snapshots[mode]["retrieval_chunks"].values())}
                save_report(report_path,report)
                assert cold["all_documents_accounted"],cold
                if mode!="nas":
                    assert cold["temporary_downloads"]["reserved_bytes"]==0,cold
                    assert cold["temporary_downloads"]["peak_reserved_bytes"]<=cold["temporary_downloads"]["temp_max_bytes"],cold
                    assert not list((root/mode/"downloads").rglob("source.part"))
                    assert not list((root/mode/"downloads").rglob("source.pdf"))
                    assert not list((root/mode/"downloads").rglob("source.docx"))
                if mode=="postgres":
                    assert cold["invalid"]==1 and cold["unsupported"]==1,cold
                # Reuse current publications. Unapproved visual content can
                # legitimately be retried but must not be labeled successful.
                replay=execute(d,"replay")
                report["modes"][mode]["replay"]=replay
                assert replay["all_documents_accounted"],replay
                assert replay["skipped"]>=cold["successful"],replay
                save_report(report_path,report)
            report["native_cross_mode_equal"]=all(snapshots[m]["native_pages"]==snapshots["nas"]["native_pages"] for m in ("s3","postgres"))
            report["retrieval_cross_mode_equal"]=all(snapshots[m]["retrieval_chunks"]==snapshots["nas"]["retrieval_chunks"] for m in ("s3","postgres"))
            save_report(report_path,report)
            assert report["native_cross_mode_equal"],"Native page/geometry hashes differ by source mode"
            assert report["retrieval_cross_mode_equal"],"Retrieval content differs by source mode"
            # Source discovery stress uses references to the same 50 genuine
            # documents, not a fabricated document corpus. No downloads here.
            conn=get_conn()
            with conn:
                with conn.cursor() as cur:
                    cur.execute(f"""INSERT INTO {relation} SELECT n+100,file_path,r_object_id
                        FROM generate_series(1,%s) n JOIN {relation} r ON r.id=(n-1)%%50""",(args.inventory_rows,))
            conn.close()
            inv=d["source_config"]["inventory"]
            tick=time.monotonic()
            count=sum(1 for _ in iter_postgres({"inventory":inv}))
            seconds=time.monotonic()-tick
            report["inventory_stress"]={"rows":count,"seconds":seconds,"rows_per_second":count/seconds,"fetch_size":inv["fetch_size"]}
            assert count==args.inventory_rows+54,count
            # Verify the source documents and object bytes were not altered.
            for item in items:
                assert hashlib.sha256((source/item["name"]).read_bytes()).hexdigest()==item["sha256"]
                from contextlib import closing
                with closing(client.get_object(Bucket=bucket,Key="regulatory/nested/"+item["name"])["Body"]) as body:
                    assert hashlib.sha256(body.read()).hexdigest()==item["sha256"]
            report["complete"]=True
            report["full_publication_qualified"]=False
            save_report(report_path,report)
            print("UNIFIED_PUBLIC_SUMMARY="+json.dumps({k:v for k,v in report.items() if k!="sources"},default=str),flush=True)
    finally:
        server.stop()

if __name__=="__main__":
    main()
