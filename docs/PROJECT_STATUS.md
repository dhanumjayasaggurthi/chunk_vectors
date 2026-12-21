# Project continuity and qualification checkpoint

**Last updated:** 2026-12-21 (America/New_York)  
**Status:** IN PROGRESS — NOT RELEASE QUALIFIED. No production deployment or merge authorized by this checkpoint.

This document is the resumption entry point for future sessions. It is a dated snapshot of evidence, not a substitute for checking the live PR and current code. For design/contracts read [ARCHITECTURE.md](ARCHITECTURE.md); for commands and recovery read [OPERATIONS.md](OPERATIONS.md); for fidelity/release criteria read [PRODUCTION_QUALIFICATION.md](PRODUCTION_QUALIFICATION.md); for operator-observed quota ceilings read [GCP_QUOTAS.md](GCP_QUOTAS.md). Update this checkpoint at the end of each work session.

## Latest checkpoint — verified staged CFR continuation; table-note evidence candidate (2026-12-21)

**Extraction first; API deferred; NO-GO.** Exact reviewed head `0961fffb96c9661802e4fc736aba9af5e4643509`: [ingestion CI](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50843757413) and [embedding CI](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50843757466) PASS. [Pinned CFR job](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50843757401/job/156922436123) passed native all-page capture, corrected physical-band CLI gate, keyed structured extraction pages 415–417, layout/sample replay, and new staged continuation pages 416–419. All 30,829 annotated glyph centers covered exactly once; 261 body rows, four spanning labels, 269 original rows, 266 projected rows with three repeated headers removed, exact original page/row provenance and selected wrapped/duplicate-code cell oracle. Original source grid retained. Only baseline structured coverage remains failed in the CFR job, 16.1%; no universal semantic publication certification. Keyed materialization guard stays.

Next candidate: read-only `table_note_evidence.py` over existing native runs and table geometry. Profile `profiles/regulatory_table_note_evidence.example.json`; exact caption identity and continuation heading, explicit Notes start, adjacent pages and competing-caption/table stop; all source blocks below caption retained, no inferred note-body boundaries. Selected superscript run evidence must be source-flagged and uniquely inside a cell. BALATON original visual page 111 verifies five marker labels, text index identifies Table 1 note pages 114–117 and next Table 2 at 118. New public gate pending; note rendering unavailable, not full definition/body qualification. No production writes, schema, active profile, model or API changes. Next: inspect actual note probe results, resolve marker detection and note-body boundaries without guessing, then scanned/borderless layouts and reading order. See [detailed evidence](TABLE_RETRIEVAL_QUALIFICATION.md).

## Previous checkpoint — staged open-sided extraction and continuation (2026-12-21)

**Scope: extraction first; SmartHub/API deferred. NO-GO for production.** On exact reviewed head `428ed70a28d8da05f4e5f038b6dac4589371ecd8`, [ingestion CI](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50833884246) and [embedding CI](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50833884314) passed. The [CFR pinned original job](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50833884833/job/156887922700) processed all 1,171 native pages and passed the NEW opt-in keyed staged extraction gate: pages 415–417 yielded 4/68/69 rows, three columns each, 15,916/15,916 annotated glyph centers covered once, successful existing JSON serializer/reader roundtrip (mock DB cursor). Default detector still fails at 2,557/15,916 (16.1%). The physical-band probe JSON gate was true but CLI returned TypeError from int(None); fix added, not a coverage failure. Independent intermediate-band row association for pages 416–419 passed ordered 261 data-row keys and 4 spanning labels, selected exact wrapped/duplicate-code rows and 30,829/30,829 annotated glyph centers. No universal logical-row or live DB publication certification.

Current follow-up fixes exit code, adds captioned keyed fragment linking using verified source-bound grids, matching full caption/explicit continuation/header/column positions, and runs independent oracle against actual reloaded cells with row provenance. Existing semantic projection guard remains; no publication or schema changes. New CI must be checked. See [TABLE_RETRIEVAL_QUALIFICATION.md](TABLE_RETRIEVAL_QUALIFICATION.md). Next after this gate: independently validate table footnote extraction/association; scanned and borderless tables; exact reading order and section/paragraph fidelity. FDA large/BMER and NIH acquisition blockers remain. Do not merge or deploy.

## Previous checkpoint — extraction first (2026-12-21)

Operator explicitly deferred API work. The 1.0-point cell spacing candidate passed the real BALATON selected source oracle at b3aed92 (all five strict labels/marks, one linked table); ingestion and embedding suites passed. DOCX sparse grid extraction passed direct OOXML parity on both MHRA originals (4 tables, 78 rows, 224 cells, 124 gridSpan and 9 vMerge) at 14ea967. CFR physical-band evidence covers 15,916/15,916 sampled glyphs; logical associations unresolved. Font-scoped Symbol mapping passed all nine independent scientific-symbol cells at 3941500. Added a keyed, extraction-only open-sided source grid candidate with source evidence binding; fresh CI required. No API changes. Keep existing architecture, schemas and active production profiles unchanged. Revision 1180fe7 passed ingestion and embedding CI; BALATON selected original passed the five independent mark/blank checks and the one-table continuation gate for pages 111–113, but failed label spacing. Source has unresolved private-use glyphs for mathematical signs. Added a qualification-only configurable cell x tolerance with exact non-whitespace cell equivalence, extraction fingerprint separation and public-only diagnostics. The new revision needs its own CI. CFR open-sided geometry, logical row reconstruction, footnotes, DOCX whole-table structure and scanned tables remain open. See [TABLE_RETRIEVAL_QUALIFICATION.md](TABLE_RETRIEVAL_QUALIFICATION.md). No API changes.

## Previous checkpoint — table fidelity, intact-grid policy and SmartHub (2026-12-21)

**Read [TABLE_RETRIEVAL_QUALIFICATION.md](TABLE_RETRIEVAL_QUALIFICATION.md) first for the latest work.** Direct draft PR #10 to main on the same qualification branch. Current candidate includes page-order/link repair, configurable whole-detected-grid projection, explicit embedding exclusion and selected real-source regression workflow. This is not a production extraction or retrieval qualification; native open-sided coverage, scanned cells, merged headers, footnotes, DOCX whole tables, downstream contract and throughput are unresolved. No production writes, no schema changes. Resume from the live PR and current CI; historical evidence below is not current-commit evidence.

## Previous checkpoint — OCR fragmentation and delivery capacity (2026-12-20)

Operator-provided test inventory: 103 source references, 99 SUCCESS, four FAILED (UntranslatableCharacter, VISUAL_NUMERIC_OBSERVATION, two ValueError). The native page and retrieval error tables shown were empty; inspect failure-stage receipts and local logs, not just those tables. Published chunk totals: native 27,492 (1,399 under 50 chars), table_summary 6,523, OCR 736 (211 under 50 chars, 169 under 10 chars), visual_model 54. These are operator observations, not independent semantic validation.

Baseline branch head `a35f797ca6af6cc9628fb87d4441ffb1f384693c`: ingestion CI [50355136703](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50355136703) SUCCESS; rich-document [50355136669](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50355136669) and pinned-original [50355136843](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50355136843) FAILURE. No qualification pass inferred. Candidate: opt-in chunking.ocr_context_mode=page_regions_v1 packs nearby OCR regions within one page and token budget, retaining each asset's original offsets and provenance in existing JSONB. No new schema, no inferred table associations or checkbox states. Legacy profiles unchanged. One additional bounded visual recovery attempt for numeric contract rejection; numeric guard unchanged. Regression tests added; candidate CI and live DB/provider verification pending. Existing profile hash gate intentionally remains: do not enable packing against a populated incompatible destination. A coordinated same-table migration/backfill with downstream approval is still required; never drop or truncate existing publications. No new physical tables requested.

Public CIOMS form visually inspected: field labels, blank boxes and marks require explicit evidence and not inferred state. Public CFR and FDA PDF retrieval unavailable in this session; no new real-source extraction or speed benchmark performed. Continue existing full-original workflows and validate on approved production examples before rollout.

48-hour delivery objective: 200,000 docs / 48h = 4,167 successful publications/hour (69.44/min). At roughly 4.4 publications/min observed in the short operator test, theoretical minimum ~16 equivalent hosts; capacity and OCR/vision shared quotas, DB throughput, representative page mix and tail latency must be measured. No quotas changed. Prioritize exact failure-stage diagnostics, independent source-to-chunk coverage, scanned table/form tests and adaptive OCR routing (not implemented here). No production deployment authorized by this checkpoint.

## Previous checkpoint — independently measured structured-cell coverage (2026-12-16)

This checkpoint supersedes earlier status for the same items. Reviewed exact candidate head `370d3e2df7d2d902029de64866df1173fcda2263`.

### CI results for that revision (not for the next commit)

- [Ingestion CI 49842640569](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49842640569): SUCCESS; Linux and Windows 3.11/3.13 and PostgreSQL integration all passed.
- [Rich document CI 49842640565](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49842640565): FAILURE; public FDA form HTTP 404 [job 153580201266](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49842640565/job/153580201266) and English EMA document HTTP 429 [job 153580108911](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49842640565/job/153580108911). Other executed jobs passed; standalone synthetic stress skipped. [CIOMS real-source regression](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49842640565/job/153580201231) verified pinned source and 15 UNCHECKED, zero unresolved.
- [Pinned original CI 49842640765](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49842640765): FAILURE overall; the [CFR job](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49842640765/job/153580109225) succeeded with full 1,171/1,171 native pages, 0 page errors, 22 structured fragments, 75 source table rows, 92.965 s native wall time, 12.596 native success pages/s, worker peak RSS 377,976 KiB. The [HCQ job](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49842640765/job/153580109188) failed at acquisition (curl HTTP 404); no extraction was attempted. Not an algorithm failure, and not a large-source qualification pass.

### Independent annotated source-region and button-state diagnostics

Evidence: [public_region_audit_evidence_2026-12-16.json](public_region_audit_evidence_2026-12-16.json). Local checksum-pinned official originals, Python 3.12.16 / PyMuPDF 1.28.2. Test-only utilities and explicit annotations on current branch; no production extraction/fingerprint/schema changes. 

The CFR detector relies on closed ruled cells. The independently observed table on physical pages 415–417 has two internal column separators, open outer edges, intermittent horizontal rules, and wrapped/section-label rows. Page 415 has no detected grid. Pages 416/417 each have a detected **two-row, one-column fragment**, not the full three-column table. The previous aggregate table counts do not represent complete tables.

| Physical page | Source nonspace glyph centers within annotated table | Unique structured-cell coverage | Uncovered by structured cells |
|---|---:|---:|---:|
| 415 | 282 | 0 | 282 |
| 416 | 7,652 | 1,624 | 6,028 |
| 417 | 7,982 | 933 | 7,049 |
| Total | 15,916 | 2,557 (16.1%) | 13,359 |

Zero multiply covered glyph centers in these regions. Source glyph center membership is necessary, not sufficient to establish correct cell text, logical rows, or loss from raw native text/retrieval. All three native page statuses were mechanically successful. The independent annotation for page 415 has two physical body rows, three columns, and expected source strings; the test-only explicit-cell extraction exactly matched both rows, including dot leaders. This is an oracle for a future detector, **not automatic table recovery or semantic certification**.

New `tests/public_table_region_audit.py` validates source hash/page count, measures original glyph-center coverage by actual structured source cell geometry, and verifies annotated physical cell text. `tests/cfr_table_region_annotation.json` is the pinned real-source fixture. `--require-complete` intentionally returns exit 1 for this observed gap and writes report first. Pinned CI has a separately named CFR coverage gate after native extraction and uploads both reports even on failure. A negative geometry gate must not be hidden by native page-success metrics. Do not promote the manually annotated physical grid into production table semantics. Next detector work must use original source evidence to preserve open-sided columns, section/merged row spans and cross-page continuity, reject boundary conflicts, and independently compare membership, text, logical rows and chunks. No unapproved default changes.

FDA MedWatch: 131 checkbox crops rendered side-by-side at 5x appeared blank on independent visual review; all 131 actual crops are pixel-identical with annotations on/off. All 131 explicitly select Off, have missing normal Off, and have down Off. Raw effective value ancestry audit: 54 direct `/V /Off`, 77 empty-string ancestor values (the direct /V keys on those widgets are absent); all 131 still project UNRESOLVED. Neither visual blank nor parent empty string implies a clinical negative answer. Do not invent normal Off appearances. New `tests/public_form_widget_audit.py` verifies source SHA, counts direct/ancestor value categories with bounded traversal, and compares annotation-on/off crop pixels without inference. This establishes visual template ground truth separately from valid field-state interpretation; opt-in remains disabled.

### Large original native checks and observability

The already verified 8,732-page HCQ original is locally accessible. On the exact original, strict native extraction and source-table injection succeeded on individually selected pages 1, 2, 100, 1,000 and 8,732 (2, 2, 4, 3, 4 structured fragments respectively), not a full extraction. Streaming prefix test using the real iterator emitted complete first 24 native pages (first 8 at 16.21 s, 16 at 17.33 s, 24 at 18.28 s, including original parse/open; prefix timing excludes table injection). The old full native attempt had not emitted a final report at last observation; do not claim completion or depend on local process persistence. Benchmark worker progress now uses flushed bounded JSON stdout every 500 attempted pages, including input hash and errors-so-far; avoids relying on inherited multiprocessing logging. Attempted-page progress is not a completion claim. Full original run is still required with a complete validated report. Approved offline original can be supplied to the existing local PDF runner where CI cannot acquire it.

24 focused local tests passed (four new audit tests plus 20 existing OCR/local-replay tests). Actual table-coverage gate intentionally failed (exit 1); actual FDA audit succeeded as diagnostics while projected state remains unresolved. No production state or change to active semantics. Latest follow-up's CI must be checked against actual new commit SHA.

Reproduce from repository root with pinned requirements and verified original paths:
```bash
python tests/public_table_region_audit.py --pdf /approved/public/cfr21v8.pdf --annotation tests/cfr_table_region_annotation.json --report cfr-table-coverage.json --require-complete
python tests/public_form_widget_audit.py --pdf /approved/public/fda3500a.pdf --source-sha256 d9f3e6b6b9fcd5c8d38fda4989c50e73ce77e15ef657476a5e04a968dc2bd382 --report fda-widget-audit.json
python -m unittest discover -s tests -p test_public_region_audits.py -v
```

**Resume next:** implement and test bounded open-sided grid recovery against the pinned annotation under an explicit opt-in; verify no regression on closed/nested tables or column spans and correct logical rows/chunks before claiming production fidelity. Verify full HCQ native result in an authorized environment with the pinned original. Maintain source identity and separate observed visual blankness from field and clinical semantics. Current production incident, semantic/translation/retrieval validation, production-equivalent throughput and owner acceptance remain outstanding. **NO-GO**. No production deployment, DDL, quota, active profile, publication changes or merges.

## Latest checkpoint — public originals acquired and real-source regressions (2026-12-16)

This section supersedes the older snapshot below where outcomes differ. Base checkout for the local follow-up: `db47aa92094ae30bbae92f225c1b55161a296f8b`. Its [ingestion CI 49840585377](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49840585377) completed SUCCESS (all four Linux/Windows unit jobs and PostgreSQL integration). Its [rich-document CI 49840585482](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49840585482) completed FAILURE: current FDA form [404](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49840585482/job/153573231389) and EMA French [429](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49840585482/job/153572819077); other executed jobs succeeded including the new local-PDF unit tests. Standalone synthetic stress skipped. These are the base commit's results, not the new follow-up commit's CI.

**New evidence:** [public_source_evidence_2026-12-16.json](public_source_evidence_2026-12-16.json) records actual public source URLs, hashes, bytes, physical pages, unmodified mechanical benchmark metrics and page-specific diagnostics (local paths sanitized). Originals were downloaded directly from official hosts in the isolated workspace, not committed or uploaded to production. Pinned PyMuPDF 1.28.2, Python 3.12.16. Results:

| Original | Verified result | Remaining limitations |
|---|---|---|
| CIOMS original, 1 page (same hash as CI) | Inspected all 15 rendered boxes, all appeared blank. PDF has standalone checkbox fields with `/AS /Off`, valid `/AP /N` Yes and Off, explicit empty PDF-name `/V /` and no parent. New narrow projection rule yields 15 UNCHECKED, zero unresolved, preserves raw field value and appearance evidence; benchmark 1/1 pixel exact and 1/1 strict native. The public CI test pins this exact original and asserts 15 UNCHECKED rather than merely no unresolved. | Visual blank does **not** imply a clinical negative answer. Missing/conflicting/inherited values remain unresolved; no flattened mark inference. Opt-in disabled. |
| Current FDA MedWatch 3500A, 9 pages / 978,133 bytes | Acquired canonical FDA URL without query and verified SHA-256. Full local checksum-pinned visual benchmark PASS; 9/9 strict native, 9/9 pixel exact, 8 structured tables, 40 deferred regions, 131 projected widgets, 131 UNRESOLVED. | PDF widgets explicitly select Off but their normal appearance lacks Off (131/131); down appearance has Off. Do not infer valid normal appearance or clinical state. Need independently adjudicated markup/clinical interpretation and source-to-chunk tests. CI availability may still fail. |
| FDA FAERS HCQ, 8,732 pages / 39,294,976 bytes | Verified original SHA-256 and physically opened all 8,732 pages with independent feature inventory: native text, raster occurrences and drawing paths on all pages, zero widget/no-text pages. This fulfills the actual >=6,000-page original *acquisition and physical page-inventory* requirement. | Complete production-native/table benchmark started locally but not complete at checkpoint; no full extraction, semantic accuracy or sustained throughput pass. |
| 2025 CFR Title 21 Vol. 8, 1,171 pages / 7,580,421 bytes | Genuine mixed-content original verified. Full native production-path benchmark (widgets disabled, `--max-pages 0`) PASS: 1,171/1,171 pages; zero native page errors; 20 table pages, 22 structured fragments, 75 detected source rows; wall time 121.11 s, 9.669 successful native pages/s, peak worker RSS 353,688 KiB. Inventory: 1,164 native-text pages, 31 image pages, 78 drawing pages, seven no-text pages (not necessarily scanned). Visually inspected table pages 415–417 and illustrated label figures 970–971. | Physical page 415 contains a small visible table not detected as structured (zero structured tables; native diagnostic succeeds); 416/417 each detected one. This is concrete missed-table evidence, not a complete semantic pass. Figure extraction/recall independent assessment pending. Throughput is native-only isolated test, not production-pipeline throughput. |
| FDA 219616 multidisciplinary review | Actual original 371 pages, 14,584,349 bytes, verified SHA. | Not ≥500 pages; not used to satisfy that stratum. |

**Code changes in this follow-up:** the standalone checkbox with explicit empty PDF name and valid explicit Off appearance is recognized as visibly unchecked; raw value type/name, normal appearance states and state basis retained for audit. No generalization to absent/conflicting/inherited values, malformed normal appearances or clinical conclusions. Opt-in extraction fingerprint projection version 2; defaults unchanged. Added synthetic regression with empty, conflicting and absent values. Native diagnostic now reports exact state distribution; CIOMS regression requires original checksum and state counts. Canonical FDA URL is the one actually obtained. Local `python -m unittest test_deferred_ocr.DeferredOcrUnitTests test_public_visual_evidence_benchmark -v` (tests on PYTHONPATH) passed 20 tests using pinned renderer; final CIOMS/FDA visual benchmark passes are mechanical.

**Durable real-large verification:** new [pinned-public-large-qualification.yml](../.github/workflows/pinned-public-large-qualification.yml) has two bounded independent full-native jobs on PR path change / manual dispatch. Each downloads a verified official original, checks SHA-256, bytes and physical page count, runs existing production native/table path with `--max-pages 0`, and uploads reports/logs (not PDFs). This is a test workflow, no production changes or quota adjustments. Inspect its actual current run and artifact outcomes; timeouts and source failure are not success. No assumption about completion of local background work after session ends.

**Resume next:** 
1. Verify new PR SHA and current CI (including new pinned real-large workflow); inspect actual HCQ complete native report or timeout/failure. CFR full native is already verified for the recorded revision, not semantic validation.
2. Investigate missed table on CFR physical page 415 (not 416/417), preserving adjacent caption and row structure. Use independently viewed source, inspect candidate geometry, add a regression before changing detector. Reconcile source -> native elements -> table structures -> chunks; no claims of recall on aggregate table counts.
3. Investigate FDA normal-appearance gap for 131 widgets and distinction between visible state, absent field value and answer. Independently inspect raster and raw AP/V/AS, develop fail-closed test. Keep opt-in disabled; no changes to production.
4. Obtain actual approved live incident data/preview and production-equivalent environment, acceptance targets, complete semantic corpus and retrieval ground truth. No incident recovery, provider, quota, production DB or publication actions authorized/executed in this session.

**Release decision remains NO-GO** although acquisition, current-form mechanical replay, CIOMS visible blank-state regression and 1,171-page native completion are now verified. No production full-pipeline or complete independent semantic assessment. The older checkpoint is retained for provenance.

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
