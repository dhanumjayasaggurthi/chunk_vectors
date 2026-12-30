import unittest
from types import SimpleNamespace

from open_sided_grid import recover_open_sided_grid


def fixture():
    def h(y):
        return {"x0": 10, "x1": 90, "top": y}
    def v(x,a,b):
        return {"x0": x, "top": a, "bottom": b}
    def char(text,x,y):
        return {"text":text,"x0":x,"x1":x+2,"top":y-1,"bottom":y+1,
                "doctop":y-1,"upright":True,"height":2,"width":2}
    return SimpleNamespace(rotation=0, bbox=(0,0,100,100), width=100,height=100,
        horizontal_edges=[h(10),h(20),h(30)],
        vertical_edges=[v(x,a,b) for x in (30,60) for a,b in ((10,20),(30,40),(40,50))],
        chars=[char("A",15,15),char("B",35,15),char("C",65,15),
               char("S",29,25),char("D",15,35),char("E",65,45),char("Z",15,60)])


class OpenSidedProbeTests(unittest.TestCase):
    def test_source_bands_and_spanning_gap(self):
        status,data = recover_open_sided_grid(fixture())
        self.assertEqual(status,"PHYSICAL_BANDS_ONLY")
        self.assertFalse(data["logical_rows_verified"])
        self.assertEqual(data["source_nonspace_glyphs"],6)
        self.assertEqual([[c["text"] for c in b["cells"]] for b in data["bands"]],
                         [["A","B","C"],["S"],["D","",""],["","","E"]])

    def test_keyed_grid_requires_explicit_nonempty_keys_and_keeps_spans(self):
        from open_sided_grid import keyed_source_grid,validate_keyed_binding
        from table_extractor import validate_source_table
        p=fixture()
        _,candidate=recover_open_sided_grid(p)
        self.assertIsNone(keyed_source_grid(candidate,0))  # empty key on last band
        p.chars.append({**p.chars[0],"text":"F","top":44,"bottom":46,"doctop":44})
        _,candidate=recover_open_sided_grid(p)
        grid=keyed_source_grid(candidate,0)
        self.assertEqual(grid["source_cells"],[["A","B","C"],["S",None,None],["D","",""],["F","","E"]])
        self.assertEqual(grid["cell_bboxes"][1][1:],[None,None])
        self.assertFalse(grid["open_sided_grid"]["logical_rows_verified"])
        self.assertEqual(validate_source_table(grid),grid)
        validate_keyed_binding(grid,candidate)
        with self.assertRaisesRegex(ValueError,"requires physical"):
            validate_keyed_binding(grid,None)

    def test_only_completely_blank_trailing_ruled_band_is_retained(self):
        from open_sided_grid import keyed_source_grid, validate_keyed_binding
        p=fixture()
        # Preserve the actual trailing rule while removing all its glyphs.
        p.chars=[c for c in p.chars if c["text"]!="E"]
        _,candidate=recover_open_sided_grid(p)
        grid=keyed_source_grid(candidate,0)
        self.assertEqual(grid["source_cells"][-1],["","",""])
        validate_keyed_binding(grid,candidate)
        # A blank internal ruled band does not establish a logical key.
        p.chars=[c for c in p.chars if c["text"]!="D"]
        _,candidate=recover_open_sided_grid(p)
        self.assertIsNone(keyed_source_grid(candidate,0))

    def test_missing_separator_rejected(self):
        p=fixture(); p.vertical_edges.pop()
        self.assertEqual(recover_open_sided_grid(p),("UNSYNCHRONIZED_SEGMENTS",None))

    def test_unruled_gap_rejected(self):
        p=fixture(); p.horizontal_edges.pop(1)
        self.assertEqual(recover_open_sided_grid(p),("UNRULED_GAP",None))

    def test_competing_rule_rejected(self):
        p=fixture(); p.horizontal_edges.append({"x0":0,"x1":100,"top":60})
        self.assertEqual(recover_open_sided_grid(p),("COMPETING_WIDE_RULES",None))

    def test_crossing_glyph_rejected(self):
        p=fixture(); p.chars[0].update(x0=28,x1=32)
        self.assertEqual(recover_open_sided_grid(p),("GLYPH_CROSSES_COLUMN",None))

    def test_near_overlap_cannot_create_nonpositive_band(self):
        p=fixture()
        for edge in p.vertical_edges:
            if edge["top"] == 40:
                edge.update(top=39.8,bottom=39.9)
        self.assertEqual(recover_open_sided_grid(p),("NONPOSITIVE_NORMALIZED_BAND",None))

    def test_partial_internal_rule_rejected(self):
        p=fixture(); p.horizontal_edges.append({"x0":30,"x1":60,"top":35})
        self.assertEqual(recover_open_sided_grid(p),("COMPETING_INTERNAL_RULE",None))

    def test_rotation_rejected(self):
        p=fixture(); p.rotation=90
        self.assertEqual(recover_open_sided_grid(p),("UNSUPPORTED_PAGE_GEOMETRY",None))

    def test_closed_side_rejected(self):
        p=fixture(); p.vertical_edges.append({"x0":10,"top":10,"bottom":50})
        self.assertEqual(recover_open_sided_grid(p),("CLOSED_OR_MIXED_SIDES",None))


if __name__ == "__main__":
    unittest.main()


