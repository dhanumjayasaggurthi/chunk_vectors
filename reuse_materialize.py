"""Opt-in profile materialization from existing PostgreSQL content.

NO PDF/OCR calls. NO Azure calls. NO changes to fast_embedding_runtime.py.
Creates a dedicated embedding-ready output table (chunk_text, chunk_vector,
chunk_id) and keeps the original chunk text in source_chunk_text. Atomic
per-document replacement, resumability and durable error events.

This entrypoint deliberately has no default production target.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import logging
import re
import sys
import time
from datetime import date, datetime, timezone

LOG = logging.getLogger("epod.reuse_materialize")


def identifiers(profile):
    from profile_store import _safe_identifier
    from extracted_source import validate_source
    source = validate_source(profile)
    target = profile.get("output") or {}
    if not target.get("schema") or not target.get("table"):
        raise ValueError("Explicit output.schema and output.table are mandatory")
    if (source["schema"].casefold(), source["table"].casefold()) == (
        target["schema"].casefold(), target["table"].casefold()
    ):
        raise ValueError("Source and destination must be different tables")
    for value in (target["schema"], target["table"]):
        _safe_identifier(value)
    if len(target["table"]) > 48:
        raise ValueError("Output table name is too long for companion tables/indexes")
    return {
        "source": (_safe_identifier(source["schema"]) + "." +
                   _safe_identifier(source["table"])),
        "table": (_safe_identifier(target["schema"]) + "." +
                  _safe_identifier(target["table"])),
        "status": (_safe_identifier(target["schema"]) + "." +
                   _safe_identifier(target["table"] + "_status")),
        "failures": (_safe_identifier(target["schema"]) + "." +
                     _safe_identifier(target["table"] + "_failures")),
        "schema": _safe_identifier(target["schema"]),
        "table_name": target["table"],
    }


def _safe_json(value):
    return json.dumps(value, ensure_ascii=False, default=str, allow_nan=False)


def compose_embedding_text(chunk, fields, sources, *, max_tokens=6000, tokenizer="cl100k_base"):
    """Deterministic labeled concatenation; never hallucinate missing fields.

    The source's original chunk text remains a separate DB column.
    Reject excessive composite inputs instead of silently truncating.
    """
    if not isinstance(fields, list) or not fields or "chunk_text" not in fields:
        raise ValueError("input_fields must contain chunk_text")
    import tiktoken
    encoder = tiktoken.get_encoding(tokenizer)
    values = []
    document = getattr(chunk, "document_metadata", {}) or {}
    local = getattr(chunk, "chunk_metadata", {}) or {}
    for key in fields:
        if key == "chunk_text":
            value = chunk.chunk_text
        elif key in ("section_title", "file_name", "file_path"):
            value = getattr(chunk, key)
        elif key.startswith("document."):
            value = document.get(key[9:])
        elif key.startswith("chunk."):
            value = local.get(key[6:])
        elif key.startswith("source."):
            value = sources.get(key[7:])
        else:
            raise ValueError("Unknown embedding input field: " + key)
        if value is None or value == "":
            continue
        if not isinstance(value, (str, int, float, bool)):
            raise ValueError("Embedding field " + key + " is not scalar")
        val = str(value).strip()
        if not val:
            continue
        if key == "chunk_text":
            values.append(val)
        else:
            values.append(key.replace("_", " ").replace(".", " / ") + ": " + val)
    result = "\n\n".join(values).strip()
    if not result:
        raise ValueError("Empty embedding text")
    size = len(encoder.encode(result, disallowed_special=()))
    if size > max_tokens:
        raise ValueError(
            f"Composed embedding input exceeds {max_tokens} token limit ({size})"
        )
    return result


def prepare_document(struct, profile):
    """Reuse the existing token chunker and metadata extractor."""
    from configurable_chunking import chunk_with_profile
    from chunker import chunk_document
    from metadata_extractor import attach_metadata

    policy = profile["chunking"]
    if policy["strategy"] == "legacy":
        chunks = chunk_document(struct)
    else:
        chunks = chunk_with_profile(struct, policy)
    if not chunks:
        raise ValueError("Document yielded no chunks; source remains unchanged")
    doc_meta = attach_metadata(struct, chunks, profile["metadata"])
    source_fields = getattr(struct, "source_metadata", {})
    # A source column is authoritative only when consistent across all source
    # rows. Never replace a contradictory extracted metadata value silently.
    evidence = dict(getattr(struct, "metadata_evidence", {}))
    for key, value in source_fields.items():
        if key in doc_meta and str(doc_meta[key]) != str(value):
            raise ValueError("Metadata conflict between source column and extracted field: " + key)
        doc_meta[key] = value
        evidence[key] = {
            "method": "source_column",
            "column": profile["extracted_content"].get("source_columns", {}).get(key)
        }
    fields = profile["embedding"].get("input_fields", ["chunk_text"])
    max_tokens = profile["embedding"].get("input_max_tokens", 6000)
    tokenizer = policy.get("tokenizer", "cl100k_base")
    # Materialized chunk IDs include the processing-profile fingerprint.
    # Chunker neighbor IDs are source-local and would NOT resolve to rows
    # in the output table. Remap links before writing metadata.
    published_ids=[
        hashlib.sha256(
            (profile["_fingerprint"] + "\x00" + item.doc_id + "\x00" +
             str(item.chunk_index)).encode("utf-8")
        ).hexdigest()
        for item in chunks
    ]
    if policy.get("boundary_mode","v1")=="semantic_v2":
        for index,item in enumerate(chunks):
            item.chunk_metadata["previous_chunk_id"]=(
                published_ids[index-1] if index else None
            )
            item.chunk_metadata["next_chunk_id"]=(
                published_ids[index+1] if index+1<len(chunks) else None
            )
    result = []
    for chunk in chunks:
        chunk.document_metadata = dict(doc_meta)
        chunk.effective_metadata = {
            **(doc_meta if profile["metadata"].get("inherit_document_fields", True) else {}),
            **getattr(chunk, "chunk_metadata", {}),
        }
        # The whole-table row is for exact source retrieval, not embeddings.
        if chunk.chunk_metadata.get("table_storage_mode")=="whole_v1":
            vector_input=chunk.chunk_text
        else:
            vector_input = compose_embedding_text(
                chunk, fields, source_fields,
                max_tokens=max_tokens, tokenizer=tokenizer,
            )
        identity = published_ids[chunk.chunk_index]
        result.append((
            identity, chunk.doc_id, profile["_fingerprint"], chunk.chunk_index,
            chunk.file_path, chunk.file_name, chunk.chunk_text, vector_input,
            chunk.page_start, chunk.page_end, chunk.section_title,
            _safe_json(getattr(chunk, "headers", [])),
            _safe_json(doc_meta), _safe_json(getattr(chunk, "chunk_metadata", {})),
            _safe_json(getattr(chunk, "content_types", [])),
            _safe_json(evidence),
        ))
    if _multilingual_contract(profile):
        result=append_table_summaries(result,profile)
    if policy.get("boundary_mode")=="semantic_v2":
        result=finalize_pdf_rows(result)
    return result


def append_table_summaries(rows,profile):
    """Add searchable, source-linked descriptions; raw rows remain intact."""
    import tiktoken
    policy=profile["chunking"]
    encoder=tiktoken.get_encoding(policy.get("tokenizer","cl100k_base"))
    count=lambda text:len(encoder.encode(text,disallowed_special=()))
    seen=set()
    extra=[]
    for row in rows:
        meta=json.loads(row[13])
        for summary in meta.get("table_summaries",[]):
            tid=summary["table_id"]
            if tid in seen:
                continue
            seen.add(tid)
            text="[TABLE SUMMARY — EXTRACTIVE]\n"+summary["text"]+"\n"+summary["limitations"]
            whole=meta.get("table_storage_mode")=="whole_v1"
            if whole and count(text)>policy["max_tokens"]:
                raise ValueError("Whole table summary must remain one chunk")
            for start,end,piece in ([(0,len(text),text)] if whole else _exact_slices(text,policy["max_tokens"],count)):
                index=len(rows)+len(extra)
                cid=hashlib.sha256((row[2]+"\x00"+row[1]+"\x00"+str(index)).encode()).hexdigest()
                cm={"source_format":"pdf","source_kind":"table_summary",
                    "source_facts_verified":False,"section_id":meta.get("section_id") or tid,
                    "table_id":tid,"summary_method":"extractive_source_rows",
                    "source_chunk_id":row[0],"table_summary_status":summary["status"],
                    "char_start":start,"char_end":end}
                extra.append((cid,row[1],row[2],index,row[4],row[5],piece,piece,
                    summary["page_start"],summary["page_end"],row[10],row[11],row[12],
                    _safe_json(cm),_safe_json(["table_summary"]),row[15]))
    if not extra:
        return rows
    result=rows+extra
    for i,row in enumerate(result):
        cm=json.loads(row[13])
        cm.update(previous_chunk_id=result[i-1][0] if i else None,
                  next_chunk_id=result[i+1][0] if i+1<len(result) else None)
        result[i]=row[:13]+(_safe_json(cm),)+row[14:]
    return result


def finalize_pdf_rows(rows):
    """Finalize PDF indexes and references by physical source page.

    Keep native reading order within a page. Attach summaries after the last
    same-page segment of their source table. OCR and visual observations
    follow native content on their physical page; exact intra-page placement
    is not inferred. Rebuild all row-level references with the final IDs.
    """
    if not rows:
        return rows
    metadata = [json.loads(row[13]) for row in rows]
    old_positions = {row[0]: i for i, row in enumerate(rows)}
    if len(old_positions) != len(rows):
        raise ValueError("Duplicate provisional PDF chunk IDs")
    if any(row[1:3] != rows[0][1:3] for row in rows):
        raise ValueError("Mixed document/profile in PDF ordering")
    if any(type(row[8]) is not int or type(row[9]) is not int
           or row[8] < 1 or row[9] < row[8] for row in rows):
        raise ValueError("Invalid physical PDF page range")

    table_ends = {}
    for i, (row, meta) in enumerate(zip(rows, metadata)):
        if meta.get("source_kind") in ("table_summary", "ocr", "visual_model"):
            continue
        ids = meta.get("table_ids") or ([meta["table_id"]] if meta.get("table_id") else [])
        for table_id in ids:
            table_ends[(row[8], table_id)] = i

    def key(i):
        row, meta = rows[i], metadata[i]
        kind = meta.get("source_kind")
        if kind == "table_summary":
            anchor = old_positions.get(meta.get("source_chunk_id"))
            if anchor is None:
                raise ValueError("Table summary source chunk missing")
            last = table_ends.get((row[8], meta.get("table_id")), anchor)
            return (row[8], 0, last, 1, i)
        if kind in ("ocr", "visual_model"):
            return (row[8], 1, 0 if kind == "ocr" else 1, 0, i)
        return (row[8], 0, i, 0, i)

    order = sorted(range(len(rows)), key=key)
    new_ids = [
        hashlib.sha256((rows[i][2] + chr(0) + rows[i][1] + chr(0) +
                        str(index)).encode("utf-8")).hexdigest()
        for index, i in enumerate(order)
    ]
    remap = {rows[i][0]: new_ids[index] for index, i in enumerate(order)}
    sections = {}
    result = []
    for index, i in enumerate(order):
        row, meta = rows[i], metadata[i]
        if "source_chunk_id" in meta:
            if meta["source_chunk_id"] not in remap:
                raise ValueError("Unresolved PDF source chunk link")
            meta["source_chunk_id"] = remap[meta["source_chunk_id"]]
        meta["previous_chunk_id"] = new_ids[index-1] if index else None
        meta["next_chunk_id"] = new_ids[index+1] if index+1 < len(rows) else None
        section = meta.get("section_id")
        if section:
            meta["section_chunk_index"] = sections.get(section, 0)
            sections[section] = meta["section_chunk_index"] + 1
        result.append((new_ids[index], row[1], row[2], index) +
                      row[4:13] + (_safe_json(meta),) + row[14:])
    return result


DOCX_CHUNK_CONTRACT = "docx_logical_spans_v1"


def _docx_identity(doc_id, file_name, capture_id):
    from visual_evidence import _hash_id
    _hash_id(capture_id)
    if not isinstance(doc_id,str) or not re.fullmatch(r"docx:[A-Za-z0-9_.:-]{1,240}",doc_id):
        raise ValueError("DOCX requires an explicit stable docx: namespaced document ID")
    if (not isinstance(file_name,str) or not file_name.lower().endswith(".docx")
            or len(file_name)>512 or any(c in file_name for c in ("/","\\","\x00"))):
        raise ValueError("Explicit DOCX file name (not source path) required")
    return hashlib.sha256(_safe_json([DOCX_CHUNK_CONTRACT,doc_id,file_name,capture_id]).encode()).hexdigest()


def _exact_slices(text,budget,count):
    """Unicode character ranges, not token decoding or whitespace normalization."""
    start=0
    while start<len(text):
        # Use a bounded initial probe, avoiding repeated encoding of the entire
        # remaining paragraph. Every emitted piece is checked with the tokenizer.
        hi=min(len(text),start+budget*4)
        while hi<len(text) and count(text[start:hi])<=budget:
            hi=min(len(text),start+2*(hi-start))
        if count(text[start:hi])>budget:
            lo=start+1
            while lo<hi:
                mid=(lo+hi+1)//2
                if count(text[start:mid])<=budget:
                    lo=mid
                else:
                    hi=mid-1
            hi=lo
        if count(text[start:hi])>budget:
            raise ValueError("Single Unicode character exceeds logical chunk budget")
        yield start,hi,text[start:hi]
        start=hi


def prepare_docx_document(root,capture_id,profile,*,config,doc_id,file_name):
    """Prepare the SAME existing 16-column publication rows from logical evidence.

    Source spans address character offsets in the concatenated native segments
    of a retained block. Paragraphs can pack within the same story/cell only.
    Review-sensitive blocks and whitespace-only blocks stay in evidence, not
    automatically indexed. No page geometry, inferred table headers, or AI.
    """
    from types import SimpleNamespace
    import tiktoken
    from docx_evidence import iter_logical_blocks
    source_hash=_docx_identity(doc_id,file_name,capture_id)
    policy=profile["chunking"]
    logical_cell_mode=(policy.get("docx_table_mode")=="logical_cells_v1")
    if policy.get("table_storage_mode")=="whole_v1" and not logical_cell_mode:
        raise ValueError("Whole-table mode is not yet qualified for DOCX logical blocks")
    tokenizer=policy.get("tokenizer","cl100k_base")
    if tokenizer not in ("cl100k_base","o200k_base"):
        raise ValueError("Unsupported tokenizer")
    budget=policy["max_tokens"]
    if type(budget) is not int or budget<16:
        raise ValueError("Invalid DOCX chunk token budget")
    encoder=tiktoken.get_encoding(tokenizer)
    count=lambda text:len(encoder.encode(text,disallowed_special=()))
    # PDF metadata rules can be page-scoped. Never pretend they ran on DOCX.
    omitted=[]
    for level in ("document","chunk"):
        for key,rule in profile.get("metadata",{}).get(level,{}).items():
            if rule.get("enabled",True):
                if rule.get("required",False):
                    raise ValueError("Required PDF metadata rule is not supported for logical DOCX: "+key)
                omitted.append(level+"."+key)
    source_uri="evidence://docx/"+capture_id
    fields=profile["embedding"].get("input_fields",["chunk_text"])
    max_input=profile["embedding"].get("input_max_tokens",6000)
    sources={"source_file_name":file_name,"source_format":"docx"}
    pending=[]
    prepared=[]
    scope=None
    omitted_review=omitted_whitespace=omitted_split_whitespace=0
    indexed_chars=withheld_chars=0
    source_sha=None
    has_table=False

    def emit():
        nonlocal pending
        if not pending:
            return
        text="\n".join(x[0] for x in pending)
        if not text.strip() or count(text)>budget:
            raise ValueError("Invalid logical chunk token budget")
        prepared.append((text,[x[1] for x in pending]))
        pending=[]

    for block in iter_logical_blocks(root,capture_id,config=config):
        source_sha=block["source_docx_sha256"]
        has_table=has_table or block["kind"]=="table" or bool(block["table_ancestry"])
        if block["kind"] not in ("paragraph","unscoped_text"):
            continue
        text="".join(s["text"] for s in block["segments"])
        if not text.strip():
            omitted_whitespace+=1
            continue
        if block["review_context"]:
            emit()
            omitted_review+=1
            withheld_chars+=len(text)
            continue
        locator=block["locator"]
        ancestry=block["table_ancestry"]
        key=(locator["part"],_safe_json(ancestry))
        if key!=scope:
            emit()
            scope=key
        for start,end,piece in _exact_slices(text,budget,count):
            if not piece.strip():
                omitted_split_whitespace+=len(piece)
                withheld_chars+=len(piece)
                continue
            span={"block_id":block["block_id"],"locator":locator,
                  "char_start":start,"char_end":end,
                  "text_sha256":hashlib.sha256(piece.encode("utf-8")).hexdigest(),
                  "table_ancestry":ancestry}
            if pending and count("\n".join([x[0] for x in pending]+[piece]))>budget:
                emit()
            pending.append((piece,span))
            indexed_chars+=len(piece)
    emit()
    if not prepared:
        raise ValueError("DOCX yielded no eligible logical text chunks")
    fingerprint=profile["_fingerprint"]
    ids=[hashlib.sha256((fingerprint+"\x00"+doc_id+"\x00"+str(i)).encode()).hexdigest()
         for i in range(len(prepared))]
    rows=[]
    doc_meta={"source_format":"docx","source_docx_sha256":source_sha,
              "source_capture_id":capture_id,"pagination":"NOT_RENDERED"}
    metadata_evidence={"source_format":{"method":"retained_docx_manifest"},
                       "omitted_optional_pdf_metadata_rules":omitted,
                       "source_text_status":"NATIVE_TOKENS_NOT_RENDERED"}
    for i,(text,spans) in enumerate(prepared):
        part=spans[0]["locator"]["part"]
        section_id=hashlib.sha256((capture_id+"\x00"+part).encode()).hexdigest()
        meta={"source_format":"docx","source_locator_kind":"docx_retained_token_path",
              "capture_id":capture_id,"logical_spans":spans,"section_id":section_id,
              "pagination":"NOT_RENDERED","source_text_status":"NATIVE_TOKENS_NOT_RENDERED",
              "source_facts_verified":False,"source_join_separator":"\n",
              "previous_chunk_id":ids[i-1] if i else None,
              "next_chunk_id":ids[i+1] if i+1<len(ids) else None}
        content_types=["table_cell_text" if spans[0]["table_ancestry"] else "text"]
        if logical_cell_mode:
            meta["docx_table_mode"]="logical_cells_v1"
            meta["docx_whole_table_projection_verified"]=False
            if spans[0]["table_ancestry"]:
                meta["docx_table_review_required"]=True
        chunk=SimpleNamespace(chunk_text=text,section_title="",file_name=file_name,
                              file_path=source_uri,document_metadata=doc_meta,chunk_metadata=meta)
        composed=compose_embedding_text(chunk,fields,sources,max_tokens=max_input,tokenizer=tokenizer)
        rows.append((ids[i],doc_id,fingerprint,i,source_uri,file_name,text,composed,
                     None,None,"","[]",_safe_json(doc_meta),_safe_json(meta),
                     _safe_json(content_types),_safe_json(metadata_evidence)))
    report={"source_hash":source_hash,"prepared_chunks":len(rows),
            "indexed_source_characters":indexed_chars,"withheld_review_blocks":omitted_review,
            "withheld_source_characters":withheld_chars,"whitespace_only_blocks":omitted_whitespace,
            "withheld_split_whitespace_characters":omitted_split_whitespace,
            "omitted_optional_pdf_metadata_rules":omitted,
            "pagination":"NOT_RENDERED","chunk_contract":DOCX_CHUNK_CONTRACT,
            "overlap_tokens_applied":0,"purge_safe":False}
    if logical_cell_mode:
        # These are exact cell-addressable logical text, not qualified whole
        # table payloads. Retain original evidence and require review whenever
        # a table exists, including empty or entirely withheld tables.
        report.update(docx_table_mode="logical_cells_v1",
                      docx_table_review_required=has_table,
                      docx_whole_table_projection_verified=False)
    quality=quality_summary(rows,policy)
    if quality["structural_errors"]:
        raise ValueError("Logical DOCX chunk structural integrity failed")
    return rows,{**report,"quality":quality}


def _docx_existing(doc_id,source_hash,profile,names,capture_id,*,source_binding=None):
    """Check status and row counts in one read, refusing another format's ID."""
    from db import get_conn
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"""SELECT count(*),
                    count(*) FILTER (WHERE chunk_metadata->>'source_format'='docx'),
                    count(*) FILTER (WHERE chunk_metadata->>'capture_id'=%s AND profile_hash=%s)
                    FROM {names['table']} WHERE doc_id=%s""",
                    (capture_id,profile["_fingerprint"],doc_id))
            total,docx_rows,matching=cur.fetchone()
            if total!=docx_rows:
                raise ValueError("DOCX document ID collides with non-DOCX rows")
            binding_column=",source_binding" if source_binding is not None else ""
            cur.execute(f"""SELECT source_hash,profile_hash,chunk_count{binding_column} FROM {names['status']}
                            WHERE doc_id=%s""",(doc_id,))
            status=cur.fetchone()
            if status is None:
                if total:
                    raise ValueError("Existing DOCX rows lack a publication marker")
                return False
            if status[1]!=profile["_fingerprint"]:
                raise ValueError("DOCX document ID has a different profile")
            if status[0]==source_hash:
                if source_binding is not None and status[3]!=source_binding:
                    raise ValueError("DOCX source binding mismatch")
                if total!=status[2] or matching!=total or not total:
                    raise ValueError("DOCX publication reconciliation failed")
                return True
            return False
    finally:
        conn.close()


def run_docx(root,capture_id,profile,*,config,doc_id,file_name,allow_logical_locators=False,translator=None,expected_source_hash=None,review_report=False):
    """Explicit single-document publication using the existing DB transaction.

    Consumers must accept NULL physical page columns and logical span citations.
    The caller owns source-version selection; this is not a fleet scheduler.
    """
    if allow_logical_locators is not True:
        raise PermissionError("Explicit logical citation consumer approval required")
    if _english_contract(profile) and translator is None:
        raise PermissionError("English retrieval requires translation")
    from docx_evidence import verify
    from profile_store import profile_document_lock
    digest=_docx_identity(doc_id,file_name,capture_id)
    if translator is not None:
        digest=hashlib.sha256((digest+"\x00"+translator.identity).encode()).hexdigest()
    names=verify_output(profile,logical_locators=True)
    with profile_document_lock(doc_id,profile["_fingerprint"]) as acquired:
        if not acquired:
            return {"doc_id":doc_id,"status":"BUSY"}
        # Verify evidence even when the publication marker already exists.
        verified=verify(root,capture_id,config=config)
        if expected_source_hash is not None and verified["source_docx_sha256"]!=expected_source_hash:
            raise ValueError("DOCX receipt source version mismatch")
        source_binding=None
        if names.get("source_binding") is True:
            source_binding={"version":1,"format":"docx","capture_id":capture_id,
                            "source_sha256":verified["source_docx_sha256"]}
            digest=hashlib.sha256((digest+"|source-binding-v1|"+_safe_json(source_binding)).encode()).hexdigest()
        if _docx_existing(doc_id,digest,profile,names,capture_id,source_binding=source_binding):
            report={}
            if review_report:
                _,report=prepare_docx_document(root,capture_id,profile,config=config,
                                               doc_id=doc_id,file_name=file_name)
            return {"doc_id":doc_id,"status":"SKIPPED",**report}
        rows,report=prepare_docx_document(root,capture_id,profile,config=config,
                                         doc_id=doc_id,file_name=file_name)
        if translator is not None:
            rows=translator.apply_rows(rows,profile,{"source_file_name":file_name,"source_format":"docx"})
        else:
            _reject_translation_loss(doc_id,names,source_binding if _multilingual_contract(profile) else None)
            if _multilingual_contract(profile):
                rows=native_publication_rows(rows)
        save_document(doc_id,digest,profile,names,rows,source_binding=source_binding)
        return {"doc_id":doc_id,"status":"SUCCESS",**report}


def quality_summary(rows, policy):
    """Bounded, read-only quality indicators for an already prepared document.

    This is not a fidelity certification: original page geometry/cells stay
    authoritative. It catches unexpected oversized chunks, broken neighbor
    links and avoidable tiny-chunk prevalence before optional embeddings.
    """
    import collections
    import re
    import tiktoken
    if not rows:
        raise ValueError("No prepared chunks")
    encoding=tiktoken.get_encoding(policy.get("tokenizer","cl100k_base"))
    limit=policy["max_tokens"]
    floor=policy["min_tokens"]
    lengths=[]
    table_ids=set()
    multi_page_tables=set()
    semantic=policy.get("boundary_mode","v1")=="semantic_v2"
    packed_chunks=0
    packed_source_components=0
    exceptional=collections.Counter()
    short_reasons=collections.Counter()
    issues=[]
    ids=[row[0] for row in rows]
    token_count=lambda value:len(encoding.encode(value,disallowed_special=()))
    last_pdf_start = None
    whole_rows=0
    over_budget=0
    preserved_oversized=0
    for index,row in enumerate(rows):
        chunk_id,doc_id,profile_hash,position=row[:4]
        text=row[6]
        start,end=row[8:10]
        meta=json.loads(row[13])
        size=token_count(text)
        lengths.append(size)
        if position!=index:
            issues.append(f"noncontiguous chunk_index {index}")
        if meta.get("source_format")=="docx":
            spans=meta.get("logical_spans")
            if (start is not None or end is not None or meta.get("pagination")!="NOT_RENDERED"
                    or not isinstance(spans,list) or not spans):
                issues.append(f"invalid logical source chunk {index}")
            else:
                for span in spans:
                    loc=span.get("locator",{})
                    path=loc.get("token_path")
                    if (loc.get("kind")!="docx_retained_token_path"
                            or not isinstance(loc.get("part"),str)
                            or not isinstance(path,list) or not path
                            or any(type(i) is not int or i<0 for i in path)
                            or type(span.get("char_start")) is not int
                            or type(span.get("char_end")) is not int
                            or not 0<=span["char_start"]<span["char_end"]
                            or not re.fullmatch(r"[0-9a-f]{64}",span.get("text_sha256",""))):
                        issues.append(f"invalid logical span chunk {index}")
        elif (not isinstance(start,int) or not isinstance(end,int)
                or start<1 or end<start):
            issues.append(f"invalid source pages chunk {index}")
        if semantic and meta.get("source_format") != "docx" and type(start) is int:
            if last_pdf_start is not None and start < last_pdf_start:
                issues.append(f"out-of-order PDF source page chunk {index}")
            last_pdf_start = start
        whole=(policy.get("table_storage_mode")=="whole_v1"
               and meta.get("table_storage_mode")=="whole_v1"
               and meta.get("embedding_eligible") is False
               and json.loads(row[14])==["table"])
        preserved=(policy.get("prose_policy")=="strict_section_v1"
                   and meta.get("semantic_boundary")=="strict_section_v1"
                   and meta.get("oversized_paragraph_preserved") is True
                   and meta.get("paragraph_token_count")==size and size>limit
                   and (meta.get("prose_paragraph_count")==1 if policy.get("paragraph_layout")
                        else len(meta.get("prose_source_units",[]))==1)
                   and json.loads(row[14])==["text"])
        if preserved:
            preserved_oversized+=1
        if whole:
            whole_rows+=1
            if len(text.encode("utf-8"))>policy["whole_table_max_bytes"]:
                issues.append(f"whole table byte budget chunk {index}")
            if index+1>=len(rows):
                issues.append(f"missing table summary chunk {index}")
            else:
                following=json.loads(rows[index+1][13])
                if (following.get("source_kind")!="table_summary"
                        or following.get("source_chunk_id")!=chunk_id
                        or following.get("table_id")!=meta.get("table_id")):
                    issues.append(f"invalid adjacent table summary chunk {index}")
        elif size>limit:
            over_budget+=1
        if not text.strip() or (size>limit and not whole and not preserved):
            issues.append(f"invalid token budget chunk {index}")
        prev=ids[index-1] if index else None
        nxt=ids[index+1] if index+1<len(ids) else None
        if semantic:
            if meta.get("previous_chunk_id")!=prev or meta.get("next_chunk_id")!=nxt:
                issues.append(f"broken neighbor links chunk {index}")
            if not meta.get("section_id"):
                issues.append(f"missing section_id chunk {index}")
        if "physical_table_body" in json.loads(row[14]):
            body=meta.get("physical_table_body")
            if (not isinstance(body,dict) or body.get("logical_rows_verified") is not False
                    or body.get("source_page")!=start or start!=end
                    or not re.fullmatch(r"[0-9a-f]{64}",body.get("physical_body_sha256",""))
                    or not re.fullmatch(r"[0-9a-f]{64}",body.get("source_header_sha256",""))
                    or meta.get("table_id") or meta.get("table_ids")
                    or not (body.get("physical_line_indices") or body.get("detected_header_row_indices"))):
                issues.append(f"invalid physical table layout provenance chunk {index}")
        for tid in meta.get("table_ids") or (
                [meta["table_id"]] if meta.get("table_id") else []):
            table_ids.add(tid)
            if meta.get("table_continuation_verified"):
                multi_page_tables.add(tid)
        for component in meta.get("table_components",[]):
            if component.get("table_id"):
                table_ids.add(component["table_id"])
                if component.get("continuation_verified"):
                    multi_page_tables.add(component["table_id"])
        components=meta.get("source_components",[])
        if components:
            packed_chunks+=1
            packed_source_components+=len(components)
            if len(components)<2 or meta.get("packing_policy")!="merge_forward":
                issues.append(f"invalid packing descriptor chunk {index}")
            referenced=set()
            for component in components:
                if (not isinstance(component,dict)
                        or type(component.get("page_start")) is not int
                        or type(component.get("page_end")) is not int
                        or component["page_start"]<start
                        or component["page_end"]>end
                        or not re.fullmatch(r"[0-9a-f]{64}",
                                            component.get("text_sha256",""))):
                    issues.append(f"invalid source component chunk {index}")
                    continue
                referenced.update(component.get("table_ids",[]))
            if referenced!=set(meta.get("table_ids",[])):
                issues.append(f"packed source table lineage mismatch chunk {index}")
        for reason in meta.get("exceptional_splits",[]):
            exceptional[reason]+=1
        if size<floor:
            if meta.get("table_id") or meta.get("table_ids"):
                short_reasons["table_boundary"]+=1
            elif meta.get("previous_chunk_id") is None or meta.get("next_chunk_id") is None:
                short_reasons["document_boundary"]+=1
            else:
                short_reasons["section_or_structure_boundary"]+=1
    ordered=sorted(lengths)
    def percentile(p):
        return ordered[max(0,(len(ordered)*p+99)//100-1)]
    return {
        "chunk_count":len(rows),
        "token_budget":limit,
        "min_tokens_soft_target":floor,
        "token_p50":percentile(50),
        "token_p90":percentile(90),
        "token_p95":percentile(95),
        "token_max":ordered[-1],
        "chunks_below_min_tokens":sum(x<floor for x in lengths),
        "chunks_above_budget":over_budget,
        **({"oversized_paragraphs_preserved":preserved_oversized}
           if policy.get("prose_policy")=="strict_section_v1" else {}),
        "whole_tables_excluded_from_embedding_budget":whole_rows,
        "short_chunk_categories":dict(short_reasons),
        "exceptional_split_categories":dict(exceptional),
        "packed_chunks":packed_chunks,
        "packed_source_components":packed_source_components,
        "estimated_original_chunks":len(rows)+packed_source_components-packed_chunks,
        "logical_tables":len(table_ids),
        "linked_multi_page_tables":len(multi_page_tables),
        "structural_errors":len(issues),
        "structural_error_examples":issues[:10],
    }


def _english_contract(profile):
    return profile.get("output",{}).get("text_contract")=="english_v1"


def _multilingual_contract(profile):
    return profile.get("output",{}).get("text_contract")=="multilingual_v1"


def native_publication_rows(rows):
    """Publish native or explicitly derived text without asserting English."""
    result=[]
    for row in rows:
        meta=json.loads(row[13])
        derived=meta.get("source_kind") in ("visual_model","table_summary")
        meta["text_status"]="DERIVED_ONLY" if derived else "NATIVE_ONLY"
        result.append(row[:6]+(None if derived else row[6],row[6])+row[8:13]+(_safe_json(meta),)+row[14:])
    return result


def init_output(profile, *, apply=False):
    """Only an explicit --apply writes DDL; existing tables are never migrated."""
    names = identifiers(profile)
    if not apply:
        return {"ddl_required": True, "destination": names["table"],
                "status": "NO_WRITES"}
    from db import get_conn
    from profile_store import _safe_identifier
    dims = profile["embedding"].get("dimensions", 1536)
    if type(dims) is not int or not 1 <= dims <= 16000:
        raise ValueError("embedding.dimensions must be 1..16000")
    if len(names["table_name"] + "_doc_idx") > 63:
        raise ValueError("Output index identifier too long")
    multilingual=_multilingual_contract(profile)
    native_column="native_text" if _english_contract(profile) or multilingual else "source_chunk_text"
    native_constraint="" if _english_contract(profile) or multilingual else " NOT NULL"
    extra_columns=""
    manifest_extra=""
    if multilingual:
        fields=("protocol_number","application_type","application_number","indication_code","document_title","report_date")
        extra_columns=", english_text text GENERATED ALWAYS AS (CASE WHEN chunk_metadata->'translation'->>'target_language'='en' THEN chunk_text END) STORED"
        extra_columns+="".join(f", {field} text GENERATED ALWAYS AS (document_metadata->>'{field}') STORED" for field in fields)
        extra_columns+=", study_identifier text GENERATED ALWAYS AS (chunk_metadata->>'study_identifier') STORED"
        manifest_extra=", translation_state text NOT NULL DEFAULT 'PENDING' CHECK(translation_state IN ('PENDING','COMPLETE','FAILED'))"
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # Do not enable extensions or change source schemas.
            cur.execute("SELECT 1 FROM pg_type WHERE typname='vector'")
            if not cur.fetchone():
                raise ValueError("pgvector must already be installed by the DBA")
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {names['schema']}")
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS {names['table']} (
                  chunk_id text PRIMARY KEY,
                  doc_id text NOT NULL,
                  profile_hash text NOT NULL,
                  chunk_index integer NOT NULL,
                  file_path text NOT NULL,
                  file_name text NOT NULL,
                  {native_column} text{native_constraint},
                  chunk_text text NOT NULL,
                  chunk_vector vector({dims}),
                  embedding_processing_note text,
                  page_start integer,
                  page_end integer,
                  section_title text,
                  headers jsonb NOT NULL,
                  document_metadata jsonb NOT NULL,
                  chunk_metadata jsonb NOT NULL,
                  content_types jsonb NOT NULL,
                  metadata_evidence jsonb NOT NULL{extra_columns}
                )
            """)
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS {names['status']} (
                  doc_id text PRIMARY KEY, profile_hash text NOT NULL,
                  source_hash text NOT NULL, chunk_count bigint NOT NULL,
                  source_binding jsonb,
                  updated_at timestamptz NOT NULL DEFAULT now(){manifest_extra}
                )
            """)
            cur.execute(f"""
                CREATE TABLE IF NOT EXISTS {names['failures']} (
                  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                  doc_id text NOT NULL, profile_hash text NOT NULL,
                  error_code text NOT NULL, error_message text NOT NULL,
                  occurred_at timestamptz NOT NULL DEFAULT now()
                )
            """)
            cur.execute(
                f"CREATE INDEX IF NOT EXISTS {_safe_identifier(names['table_name'] + '_doc_idx')} "
                f"ON {names['table']} (doc_id)"
            )
            # Explicit initialization prepares the pending-vector hot path.
            cur.execute(
                f"CREATE INDEX IF NOT EXISTS {_safe_identifier(names['table_name'] + '_pending_vec_idx')} "
                f"ON {names['table']} (chunk_id) WHERE chunk_vector IS NULL"
            )
            cur.execute(f"SELECT DISTINCT profile_hash FROM {names['status']} LIMIT 2")
            seen = {x[0] for x in cur.fetchall()}
            if seen and seen != {profile["_fingerprint"]}:
                raise ValueError("Output table already contains a different processing profile")
            if multilingual:
                cur.execute(f"CREATE INDEX IF NOT EXISTS {_safe_identifier(names['table_name']+'_trans_idx')} ON {names['status']} (doc_id) WHERE translation_state='PENDING'")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"created_or_verified": names["table"], "source_unchanged": True}


def verify_output(profile, *, logical_locators=False):
    """Refuse to write to an uninitialized or differently configured table."""
    from db import get_conn
    names = identifiers(profile)
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            for name in ("table", "status", "failures"):
                cur.execute("SELECT to_regclass(%s)", (names[name],))
                if cur.fetchone()[0] is None:
                    raise ValueError("Missing output table; run init --apply in staging first")
            cur.execute(f"SELECT DISTINCT profile_hash FROM {names['status']} LIMIT 2")
            seen = {x[0] for x in cur.fetchall()}
            if seen and seen != {profile["_fingerprint"]}:
                raise ValueError("Output table has a different profile hash; use a NEW table")
            cur.execute(f"""SELECT column_name,data_type FROM information_schema.columns
                            WHERE table_schema=%s AND table_name=%s""",
                        (profile["output"]["schema"], profile["output"]["table"]))
            columns = dict(cur.fetchall())
            expected = {"chunk_id","doc_id","profile_hash","chunk_index","file_path",
                        "file_name",("native_text" if _english_contract(profile) or _multilingual_contract(profile) else "source_chunk_text"),"chunk_text","chunk_vector",
                        "embedding_processing_note","page_start","page_end",
                        "section_title","headers","document_metadata",
                        "chunk_metadata","content_types","metadata_evidence"}
            if _multilingual_contract(profile):
                expected.update(("english_text","protocol_number","application_type","application_number","indication_code","document_title","report_date","study_identifier"))
            if not expected.issubset(columns):
                raise ValueError("Output table incompatible with materialization schema; use a new configured table for the English contract")
            if logical_locators:
                cur.execute("""SELECT column_name,is_nullable FROM information_schema.columns
                               WHERE table_schema=%s AND table_name=%s
                                 AND column_name IN ('page_start','page_end')""",
                            (profile["output"]["schema"],profile["output"]["table"]))
                if dict(cur.fetchall())!={"page_start":"YES","page_end":"YES"}:
                    raise ValueError("DOCX publication requires nullable physical page columns")
            cur.execute(f"""SELECT a.atttypmod FROM pg_attribute a
                WHERE a.attrelid=%s::regclass AND a.attname='chunk_vector'""",
                (names["table"],))
            dim_row = cur.fetchone()
            dims = profile["embedding"].get("dimensions",1536)
            if dim_row is None or dim_row[0] != dims:
                raise ValueError("Output pgvector dimension differs from profile")
            # Existing destinations are deliberately not migrated or certified.
            # New tables can persist a source-byte binding atomically.
            cur.execute("""SELECT EXISTS(SELECT 1 FROM pg_attribute
                WHERE attrelid=%s::regclass AND attname='source_binding'
                  AND atttypid='jsonb'::regtype AND NOT attisdropped)""",(names["status"],))
            names["source_binding"]=bool(cur.fetchone()[0])
    finally:
        conn.close()
    return names


def _current(doc_id, source_hash, profile, names, *, source_binding=None):
    from db import get_conn
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # A matching source digest alone does not prove that the
            # published rows still exist. Reconcile in the same snapshot,
            # including contiguous unique chunk indices and profile identity.
            binding_filter=" AND s.source_binding=%s::jsonb" if source_binding is not None else ""
            params=(doc_id,source_hash,profile["_fingerprint"])
            if source_binding is not None:
                params+=(_safe_json(source_binding),)
            cur.execute(f"""SELECT s.chunk_count,count(c.chunk_id),
                    count(DISTINCT c.chunk_index),min(c.chunk_index),max(c.chunk_index),
                    count(c.chunk_id) FILTER (WHERE c.profile_hash IS DISTINCT FROM s.profile_hash)
                FROM {names['status']} s
                LEFT JOIN {names['table']} c ON c.doc_id=s.doc_id
                WHERE s.doc_id=%s AND s.source_hash=%s AND s.profile_hash=%s{binding_filter}
                GROUP BY s.doc_id,s.chunk_count,s.profile_hash""",params)
            row=cur.fetchone()
            if row is None:
                return False
            expected,total,unique,first,last,foreign=row
            if not expected or (total,unique,first,last,foreign)!=(expected,expected,0,expected-1,0):
                raise ValueError("PDF publication reconciliation failed")
            return True
    finally:
        conn.close()


def _native_publication_version(cur, profile, doc_id, *, lock=False):
    """Read the exact native publication marker, optionally fencing its update."""
    from page_stage import names as stage_names
    table=stage_names(profile)["docs"]
    suffix=" FOR SHARE" if lock else ""
    cur.execute(f"""SELECT source_hash,extraction_hash,page_count,completed_at
                    FROM {table} WHERE doc_id=%s{suffix}""",(doc_id,))
    return cur.fetchone()


def save_document(doc_id, source_hash, profile, names, rows, *, expected_native_version=None, source_binding=None,pending_marker=None,protect_existing_vectors=False):
    from db import get_conn
    from psycopg2.extras import execute_values
    if not rows or any(row[1] != doc_id for row in rows):
        raise ValueError("Cannot publish missing/mixed document chunks")
    english=_english_contract(profile)
    multilingual=_multilingual_contract(profile)
    native_column="native_text" if english or multilingual else "source_chunk_text"
    if english or multilingual:
        for row in rows:
            meta=json.loads(row[13])
            trans=meta.get("translation",{})
            derived=meta.get("source_kind") in ("visual_model","table_summary")
            if multilingual and not trans:
                if (not isinstance(row[7],str) or not row[7].strip()
                        or (derived and (row[6] is not None or meta.get("text_status")!="DERIVED_ONLY"))
                        or (not derived and (row[6]!=row[7] or meta.get("text_status")!="NATIVE_ONLY"))):
                    raise ValueError("Invalid native-first retrieval text")
                continue
            if (trans.get("target_language")!="en" or not isinstance(row[7],str)
                    or not row[7].strip() or trans.get("status") not in
                    ("ENGLISH_SOURCE","MACHINE_TRANSLATION_UNVERIFIED","MODEL_ENGLISH_UNVERIFIED","DERIVED_ENGLISH_UNVERIFIED")):
                raise ValueError("English contract requires validated English-target translation for every chunk")
            if derived:
                expected_status="MODEL_ENGLISH_UNVERIFIED" if meta.get("source_kind")=="visual_model" else "DERIVED_ENGLISH_UNVERIFIED"
                if row[6] is not None or trans["status"]!=expected_status:
                    raise ValueError("Model observations must not be presented as native source text")
            elif (not isinstance(row[6],str) or not row[6].strip()
                    or trans.get("source_text_sha256")!=hashlib.sha256(row[6].encode()).hexdigest()):
                raise ValueError("Native text provenance mismatch")
    whole_mode=profile["chunking"].get("table_storage_mode")=="whole_v1"
    marker=profile["existing_chunks"].get("exclude_note_value") if whole_mode else None
    if whole_mode and not marker:
        raise ValueError("Whole table publication requires configured embedding exclusion")
    conn = get_conn()
    try:
        with conn.cursor() as cur:
            # The native marker can change after enrichment's read-only check.
            # Fence its update only during the short retrieval write transaction,
            # never across translation or model calls. A stale marker must not
            # replace an existing complete retrieval publication.
            if expected_native_version is not None:
                if _native_publication_version(cur,profile,doc_id,lock=True)!=expected_native_version:
                    raise ValueError("Native publication version changed before retrieval commit")
            if pending_marker is not None:
                from deferred_translation import names as pending_names
                pending=pending_names(profile)
                cur.execute(f"SELECT source_hash,source_binding,chunk_count,profile_hash FROM {pending['docs']} WHERE doc_id=%s FOR UPDATE",(doc_id,))
                if cur.fetchone()!=pending_marker:
                    raise ValueError("Pending publication changed")
                cur.execute(f"SELECT 1 FROM {names['status']} WHERE doc_id=%s",(doc_id,))
                if cur.fetchone():
                    raise ValueError("Pending promotion cannot overwrite English publication")
            if protect_existing_vectors:
                cur.execute(f"SELECT chunk_vector IS NOT NULL FROM {names['table']} WHERE doc_id=%s FOR UPDATE",(doc_id,))
                if any(row[0] for row in cur.fetchall()):
                    raise ValueError("Refusing native-only replacement of existing vectors")
            # A document is replaced only after every new chunk has passed
            # deterministic chunking, metadata and embedding-input validation.
            cur.execute(f"DELETE FROM {names['table']} WHERE doc_id=%s", (doc_id,))
            execute_values(cur, f"""INSERT INTO {names['table']} (
                chunk_id,doc_id,profile_hash,chunk_index,file_path,file_name,
                {native_column},chunk_text,page_start,page_end,section_title,
                headers,document_metadata,chunk_metadata,content_types,metadata_evidence
                ) VALUES %s""", rows,
                template="(" + ",".join(["%s"] * 11 + ["%s::jsonb"] * 5) + ")",
                page_size=200)
            if whole_mode:
                # Existing note column only. The marker is written in the
                # same transaction as the complete source chunk publication.
                cur.execute(f"""UPDATE {names['table']} SET embedding_processing_note=%s
                    WHERE doc_id=%s AND chunk_metadata->>'table_storage_mode'='whole_v1'""",
                    (marker,doc_id))
            binding_column=",source_binding" if names.get("source_binding") is True else ""
            binding_value=",%s::jsonb" if binding_column else ""
            binding_update=",source_binding=EXCLUDED.source_binding" if binding_column else ""
            params=(doc_id, profile["_fingerprint"], source_hash, len(rows))
            if binding_column:
                params+=(_safe_json(source_binding) if source_binding is not None else None,)
            cur.execute(f"""INSERT INTO {names['status']} (
                    doc_id,profile_hash,source_hash,chunk_count,updated_at{binding_column})
                    VALUES (%s,%s,%s,%s,now(){binding_value})
                    ON CONFLICT (doc_id) DO UPDATE SET
                    profile_hash=EXCLUDED.profile_hash,
                    source_hash=EXCLUDED.source_hash,
                    chunk_count=EXCLUDED.chunk_count,updated_at=now(){binding_update}""",params)
            if multilingual:
                state="COMPLETE" if all("translation" in json.loads(row[13]) for row in rows) else "PENDING"
                cur.execute(f"UPDATE {names['status']} SET translation_state=%s WHERE doc_id=%s",(state,doc_id))
            if pending_marker is not None:
                cur.execute(f"DELETE FROM {pending['docs']} WHERE doc_id=%s",(doc_id,))
                if cur.rowcount!=1:
                    raise ValueError("Pending promotion reconciliation failed")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def record_failure(doc_id, profile, names, exc):
    from db import get_conn
    conn = get_conn()
    message = (type(exc).__name__ + ": " + str(exc))[:1000]
    try:
        with conn.cursor() as cur:
            cur.execute(f"""INSERT INTO {names['failures']} (
                doc_id, profile_hash, error_code, error_message
                ) VALUES (%s,%s,%s,%s)""",
                (doc_id, profile["_fingerprint"], type(exc).__name__[:80], message))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _pack_ocr_page_regions(parts, budget, count):
    """Pack nearby small OCR regions on one page; never infer logical cells.

    Each component retains exact source text offsets and its own OCR provenance.
    Physical ordering is approximate, not verified table or form reading order.
    Missing/invalid geometry and oversized regions keep their original contract.
    """
    import math
    from itertools import groupby

    def box(part):
        b=part.get("provenance",{}).get("bbox")
        if (isinstance(b,(list,tuple)) and len(b)==4
                and all(type(v) in (int,float) and math.isfinite(v) for v in b)
                and b[0]<b[2] and b[1]<b[3]):
            return b
        return None

    def eligible(part):
        return (part["kind"]=="ocr" and box(part) is not None
                and part["text"].strip()
                and part["provenance"].get("asset_id")
                and part["provenance"].get("ocr_hash")
                and count(part["text"])<=budget)

    def nearby(a,b):
        # Only adjacent/overlapping physical regions, not a guessed table grid.
        xgap=max(0,a[0]-b[2],b[0]-a[2])
        ygap=max(0,a[1]-b[3],b[1]-a[3])
        return ((xgap<=12 and ygap<=2) or (ygap<=12 and xgap<=2))

    def emit(group):
        if len(group)==1:
            return group[0]
        components=[]
        offset=0
        for part in group:
            length=len(part["text"])
            components.append({"provenance":part["provenance"],
                               "char_start":0,"char_end":length,
                               "chunk_char_start":offset,
                               "chunk_char_end":offset+length})
            offset+=length+1
        return {"page":group[0]["page"],"kind":"ocr",
                "text":"\n".join(p["text"] for p in group),
                "provenance":{"ocr_hash":group[0]["provenance"]["ocr_hash"],
                              "ocr_components":components,
                              "layout_order":"bbox_top_left_unverified",
                              "source_facts_verified":False,
                              "logical_rows_verified":False}}

    # The production finisher already sorts by page/kind. Sort again by page
    # only (stable), so callers cannot accidentally group across pages.
    for _, page_parts in groupby(sorted(parts,key=lambda p:p["page"]),
                                  key=lambda p:p["page"]):
        candidates=[]
        other=[]
        for part in page_parts:
            (candidates if eligible(part) else other).append(part)
        candidates.sort(key=lambda p:(box(p)[1],box(p)[0],
                                      p["provenance"]["asset_id"]))
        group=[]
        body=""
        for part in candidates:
            joined=body+"\n"+part["text"] if group else part["text"]
            if group and (len(group)>=64
                    or group[0]["provenance"]["ocr_hash"]!=part["provenance"]["ocr_hash"]
                    or not nearby(box(group[-1]),box(part))
                    or count(joined)>budget):
                yield emit(group)
                group=[]
                joined=part["text"]
            group.append(part)
            body=joined
        if group:
            yield emit(group)
        yield from other


def _provider_line_slices(text,budget,count):
    """Pack complete provider lines without normalizing or inventing text."""
    start=offset=0
    for line in text.splitlines(keepends=True):
        end=offset+len(line)
        if offset>start and count(text[start:end])>budget:
            yield start,offset,text[start:offset],False
            start=offset
        if count(line)>budget:
            for a,b,piece in _exact_slices(line,budget,count):
                yield offset+a,offset+b,piece,True
            start=end
        offset=end
    if start<len(text):
        yield start,len(text),text[start:],False


def _ocr_word_offsets(text,regions):
    """All-or-nothing alignment against the original provider transcription.

    Require exact monotone non-whitespace coverage. Coordinates are original
    OCR input pixels, not inferred PDF rows/cells or validated reading order.
    """
    import math
    if not isinstance(regions,list) or not regions:
        return None
    cursor=0
    words=[]
    for region in regions:
        if not isinstance(region,dict) or region.get("kind")!="word":
            return None
        word=region.get("text")
        poly=region.get("polygon")
        conf=region.get("confidence")
        if (not isinstance(word,str) or not word or not word.strip()
                or not isinstance(poly,list) or len(poly)!=4
                or any(not isinstance(v,list) or len(v)!=2 or
                       any(type(x) not in (int,float) or not math.isfinite(x) for x in v)
                       for v in poly)
                or type(conf) not in (int,float) or not math.isfinite(conf) or not 0<=conf<=1):
            return None
        while cursor<len(text) and text[cursor].isspace():
            cursor+=1
        if not text.startswith(word,cursor):
            return None
        end=cursor+len(word)
        words.append({"char_start":cursor,"char_end":end,
                      "polygon":poly,"confidence":conf})
        cursor=end
    if text[cursor:].strip():
        return None
    return words


def _ocr_line_publication(part,budget,count):
    """Preserve provider line boundaries and per-chunk exact word geometry."""
    from bisect import bisect_right
    text=part["text"]
    provenance=dict(part["provenance"])
    words=_ocr_word_offsets(text,provenance.pop("ocr_word_regions",None))
    ends=[w["char_end"] for w in words] if words is not None else []
    digest=hashlib.sha256(text.encode("utf-8")).hexdigest()
    for start,end,piece,split in _provider_line_slices(text,budget,count):
        selected=[]
        if words is not None:
            i=bisect_right(ends,start)
            while i<len(words) and words[i]["char_start"]<end:
                w=words[i]
                selected.append({**w,
                    "chunk_char_start":max(w["char_start"],start)-start,
                    "chunk_char_end":min(w["char_end"],end)-start})
                i+=1
        # Store only the word geometry belonging to this chunk. Original word
        # offsets are relative to the source OCR asset, clipped offsets to the
        # chunk; a word split by the budget is not reconstructed.
        line_ranges=[]
        cursor=start
        for line in piece.splitlines(keepends=True):
            line_ranges.append([cursor,cursor+len(line)])
            cursor+=len(line)
        yield start,end,piece,{**provenance,
            "ocr_layout_status":("EXACT_WORD_ALIGNMENT" if words is not None
                                 else "UNALIGNED_PROVIDER_TEXT"),
            "ocr_geometry_reference":"ocr_input_pixels",
            "raw_ocr_text_sha256":digest,
            "provider_line_ranges":line_ranges,
            "word_geometry":selected,
            "oversized_line_split":split,
            "logical_rows_verified":False,
            "source_facts_verified":False}


def append_enrichment_rows(struct,profile,rows,parts):
    """Same existing publication contract, independent source-linked text.

    OCR is transcription, LLM observations are explicitly unverified. No
    generated table cells or numeric interpretation. Native chunks unchanged.
    """
    from types import SimpleNamespace
    import tiktoken
    policy=profile["chunking"]
    tokenizer=policy.get("tokenizer","cl100k_base")
    encoder=tiktoken.get_encoding(tokenizer)
    count=lambda text:len(encoder.encode(text,disallowed_special=()))
    fingerprint=profile["_fingerprint"]
    if rows:
        meta=json.loads(rows[0][12]); evidence=json.loads(rows[0][15])
    else:
        from metadata_extractor import attach_metadata
        meta=attach_metadata(struct,[],profile["metadata"])
        evidence=getattr(struct,"metadata_evidence",{})
        for key,value in getattr(struct,"source_metadata",{}).items():
            if key in meta and str(meta[key])!=str(value):
                raise ValueError("Conflicting source metadata "+key)
            meta[key]=value
    sources=getattr(struct,"source_metadata",{})
    # Validate before packing so malformed input cannot disappear in a group.
    if policy.get("ocr_context_mode")=="page_regions_v1":
        for part in parts:
            if part["kind"] not in ("ocr","visual_model") or not 1<=part["page"]<=struct.page_count:
                raise ValueError("Invalid enriched source")
        parts=_pack_ocr_page_regions(parts,policy["max_tokens"],count)
    for part in parts:
        if part["kind"] not in ("ocr","visual_model") or not 1<=part["page"]<=struct.page_count:
            raise ValueError("Invalid enriched source")
        text=part["text"]
        provider_lines=(part["kind"]=="ocr" and policy.get("ocr_context_mode")=="provider_lines_v1")
        slices=(_ocr_line_publication(part,policy["max_tokens"],count) if provider_lines else
                ((start,end,piece,part["provenance"])
                 for start,end,piece in _exact_slices(text,policy["max_tokens"],count)))
        for start,end,piece,provenance in slices:
            if not piece.strip():
                continue
            index=len(rows)
            cid=hashlib.sha256((fingerprint+"\x00"+struct.doc_id+"\x00"+str(index)).encode()).hexdigest()
            page=part["page"]
            cm={"source_format":"pdf","source_kind":part["kind"],"source_facts_verified":False,
                "section_id":hashlib.sha256((struct.doc_id+":"+str(page)).encode()).hexdigest(),
                "source_provenance":provenance,"char_start":start,"char_end":end}
            if provider_lines:
                cm["ocr_context_mode"]="provider_lines_v1"
                cm["char_offsets"]="raw_ocr_asset_text"
            if "ocr_components" in provenance:
                # The packer guarantees one complete in-budget composite.
                # Never publish offsets which address only part of a composite.
                if start!=0 or end!=len(text):
                    raise ValueError("Unexpected split of packed OCR regions")
                cm["ocr_context_mode"]="page_regions_v1"
                cm["char_offsets"]="composite_text"
            if part["kind"]=="visual_model":
                # Label every split, including continuations. The input
                # model result is not a transcription of the original page.
                cm["source_text_status"]="MODEL_OBSERVATIONS_UNVERIFIED"
            else:
                cm["source_text_status"]="OCR_TRANSCRIPTION_UNVERIFIED"
            chunk=SimpleNamespace(chunk_text=piece,section_title="",file_name=struct.file_name,
                                  file_path=struct.file_path,document_metadata=meta,chunk_metadata=cm)
            composed=compose_embedding_text(chunk,profile["embedding"].get("input_fields",["chunk_text"]),
                       sources,max_tokens=profile["embedding"].get("input_max_tokens",6000),tokenizer=tokenizer)
            rows.append((cid,struct.doc_id,fingerprint,index,struct.file_path,struct.file_name,
                         piece,composed,page,page,"","[]",_safe_json(meta),_safe_json(cm),
                         _safe_json([part["kind"]]),_safe_json(evidence)))
    for i,row in enumerate(rows):
        cm=json.loads(row[13])
        cm["previous_chunk_id"]=rows[i-1][0] if i else None
        cm["next_chunk_id"]=rows[i+1][0] if i+1<len(rows) else None
        rows[i]=row[:13]+(_safe_json(cm),)+row[14:]
    if policy.get("boundary_mode")=="semantic_v2":
        rows=finalize_pdf_rows(rows)
    if quality_summary(rows,policy)["structural_errors"]:
        raise ValueError("Enriched publication structural integrity failed")
    return rows


def _reject_translation_loss(doc_id,names,source_binding=None):
    from db import get_conn
    conn=get_conn()
    try:
        with conn.cursor() as cur:
            # Verified changed source bytes supersede the old translation.
            if source_binding is not None and names.get("source_binding") is True:
                cur.execute(f"SELECT source_binding FROM {names['status']} WHERE doc_id=%s",(doc_id,))
                old=cur.fetchone()
                if (old and isinstance(old[0],dict) and old[0].get("source_sha256")
                        and old[0]["source_sha256"]!=source_binding["source_sha256"]):
                    return
            cur.execute(f"""SELECT 1 FROM {names['table']} WHERE doc_id=%s
                          AND chunk_metadata ? 'translation' LIMIT 1""",(doc_id,))
            if cur.fetchone():
                raise ValueError("Refusing to replace translated output without translation enabled")
    finally:
        conn.rollback()
        conn.close()


def run_one(doc_id, profile, names,*,enrichment=None,expected_source_hash=None,translator=None,expected_capture_id=None,expected_extraction_hash=None,defer_translation=False,protect_existing_vectors=False):
    from profile_store import profile_document_lock
    from extracted_source import load_extracted_document
    try:
        with profile_document_lock(str(doc_id), profile["_fingerprint"]) as acquired:
            if not acquired:
                return {"doc_id":str(doc_id),"status":"BUSY"}
            # A native version change invalidates any selected OCR/model output.
            def read_version():
                if expected_source_hash is None:
                    return None
                from db import get_conn
                conn=get_conn()
                try:
                    with conn.cursor() as cur:
                        version=_native_publication_version(cur,profile,doc_id)
                        if (version is None or version[0]!=expected_source_hash
                                or (expected_extraction_hash is not None
                                    and version[1]!=expected_extraction_hash)):
                            raise ValueError("Native version changed during enrichment")
                        return version
                finally:
                    conn.rollback()
                    conn.close()
            native_version=read_version()
            source_binding=None
            if names.get("source_binding") is True and native_version is not None and expected_capture_id is not None:
                if not re.fullmatch(r"[0-9a-f]{64}",expected_capture_id):
                    raise ValueError("Invalid expected capture identity")
                source_binding={"version":1,"format":"pdf","source_sha256":native_version[0],
                    "extraction_hash":native_version[1],"physical_pages":native_version[2],
                    "native_completed_at":native_version[3].astimezone(timezone.utc).isoformat(),"capture_id":expected_capture_id}
            if defer_translation and (translator is not None or not _english_contract(profile) or source_binding is None):
                raise ValueError("Deferred translation requires bound English profile")
            if _english_contract(profile) and translator is None and not defer_translation:
                raise PermissionError("English retrieval requires translation")
            if enrichment is None:
                from db import get_conn
                conn=get_conn()
                try:
                    with conn.cursor() as cur:
                        cur.execute(f"""SELECT 1 FROM {names['table']} WHERE doc_id=%s
                              AND chunk_metadata->>'source_kind' IN ('ocr','visual_model') LIMIT 1""",(doc_id,))
                        if cur.fetchone():
                            raise ValueError("Refusing to replace enriched output with native-only chunks")
                finally:
                    conn.rollback()
                    conn.close()
            tick=time.monotonic()
            struct, digest = load_extracted_document(profile, doc_id)
            LOG.info("materialize doc=%s stage=load_source elapsed_seconds=%.3f",
                     str(doc_id)[:12],time.monotonic()-tick)
            if enrichment is not None:
                digest=hashlib.sha256((digest+"\x00enriched-v1\x00"+_safe_json(enrichment)).encode()).hexdigest()
            if translator is not None:
                digest=hashlib.sha256((digest+"\x00"+translator.identity).encode()).hexdigest()
            if source_binding is not None:
                digest=hashlib.sha256((digest+"|source-binding-v1|"+_safe_json(source_binding)).encode()).hexdigest()
            if not defer_translation and _current(str(doc_id),digest,profile,names,source_binding=source_binding):
                if read_version()!=native_version:
                    raise ValueError("Native publication version changed during replay")
                return {"doc_id":str(doc_id),"status":"SKIPPED"}
            if translator is None and not defer_translation:
                _reject_translation_loss(doc_id,names,source_binding if _multilingual_contract(profile) else None)
            tick=time.monotonic()
            try:
                rows=prepare_document(struct,profile)
            except ValueError as exc:
                if not enrichment or str(exc)!="Document yielded no chunks; source remains unchanged":
                    raise
                rows=[]
            if enrichment is not None:
                rows=append_enrichment_rows(struct,profile,rows,enrichment)
            LOG.info("materialize doc=%s stage=chunk_metadata rows=%d elapsed_seconds=%.3f",
                     str(doc_id)[:12],len(rows),time.monotonic()-tick)
            if profile["chunking"].get("table_storage_mode")=="whole_v1":
                if translator is not None or defer_translation:
                    raise ValueError("Whole-table translation is not qualified")
                if quality_summary(rows,profile["chunking"])["structural_errors"]:
                    raise ValueError("Whole-table publication structural integrity failed")
            if defer_translation:
                from deferred_translation import stage
                outcome=stage(profile,names,str(doc_id),digest,source_binding,native_version,rows)
                return {"doc_id":str(doc_id),"status":outcome,"chunks":len(rows),"translation_pending":True}
            if translator is not None:
                tick=time.monotonic()
                rows=translator.apply_rows(rows,profile,getattr(struct,"source_metadata",{}))
                LOG.info("materialize doc=%s stage=translation elapsed_seconds=%.3f",
                         str(doc_id)[:12],time.monotonic()-tick)
            if translator is None and _multilingual_contract(profile):
                rows=native_publication_rows(rows)
            tick=time.monotonic()
            save_document(str(doc_id),digest,profile,names,rows,
                          expected_native_version=native_version,source_binding=source_binding,
                          **({"protect_existing_vectors":True} if protect_existing_vectors else {}))
            LOG.info("materialize doc=%s stage=publish elapsed_seconds=%.3f",
                     str(doc_id)[:12],time.monotonic()-tick)
            return {"doc_id":str(doc_id),"status":"SUCCESS","chunks":len(rows)}
    except Exception as exc:
        # A broken document cannot poison other documents. A DB outage must
        # still surface: never claim durable error logging when it failed.
        record_failure(str(doc_id),profile,names,exc)
        LOG.exception("Document %s materialization failed (stored in failure_events)",doc_id)
        return {"doc_id":str(doc_id),"status":"FAILED","error":type(exc).__name__}


def run(profile, *, max_docs, workers):
    from extracted_source import iter_document_ids
    if type(workers) is not int or not 1 <= workers <= 32:
        raise ValueError("workers must be 1..32")
    if type(max_docs) is not int or max_docs < 1:
        raise ValueError("max_docs must be positive (bounded opt-in run)")
    names=verify_output(profile)
    counts={"SUCCESS":0,"SKIPPED":0,"FAILED":0,"BUSY":0,"chunks":0}
    pending={}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        def collect(done):
            for future in done:
                doc=pending.pop(future)
                try:
                    result=future.result()
                except Exception as exc:
                    # A failure to persist a failure event is a hard failure
                    # for the run; do not silently continue.
                    raise RuntimeError(
                        "Fatal materialization error for " + str(doc)
                    ) from exc
                counts[result["status"]]+=1
                counts["chunks"]+=result.get("chunks",0)
        for doc in iter_document_ids(profile,max_docs=max_docs):
            pending[pool.submit(run_one,doc,profile,names)]=doc
            if len(pending)>=workers*2:
                done,_=concurrent.futures.wait(
                    pending,return_when=concurrent.futures.FIRST_COMPLETED)
                collect(done)
        while pending:
            done,_=concurrent.futures.wait(
                pending,return_when=concurrent.futures.FIRST_COMPLETED)
            collect(done)
    return counts


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command",choices=("validate","init","run","preview","docx-preview","docx-run"))
    parser.add_argument("--profile",required=True)
    parser.add_argument("--apply",action="store_true",
                        help="Explicit DDL approval for a new output table")
    parser.add_argument("--max-docs",type=int,default=10)
    parser.add_argument("--doc-workers",type=int,default=2)
    parser.add_argument("--doc-id",help="Required for read-only document preview")
    parser.add_argument("--evidence-root")
    parser.add_argument("--capture-id")
    parser.add_argument("--docx-profile")
    parser.add_argument("--file-name")
    parser.add_argument("--allow-logical-locators",action="store_true")
    args=parser.parse_args(argv)

    from processing_profile import load_profile
    profile=load_profile(args.profile)
    names=identifiers(profile)
    if args.command=="validate":
        info={"valid":True,"source":names["source"],
              "output":names["table"],"profile_hash":profile["_fingerprint"],
              "embedding_input_fields":profile["embedding"].get("input_fields",["chunk_text"]),
              "note":"No database writes, OCR calls or Azure calls"}
    elif args.command=="init":
        info=init_output(profile,apply=args.apply)
    elif args.command in ("docx-preview","docx-run"):
        if not all((args.evidence_root,args.capture_id,args.docx_profile,args.doc_id,args.file_name)):
            parser.error("DOCX commands require evidence-root, capture-id, docx-profile, doc-id and file-name")
        from docx_evidence import _load_profile
        cfg=_load_profile(args.docx_profile)
        kw=dict(config=cfg,doc_id=args.doc_id,file_name=args.file_name)
        if args.command=="docx-preview":
            _,info=prepare_docx_document(args.evidence_root,args.capture_id,profile,**kw)
        else:
            if not args.apply or not args.allow_logical_locators:
                parser.error("docx-run requires --apply and --allow-logical-locators")
            info=run_docx(args.evidence_root,args.capture_id,profile,
                          allow_logical_locators=True,**kw)
    elif args.command=="preview":
        if not args.doc_id:
            parser.error("--doc-id required for preview")
        from extracted_source import load_extracted_document
        struct,source_hash=load_extracted_document(profile,args.doc_id)
        rows=prepare_document(struct,profile)
        summary=quality_summary(rows,profile["chunking"])
        info={"document_id":str(args.doc_id),"source_hash":source_hash,
              "prepared_chunks":len(rows),
              "first_chunk_input_characters":len(rows[0][7]),
              "first_chunk_metadata_fields":list(json.loads(rows[0][12])),
              "first_chunk_document_metadata_fields":list(json.loads(rows[0][12])),
              "first_chunk_structural_metadata_fields":list(json.loads(rows[0][13])),
              "quality":summary,
              "note":"Preview only; no document text or private data printed"}
        if summary["structural_errors"]:
            raise ValueError("Chunk preview structural integrity failed")
    else:
        info=run(profile,max_docs=args.max_docs,workers=args.doc_workers)
    print(json.dumps(info,indent=2))
    return 0 if not info.get("FAILED") else 1


if __name__=="__main__":
    raise SystemExit(main())
