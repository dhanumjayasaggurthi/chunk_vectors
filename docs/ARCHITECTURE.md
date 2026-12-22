# Architecture and retrieval-team data contract

**Scope:** implemented production-hardening branch, multilingual_v1 output, source revision 8c28f39. Configuration and deployment examples are illustrative; provider entitlements and performance must be validated. This is the handoff contract, not an assertion of validated scientific accuracy.

## 1. System context and data flow

```mermaid
flowchart LR
  I["PostgreSQL inventory<br/>read-only cursor"] --> A["Source adapter<br/>canonical URI + reference ID"]
  S["S3 listing / NAS"] --> A
  A --> B["Version check + bounded S3 spool"]
  O[("Original S3 objects")] --> B
  B --> C["Parallel capture processes<br/>PyMuPDF + tables + rich runs"]
  C --> P[("Native page tables<br/>elements JSONB + manifest")]
  C --> E["Temporary 300 DPI evidence<br/>hashes + selected assets"]
  E --> OCR["Google Vision OCR<br/>deferred queue"]
  OCR --> V["Azure vision<br/>selected pages only"]
  P --> M["Semantic chunking + metadata<br/>table summary chunks"]
  OCR --> M
  V --> M
  M --> G{"Publication checks"}
  G -->|passed| R[("Final chunk table<br/>PostgreSQL + pgvector")]
  G -->|failed| F["Receipt / failure state<br/>retained evidence if configured"]
  R --> T["Optional Google translation"]
  T --> R
  R --> X["Independent Azure embedding runtime"]
  X --> R
  R --> Q["Retrieval / RAG team"]
  G --> D["Managed evidence cleanup<br/>after verified publication"]
```

The source inventory is never modified. Native extraction is deterministic; OCR is transcription, not independently verified fact. Vision is qualitative interpretation, not numerical digitization. Native and enriched content are reconciled before publication. Original source objects are not deleted by the pipeline.

| Component | Implementation |
|---|---|
| Entry and config | start.sh, production.py, processing_profile.py |
| Source transport | source_intake.py, source_spool.py, s3_crawler.py |
| Streaming coordination | streaming_ingestion.py, retention_batch.py, resource_guard.py |
| Native capture | page_stage.py, pdf_processor.py, table_extractor.py, rich_document.py, visual_evidence.py |
| OCR and visual | deferred_ocr.py, ocr_quota.py, figure_recovery.py, visual_enrichment.py |
| Chunking and metadata | configurable_chunking.py, semantic_chunking_v2.py, table_continuity.py, metadata_extractor.py |
| Publication | reuse_materialize.py, profile_store.py |
| Translation | published_translation.py, translation_stage.py |
| Vectors | fast_embedding_runtime.py, existing_embeddings.py |
| Cleanup | EvidenceOwners in streaming_ingestion.py, evidence_lifecycle.py |

## 2. Content capture and chunk types

| Input | What survives | Final retrieval representation |
|---|---|---|
| Native paragraph/heading/list | Text, hierarchy, source pages, rich runs in native elements | Native chunk(s); original text in native_text |
| Native table | Extracted cells, rows, headers, bounds, conservative continuation | Table row chunks + optional extractive summary chunks |
| Scanned text/table | OCR text, confidence, bounds, asset identity when TEXT_READY | ocr chunks; not a promise of logical scanned-table cell reconstruction |
| Chart, plot, diagram, non-text image | Rendered evidence, OCR where available, selected-page visual observations and limitations | visual_model chunks; source_facts_verified=false |
| DOCX | Logical span evidence and text; supported structure and review markers | Logical chunks; PDF physical page ranges are not guaranteed |
| Document metadata | YAML label/regex/constant rules; source evidence | document_metadata JSONB, metadata_evidence, generated convenience columns |

Rich PDF runs retain text, font, size_pt, flags, bold, italic, color_rgb, bbox, line. Native page elements also carry structural and table evidence. Do not claim every font span is replicated into every final chunk. The native page table is the durable rich-text lookup (doc_id and physical page); final chunks contain page ranges, structural metadata, and applicable provenance. Raster evidence has policy-controlled retention.

Chunking uses TOC/section hierarchy, semantic boundaries, row-based tables, conservative continuation, bounded token sizes and short-section packing. Configured 120/800/80 are min/max/overlap targets, not evidence of universal accuracy. Table summaries are deterministic bounded source-row examples and structural facts with limitations; original rows remain. table_summary chunks have source_chunk_id, table_id and summary_method. Visual model chunks contain page-linked observation text, request/capture identifiers, uncertainty and limitations; observations may target a candidate or entire page, not necessarily a verified chart association. There is no guaranteed distinct chart_summary or image_summary content type; both use visual_model.

## 3. Publication, translation and vectors

```mermaid
stateDiagram-v2
  [*] --> Discovered
  Discovered --> Rejected: invalid / unsupported
  Discovered --> Capturing: admitted
  Capturing --> NativeVerified: full source reconciliation
  Capturing --> Failed
  NativeVerified --> Enriching
  Enriching --> ReviewRequired: unresolved / failure
  Enriching --> TextPublished: required evidence and materialization pass
  TextPublished --> EnglishTarget: optional translation
  TextPublished --> VectorReady: embed current chunk_text
  EnglishTarget --> VectorReady: embed translated chunk_text
  VectorReady --> EnglishTarget: text changed; vector cleared
  ReviewRequired --> Capturing: retry as appropriate
```

Diagram shows conceptual transitions, not a single database enum. Capture stages batch pages; native manifest tracks exact source and extraction hash. Final chunks are replaced for a document in one transaction with the status marker, after native-version fencing and row checks. A consumer can observe either prior complete publication or the new complete one, not a half-written document. Current source version/profile checks skip already published work. For remote rows source URI is canonical identity and source version/hash is in source references/binding. Profile changes can change chunk IDs; do not mix incompatible profiles against the same table.

Translation operates on already-published rows (or inline if configured). English projection is nullable until explicit English-target translation; not proof of linguistic or clinical correctness. Failed translation leaves existing publication; changed chunk_text clears chunk_vector and embedding_processing_note atomically. Embeddings read **current chunk_text** (not all JSONB metadata or native_text). Workers use batch limits, leases, shared database quota and claim/input hash fencing; query model/dimensions must match. No vector is required for lexical retrieval. A vector can be NULL after initial publication, failure, or translation invalidation.

## 4. Final table: complete data dictionary

Example destination regulatory.regulatory_chunks; actual relation from POSTGRES.schema / optional chunk_schema / chunk_table. The DDL is in reuse_materialize.py:init_output. All 26 columns of multilingual_v1 are below (16 INSERT fields + vector/note + seven metadata projections + English projection). Types reflect code, not guessed fields.

| Column | PostgreSQL type | Populated when | Retrieval semantics |
|---|---|---|---|
| chunk_id | text PK | Publish | Deterministic profile/document/chunk-index identity |
| doc_id | text NOT NULL | Publish | Stable canonical source identity; DOCX namespace |
| profile_hash | text NOT NULL | Publish | Processing profile identity |
| chunk_index | integer NOT NULL | Publish | Zero-based document order; derived rows appended |
| file_path | text NOT NULL | Publish | Canonical S3 URI or approved source locator |
| file_name | text NOT NULL | Publish | Source/display filename |
| native_text | text nullable | Publish | Native/OCR text; NULL for derived table_summary/visual_model; never overwritten by translation |
| chunk_text | text NOT NULL | Publish, translation | Searchable native/derived text initially, English-target after translation |
| chunk_vector | vector(D) nullable | Embedding | Current chunk_text vector; NULL until generated or when invalidated |
| embedding_processing_note | text nullable | Embedding | Optional error/processing diagnostic; cleared on success/changed translation |
| page_start | integer nullable | Publish | First PDF physical page; DOCX may lack page range |
| page_end | integer nullable | Publish | Last PDF physical page |
| section_title | text nullable | Publish | Section context when available |
| headers | jsonb NOT NULL | Publish | Heading hierarchy; can be empty |
| document_metadata | jsonb NOT NULL | Publish | Configured document fields and source metadata |
| chunk_metadata | jsonb NOT NULL | Publish, translation | Structural/neighbor links, source kind, evidence and translation provenance |
| content_types | jsonb NOT NULL | Publish | Content-type array; may include table, table_summary, ocr, visual_model |
| metadata_evidence | jsonb NOT NULL | Publish | Extraction methods/source page/offset where available |
| english_text | text GENERATED STORED | Translation | chunk_text only when target_language=en; otherwise NULL |
| protocol_number | text GENERATED STORED | Publish | document_metadata projection; nullable |
| application_type | text GENERATED STORED | Publish | document_metadata projection; nullable |
| application_number | text GENERATED STORED | Publish | document_metadata projection; nullable |
| indication_code | text GENERATED STORED | Publish | document_metadata projection; nullable |
| document_title | text GENERATED STORED | Publish | document_metadata projection; nullable |
| report_date | text GENERATED STORED | Publish | document_metadata projection; nullable, even though semantic rule may be date |
| study_identifier | text GENERATED STORED | Publish | chunk_metadata projection; nullable |

Total: 26 columns. This physical schema is the established retrieval contract and must remain unchanged for production fidelity improvements. Do not write generated columns directly. Additional or repeated metadata values belong in the existing metadata_extensions namespaces, not new columns or tables. Use the existing metadata_refresh.py rule profile with match_policy=all for distinct arrays and groups for paired identifiers; preserve scalar projections and their semantics. See [metadata-only extensions and historical backfill](../README.md#metadata-only-extensions-and-historical-backfill).

### Field lifecycle (recommended independent workloads)

| Field group | Ingest | Translate | Embed |
|---|---|---|---|
| IDs / locators / headers / metadata evidence | Write | Preserve | Preserve |
| native_text | Write or NULL for derived | Preserve | Preserve |
| chunk_text | Native/derived | Update atomically | Read |
| chunk_metadata | Structure + provenance | Add translation provenance | Preserve |
| english_text | NULL without translation | Generated from English-target text | Preserve |
| chunk_vector | NULL | Clear if text changes | Write validated vector |
| embedding_processing_note | NULL | Clear if text changes | Failure note or clear |
| status.translation_state | PENDING or COMPLETE for inline translation | COMPLETE / FAILED | Preserve |

## 5. Storage relationships

```mermaid
erDiagram
  NATIVE_DOCS ||--o{ NATIVE_PAGES : doc_id
  RETRIEVAL_STATUS ||--o{ CHUNKS : doc_id
  NATIVE_DOCS ||--o{ CHUNKS : "PDF source binding"
  CHUNKS ||--o{ EMBEDDING_TASKS : "row_id + job_key (logical)"
  RETRIEVAL_STATUS ||--o{ SOURCE_REFS : "doc_id (logical)"
  NATIVE_DOCS ||--o{ OCR_JOBS : "doc_id + source version"
```

Relationships are logical, not a claim of declared foreign keys. Configured native base table stores page_number, page_end, geometry, chunk_text, elements JSONB, file path/name, content/source/extraction hashes. Native companion _work is staging, _docs is page manifest, _errors is error history, _visual_ocr is deferred jobs. Retrieval _status holds doc_id, profile_hash, source_hash, chunk_count, source_binding, updated_at and translation_state; _failures records publication errors; _source_refs holds reference_id, doc_id, original_filename, canonical_source_uri, source_table, inventory_row_id, source_version, source_sha256, outcome, error_code, updated_at. JSONL receipts are operational audit records. embedding_runtime.runs/tasks/failure_events/quota are distributed job state; tasks include committed_input_sha256 and committed_vector_sha256. The final table is the retrieval contract; staging and provider state are not retrieval input.

## 6. Retrieval integration

Use read-only access, select only fields required by the consumer, and enforce document authorization externally. Source S3 URI is not a public citation URL; retrieval team must provide authorized object access. The ingestion initializer creates a doc_id index and pending-vector partial index, not an ANN index or full-text index. Retrieval owns ANN/lexical index design, search/ranking, ACLs, query embeddings and citation presentation.

```sql
-- Example identifiers; substitute configured destination names.
SELECT chunk_id, doc_id, file_path, page_start, page_end,
       section_title, chunk_text, content_types, chunk_metadata,
       document_metadata, metadata_evidence
FROM regulatory.regulatory_chunks
WHERE doc_id = :doc_id
ORDER BY chunk_index;
```

Use a bound parameter for doc_id. Vector retrieval should select chunk_vector IS NOT NULL and restrict model/profile/ACL as appropriate; use the matching query embedding and agreed distance metric. English-only retrieval must filter english_text IS NOT NULL. For evidence, join native page table on doc_id and physical page range using authorized access; compare source binding/current version. Treat derived observations as auxiliary retrieval context, not source facts. Use original table rows or page evidence for numeric answers, verify OCR and visual claims against source, and abstain/review when evidence is insufficient. No claim that the retrieval system or end-user authorization is implemented by this repo.

## 7. Scale, guardrails and operational constraints

```mermaid
flowchart LR
  A["Read-only cursor<br/>fetch_size"] --> B["Serial admission<br/>HEAD + checkpoint"]
  B --> C["Bounded GET threads"]
  C --> D["Capture process pool<br/>adaptive CPU/RAM gate"]
  D --> E["Finishing pool<br/>OCR + visual"]
  E --> F["Materialization gate"]
  F --> G[("Committed chunks")]
  G --> H["Independent embedding workers"]
  F --> I["Receipt + managed cleanup"]
```

Each host reads inventory lazily; active capacity is bounded by configured worker/finish budgets. Downloads reserve source bytes and disk floor; full page renders may be much larger than the PDF. Successful temporary evidence is removed only after mechanical completion audit and ownership checks if retention disabled. Failed/shared/unmanaged evidence may remain. Soft disk free-space checks are not hard filesystem quotas. Static sharding hashes normalized path for valid rows; no automatic failover/rebalancing. Some admission operations and receipt commits remain serial. GCP/Azure quotas, page complexity, DB I/O, disk and failed-evidence accumulation bound throughput. Per-document capture timeout is cooperative on POSIX, not an end-to-end hard deadline.

## 8. Acceptance and open items

Source fidelity and sustained processing speed are both mandatory. Measure successful publication throughput and resource use against the same corpus and baseline; agree minimum throughput and latency targets before release. A 6,000+ page qualification case is a stress-test floor, not an application page limit. See [production qualification](PRODUCTION_QUALIFICATION.md) and [confirmed GCP quotas](GCP_QUOTAS.md).

- Full public corpus: at least 50 distinct full regulatory PDFs plus five distinct 3,000+ page PDFs; benchmark tooling exists, results for this release not established.
- Representative scans, native tables, multi-page tables, charts and non-text images: compare to source and adjudicate numeric/cell/label accuracy, metadata precision/coverage and retrieval recall.
- Validate document/version reconciliation, failed/retry states, vector coverage and stale-input handling on real PostgreSQL/S3/model endpoints.
- Demonstrate disk cleanup over multiple successful documents, failure retention, interruption/restart, rate limits and mixed-size fleet load.
- No independently verified numeric chart reconstruction, complete scanned grid recovery, or universal visual accuracy. Generic embedding input_columns is a proposed enhancement only. Source deletion/purge safety is not certified; retain originals under policy.

For deployment and demo SQL, see [README](../README.md) and [Operations](OPERATIONS.md).

## 9. Qualification-only strict prose and raw-grid projection

The optional `strict_section_v1` policy uses existing semantic materialization with contiguous section grouping, standalone native paragraph units for oversized sections, explicit default section, no arbitrary splits/overlap/copied headings, and source-unit hashes. Printed TOC fallback is profile-configured and corroborated against source headings. `json_rows_v1` in existing raw-table chunk_text retains source row position, null/empty slots, Unicode and line breaks; `table_note_publication` may move uniquely source-owned, glyph-parity-confirmed note blocks into the owning raw table, extending physical page_end while retaining separate grid/note provenance in existing JSONB. Raw tables remain non-embedding-eligible, one adjacent extractive summary. Existing profiles/IDs/schema unchanged; strict profile fingerprint includes policy config and strict implementation revision. Verified selected BALATON evidence is revision-scoped, not semantic or production qualification. See PROJECT_STATUS.md for current blockers.

### Opt-in paragraph layout evidence

Strict profile may enable validated paragraph_layout. Whole native text blocks with exact run parity, matching typography/alignment and page-edge evidence can be joined across adjacent physical pages only when sentence continuity and section boundaries agree; unresolved visual/table boundaries block joining. Character offsets and hashes preserve every normalized source slice. Repeated numbered margin blocks with unique source locators are retained once in existing chunk_metadata.source_page_furniture rather than retrieval body; legacy16 does not include that metadata. Original staged source remains authoritative. Same-page joining disabled in qualification profile. No active profile/schema changes; see PROJECT_STATUS.md for verified revision and remaining defects.
