# chunk_vectors — multilingual regulatory document ingestion

One final retrieval table. Optional translation. Optional embeddings.
One local `config.ini` and a single launcher. PostgreSQL + pgvector; no extra
queue, service or translation staging table for new ingestion.

## Start

```ini
[PIPELINE]
enable_translation = false
enable_embeddings = false
```

```bash
./start.sh                      # ingest assigned PDF shard, publish final chunks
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
No fixed PDF count in the launcher. The active batch JSON max_documents covers
the assigned folder or inventory; oversized shards are rejected rather than
silently truncated. Do not use a huge limit to bypass real disk/memory budgets.

| File | Settings |
| --- | --- |
| [config.ini.example](config.ini.example), [config.pilot.ini.example](config.pilot.ini.example) | PostgreSQL tables, paths, execution switches, provider credentials/authorizations, translation quota, stage workers |
| [profiles/deployment_policy.pilot.yml](profiles/deployment_policy.pilot.yml) | Native parser/chunking, metadata, extractive summaries, OCR and embedding limits |
| [profiles/deployment_policy.example.yml](profiles/deployment_policy.example.yml) | General processing defaults |
| Active batch_profile JSON (e.g. [profiles/retention_batch_pilot.json](profiles/retention_batch_pilot.json)) | workers, max_documents, staging_min_free_gib, resource guard |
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

The launcher performs a full assigned PDF census, evidence isolation, disk
reserve and DB preflight; initializes/verifies configured tables and runs
ingestion. It accepts populated compatible new-contract tables for additional
assigned shards. New shards must have stable source assignments and an empty
temporary evidence root; successful text disposal removes empty capture
prefixes and internal visual lock, allowing reuse. If failed evidence remains,
recover it using the original receipt before starting another shard on that
root. The legacy start_ingestion.sh delegates to the same launcher and lock.
All results in logs/ingest-*/console.log and result.txt.

Optional manual commands:

```bash
python production.py plan
python production.py status
python production.py preflight --before-init
python production.py init --apply
python production.py run --apply --dispose-after-text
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
Keep the original old tables until the new result is verified. Do not use
./start.sh on the nonempty bench03 evidence root. Legacy english_v1 is retained
only for historical compatibility and requires its original profile and
original cleanup reference. For new sources configure a new empty root and
compatible native-first target, then simply ./start.sh.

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
