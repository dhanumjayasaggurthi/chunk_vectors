# Server pilot and rollout runbook

**Current native-first contract:** use [README](../README.md). Translation
and embedding are independent optional stages; ingestion always publishes
final searchable chunks. Automatic scoped text disposal does not require a
manual external policy ticket. Older English-first staging instructions below
are historical and not applicable to new ingestion.


## Current operational entry point (2026-11-29)

Use the [current README](../README.md) for configuration, initialization,
deferred translation, independent embedding watch, targeted recovery and
disposal commands. [Current project state](PIPELINE_PROJECT_STATE.md)
is authoritative for actual benchmark and CI results.

Bench02: 13/13 verified captures, 12/13 English publications, 49,052/49,052
vectors, 46m12s wall. Page2529 remains failed; evidence retained. Do not rerun
the full batch or initialize new tables for recovery. Use its original receipt.
Deferred PDF translation integration passed at 9012ca9; finite backfill only.
Text disposal and embedding watch are implemented; automatic failed-job expiry,
cold-start routing and full-fleet qualification remain open.

### Long-running processes

Use a separate checkout/config per coordinator and approved service manager.
For a bounded foreground run use the exact README command. For background
execution use the wrapper in the historical section below, replacing the
inner command with the selected qualified mode (including disposal flags
if approved). Preserve exit code, wall seconds, receipt and logs. Stop watch
before finite embedding retries. No concurrent readers during disposal.

---

## Historical pilot detail (not current deployment instructions)

The following preserves prior diagnostics, setup and measurements. Older
claims about missing automatic disposal, worker defaults, six-document
milestones, sequential embedding and next-shard order are superseded by the
README/current project state. Do not execute historical commands without
checking the current mode and retention requirements.

## 1. New server setup

From the approved checkout (not a live legacy working tree):

~~~bash
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt pymupdf==1.28.2 pdfplumber==0.11.10 pdfminer.six==20260107 pillow==12.3.0 tiktoken==0.14.0
python -m pip check
python -c "from native_table_prepass import qualified_runtime; print(qualified_runtime())"
mkdir -p evidence receipts logs secrets
chmod 700 evidence receipts logs secrets
~~~

Python 3.11 is also supported and was used in the disposable PostgreSQL integration. The actual server used Python 3.13.0. Keep system Python unchanged. Check `nproc`, `free -h`, `df -h .` and effective cgroup limits. Use a separate source tree outside evidence/receipt paths. The pilot uses local folders under the checkout and a sibling source directory; production requires approved bounded staging. Never commit or package runtime directories, credentials, INI or document inventories. Add them to the internal Git ignore list.

## 2. Configuration ownership

For NEW servers only, copy config.pilot.ini.example to config.ini, then replace all placeholders with approved local values. Existing servers keep their working INI and profiles. Internal SCM may ignore profiles; transfer the five pilot files and the referenced native visual and DOCX templates separately. Do not overwrite existing profiles or change schema/semantic settings on a populated destination. Keep config.ini mode 600. The template uses a generic isolated schema; the current server already has its own intentionally selected schema.

| Location | Setting |
| --- | --- |
| config.ini POSTGRES | connection, separate native/chunk table names, schema, pool12 per process |
| PATHS / DEPLOYMENT | absolute source root, explicit inventory, receipts |
| RETENTION | absolute evidence path, policy identifier, renderer1.28.2, explicit temporary storage authorization |
| GCP | approved service account path |
| AZURE_OPENAI_CHAT | approved model/deployment alias, API version, endpoint/key |
| AZURE_OPENAI_EMBEDDING | approved text-embedding-3-large or existing deployment, verified1536 dimensions |
| PIPELINE | enable_embeddings=true only when approved |
| ENRICHMENT | optional title/table AI review disabled initially |
| DEPLOYMENT | finish4, translation4, embedding12, materialize4, one OCR reader, overlap enabled, both native acceleration options on new destinations |
| profiles/retention_batch_pilot.json | total process budget8, initial6, document cap16, resource guard |
| profiles/deployment_policy.pilot.yml | semantic v2, 120–800 tokens, overlap80, physical table lines, deterministic metadata, deferred OCR8, embeddings batch128 / token cap24000 |
| profiles/visual_enrichment_pilot.json | set model/deployment EXACTLY to INI values before authorization; cache revision operator-managed, prompt and image policy |
| profiles/visual_enrichment_execution_pilot.json | visual workers6, reader1, approved quota allocation |

The 8-logical-CPU/30-GiB server ran six native processes with two reserved evidence readers. A legacy 16-thread setup is not equivalent to 16 CPU-bound processes. The feature stages overlap across documents but serialize each feature coordinator; embeddings begin after capture and finish. The embedding runtime uses a separate pool of workers+8 connections, in addition to native/coordinator connections. No guarantee of simultaneous utilization.

The pilot profiles intentionally preserve example quota ceilings: OCR1500 RPM/IPM, visual60 RPM/600000 TPM, translation30 RPM, embeddings30 RPM/750000 TPM. Confirm real allocated quotas including shared workloads before enabling. OCR and embedding quota state is shared within the configured DB; translation/visual pacing is coordinator-local, allocate across servers. A single successful probe does not establish quota. All authorization flags in templates stay false. The tested resolver requires page derivative approval even for plan; never bypass approval. Optional AI enrichment is a separate review workflow, not automatically invoked by run. Native metadata is deterministic, optional and may be absent. Table body physical lines are not verified logical records.

## 3. Inventory and preflight

Use a unique, bounded inventory of absolute PDF paths under the configured source root. The path-only JSONL format is for sources with no explicit purge deadline contract; if upstream supplies a hash/deadline, use all three keys and strict deadline/path order. Do not invent deadlines, move originals or create unnecessary copies. Maintain a disjoint shard manifest. Directory mode uses a capped prefix; repeatedly running it does not advance to the next prefix. Census scans the whole selected directory or inventory regardless of pilot cap.

~~~bash
python production.py plan
python production.py census
python production.py preflight --before-init
# Only for new isolated destination, after approval:
python production.py init --apply
python production.py preflight
~~~

Confirm table names, profile hashes, source scope, available memory and storage. Existing initialized tables: skip init. Do not truncate, drop or replace tables to recover. Before any real data run, confirm provider and temporary evidence approval, TTL and disposal ownership. For the current server the first selected inventory had 6 PDFs, 98 pages, max45. The full test set has 13 PDFs, 11639 pages, max3082.

## 4. Execute and recover

For a small approved foreground test:

~~~bash
time python -u production.py run --apply
echo "Exit code: $?"
~~~

Preserve the final JSON and actual receipt path. Current release only auto-embeds after all capture/finish outcomes succeed; if one fails, native receipts and earlier published chunks remain. Recover one failed doc using the full ID read locally from that run's receipt, never a guessed prefix:

~~~bash
python production.py status
python production.py finish --receipt "ACTUAL_RECEIPT.jsonl" --doc-id FULL_ID --apply
echo "Exit code: $?"
# Only after all expected retrieval publications succeed:
python production.py embed --apply --rescan-source
echo "Exit code: $?"
python production.py status
~~~

A repeated VISUAL_CAPTION_MISMATCH was observed on different pages of the initial pilot. The pilot visual profile now requests empty optional caption_quote fields; native source caption text is not replaced. The live quote-free prompt then failed numeric-observation validation. Visual contract v2 adds a bounded corrective request for numeric observations, caption mismatches and unknown targets within the existing quota and attempt limit. A second semantic violation remains terminal. Deploy only after regression validation; retain the working INI and profiles. The v2 contract changes visual cache identity but not native extraction or OCR checkpoints. Existing servers should preserve a local backup and merge only the prompt, keeping their real model/deployment and all other settings. The prompt changes visual request/cache identity; old valid caches remain intact but may not be reused under the new prompt. The live v2 corrective request was also rejected on a numeric chart. Contract v3 replaces the correction schema with closed qualitative choices and exact candidate targets, validates them locally, and records an explicit recovery limitation. It does not verify plotted numerical values. A single-page probe remains deliberately single-attempt; for validated v3 use targeted finish to exercise the bounded correction path. Replace visual_enrichment.py and production.py together only after CI; keep existing settings and receipts. Persistent failure requires diagnosis, not repeated paid retries. No native recapture or YAML change is needed. If a visual caption mismatch persists, inspect `visual-plan` and `visual-probe --doc-id FULL_ID --page N` (read-only without --apply); a probe with --apply makes at most one provider attempt. Never weaken literal-caption validation, blindly repeat requests, drop evidence or change profile mid-run. Failed visual results are not cached. An interrupted uncommitted provider request may repeat on recovery. For terminal embedding failures, fix the cause then use `embed --apply --retry-failed --rescan-source`. Successful vectors are reused; coverage requires every configured destination row to have a vector and matching profile. A successful finish alone is not full end-to-end completion.

## 5. Background execution on Linux

Only for an approved bounded shard, from the repository root; no other active coordinator. Do not edit the live INI/YAML or inventory while it runs. Preserve an approved credential-free configuration snapshot separately. This shell wrapper records the wall time and actual exit code, rather than relying on the native-only elapsed counter.

~~~bash
RUN_DIR="logs/run-$(date -u +%Y%m%dT%H%M%S)-$$"
mkdir -m 700 "$RUN_DIR"
nohup bash -c '
  start=$(date +%s)
  date -u
  .venv/bin/python -u production.py run --apply
  rc=$?
  printf "exit_code=%s\nelapsed_seconds=%s\n" "$rc" "$(($(date +%s)-start))" > "$1/result.txt"
  date -u
  exit "$rc"
' _ "$RUN_DIR" > "$RUN_DIR/console.log" 2>&1 </dev/null &
echo $! > "$RUN_DIR/pid"
echo "$RUN_DIR"
~~~

Keep the printed RUN_DIR; after reconnecting set it to that exact path. Monitor:

~~~bash
tail -f "$RUN_DIR/console.log"
ps -p "$(cat "$RUN_DIR/pid")" -o pid,etime,stat,cmd
cat "$RUN_DIR/result.txt"  # exists after normal command return
python production.py status
python production.py ocr-status
df -h evidence
du -sh evidence
free -h
~~~

Ctrl-C on tail stops only the viewer. Missing result.txt means no recorded exit, not success; verify process and logs. nohup is not an OS service or a guarantee against machine reboot, cgroup eviction or OOM. Use your approved service manager for long-running fleet jobs.

Progress interpretation: native.documents/pages are cumulative stored manifest counts in configured tables; retrieval.documents/chunks are cumulative published counts; OCR statuses reflect current extraction/OCR identity. Record a baseline before each disjoint shard; deltas are useful if destinations are isolated and no other writers. Capture receipt counts are native success, not final vectors. Logs show per-document stage times and provider/embedding runtime progress. Do not sum per-document concurrent rates or use capture-only elapsed as end-to-end time. Use final JSON embedding.coverage for actual vector completion (whole configured retrieval table); a read-only exact query can be expensive, so run it at milestones, not every second:

~~~bash
python - <<'PY'
from production import resolve_configuration
from reuse_materialize import identifiers
from db import get_conn
d = resolve_configuration()
q = d["retrieval"]
table = identifiers(q)["table"]
conn = get_conn()
try:
    with conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute(f"""SELECT count(*),
            count(*) FILTER (WHERE chunk_vector IS NOT NULL),
            count(*) FILTER (WHERE chunk_vector IS NULL),
            count(*) FILTER (WHERE profile_hash IS DISTINCT FROM %s)
            FROM {table}""", (q["_fingerprint"],))
        total, vectors, missing, foreign = cur.fetchone()
        print(dict(chunks=total, embedded=vectors, missing=missing, foreign_profile=foreign))
finally:
    conn.rollback()
    conn.close()
PY
~~~

Do not equate 100% chunk vectors to 100% input documents; reconcile expected distinct source inventory against native and retrieval completion and all failure outcomes. Use periodic status snapshots (e.g. every few minutes) and avoid expensive repeated full-table scans on large corpora. End-to-end docs/min = fully completed unique documents divided by actual wall minutes (including retries and all provider stages). Check current DB and evidence bytes, peak RSS, CPU, provider calls/429, retry rate and p95 stage latency. No semantic accuracy claim from counts alone.

## 6. Larger workload release gate

Do NOT point the current release at 656k or 1.3M PDFs. Six-doc recovery/vector coverage and per-document reconciliation passed. Manually validate source-grounded text, multilingual translation, table/metadata fidelity and review required visual limitations. Resolve the text-only staging/disposal gate before additional real-source processing. Then qualify the seven larger PDFs in bounded shards (start one outlier at a time if memory/storage risk); qualify >4000-page originals, representative 100-doc and sustained 1000-doc workload, compare same workload against legacy main. Use source census page mix and quotas to size fleet. 656000/10 days = 45.56 complete docs/min fleet-wide (68.33 with 50% headroom); 1.3M/10 days = 90.28 (135.42 with headroom). Neither is demonstrated.

Required before scale: source-team text-only policy, approved temporary derivative staging, retry-safe disposal after verified publication and vector completion, upstream deletion coordination, approved textual/structured/metadata/vector retention, failed-document TTL; no source purge from current local-capture receipts. Current release retains all-page PNGs and other derivatives with no automatic cleanup, and 10-GiB preflight free-space floor is a start check, not a continuous disk budget. Cannot defer mandatory disposal to the 600k review milestone. No full original fidelity guarantee after upstream deletion under text-only policy. Native and finish stages can hold full-document state; measure large-doc memory. No unbounded production shards, no deletion script until safe lifecycle qualification. Assign disjoint source shards, approved storage budget and quotas per server; choose batch max_documents to cover the explicit shard, not the corpus. Keep actual runtime settings and per-shard receipts in approved local storage, not Git. Capture/finish/embedding retries stay within original identities; do not change schema or profile during a job.

## 7. Next bounded qualification (do not launch until source handshake gate passes)

Remaining pages 747,778,918,1104,2364,2548,3082 (11541 total). Keep existing six-document inventory until gate passes. Start with one 747-page PDF to isolate large-document memory/disk behavior, then two concurrent 778+918 to measure overlap; qualify larger outliers with bounded admission and compare actual end-to-end rate against main. This is a proposed order, not a mandatory workload cap or a throughput claim. At ~0.98MiB/page observed, first shard ~732MiB and all remaining ~11GiB before overhead; these are estimates not maxima.

After approval and validated temporary disposal mechanism, create a **new** inventory from the configured source root (no copies, moves or original deletion). For the current test set only, select the unique 747-page PDF, confirm identity locally and verify no existing document in the shard. Example selection script, to be executed only after that gate:

~~~bash
python - <<'PY'
import configparser, json
from pathlib import Path
import pymupdf
cfg=configparser.ConfigParser(interpolation=None)
assert cfg.read("config.ini")
root=Path(cfg["DEPLOYMENT"].get("source_root","").strip() or cfg["PATHS"]["docs_root"]).resolve(strict=True)
chosen=[]
for p in sorted(root.rglob("*")):
    if p.is_symlink() or not p.is_file() or p.suffix.lower()!=".pdf":
        continue
    resolved=p.resolve(strict=True)
    if not resolved.is_relative_to(root):
        continue
    with pymupdf.open(resolved) as pdf:
        if not pdf.is_encrypted and pdf.page_count==747:
            chosen.append(resolved)
assert len(chosen)==1, "Expected exactly one 747-page pilot PDF; inspect locally"
out=Path(cfg["DEPLOYMENT"]["receipt_dir"])/"pilot_747.jsonl"
with out.open("x",encoding="utf-8") as stream:
    stream.write(json.dumps({"path":str(chosen[0])})+"\n")
out.chmod(0o600)
print("New inventory:",out,"documents: 1, pages: 747")
PY
~~~

This path-only inventory is for approved bounded no-explicit-deadline qualification, not a replacement for authoritative deadline/hash inventory. Update only DEPLOYMENT.inventory to its printed path once idle. Run census/plan/status/preflight, verify expected one new doc and baseline six/98/304 with unchanged fingerprints. If automatic embedding enabled and approved, use the timed nohup wrapper above; no init on existing tables. Record actual exit code, new document/vector counts, memory peak, disk high-water mark, provider errors and elapsed wall time; verify approved cleanup and source quality before the next shard. Expected cumulative native/retrieval docs7, pages845 after one successful new document; new chunk count unknown. Use actual vector coverage (including old rows), not only status counts. Never run a larger batch merely because preflight free space passes.

## 8. Conversation handoff

Read the latest `docs/PIPELINE_PROJECT_STATE.md` first, then this runbook and architecture. The user runs commands in a private internal SCM checkout; no server access from assistant. Continue from the newest observed server step rather than replay setup. Preserve measured versus estimated results and update the state after each substantive iteration. Current observed server milestone: six native and materialized docs/98 pages, 304/304 vectors, per-document counts matched, all1536 dims, missing/foreign/bad dims0; source-kind256 unspecified_native,44 OCR,4 visual. Evidence96MiB, free33GiB, available RAM21GiB. Read-only audit complete for counts/dimensions and disk snapshot; semantic source QA outstanding. Next implement/qualify text-only disposal and bounded staging, review pilot content, then approved 747-page shard. Do not repeat completed stages. See latest project state for subsequent updates. No credentials, internal file names, exact source paths or private data in Git.

### Existing simple nohup run (operator reported launch)

For the prior `nohup /usr/bin/time -p .venv/bin/python -u production.py run --apply > logs/full_pilot_run.log 2>&1 </dev/null &` command, check `ps -p "$(cat logs/full_pilot_run.pid)" -o pid,etime,stat,cmd`, `tail -n 50 logs/full_pilot_run.log`, `grep -E '^(real|user|sys) ' logs/full_pilot_run.log`, `python production.py status`, and `df -h evidence; free -h`. Process PID is the time wrapper; verify command, not merely PID existence. Native and retrieval counts are cumulative; prior baseline6 docs/98 pages/304 chunks. For isolated same-corpus run, new native or materialized docs/min = (current stage docs-6)*60/actual elapsed seconds. Fully embedded docs/min requires per-document vector reconciliation; current run auto-embeds only after capture and finish pass. No new job while coordinator active. Simple wrapper does not persist exit status; use result.txt wrapper above for future runs. No evidence removal during active work. CPU/memory admission can throttle/recover, not continuous disk guard or automatic recovery after OOM. If unapproved staging or disk pressure, arrange controlled stop and approved disposal with operator; do not blindly delete artifacts. See source handshake and current state.

## 9. Visual quality and persistence audit

Quality is P0 for all images, including text-free figures, micrographs, diagrams, scientific plots and scans. Read [visual quality and text-only persistence audit](VISUAL_QUALITY_AND_TEXT_ONLY_AUDIT.md). Current visual recovery and vector counts are not semantic certification. Conditional base64 vector previews can be present in native/work JSONB; use the bounded receipt audit after the active coordinator is idle, before implementing disposal. Do not assume filesystem-only cleanup suffices. Current full-folder run was reported launched, but outcome/elapsed/current storage not yet provided. First collect README live monitoring outputs, then confirm owner-approved staging/TTL, audit and reconcile. No new job until active run is resolved. Preserve the six completed docs and their vectors.

## Partial-publication embedding recovery (large PDF pilot)

The deployed b965877 run finished with 13 verified captures, 12 publications/49053 chunks and one constrained visual rejection on a 2548-page PDF. After confirming the coordinator is idle, existing CLI supports `python production.py embed-preview` (read-only eligible count), then `time python -u production.py embed --apply --rescan-source` under approved provider allocation. This embeds the isolated configured retrieval table without native/OCR/visual processing. Record coverage, exit and time; 100% table vectors is not 13/13 input completion. No unchanged visual retries. Affected physical page1528; actual rejected response unavailable. New finalization/diagnostic patch pending CI enables backfill after accounted partial failures without changing cache identity; overall failed batch still exits nonzero. It is not concurrent document-scoped embedding or proof of source freshness. Do not deploy until qualified. Keep existing evidence subject to approved TTL/disposal; no manual broad deletion.

### Backfill result and next diagnostic

Actual standalone backfill completed: eligible48749, cumulative SUCCESS49053, coverage49053/49053, missing0/foreign0, discovery_done=true, wall848.65s. Combined separate ingestion and embedding wall5675.84s, excluding idle time; 12/13 publications, one failed PDF remains. No full rerun or repeated backfill. CI for 973a5c7 passed Linux/Windows unit and PostgreSQL; public visual job failed external FDA404, other seven source reports available. Existing deployed code need not change for completed vectors. With coordinator idle, inspect failed physical page1528 locally using receipt capture ID and configured evidence root; read-only visual-probe without --apply can report candidate count and cache readiness. No cloud retry, no source disclosure, no broad cache reset. Continue approved persistence audit and quality-preserving lifecycle improvements.

### Performance iteration: shared visual runtime (pending CI)

The new optional [DEPLOYMENT] shared_visual_runtime=true uses one bounded visual reader/network pool and quota across finish documents. Default false preserves serial document admission. Do not enable on server until CI/representative test. It does not raise provider quota; configured workers remain aggregate. Visual HTTP sessions now thread-owned/reused; runtime_metrics and stage_gate wait/service logs distinguish worker-time sums from wall. No cache identity change. Existing 12 publications/49053 vectors must not be rerun for benchmarking. Remaining page1528 is apparently a sparse form; inspect selected OCR kind/status/error and source text coverage locally, do not bypass text-free visuals or invent observations. Source contract unchanged.

### Bounded materialization overlap (pending CI)

Optional [DEPLOYMENT] finish_materialize_workers=2 permits two independent materialization documents, bounded by finish_workers and materialize_workers. Default1. Translation workers and RPM remain aggregate; two documents do not double provider concurrency. With OCR8 and materializers2, pool minimum13; measure RSS and DB utilization first. New logs: stage_gate wait/service, visual_metrics, materialize stage load_source/chunk_metadata/translation/publish, translation rows/batches/characters. Timing sums not wall. Do not enable on current server until regression and fixed workload qualification. No new ingestion or disposal of evidence without source handshake approval.


### Completed-run timing audit (no ingestion or provider calls)

Inspect numeric receipt metrics from the actual completed 13-document pilot before any new run. Supply the actual receipt path; do not use a guessed file or share its raw contents. This works with the already deployed implementation. Nested phase timings overlap; report each independently, not the sum of all columns.

~~~bash
python - <<'PY'
import json
from collections import Counter
from production import resolve_configuration
d=resolve_configuration()
files=list(d["receipts"].glob("20261128T083328-*.jsonl"))
assert len(files)==1, "Select the actual full-folder receipt"
rows=[json.loads(line) for line in files[0].read_text().splitlines()]
fresh=[r for r in rows if r.get("native_status")=="SUCCESS"]
print("Receipts:",len(rows),"new native:",len(fresh))
totals=Counter()
for r in fresh:
    print("PDF pages:",r.get("pages"),"wall_s:",r.get("elapsed_seconds"),
          "rendered:",r.get("rendered_pages"),
          "evidence_MiB:",round(r.get("evidence_image_bytes",0)/1024**2,2))
    for field in ("stage_timings_seconds","evidence_timings_seconds"):
        metrics=r.get(field,{})
        print(field,json.dumps(metrics,sort_keys=True))
        for key,value in metrics.items():
            if isinstance(value,(int,float)) and not isinstance(value,bool):
                totals[field+"."+key]+=value
print("Fresh-document worker seconds (overlapping levels):")
for key,value in totals.most_common():
    print(key,round(value,3))
PY
~~~

The screenshot of physical page1528 appears to be a sparse continuation form, but visual selection must be diagnosed using actual source/OCR rows, not a whitespace heuristic. Read-only query of selected job kinds and OCR outcomes, no source text or IDs printed:

~~~bash
python - <<'PY'
import json
from production import resolve_configuration
from deferred_ocr import tables,settings,ocr_fingerprint
from db import get_conn
d=resolve_configuration()
files=list(d["receipts"].glob("20261128T083328-*.jsonl"))
assert len(files)==1
rows=[json.loads(line) for line in files[0].read_text().splitlines()]
matches=[r for r in rows if r.get("doc_id","").startswith("c8a5fea3ad98")]
assert len(matches)==1
r=matches[0]
n=tables(d["capture"])
conn=get_conn()
try:
    with conn.cursor() as cur:
        cur.execute("SET TRANSACTION READ ONLY")
        cur.execute("SET LOCAL statement_timeout = '15s'")
        cur.execute(f"""SELECT length(chunk_text),jsonb_array_length(elements)
            FROM {n['published']} WHERE doc_id=%s AND source_hash=%s
            AND page_number=%s""",(r["doc_id"],r["source_sha256"],1528))
        print("Native chars / elements:",cur.fetchall())
        cur.execute(f"""SELECT j.kind,j.status,count(*),
            sum(length(j.ocr_text)),avg(j.confidence),
            count(*) FILTER (WHERE j.error_code='NO_OCR_TEXT'),
            count(*) FILTER (WHERE j.error_code LIKE 'low_confidence_%%'
                              OR j.error_code LIKE 'missing_word_confidence%%')
            FROM {n['ocr']} j JOIN {n['docs']} d ON d.doc_id=j.doc_id
            AND d.source_hash=j.source_hash AND d.extraction_hash=j.extraction_hash
            WHERE j.doc_id=%s AND j.source_hash=%s AND j.page_number=%s
            AND j.ocr_hash=%s GROUP BY j.kind,j.status ORDER BY 1,2""",
            (r["doc_id"],r["source_sha256"],1528,ocr_fingerprint(settings(d["capture"]))))
        print("Kind/status/jobs/OCR chars/mean confidence/no-text/low-confidence:")
        for row in cur.fetchall(): print(row)
finally:
    conn.rollback()
    conn.close()
PY
~~~

No private source content in Git. These metrics do not establish visual semantic accuracy or cleanup eligibility. Do not retry the failed page unchanged; a proper quality-reviewed form/text-only route must preserve all source text and still route genuine text-free figures.
