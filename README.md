# chunk_vectors — multilingual regulatory document ingestion

One final retrieval table. Optional translation. Optional embeddings.
One local `config.ini` and a single launcher. PostgreSQL + pgvector; no extra
service, broker or translation staging table for new ingestion. Uncapped recursive
PDF/DOCX intake streams directly into existing extraction and finishing pools.

## Production quick start: PostgreSQL inventory to S3

Use one local config.ini; do not create an upstream SQL view or add columns.
Choose the existing schema, table and path column. Full object paths work
without a separate filename or row ID.

```ini
[PATHS]
source_type = postgres

[POSTGRES_SOURCE]
schema = your_source_schema
table = your_inventory_table
path_column = your_object_path_column
filename_column =
row_id_column =
path_mode = bucket_key
fetch_size = 1000
```

| Value in path column | path_mode | filename_column |
| --- | --- | --- |
| /example-bucket/landing/report.pdf | bucket_key | Optional |
| example-bucket/landing/report.pdf | bucket_key | Optional |
| s3://example-bucket/landing/report.pdf | uri | Optional |
| s3://example-bucket/landing (directory prefix) | prefix | Required |

For bucket_key, only the optional leading slash before the bucket is removed;
the bucket and key come from each row, not hardcoded configuration. Full object
paths determine the actual format. A missing, extensionless or incompatible
optional filename falls back to the key basename. A matching supplied filename
is used for display; an upstream reference value is retained for traceability.
row_id_column is optional and must refer to an existing column if set.
The canonical S3 URI determines document identity; duplicate references do not
require duplicate document ingestion. Keep [S3] bucket/prefix blank for
PostgreSQL full-object-path inventory unless needed by a different mode.

### Validate source access before starting the full inventory

```bash
python source_check.py --sample 1000 --head 3
python production.py plan
python production.py preflight --before-init
python production.py init --apply
python production.py preflight
bash start.sh --ingest
```

The source check samples a bounded number of rows through a read-only cursor,
reports format/error counts and HEAD-checks a few eligible objects with the
configured S3 credentials. No object downloads or destination writes. A sample
without eligible rows is not proof the entire inventory has none; increase
sample size or investigate the source. A successful HEAD is not extraction QA.

### One configuration for all workloads

Merge these keys into the existing INI; do not replace the rest of the file.
Set authorizations true only for approved providers and storage. Configure
the actual endpoints, credentials, model aliases, quotas and directories.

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
```

In the YAML selected by DEPLOYMENT.policy, merge these values:

```yaml
extraction:
  worker_backend: processes
  visual_processing: preserve_defer
  empty_table_policy: preserve_defer
  capture_rich_text: true
  capture_table_structure: true
  ocr_enabled: false
  table_summaries_enabled: false
  chart_descriptions_enabled: false
chunking:
  strategy: toc_then_semantic
  boundary_mode: semantic_v2
  table_row_mode: rows
  table_summary_mode: extractive
  table_continuation: conservative
```

The false extraction flags disable only legacy inline AI. Deferred OCR and
visual interpretation run through the authorized finishing stage; setting
authorized_visual_llm=false is not a safe chart-only switch: required visual
enrichment will block publication. Table summary modes: none, structural,
extractive. In multilingual_v1, extractive summaries become separate searchable
table_summary chunks linked to source tables, as well as summary metadata.
OCR and visual descriptions are separately labeled, page-linked chunks;
visual observations are not independently verified source facts. No guaranteed
chart-only label or numeric chart reconstruction. Optional [ENRICHMENT]
enabled/table_summaries remain false for bulk ingest; enabling both permits
explicit one-document enrich --doc-id ... --apply, not automatic bulk LLM
table summarization. Translation proof is optional; leave it empty.

### Concurrency and large inventories

Discovery uses a read-only server-side PostgreSQL cursor (fetch_size).
The discovery coordinator admits only eligible rows to the bounded parallel
download and process pools. S3.download_workers limits concurrent GETs;
the batch profile workers/resource_guard and reserved enrichment readers
bound capture processes. DEPLOYMENT.finish_workers and
finish_materialize_workers bound finishing. PostgreSQL HEAD admission,
checkpoint lookups and per-reference durable receipts are coordinated
serially; invalid rows never occupy capture workers. The active pipeline
has a bounded window, not a 600,000-row in-memory queue.

If discovered=processed, successful=0, active=0, and downloaded_bytes=0,
inspect outcomes. UNSUPPORTED_FORMAT and EMPTY_SOURCE_PATH mean the records
were rejected before download; verify path_mode, path_column and filename
configuration with source_check.py. processed counts accounted rows, not
successful ingestion. After correcting configuration restart the same launcher;
no need to delete destination tables or reset all successful documents.

For a large inventory, measure real successful docs/pages/minute and
provider latency, not discovery counts. A 600k inventory may include
unsupported formats, nulls, duplicate references and documents with very
different page counts. Run multiple hosts only with distinct shard_index
values and a common shard_count, identical processing and model profiles,
separate local evidence/receipt/spool directories, and allocated DB/API quotas.
Static sharding does not dynamically rebalance or automatically take over a
failed host. Every host still reads the inventory; HEAD/admission and durable
receipt writes may limit throughput. Do not claim a throughput SLA until a
representative full-document test has passed.

## Start

```ini
[PIPELINE]
enable_translation = false
enable_embeddings = false
```

```bash
./start.sh                      # ingest all eligible PDF/DOCX files under the root
./start.sh --translate          # optional translation from existing final chunks
./start.sh --embed              # independent continuous fast embedding workers
./start.sh --embed --once       # finite fast embedding backfill
./start.sh --translate --embed  # translation, then finite embedding backfill
```

No configuration edits between standalone stages. CLI overrides only its own
execution flag; provider authorizations and credentials are not overridden.
Translation failure leaves existing native retrieval intact. No extra disposal
approval prompt or external policy ticket. The launcher automatically removes
verified temporary evidence after text publication, using the configured
capture policy's internal audit identifier. Originals are never deleted.
Unresolved capture evidence is retained for scoped recovery; do not delete it
blindly.

All four inline flag combinations are supported:

| Translation | Embeddings | Final chunks | Vector input |
| --- | --- | --- | --- |
| false | false | Native/derived text | Not generated |
| false | true | Native/derived text | Native/derived text |
| true | false | Native + English-target text | Not generated |
| true | true | Native + English-target text | English-target text |

## Final retrieval schema (multilingual_v1)

| Column | Meaning |
| --- | --- |
| native_text | Original source-language extracted or OCR-transcribed text; NULL for derived/model descriptions |
| english_text | Nullable generated column exposing English-target output only after translation; never populated with unclassified foreign text |
| chunk_text | Nonempty retrieval text: native/derived initially, English-target when translated |
| chunk_vector | Optional embedding of current chunk_text |
| protocol_number, application_type, application_number, indication_code, document_title, report_date, study_identifier | Named generated columns from authoritative JSONB metadata |
| document_metadata, chunk_metadata, metadata_evidence | Configured metadata, structural links, source provenance, translation state |
| doc_id, chunk_id, chunk_index, file_name, page_start, page_end, section_title, headers | Stable IDs and locators |

BM25, lexical search and vectorless RAG can use chunk_text immediately. Native
language search can use native_text. An English-only consumer must filter on
english_text IS NOT NULL. The language of untranslated source text is not
guessed. A provider English-target response is not an independent scientific
accuracy certification. Stored generated columns make metadata easily visible;
translated English text is duplicated as a stored projection (storage tradeoff).

Translation backfill reads the final table, preserves native text, IDs and
metadata, and updates a document atomically. Vectors remain valid when text is
unchanged; changed input clears the vector so the fast embedding runtime can
rediscover it. The companion existing _status table tracks translation_state
(PENDING, COMPLETE, FAILED). No new staging rows or queue for the new contract.
Translation backfill is finite (materialize_max_docs); use --retry-failed
explicitly after investigating provider failures. Combined mode stops on a
failed translation. Independent embedding remains available even if translation
never runs.

### Metadata and tables

Edit metadata rules in the active YAML selected by DEPLOYMENT.policy. Explicit
protocol/study identifiers must contain a digit and match a label boundary;
prose such as "Protocol Number and title" cannot become an identifier.
Conflicting document identifiers are omitted, not guessed. Missing optional
values are NULL; alphabetic-only identifiers and unsupported labels may require
a source-specific rule. Application type/number use paired matches; indication
codes use explicit allowed labels. Source-language metadata is preserved, not
invented from file names. Metadata evidence records page/offset where available.

The original main branch appends optional GPT table prose. This branch instead
appends source-linked **extractive table summary chunks** from the existing
table-continuity logic (chunking.table_summary_mode: extractive); original
table cells and raw chunks are unchanged. Summaries include bounded source
row samples and structural facts, not inferred trends or clinical conclusions.
They are searchable in chunk_text, with native_text NULL and explicit
source_kind=table_summary. No extra LLM call is required. Unstructured
physical tables are not asserted to have a verified logical grid.

## Configuration files

Merge settings into your existing local config, never overwrite credentials.
No corpus-size limit, no required inventory, no directory subdivision. Leave
`DEPLOYMENT.inventory` empty for recursive root discovery. Legacy `max_documents`
keys are ignored; remove them at your convenience. Worker budgets, per-document
safety limits, provider quotas and disk-space reserves still apply. Enable
`RETENTION.authorized_docx_derivatives` when DOCX derivative storage is permitted.
The source, evidence and receipt directories must exist and be separate.

| File | Settings |
| --- | --- |
| [config.ini.example](config.ini.example), [config.pilot.ini.example](config.pilot.ini.example) | PostgreSQL tables, paths, execution switches, provider credentials/authorizations, translation quota, stage workers |
| [profiles/deployment_policy.pilot.yml](profiles/deployment_policy.pilot.yml) | Native parser/chunking, metadata, extractive summaries, OCR and embedding limits |
| [profiles/deployment_policy.example.yml](profiles/deployment_policy.example.yml) | General processing defaults |
| Active batch_profile JSON (e.g. [profiles/retention_batch_pilot.json](profiles/retention_batch_pilot.json)) | workers, staging_min_free_gib, resource guard |
| Active visual evidence JSON | 300 DPI, lossless PNG and selection settings |
| Active visual enrichment execution JSON | Visual workers, RPM, TPM |
| Active visual model JSON | Model/prompt identity; preserve qualified settings |

Keep current bench03 worker and quota settings. The benchmark used native
budget 8, finish4/materialize2, shared OCR/visual, visual12/120 RPM/1.2M TPM,
translation8/120 RPM, embeddings12 and 10 GiB storage reserve. Actual provider
allocations must match deployment. Set translation_english_proof empty for
cold-start comparison; approved exact-match proof reuse remains supported.
Do not turn on experimental local language routing to accelerate cold sets.
Enable configured OCR/visual permissions and translation/embedding provider
permissions for stages you will use. No changes to credentials by launcher.

All hosts must use the same native and retrieval table names, semantic policy
and embedding model. Use separate local checkouts/configs. Local shell locks
protect against duplicate launchers in a checkout; do not run competing
ingestion writers against the same assigned source or evidence root.

## Installation and startup

```bash
python -m pip install -r requirements.txt
python -m pip check
./start.sh
```

The launcher initializes/verifies the configured PostgreSQL relations, checks a
bounded source sample, validates storage and starts recursive discovery. It does
not perform a full corpus census first or create an inventory. To obtain a
separate read-only full census, use `python production.py census`.

Configure the source root once (all nested directories feed the same dataset):

```ini
[DEPLOYMENT]
source_root = /path/to/regulatory/documents
inventory =
```

Case-insensitive PDF and DOCX extensions are supported. Symlinks and nonregular
entries are excluded. Traversal order is filesystem order, not guaranteed
alphabetical. The in-flight window is capture workers plus finishing workers;
the adaptive resource guard can reduce capture admission. Overlap reserves
reader processes from the configured worker budget; if overlap is disabled or
cannot reserve readers, bounded capture/finish waves are used. The window is
not a total-document limit. Unreadable/corrupt documents get failure receipts;
unreadable directories are reported separately as discovery errors.

Rerun the same `./start.sh` after interruption or after adding files. Existing
PostgreSQL publication checkpoints are checked against source-byte SHA-256,
retrieval and extraction semantics, and row/page coverage. Current publications
skip capture and provider calls; new or changed files are ingested. Unchanged
native chunks can be translated later without recapture. Source path identity
is stable for the same absolute path; moving/renaming a file creates a new
identity and does not automatically delete the old publication. Source files
are never deleted. Keep assignments stable while a run is active.

All new publications include `document_metadata->>'source_relative_path'`
and the actual source `file_path` (including for DOCX). Native PDF page and DOCX
logical span citations are preserved. Successful documents are committed and
temporary evidence is reclaimed during the run. A small local ownership journal
under the receipt directory protects content-addressed captures shared by
duplicate-byte documents and survives restarts. Keep the evidence and receipt
roots paired. Failed/unresolved or unknown older captures are retained;
they are not automatically purged. Disk pressure can defer admission until
active work frees space, or fail remaining admissions when no safe progress is
possible. DOCX logical text is indexed; existing DOCX visual/chart/review
limitations are reported as review-required, and evidence retained.

The final JSON report includes discovered, processed (accounted for), successful,
skipped, failed and discovery-error counts, with PDF/DOCX breakdown, observed
in-flight peak, and incremental cleanup outcomes. A nonzero exit means some
eligible work failed or discovery was incomplete, even if other documents were
published. The shell writes logs/ingest-*/console.log and result.txt. The
compatibility start_ingestion.sh uses the same launcher and local lock.

Optional manual commands:

```bash
python production.py plan
python production.py status
python production.py preflight --before-init
python production.py init --apply
python production.py run --apply
python production.py --translate --apply
python production.py --embed --apply --watch 15
python production.py --embed --apply
python production.py --translate --embed --apply
```

Set EMBED_WATCH_SECONDS if needed for continuous shell mode (default 15).
Translation/embedding do not scan PDFs. Use ./start.sh --translate --retry-failed
to retry failed translations. Stop continuous embedding watch before finite
rescan/retry of the same job.

## Existing bench03: recover without rerendering the PDFs

The previous benchmark staged 13 documents in old _trans_rows/_trans_docs
tables. That data is not lost but belongs to the obsolete English-first
contract. Do NOT point the new schema at populated old retrieval tables or
drop the staged data. Changed metadata/summary semantics require a new final
destination table. Keep the existing native bench03 table, same source
and capture settings, same retained evidence root and original receipt.

Change only the final chunk table name to a new unused name, merge the updated
metadata rules into the active YAML, and use the default multilingual_v1
contract (remove any explicit legacy text_contract override).
Set translation/embedding false for native-only recovery.

```bash
python production.py init --apply
python -u production.py finish --apply --receipt "$RECEIPT"
python production.py status
python production.py dispose-text --apply --receipt "$RECEIPT" --confirm-no-active-readers
```

Use the exact original bench03 capture receipt. Finish reuses native pages and
valid OCR/visual caches, rematerializes chunks/metadata only; missing/invalid
caches may require provider recovery. No rerendering/recapture in finish.
Keep the original old tables until the new result is verified. Use the historical finish/dispose-text path for old untracked captures. Legacy english_v1 is retained
only for historical compatibility and requires its original profile and
original cleanup reference. For new sources use the compatible native-first target and a dedicated evidence
root; the streaming launcher can resume with its own retained evidence.

## Streaming regression validation

Application revision `587965e`: [PostgreSQL integration and Linux/Windows unit tests](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46341556732) passed (37 production tests).
The actual PostgreSQL streaming test processed nested mixed-case PDF/DOCX
files, isolated a corrupt PDF, skipped three completed documents on replay,
then added a file and replaced a changed source without duplicating rows.
A separate census regression traversed 123 eligible files across 20 nested
directories with the obsolete cap set to 1. Durable shared-owner cleanup
and unknown-evidence retention were tested. [Embedding regression](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46341314804)
passed on the same application code. No live enterprise-corpus throughput
or abrupt-kill stress certification is claimed. Existing rows predating the
stream checkpoint may require one-time reconciliation.

## Verification

```sql
SELECT DISTINCT doc_id, file_name, protocol_number, application_type,
       application_number, indication_code, document_title, report_date
FROM multilingual.regulatory_chunks_bench04;
```

Use your actual table name. A NULL value means not found under configured
rules, not proof that the source lacks it. Query chunk_text for retrieval and
check source_kind when distinguishing derived observations from transcription.

Bench03 server reported 13/13 captured and staged, 2412.98s wall, but old
contract did not publish final retrieval without translation. Do not call
that an end-to-end benchmark. Native-first application tests use disposable
PostgreSQL and mocked provider responses. Public regulatory PDF validation
repeated at final application revision 8fa2737: FDA SCR-016 (78 physical pages, 280 chunks, 91 summary chunks),
FDA SCR-012 (85 pages, 352 chunks, 98 summary chunks), both correct protocol
numbers. [Public test log](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46331296111/job/141561477079).
[Main/PG tests](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46331296123)
and [embedding tests](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46331296259)
passed, including all 34 production tests and native-first publication,
embedding, translation failure preservation, disposal and re-embedding.
Rich unit/public metadata passed; FDA MedWatch external download failed
HTTP404, remaining public fixtures were in progress. No private metadata
values or live-provider semantic accuracy independently verified. Visual numeric corrective-call amplification remains outstanding;
do not claim performance SLA or full-fleet qualification from public tests.
See [current checkpoint](docs/PIPELINE_PROJECT_STATE.md).

## Further reference

- [Evidence retention](docs/SOURCE_EVIDENCE_RETENTION.md)
- [Fast embeddings](docs/FAST_EMBEDDINGS.md)
- [Server runbook](docs/SERVER_PILOT_RUNBOOK.md)
- [Prior detailed README (historical)](https://github.com/dhanumjayasaggurthi/chunk_vectors/blob/94756ac47f620859cbd426402f36ca2d7814fa9b/README.md)


## Unified source ingestion (candidate branch — qualification required)

Set `[PATHS] source_type = nas | s3 | postgres` in the same local `config.ini`.
NAS uses `docs_root` or `DEPLOYMENT.source_root`. S3 uses the existing
`[S3]` bucket/prefix and authentication settings. PostgreSQL uses
`[POSTGRES_SOURCE]` schema/table/path_column/filename_column/path_mode;
`uri` means complete S3 URI, `bucket_key` means /bucket/key or bucket/key,
and `prefix` appends a required filename. In full-object modes the filename
column is optional. An optional row_id_column provides stable upstream identity. Optional source connection
settings override the destination connection; the inventory cursor is read-only.

See [unified source runbook](docs/UNIFIED_SOURCE_INGESTION.md) for exact configuration,
permissions, recovery and release limitations. Existing explicit destination
names take precedence over folder-derived `native_pages_<folder>` and
`doc_chunks_<folder>`. Do not deploy this candidate before acceptance.
