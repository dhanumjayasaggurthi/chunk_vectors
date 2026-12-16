# Project continuity and qualification checkpoint

**Last updated:** 2026-12-16 (America/New_York)  
**Status:** IN PROGRESS — NOT RELEASE QUALIFIED. No production deployment or merge authorized by this checkpoint.

This document is the resumption entry point for future sessions. It is a dated snapshot of evidence, not a substitute for checking the live PR and current code. For design/contracts read [ARCHITECTURE.md](ARCHITECTURE.md); for commands and recovery read [OPERATIONS.md](OPERATIONS.md); for fidelity/release criteria read [PRODUCTION_QUALIFICATION.md](PRODUCTION_QUALIFICATION.md); for operator-observed quota ceilings read [GCP_QUOTAS.md](GCP_QUOTAS.md). Update this checkpoint at the end of each work session.

## Repository and exact resume point

- Repository: `dhanumjayasaggurthi/chunk_vectors`.
- Existing draft [PR #9](https://github.com/dhanumjayasaggurthi/chunk_vectors/pull/9), head branch `fix/regulatory-fidelity-qualification`, base branch `feat/regulatory-production-hardening`.
- Last fully observed candidate CI head: [1e6dcd6e50857a43052f1ef84cd2b93aae0ea116](https://github.com/dhanumjayasaggurthi/chunk_vectors/commit/1e6dcd6e50857a43052f1ef84cd2b93aae0ea116); observed base `c4f75815fd9759e1006e64fc94752849bd7bcf11`; CI PR merge checkout `d1fe969aed2989f204a96b36f1bf6d62ef47849d`. PR was open, draft, unmerged at observation.
- The next commit containing this document also adds a test-only checksum-pinned local public-PDF replay option and its regression tests. Its new CI is **not** covered by the preceding run IDs. Resolve the current head using the PR and inspect its actual CI before making any claim. Do not assume this document's containing commit has passed CI.
- Production deployed SHA, live configuration, actual failed document URIs/IDs and live recovery execution were **not independently verified** in this session. Obtain them from the authorized operator environment rather than guessing.

## Non-negotiable constraints

1. Preserve the existing ingestion architecture, checkpoints, successful publications and the 26-column `multilingual_v1` retrieval contract/companion relations. No new physical tables, columns, indexes, views, generated-column definitions or altered field meanings for this work. Metadata extension values belong in existing JSONB namespaces; do not overload scalar fields.
2. No production deployment, merge, DDL, quota change, blind recapture/re-embedding, or deletion of authorized source/evidence as a side effect of qualification. Do not change active profile/fingerprints implicitly. Coordinate explicit versioned recapture and retrieval cutover if semantics change.
3. Fidelity and sustained throughput both matter. Do not trade content completeness for speed. Preserve original text, structure, geometry, clinical/numeric values and provenance. Distinguish native facts, OCR transcription, model observations and unresolved content. No inferred checkbox states or model numeric estimates.
4. Do not introduce arbitrary document-page caps; qualify genuine originals across the size strata and existing explicit resource bounds. At minimum include a real 500+ page mixed-content PDF and a real original at least 6,000 pages, not copies concatenated together or synthetic fixtures. Required full-document checks cannot be replaced by sampling.
5. Actual production sources, receipts, credentials, logs and source extracts remain in approved environments. Public sources used in qualification must have recorded locator, SHA-256, size, physical page count, feature inventory, profiles and test output. A local checksum pin proves byte consistency, not regulator authenticity; verify provenance independently.

## What is already implemented on the candidate branch

| Capability | Implementation / evidence | Qualification status |
|---|---|---|
| Retained OCR crop boundaries | One rendered-pixel per edge plus historical 0.001 pt floating-point allowance; original bbox and actual pixel bbox preserved; larger bounds rejected. Code in `visual_evidence.py`; crop recovery regression in `tests/test_deferred_ocr.py`. | Unit and PostgreSQL fixture pass on observed candidate. Live recovery not run/verified. |
| AcroForm checkbox/radio projection | `pdf_processor.py`, `page_stage.py`, `extracted_source.py`, `deferred_ocr.py`, `processing_profile.py`, `production.py`. Opt-in `[DEPLOYMENT] capture_form_widgets=true`, default false. Visible widgets projected into existing TEXT elements with source geometry/state and explicit UNRESOLVED; no generated text in native full-page OCR routing threshold. Extraction fingerprint changes on enable. | Synthetic regression pass; real CIOMS had 15 unresolved of 15. Not production-qualified; keep disabled. |
| Multivalue identifiers | Existing `metadata_refresh.py` + `profiles/metadata_identifiers.example.json`: `match_policy=all`, typed application pairs via named regex groups, page/offset evidence, existing JSONB. Expanded reference regex and public protocol assertion. | Rule regression and two protocol publication tests pass; each public example has one distinct protocol value. Multi-value recall/precision across real documents and live DB write costs not established. |
| Public benchmark repeatability | `tests/public_visual_evidence_benchmark.py` optional `--local-pdf` + `--source-sha256` for one named public case; bounded disposable copy, hash verification before rendering, no input-file deletion or report overwrite, acquisition mode in report. Live download remains default; no failure is converted to a pass. | Two new focused local unit tests passed on Python 3.12.16 / PyMuPDF 1.26.6 using the actual helper and CLI validation; full CI on this edit and full local-original benchmark still pending. Repo renderer pin is 1.28.2. |

## Latest observed CI and real-source evidence

The following results are tied to **1e6dcd6e50857a43052f1ef84cd2b93aae0ea116**, not a future head. Read logs, not just status colors.

| Workflow / job | Observed result and scope |
|---|---|
| [Main ingestion reuse and performance tests](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799494) | SUCCESS. Linux/Windows Python 3.11/3.13 unit jobs and [PostgreSQL integration](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799494/job/153537931171) passed; `test_boundary_recovery_verifies_local_crop_and_preserves_other_jobs` passed. This resolves the previous fixture failure (0.37 pt exceeds 1 pixel at 200 DPI); not proof of production recovery. |
| [Rich document extraction and translation validation](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799588) | FAILURE. Unit, both Windows visual jobs, public visual cases, public DOCX, public language routing, public regulatory metadata, 10 of 11 visual evidence matrix jobs succeeded. Standalone synthetic-stress job skipped; synthetic_long_document matrix case did pass. Only failed job: current FDA form source download. |
| [Current FDA MedWatch 3500A](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799588/job/153538011493) | **BLOCKED — source unavailable to CI**. HTTP 404 at FDA anti-abuse apology endpoint after redirect from configured URL. No current-form extraction evidence or SHA was obtained. Keep test and distinguish from algorithm failure. |
| [Public language routing](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799588/job/153537932682) | SUCCESS; English 48 pages, French 51, Spanish 50 and explicit mixed-text routing cases. Earlier Spanish 429 no longer reproduced. Not independently annotated chunk-level translation quality. |
| [Public regulatory metadata](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799588/job/153537932847) | SUCCESS; SCR-016 78 pages, 280 retrieval chunks (91 table-summary chunks); SCR-012 85 pages, 352 retrieval chunks (98 table-summary chunks). Each protocol value and evidence offset verified. Source hashes below. |
| [EMA Balversa](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799588/job/153538011552) | SUCCESS; 167/167 retained pages pixel-exact and verified after temporary source removal; replay skipped 167, one missing page recaptured; 28 figure candidates. Strict native validation was null; not a full semantic, OCR or table recall benchmark. |
| [Historical FDA MedWatch 2015 layout](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799588/job/153538011620) | SUCCESS; 3/3 strict native pages, 5 structured tables, 13 deferred regions, 0 projected widgets, 3/3 pixel-exact. No evidence that flattened marks were interpreted. Mock disposal explicitly not purge-safe or semantically verified. Not equivalent to current form. |
| [CIOMS suspect reaction](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799588/job/153538011443) | SUCCESS mechanical checks: one page without native text, 15 projected form widgets, **15 unresolved**, zero deferred regions in strict native diagnostic. This is a required form-state fidelity investigation, not a pass for checkbox state or OCR. |
| [Public DOCX evidence](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799588/job/153537933087) | SUCCESS mechanical checks for two MHRA documents; 106 and 89 prepared logical chunks, 14 and 11 unresolved items respectively; no universal semantic completeness claim. |
| [Synthetic 3,001-page stress](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49830799588/job/153538011508) | SUCCESS; whole synthetic document reconciled, four missing pages recaptured. Tiny generated pages; scheduler/replay only. Not a real large regulatory original, mixed workload or end-to-end throughput proof. |

Verified public source SHA-256 values from job logs:
- SCR-016: `d9c683633332d70d8c534f0f314afc97d88f65b21e1d8d03b314574bca6f31ad`.
- SCR-012: `ba8a0a81619e913a65a62912b51d3d949032e07b5f9c6fca22fbd57cc365d3f6`.
- EMA Balversa: `b4ddac626c59eb8bc57bb7e84b727e6b822b07b0fc770f5c3a513f57119dd04f`.
- Historical FDA MedWatch: `a1b6cb25b605d02a94110286dacf935ed3124130a701a9e1f4ddbb2d97073c39`.
- CIOMS: `e6f6bad7ad09225e30d8b0e4dec1f033732260db0464439ff94d0e17e8a805dc`.

Prior failed run IDs [49822355989](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49822355989) and [49822355750](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49822355750) are historical; do not present their fixture/Spanish failures as still open without rerunning. Preserve the history. Full source sizes and source manifests are to be recorded in the authorized qualification corpus, not guessed from these logs.

## Production incident still open

Operator-provided snapshot (not fresh live DB verification): 103 references, 94 completed (93 skipped/one success), 9 failed; 100 native manifests, 11,270 pages, 94 published IDs, 33,262 chunks, 94 translation pending. OCR counts 710 TEXT_READY, 1,948 VISUAL_PENDING (OCR routing state, not outstanding publication count), 69 FAILED_TERMINAL crop-region assets in one 89-page document. Five failures VISUAL_NUMERIC_OBSERVATION; two ValueError and one UntranslatableCharacter without native manifests. Do not assume these are current totals or that the underlying native errors are diagnosed.

In the authorized environment, stop/drain managed ingestion, identify exact doc_id and capture/error evidence, preview `production.py ocr-recover-crops --doc-id FULL_ID` (without `--apply`), compare with snapshot (expected 69 verified only if same incident and unchanged state), investigate any discrepancy. Apply only with approval; verify OCR and publication, preserve successful outputs. Obtain exact SQLSTATE/message for encoding errors; do not globally strip Unicode or relax numeric guards. See [qualification incident and recovery](PRODUCTION_QUALIFICATION.md#incident-evidence).

## Next actions, in order

| Priority | Task | Done when |
|---|---|---|
| P0 | Re-read PR current SHA and fetch current CI/jobs/artifacts. Recheck changed-files diff and regression of local replay helper. | Evidence recorded against the exact current revision; no inherited CI claims. |
| P0 | Acquire current FDA 3500A from its official source through approved access; retain approved public original, date and hash. Run same benchmark via the local mode below when live endpoint is unavailable. Do not replace it with historical form. | Current form's provenance/bytes/page count and full mechanical benchmark report exist; source access failure remains separate from semantic checks. |
| P0 | Investigate CIOMS 15/15 unresolved widgets and source-to-chunk behavior. Inspect original PDF /AS, /V (including inherited field values), /AP normal appearances, geometry, flags and rendered mark versus ground truth. Test radio groups, explicit off, missing/contradictory appearances, hidden/flattened/raster marks and ambiguous states; examine whether table overlap/splitting or OCR routing loses evidence. | Independent checked/unchecked/ambiguous truth plus regression and provenance; unresolved required elements explicitly accounted. Do not mark all blank/off or enable the opt-in based on assumptions. |
| P0 | Run approved production incident preview and obtain exact error receipts; preserve existing checkpoint and publication state. | Verified recovery/remaining failures with exact IDs, SHA and evidence; operator approval for any apply. |
| P1 | Acquire genuine regulatory PDFs across prescribed strata including 500+ page mixed-content and at least 6,000 physical pages. Validate original hashes/bytes/pages/features before benchmark. | Whole-document source/native/evidence benchmark reports with no silent page truncation; independent truth set. |
| P1 | Improve missed-table detection and content-to-chunk reconciliation; address flattened/raster widgets, multi-page/rotated/borderless/merged table cases and Unicode. Reuse existing stages and schema. | Source -> elements -> chunks reconciliation and independent cell/mark coverage, critical facts and citations; explicit unresolved dispositions. |
| P1 | Qualify multi-value metadata associations, backfill and JSONB consumer queries on representative approved corpus, keeping scalar fields intact. | Per-value precision/recall, paired groups and evidence, write cost, idempotency and unchanged vector/checkpoint tests. |
| P1 | Independently validate translation, embedding and retrieval, then baseline vs candidate full pipeline on approved production-equivalent infrastructure with short + very large sources concurrently. | Coverage, accuracy, p95/p99, peak RAM/disk, published pages/hour, failure/retry rates, DB amplification, provider units and cost meet agreed thresholds. No measured target or full end-to-end result supplied yet. |

Large-source candidates (locator/reported page count only, unverified original bytes and not yet processed):
- FDA FAERS HCQ [100120 6953 PDF](https://www.accessdata.fda.gov/drugsatfda_docs/nda/2020/FAERS%20Detailed%20HCQ%20100120%206953.pdf), reported 8,732 pages.
- FDA FAERS remdesivir [101320 7186 PDF](https://www.accessdata.fda.gov/drugsatfda_docs/nda/2020/FAERS%20Detailed%20Remdesivir%20101320%207186.pdf), reported 1,339 pages.
- FDA [2025 multidisciplinary review candidate](https://www.accessdata.fda.gov/drugsatfda_docs/nda/2025/219616Orig1s000MultidisciplineR.pdf), size and feature mix unverified. These references do not satisfy any corpus gate yet. The first two are table-heavy candidates, not verified mixed forms/chart coverage.

### Reproducible commands (non-production)

Run from the qualified branch and repo root with requirements installed. Use public sources only in these benchmark scripts; actual incident recovery uses authorized operator environment instead.

```bash
python -m unittest discover -s tests -p test_public_visual_evidence_benchmark.py -v
python -m unittest discover -s tests -p test_deferred_ocr.py -v
python -m unittest discover -s tests -p test_metadata_refresh.py -v

# Default live public endpoint; remains a real failure if source cannot be read.
python tests/public_visual_evidence_benchmark.py \
  tests/public_visual_evidence_sources.json public_visual_report.json fda_medwatch_3500a

# Approved, independently acquired public original; record provenance and digest
# in a corpus manifest first. Replace placeholders with verified values.
python tests/public_visual_evidence_benchmark.py \
  tests/public_visual_evidence_sources.json public_visual_local_report.json fda_medwatch_3500a \
  --local-pdf /approved/public/form3500a.pdf --source-sha256 RECORDED_64_HEX_SHA256

# Complete genuine large PDFs (one --local-pdf per document).
# Default native CLI size cap is 32 MB; currently supports up to 256 MB.
# Select an approved value; if original exceeds it, diagnose benchmark's guard
# before adjusting test-only limits. Do not split the PDF or weaken production.
python tests/online_public_regulatory_benchmark.py --documents 1 --min-pages 1 \
  --max-pages 0 --process-pool --production-tables --max-download-mb 256 \
  --local-pdf /approved/public/verified-large-original.pdf --report native_large.json
```

The visual benchmark's existing `max_download_bytes` applies to local copies too; if a larger verified original is needed, record an explicitly approved benchmark config and storage budget. The visual report scope is rendered-page integrity/replay plus listed native diagnostics, not semantic proof. Do not commit downloaded originals, reports containing sensitive evidence or local config.

## Resume protocol for the next conversation

1. Read root [AGENTS.md](../AGENTS.md) and this document on the **actual PR head branch**, then architecture/operations/qualification docs as needed. Fetch the latest PR metadata, changed files, current SHAs and CI, including failures/skips. If repo access is unavailable, say so; do not reconstruct code or output from memory.
2. Treat this snapshot as evidence only within the recorded revision/run. Use explicit statuses: VERIFIED (evidence + scope), IMPLEMENTED/UNQUALIFIED, FAILED, BLOCKED (reason), NOT RUN. Unavailable, skipped, mocked or synthetic tests never count as a real-source production validation pass.
3. Confirm what changed since this checkpoint via diff. Resume the first unresolved priority that can be executed safely with available evidence. Do not start a duplicate PR, redesign the pipeline, rerun completed live batches, or rework passing behavior without a reason. Re-run relevant regressions against new code.
4. When evidence is missing, obtain it or state exactly what is unknown and why. Cite actual artifact paths/run/job IDs or commands and exact results; distinguish source facts, operator reports, test outputs, hypotheses and future requirements. No invented URLs, file contents, page counts, throughput, successful runs or production state.
5. Before ending, update this document and relevant qualification docs with the latest observed head SHA, exact outcomes, evidence paths/links, code/config changes, preserved constraints, blockers and next action. Commit to the same PR branch unless explicitly directed otherwise. Leave release gate closed until independent acceptance evidence and owner authorization.

**Release decision: NO-GO.** A green unit suite, passing native capture, page pixels or a successful publication cannot certify semantic completeness, safe purge or sustained throughput. Current FDA access, unresolved CIOMS widgets, real long-source corpus, live incident recovery and end-to-end fidelity/performance remain open.
