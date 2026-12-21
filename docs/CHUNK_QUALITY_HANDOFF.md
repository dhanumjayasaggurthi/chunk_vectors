# Strict chunk quality handoff

Read PROJECT_STATUS.md, TABLE_RETRIEVAL_QUALIFICATION.md, CHUNK_PREVIEW_BALATON.md, OPERATIONS.md and PRODUCTION_QUALIFICATION.md. Check live branch head and PR #10 against main, exact CI results and artifacts. Do not infer success from old commits.

## Operator contract
- Existing architecture and PostgreSQL schema unchanged; profile/config-driven, no document-specific production hardcoding. API deferred.
- Contiguous prose section <=800 tokens as one chunk; larger section emits complete standalone paragraphs. No sentence/word/character fallback, no overlap, default section. Keep tables independent and ordered; preserve actual short source labels rather than deleting them.
- Whole tables, verified continuation, blank vs merged null, exact symbols and footnotes; adjacent summary, raw table not embedded. OCR reconcile with native evidence.
- Audit source ownership, missing/duplicated text, artificial fragments, ordering, exact table cells, footnotes and embedding input limits. Distinguish genuine source repetition from generated duplication. Review all rows for full public original, not just selected pages.
- No production rollout until real-source and regression gates pass. No sensitive internal PDF uploads.

## Current resumption point — verified code 0bffc71

Read PROJECT_STATUS.md for exact commit, jobs and artifact. Strict layout policy now joins 14 source-confirmed cross-page boundaries; 756 rows (708 prose/24 raw/24 adjacent summaries), 582 short, 224 default (front matter p1–12), zero structural/budget errors. All 1,686 previous ordinary native blocks retained as 1,543 prose +143 unique furniture records in existing metadata; 1,608 source slices exact. Footer text not in legacy16 chunk_text; native output and source audit preserve it. 40 table-note-owned blocks, all 140 grid rows, 48 raw/summary texts unchanged; prior 179-row profile byte-identical. Ingestion and embedding PASS; other public cases red. Initial layout commit 1598fbc had malformed YAML; corrected at verified 0bffc71. Do not assume green structural tests mean complete semantic fidelity.

Next: exact short-chunk classification and cross-block headings, residual 13 grid visual evidence, PUA prose symbol normalization only against verified font maps, remaining paragraph/caption and note associations, five unresolved visual regions, scanned/borderless/rotated and OCR reconciliation, full CFR/MHRA, main comparison, independent source recall and throughput. No document-specific production hardcoding or active profile/schema changes. Do not bypass qualification or merge.

## Previous resumption point — verified code 06e2c9e

The operator's standing requirement is regression-free, profile/config-driven iteration across BOTH extraction/table fidelity and semantic chunking. Never treat a green structural suite or reduced chunk count as a semantic pass. Keep previous/active profile semantics unchanged; use config validation, strict-only implementation version and profile fingerprint. Source-specific page numbers, names and expected content belong only in pinned qualification fixtures, not production logic.

See PROJECT_STATUS.md for exact revision, workflow, failures and current artifact. The strict profile now generates 801 actual BALATON chunks, 24 raw grids and adjacent summaries, with 1,686 retained prose blocks + 40 note-owned source blocks verified against staged source; 140 JSON row projections; Table 1 contains 23 definitions/55 detected marker links. Old 179-row preview byte-identical. Remaining 619 short chunks, cross-page/cross-block paragraph integrity, default/heading boundaries, repeated furniture, 13 residual grids, Table 2/other notes, five unresolved visual regions, scanned/borderless/rotated, independent recall, main comparison, CFR/MHRA full publication and 200,000/48h throughput remain NO-GO. Start with exact current artifacts and inspect complete source units; do not suppress unmatched text or merge unrelated paragraphs. Keep PR #10 draft. No production writes.

## Historical evidence and next steps (superseded by current resumption point)
Last tested full BALATON code fe589c33cb85ce5d3405dfd089e9ec9f497e1c50: 145 pages, 179 rows, 24 tables and 24 summaries, 45 short chunks, 13/27 grid duplicate review cases, five pending visual regions/assets. Footnotes not attached, merged null vs blank ambiguous in Markdown. Artifact https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50858956164/artifacts/17461958161. This is not clean-chunk certification. Current inspected head cc5578f5e88dea2a33f6e30cb39b1c7bbcca6765: legacy _split and greedy packing remain. No new code or tests in this documentation checkpoint.

Implement opt-in strict paragraph policy and tests first; validate oversized embedding behavior, source provenance, table/footnote fidelity; run full original and compare against main, inspect all rows, then update status and PR with exact commit and CI evidence. Use isolated qualification tables only if operator approves; no production writes. Request additional public complex PDFs only if needed. Report blockers explicitly.
