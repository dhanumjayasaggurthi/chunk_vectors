import copy
import json
import unittest

from open_sided_grid import recover_open_sided_grid
from open_sided_evidence import build_evidence, validate_evidence
from test_open_sided_grid import fixture

IDENTITY={"source_sha256":"a"*64,"physical_page":1,"page_bbox":[0,0,100,100]}


class PhysicalEvidenceTests(unittest.TestCase):
    def setUp(self):
        _,self.candidate=recover_open_sided_grid(fixture())

    def test_roundtrip_and_unresolved_blank_leading_cell(self):
        evidence=build_evidence(self.candidate,**IDENTITY)
        self.assertEqual(evidence["diagnostics"]["empty_leading_bands"],[3])
        self.assertEqual(evidence["diagnostics"]["row_associations"],"NOT_VERIFIED")
        self.assertEqual(evidence["candidate"]["bands"][3]["cells"][0]["text"],"")
        self.assertEqual(validate_evidence(json.loads(json.dumps(evidence)),**IDENTITY),evidence)

    def test_source_binding_mismatch(self):
        evidence=build_evidence(self.candidate,**IDENTITY)
        for key,value in (("source_sha256","b"*64),("physical_page",2),("page_bbox",[0,0,110,100])):
            with self.subTest(key=key),self.assertRaisesRegex(ValueError,"binding"):
                validate_evidence(evidence,**{**IDENTITY,key:value})

    def test_candidate_detached_and_text_tamper_rejected(self):
        evidence=build_evidence(self.candidate,**IDENTITY)
        self.candidate["bands"][0]["cells"][0]["text"]="Changed"
        self.assertEqual(evidence["candidate"]["bands"][0]["cells"][0]["text"],"A")
        evidence["candidate"]["bands"][0]["cells"][0]["text"]="B"
        with self.assertRaisesRegex(ValueError,"integrity"):
            validate_evidence(evidence,**IDENTITY)

    def test_geometry_rejects_overlap(self):
        self.candidate["bands"][1]["cells"][0]["bbox"][1]-=1
        with self.assertRaisesRegex(ValueError,"geometry"):
            build_evidence(self.candidate,**IDENTITY)

    def test_no_asserted_logical_rows(self):
        self.candidate["logical_rows_verified"]=True
        with self.assertRaisesRegex(ValueError,"unverified"):
            build_evidence(self.candidate,**IDENTITY)

    def test_byte_budget_fails_closed(self):
        with self.assertRaisesRegex(ValueError,"budget"):
            build_evidence(self.candidate,**IDENTITY,max_bytes=10)

    def test_invalid_spanning_cells_rejected(self):
        c=copy.deepcopy(self.candidate)
        c["bands"][1]["cells"].append(c["bands"][1]["cells"][0])
        with self.assertRaisesRegex(ValueError,"cell count"):
            build_evidence(c,**IDENTITY)

    def test_diagnostics_tampering_rejected(self):
        evidence=build_evidence(self.candidate,**IDENTITY)
        evidence["diagnostics"]["empty_leading_bands"]=[]
        with self.assertRaisesRegex(ValueError,"integrity"):
            validate_evidence(evidence,**IDENTITY)


if __name__ == "__main__":
    unittest.main()
