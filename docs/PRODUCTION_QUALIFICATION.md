# Production regulatory fidelity and release qualification

This system is in production. Successful native capture and publication are mechanical integrity checks, not certification of semantic accuracy. Keep the existing bounded capture/OCR/visual/materialization/translation/embedding architecture and PostgreSQL. No new service or provider is required for this incident.

## Incident evidence

2026-12-16 operator evidence: 103 source references, 94 completed (93 skipped and one success), nine failed; 100 native manifests, 11,270 pages, 94 published document IDs, 33,262 chunks, 94 documents translation pending. Source references and document IDs differ; use full doc IDs and canonical URIs rather than filenames. OCR: 710 TEXT_READY, 1,948 VISUAL_PENDING (OCR routing state, not unfinished publication count), 69 FAILED_TERMINAL. All 69 were image crops in one 89-page document with “Region outside retained page; refusing to truncate”; a visible x coordinate was approximately -0.24 pt. Five failed references were VISUAL_NUMERIC_OBSERVATION. Two ValueError and one UntranslatableCharacter had no native manifest; the exact underlying errors remain unknown.

Candidate change: allow up to one rendered pixel per edge plus the historical 0.001 pt floating-point allowance in the retained page reader. Intersect with the visible page, preserve the original requested bbox and actual pixel bbox; reject larger overflows, empty intersections and invalid pixel bounds. This is not a claim that all 69 assets qualify. No source PDFs, native captures, quota configuration, published schema or other extraction semantics are changed. Existing successful OCR outputs are not invalidated automatically; audit any reprocessed results. Do not change global state or weaken visual numeric validation.

Recovery (stop managed ingestion first; preserve retained evidence):
1. Identify the affected full doc_id in the native _visual_ocr relation with FAILED_TERMINAL and the exact boundary error.
2. Run .venv/bin/python production.py ocr-recover-crops --doc-id FULL_ID (no --apply). Check selected=verified=69, errors empty, writes=false and cloud_calls=false. If different, investigate evidence, hash, attempts, DPI and all bbox edges. Do not increase tolerance blindly.
3. Only after approval and verification, add --apply; then run production.py ocr-run --doc-id FULL_ID and ocr-status --doc-id FULL_ID. Verify no required OCR failures. Resume ingestion through the managed launcher; existing valid publications should be reused. Confirm source-reference and publication coverage, not just exit code.
4. Inspect _errors, _failures and receipts for native/publication errors. Preserve numeric observation restrictions: use source labels and OCR for values; model descriptions are derived, unverified. No silent fallback that reports incomplete required content as complete.

## Fidelity requirements and cross-stage test matrix

| Area | Required validation |
|---|---|
| Native text | Source words, Unicode, scientific signs, reading order, footnotes and meaningful annotations; raw source -> elements -> published chunks. |
| Tables | Ruled/borderless/nested/merged/rotated/scanned/multipage cells, headers, rows, units, captions and footnotes. Preserve physical layout if logical structure uncertain. Check that table detection does not suppress source words. Summaries are not coverage. |
| Forms and checkboxes | AcroForm widgets (field value, on/off state, appearance, bbox), glyphs, flattened vectors and raster marks. Distinguish checked, unchecked and ambiguous. No inferred states from nearby text. Preserve actual labels and evidence. |
| Charts and images | Captions and labels from native/OCR, vector/raster and no-text images, source provenance. Never promote model estimates to measured facts. Unresolved required regions block completeness. |
| OCR | Rotation, CropBox, negative and oversized bounds, scanned pages, tiny/no-text/low-confidence assets and terminal retries; verify visible geometry and source hash. |
| Encoding | Obtain actual SQLSTATE/message; preserve valid multilingual and scientific characters. Do not strip Unicode globally or silently discard invalid content. |
| Chunking | Every authoritative element represented or explicitly unresolved, complete table rows/units/labels and page/section/table lineage. Check splitting, packing, overlap and deduplication for lost content; no silent truncation. |
| Translation and embeddings | Original text unchanged; numbers, negation and terminology verified; no stale or truncated embeddings. |
| Retrieval | Independent exact-answer evidence recall, relevant chunks and neighboring context, page citations, negative cases and uncertainty. Diagnose extraction vs indexing/ranking/filtering separately. |

The current repository has table structure and continuation mechanisms but no demonstrated universal table or checkbox recall. Do not assert all forms or tables are supported. A future partial-enrichment publication contract requires retrieval-owner agreement, explicit status and a versioned migration; current completeness gates remain authoritative.

## Required production qualification corpus

Use approved immutable originals, hashes, bytes, physical page count, source locator and feature inventory. Include actual failed production PDFs in a private authorized environment (never commit them or their extracts). Include distinct real regulatory PDFs in 1-10, 11-100, 101-499, 500-1,000, 1,001-3,000 and 3,001-6,000+ page strata, at least one 500+ page mixed-content document and a real 6,000-page document. Include forms, scanned/no-text pages and tables/charts even if separate documents are needed. Sources: https://www.fda.gov/drugsatfda , https://clinicaldata.ema.europa.eu/ , https://clinical-information.canada.ca/ . Candidate mixed review: https://www.accessdata.fda.gov/drugsatfda_docs/nda/2025/219616Orig1s000MultidisciplineR.pdf (lists tables and figures; size and forms not verified). Verify every candidate's page count and content before claiming coverage. Synthetic fixtures are supplementary, not substitutes.

1. Record baseline SHA, effective profiles/fingerprints, renderer, model identity, source hashes and authorized quotas. Run full PDFs, not only sampled pages.
2. Existing native benchmark: python tests/online_public_regulatory_benchmark.py --documents N --min-pages 1 --max-pages 0 --process-pool --production-tables --report native.json --local-pdf PATH (repeat local-pdf for each file; set approved max-download-mb as needed). Native benchmark measures coverage/performance, not semantic accuracy.
3. Compare baseline and candidate in separate approved production-equivalent destinations. Run real S3/DB/cloud stages, independently adjudicate source pages, cells, numeric values, marks and provenance before translation; validate retrieval separately. Measure CER/WER, cell precision/recall and exact critical facts using human-verified truth, not the same extractor/model as oracle. Record every unresolved element.
4. Exercise restart at every stage, API throttling, connection errors, worker loss, disk pressure and complete large-document processing. Measure successful pages/min, p95/p99 per-stage latency, peak memory/disk, provider units and cost. A 6,000-page file must not require unbounded in-memory processing or unbounded spool.
5. Release gate: 100% physical page accounting and source/version lineage; zero unaccounted required content, zero observed critical numeric/clinical/checkbox/citation errors in the independently checked corpus, no silent truncation or resource regression. Unresolved required content cannot be called complete. No claim of universal perfect extraction.

Stop production cleanly, preserve configs/checkpoints/retained evidence and verify exact candidate SHA. Do not overwrite local edits, change semantic fingerprints or reuse incompatible outputs without an explicit versioned migration and retrieval cutover. Keep prior revision/destination available for rollback. A controlled validation cohort is a production release gate, not a pilot architecture.

References: PyMuPDF widget API https://pymupdf.readthedocs.io/en/latest/classes/widget.html ; page API https://pymupdf.readthedocs.io/en/latest/page.html ; [GCP quota reference](GCP_QUOTAS.md).

Status: incident and release criteria recorded; candidate crop regression cases added. Full repository tests, real-document qualification, table/checkbox/chunking algorithm changes and live recovery are not established by this commit. Do not merge/deploy before the applicable gates pass.
