import copy
import unittest

from public_table_continuation_audit import compare_bands

HEADER = ["Code", "Product", "Source"]
ANNOTATION = {
    "ordered_rows": "a |Section| a b",
    "selected_rows": [
        {"code": "a", "occurrence": 1, "product": "First", "source": "S one",
         "source_lines": 2},
        {"code": "a", "occurrence": 2, "product": "Second", "source": "S two"}
    ],
}


def candidate():
    def band(kind, *values):
        return {"kind": kind, "cells": [{"text": v} for v in values]}
    return {"bands": [band("segmented", *HEADER),
                      band("segmented", "a....", "First ....", "S\none"),
                      band("spanning", "Section"),
                      band("segmented", "a....", "Second....", "S two"),
                      band("segmented", "b....", "Third", "S three")]}


class ContinuationAuditTests(unittest.TestCase):
    def test_repeated_codes_wrapping_and_spans(self):
        result = compare_bands(candidate(), ANNOTATION, HEADER)
        self.assertTrue(result["ordered_row_and_span_tokens_match"])
        self.assertTrue(result["selected_rows_match"])
        self.assertTrue(result["header_matches"])
        self.assertEqual(result["data_rows"], 3)

    def test_dropped_duplicate_detected(self):
        c=candidate(); del c["bands"][3]
        result=compare_bands(c, ANNOTATION, HEADER)
        self.assertFalse(result["ordered_row_and_span_tokens_match"])
        self.assertFalse(result["selected_rows_match"])

    def test_duplicate_code_associations_swapped_detected(self):
        c=candidate(); c["bands"][1],c["bands"][3]=c["bands"][3],c["bands"][1]
        result=compare_bands(c, ANNOTATION, HEADER)
        self.assertTrue(result["ordered_row_and_span_tokens_match"])
        self.assertFalse(result["selected_rows_match"])

    def test_spanning_label_mismatch_detected(self):
        c=candidate(); c["bands"][2]["cells"][0]["text"]="Other"
        self.assertFalse(compare_bands(c, ANNOTATION, HEADER)["ordered_row_and_span_tokens_match"])

    def test_wrong_header_detected(self):
        c=candidate(); c["bands"][0]["cells"][0]["text"]="Other"
        self.assertFalse(compare_bands(c, ANNOTATION, HEADER)["header_matches"])

    def test_wrapping_mismatch_detected(self):
        c=candidate(); c["bands"][1]["cells"][2]["text"]="S one"
        self.assertFalse(compare_bands(c, ANNOTATION, HEADER)["selected_rows_match"])

    def test_no_selected_checks_not_a_pass(self):
        a=copy.deepcopy(ANNOTATION); a["selected_rows"]=[]
        self.assertFalse(compare_bands(candidate(), a, HEADER)["selected_rows_match"])


if __name__ == "__main__":
    unittest.main()
