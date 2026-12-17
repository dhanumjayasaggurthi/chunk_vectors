# Public-source open-sided table probe — 2026-12-16

Public benchmark follow-up on draft PR #9, based on b621ea05e365e3c5c611662c34a719feee5daaa0. Read the existing project status and qualification docs for prior context. This separate checkpoint contains only public-document benchmark evidence; it does not supersede the operational documents. Resolve the live PR head and CI before continuing.

- Experimental, read-only `open_sided_grid.py` derives physical bands from synchronized original PDF internal rule segments and matching horizontal endpoints, with bounded rejection of ambiguous cases. Spanning bands require bounding horizontal rules. No production table representation or logical rows are asserted.
- Official CFR 2025 Title 21 Vol. 8, 1,171 pages; SHA-256 `617775273dda0dfd951a920d3b073a0b11517ffeab23990f0831711d747ab7f4`. Python 3.12.16 / PyMuPDF 1.28.2 / pdfplumber 0.11.9. See [exact benchmark report](public_open_sided_probe_evidence_2026-12-16.json).
- Independently annotated physical pages 415–417: production structured cells uniquely cover 0/282, 1,624/7,652 and 933/7,982 glyph centers (2,557/15,916, 16.1%). Experimental probe covers 282/282, 7,652/7,652 and 7,982/7,982 (100%, zero uncovered or multiply covered). All six independently transcribed physical cell strings on page 415 matched; pages 416–417 lack logical-row truth.
- 31 focused tests passed, including 7 new probe tests. The probe gate exits 0, and enabling the existing strict production gate exits 1. CI now measures both gates separately. No new CI run has been verified for this follow-up as of writing.
- Unannotated page 418 produced a candidate; pages 414, 970, 971 were rejected (no repeated wide rules). These are not independent precision/recall results.

Reproduce with the checksum-verified original:

```bash
python -m unittest discover -s tests -p test_open_sided_grid.py -v
python tests/public_table_region_audit.py --pdf /path/to/verified-cfr.pdf --annotation tests/cfr_table_region_annotation.json --report cfr-open-sided-probe.json --probe-open-sided --require-probe-complete
```

Next: inspect this commit's pinned CI artifact and independently annotate page 418, logical rows and spans on pages 416–417, plus diverse positive and negative geometry cases. Validate downstream source-to-chunk behavior and representation before considering any production integration. This probe is not production qualification; existing strict gate remains failing.

## Follow-up — verified sampled continuation and row associations (2026-12-16)

Reviewed draft PR #9 head `2e8617cd7b236d4134c5c6e02ba487a73f645363` (base `c4f75815fd9759e1006e64fc94752849bd7bcf11`).

Observed CI for that revision, not the next commit:

- [Ingestion 49863381114](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49863381114): SUCCESS, all four OS/Python unit jobs and PostgreSQL integration.
- [Pinned originals 49863380996](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49863380996): CFR [job 153653912871](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49863380996/job/153653912871) completed full native processing and passed experimental open-sided gate (15,916/15,916), then intentionally failed production structured-cell coverage (2,557/15,916). HCQ [job 153653912368](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49863380996/job/153653912368) failed acquisition, curl exit 22. No full 8,732-page native report.
- [Rich document 49863381011](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49863381011): FAILURE at current FDA MedWatch [job 153654037939](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49863381011/job/153654037939), HTTP 404 redirected to anti-abuse page; other executed jobs passed, synthetic stress skipped.

New independent annotation `tests/cfr_continuation_annotation.json` was transcribed from rendered CFR physical pages 416–419. Includes repeated continuation caption, header, ordered data code tokens (including repeats), spanning section headings and selected wrapped/duplicate-code rows. The audit does not provide annotation coordinates or row labels to the detector. The compare-only normalization removes dot leaders and folds whitespace; returned cell text is unchanged. The detector rejects nonpositive bands from tolerance-normalized overlaps.

| Physical page | Ordered data-code rows | Spanning labels | Unique glyph centers | Selected row checks |
|---|---:|---:|---:|---:|
| 416 | 66 | 1 | 7,652/7,652 | 2/2 |
| 417 | 67 | 1 | 7,982/7,982 | 3/3 |
| 418 | 62 | 2 | 7,427/7,427 | 3/3 |
| 419 | 66 | 0 | 7,768/7,768 | 5/5 |
| Total | 261 | 4 | 30,829/30,829 | 13/13 |

All four repeated headers/captions matched, all ordered tokens matched exactly after comparison normalization, and all selected text/line checks passed. For example, page 416 code g9 wraps across two source lines, page 418 code m8 wraps across three product and two source lines, and adjacent duplicated code t217 has distinct products and sources; code m209 and m211 on page 419 are also independently checked. Uncovered or multiply covered annotated glyph centers: zero. This is sampled code-row association and selected cell text validation; it is not independent full-cell transcription, automated cross-page linkage, production integration, or source-to-chunk certification.

16 focused tests passed (9 probe including two new rejection cases, 7 new oracle regressions including dropped duplicate, swapped same-code associations, wrong span/header, and incorrect wrapping). The pinned CI now runs a separate sampled continuation gate and uploads its report without weakening the strict production gate. New CI not observed at writing. [Exact public evidence](public_continuation_evidence_2026-12-16.json).

```bash
python -m unittest discover -s tests -p test_open_sided_grid.py -v
python -m unittest discover -s tests -p test_public_table_continuation_audit.py -v
python tests/public_table_continuation_audit.py --pdf /path/to/verified-cfr.pdf --annotation tests/cfr_continuation_annotation.json --report cfr-continuation-report.json
```

Resume: inspect the containing commit's CI, then evaluate diverse negative/positive page layouts and determine how to carry source physical bands and provenance explicitly without misrepresenting them as logical source tables. Test source-to-element-to-chunk reconciliation, including duplicate codes and continuation header treatment. Keep existing production gate strict and preserve active defaults. No new production deployment, merge, or qualification is implied.


## Follow-up — diverse layouts and bounded physical evidence (2026-12-16)

Reviewed draft PR #9 head `1557b618c142cadbd0392c7815c276f9b0753ca0` (base `c4f75815fd9759e1006e64fc94752849bd7bcf11`). CI for this reviewed revision:

- [Ingestion 49958790535](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49958790535) SUCCESS, all four OS/Python unit jobs and PostgreSQL integration.
- [Pinned originals 49958790474](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49958790474) FAILURE overall. CFR [job 153988576449](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49958790474/job/153988576449) full native passed, experimental geometry and sampled continuation gates passed (261 data rows, 4 spanning labels, 30,829/30,829 glyph centers), production structured-cell coverage failed as before; HCQ [job 153988576886](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49958790474/job/153988576886) acquisition HTTP 404/curl exit 22, no full native result.
- [Rich document 49958790562](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49958790562) FAILURE: EMA [job 153988670430](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49958790562/job/153988670430) ChunkedEncodingError (response ended prematurely); current FDA [job 153988670515](https://github.com/dhanumjayasaggurthi/chunk_vectors/actions/runs/49958790562/job/153988670515) HTTP 404 redirect to FDA anti-abuse endpoint. Other executed jobs passed, standalone synthetic stress skipped.

Reacquired checksum-exact CFR original. With PyMuPDF 1.28.2 and pdfplumber 0.11.10, inspected the 1,171-page document for vector drawings and evaluated all 78 vector-selected pages plus explicit visual control pages. **Exploratory selection, not a complete table census or precision/recall denominator.** [Exact report](public_open_sided_layout_evidence_2026-12-16.json).

| Probe disposition (78 vector-selected pages) | Pages |
|---|---:|
| Physical bands only | 26 |
| Insufficient internal rules | 26 |
| No repeated wide rules | 20 |
| Closed or mixed sides | 3 |
| Unsupported page geometry | 2 |
| Unsynchronized segments | 1 |

All 13 visually reviewed layout cases passed the explicitly scoped eligibility / selected-cell checks (7 positive, 6 exclusions; exclusions include existing nested/closed grid, rotated grid, unequal column rule topology, cover, single-column lists and image/prose). Positive sample includes three-column prose (p210), five-column product-code listing (p856), short terminating continuation (p426), and hierarchical property tables (p990/995/1026/1031). **12 of 26 candidates contain nonempty bands with blank leading cells.** Those are not evidence of absent values or a confirmed logical row; visually spanning category labels/continuation can leave physical cells blank. Do not fill forward, infer row joins, deduplicate repeated IDs, or persist as ordinary source_table.

Implemented a distinct read-only versioned envelope `open_sided_evidence.py` with original SHA-256, physical page/bounds, verbatim cells and band geometry, explicit unverified associations, empty-leading and empty-band diagnostics, canonical content digest and hard byte budget. Validates source binding, contiguous geometry, cell counts, and digest; rejected text/geometry/source/diagnostic tampering in focused regressions. All 26 recovered candidates passed JSON roundtrip and unique glyph-center membership **within their own candidate region**; this latter check does not validate independent region boundaries or semantic cells. No persistence/consumer wiring, no new physical schema, no active profile or fingerprint change. Current original source_table / physical_table_body formats remain unchanged. Envelope digest is an integrity check, not cryptographic attestation of origin; original digest must be independently verified.

17 local focused tests passed (9 detector and 8 new evidence tests); exact pinned-source layout and sampled continuation commands both exited 0. New CI runs separate layout/evidence gate and uploads report, retains strict production coverage gate. New commit CI not yet observed.

```bash
python -m unittest discover -s tests -p test_open_sided_evidence.py -v
python tests/public_open_sided_layout_audit.py --pdf /path/to/verified-cfr.pdf --annotation tests/cfr_open_sided_layout_annotation.json --report cfr-layout-evidence.json
```

Next: validate explicit evidence integration into the existing native page JSON alongside original text, with versioned opt-in and source identity; assess overlap/duplicate risks and bounded access by page/region without asserting logical rows. Establish independently annotated span/continued-category boundaries before any row association or chunk projection. Verify source-to-chunk coverage and no loss of unrelated prose, table formats or successful publication. Do not enable production defaults or weaken existing qualification gate. Full HCQ benchmark and other existing gates remain unresolved.
