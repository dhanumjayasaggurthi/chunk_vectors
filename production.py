"""One config.ini per deployment. No implicit DDL or cloud calls."""
from __future__ import annotations

import argparse
import configparser
import concurrent.futures
import contextlib
import copy
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import uuid
from datetime import datetime,timezone
from pathlib import Path

IDENT=re.compile(r"^[a-z_][a-z0-9_]*$")
ROOT=Path(__file__).resolve().parent


def _ident(value,limit):
    if not isinstance(value,str) or not IDENT.fullmatch(value) or len(value)>limit:
        raise ValueError("Use lowercase safe PostgreSQL identifiers within the configured length limits")
    return value


def _json_profile(path):
    with Path(path).open("rb") as f:
        data=f.read(131073)
    if len(data)>131072:
        raise ValueError("JSON profile exceeds 128 KiB")
    return json.loads(data)


def _integer(section,key,low,high):
    label="["+section.name+"] "+key
    if key not in section or not section.get(key,"").strip():
        raise ValueError("Missing required configuration setting "+label)
    try:
        value=section.getint(key)
    except ValueError:
        raise ValueError("Configuration setting "+label+" must be an integer") from None
    if not low<=value<=high:
        raise ValueError("Configuration setting "+label+f" must be in {low}..{high}")
    return value


def _absolute(section,key):
    path=Path(section[key])
    if not path.is_absolute():
        raise ValueError(key+" must be absolute")
    return path


def resolve_configuration(path="config.ini", *, command=None):
    """Resolve the canonical INI into existing validated profiles. No DB or RPC."""
    from processing_profile import load_profile
    from visual_evidence import load_visual_profile
    from docx_evidence import settings as docx_settings
    from retention_batch import settings as batch_settings
    cfg=configparser.ConfigParser()
    if not cfg.read(path,encoding="utf-8"):
        raise ValueError("Missing local config.ini; copy/merge config.ini.example")
    db=cfg["POSTGRES"]
    dep=cfg["DEPLOYMENT"]
    ret=cfg["RETENTION"]
    native_only=dep.getboolean("native_only",fallback=False)
    if native_only:
        if any(dep.getboolean(key,fallback=False) for key in ("authorized_ocr","authorized_visual_llm","authorized_translation","authorized_embedding","shared_ocr_runtime","shared_visual_runtime","overlap_embeddings")):
            raise ValueError("native_only requires all provider authorizations and shared provider runtimes disabled")
        if any(cfg["PIPELINE"].getboolean(key,fallback=(key=="enable_translation")) for key in ("enable_translation","enable_embeddings","table_summaries_enabled")) or cfg.getboolean("ENRICHMENT","enabled",fallback=False):
            raise ValueError("native_only requires translation, embeddings and optional enrichment disabled")
        if command in ("translate","translate-embed","embed","embed-preview","finish","ocr-init","ocr-enqueue","ocr-run","enrich"):
            raise ValueError("Disable native_only before requesting a provider or full finishing stage")
    for key in ("host","database","user","password"):
        if not db.get(key,"").strip() or db[key].startswith("REPLACE_WITH_"):
            raise ValueError("Configure [POSTGRES] "+key)
    schema=_ident(db["schema"],45)
    target_schema=_ident(db.get("chunk_schema",schema),45)
    folder=db.get("folder","")
    native=_ident(db.get("native_table","").strip() or "native_pages_"+_ident(folder,32),45)
    chunk=_ident(db.get("chunk_table","").strip() or "doc_chunks_"+_ident(folder,32),48)
    relations=[(schema,native+s) for s in ("","_work","_docs","_errors","_visual_ocr")]
    relations.extend((target_schema,chunk+s) for s in ("","_status","_failures"))
    if len(set(relations))!=len(relations):
        raise ValueError("Native, OCR and retrieval table names/companions must not collide")
    dims=_integer(cfg["AZURE_OPENAI_EMBEDDING"],"dimensions",1,16000)
    evidence=_absolute(ret,"root")
    from source_intake import source_settings
    source_config=source_settings(cfg)
    remote=source_config["type"]!="nas"
    if source_config["type"]=="postgres":
        inv=source_config["inventory"]
        if (inv["schema"],inv["table"]) in relations+[(target_schema,chunk+"_source_refs")]:
            raise ValueError("Source inventory must not overlap any destination relation")
    source=None if remote else (_absolute(dep,"source_root") if dep.get("source_root","").strip() else _absolute(cfg["PATHS"],"docs_root"))
    receipts=_absolute(dep,"receipt_dir")
    inventory=_absolute(dep,"inventory") if dep.get("inventory","").strip() else None
    if remote and inventory is not None:
        raise ValueError("Legacy inventory is supported only in NAS mode")
    visual=load_visual_profile(ret["visual_profile"])
    if visual["selection_mode"]!="all_pages":
        raise ValueError("Production capture requires all_pages until selective completeness is validated")
    retained={"root":str(evidence),"policy_id":ret["policy_id"],"renderer":ret["renderer"],
              "authorized_page_derivatives":ret.getboolean("authorized_page_derivatives"),
              "visual_settings":visual}
    read_workers=_integer(dep,"ocr_read_workers",1,32)
    ocr_retained={k:v for k,v in retained.items() if k!="authorized_page_derivatives"}
    ocr_retained["read_workers"]=read_workers
    text_contract=cfg["PIPELINE"].get("text_contract","multilingual_v1")
    if native_only and text_contract!="multilingual_v1":
        raise ValueError("native_only requires multilingual_v1")
    if remote and text_contract!="multilingual_v1":
        raise ValueError("Remote ingestion requires multilingual_v1")
    if text_contract not in ("multilingual_v1","english_v1"):
        raise ValueError("Unsupported production text contract")
    shared={"extraction.schema":schema,"extraction.table":native,
            "extracted_content.schema":schema,"extracted_content.table":native,
            "output.schema":target_schema,"output.table":chunk,"output.text_contract":text_contract,
            "existing_chunks.schema":target_schema,"existing_chunks.table":chunk,
            "existing_chunks.id_column":"chunk_id","existing_chunks.text_column":"chunk_text",
            "existing_chunks.vector_column":"chunk_vector",
            "existing_chunks.note_column":"embedding_processing_note",
            "embedding.dimensions":dims}
    def load(extra):
        return load_profile(dep["policy"],[k+"="+json.dumps(v) for k,v in {**shared,**extra}.items()])
    # The materialization identity excludes host-specific capture/reader paths.
    # Both profiles retain the common configured semantic policy.
    retrieval=load({})
    if native_only and any(retrieval["extraction"].get(key) is not False for key in ("ocr_enabled","table_summaries_enabled","chart_descriptions_enabled")):
        raise ValueError("native_only requires native extraction without inline providers")
    if retrieval["extraction"].get("retained_evidence") is not None or retrieval.get("deferred_ocr",{}).get("retained_evidence") is not None:
        raise ValueError("Configure evidence paths only in [RETENTION], not processing policy")
    if any(k in retrieval["extraction"] for k in ("native_table_prepass","native_open_grid_body","capture_form_widgets")):
        raise ValueError("Configure native table/form options only in [DEPLOYMENT], not processing policy")
    if "native_open_sided_evidence" in retrieval["extraction"] or dep.getboolean("native_open_sided_evidence",fallback=False):
        raise ValueError("Open-sided physical evidence is a qualification-only staging option")
    prepass=dep.getboolean("native_table_prepass",fallback=False)
    open_grid=dep.getboolean("native_open_grid_body",fallback=False)
    form_widgets=dep.getboolean("capture_form_widgets",fallback=False)
    capture=load({"extraction.retained_evidence":retained,
                  "deferred_ocr.render_dpi":visual["dpi"],
                  "deferred_ocr.retained_evidence":ocr_retained,
                  **({"extraction.native_table_prepass":True} if prepass else {}),
                  **({"extraction.native_open_grid_body":True} if open_grid else {}),
                  **({"extraction.capture_form_widgets":True} if form_widgets else {})})
    batch=_json_profile(dep["batch_profile"])
    batch["authorized_receipt_storage"]=ret.getboolean("authorized_receipt_storage")
    batch["authorized_docx_derivatives"]=ret.getboolean("authorized_docx_derivatives")
    batch=batch_settings(batch)
    docx=docx_settings(_json_profile(dep["docx_profile"]))
    limits={k:_integer(dep,k,lo,hi) for k,lo,hi in (
        ("preflight_sample_files",1,100),("preflight_min_free_gib",1,100000),
        ("preflight_statement_timeout_ms",100,120000),("materialize_workers",1,32),
        ("materialize_max_docs",1,10000000),("ocr_max_docs",1,100000),
        ("ocr_max_jobs",1,1000000),("embedding_workers",1,128),
        ("embedding_max_chunks",0,1000000000))}
    # Operational only: do not alter extraction or retrieval profile identity.
    limits["ocr_completion_wait_seconds"]=dep.getint("ocr_completion_wait_seconds",fallback=900)
    if not 1<=limits["ocr_completion_wait_seconds"]<=7200:
        raise ValueError("ocr_completion_wait_seconds must be 1..7200")
    finish_workers=dep.getint("finish_workers",1)
    if not 1<=finish_workers<=8:
        raise ValueError("finish_workers must be 1..8")
    limits["finish_workers"]=finish_workers
    finish_materialize_workers=dep.getint("finish_materialize_workers",1)
    if not 1<=finish_materialize_workers<=min(finish_workers,limits["materialize_workers"]):
        raise ValueError("finish_materialize_workers must be within finish_workers and materialize_workers")
    limits["finish_materialize_workers"]=finish_materialize_workers
    limits["shared_visual_runtime"]=dep.getboolean("shared_visual_runtime",fallback=False)
    limits["shared_ocr_runtime"]=dep.getboolean("shared_ocr_runtime",fallback=False)
    if limits["shared_ocr_runtime"] and not dep.getboolean("authorized_ocr"):
        raise PermissionError("shared_ocr_runtime requires authorized_ocr=true")
    limits["overlap_embeddings"]=dep.getboolean("overlap_embeddings",fallback=False)
    limits["shard_count"]=dep.getint("shard_count",fallback=1)
    limits["shard_index"]=dep.getint("shard_index",fallback=0)
    if not 1<=limits["shard_count"]<=1024 or not 0<=limits["shard_index"]<limits["shard_count"]:
        raise ValueError("shard_index must be in 0..shard_count-1")
    limits["retain_capture_evidence"]=dep.getboolean("retain_capture_evidence",fallback=False)
    limits["retain_failed_evidence"]=dep.getboolean("retain_failed_evidence",fallback=False)
    if retrieval["embedding"]["enabled"] is not False:
        raise ValueError("Deployment policy embedding.enabled must remain false; use explicit embed command")
    vision=None
    if dep.getboolean("authorized_visual_llm",fallback=False):
        from visual_enrichment import settings as model_settings,execution_settings
        model=_json_profile(dep["visual_llm_profile"])
        execution=_json_profile(dep["visual_llm_execution"])
        model["authorized_provider"]=True
        execution["authorized_result_storage"]=True
        model=model_settings(model)
        # Match the exact local adapter contract before any capture or RPC.
        section=model["section"]
        if (not cfg.has_section(section)
                or cfg[section].get("deployment")!=model["deployment"]
                or cfg[section].get("model",cfg[section].get("deployment"))!=model["model"]):
            raise ValueError("MODEL_DEPLOYMENT_MISMATCH: visual profile and configured Azure section differ")
        execution=execution_settings(execution,model)
        vision=(model,execution)
    translation=None
    if dep.getboolean("authorized_translation",fallback=False):
        from translation_stage import production_settings,load_english_proof,translation_fingerprint
        proof=dep.get("translation_english_proof","").strip()
        translation=production_settings({
            "model":dep.get("translation_model","nmt"),
            "rpm":dep.getint("translation_rpm",30),
            "characters_per_minute":dep.getint("translation_characters_per_minute",0),
            "workers":dep.getint("translation_workers",1),
            "max_chars":dep.getint("translation_max_chars",5000),
            "timeout_seconds":dep.getint("translation_timeout_seconds",60),
            "attempts":dep.getint("translation_attempts",3),
            "document_dedup":dep.getboolean("translation_document_dedup",fallback=False),
            "language_routing":dep.get("translation_language_routing","provider"),
            **({"english_proof":str(Path(proof).resolve(strict=True))} if proof else {})})
        if proof:
            load_english_proof(translation["english_proof"],translation_fingerprint(
                provider="google-translate-v2",model=translation["model"],glossary_version="en-auto-source-v1"))
    from optional_enrichment import settings as optional_settings
    optional=optional_settings(cfg["ENRICHMENT"] if cfg.has_section("ENRICHMENT") else cfg["DEFAULT"])
    overlap=dep.getboolean("overlap_enrichment",fallback=False)
    enable_embeddings=cfg["PIPELINE"].getboolean("enable_embeddings",fallback=False)
    enable_translation=cfg["PIPELINE"].getboolean("enable_translation",fallback=True)
    # Standalone stages override only their corresponding in-memory flag.
    # The inline scheduling dependency does not apply to existing-table jobs.
    standalone=command in ("translate","embed","translate-embed","embed-preview")
    translate_requested=command in ("translate","translate-embed")
    embed_requested=command in ("embed","translate-embed")
    enable_translation=enable_translation or translate_requested
    enable_embeddings=enable_embeddings or embed_requested
    if retrieval["chunking"].get("table_storage_mode")=="whole_v1" and enable_translation:
        raise ValueError("Whole-table qualification requires translation disabled")
    if translate_requested and translation is None:
        raise PermissionError("Explicit translation provider authorization required")
    if not standalone and text_contract=="english_v1" and enable_embeddings and not enable_translation:
        raise ValueError("Disable inline embeddings when deferring translation")
    if (embed_requested or (not standalone and enable_embeddings)) and not dep.getboolean("authorized_embedding"):
        raise PermissionError("Embedding switch requires explicit provider authorization")
    if not standalone and limits["overlap_embeddings"] and (not enable_embeddings or limits["embedding_max_chunks"]
            or not retrieval["embedding"]["reuse_existing"]):
        raise ValueError("overlap_embeddings requires authorized uncapped reuse-existing embeddings")
    resource_plan=None
    if (command in ("run","init","plan","preflight") and text_contract=="multilingual_v1"
            and dep.getboolean("auto_tune",fallback=True)):
        from adaptive_resources import configure
        resource_plan=configure(batch,limits,source_config,cap=dep.getint("auto_worker_cap",fallback=32))
    return {"native_only":native_only,"resource_plan":resource_plan,"optional_enrichment":optional,"overlap_enrichment":overlap,"enable_embeddings":enable_embeddings,"enable_translation":enable_translation,"translation":translation,"visual_llm":vision,"capture":capture,"retrieval":retrieval,"batch":batch,"docx":docx,
            "evidence":evidence,"source":source,"receipts":receipts,"inventory":inventory,"source_config":source_config,
            "limits":limits,"relations":relations,
            "authorized_ocr":dep.getboolean("authorized_ocr"),
            "authorized_embedding":dep.getboolean("authorized_embedding"),
            "gcp_key":cfg["GCP"]["gcp_key_path"],
            "pool_enabled":db.getboolean("pool_enabled",fallback=False),
            "pool_max_connections":db.getint("pool_max_connections",fallback=8)}


def plan(d):
    from page_stage import names,extraction_fingerprint
    from reuse_materialize import identifiers
    from deferred_ocr import tables
    native=names(d["capture"])
    output=identifiers(d["retrieval"])
    return {"source_type":d.get("source_config",{}).get("type","nas"),"native_tables":{k:native[k] for k in ("published","work","docs","errors")},
            "ocr_table":tables(d["capture"])["ocr"],
            "retrieval_tables":{k:output[k] for k in ("table","status","failures")},
            "native_fingerprint":extraction_fingerprint(d["capture"]),
            "png_encoding":d["capture"]["extraction"]["retained_evidence"]["visual_settings"].get("png_encoding","mupdf"),
            "native_table_prepass_requested":d["capture"]["extraction"].get("native_table_prepass",False),
            "native_open_grid_body_requested":d["capture"]["extraction"].get("native_open_grid_body",False),
            "capture_form_widgets_requested":d["capture"]["extraction"].get("capture_form_widgets",False),
            "native_table_prepass_qualified_runtime":__import__("native_table_prepass").qualified_runtime(),
            "retrieval_profile_hash":d["retrieval"]["_fingerprint"],
            "table_storage_mode":d["retrieval"]["chunking"].get("table_storage_mode","row_chunks"),
            "whole_table_max_bytes":d["retrieval"]["chunking"].get("whole_table_max_bytes"),
            "resource_plan":d.get("resource_plan"),
            "native_only":d.get("native_only",False),
            "workers_max":d["batch"]["workers"],
            "finish_documents_max":d["limits"].get("finish_workers",1),
            "finish_materialize_workers":d["limits"].get("finish_materialize_workers",1),
            "shared_visual_runtime":d["limits"].get("shared_visual_runtime",False),
            "shared_ocr_runtime":d["limits"].get("shared_ocr_runtime",False),
            "overlap_embeddings":d["limits"].get("overlap_embeddings",False),
            "text_contract":d["retrieval"]["output"]["text_contract"],
            "enable_translation":d.get("enable_translation",True),
            "enable_embeddings":d["enable_embeddings"],
            "translation_rpm":d["translation"]["rpm"] if d.get("translation") else None,
            "translation_characters_per_minute":d["translation"].get("characters_per_minute",0) if d.get("translation") else None,
            "translation_workers":d["translation"]["workers"] if d.get("translation") else None,
            "translation_language_routing":d["translation"].get("language_routing","provider") if d.get("translation") else None,
            "translation_english_proof_enabled":bool(d.get("translation",{} ) and d["translation"].get("english_proof")),
            "translation_document_dedup":bool(d.get("translation") and d["translation"].get("document_dedup",False)),
            "visual_rpm":d["visual_llm"][1]["rpm"] if d.get("visual_llm") else None,
            "visual_tpm":d["visual_llm"][1]["tpm"] if d.get("visual_llm") else None,
            "visual_workers":d["visual_llm"][1]["workers"] if d.get("visual_llm") else None,
            "visual_primary_mode":d["visual_llm"][0].get("primary_mode","legacy") if d.get("visual_llm") else None,
            "staging_min_free_gib":d["batch"].get("staging_min_free_gib",0),
            "writes":False,
            "cloud_calls":False}


def _storage_and_inventory(d):
    from retention_batch import iter_inventory,iter_source_files
    import fitz
    if not d["batch"]["authorized_receipt_storage"]:
        raise PermissionError("Explicit receipt storage approval required")
    expected=d["capture"]["extraction"]["retained_evidence"]["renderer"]
    if expected!=str(fitz.VersionBind):
        raise ValueError("Configured renderer does not match installed PyMuPDF")
    source=d["source"].resolve(strict=True) if d["source"] is not None else None
    evidence=d["evidence"].resolve(strict=True)
    receipts=d["receipts"].resolve(strict=True)
    if source is not None and (not source.is_dir() or not os.access(source,os.R_OK|os.X_OK)):
        raise ValueError("Source root not readable")
    for target in (evidence,receipts):
        if not target.is_dir() or not os.access(target,os.W_OK|os.X_OK):
            raise ValueError("Approved output directory not writable")
        if source is not None and (target==source or source in target.parents):
            raise ValueError("Output directories must be outside the source purge tree")
        if shutil.disk_usage(target).free<d["limits"]["preflight_min_free_gib"]*1024**3:
            raise ValueError("Output filesystem below configured free-space floor")
    if source is None:
        tmp=Path(d["source_config"]["temp_dir"])
        if tmp.is_symlink() or not tmp.is_dir() or not os.access(tmp,os.W_OK|os.X_OK):
            raise ValueError("Remote temporary directory must exist and be writable")
        tmp=tmp.resolve(strict=True)
        if any(tmp==other or tmp in other.parents or other in tmp.parents for other in (evidence,receipts)):
            raise ValueError("Remote temporary directory must be isolated")
        if shutil.disk_usage(tmp).free<d["limits"]["preflight_min_free_gib"]*1024**3:
            raise ValueError("Remote temporary filesystem below free-space floor")
        return {"source_mode":d["source_config"]["type"],"discovered_documents":None,
                "docx_records":0,"sampled_documents":0,"renderer":expected,
                "scope":"Remote source validation is deferred to bounded admission"}
    # Startup checks a bounded sample, not the entire corpus. Per-document
    # readability, authorization and source-version checks run at admission.
    from itertools import islice
    import zipfile
    from contextlib import nullcontext
    from retention_batch import _deadline
    total=sampled=docx_count=expired=unreadable=0
    now=datetime.now(timezone.utc)
    sample_limit=d["limits"]["preflight_sample_files"]
    with (d["inventory"].open("rb") if d["inventory"] else nullcontext()) as f:
        rows=iter_inventory(f,d["batch"]) if f else ({"path":str(path)} for path in iter_source_files(source))
        for row in islice(rows,sample_limit):
            total+=1
            path=Path(row["path"])
            if ".." in path.parts or not path.resolve().is_relative_to(source):
                raise ValueError("Inventory path outside configured source root")
            docx_count+=int(path.suffix.lower()==".docx")
            if "purge_at_utc" in row and _deadline(row["purge_at_utc"])<=now:
                expired+=1
                continue
            try:
                if path.is_symlink() or not path.is_file() or not os.access(path,os.R_OK):
                    raise ValueError("Unreadable sample")
                if path.suffix.lower()==".pdf":
                    with fitz.open(path) as pdf:
                        if pdf.is_encrypted or pdf.page_count<1:
                            raise ValueError("Encrypted or empty PDF")
                else:
                    import zipfile
                    with zipfile.ZipFile(path) as z:
                        if "word/document.xml" not in z.namelist():
                            raise ValueError("Missing DOCX document part")
                sampled+=1
            except (OSError,ValueError,RuntimeError,zipfile.BadZipFile):
                unreadable+=1
    return {"discovered_documents":None,"source_mode":"inventory" if d["inventory"] else "directory",
            "inventory_records":None,"sampled_documents":total,"sampled_readable_sources":sampled,
            "sampled_unreadable_sources":unreadable,"expired_records":expired,"docx_records":docx_count,
            "free_evidence_gib":round(shutil.disk_usage(evidence).free/1024**3,2),
            "free_receipt_gib":round(shutil.disk_usage(receipts).free/1024**3,2),
            "renderer":expected,"source_hashes_verified_by":"capture_worker",
            "scope":"bounded startup sample only; full counts reported during streaming discovery"}


def _database(d,*,before_init=False):
    from db import get_conn
    from page_stage import require_initialized
    from reuse_materialize import verify_output
    from profile_store import _safe_identifier
    conn=get_conn()
    present={}
    try:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SELECT set_config('statement_timeout',%s,true)",
                        (str(d["limits"]["preflight_statement_timeout_ms"]),))
            cur.execute("SELECT current_database(),current_setting('max_connections')::int,"
                        " EXISTS(SELECT 1 FROM pg_type WHERE typname='vector')")
            database,max_connections,vector=cur.fetchone()
            if not vector:
                raise ValueError("DBA must install pgvector before initializing retrieval tables")
            for schema,table in d["relations"]:
                name=_safe_identifier(schema)+"."+_safe_identifier(table)
                cur.execute("SELECT to_regclass(%s)",(name,))
                present[(schema,table)]=cur.fetchone()[0] is not None
                if present[(schema,table)]:
                    for privilege in ("SELECT","INSERT","UPDATE","DELETE"):
                        cur.execute("SELECT has_table_privilege(%s,%s)",(name,privilege))
                        if not cur.fetchone()[0]:
                            raise PermissionError("Missing "+privilege+" on configured relation "+name)
            core=[present[x] for x in d["relations"][:4]]
            chunks=[present[x] for x in d["relations"][5:]]
            if (any(core) and not all(core)) or (any(chunks) and not all(chunks)):
                raise ValueError("Partial table initialization; DBA review required")
            if not before_init and not (all(core) and all(chunks)):
                raise ValueError("Required tables absent; explicit init --apply required")
    finally:
        conn.rollback()
        conn.close()
    # Existing validators perform read-only catalog/profile checks.
    if all(core):
        require_initialized(d["capture"])
    if all(chunks):
        verify_output(d["retrieval"],logical_locators=True)
    return {"database":database,"max_connections":max_connections,"pgvector":vector,
            "native_tables_ready":all(core),"retrieval_tables_ready":all(chunks),
            "ocr_table_exists":present[d["relations"][4]],
            "note":"Catalog and table DML privilege checks; no write probe, sequence grants, storage or SLA certification"}


def preflight(d,*,before_init=False):
    if d["batch"].get("resource_guard") and not sys.platform.startswith("linux"):
        raise ValueError("Adaptive resource profile requires Linux; use fixed profile for Windows validation")
    from page_stage import settings as native_settings
    native_settings(d["capture"])
    if d["pool_enabled"] and d["pool_max_connections"]<2*d["limits"]["materialize_workers"]+1:
        raise ValueError("Shared materialization pool needs 2*workers+1 connections; lower materialize_workers or raise pool limit")
    report=plan(d)
    report["host"]={"cpu_count":os.cpu_count(),"resource_guard_enabled":bool(d["batch"].get("resource_guard"))}
    if sys.platform.startswith("linux"):
        from resource_guard import LinuxMetrics
        _,available,group=LinuxMetrics()()
        report["host"].update(available_memory_gib=round(available/1024**3,2),
                              current_cgroup_memory_gib=round(group/1024**3,2) if group is not None else None)
    if d.get("native_only") and d.get("source_config",{}).get("type")=="postgres" and not before_init:
        from source_intake import require_reference_store
        require_reference_store(d["retrieval"])
    report.update(storage=_storage_and_inventory(d),database=_database(d,before_init=before_init),
                  status="PREFLIGHT_PASSED",purge_safe=False)
    return report


def status(d):
    """Read-only operational counts from existing manifests and the OCR queue.

    No page/chunk payload scans, provider calls, schema initialization, or
    assumption that retrieval's materialization digest equals the PDF hash.
    Counts cover the configured tables, not source inventory or semantic QA.
    """
    from db import get_conn
    from page_stage import names as native_names, extraction_fingerprint
    from reuse_materialize import identifiers
    from deferred_ocr import tables as ocr_tables, settings as ocr_settings, ocr_fingerprint
    native=native_names(d["capture"])
    retrieval=identifiers(d["retrieval"])
    ocr=ocr_tables(d["capture"])["ocr"]
    native_hash=extraction_fingerprint(d["capture"])
    retrieval_hash=d["retrieval"]["_fingerprint"]
    current_ocr_hash=ocr_fingerprint(ocr_settings(d["capture"]))
    report={"writes":False,"cloud_calls":False,"native":None,"retrieval":None,
            "ocr":None,"scope":"Stored manifest totals and current-version OCR jobs; not semantic quality or source freshness certification"}
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cur.execute("SELECT set_config('statement_timeout',%s,true)",
                        (str(d["limits"]["preflight_statement_timeout_ms"]),))
            def exists(relation):
                cur.execute("SELECT to_regclass(%s)",(relation,))
                return cur.fetchone()[0] is not None
            if exists(native["docs"]):
                cur.execute(f"""SELECT extraction_hash,COUNT(*),COALESCE(SUM(page_count),0)
                    FROM {native['docs']} GROUP BY extraction_hash ORDER BY extraction_hash""")
                versions=[{"extraction_hash":h,"documents":int(n),"pages":int(v)}
                          for h,n,v in cur.fetchall()]
                report["native"]={"documents":sum(v["documents"] for v in versions),
                                  "pages":sum(v["pages"] for v in versions),
                                  "configured_extraction_hash":native_hash,
                                  "versions":versions}
            from deferred_translation import names as pending_names
            pending=pending_names(d["retrieval"])
            if exists(pending["docs"]):
                cur.execute(f"""SELECT state,count(*),coalesce(sum(chunk_count),0)
                    FROM {pending['docs']} WHERE profile_hash=%s GROUP BY state""",(retrieval_hash,))
                report["translation_pending"]={s:{"documents":n,"chunks":c} for s,n,c in cur.fetchall()}
            if exists(retrieval["status"]):
                cur.execute(f"""SELECT profile_hash,COUNT(*),COALESCE(SUM(chunk_count),0)
                    FROM {retrieval['status']} GROUP BY profile_hash ORDER BY profile_hash""")
                versions=[{"profile_hash":h,"documents":int(n),"chunks":int(v)}
                          for h,n,v in cur.fetchall()]
                report["retrieval"]={"documents":sum(v["documents"] for v in versions),
                    "chunks":sum(v["chunks"] for v in versions),
                    "configured_profile_hash":retrieval_hash,
                    "profile_matches":all(v["profile_hash"]==retrieval_hash for v in versions),
                    "versions":versions}
                if d["retrieval"]["output"].get("text_contract")=="multilingual_v1":
                    cur.execute(f"""SELECT translation_state,count(*),coalesce(sum(chunk_count),0)
                        FROM {retrieval['status']} WHERE profile_hash=%s GROUP BY translation_state""",(retrieval_hash,))
                    report["translation"]={s:{"documents":n,"chunks":c} for s,n,c in cur.fetchall()}
            if report["native"] is not None and exists(ocr):
                cur.execute(f"""SELECT j.status,COUNT(*) FROM {ocr} j
                    JOIN {native['docs']} n ON n.doc_id=j.doc_id
                     AND n.source_hash=j.source_hash AND n.extraction_hash=j.extraction_hash
                    WHERE n.extraction_hash=%s AND j.ocr_hash=%s
                    GROUP BY j.status ORDER BY j.status""",(native_hash,current_ocr_hash))
                report["ocr"]={"ocr_hash":current_ocr_hash,"statuses":dict(cur.fetchall())}
    finally:
        conn.rollback()
        conn.close()
    return report


def finish_captured(d,receipt,*,records=None,admit=None,published=None,completed=None):
    """Process a bounded window of successful records from this invocation.

    Each feature keeps one coordinator; its internal worker limits and quotas
    do not multiply with the number of in-flight documents.
    Source-native text is never replaced by model content. OCR and model
    results become separately labeled, page-linked chunks in the same table.
    """
    from collections import Counter
    import deferred_ocr as ocr
    from reuse_materialize import run_one,run_docx,verify_output
    from visual_enrichment import run_pages,LocalQuota,safe_failure_code,visual_runtime
    p,q=d["capture"],d["retrieval"]
    native_only=d.get("native_only",False)
    quota=LocalQuota(d["visual_llm"][1]) if d["visual_llm"] else None
    names=verify_output(q)
    from translation_stage import GoogleTranslation
    translation_off=not d.get("enable_translation",True)
    deferred=translation_off and q.get("output",{}).get("text_contract")=="english_v1"
    if not translation_off and not d.get("translation"):
        raise PermissionError("English retrieval requires authorized_translation=true")
    translator=None if translation_off else GoogleTranslation(d["gcp_key"],d["translation"])
    counts=Counter()
    log=logging.getLogger(__name__)
    workers=d["limits"].get("finish_workers",1)
    if type(workers) is not int or not 1<=workers<=8:
        raise ValueError("finish_workers must be 1..8")
    materializers=d["limits"].get("finish_materialize_workers",1)
    if type(materializers) is not int or not 1<=materializers<=min(workers,d["limits"].get("materialize_workers",workers)):
        raise ValueError("Invalid finish materialization worker count")
    shared_ocr=d["limits"].get("shared_ocr_runtime",False)
    if shared_ocr and not d["authorized_ocr"]:
        raise PermissionError("Shared OCR requires authorized OCR")
    if workers>1 and d.get("pool_enabled"):
        from deferred_ocr import settings as ocr_settings
        # Each materializer holds an advisory-lock lease and may need a
        # second lease to load/publish; keep one additional coordinator lease.
        required=(0 if native_only else ocr_settings(p)["workers"])+2*materializers+(workers if shared_ocr else 1)
        if d["pool_max_connections"]<required:
            raise ValueError(f"Parallel finish requires at least {required} pool connections")
    if workers>1 and admit is None and d.get("batch",{}).get("resource_guard"):
        admit=_enrichment_admission(d["batch"])
    stopped=threading.Event()
    systemic={"HTTP_401","HTTP_403","HTTP_404","MODEL_DEPLOYMENT_MISMATCH"}
    shared_visual=bool(d["limits"].get("shared_visual_runtime",False) and d["visual_llm"])
    runtime=None
    ocr_gate=threading.BoundedSemaphore(workers) if shared_ocr else threading.Lock()
    ocr_runtime=None
    ocr_runtime_lock=threading.Lock()
    materialize_gate=threading.BoundedSemaphore(materializers)
    visual_gate=threading.BoundedSemaphore(workers) if shared_visual else threading.Lock()

    class _FinishStopped(Exception):
        pass

    @contextlib.contextmanager
    def stage_gate(gate,doc,stage):
        tick=time.monotonic()
        with gate:
            entered=time.monotonic()
            if stopped.is_set():
                raise _FinishStopped()
            try:
                yield
            except Exception as exc:
                if gate is visual_gate and safe_failure_code(exc) in systemic:
                    stopped.set()
                raise
            finally:
                log.info("finish doc=%s stage_gate=%s wait_seconds=%.3f service_seconds=%.3f",
                         doc[:12],stage,entered-tick,time.monotonic()-entered)

    def run_ocr(doc):
        nonlocal ocr_runtime
        if not shared_ocr:
            return ocr.run(p,max_jobs=d["limits"]["ocr_max_jobs"],doc_id=doc)
        # Lazy initialization: a fully recognized replay opens no extra pool.
        # The finish coordinator closes resources after all document workers.
        with ocr_runtime_lock:
            if ocr_runtime is None:
                ocr_runtime=resources.enter_context(ocr.shared_ocr_runtime(p))
        return ocr_runtime(max_jobs=d["limits"]["ocr_max_jobs"],doc_id=doc)

    def finish_one(row):
        doc=row["doc_id"]
        started=time.monotonic()
        stage="admission"
        failure_code=None
        log.info("finish doc=%s started",doc[:12])
        try:
            if stopped.is_set():
                return "NOT_ADMITTED_SYSTEMIC"
            if native_only and row["format"]!="pdf":
                row.update(failure_stage="native_only",failure_code="NATIVE_ONLY_PDF_REQUIRED")
                return "REVIEW_REQUIRED"
            if row.get("translate_existing"):
                if native_only:
                    raise ValueError("Translation is disabled in native-only mode")
                from published_translation import translate_one
                return translate_one(q,names,doc,translator)
            if row["format"]=="docx":
                if deferred:
                    raise ValueError("Deferred translation currently supports PDFs only")
                stage="docx_materialize"
                with stage_gate(materialize_gate,doc,stage):
                    result=run_docx(d["evidence"],row["capture_id"],q,config=d["docx"],
                                    doc_id=doc,file_name=row["file_name"],allow_logical_locators=True,translator=translator,
                                    expected_source_hash=row["source_sha256"],
                                    **({"review_report":True} if completed is not None else {}))
            else:
                source_kw={}
                if names.get("source_binding") is True:
                    from visual_evidence import capture_identity,_capture_id
                    from page_stage import extraction_fingerprint
                    retained=p["extraction"]["retained_evidence"]
                    expected_capture=_capture_id(capture_identity(row["source_sha256"],
                        retained["visual_settings"],retained["policy_id"],retained["renderer"]))
                    if row["capture_id"]!=expected_capture:
                        raise ValueError("PDF receipt capture identity mismatch")
                    source_kw={"expected_capture_id":expected_capture,
                               "expected_extraction_hash":extraction_fingerprint(p)}
                if native_only:
                    stage="native_materialize"
                    if not source_kw:
                        raise ValueError("Native-only publication requires source binding")
                    with stage_gate(materialize_gate,doc,stage):
                        result=run_one(doc,q,names,enrichment=None,expected_source_hash=row["source_sha256"],protect_existing_vectors=True,**source_kw)
                    log.info("finish doc=%s stage=%s status=%s total_elapsed=%.2fs",
                             doc[:12],stage,result["status"],time.monotonic()-started)
                    return result["status"]
                stage="ocr_discovery"
                tick=time.monotonic()
                with stage_gate(ocr_gate,doc,stage):
                    discovered=row.get("_ocr_discovery")
                    if discovered is None:
                        discovered=ocr.enqueue(p,doc_id=doc,max_docs=1,apply=True)
                        row["_ocr_discovery"]=discovered
                    coverage_args=(p,doc,row["source_sha256"],discovered["candidates"])
                    if "candidate_digest" in discovered:
                        coverage_args+=(discovered["candidate_digest"],)
                    log.info("finish doc=%s stage=%s candidates=%s inserted=%s elapsed=%.2fs",
                             doc[:12],stage,discovered["candidates"],discovered["inserted"],time.monotonic()-tick)
                    stage="ocr"
                    tick=time.monotonic()
                    # Complete OCR does not need another provider pool on replay.
                    try:
                        parts,visual_pages=ocr.retrieval_results(*coverage_args)
                        log.info("finish doc=%s OCR coverage already complete",doc[:12])
                    except ValueError as exc:
                        if str(exc)!="OCR coverage incomplete; retry before enriched publication":
                            raise
                        if not d["authorized_ocr"]:
                            raise PermissionError("OCR provider approval required for visual source")
                        report=run_ocr(doc)
                        log.info("finish doc=%s OCR processed=%s statuses=%s",
                                 doc[:12],report["processed"],report["statuses"])
                        try:
                            parts,visual_pages=ocr.retrieval_results(*coverage_args)
                        except ValueError as incomplete:
                            if str(incomplete)!="OCR coverage incomplete; retry before enriched publication":
                                raise
                            state=ocr.coverage_state(p,doc,row["source_sha256"],discovered["candidates"])
                            row["ocr_queue_statuses"]=state["statuses"]
                            row["ocr_queue_errors"]=state["errors"]
                            if state["terminal_code"]:
                                failure_code=state["terminal_code"]
                                raise RuntimeError(failure_code)
                            now=time.monotonic()
                            if report["processed"] or "_ocr_wait_since" not in row:
                                row["_ocr_wait_since"]=now
                            left=d["limits"].get("ocr_completion_wait_seconds",900)-(now-row["_ocr_wait_since"])
                            if left<=0:
                                row.update(failure_stage="ocr",failure_code="OCR_RETRY_DEFERRED")
                                return "OCR_RETRY_DEFERRED"
                            row["_ocr_retry_at"]=now+min(left,state["next_delay_seconds"])
                            log.info("finish doc=%s OCR_RETRY_WAIT statuses=%s delay_seconds=%.3f",
                                     doc[:12],state["statuses"],row["_ocr_retry_at"]-now)
                            return "OCR_RETRY_WAIT"
                    log.info("finish doc=%s stage=%s elapsed=%.2fs visual_pages=%s",
                             doc[:12],stage,time.monotonic()-tick,len(visual_pages))
                stage="visual_llm"
                tick=time.monotonic()
                if visual_pages:
                    with stage_gate(visual_gate,doc,stage):
                        if not d["visual_llm"]:
                            raise PermissionError("Visual LLM authorization/configuration required")
                        model,execution=d["visual_llm"]
                        # One bounded pool for the selected pages of this document.
                        # Explicitly close on error so no new work is admitted.
                        observed_pages=set()
                        visual_metrics=Counter()
                        outcomes=run_pages(d["evidence"],((row["capture_id"],n) for n in visual_pages),
                                visual_settings=p["extraction"]["retained_evidence"]["visual_settings"],
                                config=model,execution=execution,include_result=True,quota=quota,
                                document_pages=len(visual_pages),
                                **({"runtime":runtime} if runtime is not None else {}))
                        with contextlib.closing(outcomes) as stream:
                            for outcome in stream:
                                visual_metrics.update(outcome.get("runtime_metrics",{}))
                                visual_metrics["cache_hits"]+=int(outcome["status"]=="SKIPPED_VERIFIED")
                                if outcome["status"] not in ("COMPLETED_UNVERIFIED","SKIPPED_VERIFIED"):
                                    failure_code=outcome.get("error_code",outcome.get("error_type","VISUAL_FAILED"))
                                    log.error("finish doc=%s stage=visual_llm page=%s code=%s",
                                              doc[:12],outcome["source_page"],failure_code)
                                    if failure_code in systemic:
                                        stopped.set()
                                    log.info("finish doc=%s visual_metrics=%s",doc[:12],dict(visual_metrics))
                                    raise RuntimeError("Visual model enrichment failed")
                                observed_pages.add(outcome["source_page"])
                                result=outcome["verified_result"]
                                parts.append({"page":outcome["source_page"],"kind":"visual_model",
                                    "text":"\n".join(
                                        ["[MODEL OBSERVATION — UNVERIFIED] "+item["observation"] for item in result["result"]["observations"]]
                                        +["[MODEL LIMITATION] "+item for item in result["result"]["limitations"]]
                                        +(["[VISUAL RECOVERY LIMITATION] "+result["recovery_note"]]
                                          if result.get("corrective_response") else [])),
                                    "provenance":{"request_id":result["request_id"],"capture_id":row["capture_id"],
                                                  "source_facts_verified":False,
                                                  "corrective_response":result.get("corrective_response",False),
                                                  "visual_contract":result.get("identity",{}).get("contract"),
                                                  "observation_refs":[{"target":item.get("target"),
                                                                       "uncertainty":item.get("uncertainty")}
                                                                      for item in result["result"]["observations"]]}})
                        if observed_pages!=set(visual_pages):
                            if stopped.is_set():
                                raise _FinishStopped()
                            raise RuntimeError("Visual page coverage incomplete")
                        log.info("finish doc=%s visual_pages_completed=%s",doc[:12],len(observed_pages))
                        log.info("finish doc=%s visual_metrics=%s",doc[:12],dict(visual_metrics))
                log.info("finish doc=%s stage=%s elapsed=%.2fs",doc[:12],stage,time.monotonic()-tick)
                stage="translation_materialize"
                tick=time.monotonic()
                parts.sort(key=lambda item:(item["page"],item["kind"],json.dumps(item["provenance"],sort_keys=True)))
                with stage_gate(materialize_gate,doc,stage):
                    result=run_one(doc,q,names,enrichment=parts,expected_source_hash=row["source_sha256"],translator=translator,defer_translation=deferred,**source_kw)
            log.info("finish doc=%s stage=%s status=%s total_elapsed=%.2fs",
                     doc[:12],stage,result["status"],time.monotonic()-started)
            if completed is not None and row["format"]=="docx" and (row.get("unresolved_entries") or row.get("asset_parts") or row.get("chart_parts") or result.get("withheld_review_blocks") or result.get("docx_table_review_required")):
                if result.get("docx_table_review_required"):
                    row.update(failure_stage="docx_table_projection",
                               failure_code="DOCX_LOGICAL_TABLE_REVIEW_REQUIRED")
                return "REVIEW_REQUIRED"
            if published is not None and result["status"] in ("SUCCESS","SKIPPED"):
                published(doc)
            return result["status"]
        except _FinishStopped:
            return "NOT_ADMITTED_SYSTEMIC"
        except Exception as exc:
            code=failure_code or safe_failure_code(exc)
            row.update(failure_stage=stage,failure_code=code)
            log.error("finish doc=%s stage=%s code=%s elapsed=%.2fs",
                      doc[:12],stage,code,time.monotonic()-started)
            # These indicate a provider-wide authorization/deployment problem.
            # Stop additional documents rather than spend more on doomed work.
            if stage=="visual_llm" and code in systemic:
                log.error("finish stopped: systemic visual provider error; fix configuration before retry")
                stopped.set()
            return "FAILED"

    def ready_rows(stream):
        for line in stream:
            if line is None:
                yield None
                continue
            row=json.loads(line)
            if row["status"]=="LOCAL_CAPTURE_VERIFIED":
                yield row

    with contextlib.ExitStack() as resources:
        if translator is not None:
            resources.enter_context(translator.shared_runtime())
        if shared_visual:
            model,execution=d["visual_llm"]
            runtime=resources.enter_context(visual_runtime(d["evidence"],
                visual_settings=p["extraction"]["retained_evidence"]["visual_settings"],
                config=model,execution=execution,quota=quota,stopped=stopped))
        stream=resources.enter_context(Path(receipt).open(encoding="utf-8") if records is None
                                       else contextlib.nullcontext(records))
        import heapq
        # Delayed documents are bounded; workers and gates never sleep for backoff.
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            pending={}
            delayed=[]
            active_docs=set()
            rows=iter(ready_rows(stream))
            exhausted=False
            waiting=None
            serial=0
            window=2*workers

            def final(row,outcome):
                if completed is not None:
                    completed(row,outcome)
                counts[outcome]+=1

            def work(row):
                outcome=finish_one(row)
                if outcome!="OCR_RETRY_WAIT" and completed is not None:
                    completed(row,outcome)
                return outcome

            while pending or delayed or not exhausted or waiting is not None:
                for future in list(pending):
                    if not future.done():
                        continue
                    row=pending.pop(future)
                    outcome=future.result()
                    if outcome=="OCR_RETRY_WAIT":
                        serial+=1
                        heapq.heappush(delayed,(row["_ocr_retry_at"],serial,row))
                    else:
                        active_docs.remove(row["doc_id"])
                        counts[outcome]+=1
                now=time.monotonic()
                while delayed and len(pending)<workers and (delayed[0][0]<=now or stopped.is_set()):
                    _,_,row=heapq.heappop(delayed)
                    if stopped.is_set():
                        active_docs.remove(row["doc_id"])
                        final(row,"NOT_ADMITTED_SYSTEMIC")
                    else:
                        pending[pool.submit(work,row)]=row
                if len(pending)<workers and len(active_docs)<window:
                    if waiting is None and not exhausted:
                        try:
                            waiting=next(rows)
                        except StopIteration:
                            exhausted=True
                        if waiting is None and not exhausted:
                            continue
                    if waiting is not None and waiting["doc_id"] not in active_docs:
                        row,waiting=waiting,None
                        if stopped.is_set():
                            final(row,"NOT_ADMITTED_SYSTEMIC")
                        elif admit is not None and not admit():
                            final(row,"NOT_ADMITTED_RESOURCE")
                        else:
                            active_docs.add(row["doc_id"])
                            pending[pool.submit(work,row)]=row
                        continue
                if pending:
                    concurrent.futures.wait(pending,timeout=.2,return_when=concurrent.futures.FIRST_COMPLETED)
                elif delayed:
                    time.sleep(min(.2,max(0,delayed[0][0]-time.monotonic())))
                elif waiting is not None:
                    raise RuntimeError("Finishing document ownership mismatch")
    return dict(counts)


def _overlap_batch(d):
    """Reserve reader processes from the existing native CPU process budget."""
    cfg=copy.deepcopy(d["batch"])
    readers=d["capture"]["deferred_ocr"]["retained_evidence"]["read_workers"]
    if d["visual_llm"]:
        visual_readers=d["visual_llm"][1]["read_workers"]
        readers=(readers+visual_readers if d["limits"].get("finish_workers",1)>1
                 else max(readers,visual_readers))
    if cfg["workers"]<=readers:
        raise ValueError("Overlap requires worker budget greater than OCR/LLM reader processes")
    cfg["workers"]-=readers
    if cfg.get("resource_guard"):
        cfg["resource_guard"]["initial_workers"]=min(cfg["workers"],cfg["resource_guard"]["initial_workers"])
    return cfg,readers


def _live_receipts(path,done):
    """Read complete, flushed JSONL records; disk is the bounded-memory backlog."""
    path=Path(path)
    while not path.exists():
        if done.wait(.1):
            if not path.exists():
                return
            break
    with path.open("rb") as stream:
        while True:
            start=stream.tell()
            line=stream.readline()
            if line.endswith(b"\n"):
                yield line
                continue
            if done.is_set():
                # Writer has closed/fsynced. Retry once to cover the race
                # between the previous read and producer completion.
                stream.seek(start)
                line=stream.readline()
                if line.endswith(b"\n"):
                    yield line
                    continue
                if line:
                    raise ValueError("Incomplete capture receipt record")
                return
            stream.seek(start)
            done.wait(.1)


def _enrichment_admission(config):
    """One enrichment document at a time; memory pause before new work."""
    if not config.get("resource_guard"):
        return None
    from resource_guard import ResourceGuard
    values={**config["resource_guard"],"initial_workers":1}
    guard=ResourceGuard(values,1)
    abandoned=False
    def admit():
        nonlocal abandoned
        if abandoned:
            return False
        start=time.monotonic()
        while guard.poll()==0:
            if time.monotonic()-start>=values["max_pause_seconds"]:
                abandoned=True
                return False
            time.sleep(values["poll_seconds"])
        return True
    return admit


def run_capture_and_finish(d,receipt,*,overlap=False,finish=False,published=None):
    """Existing capture and provider workers, with optional one-consumer overlap.

    No in-memory document queue or additional database table. Native capture
    keeps priority; provider errors do not stop capturing other documents.
    Optional publication callback admits only committed document chunks.
    """
    from retention_batch import run_batch,run_root
    cfg,readers=_overlap_batch(d) if overlap and finish else (d["batch"],0)
    streaming=bool(overlap and finish)
    finish_kw={"published":published} if published is not None else {}
    def capture():
        kw=dict(docx_config=d["docx"],config=cfg,stream_receipts=streaming)
        if d["inventory"]:
            return run_batch(d["inventory"],receipt,d["capture"],**kw)
        return run_root(d["source"],receipt,d["capture"],**kw)
    if not streaming:
        result=capture()
        if finish:
            result["retrieval"]=finish_captured(d,receipt,**finish_kw)
        return result
    done=threading.Event()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(finish_captured,d,receipt,records=_live_receipts(receipt,done),
                           admit=_enrichment_admission(cfg),**finish_kw)
        try:
            result=capture()
        finally:
            done.set()
        result["retrieval"]=future.result()
    result["overlap"]={"native_worker_max":cfg["workers"],"reserved_reader_processes":readers,
                       "enrichment_documents_in_flight":d["limits"].get("finish_workers",1)}
    return result


def _finish_complete(counts, expected=None):
    """Only complete successful or idempotently skipped publications qualify."""
    finished=counts.get("SUCCESS",0)+counts.get("SKIPPED",0)
    return (finished>0 and (expected is None or finished==expected)
            and not any(n for status,n in counts.items()
                        if status not in ("SUCCESS","SKIPPED")))


def _embedding_publication_gate(result):
    finished=result["retrieval"]
    expected=result["outcomes"].get("LOCAL_CAPTURE_VERIFIED",0)
    capture_ok=result["all_local_capture_verified"] is True
    publication_ok=capture_ok and _finish_complete(finished,expected)
    accounted=(expected>0 and sum(finished.values())==expected
               and finished.get("SUCCESS",0)+finished.get("SKIPPED",0)>0
               and not any(n for status,n in finished.items()
                           if status not in ("SUCCESS","SKIPPED","FAILED")))
    return publication_ok,capture_ok and (publication_ok or accounted)


def run_with_streaming_embeddings(d,receipt):
    """One embedding runtime, bounded hints, no competing final backfill."""
    from fast_embedding_runtime import PublicationFeed
    feed=PublicationFeed()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(run_embeddings,d,rescan_source=True,publication_feed=feed)
        try:
            result=run_capture_and_finish(d,receipt,overlap=d["overlap_enrichment"],
                                          finish=True,published=feed.notify)
            _,allowed=_embedding_publication_gate(result)
        except BaseException:
            feed.finish(final_scan=False)
            raise
        feed.finish(final_scan=allowed)
        try:
            result["embedding"]=future.result()
        except Exception as exc:
            logging.getLogger(__name__).error("Streaming embedding failed: %s",type(exc).__name__)
            result["embedding"]={"error_type":type(exc).__name__,"coverage":{"complete":False}}
    return result


def finalize_run_embeddings(d, result):
    """Backfill the configured isolated table without certifying failed intake.

    A normal complete run retains the existing behavior. A fully captured,
    fully accounted-for batch with document failures can also backfill its
    published rows under the already-authorized embedding switch. Incomplete
    capture/admission and unexpected outcome types stay fail-closed. This is
    table coverage, not per-source freshness or concurrent stage scheduling.
    """
    publication_ok,allowed=_embedding_publication_gate(result)
    code=int(not publication_ok)
    if d["enable_embeddings"] and allowed:
        if "embedding" not in result:
            result["embedding"]=run_embeddings(d,rescan_source=True)
        result["embedding_after_partial_publication"]=not publication_ok
        # Complete table coverage cannot turn a failed source into success.
        code=int(bool(code or not result["embedding"]["coverage"]["complete"]))
    return code


def embedding_completion(d, result):
    """Reconcile actual vectors, not merely the embedding task ledger.

    One final read-only scan of the configured isolated retrieval destination.
    A capped run, empty/failed/skipped source row, or interrupted discovery
    cannot certify a complete destination while vectors remain missing.
    """
    from db import get_conn
    from reuse_materialize import identifiers
    q=d["retrieval"]
    names=identifiers(q)
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            # One statement/snapshot reconciles actual per-document rows
            # against the atomic publication manifest, as well as vectors.
            cur.execute(f"""WITH per_doc AS (
                    SELECT doc_id,count(*) AS total,
                        count(*) FILTER (WHERE chunk_vector IS NULL) AS missing,
                        count(DISTINCT chunk_index) AS unique_indices,
                        min(chunk_index) AS first_index,max(chunk_index) AS last_index,
                        count(*) FILTER (WHERE chunk_text IS NULL OR btrim(chunk_text)='') AS empty_text,
                        count(*) FILTER (WHERE profile_hash IS DISTINCT FROM %s) AS foreign_count
                    FROM {names['table']} GROUP BY doc_id
                )
                SELECT COALESCE(sum(p.total),0),COALESCE(sum(p.missing),0),
                    COALESCE(sum(p.foreign_count),0),count(p.doc_id),
                    count(*) FILTER (WHERE p.doc_id IS NULL OR s.doc_id IS NULL
                         OR p.total IS DISTINCT FROM s.chunk_count
                         OR p.unique_indices IS DISTINCT FROM p.total
                         OR p.first_index IS DISTINCT FROM 0
                         OR p.last_index IS DISTINCT FROM p.total-1
                         OR p.empty_text IS DISTINCT FROM 0
                         OR s.profile_hash IS DISTINCT FROM %s)
                FROM per_doc p FULL OUTER JOIN {names['status']} s USING (doc_id)""",
                (q["_fingerprint"],q["_fingerprint"]))
            total,missing,foreign,documents,mismatch=map(int,cur.fetchone())
    finally:
        conn.rollback()
        conn.close()
    complete=(total>0 and missing==0 and foreign==0 and mismatch==0
              and result.get("publication_streaming",{}).get("final_scan",True) is True
              and result.get("discovery_done") is True
              and not any(n for state,n in result["states"].items()
                          if state not in ("SUCCESS","SKIPPED")))
    return {"scope":"configured_retrieval_table","chunks":total,
            "embedded_chunks":total-missing,"missing_vectors":missing,
            "foreign_profile_chunks":foreign,"documents":documents,
            "publication_mismatch_documents":mismatch,"complete":complete}


def source_completion_audit(d, row, job_key=None, *, text_only=False):
    """Read-only mechanical proof for ONE receipt member, never purge approval.

    The same repeatable-read snapshot reconciles source binding, native
    pages, retrieval publication, native text hashes and committed vectors.
    Independent semantic review, retention policy, reader ownership and
    physical disposal are deliberately outside this check.
    """
    from db import get_conn
    from page_stage import names as stage_names, extraction_fingerprint
    from reuse_materialize import identifiers
    fmt=row.get("format")
    doc=row.get("doc_id")
    source=row.get("source_sha256")
    cid=row.get("capture_id")
    valid=lambda x:isinstance(x,str) and re.fullmatch(r"[0-9a-f]{64}",x) is not None
    if (fmt not in ("pdf","docx") or not valid(source) or not valid(cid)
            or (not text_only and not valid(job_key)) or not isinstance(doc,str)
            or not valid(doc if fmt=="pdf" else doc.removeprefix("docx:"))
            or (fmt=="docx" and not doc.startswith("docx:"))
            or row.get("status")!="LOCAL_CAPTURE_VERIFIED"
            or row.get("local_content_verified") is not True):
        raise ValueError("Expected a verified source-versioned receipt member")
    q=d["retrieval"]
    p=d["capture"]
    n=identifiers(q)
    native=stage_names(p)
    result={"doc_id":doc,"source_sha256":source,"capture_id":cid,
            "format":fmt,"embedding_job_key":job_key,"writes":False,
            "cloud_calls":False,"purge_safe":False,"durable_storage_verified":False,
            "semantic_quality_verified":False,"mechanical_proof_current":False,
            "text_only":text_only}
    blockers=[]
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cur.execute("SELECT set_config('statement_timeout',%s,true)",
                        (str(d["limits"]["preflight_statement_timeout_ms"]),))
            cur.execute("""SELECT EXISTS(SELECT 1 FROM pg_attribute
                WHERE attrelid=to_regclass(%s) AND attname='source_binding'
                AND atttypid='jsonb'::regtype AND NOT attisdropped)""",(n["status"],))
            if not cur.fetchone()[0]:
                return {**result,"blockers":["LEGACY_PUBLICATION_WITHOUT_SOURCE_BINDING"]}
            cur.execute(f"""SELECT source_binding,profile_hash,chunk_count
                FROM {n['status']} WHERE doc_id=%s""",(doc,))
            status=cur.fetchone()
            if not status or not isinstance(status[0],dict):
                return {**result,"blockers":["NO_SOURCE_BOUND_PUBLICATION"]}
            binding,profile_hash,expected=status
            result["expected_chunks"]=expected
            expected_binding={"version":1,"format":fmt,"source_sha256":source,"capture_id":cid}
            if fmt=="pdf":
                cur.execute(f"""SELECT source_hash,extraction_hash,page_count,completed_at
                    FROM {native['docs']} WHERE doc_id=%s""",(doc,))
                marker=cur.fetchone()
                if marker is None:
                    blockers.append("NATIVE_PUBLICATION_MISSING")
                else:
                    expected_binding.update(extraction_hash=marker[1],physical_pages=marker[2],
                        native_completed_at=marker[3].astimezone(timezone.utc).isoformat())
                    if (marker[0]!=source or marker[1]!=extraction_fingerprint(p)
                            or marker[2]!=row.get("pages")):
                        blockers.append("NATIVE_VERSION_MISMATCH")
                    cur.execute(f"""SELECT count(*),min(page_number),max(page_number),
                        count(*) FILTER (WHERE source_hash IS DISTINCT FROM %s
                            OR extraction_hash IS DISTINCT FROM %s)
                        FROM {native['published']} WHERE doc_id=%s""",
                        (source,marker[1],doc))
                    pages,first,last,foreign=cur.fetchone()
                    result["native_pages"]=pages
                    if (pages,first,last,foreign)!=(marker[2],1,marker[2],0):
                        blockers.append("NATIVE_PAGE_COVERAGE_MISMATCH")
                # Count the known binary preview route, including old work rows.
                previews=0
                for table in (native["published"],native["work"]):
                    cur.execute(f"""SELECT count(*) FROM {table} p
                        CROSS JOIN LATERAL jsonb_array_elements(p.elements) item
                        WHERE p.doc_id=%s AND item ? 'vector_preview'""",(doc,))
                    previews+=cur.fetchone()[0]
                result["known_db_vector_preview_elements"]=previews
                if previews:
                    blockers.append("KNOWN_DB_BINARY_PAYLOAD")
            if binding!=expected_binding or profile_hash!=q["_fingerprint"]:
                blockers.append("SOURCE_BINDING_MISMATCH")
            contract=q.get("output",{}).get("text_contract")
            if contract not in ("english_v1","multilingual_v1"):
                return {**result,"blockers":blockers+["TEXT_CONTRACT_REQUIRED"]}
            translated_invalid="""c.chunk_metadata->'translation'->>'target_language' IS DISTINCT FROM 'en'
                    OR CASE WHEN c.chunk_metadata->>'source_kind' IN ('visual_model','table_summary') THEN
                        c.native_text IS NOT NULL OR
                        c.chunk_metadata->'translation'->>'status' NOT IN ('MODEL_ENGLISH_UNVERIFIED','DERIVED_ENGLISH_UNVERIFIED')
                    ELSE c.native_text IS NULL OR btrim(c.native_text)=''
                        OR c.chunk_metadata->'translation'->>'source_text_sha256' IS DISTINCT FROM
                           encode(sha256(convert_to(c.native_text,'UTF8')),'hex')
                    END"""
            native_invalid="""CASE WHEN c.chunk_metadata->>'source_kind' IN ('visual_model','table_summary')
                  THEN c.native_text IS NOT NULL OR c.chunk_metadata->>'text_status' IS DISTINCT FROM 'DERIVED_ONLY'
                  ELSE c.native_text IS DISTINCT FROM c.chunk_text OR c.chunk_metadata->>'text_status' IS DISTINCT FROM 'NATIVE_ONLY'
                  END"""
            text_invalid=(f"CASE WHEN c.chunk_metadata ? 'translation' THEN ({translated_invalid}) ELSE ({native_invalid}) END"
                          if contract=="multilingual_v1" else translated_invalid)
            vector_proof="0::bigint"
            join=""
            params=[q["_fingerprint"]]
            if not text_only:
                cur.execute("""SELECT count(*) FROM pg_attribute
                    WHERE attrelid=to_regclass('embedding_runtime.tasks')
                      AND attname IN ('committed_input_sha256','committed_vector_sha256')
                      AND NOT attisdropped""")
                if cur.fetchone()[0]!=2:
                    return {**result,"blockers":blockers+["EMBEDDING_PROVENANCE_UNAVAILABLE"]}
                vector_proof="""count(*) FILTER (WHERE c.chunk_vector IS NOT NULL
                    AND t.status IN ('SUCCESS','SKIPPED')
                    AND t.committed_input_sha256=encode(sha256(convert_to(c.chunk_text,'UTF8')),'hex')
                    AND t.committed_vector_sha256=encode(sha256(convert_to(c.chunk_vector::text,'UTF8')),'hex'))"""
                join="LEFT JOIN embedding_runtime.tasks t ON t.row_id=c.chunk_id AND t.job_key=%s"
                params.append(job_key)
            params.append(doc)
            cur.execute(f"""SELECT count(*),count(DISTINCT c.chunk_index),
                min(c.chunk_index),max(c.chunk_index),
                count(*) FILTER (WHERE c.profile_hash IS DISTINCT FROM %s
                    OR c.chunk_text IS NULL OR btrim(c.chunk_text)=''
                    OR COALESCE(({text_invalid}),true)),
                {vector_proof}
                FROM {n['table']} c {join} WHERE c.doc_id=%s""",params)
            total,unique,first,last,invalid,proven=cur.fetchone()
            result.update(chunks=total,current_vector_proof_chunks=None if text_only else proven,
                          invalid_text_chunks=invalid)
            if not expected or (total,unique,first,last,invalid)!=(expected,expected,0,expected-1,0):
                blockers.append("RETRIEVAL_COVERAGE_OR_TEXT_MISMATCH")
            if not text_only and (proven!=total or not total):
                blockers.append("CURRENT_VECTOR_PROOF_INCOMPLETE")
    finally:
        conn.rollback()
        conn.close()
    return {**result,"blockers":blockers,"mechanical_proof_current":not blockers}


def run_embeddings(d, *, dry_run=False, retry_failed=False, rescan_source=False,publication_feed=None,watch_interval=None):
    from existing_embeddings import embed_existing
    ep=copy.deepcopy(d["retrieval"])
    ep["embedding"]["enabled"]=True
    lim=d["limits"]
    result=embed_existing(ep,dry_run=dry_run,max_chunks=lim["embedding_max_chunks"] or None,
                          workers=lim["embedding_workers"],retry_failed=retry_failed,
                          rescan_source=rescan_source,
                          **({"publication_feed":publication_feed} if publication_feed is not None else {}),
                          **({"watch_interval":watch_interval} if watch_interval is not None else {}))
    if not dry_run and watch_interval is None:
        result["coverage"]=embedding_completion(d,result)
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",nargs="?",choices=("plan","status","census","preflight","init","run","capture","materialize","docx-preview","docx-publish",
                                           "finish","enrich-preview","enrich","ocr-init","ocr-discover","ocr-enqueue","ocr-run","ocr-status","ocr-recover-crops","visual-plan","visual-probe",
                                           "embed-preview","embed","completion-audit","dispose-resume","dispose-text","translate"))
    parser.add_argument("--translate",action="store_true",help="Translate staged text, overriding enable_translation for this invocation")
    parser.add_argument("--embed",action="store_true",help="Embed published English text, overriding enable_embeddings for this invocation")
    parser.add_argument("--before-init",action="store_true")
    parser.add_argument("--apply",action="store_true")
    parser.add_argument("--doc-id")
    parser.add_argument("--all-docs",action="store_true")
    parser.add_argument("--receipt")
    parser.add_argument("--capture-id")
    parser.add_argument("--page",type=int)
    parser.add_argument("--targeted-recovery",action="store_true")
    parser.add_argument("--file-name")
    parser.add_argument("--allow-logical-locators",action="store_true")
    parser.add_argument("--retry-failed",action="store_true")
    parser.add_argument("--rescan-source",action="store_true")
    parser.add_argument("--watch",type=int,metavar="SECONDS",help="Keep embedding workers alive and poll new committed text")
    parser.add_argument("--dispose-evidence",action="store_true")
    parser.add_argument("--dispose-after-text",action="store_true",help="Explicitly approve temporary evidence cleanup before embeddings")
    parser.add_argument("--disposal-policy-reference")
    parser.add_argument("--confirm-no-active-readers",action="store_true")
    args=parser.parse_args(argv)
    explicit_stages=args.translate or args.embed
    if explicit_stages:
        if args.command is not None:
            parser.error("Use a positional command or --translate/--embed, not both")
        args.command="translate-embed" if args.translate and args.embed else ("translate" if args.translate else "embed")
    if args.command is None:
        parser.error("Specify a command or --translate/--embed")
    if args.command=="translate-embed" and args.retry_failed:
        parser.error("Retry failed translations or embeddings separately")
    if explicit_stages and args.embed and args.watch is None:
        args.rescan_source=True
    if args.page is not None and (args.command!="visual-probe" or args.page<1):
        parser.error("--page requires visual-probe and a positive physical page number")
    if args.targeted_recovery and (args.command!="visual-probe" or args.page is None):
        parser.error("--targeted-recovery requires visual-probe and an explicit page")
    if args.before_init and args.command!="preflight":
        parser.error("--before-init applies only to preflight")
    if args.watch is not None and (args.command not in ("embed","translate-embed") or not 5<=args.watch<=3600
            or args.retry_failed or args.rescan_source):
        parser.error("--watch requires embed, interval 5..3600 seconds, no retry/rescan options")
    if args.rescan_source and args.command not in ("embed","translate-embed"):
        parser.error("Rescan applies only to embed")
    if args.retry_failed and args.command not in ("embed","translate"):
        parser.error("Retry applies only to embed or translate")
    if args.dispose_evidence and args.command!="run":
        parser.error("--dispose-evidence applies only to run")
    if args.dispose_after_text and (args.command!="run" or args.dispose_evidence):
        parser.error("--dispose-after-text requires run and is exclusive with --dispose-evidence")
    text_disposal=args.dispose_after_text or args.command=="dispose-text"
    disposal=args.dispose_evidence or args.command=="dispose-resume" or text_disposal
    if args.disposal_policy_reference and not disposal:
        parser.error("Disposal reference requires a disposal operation")
    if args.confirm_no_active_readers!=(args.command in ("dispose-resume","dispose-text")):
        parser.error("Standalone disposal requires --confirm-no-active-readers")
    writes={"init","run","capture","finish","materialize","docx-publish","ocr-init","ocr-enqueue","ocr-run","embed","enrich","dispose-resume","dispose-text","translate","translate-embed"}
    if args.command in writes and not args.apply:
        parser.error("Explicit --apply required for writes or provider calls")
    # All existing modules and spawned workers read config.ini in the working
    # directory. Do not support an alternate path that only the wrapper sees.
    if Path.cwd()!=ROOT:
        parser.error("Run from the repository directory containing local config.ini")
    logging.basicConfig(level=logging.INFO,format="%(asctime)s %(levelname)s %(message)s")
    d=resolve_configuration(command=args.command)
    # Preserve the qualified launcher's provider routing and uncapped reuse
    # prechecks. The legacy positional commands retain their wider options.
    if explicit_stages and args.translate and d["translation"].get("language_routing","provider")!="provider":
        parser.error("Use provider routing for on-demand translation")
    if explicit_stages and args.embed:
        if d["limits"]["embedding_max_chunks"] or not d["retrieval"]["embedding"]["reuse_existing"]:
            parser.error("On-demand embeddings require uncapped reuse-existing mode")
        _database(d)
        print(json.dumps(run_embeddings(d,dry_run=True),indent=2,default=str),flush=True)
    if d.get("native_only") and args.dispose_evidence:
        parser.error("Native-only mode requires native text disposal, not full evidence disposal")
    multilingual=d["retrieval"].get("output",{}).get("text_contract")=="multilingual_v1"
    if multilingual and args.command=="run" and not args.dispose_evidence:
        args.dispose_after_text=True
        text_disposal=disposal=True
    if disposal and not args.disposal_policy_reference:
        if not multilingual or args.command=="dispose-resume":
            parser.error("Legacy disposal requires the original reference")
        # Stable audit identifier only; no external ticket or extra prompt.
        from evidence_lifecycle import configured_reference
        args.disposal_policy_reference=configured_reference(d)
    if args.dispose_after_text and not multilingual and not d["enable_translation"]:
        parser.error("Legacy deferred translation retains evidence until English publication")
    if args.dispose_after_text and not multilingual and d["enable_embeddings"]:
        parser.error("Legacy text disposal requires independent embedding workers")
    from evidence_lifecycle import evidence_session,validate_isolation
    # Read-only catalog commands do not touch retained evidence. All actual
    # evidence consumers using production CLI participate in root exclusion.
    uses_evidence=args.command not in ("plan","status","census","preflight","init",
                                      "embed","embed-preview","completion-audit","ocr-status","translate","translate-embed")
    with (evidence_session(d["evidence"],exclusive=disposal) if uses_evidence
          else contextlib.nullcontext()):
        if disposal:
            validate_isolation(d,args.disposal_policy_reference,fresh=args.dispose_evidence or (args.dispose_after_text and not multilingual),
                               text_only=text_disposal)
        if args.command=="translate-embed":
            # Both authorizations are checked before either paid stage.
            code=_execute_command(parser,argparse.Namespace(**{**vars(args),"command":"translate"}),d)
            if code:
                return code
            return _execute_command(parser,argparse.Namespace(**{**vars(args),"command":"embed"}),d)
        return _execute_command(parser,args,d)


def _execute_command(parser,args,d):
    p=d["capture"]
    q=d["retrieval"]
    lim=d["limits"]
    cmd=args.command
    if d.get("source_config",{}).get("type","nas")!="nas" and cmd in ("capture","census"):
        parser.error("Remote sources use the unified run command")
    code=0
    if cmd=="plan":
        result=plan(d)
    elif cmd=="status":
        result=status(d)
    elif cmd=="census":
        if args.apply:
            parser.error("census is read-only")
        from corpus_census import run as census
        result=census(d)
        code=int(bool(result["errors"]))
    elif cmd=="preflight":
        result=preflight(d,before_init=args.before_init)
    elif cmd=="init":
        preflight(d,before_init=True)
        from page_stage import init
        from reuse_materialize import init_output
        result={"native":init(p,apply=True),"retrieval":init_output(q,apply=True)}
        if q["output"]["text_contract"]=="english_v1" and not d.get("enable_translation",True):
            from deferred_translation import init as init_translation
            init_translation(q)
        if d["authorized_ocr"]:
            from deferred_ocr import init as init_ocr
            result["ocr"]=init_ocr(p,apply=True)
        result["verified"]=_database(d)
    elif cmd in ("run","capture"):
        readiness=preflight(d)
        if cmd=="run":
            if q["output"]["text_contract"]=="english_v1" and not d.get("enable_translation",True):
                if readiness["storage"]["docx_records"]:
                    parser.error("Deferred translation currently supports PDFs only")
                from deferred_translation import require_initialized
                require_initialized(q)
            if d.get("enable_translation",True) and not d["translation"]:
                parser.error("English retrieval requires authorized_translation=true; use capture for evidence only")
            if not d.get("native_only",False):
                if not d["authorized_ocr"]:
                    parser.error("run requires authorized_ocr=true; set native_only=true for provider-free PDF ingestion")
                if not _database(d)["ocr_table_exists"]:
                    parser.error("Run init --apply once with authorized_ocr=true")
        run_id=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")+"-"+uuid.uuid4().hex
        receipt=d["receipts"]/(run_id+".jsonl")
        if cmd=="run" and q["output"]["text_contract"]=="multilingual_v1" and args.dispose_after_text:
            from streaming_ingestion import run as stream_run
            if d["limits"].get("overlap_embeddings",False):
                from fast_embedding_runtime import PublicationFeed
                feed=PublicationFeed()
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    future=pool.submit(run_embeddings,d,rescan_source=True,publication_feed=feed)
                    try:
                        result=stream_run(d,receipt,policy=args.disposal_policy_reference,published=feed.notify)
                    except BaseException:
                        feed.finish(final_scan=False)
                        raise
                    feed.finish(final_scan=not result.get("stop_requested",False))
                    try:
                        result["embedding"]=future.result()
                    except Exception as exc:
                        result["embedding"]={"error_type":type(exc).__name__,"coverage":{"complete":False}}
            else:
                result=stream_run(d,receipt,policy=args.disposal_policy_reference)
        elif cmd=="run" and d["limits"].get("overlap_embeddings",False):
            result=run_with_streaming_embeddings(d,receipt)
        else:
            result=run_capture_and_finish(d,receipt,overlap=d["overlap_enrichment"],finish=cmd=="run")
        result["receipt"]=str(receipt)
        code=int(not result["all_local_capture_verified"])
        if cmd=="run":
            disposal_code=0
            if args.dispose_after_text and "disposal" not in result:
                if not result["all_local_capture_verified"]:
                    result["disposal"]={"status":"BLOCKED_UNRECONCILED_CAPTURE","purge_safe":False}
                    disposal_code=1
                else:
                    from evidence_lifecycle import dispose_text_groups
                    result["disposal"]=dispose_text_groups(d,receipt,args.disposal_policy_reference,
                        audit=lambda d,row:source_completion_audit(d,row,text_only=True))
                    disposal_code=int(bool(result["disposal"]["retained_captures"]))
            # Native-first text disposal is independent of the optional vector
            # phase; overlap mode may already have completed its vector work.
            if result.get("streaming"):
                code=int(bool(result["failed"] or result.get("invalid",0) or result.get("deferred",0) or result["discovery_errors"] or (d.get("native_only") and not result.get("all_native_publications_current",False))))
                if result.get("stop_requested"):
                    from ingestion_control import STOPPED
                    stop_deferred=result["outcomes"].get("NOT_ADMITTED_STOP_REQUESTED",0)
                    code=1 if (result["failed"] or result.get("invalid",0) or result["discovery_errors"]
                               or result.get("deferred",0)>stop_deferred) else STOPPED
                elif d["enable_embeddings"]:
                    if "embedding" not in result:
                        result["embedding"]=run_embeddings(d,rescan_source=True)
                    code=int(bool(code or not result["embedding"]["coverage"]["complete"]))
            else:
                code=int(bool(finalize_run_embeddings(d,result) or disposal_code))
            if q["output"]["text_contract"]=="english_v1" and not d.get("enable_translation",True):
                result["translation_pending"]=result.pop("retrieval")
                result["retrieval"]={"status":"NOT_PUBLISHED_PENDING_TRANSLATION"}
            if args.dispose_evidence:
                if code or not result.get("embedding",{}).get("coverage",{}).get("complete"):
                    result["disposal"]={"status":"BLOCKED_INCOMPLETE_BATCH","purge_safe":False}
                    code=1
                else:
                    from evidence_lifecycle import dispose_batch
                    result["disposal"]=dispose_batch(d,receipt,result["embedding"]["job_key"],
                        args.disposal_policy_reference,audit=source_completion_audit)
    elif cmd=="translate":
        if not d["translation"] or not d.get("enable_translation",True):
            parser.error("Translate requires explicit provider authorization")
        if not Path(d["gcp_key"]).is_file():
            parser.error("Configured GCP credential file not found")
        if q.get("output",{}).get("text_contract")=="multilingual_v1":
            from published_translation import run
        else:
            from deferred_translation import run
        from translation_stage import GoogleTranslation
        result=run(q,GoogleTranslation(d["gcp_key"],d["translation"]),
                   workers=lim["finish_materialize_workers"],max_docs=lim["materialize_max_docs"],
                   retry_failed=args.retry_failed)
        code=int(any(result["outcomes"].get(k,0) for k in ("FAILED","BUSY")))
    elif cmd=="dispose-text":
        if not args.receipt or args.doc_id or args.all_docs:
            parser.error("dispose-text requires the complete original --receipt")
        from evidence_lifecycle import dispose_text_groups
        result=dispose_text_groups(d,Path(args.receipt),args.disposal_policy_reference,
            audit=lambda d,row:source_completion_audit(d,row,text_only=True))
        code=int(bool(result["retained_captures"]))
    elif cmd=="dispose-resume":
        if not args.receipt or args.doc_id or args.all_docs:
            parser.error("dispose-resume requires the original --receipt")
        from evidence_lifecycle import dispose_batch
        from fast_embedding_runtime import identity
        cfg=configparser.ConfigParser()
        cfg.read("config.ini")
        result=dispose_batch(d,Path(args.receipt),identity(q,cfg["AZURE_OPENAI_EMBEDDING"],None),
            args.disposal_policy_reference,audit=source_completion_audit,resume=True)
    elif cmd=="finish":
        if not args.receipt or not d["authorized_ocr"]:
            parser.error("finish requires --receipt and authorized_ocr=true")
        _database(d)
        receipt=Path(args.receipt).resolve(strict=True)
        if not receipt.is_relative_to(d["receipts"].resolve(strict=True)):
            parser.error("Receipt must be in approved receipt directory")
        if args.doc_id:
            if not re.fullmatch(r"[0-9a-f]{64}",args.doc_id):
                parser.error("finish --doc-id requires the full 64-character ID")
            with receipt.open(encoding="utf-8") as stream:
                selected=[line for line in stream if (row:=json.loads(line)).get("doc_id")==args.doc_id
                          and row.get("status")=="LOCAL_CAPTURE_VERIFIED"]
            if len(selected)!=1:
                parser.error("Expected exactly one verified capture record for --doc-id")
            result=finish_captured(d,receipt,records=selected)
        else:
            result=finish_captured(d,receipt)
        code=int(not _finish_complete(result))
    elif cmd=="completion-audit":
        if args.apply or not args.receipt or not args.doc_id or args.all_docs:
            parser.error("completion-audit is read-only and requires --receipt and one --doc-id")
        receipt=Path(args.receipt).resolve(strict=True)
        if not receipt.is_relative_to(d["receipts"].resolve(strict=True)):
            parser.error("Receipt must be in approved receipt directory")
        selected=None
        with receipt.open(encoding="utf-8") as stream:
            for line in stream:
                if len(line)>65536:
                    raise ValueError("Oversized receipt line")
                row=json.loads(line)
                if row.get("doc_id")==args.doc_id:
                    if selected is not None:
                        raise ValueError("Ambiguous duplicate receipt document")
                    selected=row
        if selected is None:
            parser.error("Document absent from receipt")
        from fast_embedding_runtime import identity
        cfg=configparser.ConfigParser()
        cfg.read("config.ini")
        job=identity(q,cfg["AZURE_OPENAI_EMBEDDING"],None)
        result=source_completion_audit(d,selected,job)
        code=int(not result["mechanical_proof_current"])
    elif cmd=="visual-plan":
        import deferred_ocr as ocr
        if args.apply:
            parser.error("visual-plan is read-only")
        result=ocr.visual_plan(p,doc_id=args.doc_id)
    elif cmd=="visual-probe":
        import deferred_ocr as ocr
        from visual_evidence import capture_identity,_capture_id
        from visual_enrichment import probe_page
        if not args.doc_id or args.all_docs or not d["visual_llm"]:
            parser.error("visual-probe requires one full --doc-id and approved visual configuration")
        selected=ocr.visual_plan(p,doc_id=args.doc_id)["documents"]
        if len(selected)!=1:
            parser.error("No current OCR-selected visual page for this document")
        item=selected[0]
        page=args.page if args.page is not None else item["first_page"]
        if not ocr.visual_page_selected(p,args.doc_id,item["source_hash"],page):
            parser.error("Page is not selected by the current visual policy")
        retained=p["extraction"]["retained_evidence"]
        cid=_capture_id(capture_identity(item["source_hash"],retained["visual_settings"],
                            retained["policy_id"],retained["renderer"]))
        model,execution=d["visual_llm"]
        result=probe_page(d["evidence"],cid,page,visual_settings=retained["visual_settings"],
                          config=model,execution=execution,apply=args.apply,targeted=args.targeted_recovery)
        code=int(result["status"]=="FAILED")
    elif cmd in ("enrich-preview","enrich"):
        if not args.doc_id or args.all_docs:
            parser.error("Optional enrichment requires one full --doc-id")
        from optional_enrichment import run as enrich
        result=enrich(d,args.doc_id,apply=cmd=="enrich")
        code=int(bool(result["outcomes"].get("FAILED") or result["outcomes"].get("BUSY")))
    elif cmd=="materialize":
        if q["output"].get("text_contract") in ("english_v1","multilingual_v1"):
            parser.error("Use run or finish for source-bound retrieval publication")
        _database(d)
        from reuse_materialize import run,run_one,verify_output
        if args.doc_id:
            result=run_one(args.doc_id,q,verify_output(q))
            code=int(result["status"] not in ("SUCCESS","SKIPPED"))
        else:
            if not args.all_docs:
                parser.error("materialize requires --doc-id or --all-docs")
            result=run(q,max_docs=lim["materialize_max_docs"],workers=lim["materialize_workers"])
            code=int(bool(result.get("FAILED") or result.get("BUSY")))
    elif cmd in ("docx-preview","docx-publish"):
        if not all((args.doc_id,args.capture_id,args.file_name)):
            parser.error("DOCX commands require --doc-id, --capture-id, --file-name")
        from reuse_materialize import prepare_docx_document,run_docx
        kw=dict(config=d["docx"],doc_id=args.doc_id,file_name=args.file_name)
        if cmd=="docx-preview":
            _,result=prepare_docx_document(d["evidence"],args.capture_id,q,**kw)
        else:
            if not args.allow_logical_locators:
                parser.error("DOCX publication requires --allow-logical-locators")
            _database(d)
            if not d["translation"]:
                parser.error("English retrieval requires authorized_translation=true")
            from translation_stage import GoogleTranslation
            result=run_docx(d["evidence"],args.capture_id,q,allow_logical_locators=True,
                            translator=GoogleTranslation(d["gcp_key"],d["translation"]),**kw)
            code=int(result["status"] not in ("SUCCESS","SKIPPED"))
    elif cmd.startswith("ocr-"):
        import deferred_ocr as ocr
        _database(d)
        if cmd=="ocr-init":
            result=ocr.init(p,apply=True)
        elif cmd=="ocr-status":
            result=ocr.status(p,doc_id=args.doc_id)
        elif cmd=="ocr-recover-crops":
            if not args.doc_id or args.all_docs:
                parser.error("Crop recovery requires one full --doc-id")
            result=ocr.recover_boundary_crops(p,args.doc_id,apply=args.apply,
                                             limit=min(1000,lim["ocr_max_jobs"]))
            code=int(bool(result["errors"]))
        elif cmd in ("ocr-discover","ocr-enqueue"):
            if bool(args.doc_id)==bool(args.all_docs):
                parser.error("Choose exactly one of --doc-id or --all-docs")
            result=ocr.enqueue(p,doc_id=args.doc_id,max_docs=lim["ocr_max_docs"],apply=cmd=="ocr-enqueue")
        else:
            if not d["authorized_ocr"]:
                raise PermissionError("Explicit OCR provider authorization required")
            if bool(args.doc_id)==bool(args.all_docs):
                parser.error("Choose exactly one of --doc-id or --all-docs")
            if not Path(d["gcp_key"]).is_file():
                raise ValueError("Configured GCP credential file not found")
            result=ocr.run(p,max_jobs=lim["ocr_max_jobs"],doc_id=args.doc_id)
            code=int(any(result.get("statuses",{}).get(k,0) for k in ("FAILED_TERMINAL","RETRY_WAIT")))
    else:
        _database(d)
        if cmd=="embed" and not d["authorized_embedding"]:
            raise PermissionError("Explicit embedding provider authorization required")
        result=run_embeddings(d,dry_run=cmd=="embed-preview",retry_failed=args.retry_failed,
                              rescan_source=args.rescan_source,watch_interval=args.watch)
        if cmd=="embed" and args.watch is None:
            code=int(not result["coverage"]["complete"])
    print(json.dumps(result,indent=2,ensure_ascii=True,default=str))
    return code


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Only the managed ingestion supervisor interprets this exit class.
        from ingestion_control import STOP_ENV,RETRYABLE,retryable_exception
        if os.environ.get(STOP_ENV) and retryable_exception(exc):
            logging.exception("Recoverable ingestion process failure; checkpoint resume eligible")
            raise SystemExit(RETRYABLE) from exc
        raise

