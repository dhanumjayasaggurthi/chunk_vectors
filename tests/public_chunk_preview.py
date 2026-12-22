"""Read-only actual materializer output for a hash-pinned public PDF.

No DB writes, cloud calls, translation or embeddings. CSV legacy16 is an
explicit view of actual rows, not an insertion script, migration or ID contract.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

LEGACY_COLUMNS=("chunk_id","doc_id","file_name","file_path","chunk_index","chunk_total",
                "chunk_level","section_title","page_start","page_end","content_types","chunk_text",
                "chunk_vector","created_at","updated_at","embedding_processing_note")
NATIVE_COLUMNS=("chunk_id","doc_id","profile_hash","chunk_index","file_path","file_name",
                "native_text","chunk_text","page_start","page_end","section_title","headers",
                "document_metadata","chunk_metadata","content_types","metadata_evidence")


def source_processor(path,doc_id,name,profile):
    from pdf_processor import PDFProcessor
    from page_stage import settings
    cfg=settings(profile)
    if (cfg["ocr_enabled"] or cfg["chart_descriptions_enabled"] or cfg["table_summaries_enabled"]
            or cfg["visual_processing"]!="preserve_defer" or not cfg["capture_rich_text"]
            or not cfg["capture_table_structure"]):
        raise ValueError("Public preview requires native structured preserve-defer profile")
    return PDFProcessor(str(path),doc_id,name,strict=True,
        max_render_pixels=cfg["max_render_pixels"],
        capture_rich_text=cfg["capture_rich_text"],
        capture_table_structure=cfg["capture_table_structure"],
        table_cell_x_tolerance=cfg["table_cell_x_tolerance"],
        table_symbol_maps=cfg["table_symbol_maps"],
        table_ignore_white_fill_edges=cfg["table_ignore_white_fill_edges"],
        vector_outline_ocr=cfg["vector_outline_ocr"],
        numeric_ruled_tables=cfg["numeric_ruled_tables"],
        max_table_source_json_bytes=cfg["max_table_source_json_bytes"],
        preserve_uninterpreted_visuals=True,
        max_visual_regions_per_page=cfg["max_visual_regions_per_page"],
        empty_table_policy=cfg["empty_table_policy"],
        empty_table_boundary_word_evidence=cfg["empty_table_boundary_word_evidence"],
        capture_form_widgets=cfg["capture_form_widgets"],
        experimental_table_prepass=cfg["native_table_prepass"],
        recover_open_grid_body=cfg["native_open_grid_body"],
        capture_open_sided_evidence=cfg["native_open_sided_evidence"],
        open_sided_key_column=cfg["native_open_sided_key_column"])


def staged_replay(pages,struct,profile,source_sha):
    from page_stage import _page_row,extraction_fingerprint
    from test_open_sided_page_integration import reload_rows
    fingerprint=extraction_fingerprint(profile)
    rows=[_page_row(p,struct,source_sha,fingerprint) for p in pages]
    loaded,digest=reload_rows(rows,profile)
    if [p.page_number for p in loaded.pages]!=[p.page_number for p in pages]:
        raise AssertionError("Staged replay lost or reordered physical pages")
    for original,replayed in zip(pages,loaded.pages):
        # All persisted source cells, rich runs, text, geometry and order.
        before=[(e.reading_order,e.text,e.bbox,e.runs,e.source_table) for e in original.elements]
        after=[(e.reading_order,e.text,e.bbox,e.runs,e.source_table) for e in replayed.elements]
        if before!=after:
            raise AssertionError(f"Staged native element mismatch p{original.page_number}")
    return loaded,{"native_pages":len(rows),"extraction_fingerprint":fingerprint,
                   "reloaded_content_fingerprint":digest,"native_element_parity":True,
                   "database_cursor_mocked":True,"live_database_writes":False}


def project_rows(rows,profile):
    from reuse_materialize import native_publication_rows,quality_summary
    import tiktoken
    quality=quality_summary(rows,profile["chunking"])
    if quality["structural_errors"]:
        raise ValueError("Preview structural validation failed: "+str(quality["structural_errors"]))
    native=[]
    legacy=[]
    token_count=tiktoken.get_encoding(profile["chunking"]["tokenizer"])
    sizes=[]
    for row in native_publication_rows(rows):
        record=dict(zip(NATIVE_COLUMNS,row))
        for key in ("headers","document_metadata","chunk_metadata","content_types","metadata_evidence"):
            record[key]=json.loads(record[key])
        meta=record["chunk_metadata"]
        raw=meta.get("table_storage_mode")=="whole_v1" and meta.get("embedding_eligible") is False
        marker=profile["existing_chunks"]["exclude_note_value"] if raw else None
        record["chunk_vector"]=None
        record["embedding_processing_note"]=marker
        native.append(record)
        old={k:record.get(k) for k in LEGACY_COLUMNS}
        old.update(chunk_total=len(rows),chunk_level="section" if record["headers"] else "page",
                   created_at=None,updated_at=None)
        legacy.append(old)
        sizes.append(len(token_count.encode(record["chunk_text"],disallowed_special=())))
    by_id={r["chunk_id"]:r for r in native}
    for r in native:
        if r["content_types"]==["table_summary"]:
            source=by_id.get(r["chunk_metadata"]["source_chunk_id"])
            if source is None or source["chunk_index"]+1!=r["chunk_index"]:
                raise AssertionError("Preview summary adjacency/source ID mismatch")
    return native,legacy,quality,sizes


def audit_table_note_ownership(struct,native):
    """Independently resolve each published note to exactly one staged block."""
    import hashlib
    from table_note_evidence import NOTE_BLOCKS_HEADER
    by_key={}
    for page in struct.pages:
        for el in page.elements:
            if getattr(el.element_type,"value","")=="text":
                by_key.setdefault((page.page_number,el.reading_order),[]).append(el.text)
    owners={}
    tables=[]
    for record in native:
        meta=record["chunk_metadata"].get("table_note_association")
        text=record["chunk_text"]
        has_notes=NOTE_BLOCKS_HEADER in text.splitlines()
        if not meta and not has_notes:
            continue
        if not meta or not has_notes or record["content_types"]!=["table"]:
            raise AssertionError("Note publication descriptor missing or non-table owner")
        note_text=text.split("\n"+NOTE_BLOCKS_HEADER+"\n",1)[1]
        notes=[json.loads(line) for line in note_text.splitlines()]
        markers=set()
        keys=set()
        for note in notes:
            if note["kind"]!="table_note" or not note["source_blocks"]:
                raise AssertionError("Invalid source note record")
            if note["marker"] is not None:
                if note["marker"] in markers:
                    raise AssertionError("Duplicate note definition")
                markers.add(note["marker"])
            for block in note["source_blocks"]:
                key=(block["physical_page"],block["reading_order"])
                if (key in owners or by_key.get(key)!=[block["text"]]
                        or hashlib.sha256(block["text"].encode()).hexdigest()!=block["text_sha256"]):
                    raise AssertionError("Nonexclusive or mismatched source note ownership")
                owners[key]=record["chunk_index"]
                keys.add(key)
        pages=sorted({n for n,_ in keys})
        if (meta["status"]!="SOURCE_ASSOCIATION_VERIFIED"
                or pages!=meta["source_pages"] or len(keys)!=meta["source_block_count"]
                or len(markers)!=meta["definition_count"]
                or len(meta["reference_links"])!=meta["reference_token_count"]
                or {link["marker"] for link in meta["reference_links"]}!=markers
                or record["page_end"]!=max(record["chunk_metadata"]["table_page_end"],*pages)):
            raise AssertionError("Invalid note provenance or physical page range")
        tables.append({"chunk_index":record["chunk_index"],"table_id":record["chunk_metadata"]["table_id"],
                       "source_pages":pages,"definition_count":len(markers),
                       "reference_token_count":meta["reference_token_count"],"source_block_count":len(keys)})
    return owners,tables


def audit_strict_prose(struct,profile,native,note_owners=None):
    """Compare published unit text and ownership against retained native blocks.

    This verifies staged-to-chunk projection, not independently rendered PDF
    recall or semantic paragraph boundaries.
    """
    import hashlib
    from collections import defaultdict,Counter
    from semantic_chunking_v2 import _redundant_native_cells,grid_text_duplicate_evidence,layout_elements,repeated_page_furniture
    policy=profile["chunking"]
    furniture=repeated_page_furniture(struct,policy,set(note_owners or {}))
    actual_furniture={}
    for row in native:
        for item in row["chunk_metadata"].get("source_page_furniture",[]):
            key=(item["physical_page"],item["reading_order"])
            if key in actual_furniture or not row["page_start"]<=key[0]<=row["page_end"]:
                raise AssertionError("Duplicate or invalid furniture owner")
            actual_furniture[key]=item
    if actual_furniture!=furniture:
        raise AssertionError("Classified source furniture ownership mismatch")
    expected={}
    suppressed=[]
    moved=[]
    for page in struct.pages:
        if page.is_blank or page.error:
            continue
        elements=layout_elements(page,policy)
        redundant=_redundant_native_cells(page,elements,policy)
        proved,_=grid_text_duplicate_evidence(page,elements,policy)
        redundant.update(proved)
        for i,el in enumerate(elements):
            if getattr(el.element_type,"value","")!="text" or not el.text.strip():
                continue
            if (page.page_number,el.reading_order) in (note_owners or {}):
                moved.append({"locator":[page.page_number,el.reading_order,i],
                              "table_chunk_index":note_owners[(page.page_number,el.reading_order)]})
            elif (page.page_number,el.reading_order) in furniture:
                continue
            elif id(el) in redundant:
                suppressed.append([page.page_number,el.reading_order,i])
            else:
                expected[(page.page_number,el.reading_order,i)]=el.text
        if not elements and page.raw_text.strip():
            expected[(page.page_number,None,None)]=page.raw_text
    owners=defaultdict(list)
    seen=set()
    issues=[]
    joined_boundaries=0
    cross_page_joins=0
    for record in native:
        if record["content_types"]!=["text"]:
            continue
        sources=record["chunk_metadata"].get("prose_source_units",[])
        text=record["chunk_text"]
        if policy.get("paragraph_layout"):
            parts=[]
            cursor=0
            previous=None
            for source in sources:
                start,end=source["char_start"],source["char_end"]
                paragraph=source["paragraph_index"]
                separator="" if previous is None else " " if paragraph==previous["paragraph_index"] else "\n\n"
                if (start!=cursor+len(separator) or text[cursor:start]!=separator
                        or not start<end<=len(text) or
                        (previous is None and paragraph!=0) or
                        (previous is not None and paragraph not in (previous["paragraph_index"],previous["paragraph_index"]+1))):
                    issues.append({"chunk_index":record["chunk_index"],"error":"invalid_source_slice"})
                if previous is not None and paragraph==previous["paragraph_index"]:
                    joined_boundaries+=1
                    cross_page_joins+=source["physical_page"]!=previous["physical_page"]
                parts.append(text[start:end])
                cursor=end
                previous=source
            if cursor!=len(text) or (previous and previous["paragraph_index"]+1!=record["chunk_metadata"].get("prose_paragraph_count")):
                issues.append({"chunk_index":record["chunk_index"],"error":"source_slice_coverage"})
        else:
            parts=text.split("\n\n")
        if len(parts)!=len(sources):
            issues.append({"chunk_index":record["chunk_index"],"error":"unit_count"})
            continue
        for part,source in zip(parts,sources):
            key=tuple(source[k] for k in ("physical_page","reading_order","element_index"))
            n=source["unit_index"]
            if (key,n) in seen or hashlib.sha256(part.encode()).hexdigest()!=source["text_sha256"]:
                issues.append({"chunk_index":record["chunk_index"],"error":"duplicate_or_hash"})
            seen.add((key,n))
            original=list(part)
            substitutions=source.get("symbol_mappings",[])
            seen_offsets=set()
            for change in substitutions:
                offset=change["offset"]
                if offset in seen_offsets or not 0<=offset<len(original) or original[offset]!=change["replacement"]:
                    issues.append({"chunk_index":record["chunk_index"],"error":"invalid_symbol_mapping"})
                    continue
                seen_offsets.add(offset)
                original[offset]=change["source"]
            restored="".join(original)
            if substitutions and hashlib.sha256(restored.encode()).hexdigest()!=source.get("source_text_sha256"):
                issues.append({"chunk_index":record["chunk_index"],"error":"symbol_source_hash"})
            owners[key].append((n,restored,record["chunk_index"]))
    def canonical(value):
        return " ".join(value.split())
    for key in set(expected)|set(owners):
        actual=" ".join(part for _,part,_ in sorted(owners.get(key,[])))
        if key not in expected or canonical(expected[key])!=canonical(actual):
            issues.append({"locator":key,"error":"source_text_mismatch"})
    repeated=Counter(r["chunk_text"] for r in native if r["content_types"]==["text"])
    return {"expected_native_blocks":len(expected),"owned_native_blocks":len(owners),
            "source_unit_count":len(seen),"suppressed_duplicate_block_locators":suppressed,
            "note_owned_native_blocks":len(moved),"note_owned_block_locators":moved,
            "furniture_owned_native_blocks":len(furniture),"source_furniture":list(furniture.values()),
            "joined_source_boundaries":joined_boundaries,"cross_page_paragraph_joins":cross_page_joins,
            "exact_repeat_groups":sum(n>1 for n in repeated.values()),
            "default_section_rows":sum(r["section_title"]==policy["default_section_title"] for r in native),
            "issues":issues,"retained_native_text_ownership_verified":not issues,
            "independent_pdf_recall_verified":False,
            "source_blocks":[{"locator":key,"text":value,
                              "owners":[{"unit_index":n,"chunk_index":idx,"text":part}
                                        for n,part,idx in sorted(owners.get(key,[]))]}
                             for key,value in expected.items()]}


def audit_json_table_rows(struct,native):
    """Check every encoded row against the normalized source grid and locator."""
    from table_continuity import iter_logical_table_rows
    from table_note_evidence import NOTE_BLOCKS_HEADER
    groups={}
    for page in struct.pages:
        for el in page.elements:
            info=getattr(el,"table_continuity",None)
            if info and getattr(el,"source_table",None):
                groups.setdefault(info["table_id"],[]).append(el)
    checked=0
    for record in native:
        meta=record["chunk_metadata"]
        if meta.get("table_header_projection")!="json_rows_v1":
            continue
        grid_text=record["chunk_text"].split("\n"+NOTE_BLOCKS_HEADER+"\n",1)[0]
        decoded=[json.loads(line) for line in grid_text.splitlines()
                 if line.startswith("{")]
        expected=[{"physical_page":page,"source_row_index":i,"cells":row}
                  for page,i,row in iter_logical_table_rows(groups[meta["table_id"]],normalized=True)]
        if (not decoded or decoded[0]!={"projection":"json_rows_v1","column_count":meta["table_columns"]}
                or decoded[1:]!=expected):
            raise AssertionError("JSON raw table cell or row provenance mismatch")
        checked+=len(expected)
    return checked


def write_preview(struct,profile,output_dir,source_pages,scope,source_sha,*,focus_pages=()):
    from reuse_materialize import prepare_document
    from collections import Counter
    rows=prepare_document(struct,profile)
    native,legacy,quality,sizes=project_rows(rows,profile)
    output_dir.mkdir(parents=True,exist_ok=True)
    def dump(name,obj):
        (output_dir/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False)+"\n",
                                     encoding="utf-8")
    dump("native_chunk_rows.json",native)
    dump("legacy16_preview.json",legacy)
    with (output_dir/"legacy16_preview.csv").open("w",encoding="utf-8",newline="") as stream:
        writer=csv.DictWriter(stream,fieldnames=LEGACY_COLUMNS)
        writer.writeheader()
        for row in legacy:
            writer.writerow({**row,"content_types":json.dumps(row["content_types"],ensure_ascii=False)})
    grids=[]
    unresolved=Counter()
    outline_pages=[]
    duplicate_evidence=[]
    from semantic_chunking_v2 import grid_text_duplicate_evidence
    for page in struct.pages:
        _,evidence=grid_text_duplicate_evidence(page,page.elements,profile["chunking"])
        duplicate_evidence.extend(evidence)
        for element in page.elements:
            if element.source_table:
                grids.append({"physical_page":page.page_number,"reading_order":element.reading_order,
                              "source_table":element.source_table,
                              "table_continuity":getattr(element,"table_continuity",None)})
            if getattr(element,"visual_asset",None):
                unresolved["visual_assets"]+=1
            if getattr(element,"unresolved_region",None):
                unresolved["unresolved_regions"]+=1
                if element.unresolved_region.get("detector")=="vector_outline_density_v1":
                    outline_pages.append(page.page_number)
    dump("source_table_grids.json",grids)
    dump("table_duplicate_evidence.json",duplicate_evidence)
    if profile["chunking"].get("prose_policy")=="strict_section_v1":
        dump("chunk_token_inventory.json", [
            {"chunk_index":r["chunk_index"],"page_start":r["page_start"],"page_end":r["page_end"],
             "content_types":r["content_types"],"section_title":r["section_title"],
             "tokens":sizes[r["chunk_index"]],"below_soft_minimum":sizes[r["chunk_index"]]<profile["chunking"]["min_tokens"],
             "source_units":r["chunk_metadata"].get("prose_source_units",[])}
            for r in native])
    prose_audit=None
    json_rows_checked=None
    note_owners,note_tables=audit_table_note_ownership(struct,native)
    if profile["chunking"].get("table_note_publication"):
        from semantic_chunking_v2 import verified_printed_toc
        from table_continuity import link_tables
        from table_note_evidence import note_publications
        policy=profile["chunking"]
        cfg=policy["table_note_publication"]
        starts={}
        if cfg.get("stop_at_verified_section"):
            toc=struct.toc or (verified_printed_toc(struct,policy["printed_toc"],policy.get("paragraph_layout"))
                if policy.get("printed_toc") else [])
            for entry in toc:
                starts.setdefault(entry.page_number,[]).append(entry.title)
        diagnostics=[]
        note_publications(struct,link_tables(struct,policy),cfg,verified_section_starts=starts,diagnostics=diagnostics)
        dump("table_note_diagnostics.json",diagnostics)
    if profile["chunking"].get("prose_policy")=="strict_section_v1":
        prose_audit=audit_strict_prose(struct,profile,native,note_owners)
        dump("prose_source_audit.json",prose_audit)
        prose_audit={k:v for k,v in prose_audit.items() if k not in ("source_blocks","suppressed_duplicate_block_locators","note_owned_block_locators","source_furniture")}
        if prose_audit["issues"]:
            raise AssertionError("Strict retained native prose ownership mismatch")
    if profile["chunking"].get("table_grid_projection")=="json_rows_v1":
        json_rows_checked=audit_json_table_rows(struct,native)
    def slim(r):
        meta=r["chunk_metadata"]
        return {"chunk_index":r["chunk_index"],"chunk_id":r["chunk_id"],
                "page_start":r["page_start"],"page_end":r["page_end"],
                "content_types":r["content_types"],"section_title":r["section_title"],
                "tokens":sizes[r["chunk_index"]],
                "embedding_processing_note":r["embedding_processing_note"],
                "source_chunk_id":meta.get("source_chunk_id"),
                "table_source_pages":meta.get("table_source_pages"),
                "table_columns":meta.get("table_columns"),
                "table_logical_rows":meta.get("table_logical_rows"),
                "chunk_text_excerpt":r["chunk_text"][:180]}
    # Bounded console preview; all actual rows/text are in artifacts.
    focus=set(focus_pages)
    matching=[r for r in native if focus.intersection(range(r["page_start"],r["page_end"]+1))]
    if not matching:
        matching=native[:8]
    sample=matching[:18]
    selected_table=next((r for r in matching if r["content_types"]==["table"]
                        and r["chunk_metadata"].get("table_storage_mode")=="whole_v1"),None)
    table_sample=None
    if selected_table:
        m=selected_table["chunk_metadata"]
        next_row=native[selected_table["chunk_index"]+1]
        lines=selected_table["chunk_text"].splitlines()
        table_sample={"raw_chunk":slim(selected_table),"summary_chunk":slim(next_row),
                      "first_markdown_lines":lines[:12],
                      "summary_source_link_matches":next_row["chunk_metadata"]["source_chunk_id"]==selected_table["chunk_id"],
                      "markdown_lines":sum(line.startswith("| ") for line in lines)}
    report={"status":"PREVIEW_GENERATED","scope":scope,"source_sha256":source_sha,
            "physical_pages_processed":source_pages,"chunk_count":len(native),
            "profile_hash":profile["_fingerprint"],"doc_id":struct.doc_id,
            "file_name":struct.file_name,"file_path":struct.file_path,
            "content_type_counts":dict(Counter("+".join(r["content_types"]) for r in native)),
            "source_grid_count":len(grids),"quality":quality,"unresolved_native_evidence":dict(unresolved),
            "vector_outline_ocr_pages":outline_pages,
            "table_duplicate_evidence":duplicate_evidence if len(grids)<=20 else {
                "status_counts":dict(Counter(d["status"] for d in duplicate_evidence)),
                "focus_pages":[d for d in duplicate_evidence if d["physical_page"] in focus]},
            "row_sample":list(map(slim,sample)),"table_sample":table_sample,
            "prose_ownership_audit":prose_audit,"json_table_rows_checked":json_rows_checked,
            "legacy16_is_read_only_projection":True,"production_chunk_ids_verified":False,
            "vectors_generated":False,"timestamps_assigned":False,"database_writes":False,
            "note_association_published":bool(note_tables),"table_note_ownership":note_tables,
            "full_source_fidelity_verified":False}
    dump("preview_manifest.json",report)
    return report


def diagnose_failed_page(path,number,output_dir):
    """Public-only detector diagnostic; never converts extraction failure to pass."""
    import fitz
    import pdfplumber
    from config import TABLE_SETTINGS
    report={"physical_page":number,"source_candidates":[]}
    with fitz.open(path) as pdf,pdfplumber.open(path) as plumber:
        native=pdf[number-1]
        page=plumber.pages[number-1]
        try:
            report.update(rotation=native.rotation,page_bbox=list(native.rect))
            for index,grid in enumerate(page.find_tables(TABLE_SETTINGS)[:32]):
                cropped=page.crop(grid.bbox)
                words=cropped.extract_words()
                cells=grid.extract()
                report["source_candidates"].append({
                    "index":index,"bbox":list(grid.bbox),"cell_rows":cells[:20],
                    "cell_bboxes":[list(c) for c in grid.cells[:40]],
                    "nonempty_cells":sum(bool(str(v or "").strip()) for r in cells for v in r),
                    "word_count":len(words),"word_sample":words[:40],
                    "native_text_in_candidate":native.get_textbox(fitz.Rect(*grid.bbox))[:1200]})
            native.get_pixmap(matrix=fitz.Matrix(1.5,1.5),alpha=False).save(str(output_dir/"failed_public_page.png"))
            (output_dir/"failed_public_page.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",
                                                              encoding="utf-8")
        finally:
            page.close()
    return report


def independent_native_glyph_audit(path,output_dir):
    """Compare full original native glyph inventory with published source ownership.

    A character multiset per physical page is not a reading-order, rendered
    semantic, image or OCR recall proof. Independent original PDF read makes
    missing/extra native characters observable rather than trusting staging.
    """
    from collections import Counter,defaultdict
    import fitz
    root=Path(output_dir)
    def load(name):
        return json.loads((root/name).read_text(encoding="utf-8"))
    audit=load("prose_source_audit.json")
    grids=load("source_table_grids.json")
    duplicate=load("table_duplicate_evidence.json")
    rows=load("native_chunk_rows.json")
    observed=defaultdict(list)
    for block in audit["source_blocks"]:
        # Read actual projections, not just the expected source string.
        observed[block["locator"][0]].extend(owner["text"] for owner in block["owners"])
    for block in audit["source_furniture"]:
        observed[block["physical_page"]].append(block["text"])
    from table_note_evidence import NOTE_BLOCKS_HEADER
    for row in rows:
        if row["chunk_metadata"].get("table_note_association"):
            for line in row["chunk_text"].split(NOTE_BLOCKS_HEADER,1)[1].strip().splitlines():
                note=json.loads(line)
                for block in note["source_blocks"]:
                    observed[block["physical_page"]].append(block["text"])
    # The separate grid projection oracle checks the raw rows against these
    # exact original retained cells; use pre-symbol-normalization source values.
    parity={x["grid_sha256"] for x in duplicate if x["status"]=="GRID_GLYPH_PARITY"}
    for item in grids:
        grid=item["source_table"]
        if grid["sha256"] not in parity:
            continue
        observed[item["physical_page"]].extend(cell for row in grid["source_cells"] for cell in row if cell)
    def glyphs(value):
        # Align only the pre-existing text cleanup contract.
        return Counter(c for c in value if not c.isspace() and c not in ("\u00ad","¶"))
    pages=[]
    with fitz.open(path) as pdf:
        for n,page in enumerate(pdf,1):
            source=glyphs(page.get_text())
            actual=glyphs("".join(observed[n]))
            missing=source-actual
            extra=actual-source
            pages.append({"physical_page":n,"source_nonspace_glyphs":sum(source.values()),
                "projected_nonspace_glyphs":sum(actual.values()),"missing_glyphs":sum(missing.values()),
                "extra_glyphs":sum(extra.values()),"missing_characters":dict(missing),
                "extra_characters":dict(extra)})
    summary={"physical_pages":len(pages),"exact_pages":sum(not p["missing_glyphs"] and not p["extra_glyphs"] for p in pages),
        "source_nonspace_glyphs":sum(p["source_nonspace_glyphs"] for p in pages),
        "missing_glyphs":sum(p["missing_glyphs"] for p in pages),"extra_glyphs":sum(p["extra_glyphs"] for p in pages),
        "non_parity_grids":len(grids)-len(parity),"reading_order_verified":False,"visual_ocr_recall_verified":False}
    (root/"independent_native_glyph_audit.json").write_text(json.dumps({"summary":summary,"pages":pages},
        ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return summary


def full_preview(path,spec,profile,output_dir):
    from table_extractor import inject_table_text_into_elements
    from pdf_processor import DocumentStructure
    from page_stage import settings
    from public_table_retrieval_audit import digest
    source_sha=digest(path)
    if source_sha!=spec["source_sha256"]:
        raise ValueError("Pinned source SHA-256 mismatch")
    cfg=settings(profile)
    name=Path(urlsplit(spec["url"]).path).name
    proc=source_processor(path,source_sha,name,profile)
    pages=[]
    toc=[]
    count=None
    for batch in proc.iter_page_batches(batch_pages=cfg["page_batch_size"],
                                       max_window_raster_bytes=cfg["max_window_raster_bytes"]):
        count=batch.page_count
        toc=batch.toc
        for page in batch.pages:
            if page.error:
                diagnose_failed_page(path,page.page_number,output_dir)
                raise ValueError(f"Native full preview failed on physical page {page.page_number}: {page.error}")
            if getattr(page,"staged_table_results",None):
                inject_table_text_into_elements(page.elements,page.staged_table_results,strict=True)
            pages.append(page)
    if count!=spec["expected_pages"] or [p.page_number for p in pages]!=list(range(1,count+1)):
        raise ValueError("Full preview physical page inventory mismatch")
    struct=DocumentStructure(spec["url"],name,source_sha,count,pages=pages,toc=toc,has_toc=bool(toc))
    loaded,replay=staged_replay(pages,struct,profile,source_sha)
    report=write_preview(loaded,profile,output_dir,len(pages),"full_document_native_preview",source_sha,
                         focus_pages=spec["selected_pages"])
    report["staged_replay"]=replay
    if profile["extraction"].get("vector_outline_ocr") and "strict_vector_outline_ocr_pages" in spec:
        expected=spec["strict_vector_outline_ocr_pages"]
        if report["vector_outline_ocr_pages"]!=expected:
            report["status"]="QUALIFICATION_FAILED"
            report["error"]="Rendered vector-outline pending OCR oracle mismatch"
    if profile["extraction"].get("table_ignore_white_fill_edges"):
        actual={e.source_table["sha256"] for page in loaded.pages for e in page.elements if e.source_table}
        expected=set(spec.get("strict_visible_ruled_grid_sha256s",[]))
        numeric_expected=set(spec.get("strict_numeric_ruled_grid_sha256s",[])) if profile["extraction"].get("numeric_ruled_tables") else set()
        if numeric_expected:
            numeric_actual={e.source_table["sha256"] for page in loaded.pages for e in page.elements
                            if e.source_table and e.source_table.get("numeric_rule_recovery")}
            report["numeric_ruled_grid_oracle"]={"expected":len(numeric_expected),"preserved":len(numeric_expected&numeric_actual),
                "unexpected":len(numeric_actual-numeric_expected)}
            if numeric_actual!=numeric_expected:
                report["status"]="QUALIFICATION_FAILED"
                report["error"]="Rendered numeric ruled table oracle mismatch"
            expected.update(numeric_expected)
        rejected=set(spec.get("strict_rejected_white_fill_grid_sha256s",[]))
        if expected:
            independent=independent_native_glyph_audit(path,output_dir)
            report["independent_native_glyph_audit"]=independent
            if (independent["missing_glyphs"] or independent["extra_glyphs"]
                    or independent["non_parity_grids"] or independent["physical_pages"]!=spec["expected_pages"]):
                report["status"]="QUALIFICATION_FAILED"
                report["error"]="Independent original native glyph inventory mismatch"
            report["visible_ruled_grid_oracle"]={"expected":len(expected),"preserved":len(expected&actual),
                "false_grid_count":len(rejected&actual),"unexpected_grid_count":len(actual-expected)}
            if actual!=expected or rejected&actual:
                report["status"]="QUALIFICATION_FAILED"
                report["error"]="Rendered visible ruled-grid oracle mismatch"
    if profile["chunking"].get("prose_policy")=="strict_section_v1":
        rows=json.loads((output_dir/"native_chunk_rows.json").read_text(encoding="utf-8"))
        checks=[]
        for expected in spec.get("strict_heading_oracles",[]):
            page,title=expected["physical_page"],expected["title"]
            matching=[r["chunk_index"] for r in rows if r["page_start"]<=page<=r["page_end"]
                      and " ".join(r["section_title"].split()).casefold()==" ".join(title.split()).casefold()]
            checks.append({"physical_page":page,"title":title,"matching_chunk_indexes":matching})
        report["strict_heading_oracle_checks"]=checks
        if any(not c["matching_chunk_indexes"] for c in checks):
            report["status"]="QUALIFICATION_FAILED"
            report["error"]="Verified source section title missing"
        if "paragraph_layout" in profile["chunking"]:
            join_checks=[]
            for expected in spec.get("strict_paragraph_join_oracles",[]):
                matched=[r["chunk_index"] for r in rows if r["content_types"]==["text"]
                         and r["page_start"]<=expected["left_page"]<expected["right_page"]<=r["page_end"]
                         and expected["joined_text"] in r["chunk_text"]
                         and r["chunk_metadata"].get("cross_page_paragraph_joined")]
                join_checks.append({"expected":expected,"matching_chunk_indexes":matched})
            report["strict_paragraph_join_oracle_checks"]=join_checks
            if any(not c["matching_chunk_indexes"] for c in join_checks):
                report["status"]="QUALIFICATION_FAILED"
                report["error"]="Verified cross-page paragraph missing"
        if profile["chunking"].get("paragraph_layout",{}).get("wrapped_title_field_pattern"):
            title_checks=[]
            for expected in spec.get("strict_wrapped_title_oracles",[]):
                matched=[r["chunk_index"] for r in rows if r["content_types"]==["text"]
                         and r["page_start"]<=expected["physical_page"]<=r["page_end"]
                         and expected["joined_text"] in r["chunk_text"]]
                title_checks.append({"physical_page":expected["physical_page"],"matching_chunk_indexes":matched})
            report["strict_wrapped_title_oracle_checks"]=title_checks
            if any(len(check["matching_chunk_indexes"])!=1 for check in title_checks):
                report["status"]="QUALIFICATION_FAILED"
                report["error"]="Verified labeled title continuation missing"
        if "table_note_publication" in profile["chunking"]:
            note_checks=[]
            for expected in spec.get("strict_note_oracles",[]):
                matched=[r for r in rows if r["content_types"]==["table"]
                         and r["chunk_metadata"].get("table_source_pages")==expected["grid_pages"]]
                meta=matched[0]["chunk_metadata"].get("table_note_association",{}) if len(matched)==1 else {}
                ok=(meta.get("source_pages")==expected["note_pages"]
                    and meta.get("definition_count")==expected["definition_count"]
                    and meta.get("reference_token_count")==expected["reference_token_count"])
                note_checks.append({"expected":expected,"passed":ok})
            if profile["chunking"]["table_note_publication"].get("inline_numeric_note_max_gap_pt"):
                for expected in spec.get("strict_inline_note_oracles",[]):
                    matched=[r for r in rows if r["content_types"]==["table"] and any(
                        link["reference"]["grid_sha256"]==expected["grid_sha256"]
                        for link in r["chunk_metadata"].get("table_note_association",{}).get("reference_links",[]))]
                    meta=matched[0]["chunk_metadata"].get("table_note_association",{}) if len(matched)==1 else {}
                    ok=(meta.get("source_pages")==[expected["physical_page"]]
                        and meta.get("definition_count")==1 and meta.get("reference_token_count")==1
                        and meta.get("source_block_count")==1
                        and meta["reference_links"][0]["reference"]["row"]==expected["row"]
                        and meta["reference_links"][0]["reference"]["column"]==expected["column"])
                    note_checks.append({"expected":expected,"passed":ok})
            report["strict_note_oracle_checks"]=note_checks
            if any(not check["passed"] for check in note_checks):
                report["status"]="QUALIFICATION_FAILED"
                report["error"]="Verified source note publication missing"
    (output_dir/"preview_manifest.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    return report


def main():
    from public_table_retrieval_audit import acquire
    from processing_profile import load_profile
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest",default="tests/public_table_retrieval_sources.json")
    parser.add_argument("--case",required=True)
    parser.add_argument("--profile",help="Explicit qualification profile; defaults to manifest profile")
    parser.add_argument("--local-pdf",type=Path)
    parser.add_argument("--output-dir",type=Path,required=True)
    args=parser.parse_args()
    settings=json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    spec=next(s for s in settings["cases"] if s["name"]==args.case)
    if not spec.get("source_sha256"):
        raise ValueError("Full preview requires pinned public original")
    args.output_dir.mkdir(parents=True,exist_ok=True)
    report={"status":"FAILED","scope":"full_document_native_preview","source_sha256":spec["source_sha256"]}
    start=time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="public-preview-") as tmp:
            path=args.local_pdf or Path(tmp)/"original.pdf"
            if args.local_pdf is None:
                acquire(spec["url"],path,settings)
            report=full_preview(path,spec,load_profile(args.profile or settings["profile"]),args.output_dir)
        return 0 if report.get("status")=="PREVIEW_GENERATED" else 1
    except Exception as exc:
        report["error"]=type(exc).__name__+": "+str(exc)
        diagnostic=args.output_dir/"failed_public_page.json"
        if diagnostic.exists():
            report["failed_page_diagnostic"]=json.loads(diagnostic.read_text(encoding="utf-8"))
        return 1
    finally:
        report["elapsed_seconds"]=round(time.monotonic()-start,3)
        (args.output_dir/"preview_manifest.json").write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print(json.dumps({"full_preview":report},ensure_ascii=False),flush=True)


if __name__=="__main__":
    raise SystemExit(main())
