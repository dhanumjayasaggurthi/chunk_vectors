# Regulatory ingestion and vector processing

One configuration-driven Python pipeline for PDF/DOCX ingestion and existing PostgreSQL text-column embeddings. Sources: PostgreSQL inventory of S3 paths, direct S3 listing, or NAS. Destination: PostgreSQL + pgvector. No external queue or mandatory translation.

**Start here:** this README is the deployment entry point. For resuming engineering work across sessions, read [current qualification status and handoff](docs/PROJECT_STATUS.md) first on the active PR branch; verify its recorded revision against live CI. [Architecture and retrieval contract](docs/ARCHITECTURE.md) is the team handoff. [Operations and recovery](docs/OPERATIONS.md) covers troubleshooting, retention, monitoring and qualification.

> Production use does not establish semantic accuracy or throughput qualification for every document class. Successful publication is a mechanical check, not scientific validation. See [production fidelity and release qualification](docs/PRODUCTION_QUALIFICATION.md) and [confirmed GCP project quotas](docs/GCP_QUOTAS.md) before changing extraction semantics or provider allocations.

## 1. Install and configure once

Linux is required for the default adaptive guard and fd-safe disposal. Use Python 3.10+ (3.11 is a reasonable baseline); verify the exact interpreter and pinned renderer before deploying. Use your approved package index.

```bash
git fetch origin
git merge --ff-only origin/feat/regulatory-production-hardening
python --version
python -m pip install -r requirements.txt
python -m pip check
python -c 'import fitz; print(fitz.VersionBind)'
```

New installation only: copy config.production.ini.example to config.ini; chmod 600 config.ini. For an existing deployment, merge missing settings, preserve credentials and active profile paths. The launcher auto-selects .venv/bin/python or venv/bin/python; set PY explicitly if needed. Do not commit credentials, config.ini, receipts, or regulatory source material. Have the DBA install pgvector, provision the destination schema and grant only required access. Source connection is read-only; destination needs approved DDL/write permissions. Use an isolated destination for qualification; incompatible existing tables are not automatically migrated.

| File | Responsibility |
|---|---|
| config.ini | Source/destination connections, S3, credentials, model endpoints, paths, authorizations, stage switches |
| DEPLOYMENT.policy (YAML) | Native extraction, chunking, metadata rules, embedding policy, OCR limits |
| DEPLOYMENT.batch_profile (JSON) | Capture workers, resource guard, timeout, pool recycling, disk floor |
| RETENTION.visual_profile (JSON) | Render DPI, selection, raster/vector/figure evidence |
| DEPLOYMENT.visual_llm_profile (JSON) | Vision model, revision, prompt, response contract |
| DEPLOYMENT.visual_llm_execution (JSON) | Vision workers, RPM/TPM, retries and bounds |
| DEPLOYMENT.docx_profile (JSON) | DOCX evidence limits |

Use the production example profiles or your already configured pilot profiles; do not mix incompatible semantic profiles against an existing publication. Model/deployment must match config.ini and the vision JSON; renderer must match installed PyMuPDF (currently pinned 1.28.2).

### PostgreSQL inventory

```ini
[PATHS]
source_type = postgres

[POSTGRES_SOURCE]
schema = YOUR_SOURCE_SCHEMA
table = YOUR_INVENTORY_TABLE
path_column = YOUR_S3_PATH_COLUMN
filename_column =
row_id_column =
path_mode = bucket_key
fetch_size = 1000
```

| Stored path | path_mode | filename_column |
|---|---|---|
| /example-bucket/landing/a.pdf | bucket_key | optional |
| example-bucket/landing/a.pdf | bucket_key | optional |
| s3://example-bucket/landing/a.pdf | uri | optional |
| s3://example-bucket/landing (prefix) | prefix | required |

A full path determines format; a missing, extensionless or mismatched filename falls back to the object basename. row_id_column is optional upstream record identity, not a new required column. Canonical URI determines document ID. Empty/unsupported records are accounted, not downloaded. Source table needs no SQL view or mutation. Optional host/port/database/user/password in POSTGRES_SOURCE override destination connection values; otherwise inherited. Full object modes derive bucket/key per row; [S3] bucket/prefix may be blank. Use approved AWS profile, explicit credentials, or IAM/environment credentials; do not embed secrets in profiles. For direct listing, source_type=s3 with bucket/prefix; for NAS, source_type=nas with docs_root/source_root. Leave DEPLOYMENT.inventory blank for remote intake.

### Common workload switches

Merge into existing INI sections (do not replace sections or duplicate keys).

```ini
[PIPELINE]
text_contract = multilingual_v1
enable_translation = false
enable_embeddings = false
table_summaries_enabled = false

[DEPLOYMENT]
authorized_ocr = true
authorized_visual_llm = true
authorized_translation = true
authorized_embedding = true
translation_english_proof =
translation_language_routing = provider
native_table_prepass = false
native_open_grid_body = false
overlap_enrichment = true
overlap_embeddings = false
embedding_max_chunks = 0
retain_capture_evidence = false
retain_failed_evidence = true
shard_count = 1
shard_index = 0

[ENRICHMENT]
enabled = false
metadata = false
table_summaries = false
```

Authorizations are approvals, not execution switches; set true only for approved services. Configure GCP OCR/translation and Azure vision/embedding endpoints and credentials, embedding dimensions and quota. Set RETENTION.authorized_page_derivatives and authorized_receipt_storage true only if storage permitted; authorized_docx_derivatives true if DOCX required and approved. Create distinct writable evidence, receipts and download directories matching configured absolute paths. Do not keep successful captures during bulk ingestion unless required by policy. Disk reserves and spool limits are separate.

### Table, chart and metadata settings

In the active deployment policy YAML, merge:

```yaml
extraction:
  enabled: true
  worker_backend: processes
  visual_processing: preserve_defer
  empty_table_policy: preserve_defer
  capture_rich_text: true
  capture_table_structure: true
  ocr_enabled: false
  chart_descriptions_enabled: false
  table_summaries_enabled: false

chunking:
  strategy: toc_then_semantic
  boundary_mode: semantic_v2
  table_row_mode: rows
  table_summary_mode: extractive
  table_continuation: conservative
  min_tokens: 120
  max_tokens: 800
  overlap_tokens: 80
  preserve_headers: true

metadata:
  inherit_document_fields: true

embedding:
  enabled: false
  reuse_existing: true
```

The three false extraction AI flags are mandatory for retained native evidence; deferred OCR/vision are controlled by authorization flags, not these legacy switches. table_summary_mode: none (no summaries), structural (structure metadata), extractive (source-grounded separate searchable summary chunks in multilingual_v1 plus metadata). Chart/image descriptions are selected-page qualitative visual_model chunks; there is no independent chart-only on/off switch or exact chart-digitization guarantee. Disabling vision blocks documents requiring it. Optional LLM table narrative enrichment is separate and bounded; enable ENRICHMENT.enabled/table_summaries and explicitly run python production.py enrich --doc-id DOC_ID --apply for one document. Not automatic bulk enrichment; review candidates remain metadata.

Define document/chunk metadata in the YAML, not Python. Example to merge into metadata.document:

```yaml
sponsor_name:
  method: label
  label: Sponsor
  type: string
  enabled: true
  required: false
  first_pages: 25
  match_policy: unique
```

Missing/conflicting optional values are not invented; use metadata_evidence for page/offset when available. New fields live in JSONB without schema migration. The fixed named projections in multilingual_v1 are listed in the architecture guide.

## 2. Start the pipeline

```bash
python source_check.py --sample 1000 --head 3
python production.py plan
python production.py preflight --before-init
python production.py init --apply
python production.py preflight
```

source_check is for PostgreSQL inventory: bounded read-only validation and HEAD checks, no downloads or destination writes. Increase sample if valid records are sparse. Remote preflight does not exercise every S3 object or provider. Stop if validation fails. The launcher repeats init and run preflight.

| Command | Workload |
|---|---|
| bash start.sh --ingest | Download, capture, deferred OCR/vision, chunk, metadata, publish |
| bash start.sh --status | Managed ingestion process status (not DB coverage) |
| bash start.sh --stop | Request cooperative stop; drain admitted work, no automatic force |
| bash start.sh --restart | Gracefully stop, then start/resume in the foreground |
| bash start.sh --force-stop | Explicit emergency termination of verified ingestion session only |
| bash start.sh --translate | Finite English-target backfill of published pending documents |
| bash start.sh --translate --retry-failed | Include failed translation jobs |
| bash start.sh --embed | Continuous current-profile embedding watcher (15 s default) |
| bash start.sh --embed --once | Finite embedding run |
| bash start.sh --translate --embed | Translation followed by finite embeddings if translation succeeds |

Same config for all commands; no translation proof file needed. Start native ingestion now, then run embeddings concurrently if multilingual search is required. For English-only retrieval, translate intended documents before embeddings to avoid re-embedding changed text; repeat finite translation for later publications. Translation preserves native_text/IDs; changed chunk_text clears vector and note. Provider failure leaves prior publication intact. Query embedding model/dimensions must match indexed vectors.

```bash
nohup bash start.sh --ingest > ingestion.log 2>&1 < /dev/null &
tail -f ingestion.log
python production.py status
```

For the managed multilingual streaming launcher, stop/resume with `bash start.sh --stop` and `bash start.sh --ingest` (or `--restart`). The default graceful wait is 1,800 seconds; `INGEST_STOP_TIMEOUT_SECONDS=0 bash start.sh --stop` requests stop without waiting. Timeout never escalates automatically. A deliberate partial run reports exit 75 if no other error occurred. An older already-running launcher has no managed state and must exit before using these controls. See [operations](docs/OPERATIONS.md) for restart, disk and receipt diagnostics, demo queries and qualification. The original S3 objects are never removed by temporary cleanup. Do not delete active evidence or database tables to restart.

## 3. Existing structured-table embeddings (no document processing)

The supported generic runtime accepts one text/varchar input column and one vector destination column per profile, with a unique non-null single-column row ID. Tables can differ within the configured PostgreSQL database. It does not yet implement profile-native multiple input columns or joins. Use separate profiles and destination vector columns for different combinations. A DBA-approved generated text column is an optional workaround, not a requirement for standard ingestion. For example, with text source columns:

```sql
ALTER TABLE clinical.clinical_studies
ADD COLUMN embedding_text text GENERATED ALWAYS AS (
  'Study Title: ' || COALESCE(study_title, '') ||
  E'\nIndication: ' || COALESCE(indication, '') ||
  E'\nDescription: ' || COALESCE(study_description, '')
) STORED;
```

Ensure the vector column exists with the agreed dimension and unique indexed ID. Do not alter upstream tables without owner approval. Example profiles/clinical_studies_embedding.json (use actual quotas/model/dimensions):

```json
{
  "name": "clinical_studies_embedding",
  "version": 1,
  "existing_chunks": {
    "schema": "clinical",
    "table": "clinical_studies",
    "id_column": "study_id",
    "text_column": "embedding_text",
    "vector_column": "study_vector"
  },
  "embedding": {
    "enabled": true,
    "reuse_existing": true,
    "dimensions": 1536,
    "batch_size": 128,
    "batch_tokens": 24000,
    "rpm": 30,
    "tpm": 750000,
    "max_attempts": 5,
    "timeout_seconds": 90,
    "lease_seconds": 300
  }
}
```

```bash
python main.py --embed-existing --profile profiles/clinical_studies_embedding.json --doc-workers 4 --dry-run
python main.py --embed-existing --profile profiles/clinical_studies_embedding.json --doc-workers 4 --max-files 1000
python main.py --embed-existing --profile profiles/clinical_studies_embedding.json --doc-workers 4
```

Last command is uncapped. Run only with approved credentials and quotas; legacy main.py entry point is separate from production.py's authorization checks. Optional --retry-embed-failures and --rescan-embeddings after investigating failure or new input. reuse_existing skips non-null vectors; source updates require an explicit invalidation/re-embedding policy and rescan. Do not mix models in one vector column. Avoid concurrent jobs writing the same vector column. The proposed direct input_columns composition with stale-vector detection is future work, not implemented.

## 4. Scale and quality

S3 GET threads, capture processes, finishing threads and independent vector workers are bounded. A 600k inventory is streamed, not stored in an in-memory queue. Keep capture and finish concurrency constrained by disk, memory, DB connections and provider quotas; a 4,000-page PDF is not equivalent to a small PDF. Multi-host static shards require shared semantic config, separate local storage, distinct shard_index (0..shard_count-1), and budgeted provider/DB quotas. Each host scans the inventory; sharding is not dynamic load balancing. Confirm real successful pages/minute and output fidelity on representative samples before promising capacity. See [architecture](docs/ARCHITECTURE.md) for the exact final schema and limitations.


## Metadata-only extensions and historical backfill

Do not modify the active ingestion policy just to add retrieval metadata: changing that policy changes its fingerprint. Use the independent, additive JSON rule profile `profiles/metadata_identifiers.example.json` and `metadata_refresh.py` for already-published `multilingual_v1` documents, including documents published by later ingestion runs.

```bash
cp profiles/metadata_identifiers.example.json profiles/metadata_identifiers.json
python -m unittest discover -s tests -p test_metadata_refresh.py -v

# Preview an approved completed document (values may be sensitive).
python metadata_refresh.py --profile profiles/metadata_identifiers.json --doc-id DOC_ID --show-values

# Apply to one verified document; then qualify a small batch.
python metadata_refresh.py --profile profiles/metadata_identifiers.json --doc-id DOC_ID --apply
python metadata_refresh.py --profile profiles/metadata_identifiers.json --all-docs --max-docs 10 --apply

# All remaining eligible publications; no document-count cap.
python metadata_refresh.py --profile profiles/metadata_identifiers.json --all-docs --max-docs 0 --apply
```

Uses the existing config.ini, PostgreSQL page and chunk tables and publication/profile checks. No SQL DDL, new tables, S3 downloads, PDF rendering, OCR/vision calls, translation calls or embedding writes. The command is preview-only unless --apply is supplied. It uses document transactions, keyset pagination and existing advisory locks; a busy document is reported for later retry. Rerun the same command to process unfinished/new publications or changed rules; already completed matching profile/source markers are skipped. --force recomputes even matching markers. --after-doc-id can explicitly advance past a problematic document; rerun from the beginning to revisit it. Results are per-document JSON lines and a summary; FAILED/BUSY produce a nonzero exit. A systemic database error stops safely; committed document updates remain.

Rule sections: document and chunk; method regex or label; match_policy all (array of distinct values), unique (scalar only if one distinct capture tuple), first (first in scan order: native PDF pages before eligible OCR chunks). Omit first_pages for all persisted native PDF pages and eligible OCR chunks; DOCX uses published native logical chunks, so page-limited document rules do not apply to DOCX. Use groups for named paired regex captures, e.g. {"type":1,"number":2}; all preserves complete application pairs. Rules collect mentions, not verified primary identity or inferred study associations. One evidence occurrence per distinct value is retained, with page/offset or logical chunk locator and OCR provenance. Derived visual-model/table-summary chunks and translations are not extraction sources. OCR is unverified transcription; matches split across chunks/pages or not covered by configured patterns can be missed. No source reconstruction or new AI semantic extraction is performed.

Default distinct-value limit is 256 per rule; max_metadata_bytes defaults to 65536 per document result and individual chunk result. Exceeding a limit fails the document transaction, never silently truncates. Qualify profiles and DB write load on a small batch. Results are duplicated per chunk according to the existing data contract; avoid excessively broad rules.

Output namespaces (example profile name regulatory_identifiers):
- document_metadata.metadata_extensions.regulatory_identifiers: document-level values
- chunk_metadata.metadata_extensions.regulatory_identifiers: local values and evidence
- metadata_evidence.metadata_extensions.regulatory_identifiers: document evidence, independent rule fingerprint and source publication marker

Existing scalar generated columns, profile_hash, ingestion checkpoint, native_text, chunk_text and chunk_vector remain unchanged. For fields with multiple source values use match_policy=all in this existing extension path; retain paired identifiers together and evidence per distinct value. Never overload scalar columns with comma-separated lists or JSON arrays. The retrieval team can use JSONB predicates on the existing fields without a physical schema change. Profile names are namespaces; distinct names coexist and updating the same name replaces only that namespace. New fields are JSONB keys, not physical columns. If required, project them in SELECT queries; physical columns and indexes are separate DBA decisions. No automatic changes to embeddings or primary metadata fields. The backfill is a separate workload, not an inline ingestion hook.

```sql
SELECT DISTINCT doc_id, document_metadata #> '{metadata_extensions,regulatory_identifiers,protocol_numbers}' AS protocol_numbers
FROM regulatory.regulatory_chunks
WHERE document_metadata #> '{metadata_extensions,regulatory_identifiers,protocol_numbers}' ? 'ABC-2026-002';
```

Replace schema/table/identifier with your configured values. New documents should be refreshed after publication using the same command. Start with preview and a small applied batch; live PostgreSQL execution has not yet been qualified for this extension. Regression tests use synthetic pages and mocked DB boundaries.


## Automatic Linux capacity sizing and recovery

Multilingual production `run`, `init`, `plan` and `preflight` now automatically derive the native CPU process budget from visible physical core topology, CPU affinity, cgroup CPU quota and effective memory capacity. No existing profile or table changes are required. The old batch worker number and fixed GiB guard thresholds are replaced by the automatic budget in memory only; explicit manual operation is available.

```ini
[DEPLOYMENT]
auto_tune = true
auto_worker_cap = 32
```

Both settings are optional defaults. Use `auto_tune = false` to restore the previous fixed operational settings. The native process budget is capped at 32 by default and can be lowered; the bootstrap memory allowance is 2 GiB per slot with a 15% reserve (minimum 1 GiB). The existing overlap reader reservations reduce actual native capture slots. Start at one capture admission and increase gradually when CPU and memory recover. Memory stop/resume thresholds derive from effective memory capacity (15% and 25%, with minimum reserve/hysteresis). A very large document can exceed the bootstrap estimate; resource admission is not a hard memory allocator.

Existing network, finishing, materialization, provider and DB connection settings remain ceilings, not automatically increased authorization. The planner lowers download/finishing/materialization ceilings for smaller hosts. It leaves OCR/vision reader and provider execution settings unchanged. Logical CPUs sharing a physical core do not each get a full capture slot when topology is available. Cgroup v1/v2 visible CPU and memory limits are considered; v2 additionally samples quota-relative CPU utilization. Hidden ancestor limits and guest-reported topology can limit detection. In manual mode the existing guard is used.

```bash
python production.py plan
python production.py preflight
python -m unittest discover -s tests -p test_adaptive_resources.py -v
nohup bash start.sh --ingest >> ingestion.log 2>&1 < /dev/null &
bash start.sh --status
tail -f ingestion.log
```

Inspect `resource_plan` in plan/preflight and `adaptive admission` / `guard_metrics` in ingestion logs for effective cores, memory headroom, thresholds and actual admission limit. The supervisor restarts explicitly classified transient failures (exit 76), including source admission timeout and selected source/SQLSTATE errors, up to five retries by default with 60, 120, 240, 480, 900 second delays. It keeps the existing lock, refuses restart if previous children remain, and resumes existing checkpoints. Override via `INGEST_RESTART_MAX_ATTEMPTS`, `INGEST_RESTART_INITIAL_SECONDS`, `INGEST_RESTART_MAX_SECONDS` (zero attempts disables). Generic exit 1, configuration errors, terminal OCR asset failures and intentional stop (75) are not automatically retried. Stop during backoff cancels the next attempt. Retries are bounded; permanent pressure still requires operator action. This is process-level recovery, not automatic host reboot or dynamic cross-server shard takeover.

No changes to semantic profiles, persisted fingerprints, database tables, source content, rendering DPI or quality gates. The 2 GiB bootstrap estimate and worker scaling require real large-document load qualification; they do not guarantee optimal throughput or eliminate OOM risk.

### Native interactive form qualification

Candidate option: `[DEPLOYMENT] capture_form_widgets = true` (default false). Preserves existing native element and retrieval schema; no DDL. Qualify source states and retrieval first: the option changes native capture identity and can require controlled recapture/republication. Not a flattened/scanned checkbox recognizer. See [production qualification](docs/PRODUCTION_QUALIFICATION.md) for limitations and real-source benchmark results.
