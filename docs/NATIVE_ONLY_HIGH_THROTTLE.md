# Native-only PostgreSQL inventory qualification — high throttle
Status: 2026-12-18, implementation qualification only. The existing draft regulatory qualification branch has not been merged or deployed. The upstream strict structured table gate remains failed; native-only extraction is not full OCR/visual fidelity or retrieval/vector qualification.

Use existing source inventory, object references, credentials, destination identities, pilot semantic YAML, and approved retention paths. Do not commit local config.ini, provider credentials, internal paths, or document data. No new physical DB objects are introduced by native-only run; preflight requires existing native, retrieval and PostgreSQL source-reference tables. Existing normal initialization remains an explicitly authorized operation, not part of these instructions.

## Existing config.ini changes (merge keys, do not replace whole file)
```ini
[DEPLOYMENT]
native_only = true
auto_tune = true
auto_worker_cap = 32
batch_profile = profiles/retention_batch_high_throttle.json
finish_workers = 8
materialize_workers = 8
finish_materialize_workers = 8
materialize_max_docs = 100000
shard_count = 1
shard_index = 0
authorized_ocr = false
authorized_visual_llm = false
authorized_translation = false
authorized_embedding = false
shared_ocr_runtime = false
shared_visual_runtime = false
overlap_enrichment = false
overlap_embeddings = false
native_open_sided_evidence = false

[PIPELINE]
text_contract = multilingual_v1
enable_translation = false
enable_embeddings = false
table_summaries_enabled = false

[ENRICHMENT]
enabled = false
metadata = false
table_summaries = false

[S3]
download_workers = 16
download_chunk_bytes = 4194304
retry_mode = adaptive

[POSTGRES_SOURCE]
fetch_size = 2000
```
Keep configured pool (16 on the intended host, subject to DBA capacity), dimensions, source and target table names, policy YAML, existing retention authorization, raster evidence policy and existing spool limit. Native mode keeps all-pages temporary evidence as mandated by the current capture identity. The scheduler uses physical CPU/cgroup/memory limits, not 32 simultaneous processes on a small host. On an unconstrained 8-core 30 GiB host the plan is typically max 8 capture, 4 download, 2 finish/materialization; the resource guard ramps admission from 1, reducing/pausing on pressure and recovering every 4 seconds with healthy resources. No OCR reader reservation in native-only mode. Auto-tune controls capture admission, not arbitrary live resizing of every pool.

## Execute
```bash
python production.py plan
python production.py preflight
python production.py status
# Only after review of source/destination identities and existing table readiness:
nohup bash start.sh --ingest > ingestion-launcher.log 2>&1 < /dev/null &
bash start.sh --status
# Tail the actual console.log path printed by the launcher/status, not ingestion-launcher.log.
# Graceful stop when necessary:
bash start.sh --stop
```
Confirm plan native_only=true, translations/embeddings false and intended source/destination. The source inventory is streamed completely, so 92-document scope depends on the configured source relation containing those 92 records, not materialize_max_docs. Never run against an accidentally broader inventory. Success counts native PDFs; image-only documents yielding no native chunks fail and must be retained/reviewed. PDFs with native chunks may have unprocessed visuals: receipt and document metadata mark OCR/visual NOT_REQUESTED. Current native checkpoint is distinct from full mode; setting native_only=false does not treat native-only text as full OCR/visual publication. Existing enriched/translated output replacement protection is retained and existing vector rows are protected against native-only replacement. Do not run a separate embed/translate launcher during native-only ingestion. Original objects are not deleted. Temporary evidence disposal follows existing approved retention policy and native mechanical proof; this is not purge authorization or proof of full visual completeness.

Local qualification: modified Python modules compile; all 12 streaming resilience tests passed (including provider-free finishing and distinct checkpoints). GitHub CI and real Linux/PostgreSQL/S3 ingestion remain pending; external Bitbucket has a different reported revision and must receive this change through the approved source transfer process. Do not bypass the older qualification revision guard or turn on provider authorization to make a test pass.

Return redacted plan/preflight, successful/skipped/failed/unsupported and native pages/chunks, elapsed time, adaptive limits and DB capacity. Exact source repository and CI status must be verified before rolling out to a 100k inventory. No production DDL, provider or quota change is implied by this document.
