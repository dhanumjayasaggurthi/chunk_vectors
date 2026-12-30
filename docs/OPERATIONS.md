# Operations, recovery and demo runbook

## 2026-12-30 isolated quality candidate

Keep current live INI and destination intact; copy `config.production.ini.example` into a separate checkout's local INI and supply actual credentials, source paths/columns, writable distinct evidence/receipt/spool paths, authorized storage/provider switches and approved quotas. Use `profiles/deployment_policy.production.yml`, `profiles/retention_batch.production.json`, `profiles/visual_evidence.production.json`, `profiles/visual_enrichment.production.json`, `profiles/visual_enrichment_execution.production.json`, and `profiles/docx_evidence_example.json`. Preserve exact original source identity and use a separate schema/folder, e.g. `nipocalimab_v3`; never migrate in-place by changing profile fingerprint. Verify actual source paths use `bucket_key` for bucket/key (including the accepted initial slash format), `uri` for s3:// URI, and [PATHS] source_type=postgres when reading the inventory table. Do not enable provider calls without explicit authorization.

Run `python production.py plan` and `python production.py preflight --before-init` on the isolated destination; validate the plan, capture limits, storage and source sample. Use approved limited source inventory and `nohup bash start.sh --ingest > logs/ingestion_quality.log 2>&1 < /dev/null &`, `bash start.sh --status`, and `tail -F logs/ingestion_quality.log`. The managed stop command is `bash start.sh --stop`; never use kill -9 or truncate published data to restart. A real cloud-provider and database pilot must pass prior to full production rollout. Keep the OCR and visual error/review queues. Native source cell evidence is authoritative, OCR word polygons are provider observations, and DOCX logical pages are null by design until a renderer is independently qualified. Review-required DOCX native cell projections are not accepted final output; do not index reviewed/partial rows indiscriminately.

Standalone embeddings: `profiles/regulatory_accepted_embeddings.example.json` is a separate disabled template for a curated, fully accepted chunk destination only (1536 dimensions, existing text-embedding-3-small, 30 RPM/750000 TPM, 128 requests' inputs per batch subject to 24000 tokens). The raw-table marker is excluded. It does not itself filter DOCX review-required or other incomplete source rows. Check existing rows, schema and dimension with `--dry-run`, then obtain explicit provider authorization before enabling and applying. Do not run against an unfiltered ingestion destination.


## Current approved isolated capture-only gate — 0abddf9 (2026-12-21)

[Actual pilot artifact](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50963488545/artifacts/17506524557) PASS: dedicated disposable PostgreSQL, four pinned public originals (159/159 pages), all evidence verified, one committed-work-page interruption resumed, replay zero rerenders, DB/evidence hashes unchanged, no outstanding work/errors. Local dedicated PostgreSQL and CI both pass. Do not use the CI test harness with a live database; it refuses non-pilot identity. No production writes, embeddings, provider calls, durable-storage proof or source purge. For real shadow capture, confirm operator-approved inventory, dedicated isolated schema/database and retained evidence/receipt paths; clone an explicit approved profile without changing defaults. Existing bounded capture command only with those approved paths: `python retention_batch.py --inventory APPROVED_INVENTORY --receipt ISOLATED_RECEIPT --profile ISOLATED_CAPTURE_PROFILE --docx-profile APPROVED_DOCX_PROFILE --batch-profile ISOLATED_BATCH_PROFILE --apply`. Verify each local capture, hashes and retained original; do not run finishing/publishing/disposal. [CFR](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50963488342/artifacts/17507153762) and [OCR reconciliation](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50963488342/artifacts/17506344194) opt-in diagnostics passed, not production provider/DB materialization gates. See [current checkpoint](PROJECT_STATUS.md) for blockers, exact scope and CI. Earlier runbook notes below are historical unless independently reaffirmed.

## Current native qualification action — no live writes

Use `python tests/public_chunk_preview.py --case balaton_soa --profile profiles/regulatory_strict_prose.example.yml --output-dir strict-chunk-preview` for the passing 145-page read-only original. [Actual final CI artifact](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50947243327/artifacts/17500528345), executable revision `260b56c`; verify manifest, independent glyph audit, note diagnostics, native/legacy row parity, raw exclusion and pending source regions. 709 rows, 17 grids, all four note and both wrapped-title oracles pass. Source/native glyph coverage is not OCR accuracy. Keep 14 vector-outline pages pending OCR and 3 redaction regions retained; don't publish unresolved visual values. See [PROJECT_STATUS.md](PROJECT_STATUS.md) for exact failed gates. The next real source operation may be isolated, capture-only shadow pilot only after explicit operator approval of source/destination/profile; do not initialize/alter schema, purge data, release chunks or invoke production embeddings. For provider/scale qualification use approved existing runbooks, receipts and original-source hashes; target 4,167 accepted docs/h over 48h, not one-PDF timing. No pilot or live writes occurred in this session.

Use the [README](../README.md) for setup and [architecture](ARCHITECTURE.md) for the final data contract. Do not treat old benchmark-specific values or proof files as production requirements.

## Startup and health

```bash
python source_check.py --sample 1000 --head 3
python production.py plan
python production.py preflight --before-init
python production.py init --apply
python production.py preflight
bash start.sh --ingest
python production.py status
```

For background use `nohup bash start.sh --ingest > ingestion.log 2>&1 < /dev/null &`. The launcher uses the existing local flock and writes `logs/ingest-*/console.log` and `result.txt`. Specify PY=$(python -c 'import sys; print(sys.executable)') if interpreter selection differs from active shell.

### Managed ingestion lifecycle (Linux)

```bash
bash start.sh --status
bash start.sh --stop
INGEST_STOP_TIMEOUT_SECONDS=0 bash start.sh --stop  # request only; nonzero while draining
INGEST_STOP_TIMEOUT_SECONDS=3600 bash start.sh --stop
nohup bash start.sh --restart > ingestion.log 2>&1 < /dev/null &
# Emergency only; requires kernel/Python pidfd support:
bash start.sh --force-stop
```

Managed ingestion launches in a dedicated session. The existing ingestion lock is inherited by the supervisor and coordinator. A private state file records boot ID, session leader identity and run directory; a separate control lock serializes lifecycle operations. A stop marker is scoped to one run and is not reused. Do not delete state or lock files to restart. Status reports RUNNING, DRAINING, stopped, or an identity/ownership error; `python production.py status` remains the separate database-coverage check.

For multilingual_v1 streaming ingestion, the stop request stops new source admission at cooperative boundaries, cancels queued downloads, waits for in-flight downloads to stop, releases only their spool reservations, and drains admitted capture/finishing work. Deferred lookahead rows are recorded as NOT_ADMITTED_STOP_REQUESTED / STOP_DEFERRED in the existing receipt without modifying an older successful source reference or releasing another active document's ownership. The partial-run summary reports stop_requested=true and discovery_complete=false; exit code 75 denotes intentional incomplete ingestion without other failures. Already committed publications remain current. Restart scans the inventory and skips verified publications with unchanged source/profile; it does not use a new cursor table. No schema or mandatory configuration changes.

Default graceful wait: 1800 seconds (0..86400 configurable through INGEST_STOP_TIMEOUT_SECONDS). Expiry does not kill any workers, and restart will not start another run until the previous one exits. Long provider calls, a blocked DB cursor/GET, or a hung process may delay cooperative stop. Legacy nonstreaming modes do not have the new admission stop hooks; overlapping optional embedding work may also take time to exit. Force-stop is an explicit emergency operation using verified Linux process identities and pidfds, and may leave interrupted work requiring checkpoint recovery. It does not target independent translation, embedding or metadata jobs. If process identity or pidfd support cannot be verified, the command refuses; do not bypass its checks. An old launcher already running before this upgrade lacks managed state; let it finish or use the previously approved operator procedure to stop it before starting the new launcher. Never force-reset a checkout with local changes or drop tables to resume.

Regression checks (stubbed provider/DB boundaries and real Linux subprocesses):

```bash
python -m unittest discover -s tests -p test_ingestion_control.py -v
python -m unittest discover -s tests -p test_streaming_resilience.py -v
```

| Symptom | Cause / action |
|---|---|
| pip cannot find pinned PyMuPDF | Use python -m pip with Python >=3.10; verify installed fitz.VersionBind against renderer; do not downgrade without qualification |
| Native table options or retained evidence requires preserve_defer | Use processes, preserve_defer, capture_table_structure=true, legacy inline OCR/chart/table summary flags=false, optional native table optimizations=false |
| Missing translation_proofs/*.json | Clear translation_english_proof; leave authorized_translation=true if approved for explicit translation |
| MODEL_DEPLOYMENT_MISMATCH | Match vision JSON model/deployment to approved Azure config |
| processed grows, successful=0, active=0, downloaded_bytes=0 | Source records rejected before admission. Check outcomes, path_mode, path column, optional filename; use source_check |
| EMPTY_SOURCE_PATH | Source value NULL/blank; correct inventory owner data |
| UNSUPPORTED_FORMAT | Unsupported key extension; full-object path determines format after current adapter fix |
| SOURCE_OBJECT_ACCESS_DENIED_OR_UNDISCLOSED | IAM/object access or existence ambiguous; validate permissions |
| disk keeps growing | Check evidence/spool/receipts, retention settings and completion status before modifying anything |
| source/processing hash mismatch | New source version or incompatible policy; use isolated destination for semantic changes and coordinate retrieval |

## Storage and retention

Downloaded source spool releases when capture is collected; rendered evidence is still needed through OCR/vision/materialization. With retain_capture_evidence=false, cleanup attempts managed evidence after verified publication/skip. With retain_failed_evidence=true, failures remain for retry. If both flags true, successful evidence remains too. Previous captures may be reclaimed on revisit; there is no immediate root-wide sweep. Ownership journals under receipts protect shared/failed/unmanaged captures. Restart required after config edit. Never remove active evidence, journals or receipts manually. Originals in S3 are not deleted. Do not conflate temporary cleanup with authorization to purge original documents. Persisted chunks are not a substitute for mandated source retention.

```bash
grep -E '^(retain_capture_evidence|retain_failed_evidence|root|receipt_dir|temp_dir|temp_max_bytes|preflight_min_free_gib|batch_profile)' config.ini
df -h
free -h
nproc
```

Inspect actual configured directories with du -sh. For the newest receipt (substitute configured path):

```bash
RECEIPT=$(ls -t receipts/*.jsonl | head -1)
tail -n 100 "$RECEIPT" | python -c '
import sys,json
from collections import Counter
c=Counter()
for l in sys.stdin:
    try:
        r=json.loads(l)
        c[(r.get("publication_status"),r.get("temporary_evidence"))]+=1
    except json.JSONDecodeError:
        pass
print(c)
'
```

REMOVED indicates managed cleanup; RETAINED_BY_POLICY means success retained; RETAINED_FOR_RETRY means failed retained; RETAINED_SHARED_OR_UNMANAGED means deletion blocked by ownership; NOT_TRACKED means no journal. Inspect cleanup failures. End-of-run temporary_downloads and disposal counters show reclaimed bytes. Disk growth while concurrent large documents are active is expected; persistent growth after successful completion is not. Disk budget must include expanded render evidence, downloads, failed evidence, logs and receipts. Soft floors can race; not hard quotas. Do not lower rendering fidelity to compensate for undersized disk.

## Admission recovery and worker crashes

Streaming admission uses `[S3] admission_timeout_seconds` as an uninterrupted **idle** resource-stall budget, not a deadline for productive capture or finishing. When admitted work is active, the coordinator waits and retries resource admission automatically. Idle stalls still stop the run safely rather than bypassing storage limits. `source admission WAITING` and `STALLED` log lines report the blocker, active and pending counts, disk/free/reserved bytes, storage floor, and resource-guard reason. A terminal idle stall records the admission reason in the existing receipt.

A crashed native capture process triggers a bounded retry using the existing download lease, evidence owner, and verified checkpoints. The optional `capture_crash_retries` integer in the existing batch profile defaults to 1 and accepts 0–3. Exhausted retries are recorded as document failures; a replacement pool can serve subsequent documents. No schema migration, extra table, or new mandatory configuration is needed. Source identity and processing fingerprints are unchanged.

Restart with the same configuration and existing receipt/evidence directories. Current verified publications are skipped. Preserve unfinished evidence until recovered; do not delete checkpoint tables. A permanently hung worker, host outage or prolonged database outage still requires operational intervention; this is not an end-to-end watchdog or a new durable retry queue.

Run the cloud/DB-free resilience tests:

```bash
python -m unittest discover -s tests -p test_streaming_resilience.py -v
```

## Concurrency and scaling

Tune [S3] download_workers/temp_max_bytes, [DEPLOYMENT] finish_workers/finish_materialize_workers/materialize_workers, active batch JSON workers/resource_guard/staging_min_free_gib/document_timeout_seconds/pool_recycle_documents, vision execution JSON workers/rpm/tpm and embedding quotas. Example 8 capture-budget processes, 4 finishing docs, 4 GET threads and 1 materializer are starting settings only; reserved readers reduce effective native workers. On small disks reduce worker budget and download concurrency; adjust resource guard initial_workers consistently. Shared database connection pool must satisfy preflight. One large PDF can exceed the available disk regardless of concurrency.

For N hosts, use common shard_count=N, shard_index=0..N-1, separate local evidence/spool/receipts and the same destination/model/policy. Each host independently reads source inventory; no automatic shard takeover. Budget database connections and global provider quotas: visual/translation local limiters are per coordinator, while embedding runtime uses shared DB quota for a deployment. Do not multiply approved provider RPM by host count.

## Recovery commands (approved scope only)

```bash
python production.py status
python production.py ocr-status
python production.py visual-plan --doc-id DOC_ID
python production.py visual-probe --doc-id DOC_ID
python production.py completion-audit --receipt RECEIPT_PATH --doc-id DOC_ID
```

Read-only status is manifest/queue coverage, not semantic accuracy. visual-probe without --apply previews; --apply invokes the approved provider for selected retained evidence. completion-audit requires one unambiguous full document ID and receipt under configured receipt root; the default audit also considers vector proof. For scoped verified capture recovery, with ingestion stopped and evidence retained, use python production.py finish --apply --receipt RECEIPT_PATH --doc-id FULL_PDF_DOC_ID (one matching LOCAL_CAPTURE_VERIFIED record, not every streaming receipt is eligible). Prefer normal restart for remote inventories; inspect error codes first. Never bypass evidence gates or reset terminal failures indiscriminately. Standalone dispose-text/dispose-resume are restricted recovery operations requiring full original receipt, no active readers and approved policy; use documented CLI help and approved retention procedure, not as bulk directory deletion.

Translation retry: bash start.sh --translate --retry-failed. Embedding preview: python production.py embed-preview. Finite embedding retry: python production.py embed --apply --retry-failed (do not run competing watcher). Existing-table CLI retry/rescan: python main.py --embed-existing --profile PROFILE --doc-workers 4 --retry-embed-failures --rescan-embeddings. A non-null stale vector is not automatically detected for arbitrary mutable text columns; explicit invalidation/rescan policy required. Oversized inputs fail rather than silently truncate in fast runtime.

## Dashboard

```bash
bash start_dashboard.sh
tail -f dashboard.log
```

Dashboard binds 127.0.0.1:8501 by default, independent of workers. Access via approved SSH tunnel: ssh -N -L 8501:127.0.0.1:8501 USER@HOST then http://localhost:8501. Never expose unauthenticated Streamlit externally. Use approved access and sanitized demo data.

## Retrieval-team live demo (read-only examples)

Replace all schema/table names with the deployment values. Run after first publications; do not assume output count. Use approved sample documents, not sensitive data.

```sql
-- 1. Coverage, not extraction accuracy.
SELECT count(DISTINCT doc_id) AS documents, count(*) AS chunks,
       count(chunk_vector) AS embedded_chunks, count(english_text) AS english_chunks
FROM regulatory.regulatory_chunks;

-- 2. Source inventory outcomes.
SELECT outcome, error_code, count(*)
FROM regulatory.regulatory_chunks_source_refs
GROUP BY outcome, error_code ORDER BY count(*) DESC;

-- 3. Native, OCR, table summaries and visual observations.
SELECT coalesce(chunk_metadata->>'source_kind','native') AS source_kind, count(*)
FROM regulatory.regulatory_chunks GROUP BY 1 ORDER BY 2 DESC;

-- 4. Show source-linked summaries (select approved rows).
SELECT file_name, page_start, page_end, chunk_text,
       chunk_metadata->>'source_chunk_id' AS source_chunk_id,
       chunk_metadata->>'table_id' AS table_id
FROM regulatory.regulatory_chunks
WHERE chunk_metadata->>'source_kind'='table_summary' LIMIT 5;

-- 5. Visual interpretation is explicitly unverified.
SELECT file_name, page_start, chunk_text,
       chunk_metadata->'source_provenance' AS provenance
FROM regulatory.regulatory_chunks
WHERE chunk_metadata->>'source_kind'='visual_model' LIMIT 5;

-- 6. Metadata extraction and evidence.
SELECT file_name, protocol_number, document_metadata, metadata_evidence
FROM regulatory.regulatory_chunks WHERE protocol_number IS NOT NULL LIMIT 5;

-- 7. Translation lifecycle.
SELECT translation_state, count(*) AS documents
FROM regulatory.regulatory_chunks_status GROUP BY translation_state;

-- 8. Native rich evidence. For an approved doc/page, inspect elements JSONB.
SELECT doc_id, page_number, page_width, page_height, elements
FROM regulatory.regulatory_pages WHERE doc_id = :doc_id AND page_number = :page;
```

Use bound parameters for the final query. Show one approved native document, one table-heavy example and one scanned/chart example next to original evidence; demonstrate native vs derived, metadata, English projection and non-null vector. Do not use an arbitrary vector model for retrieval; hand off exact model/deployment/dimension and profile hash separately through approved channels. ANN/lexical indexing and authorization are retrieval-team responsibilities.

## Qualification

Follow [production regulatory fidelity and release qualification](PRODUCTION_QUALIFICATION.md) for semantic, full-document and scale acceptance gates, including crop recovery. See [confirmed GCP quotas](GCP_QUOTAS.md) before changing approved capacity allocations.

```bash
python -m unittest discover -s tests -p test_release_hardening.py -v
python -m unittest discover -s tests -p test_source_intake.py -v
python tests/online_public_regulatory_benchmark.py --documents 50 --min-pages 1 --max-pages 0 --workers 4 --download-workers 3 --batch-size 16 --process-pool --production-tables --include-fda --report public_50_native.json
```

For five distinct full PDFs of at least 3,000 pages each, use --documents 5 --min-pages 3000 --max-pages 0 --workers 4 --batch-size 16 --process-pool --production-tables --max-download-mb 256 and five --local-pdf PATH arguments, with --report large_5_native.json. Obtain approved public fixtures and record hashes/page counts. Native benchmark alone does not validate OCR/vision semantic accuracy or live PostgreSQL/S3 end-to-end behavior. Run representative provider integration and human adjudication; test resume, disk, quotas, table-cell fidelity and retrieval quality. Results for the complete requested corpus are not established for this release; do not claim certified throughput or accuracy.

Historical investigation notes and superseded documentation remain recoverable through Git history before the documentation consolidation; no production code/tests/profiles removed.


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


## Intact-table qualification (opt-in, not rollout)

Read [TABLE_RETRIEVAL_QUALIFICATION.md](TABLE_RETRIEVAL_QUALIFICATION.md) for the exact profile, source gates, downstream SmartHub lookup/truncation findings and release blockers. The sample `profiles/regulatory_whole_tables.example.yml` is not a production deployment policy. Keep active defaults, source evidence and existing publications unchanged pending qualification and owner approval.


### Extraction-only keyed grid qualification

In an isolated checkout with a checksum-pinned public original, run:

```bash
python tests/public_table_region_audit.py --pdf /approved/public/cfr21v8.pdf --annotation tests/cfr_table_region_annotation.json --report cfr-keyed-extraction.json --keyed-profile profiles/regulatory_open_sided_extraction.example.yml --require-complete
python tests/public_table_continuation_audit.py --pdf /approved/public/cfr21v8.pdf --annotation tests/cfr_continuation_annotation.json --report cfr-keyed-continuation.json --keyed-profile profiles/regulatory_open_sided_extraction.example.yml
```

These are no-write public audits (mock DB cursor). Verify source hash, coverage, actual staged row comparisons and full selected page group separately. The candidate profile is not a production deployment policy; existing semantic chunking explicitly refuses keyed open-sided logical projection. Do not enable on active publication tables, bypass the guard or mutate SmartHub. See [current status](PROJECT_STATUS.md) for exact revision evidence.


### Read-only table-note evidence qualification

`python -m unittest discover -s tests -p test_table_note_evidence.py -v` and `python tests/public_table_retrieval_audit.py --case balaton_soa --report balaton-note-evidence.json`. The latter downloads the hash-pinned public original and tests caption scope and selected marker geometry. `profiles/regulatory_table_note_evidence.example.json` is a read-only qualification profile, not a production ingestion setting. Keep raw note blocks and unverified boundary/definition status; do not synthesize note bodies or feed unresolved markers into factual retrieval. See [current status](PROJECT_STATUS.md).

The note evidence profile additionally validates structural hanging-indent definitions and exact source-marker token links; these are candidate evidence only. Every unassigned source block or conflicting note label prevents a successful structural definition candidate. Keep full source scope; footer classifications are separate and retained. Review actual public note-oracle results in PROJECT_STATUS.md before any further publication design.

At tested `0d3a730` the public BALATON note definition candidate recovered 23 labels, five selected note boundaries and 55 detected marker-token links. See PROJECT_STATUS.md for actual CI links and remaining qualifications; do not enable production note publication from this read-only adapter.


### Actual PostgreSQL-style public chunk preview (no writes)

`python tests/public_table_retrieval_audit.py --case balaton_soa --report public-table-report.json --preview-dir selected-chunk-preview`

`python tests/public_chunk_preview.py --case balaton_soa --output-dir full-chunk-preview`

Only hash-pinned public originals; optional `--local-pdf` still requires matching source hash. Output: native_chunk_rows.json (materializer rows plus marker and null vector), legacy16_preview.csv and JSON (read-only legacy shape, not insert-ready, ID convention not migrated), source_table_grids.json and preview_manifest.json. CSV content_types encoded as JSON arrays; use JSON to inspect typed arrays. No DB timestamp/embedding generation; no API. Inspect manifest for actual scope, unresolved evidence and status before drawing conclusions.

Full public native preview at tested `fe589c3`: 145 pages, 179 prepared chunks; download [actual native/legacy16 export](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50858956164/artifacts/17461958161), see [durable row sample](CHUNK_PREVIEW_BALATON.md). Five visual/unresolved regions and 13 of 27 dedup review grids remain. Do not insert CSV into production; it is an inspection projection only. Raw table vectors/timestamps intentionally unset in preview. No production deployment or API changes.

### Strict profile full-document qualification — read only

Use the existing hash-pinned public source and separate output dirs. Exact CI commands (verified on `06e2c9ed32ccb0c4a35c9eb043b95414fdbd09d9`; local shell execution not claimed):

```bash
python -m unittest discover -s tests -p 'test_semantic_chunking_v2.py' -v
python -m unittest discover -s tests -p test_table_note_evidence.py -v
python tests/public_chunk_preview.py --case balaton_soa --output-dir full-chunk-preview
python tests/public_chunk_preview.py --case balaton_soa --profile profiles/regulatory_strict_prose.example.yml --output-dir strict-chunk-preview
```

Inspect `strict-chunk-preview/prose_source_audit.json`, actual native/legacy16 rows, source grids, residual duplicate evidence and manifest. The new opt-in profile validates printed TOC settings, JSON row projection and nested note evidence configuration, includes them in its processing fingerprint, and preserves the older profile/fingerprint. It is not an active production setting. On the verified public original, 801 actual rows; note association and heading oracles passed. A passing audit only proves retained-source ownership, not independent original recall or complete paragraph semantics. Do not deploy, write preview rows to DB, bypass embedding exclusion, alter schemas or merge PR #10. See PROJECT_STATUS.md.

### Layout-aware continuation qualification (0bffc71)

Same read-only strict commands above; verified code `0bffc716de3a82f9469b7b50ce7d0dc6bf5521bf`. Existing strict qualification YAML includes validated paragraph_layout settings; same-page joins disabled. Inspect all `prose_source_units` char offsets, `source_page_furniture` metadata and `prose_source_audit.json` alongside heading, paragraph join and note oracle checks in preview manifest. 143 footer blocks are metadata-only under opt-in policy, not lost from staged source. Old profile outputs byte-identical. Do not use legacy16 export as full source archive. Full BALATON job passes, public suite overall red. Do not deploy or merge.
