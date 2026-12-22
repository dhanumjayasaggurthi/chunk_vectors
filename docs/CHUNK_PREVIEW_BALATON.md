# Real public-document PostgreSQL-style chunk preview

## Current exact combined candidate — 0abddf9 (2026-12-21)

[Verified original strict and full preview](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50963488283/artifacts/17507636287) (ZIP SHA-256 d6e23a8fd28915c8d5996829e1f34593fc0d123a6e71f8d11275e570542ef638). All five primary exports both profiles byte-identical to prior 260b56c CI; original 145 pages/264,704 glyphs, 709 strict rows, 17 grids, independent CSV/JSON/native/neighbor/summary parity. [Separate outline OCR diagnostic](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50963488342/artifacts/17506344194) 14 pages, 2,657 recognized words, 225 duplicates removed only from retrieval projection via 28 exact native blocks, 2,432 retained; provider and accuracy not qualified. Source and raw recognition unchanged; redaction regions still unresolved. See [PROJECT_STATUS.md](PROJECT_STATUS.md). Prior entries historical.

## Latest verified strict preview — 260b56c (2026-12-21)

[Actual passing job](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50947243327/job/157277634701) | [download verified ZIP](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50947243327/artifacts/17500528345) | SHA-256 `72ce42aa75142665a7d4807166e602b6bdb063f845d0bc0d551ae1ea0d6642c3`.

All 145 physical pages, 709 rows (681 text, 14 complete raw tables, 14 summaries), 17 physical grids, 264,704 exact native nonspace glyphs, zero missing/extra and no structural/budget errors. CSV, JSON and native row text, IDs, indexes and both neighbor links checked; every raw table excluded from embedding and its adjacent summary linked. Source ownership 1,502/1,502; 75 note blocks, 129 furniture blocks separately retained. P125 three grids recovered, two inline notes linked by exact superscript/cell geometry, two schedule note oracles passed. Title wraps p1/p14 pass. Old profile exports byte-identical. 550 chunks below soft minimum; actual source labels/paragraph boundaries retained, semantic adjudication still required. 17 unresolved regions (14 vector-outline questionnaire pages and 3 retained redaction regions), 2 visual assets. Strict preview elapsed 24.832 s on CI, not a live performance guarantee. The ZIP includes full/selected/strict projections, independent glyph audit, manifests, source grids, prose ownership, note diagnostics and token inventory. Preview does not generate vectors or write DB. Full rendered OCR/semantic fidelity is not yet verified. See [project status](PROJECT_STATUS.md).

Qualification only. No database writes, embeddings, translation, production identity migration, or API changes.

Source: [BALATON official protocol](https://cdn.clinicaltrials.gov/large-docs/05/NCT04740905/Prot_000.pdf), `Prot_000.pdf`, 145 physical pages. Source SHA-256 `3f05089d21bbb632d07c43f24b42182132b3feec555748d2d2738959d9ba933d`. Tested code `fe589c33cb85ce5d3405dfd089e9ec9f497e1c50`, [actual public CI job](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50858956164/job/156975366878), [download actual row artifact](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50858956164/artifacts/17461958161) (GitHub access and retention apply).

## Latest layout-aware strict preview — verified 0bffc71

[Actual full artifact](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50898829095/artifacts/17481080024); exact tested code `0bffc716de3a82f9469b7b50ce7d0dc6bf5521bf`, source SHA unchanged. 145 pages, 756 actual legacy16 rows (708 text/24 raw/24 summaries), 582 short, 0 structural errors. Old 179-row export and strict 48 table/summary texts unchanged. Source audit verifies 1,543 prose source blocks / 1,608 source slices, 143 exact footer blocks in native metadata (not legacy16 body), 40 table-note blocks and 140 JSON rows. All CSV/JSON/native row texts, indexes and neighbor IDs match.

| Chunk | Type | Physical pages | Evidence |
|---:|---|---|---|
| 341 | text | 26–27 | Complete section 1.2 BACKGROUND ON FARICIMAB, previously split sentence joined |
| 689 | text caption | 111 | Section/caption |
| 690 | raw table + notes | 111–117 | 41 logical rows, 23 definitions, 55 marker links, RAW_TABLE_NO_EMBEDDING |
| 691 | summary | 111–113 | Exact source link, 394 tokens |

Actual chunk 341 contains: `...compared with anti-VEGF therapy alone. Data from the completed Phase II studies in DME and nAMD (see below) also support the hypothesis...`. Source offsets and original page locators preserved. All 14 cross-page boundaries checked in actual output, not independently certified visually. Native prose still contains unnormalized private-use source glyphs; retain evidence, do not guess. Full audit `strict-chunk-preview/prose_source_audit.json` includes all source slices and exact furniture records. Legacy16 is retrieval projection only, not complete original archive or insertion script. Remaining 582 short, 13 residual grids, five unresolved regions and full regulatory qualification remain NO-GO.

## Previous verified strict-profile preview — 06e2c9e

[Actual full artifact](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/50896192890/artifacts/17479536175) contains both old `full-chunk-preview/` and current `strict-chunk-preview/`, including all 801 legacy16 CSV/JSON rows, native_chunk_rows.json, source_table_grids.json, table_duplicate_evidence.json, prose_source_audit.json and preview_manifest.json. Exact code `06e2c9ed32ccb0c4a35c9eb043b95414fdbd09d9`, source SHA unchanged; 145/145 pages staged/replayed (mock DB), no live writes. 753 text, 24 raw tables, 24 summaries, 619 short, 0 unexpected budget errors, 0 structural errors. The old profile remains 179 rows and is byte-identical to ae63184 exports. All strict row texts/IDs/indexes checked against CSV and JSON.

| index | content | physical pages | tokens | exclusion |
|---:|---|---|---:|---|
| 730 | text caption | 111 | 25 | null |
| 731 | raw Table 1 + source notes | 111–117 | 6439 | RAW_TABLE_NO_EMBEDDING |
| 732 | extractive summary | 111–113 | 394 | null |

Raw row 731 ID `365a82bc711644e17452ac12a58849d61859c541871e45ee7238dddc91db4e78`; summary 732 exact source_chunk_id. Grid source pages remain [111,112,113] in rich metadata, note pages [114,115,116,117] separately, physical raw end 117. Actual first source rows (JSON lines, no filled blanks):

```json
{"physical_page":111,"source_row_index":0,"cells":["Visit Window (days)","Screening a","Visit Day",null,"Visit Week",null,null,null,null,null,"ET\nVisit c"]}
{"physical_page":111,"source_row_index":1,"cells":[null,null,"1a","7b","4","8","12","16","20","24",null]}
{"physical_page":111,"source_row_index":2,"cells":[null,"–28 to −1","NA","(± 3)","(± 7)","(± 7)","(± 7)","(± 7)","(± 7)","(± 7)","(≥ 28)"]}
{"physical_page":111,"source_row_index":3,"cells":["Main informed consent d","x","","","","","","","","",""]}
```

After all 41 source grid rows, the raw chunk contains `[SOURCE TABLE NOTES — JSON BLOCKS]` followed by 24 records (general note plus 23 definitions), 40 exact source blocks with physical page/reading order/text/hash; 55 detected marker links in rich metadata. No note source locator appears in ordinary prose. All 1,686 retained prose blocks owned exactly, 140 JSON table rows checked; no independent full rendered source recall or full note semantics certification. Raw row is not embedded even though above input limit. 619 short chunks, 13 grid-review cases, five unresolved regions, cross-page paragraph and remaining note associations still open. Use the actual artifact for complete rows; do not insert the inspection CSV into production.

## Historical full native run (fe589c3)

145/145 physical pages, 179 prepared chunks (131 text, 24 raw table, 24 table summary), 27 detected physical grids, two linked multi-page tables; zero structural errors and ordinary token-budget violations. 17.198s full native preview, no OCR/embeddings. Two visual assets and three unresolved regions remain pending; 14/27 grid duplicate checks matched exactly, 13 require review. These are not semantic certification or throughput evidence.

The eight-page selected audit replayed all 23 note definitions, 55 detected marker tokens and original source runs/cells. Four selected grids suppressed 74 duplicate text blocks with 2,125 exact nonspace glyphs, zero missing/extra. Full preview uses actual staged reader with mocked cursor and actual prepare_document/native_publication_rows. No live write.

## Legacy 16-column view: actual selected rows of full document

Destination shape is the existing rimdocs_extracts_core.doc_chunks_clinical_immbot_second_new, not a migration. All 179 rows available in artifact CSV/JSON. IDs shown shortened only in this display; exported prepared IDs are not asserted to be production IDs. All preview vectors/timestamps are null. chunk_total=179 for each legacy projected row.

| chunk_index | chunk_id prefix | page_start | page_end | section_title | content_types | tokens (diagnostic) | embedding_processing_note |
|---:|---|---:|---:|---|---|---:|---|
| 150 | e9e70d86953d | 111 | 111 | Appendix 1 | [text] | 26 | NULL |
| 151 | a43c505faf8f | 111 | 113 | Appendix 1 | [table] | 1361 | RAW_TABLE_NO_EMBEDDING |
| 152 | 8969af9313fe | 111 | 113 | Appendix 1 | [table_summary] | 391 | NULL |
| 153 | c149ccc27120 | 111 | 114 | Appendix 1 | [text] | 788 | NULL |

Exact rich row 152 source_chunk_id = a43c505faf8f188838660f871a8e494b201b09b6ea29b3c34f0850c5bd70fb7f (row 151). Legacy16 does not have chunk_metadata, so explicit link is absent there; new-profile adjacency is only a qualification contract and cannot be inferred for legacy existing rows.

### Actual source table excerpt, row 151 chunk_text

The raw row contains all 41 projected source rows in one chunk. This is a selected excerpt; neutral positional column labels are generated, not source labels. Original merged-cell placeholders and geometry are retained in source_table_grids.json.

| Column 1 | Column 2 | Column 3 | Column 4 | Column 5 | Column 6 | Column 7 | Column 8 | Column 9 | Column 10 | Column 11 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Visit Window (days) | Screening a | Visit Day |  | Visit Week |  |  |  |  |  | ET Visit c |
|  |  | 1a | 7b | 4 | 8 | 12 | 16 | 20 | 24 |  |
|  | –28 to −1 | NA | (± 3) | (± 7) | (± 7) | (± 7) | (± 7) | (± 7) | (± 7) | (≥ 28) |
| Main informed consent d | x |  |  |  |  |  |  |  |  |  |
| Physical examination f | x |  |  |  |  |  |  |  |  | x |
| Vital signs g | x | x |  |  |  |  |  |  |  | x |
| NEI VFQ-25 h |  | x |  |  |  |  |  |  | x | x |
| Pregnancy test k | x | x |  | x | x | x | x | x | x | x |

The selected rows and all visit positions were independently checked on the original. Source table JSON distinguishes null (no independent physical cell in a merged span) from "" (bounded empty cell); Markdown currently renders both blank. Do not claim the legacy raw Markdown alone fully retains merged-header semantics. Notes on physical pages 114–117 are extracted and their reference evidence replayed, but not yet appended to row 151. Footnote integration, 13 residual duplicate review grids, scanned and borderless table accuracy, and remaining full source coverage are still blockers.

## Artifact contents

- full-chunk-preview/native_chunk_rows.json — actual materializer row fields plus embedding marker and null vector.
- full-chunk-preview/legacy16_preview.csv and JSON — 179 rows, inspection-only 16-column shape.
- full-chunk-preview/source_table_grids.json — 27 physical grids with original source cell values, nulls, coordinates and continuity metadata.
- full-chunk-preview/table_duplicate_evidence.json — per-grid proof/review status.
- full-chunk-preview/preview_manifest.json — exact run metrics, IDs, unresolved evidence and scope.
- selected-chunk-preview/ — eight-page focused preview; public-table-report.json has note and independent selected source checks.

Reproduce via the read-only commands in OPERATIONS.md. No production publication, no database changes. See PROJECT_STATUS.md for current blockers.
