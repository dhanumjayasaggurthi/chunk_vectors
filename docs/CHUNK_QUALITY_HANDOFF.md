# Strict chunk quality handoff

Read PROJECT_STATUS.md, TABLE_RETRIEVAL_QUALIFICATION.md, CHUNK_PREVIEW_BALATON.md, OPERATIONS.md and PRODUCTION_QUALIFICATION.md. Check live branch head and PR #10 against main, exact CI results and artifacts. Do not infer success from old commits.

## Operator contract
- Existing architecture and PostgreSQL schema unchanged; profile/config-driven, no document-specific production hardcoding. API deferred.
- Contiguous prose section <=800 tokens as one chunk; larger section emits complete standalone paragraphs. No sentence/word/character fallback, no overlap, default section. Keep tables independent and ordered; preserve actual short source labels rather than deleting them.
- Whole tables, verified continuation, blank vs merged null, exact symbols and footnotes; adjacent summary, raw table not embedded. OCR reconcile with native evidence.
- Audit source ownership, missing/duplicated text, artificial fragments, ordering, exact table cells, footnotes and embedding input limits. Distinguish genuine source repetition from generated duplication. Review all rows for full public original, not just selected pages.
- No production rollout until real-source and regression gates pass. No sensitive internal PDF uploads.

## Evidence and next steps
Last tested full BALATON code fe589c33cb85ce5d3405dfd089e9ec9f497e1c50: 145 pages, 179 rows, 24 tables and 24 summaries, 45 short chunks, 13/27 grid duplicate review cases, five pending visual regions/assets. Footnotes not attached, merged null vs blank ambiguous in Markdown. Artifact https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50858956164/artifacts/17461958161. This is not clean-chunk certification. Current inspected head cc5578f5e88dea2a33f6e30cb39b1c7bbcca6765: legacy _split and greedy packing remain. No new code or tests in this documentation checkpoint.

Implement opt-in strict paragraph policy and tests first; validate oversized embedding behavior, source provenance, table/footnote fidelity; run full original and compare against main, inspect all rows, then update status and PR with exact commit and CI evidence. Use isolated qualification tables only if operator approves; no production writes. Request additional public complex PDFs only if needed. Report blockers explicitly.
