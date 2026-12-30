"""Validated, optional per-run processing profiles. No third-party configuration dependency."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

_ALLOWED_METHODS = {"label", "regex", "constant"}
# Internal semantic algorithm revision, not a tunable operational setting.
# Bump whenever chunk boundaries/IDs/continuity or materialized semantics change.
_SEMANTIC_V2_IMPLEMENTATION_VERSION = 5
_DEFAULTS = {
    "version": 1,
    "chunking": {
        "strategy": "legacy", "min_tokens": 200, "max_tokens": 800,
        "overlap_tokens": 100, "small_section_policy": "merge_forward",
        "preserve_headers": True,
    },
    "metadata": {"document": {}, "chunk": {}, "inherit_document_fields": True},
    "embedding": {"enabled": True, "reuse_existing": True, "batch_size": 16},
    "output": {},
    "existing_chunks": {},
    "extracted_content": {},
}


def load_profile(path: str | None, overrides: list[str] | None = None) -> dict | None:
    """Return None when unused, preserving the production legacy behavior."""
    if path is None and not overrides:
        return None
    data = {}
    if path:
        p = Path(path)
        if p.stat().st_size > 128 * 1024:
            raise ValueError("Profile exceeds 128 KiB")
        content = p.read_text(encoding="utf-8")
        if p.suffix.lower() in (".yml", ".yaml"):
            try:
                import yaml
            except ImportError as exc:
                raise ValueError("Install PyYAML to use YAML intake profiles") from exc
            class UniqueLoader(yaml.SafeLoader):
                pass
            def unique_mapping(loader, node):
                loader.flatten_mapping(node)
                result = {}
                for k, v in node.value:
                    key = loader.construct_object(k, deep=True)
                    if not isinstance(key, str) or key in result:
                        raise ValueError("Invalid or duplicate YAML mapping key")
                    result[key] = loader.construct_object(v, deep=True)
                return result
            UniqueLoader.add_constructor(
                yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)
            data = yaml.load(content, Loader=UniqueLoader)
        else:
            data = json.loads(content)
        if not isinstance(data, dict):
            raise ValueError("Profile root must be an object")
    result = copy.deepcopy(_DEFAULTS)
    for key, value in data.items():
        if key not in result and key not in {"name", "extraction", "deferred_ocr"}:
            raise ValueError("Unknown profile setting: " + key)
        if isinstance(result.get(key), dict):
            if not isinstance(value, dict):
                raise ValueError(key + " must be an object")
            result[key].update(value)
        else:
            result[key] = value
    for item in overrides or []:
        key, separator, value = item.partition("=")
        if not separator or key not in {
            "chunking.strategy", "chunking.min_tokens", "chunking.max_tokens",
            "chunking.overlap_tokens", "chunking.boundary_mode",
            "chunking.table_continuation", "chunking.table_row_mode",
            "chunking.table_caption_pattern", "chunking.table_continued_pattern",
            "chunking.table_max_header_rows", "chunking.table_text_dedup_mode", "chunking.table_text_dedup_tolerance_pt",
            "chunking.max_table_pages", "chunking.table_edge_fraction",
            "chunking.table_x_tolerance", "chunking.merge_cross_page_paragraphs",
            "chunking.page_join_edge_fraction",
            "chunking.small_chunk_max_pages", "chunking.small_chunk_max_tables",
            "chunking.ocr_context_mode", "chunking.ocr_native_reconciliation", "chunking.table_storage_mode",
            "chunking.strict_prose_grouping", "chunking.docx_table_mode",
            "chunking.whole_table_max_bytes", "existing_chunks.exclude_note_value",
            "embedding.enabled", "embedding.batch_size",
            "embedding.dimensions", "embedding.deployment", "embedding.model",
            "existing_chunks.schema", "existing_chunks.table",
            "existing_chunks.id_column", "existing_chunks.text_column",
            "existing_chunks.vector_column", "existing_chunks.note_column",
            "embedding.progress_every_batches",
            "embedding.batch_tokens", "embedding.rpm", "embedding.tpm",
            "embedding.max_attempts", "embedding.timeout_seconds",
            "embedding.lease_seconds", "embedding.enqueue_page_size",
            "extraction.schema", "extraction.table", "extraction.retained_evidence",
            "extraction.native_table_prepass", "extraction.native_open_grid_body",
            "extraction.native_open_sided_evidence", "extraction.native_open_sided_key_column", "extracted_content.source_hash_column",
            "extraction.capture_form_widgets", "extraction.table_cell_x_tolerance", "extraction.table_symbol_maps", "extraction.table_ignore_white_fill_edges", "extraction.vector_outline_ocr", "extraction.numeric_ruled_tables",
            "output.schema", "output.table", "output.text_contract", "embedding.dimensions",
            "deferred_ocr.render_dpi", "deferred_ocr.retained_evidence",
            "extracted_content.schema", "extracted_content.table",
            "extracted_content.doc_id_column", "extracted_content.text_column",
            "extracted_content.page_column", "extracted_content.position_column",
            "extracted_content.file_path_column", "extracted_content.file_name_column",
            "extracted_content.element_json_column",
        }:
            raise ValueError("Invalid --set override: " + item)
        section, field = key.split(".", 1)
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = value
        result.setdefault(section,{})[field] = parsed
    validate_profile(result)
    # Keep legacy profiles byte-for-byte fingerprint compatible. Semantic-v2
    # output must change identity when implementation semantics change, even
    # if the user did not modify the YAML, so stale chunks never SKIP.
    identity = (
        {"profile": result, "semantic_v2_implementation_version":
         _SEMANTIC_V2_IMPLEMENTATION_VERSION}
        if result["chunking"].get("boundary_mode")=="semantic_v2"
        else result
    )
    if result["chunking"].get("prose_policy")=="strict_section_v1":
        # Version opt-in strict semantics without changing existing
        # semantic-v2 or legacy fingerprints.
        identity["strict_prose_implementation_version"]=2
        if "paragraph_layout" in result["chunking"]:
            identity["paragraph_layout_implementation_version"]=3
    canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    result["_fingerprint"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return result


def validate_profile(profile: dict) -> None:
    if type(profile.get("version")) is not int or profile["version"] != 1:
        raise ValueError("Only version 1 profiles are supported")
    allowed_nested = {
        "chunking": {"strategy", "min_tokens", "max_tokens", "overlap_tokens",
                     "small_section_policy", "preserve_headers", "tokenizer",
                     "boundary_mode", "table_continuation", "table_row_mode",
                     "max_table_pages", "table_edge_fraction", "table_x_tolerance",
                     "table_summary_mode", "physical_table_body_mode", "merge_cross_page_paragraphs", "page_join_edge_fraction",
                     "small_chunk_max_pages", "small_chunk_max_tables", "ocr_context_mode", "ocr_native_reconciliation",
                     "table_storage_mode", "whole_table_max_bytes", "table_caption_pattern",
                     "table_continued_pattern", "table_max_header_rows", "table_text_dedup_mode", "table_text_dedup_tolerance_pt",
                     "prose_policy", "strict_prose_grouping", "docx_table_mode", "default_section_title", "printed_toc", "table_grid_projection", "table_note_publication", "paragraph_layout", "open_sided_projection"},
        "embedding": {"enabled", "reuse_existing", "batch_size",
                      "dimensions", "deployment", "model", "progress_every_batches",
                      "batch_tokens", "rpm", "tpm", "max_attempts",
                      "timeout_seconds", "lease_seconds", "enqueue_page_size",
                      "input_fields", "input_max_tokens"},
        "metadata": {"document", "chunk", "inherit_document_fields"},
        "existing_chunks": {"schema", "table", "id_column", "text_column",
                            "vector_column", "note_column", "exclude_note_value"},
        "extracted_content": {"schema", "table", "doc_id_column", "text_column",
                              "page_column", "position_column", "file_path_column",
                              "file_name_column", "element_json_column", "width_column",
                              "height_column", "rotation_column", "section_column",
                              "page_end_column", "source_columns", "source_hash_column"},
        "output": {"schema", "table", "text_contract"},
    }
    if "deferred_ocr" in profile:
        from deferred_ocr import _DEFAULTS as _DEFERRED_OCR_OPTIONS
        allowed_nested["deferred_ocr"] = set(_DEFERRED_OCR_OPTIONS)
    if "extraction" in profile:
        allowed_nested["extraction"] = {
            "enabled", "schema", "table",
            "page_batch_size", "ocr_batch_images", "ocr_workers",
            "ocr_requests_rpm", "ocr_images_ipm",
            "ocr_max_batch_bytes", "ocr_max_retries", "ocr_timeout_seconds",
            "ocr_bbox_detail", "ocr_confidence_min",
            "chart_descriptions_enabled", "table_summaries_enabled",
            "max_quota_wait_seconds", "ocr_enabled",
            "max_window_raster_bytes", "max_render_pixels",
            "chart_workers", "capture_rich_text", "capture_form_widgets",
            "publish_unreviewed_vector_regions", "approved_image_manifest",
            "capture_table_structure", "max_table_source_json_bytes", "table_cell_x_tolerance", "table_symbol_maps", "table_ignore_white_fill_edges", "vector_outline_ocr", "numeric_ruled_tables",
            "visual_processing", "max_visual_regions_per_page",
            "worker_backend", "worker_recycle_documents", "profile_stage_timings",
            "empty_table_policy", "empty_table_boundary_word_evidence", "retained_evidence", "native_table_prepass", "native_open_grid_body",
            "native_open_sided_evidence", "native_open_sided_key_column",
        }
    for section, allowed in allowed_nested.items():
        unexpected = set(profile[section]) - allowed
        if unexpected:
            raise ValueError("Unknown " + section + " options: " + ", ".join(sorted(unexpected)))
    chunking = profile["chunking"]
    if chunking.get("tokenizer", "cl100k_base") not in {"cl100k_base", "o200k_base"}:
        raise ValueError("Unsupported tokenizer")
    if chunking.get("strategy") not in {"legacy", "toc_then_semantic"}:
        raise ValueError("chunking.strategy must be legacy or toc_then_semantic")
    for name in ("min_tokens", "max_tokens", "overlap_tokens"):
        if type(chunking.get(name)) is not int or chunking[name] < 0:
            raise ValueError("Invalid chunking." + name)
    minimum, maximum, overlap = (chunking[k] for k in
                                 ("min_tokens", "max_tokens", "overlap_tokens"))
    if not 16 <= maximum <= 6000 or minimum > maximum or overlap >= maximum // 2:
        raise ValueError("Invalid chunk size or overlap limits")
    mode=chunking.get("boundary_mode","v1")
    if mode not in {"v1","semantic_v2"}:
        raise ValueError("chunking.boundary_mode must be v1 or semantic_v2")
    if "ocr_native_reconciliation" in chunking:
        from ocr_reconciliation import MODE
        if (chunking["ocr_native_reconciliation"] != MODE
                or chunking.get("boundary_mode") != "semantic_v2"
                or not profile.get("extraction", {}).get("vector_outline_ocr")
                or profile.get("extraction", {}).get("visual_processing") != "preserve_defer"
                or profile.get("deferred_ocr", {}).get("bbox_detail", "word") != "word"
                or profile.get("deferred_ocr", {}).get("full_page_ocr_min_native_chars", 0)):
            raise ValueError("Outline native/OCR reconciliation requires semantic_v2, "
                             "preserve_defer vector_outline_ocr and uncoalesced word OCR")
    ocr_context=chunking.get("ocr_context_mode","regions")
    if ocr_context not in ("regions","page_regions_v1","provider_lines_v1"):
        raise ValueError("Invalid chunking.ocr_context_mode")
    if ocr_context in ("page_regions_v1","provider_lines_v1") and mode!="semantic_v2":
        raise ValueError("OCR context packing requires semantic_v2")
    if ocr_context=="provider_lines_v1" and (
            profile.get("deferred_ocr",{}).get("bbox_detail","word")!="word"
            or "ocr_native_reconciliation" in chunking):
        raise ValueError("Provider-line OCR requires preserved word geometry and raw transcription")
    continuation=chunking.get("table_continuation","none")
    row_mode=chunking.get("table_row_mode","legacy")
    if continuation not in {"none","conservative","captioned_multirow_v1"}:
        raise ValueError("Unsupported chunking.table_continuation")
    caption_keys={"table_caption_pattern","table_continued_pattern","table_max_header_rows"}
    if continuation=="captioned_multirow_v1":
        if chunking.get("table_storage_mode")!="whole_v1":
            raise ValueError("Captioned multirow continuation requires whole_v1")
        for key in ("table_caption_pattern","table_continued_pattern"):
            pattern=chunking.get(key)
            if not isinstance(pattern,str) or not 1<=len(pattern)<=512:
                raise ValueError("Invalid chunking."+key)
            try:
                if re.compile(pattern).search(""):
                    raise ValueError("Empty matching continuation pattern")
            except re.error as exc:
                raise ValueError("Invalid chunking."+key) from exc
        if type(chunking.get("table_max_header_rows")) is not int or not 2<=chunking["table_max_header_rows"]<=12:
            raise ValueError("chunking.table_max_header_rows must be 2..12")
    elif caption_keys.intersection(chunking):
        raise ValueError("Caption patterns require captioned_multirow_v1")
    if row_mode not in {"legacy","rows"}:
        raise ValueError("chunking.table_row_mode must be legacy or rows")
    if (mode=="semantic_v2" and chunking["strategy"]!="toc_then_semantic"
            or mode!="semantic_v2" and (continuation!="none" or row_mode!="legacy")
            or continuation!="none" and row_mode!="rows"):
        raise ValueError("semantic-v2 table row mode and continuity require toc_then_semantic")
    physical_mode=chunking.get("physical_table_body_mode","none")
    if physical_mode not in ("none","lines"):
        raise ValueError("Invalid chunking.physical_table_body_mode")
    if physical_mode=="lines" and (mode!="semantic_v2" or row_mode!="rows"):
        raise ValueError("Physical table bodies require semantic-v2 source rows")
    summary_mode=chunking.get("table_summary_mode","structural")
    if summary_mode not in ("none","structural","extractive"):
        raise ValueError("Invalid chunking.table_summary_mode")
    if "table_summary_mode" in chunking and (mode!="semantic_v2" or row_mode!="rows"):
        raise ValueError("Table summary mode requires semantic-v2 source rows")
    max_table_pages=chunking.get("max_table_pages",8)
    edge=chunking.get("table_edge_fraction",0.25)
    x_tolerance=chunking.get("table_x_tolerance",0.05)
    if type(max_table_pages) is not int or not 1<=max_table_pages<=64:
        raise ValueError("chunking.max_table_pages must be 1..64")
    if type(edge) not in (float,int) or not 0.05<=edge<=0.45:
        raise ValueError("chunking.table_edge_fraction must be 0.05..0.45")
    if type(x_tolerance) not in (float,int) or not 0.0<=x_tolerance<=0.2:
        raise ValueError("chunking.table_x_tolerance must be 0..0.2")
    edge=chunking.get("page_join_edge_fraction",0.20)
    if type(edge) not in (float,int) or not 0.05<=edge<=0.40:
        raise ValueError("chunking.page_join_edge_fraction must be 0.05..0.40")
    if type(chunking.get("merge_cross_page_paragraphs",False)) is not bool:
        raise ValueError("chunking.merge_cross_page_paragraphs must be boolean")
    if mode!="semantic_v2" and chunking.get("merge_cross_page_paragraphs",False):
        raise ValueError("Cross-page paragraph joins require semantic_v2")
    for field,upper in (("small_chunk_max_pages",8),("small_chunk_max_tables",12)):
        value=chunking.get(field,2 if field=="small_chunk_max_pages" else 3)
        if type(value) is not int or not 1<=value<=upper:
            raise ValueError(f"chunking.{field} must be 1..{upper}")
    if chunking.get("small_section_policy") not in {"merge_forward", "keep"}:
        raise ValueError("Unsupported small_section_policy")
    if type(chunking.get("preserve_headers")) is not bool:
        raise ValueError("preserve_headers must be boolean")
    emb = profile["embedding"]
    if type(emb.get("enabled")) is not bool or type(emb.get("reuse_existing")) is not bool:
        raise ValueError("embedding flags must be boolean")
    if type(emb.get("batch_size")) is not int or not 1 <= emb["batch_size"] <= 2048:
        raise ValueError("embedding.batch_size must be between 1 and 2048")
    bounds = {
        "batch_tokens": (1, 300000), "rpm": (0, 10000000),
        "tpm": (0, 1000000000), "max_attempts": (1, 20),
        "timeout_seconds": (5, 600), "lease_seconds": (40, 3600),
        "enqueue_page_size": (100, 10000),
    }
    for key, (low, high) in bounds.items():
        if key in emb and (type(emb[key]) is not int or not low <= emb[key] <= high):
            raise ValueError(f"Invalid embedding.{key}; expected integer {low}..{high}")
    if emb.get("lease_seconds", 300) <= emb.get("timeout_seconds", 90) + 30:
        raise ValueError("embedding.lease_seconds must exceed timeout_seconds by at least 30s")
    if "dimensions" in emb and (
        type(emb["dimensions"]) is not int or not 1 <= emb["dimensions"] <= 16000
    ):
        raise ValueError("embedding.dimensions must be an integer between 1 and 16000")
    for field in ("deployment", "model"):
        if field in emb and (
            not isinstance(emb[field], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", emb[field])
        ):
            raise ValueError("Invalid embedding." + field)
    if "progress_every_batches" in emb and (
        type(emb["progress_every_batches"]) is not int
        or not 1 <= emb["progress_every_batches"] <= 10000
    ):
        raise ValueError("embedding.progress_every_batches must be a positive integer")
    if "input_fields" in emb:
        fields = emb["input_fields"]
        valid_field = re.compile(
            r"^(chunk_text|section_title|file_name|file_path|"
            r"(?:document|chunk|source)\.[a-z][a-z0-9_]{0,63})$"
        )
        if (not isinstance(fields, list) or not 1 <= len(fields) <= 32
                or not all(isinstance(f, str) and valid_field.fullmatch(f) for f in fields)
                or len(set(fields)) != len(fields)
                or "chunk_text" not in fields):
            raise ValueError("embedding.input_fields must include chunk_text and valid, unique fields")
    if "input_max_tokens" in emb:
        if type(emb["input_max_tokens"]) is not int or not 100 <= emb["input_max_tokens"] <= 8000:
            raise ValueError("embedding.input_max_tokens must be 100..8000")
    output = profile["output"]
    if output:
        if output.get("text_contract","legacy") not in ("legacy","english_v1","multilingual_v1"):
            raise ValueError("Invalid output text contract")
        if not output.get("schema") or not output.get("table"):
            raise ValueError("output.schema and output.table are required together")
        for value in (output["schema"], output["table"]):
            if not isinstance(value, str) or not re.fullmatch(r"[a-z_][a-z0-9_]{0,49}", value, re.I):
                raise ValueError("Invalid output table identifier")
    storage=chunking.get("table_storage_mode","row_chunks")
    prose=chunking.get("prose_policy","legacy")
    if "strict_prose_grouping" in chunking and (
            chunking["strict_prose_grouping"]!="bounded_paragraphs_v1"
            or prose!="strict_section_v1"):
        raise ValueError("Bounded paragraph grouping requires strict_section_v1")
    if "docx_table_mode" in chunking and (
            chunking["docx_table_mode"]!="logical_cells_v1" or storage!="whole_v1"
            or mode!="semantic_v2"):
        raise ValueError("DOCX logical-cell mode requires semantic_v2 whole PDF tables")
    if prose not in ("legacy","strict_section_v1"):
        raise ValueError("Invalid chunking.prose_policy")
    if prose=="strict_section_v1":
        title=chunking.get("default_section_title","Default section")
        if (mode!="semantic_v2" or storage!="whole_v1" or overlap
                or chunking["preserve_headers"] or chunking["small_section_policy"]!="keep"
                or chunking.get("merge_cross_page_paragraphs",False)
                or not isinstance(title,str) or not title.strip() or len(title)>150):
            raise ValueError("Strict prose requires semantic-v2 whole tables, no overlap, header copies, packing or heuristic page joins and a valid default section")
    elif "default_section_title" in chunking:
        raise ValueError("default_section_title requires strict_section_v1")
    printed=chunking.get("printed_toc")
    if "printed_toc" in chunking:
        fields={"entry_pattern","exclude_title_pattern","depth_pattern",
                "max_title_chars","min_entries_per_page","min_confirmations","max_page_offset"}
        if prose!="strict_section_v1" or not isinstance(printed,dict) or set(printed)!=fields:
            raise ValueError("printed_toc requires strict prose and all configuration fields")
        for key,groups in (("entry_pattern",{"title","page"}),("exclude_title_pattern",set()),
                           ("depth_pattern",{"number"})):
            value=printed[key]
            if not isinstance(value,str) or not 1<=len(value)<=512:
                raise ValueError("Invalid printed_toc."+key)
            try:
                compiled=re.compile(value)
            except re.error as exc:
                raise ValueError("Invalid printed_toc regex") from exc
            if not groups.issubset(compiled.groupindex):
                raise ValueError("Missing named printed_toc regex groups")
        for key,lower,upper in (("max_title_chars",16,512),("min_entries_per_page",2,100),
                                ("min_confirmations",2,1000),("max_page_offset",0,128)):
            if type(printed[key]) is not int or not lower<=printed[key]<=upper:
                raise ValueError("Invalid printed_toc."+key)
    if "paragraph_layout" in chunking:
        layout=chunking["paragraph_layout"]
        fields={"footer_number_pattern","footer_top_fraction","min_repeated_pages",
                "min_lines","page_edge_fraction","x_tolerance_fraction",
                "font_size_tolerance_pt","min_last_line_fullness","join_same_page",
                "max_same_page_gap_pt","terminal_pattern","exclude_start_pattern"}
        if prose!="strict_section_v1" or not isinstance(layout,dict) or not fields<=set(layout) or not set(layout)-fields<={"wrapped_heading_max_blocks","wrapped_heading_gap_pt","prose_symbol_maps","wrapped_title_field_pattern"}:
            raise ValueError("paragraph_layout requires strict prose and complete settings")
        for key in ("footer_number_pattern","terminal_pattern","exclude_start_pattern"):
            value=layout[key]
            if not isinstance(value,str) or not 1<=len(value)<=512 or re.compile(value).search(""):
                raise ValueError("Invalid paragraph_layout."+key)
        for key,lo,hi in (("min_repeated_pages",3,100),("min_lines",2,20)):
            if type(layout[key]) is not int or not lo<=layout[key]<=hi:
                raise ValueError("Invalid paragraph_layout."+key)
        for key,lo,hi in (("footer_top_fraction",.75,.98),("page_edge_fraction",.05,.3),
                          ("x_tolerance_fraction",0,.05),("font_size_tolerance_pt",0,1),
                          ("min_last_line_fullness",.6,1),("max_same_page_gap_pt",0,12)):
            if type(layout[key]) not in (int,float) or not lo<=layout[key]<=hi:
                raise ValueError("Invalid paragraph_layout."+key)
        if ("wrapped_heading_max_blocks" in layout)!=("wrapped_heading_gap_pt" in layout):
            raise ValueError("Wrapped heading requires block and gap limits")
        if "wrapped_title_field_pattern" in layout:
            value=layout["wrapped_title_field_pattern"]
            if not isinstance(value,str) or not 1<=len(value)<=128 or re.compile(value).search(""):
                raise ValueError("Invalid wrapped title field label pattern")
        if "prose_symbol_maps" in layout:
            from table_extractor import validate_table_symbol_maps
            validate_table_symbol_maps(layout["prose_symbol_maps"])
        if "wrapped_heading_max_blocks" in layout:
            if type(layout["wrapped_heading_max_blocks"]) is not int or not 2<=layout["wrapped_heading_max_blocks"]<=4:
                raise ValueError("Invalid wrapped heading block limit")
            if type(layout["wrapped_heading_gap_pt"]) not in (int,float) or not 0<=layout["wrapped_heading_gap_pt"]<=10:
                raise ValueError("Invalid wrapped heading gap")
        if type(layout["join_same_page"]) is not bool:
            raise ValueError("Invalid paragraph_layout.join_same_page")
    projection=chunking.get("table_grid_projection","markdown_v1")
    if projection not in ("markdown_v1","json_rows_v1") or (
            projection=="json_rows_v1" and storage!="whole_v1"):
        raise ValueError("Invalid table_grid_projection or incompatible storage mode")
    if "table_note_publication" in chunking:
        if prose!="strict_section_v1" or projection!="json_rows_v1" or storage!="whole_v1":
            raise ValueError("Table note publication requires strict JSON whole-table projection")
        from table_note_evidence import settings as validate_note_settings
        validate_note_settings(chunking["table_note_publication"])
    dedup=chunking.get("table_text_dedup_mode","exact_cell")
    tolerance=chunking.get("table_text_dedup_tolerance_pt",1.0)
    if dedup not in ("exact_cell","grid_glyph_parity_v1"):
        raise ValueError("Invalid table_text_dedup_mode")
    if type(tolerance) not in (int,float) or not 0<=tolerance<=2:
        raise ValueError("Invalid table_text_dedup_tolerance_pt")
    if dedup=="grid_glyph_parity_v1" and (storage!="whole_v1" or mode!="semantic_v2" or row_mode!="rows"):
        raise ValueError("Grid text deduplication requires intact source table projection")
    keyed_projection=chunking.get("open_sided_projection","none")
    if keyed_projection not in ("none","source_bound_keyed_v1"):
        raise ValueError("Invalid chunking.open_sided_projection")
    if keyed_projection=="source_bound_keyed_v1":
        extract=profile.get("extraction",{})
        if (mode!="semantic_v2" or row_mode!="rows" or storage!="whole_v1"
                or projection!="json_rows_v1" or dedup!="grid_glyph_parity_v1"
                or continuation!="captioned_multirow_v1"
                or prose!="strict_section_v1" or not extract.get("native_open_sided_evidence")
                or extract.get("native_open_sided_key_column") is None
                or not extract.get("capture_rich_text")
                or profile["extracted_content"].get("source_hash_column")!="source_hash"):
            raise ValueError("Source-bound keyed projection requires strict JSON whole-table mode, source-bound keyed extraction and rich glyph parity")
        if not {"identity","continued"}.issubset(re.compile(chunking["table_caption_pattern"]).groupindex):
            raise ValueError("Source-bound keyed caption pattern requires identity and continued named groups")
    if "table_text_dedup_tolerance_pt" in chunking and dedup!="grid_glyph_parity_v1":
        raise ValueError("Grid text tolerance requires grid_glyph_parity_v1")
    if storage not in ("row_chunks","whole_v1"):
        raise ValueError("Invalid chunking.table_storage_mode")
    existing=profile["existing_chunks"]
    marker=existing.get("exclude_note_value")
    if marker is not None and (not isinstance(marker,str) or
            not re.fullmatch(r"[A-Z][A-Z0-9_]{0,79}",marker) or not existing.get("note_column")):
        raise ValueError("existing_chunks.exclude_note_value requires a note column and uppercase marker")
    if storage=="whole_v1":
        size=chunking.get("whole_table_max_bytes")
        if (mode!="semantic_v2" or row_mode!="rows" or summary_mode!="extractive"
                or output.get("text_contract")!="multilingual_v1"
                or not marker or existing.get("note_column")!="embedding_processing_note"
                or type(size) is not int or not 1024<=size<=8_000_000
                or maximum<128):
            raise ValueError("Whole tables require semantic-v2 structured rows, extractive summary, multilingual contract, explicit byte budget and embedding exclusion")
    elif "whole_table_max_bytes" in chunking:
        raise ValueError("whole_table_max_bytes requires whole_v1")
    source = profile["extracted_content"]
    if "source_hash_column" in source and (not isinstance(source["source_hash_column"],str)
            or not re.fullmatch(r"[a-z_][a-z0-9_]*",source["source_hash_column"],re.I)):
        raise ValueError("Invalid extracted_content.source_hash_column")
    if "source_columns" in source:
        mapping = source["source_columns"]
        if not isinstance(mapping, dict) or len(mapping) > 50:
            raise ValueError("extracted_content.source_columns must be a mapping of <=50 fields")
        for key, col in mapping.items():
            if (not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key)
                    or not isinstance(col, str)
                    or not re.fullmatch(r"[a-z_][a-z0-9_]*", col, re.I)):
                raise ValueError("Invalid source_columns mapping")
    if "extraction" in profile:
        extract = profile["extraction"]
        if not isinstance(extract, dict):
            raise ValueError("extraction must be a mapping")
        for required in ("schema", "table"):
            value = extract.get(required)
            if not isinstance(value, str) or not re.fullmatch(
                r"[a-z_][a-z0-9_]{0,45}",value,re.I,
            ):
                raise ValueError("extraction." + required + " requires a safe table identifier")
        for field in ("enabled", "ocr_enabled", "capture_rich_text", "capture_form_widgets",
                      "capture_table_structure",
                      "publish_unreviewed_vector_regions", "chart_descriptions_enabled",
                      "table_summaries_enabled"):
            if field in extract and type(extract[field]) is not bool:
                raise ValueError("extraction." + field + " must be boolean")
        if "numeric_ruled_tables" in extract:
            from numeric_ruled_tables import settings as numeric_settings
            numeric=numeric_settings(extract["numeric_ruled_tables"])
            if numeric and (not extract.get("capture_table_structure") or extract.get("table_cell_x_tolerance") is None
                            or extract.get("native_open_grid_body") or extract.get("native_open_sided_evidence")):
                raise ValueError("Numeric ruled table recovery requires strict cells without competing grid recovery")
        if "vector_outline_ocr" in extract:
            from pdf_processor import validate_vector_outline_ocr
            outline=validate_vector_outline_ocr(extract["vector_outline_ocr"])
            if outline and (extract.get("ocr_enabled",True) or extract.get("visual_processing")!="preserve_defer"):
                raise ValueError("Vector outline OCR requires native preserve_defer extraction")
        white_edges=extract.get("table_ignore_white_fill_edges",False)
        if type(white_edges) is not bool or (white_edges and not extract.get("capture_table_structure",False)):
            raise ValueError("White fill edge filtering requires structured extraction")
        if "table_symbol_maps" in extract:
            from table_extractor import validate_table_symbol_maps
            validate_table_symbol_maps(extract["table_symbol_maps"])
            if extract["table_symbol_maps"] and not extract.get("capture_table_structure",False):
                raise ValueError("Symbol mapping requires structured extraction")
        if extract.get("table_cell_x_tolerance") is not None:
            from table_extractor import validate_cell_text_tolerance
            validate_cell_text_tolerance(extract["table_cell_x_tolerance"])
            if not extract.get("capture_table_structure",False):
                raise ValueError("Table cell spacing requires structured extraction")
        if "approved_image_manifest" in extract:
            path=extract["approved_image_manifest"]
            if (not isinstance(path,str) or len(path)>512
                    or (path and not path.lower().endswith((".yaml",".yml",".json")))):
                raise ValueError("Invalid extraction.approved_image_manifest")
        limits = {
            "page_batch_size":(1,128), "ocr_batch_images":(1,16),
            "ocr_workers":(1,32), "chart_workers":(1,16),
            "ocr_requests_rpm":(1,100000),
            "ocr_images_ipm":(16,100000),
            "ocr_max_batch_bytes":(100000,8500000),
            "ocr_max_retries":(1,10), "ocr_timeout_seconds":(5,600),
            "max_quota_wait_seconds":(1,3600),
            "max_window_raster_bytes":(10_000_000,1_000_000_000),
            "max_render_pixels":(1_000_000,75_000_000),
            "max_table_source_json_bytes":(100_000,100_000_000),
            "max_visual_regions_per_page":(2,1024),
        }
        for field,(low,high) in limits.items():
            if field in extract and (
                type(extract[field]) is not int or
                not low <= extract[field] <= high
            ):
                raise ValueError(f"extraction.{field} must be {low}..{high}")
        if type(extract.get("profile_stage_timings",False)) is not bool:
            raise ValueError("extraction.profile_stage_timings must be boolean")
        worker_backend=extract.get("worker_backend","threads")
        if worker_backend not in ("threads","processes"):
            raise ValueError("extraction.worker_backend must be threads or processes")
        for flag in ("native_table_prepass","native_open_grid_body","native_open_sided_evidence"):
            if type(extract.get(flag,False)) is not bool:
                raise ValueError("extraction."+flag+" must be boolean")
        if (extract.get("native_table_prepass",False) or extract.get("native_open_grid_body",False)
                or extract.get("native_open_sided_evidence",False)) and (worker_backend!="processes"
                        or extract.get("visual_processing","blocking")!="preserve_defer"
                        or not extract.get("capture_table_structure",False)
                        or extract.get("ocr_enabled",True)
                        or extract.get("chart_descriptions_enabled",True)
                        or extract.get("table_summaries_enabled",False)):
            raise ValueError("Native table options require structured native preserve_defer process extraction")
        if extract.get("native_open_sided_key_column") is not None:
            from open_sided_grid import validate_key_column
            validate_key_column(extract["native_open_sided_key_column"])
            if not extract.get("native_open_sided_evidence") or extract.get("native_open_grid_body"):
                raise ValueError("Keyed open-sided grid requires physical evidence without competing body recovery")
        if extract.get("native_open_sided_evidence",False):
            required={"source_hash_column":"source_hash","page_column":"page_number",
                      "page_end_column":"page_end","element_json_column":"elements",
                      "width_column":"page_width","height_column":"page_height",
                      "rotation_column":"page_rotation"}
            if any(source.get(key)!=value for key,value in required.items()):
                raise ValueError("Open-sided evidence requires explicit native-page reader mappings")
        recycled=extract.get("worker_recycle_documents",0)
        if type(recycled) is not int or not 0<=recycled<=10000:
            raise ValueError("extraction.worker_recycle_documents must be 0..10000")
        table_policy=extract.get("empty_table_policy","fail")
        boundary_words=extract.get("empty_table_boundary_word_evidence",False)
        if type(boundary_words) is not bool:
            raise ValueError("empty_table_boundary_word_evidence must be boolean")
        if boundary_words and not (table_policy=="preserve_defer" and extract.get("capture_table_structure",False)
                and extract.get("visual_processing")=="preserve_defer" and not extract.get("ocr_enabled",True)):
            raise ValueError("Boundary word evidence requires strict native structured preservation")
        if table_policy not in ("fail","preserve_defer"):
            raise ValueError("extraction.empty_table_policy must be fail or preserve_defer")
        if table_policy=="preserve_defer" and (
            extract.get("visual_processing","blocking")!="preserve_defer"
            or extract.get("ocr_enabled",True)
        ):
            raise ValueError(
                "empty_table_policy=preserve_defer requires native visual_processing=preserve_defer"
            )
        policy=extract.get("visual_processing","blocking")
        if policy not in ("blocking","preserve_defer"):
            raise ValueError("extraction.visual_processing must be blocking or preserve_defer")
        if policy=="preserve_defer" and extract.get("ocr_enabled",True):
            raise ValueError("preserve_defer is native-only; run OCR as a separate workload or use blocking inline OCR")
        if extract.get("ocr_bbox_detail","word") not in ("word","block"):
            raise ValueError("extraction.ocr_bbox_detail must be word or block")
        threshold = extract.get("ocr_confidence_min",0.6)
        if type(threshold) not in (float,int) or not 0.0 <= threshold <= 1.0:
            raise ValueError("extraction.ocr_confidence_min must be 0..1")
        if extract.get("ocr_max_batch_bytes",6_000_000) < 1024 * extract.get("ocr_batch_images",8):
            raise ValueError("OCR batch byte budget too small")
        if extract.get("retained_evidence") is not None:
            from visual_evidence import native_capture_config
            native_capture_config(extract["retained_evidence"])
            if (worker_backend!="processes" or policy!="preserve_defer"
                    or extract.get("ocr_enabled",True) or extract.get("chart_descriptions_enabled",True)
                    or extract.get("table_summaries_enabled",False)):
                raise ValueError("Retained evidence requires native preserve_defer process workers without inline AI")
    if "deferred_ocr" in profile:
        from deferred_ocr import settings as validate_deferred_ocr
        validate_deferred_ocr(profile)
    meta = profile["metadata"]
    if type(meta.get("inherit_document_fields")) is not bool:
        raise ValueError("metadata.inherit_document_fields must be boolean")
    for level in ("document", "chunk"):
        fields = meta.get(level, {})
        if not isinstance(fields, dict) or len(fields) > 100:
            raise ValueError("metadata." + level + " must be an object of up to 100 fields")
        for name, rule in fields.items():
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name):
                raise ValueError("Invalid metadata key: " + name)
            if not isinstance(rule, dict) or rule.get("method") not in _ALLOWED_METHODS:
                raise ValueError("Invalid metadata rule for " + name)
            extra_options = set(rule) - {"method", "label", "pattern", "value", "first_pages",
                                                   "enabled", "required", "type", "allowed_values", "sample_values",
                                                    "group", "match_policy"}
            if extra_options:
                raise ValueError("Unsupported rule options for " + name)
            if rule["method"] == "regex":
                pattern = rule.get("pattern", "")
                if not isinstance(pattern, str) or not 1 <= len(pattern) <= 300:
                    raise ValueError("Invalid regex for " + name)
                compiled=re.compile(pattern)
                if "group" in rule and (type(rule["group"]) is not int
                                        or not 0<=rule["group"]<=compiled.groups):
                    raise ValueError("Invalid regex capture group for " + name)
            elif "group" in rule:
                raise ValueError("group is only supported for regex metadata")
            if rule.get("match_policy","first") not in ("first","unique"):
                raise ValueError("Invalid metadata match_policy for " + name)
            if rule["method"]=="constant" and rule.get("match_policy","first")!="first":
                raise ValueError("Constant metadata cannot use unique matching")
            if rule["method"] == "label" and not isinstance(rule.get("label"), str):
                raise ValueError("Missing label for " + name)
            if rule["method"] == "constant" and not isinstance(rule.get("value"), (str, int, float, bool)):
                raise ValueError("Missing constant for " + name)
            for flag in ("enabled", "required"):
                if flag in rule and type(rule[flag]) is not bool:
                    raise ValueError(flag + " must be boolean for " + name)
            if rule.get("type","string") not in {
                "string","integer","number","date","boolean","enum"}:
                raise ValueError("Unsupported metadata type for " + name)
            for key in ("sample_values", "allowed_values"):
                if key in rule and (
                    not isinstance(rule[key], list) or len(rule[key]) > 30
                    or any(not isinstance(v, (str, int, float, bool)) for v in rule[key])
                ):
                    raise ValueError("Invalid " + key + " for " + name)
            if rule.get("type") == "enum" and not rule.get("allowed_values"):
                raise ValueError("enum must define allowed_values for " + name)
            if "first_pages" in rule and (
                type(rule["first_pages"]) is not int or not 1 <= rule["first_pages"] <= 100
            ):
                raise ValueError("first_pages must be between 1 and 100")
    for area in ("output", "existing_chunks", "extracted_content"):
        if not isinstance(profile[area], dict):
            raise ValueError(area + " must be an object")


