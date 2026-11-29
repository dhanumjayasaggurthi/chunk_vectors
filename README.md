# chunk_vectors — regulatory document ingestion

One entry point: `production.py`. One local `config.ini` per execution host.
PostgreSQL + pgvector; no additional message broker or orchestration framework.

**Current release:** bounded qualification only. Bench02 captured 13/13 PDFs
and published/embedded 12/13 (49,052 chunks) in 46m12s, versus bench01's
103m13s split execution. The failed document's page 2529 still needs recovery.
Exact English reuse made this a reuse benchmark, not a cold-start result.
Deferred PDF translation passed real PostgreSQL integration at application
revision `9012ca9` (provider responses mocked). [Main CI](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46300821778)
and [embedding CI](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46300821712) passed.
The [public rich suite](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46300821744)
failed on intermittent FDA HTTP 404 acquisition; prior successful FDA results
do not waive the latest failure. No full-fleet release or semantic certification.

CLI override application revision `963c596`: [main/PG tests](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46309107930) and [embedding tests](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46309107938) passed, including standalone and combined dispatch regressions. Local launcher syntax and 12 mocked dispatch/locking cases passed. [Rich CI](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/46309107983) had an FDA download HTTP404; other public jobs were still running at verification. Bounded pilot only.

## Unified Linux launcher

Use [start.sh](start.sh) from the checkout containing the configured local INI.
Each mode validates its own prerequisites and writes a unique
`logs/<mode>-*/console.log` and `result.txt` with its exit code.

| Command | Behavior |
| --- | --- |
| `DISPOSAL_REF="$DISPOSAL_REF" bash start.sh` | Fresh configured PDF shard, translation follows INI; authorized text disposal only with inline translation; no embeddings |
| `bash start.sh --ingest` | Same pilot; when enable_translation=false stages native text instead, retaining evidence |
| `bash start.sh --translate` | Finite translation backfill from pending PostgreSQL text |
| `bash start.sh --translate --retry-failed` | Include failed pending translations after investigation |
| `bash start.sh --embed` | Preview, then continuous fast embedding watch (EMBED_WATCH_SECONDS, default 15s) |
| `bash start.sh --embed --once` | Preview, then finite fast embedding rescan |
| `./start.sh --translate --embed` | Translate pending text, then finite fast embedding rescan; no embedding writes if translation fails |

### CLI precedence — no configuration edits between stages

`[PIPELINE]` flags set inline ingestion defaults. Explicit standalone stage
commands enable only their corresponding stage for that invocation; unselected
stages never execute, even if enabled in the INI. No file is rewritten.

```ini
[PIPELINE]
enable_translation = false
enable_embeddings = false
```

With that configuration, these commands work without changing execution flags,
provided the selected stages are authorized and initialized:

```bash
./start.sh --translate                 # finite translation backfill only
./start.sh --embed                     # continuous embeddings only
./start.sh --embed --once              # finite embeddings only
./start.sh --translate --embed         # translation then finite embeddings
python production.py --translate --apply
python production.py --embed --apply --watch 15
python production.py --embed --apply   # finite rescan
python production.py --translate --embed --apply
```

Existing positional `translate --apply` and `embed --apply` also override
their own execution switch; positional embed retains its existing cursor
behavior unless --rescan-source is supplied. The Python entry point owns
precedence and stage ordering; the shell supplies --apply, watch defaults,
local locks and logging. Both orders of stage flags select translation first.
Combined runs stop if translation returns failure/busy; one bounded
translation batch is processed, not an unlimited drain. Explicit embedding
flags retain uncapped reuse-existing mode and read-only preview; translation
flags retain qualified provider routing. Provider authorizations, credentials,
DB/schema/profile validation, quotas, and initialized staging are still
required. Inline-only overlap and translation/embedding dependencies do not
apply to standalone commands. Matching destination and profiles across hosts
remain mandatory. Ingestion still requires embeddings disabled in its bounded
launcher. The PDF census and empty-table/evidence checks only apply to
ingestion. Deferred evidence requires separate disposal after English
publication. Do not run legacy and current launchers concurrently.

## 1. Choose the execution mode

| Mode | `[PIPELINE] enable_translation` | `enable_embeddings` | Command |
| --- | --- | --- | --- |
| Native capture only (temporary evidence) | Either valid configuration | false | `capture --apply` |
| Extract + OCR + visuals; defer translation (PDF only) | false | false | `run --apply` |
| Extract + inline English translation | true | false | `run --apply --dispose-after-text --disposal-policy-reference <authorized-reference>` |
| Translate previously staged PDF text | Either (CLI override) | Either | `translate --apply` |
| Independent continuous embeddings | Either | Either (CLI override) | `embed --apply --watch 15` |
| Full pipeline with vector-gated cleanup | true | true | `run --apply --dispose-evidence --disposal-policy-reference <authorized-reference>` |

All commands above are arguments to `python -u production.py`. Apply commands
require authorization for their actual operations. Translation off is not a
foreign-language bypass into the final retrieval table. The separate translation
backfill is finite; **no translation watch mode yet**. Do not enable automatic
disposal with deferred translation until English publication has completed.

```text
PDF -> native extraction + OCR + visual observations
    -> pending text tables (optional, translation off)
    -> English translation / exact English reuse
    -> atomic final chunks (native_text + chunk_text)
    -> independent fast embedding engine -> chunk_vector
```

Model-generated observations are identified separately; they are not native
source transcription. Native text is source-language text as extracted.
English-target output is not independent proof of scientific accuracy.

## 2. Configuration files — edit these, not application code

Copy an example only for a NEW installation. Existing servers merge settings
into the local INI and active profiles; preserve credentials and fingerprints.
Never commit config.ini, private inventories, receipts, logs, source text or keys.

| File | What it controls |
| --- | --- |
| [config.ini.example](config.ini.example) | General INI template, conservative defaults |
| [config.pilot.ini.example](config.pilot.ini.example) | 8 CPU / 30 GiB candidate template; approvals remain false |
| [profiles/deployment_policy.pilot.yml](profiles/deployment_policy.pilot.yml) | Native extraction, metadata, table/chunk policy, OCR and embedding batch/quota |
| [profiles/deployment_policy.example.yml](profiles/deployment_policy.example.yml) | General processing policy |
| [profiles/retention_batch_pilot.json](profiles/retention_batch_pilot.json) | Native process budget, document cap, resource guard, runtime disk reserve |
| [profiles/retention_batch_linux_8core_30gb.example.json](profiles/retention_batch_linux_8core_30gb.example.json) | General adaptive Linux resource profile |
| [profiles/visual_evidence_native.example.json](profiles/visual_evidence_native.example.json) | Capture selection, DPI, image settings |
| [profiles/visual_enrichment_pilot.json](profiles/visual_enrichment_pilot.json) | Visual model identity and prompt |
| [profiles/visual_enrichment_execution_pilot.json](profiles/visual_enrichment_execution_pilot.json) | Visual readers, workers, RPM/TPM |
| [profiles/docx_evidence_example.json](profiles/docx_evidence_example.json) | DOCX capture policy (inline translation path) |

Actual files are selected by INI paths, not necessarily the example names.
Use [current project state](docs/PIPELINE_PROJECT_STATE.md) for deployed bench02
settings and [source retention contract](docs/SOURCE_EVIDENCE_RETENTION.md)
for mandatory limits and authorization.

### INI ownership

| Section | Settings |
| --- | --- |
| POSTGRES | host, database, schema, native_table, chunk_table, optional chunk_schema, connection pool |
| DEPLOYMENT | source_root, inventory, receipt_dir, policy, batch_profile, docx_profile, worker limits, provider authorizations and visual profiles |
| RETENTION | root (dedicated temporary staging), policy_id, renderer, visual_profile, temporary storage permissions |
| GCP / AZURE_OPENAI_CHAT / AZURE_OPENAI_EMBEDDING | Local credentials and exact approved deployment/model/dimensions |
| PIPELINE | enable_translation, enable_embeddings |
| ENRICHMENT | Optional independent metadata/table review (off by default) |

Server A (extraction) and Server B (embedding) must agree on DB, table names,
semantic policy fingerprint and embedding deployment. Translation backfill may
run on either host or a separate host. Each host needs valid local config and
referenced profiles; the current resolver still expects full configuration
even for independent commands. Only ingestion/disposal requires access to
retained evidence. Never edit a running coordinator's config.

### Bench02 measured performance settings (candidate for bounded new pilot)

Merge only into existing [DEPLOYMENT]; do not duplicate sections.

```ini
[DEPLOYMENT]
finish_workers = 4
finish_materialize_workers = 2
materialize_workers = 4
shared_ocr_runtime = true
shared_visual_runtime = true
overlap_enrichment = true
overlap_embeddings = false
translation_workers = 8
translation_rpm = 120
translation_document_dedup = true
translation_language_routing = provider
embedding_workers = 12
embedding_max_chunks = 0
```

Set `translation_characters_per_minute` to the approved allocation; 0 disables
the application character ceiling. 4,000,000/min was a suggested candidate,
not a verified entitlement. Set `translation_english_proof` to an approved
local manifest (bench02 used `translation_proofs/bench01_english.json`).
Leave it empty for true cold-start qualification. Exact matching only; never
enable experimental local detection based on these reuse results.

| Active file / section | Bench02 reference values |
| --- | --- |
| Batch JSON | workers=8; staging_min_free_gib=10; bounded shard and adaptive resource guard |
| Visual evidence JSON | 300 DPI, rgb_filter0_zlib1 lossless PNG; all pages |
| Visual execution JSON | workers=12, read_workers=1, rpm=120, tpm=1200000 |
| Deployment YAML deferred_ocr | workers=8, approved 1500 RPM/IPM candidate |
| Deployment YAML embedding | batch128, token cap24000, approved 30 RPM / 750000 TPM candidate |
| INI POSTGRES | pool16 candidate; measure shared DB capacity |
| INI DEPLOYMENT | ocr_read_workers=1; native_table_prepass=true and native_open_grid_body=true on new qualified destinations only |

The actual native admission was at most six processes because two reader
processes are reserved. Shared pools and quota pacing do not mean unlimited
concurrency. Allocate provider quotas across hosts. Preserve exact renderer
version (bench02 used PyMuPDF 1.28.2). Changes to extraction settings, visual
prompt or semantic YAML may invalidate existing identities/caches.

## 3. Installation and one-time initialization

From the repository root, with the local approved virtual environment:

```bash
python -m pip install -r requirements.txt
python -m pip check
python -c "import pymupdf; print(pymupdf.VersionBind)"
python production.py plan
python production.py census
python production.py preflight --before-init
python production.py init --apply
python production.py preflight
```

DBA must install pgvector. Init creates configured table families; with
translation disabled it additionally initializes pending translation tables.
For existing initialized destinations skip init unless explicitly adding
required staging/indexes; DBA review any index build on a large populated table.
Use a new bounded, disjoint inventory or source folder and fresh dedicated
evidence root for automatic cleanup. A capped directory scan revisits the
same prefix; it is not an advancing queue.

## 4. Start text ingestion with inline translation (recommended next bounded pilot)

Keep source/receipt/evidence roots disjoint. Confirm approval for temporary
evidence cleanup after text completion, before vectors.

```ini
[PIPELINE]
enable_translation = true
enable_embeddings = false

[DEPLOYMENT]
authorized_translation = true
overlap_embeddings = false
```

```bash
# Set this to your actual authorized operator/change reference; no invented policy ID.
: "${DISPOSAL_REF:?Set authorized temporary evidence disposal reference}"
set -o pipefail
/usr/bin/time -p python -u production.py run --apply \
  --dispose-after-text --disposal-policy-reference "$DISPOSAL_REF" \
  2>&1 | tee ingestion_execution.log
```

The disposal path runs at batch end, not during active extraction. It verifies
all owners of each capture; a failed independent capture does not block other
verified groups. No original source removal. Save the exact receipt path.
Failure or incomplete capture can retain evidence; approved TTL and escalation
remain mandatory. See [retention](docs/SOURCE_EVIDENCE_RETENTION.md).

### Single-command PDF shard ingestion (Linux)

Use [start.sh](start.sh) (or the compatibility [start_ingestion.sh](start_ingestion.sh))
instead of manually running census, preflight, init and run. Configure a dedicated
new/empty destination, a source folder or explicit inventory, and an existing
empty authorized evidence root in config.ini. The document count is discovered
automatically: no fixed count, no EXPECTED_PDFS variable, and no launcher-specific
100-document ceiling. The only workload count limit is max_documents in the
active JSON selected by [DEPLOYMENT] batch_profile. Set that limit to cover
the assigned shard and retain a positive staging_min_free_gib. Oversized shards
are rejected, not truncated. Use a stable source assignment during startup
and execution. Preserve existing bench02 data.

For a cold-set benchmark clear translation_english_proof; keep dedup and provider
routing. For a representative reuse benchmark retain the proof and report match
counts. With the required provider authorizations configured:

```bash
# When inline translation is enabled, use an actual authorized disposal reference.
DISPOSAL_REF="$DISPOSAL_REF" ./start.sh
# When translation is deferred, no disposal reference is needed for ingestion.
./start.sh
# Embedding polling interval is optional; Python validates it (5..3600 seconds).
EMBED_WATCH_SECONDS=30 ./start.sh --embed
```

The launcher checks every assigned PDF, evidence isolation, resource reserve,
DB preflight and empty destination; invokes idempotent init --apply, then run
with text disposal if translation is inline, or without disposal if deferred.
Run performs its own post-init preflight. This is a fresh-shard launcher, not
an incremental append or recovery command for populated tables. It does not
rewrite configs, copy/delete original PDFs or start embeddings. No concurrent
writers to the same destination; compatibility entry point shares the same lock.
All output goes to unique logs/ingest-*/console.log with exit_code in result.txt.
Use scoped recovery for failures. Local control-flow tests use mocked
application components; live server qualification remains separate.

## 5. Extract now, translate later (PDF-only deferred mode)

On the extraction host:

```ini
[PIPELINE]
enable_translation = false
enable_embeddings = false

[DEPLOYMENT]
authorized_translation = false
overlap_embeddings = false
```

```bash
python production.py init --apply  # required once for deferred staging
python production.py preflight
python -u production.py run --apply
python production.py status
```

Stores source-bound prepared native/OCR text in `<chunk_table>_trans_rows`
with a companion `<chunk_table>_trans_docs` pending manifest. Model observations
use model_text, not native_text. The final English chunk table remains unchanged.
Do not use --dispose-after-text or --dispose-evidence in this mode. Only admit
as much temporary evidence as can be translated and cleaned up before expiry.

On the translation host, with the same retrieval profile and source identity. Execution switches below are optional defaults; the explicit translation command overrides its own switch.

```ini
[PIPELINE]
enable_translation = true
enable_embeddings = false

[DEPLOYMENT]
authorized_translation = true
overlap_embeddings = false
```

```bash
python -u production.py translate --apply
python production.py status
# After investigating terminal failures only:
python -u production.py translate --apply --retry-failed
```

Bounded by materialize_max_docs, with finish_materialize_workers concurrent
documents sharing translation_workers network threads and quotas. Successful
promotion writes the final English document and removes pending rows atomically.
Failures retain pending text. No PDF rendering or OCR is repeated. Finite run,
repeat for new pending work; no auto-polling translator yet.

After English promotion, stop readers on the extraction host and use the
original complete capture receipt for cleanup (see section 7). The extraction
host may retain enable_translation=false for this standalone disposal command.

## 6. Independent fast embeddings

On the embedding host, target the same final retrieval table/profile. Execution switches below are optional defaults for standalone commands; embedding does not enable translation.

```ini
[PIPELINE]
enable_translation = true
enable_embeddings = true

[DEPLOYMENT]
authorized_embedding = true
overlap_embeddings = false
embedding_workers = 12
embedding_max_chunks = 0
```

```bash
python production.py embed-preview
python -u production.py embed --apply --watch 15
```

Watch polls committed NULL vectors every 15 seconds between discovery passes;
workers keep running when temporarily idle. One watch coordinator per job;
shared provider quota and bounded worker count. It never sees staged native
text. A signal stops the watch; its exit is not full coverage certification.
For a finite run, or after stopping watch and fixing a terminal failure:

```bash
python -u production.py embed --apply --rescan-source
python -u production.py embed --apply --retry-failed --rescan-source
```

Do not run finite/rescan/retry against the same job while watch is active.
See [fast embedding operations](docs/FAST_EMBEDDINGS.md).

## 7. Recovery and temporary evidence disposal

Do not rerun bench02 or regenerate its English proof. Recover only the failed
document from its original receipt and retained evidence while still authorized.
Use full document ID (not the log prefix) and unchanged capture settings.
Enable translation for scoped finish; disable inline embeddings if desired.

```bash
# Set RECEIPT to the exact original JSONL and DOC_ID to its full verified ID.
python production.py visual-probe --doc-id "$DOC_ID" --page 2529 --targeted-recovery
python production.py visual-probe --doc-id "$DOC_ID" --page 2529 --targeted-recovery --apply
python -u production.py finish --receipt "$RECEIPT" --doc-id "$DOC_ID" --apply
```

First command is read-only; second makes at most one provider attempt.
Successful cache entries are reusable; an empty/invalid observation remains
a failure. Private page 2529 has not been live-qualified.

After complete receipt reconciliation, with all evidence readers stopped,
approved text-completion disposal can be run separately for an isolated root:

```bash
: "${DISPOSAL_REF:?Set authorized temporary evidence disposal reference}"
python production.py dispose-text --apply --receipt "$RECEIPT" \
  --confirm-no-active-readers --disposal-policy-reference "$DISPOSAL_REF"
```

Partial outcomes retain unresolved groups; repeat with the same receipt,
root and reference after resolving failures. Never use broad rm -rf.
For an interrupted original vector-gated disposal use `dispose-resume`
with the same flags/reference and original receipt, not dispose-text.
For vector-aware per-document reconciliation use
`python production.py completion-audit --receipt "$RECEIPT" --doc-id "$DOC_ID"`.
Neither mechanical audit nor unlink establishes upstream purge eligibility,
semantic accuracy or secure erasure across backups.

## 8. Monitoring and release gates

```bash
python production.py status
python production.py ocr-status
grep -E 'finish doc=.*stage=.*code=|visual_metrics=|translation doc=|stage_gate=' ingestion_execution.log
```

Use final exit code, wall time, distinct expected documents, chunk/source
reconciliation, failures, pending translation counts, current vector coverage,
disk high-water mark and disposal receipts. Counts alone are not quality
certification. Preserve source/native text, scientific numbers, tables,
OCR and visual observations. No lowering quality to meet throughput.

Remaining gates: private page2529 recovery, visual numeric corrective-call
amplification, cold-start translation cost/accuracy, failed evidence expiry,
all persistence/backup routes, independent sustained server throughput.
Full 656k/1.3M rollout is not qualified. No original PDF deletion by this tool.

## Reference documentation

- [Current engineering checkpoint / benchmark history](docs/PIPELINE_PROJECT_STATE.md)
- [Server runbook](docs/SERVER_PILOT_RUNBOOK.md)
- [Source evidence retention](docs/SOURCE_EVIDENCE_RETENTION.md)
- [Visual quality / text-only persistence audit](docs/VISUAL_QUALITY_AND_TEXT_ONLY_AUDIT.md)
- [Full production reference](docs/PRODUCTION_REFERENCE.md)
- [Native extraction and semantic architecture](docs/native_throughput_semantic_v2.md)
- [Fast embeddings](docs/FAST_EMBEDDINGS.md)
- [Earlier detailed README (historical)](https://github.com/dhanumjayasaggurthi/chunk_vectors/blob/9012ca9e4a90808e3ad9acca5b7c8307ca021d31/README.md) — advanced public qualification and native table tuning
- [Legacy README](README_LEGACY.md) — not current production commands
