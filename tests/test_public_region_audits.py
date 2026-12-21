"""Regression checks for test-only independent source evidence utilities."""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest

from public_table_region_audit import audited_glyphs, audit as audit_table, physical_cells
from public_form_widget_audit import audit as audit_form, value_category


def char(text, x0, y0, x1, y1):
    return {"text": text, "x0": x0, "top": y0, "x1": x1, "bottom": y1}


class RegionAuditTests(unittest.TestCase):
    def test_glyph_coverage_distinguishes_uncovered_duplicate_and_boundary(self):
        chars = [char("A", 1, 1, 3, 3), char("B", 4, 1, 6, 3),
                 char("C", 8, 1, 9, 3), char(" ", 1, 3, 2, 4),
                 char("D", 9, 1, 11, 3)]
        result = audited_glyphs(chars, (0, 0, 10, 10),
                                [(0, 0, 5, 10), (4, 0, 6, 10)])
        self.assertEqual(result["source_nonspace_glyphs"], 3)
        self.assertEqual(result["multiply_covered"], 0)  # center=5 belongs to right only
        self.assertEqual(result["uncovered"], 1)
        self.assertEqual(result["covered_once"], 2)
        self.assertFalse(result["all_glyph_centers_uniquely_covered"])
        duplicate = audited_glyphs(chars, (0, 0, 10, 10), [(0,0,6,10),(4,0,10,10)])
        self.assertEqual(duplicate["multiply_covered"], 1)
        self.assertFalse(duplicate["all_glyph_centers_uniquely_covered"])
        complete = audited_glyphs(chars, (0,0,10,10), [(0,0,5,10),(5,0,10,10)])
        self.assertTrue(complete["all_glyph_centers_uniquely_covered"])
        self.assertFalse(audited_glyphs([], (0,0,10,10), [])["all_glyph_centers_uniquely_covered"])

    def test_optional_gate_exit_codes_remain_boolean(self):
        from public_table_region_audit import gate_exit_code
        self.assertEqual(gate_exit_code({}),0)
        self.assertEqual(gate_exit_code({"open_sided_probe_gate_met":True},require_probe_complete=True),0)
        self.assertEqual(gate_exit_code({"open_sided_probe_gate_met":False},require_probe_complete=True),1)
        self.assertEqual(gate_exit_code({"geometry_coverage_gate_met":False},require_complete=True),1)
        self.assertEqual(gate_exit_code({"geometry_coverage_gate_met":True,"keyed_extraction_gate_met":False},
                                      require_complete=True,keyed_profile="test.yml"),1)

    def test_physical_cell_bad_boundaries_fail(self):
        for xs, ys in [([0,0,4],[0,1]), ([0,1],[1,0]), ([0,float("nan")],[0,1])]:
            with self.assertRaises(ValueError):
                physical_cells([], xs, ys)

    def test_both_audits_reject_source_hash_mismatch_before_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "not-a-pdf"
            p.write_bytes(b"not a pdf")
            digest = hashlib.sha256(b"different").hexdigest()
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                audit_table(p, {"source_sha256": digest})
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                audit_form(p, digest)

    def test_parent_value_classification_without_assuming_answer(self):
        class Fake:
            def __init__(self, data):
                self.data = data
            def xref_get_key(self, xref, key):
                return self.data.get((xref, key), ("null", "null"))
        self.assertEqual(value_category(Fake({(1,"V"):("name","/Off")}),1), "direct_off_name")
        self.assertEqual(value_category(Fake({(1,"Parent"):("xref","2 0 R"),
                                             (2,"V"):("string","")}),1), "ancestor_empty_string")
        self.assertEqual(value_category(Fake({}),1), "absent")
        self.assertEqual(value_category(Fake({(1,"Parent"):("xref","2 0 R"),
                                             (2,"Parent"):("xref","1 0 R")}),1), "unresolved_parent_chain")


if __name__ == "__main__":
    unittest.main()
