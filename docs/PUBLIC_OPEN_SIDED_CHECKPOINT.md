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
