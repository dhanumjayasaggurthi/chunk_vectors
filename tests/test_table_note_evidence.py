"""Synthetic negative/positive guards; real original gate lives separately."""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from table_note_evidence import collect_note_scope,cell_marker_evidence,settings

PROFILE=json.loads((Path(__file__).resolve().parents[1]/"profiles/regulatory_table_note_evidence.example.json").read_text())


def el(text,box,order,kind="text",runs=None):
    return NS(text=text,bbox=NS(**dict(zip(("x0","y0","x1","y1"),box))),
              reading_order=order,element_type=NS(value=kind),runs=runs or [])


def page(number,elements):
    return NS(page_number=number,width=100,height=100,elements=elements,error="",is_blank=False)


class TableNoteEvidenceTests(unittest.TestCase):
    def test_verified_next_section_closes_only_exact_top_source_title(self):
        t=el("",[10,35,90,90],2,"table")
        t.table_continuity={"fragment_index":0,"table_id":"T","source_pages":[1]}
        one=page(1,[el("Table 1\nVisit schedule",[10,10,90,20],0),t])
        two=page(2,[el("Schedule (cont.)",[10,2,90,9],0),
            el("Table 1: Visit schedule",[10,10,90,20],1),el("Notes: original",[10,25,90,40],2)])
        three=page(3,[el("Appendix B New section",[10,10,90,20],0),el("Body",[10,30,90,45],1)])
        cfg=dict(PROFILE,stop_at_verified_section=True)
        self.assertEqual(collect_note_scope([one,two,three],[t],cfg,
            verified_section_starts={3:["Appendix B New section"]})["status"],"NEXT_VERIFIED_SECTION")
        self.assertEqual(collect_note_scope([one,two,three],[t],cfg,
            verified_section_starts={3:["Different title"]})["status"],"NEXT_CAPTION_UNRESOLVED")
        self.assertEqual(collect_note_scope([one,two,three],[t],PROFILE,
            verified_section_starts={3:["Appendix B New section"]})["status"],"NEXT_CAPTION_UNRESOLVED")

    def test_scope_matches_caption_with_optional_colon_and_stops_at_next_table(self):
        t=el("",[10,35,90,90],2,"table")
        t.table_continuity={"fragment_index":0,"table_id":"T","source_pages":[1]}
        one=page(1,[el("Table 1\nVisit schedule",[10,10,90,20],0),t])
        two=page(2,[el("Schedule (cont.)",[10,2,90,9],0),
            el("Table 1: Visit schedule",[10,10,90,20],1),el("Notes: original",[10,25,90,40],2)])
        three=page(3,[el("Schedule (cont.)",[10,2,90,9],0),
            el("Table 2: Visit schedule",[10,10,90,20],1)])
        got=collect_note_scope([one,two,three],[t],PROFILE)
        self.assertEqual([x["physical_page"] for x in got["note_pages"]],[2])
        self.assertEqual(got["status"],"NEXT_DIFFERENT_CAPTION")
        self.assertFalse(got["note_body_ranges_verified"])
        two.elements[0].text="Schedule"
        self.assertEqual(collect_note_scope([one,two,three],[t],PROFILE)["note_pages"],[])

    def test_only_flagged_unique_cell_geometry_promotes_reference(self):
        t=el("",[10,20,90,70],2,"table")
        t.source_table={"sha256":"hash","cell_bboxes":[[[10,20,50,70],[50,20,90,70]]]}
        run=lambda text,b,flags:{"text":text,"bbox":b,"flags":flags,"font":"Test","size_pt":6}
        p=page(1,[el("a",[10,20,90,70],0,runs=[
            run("a",[30,22,33,25],1),run("b",[55,22,58,25],0),run("c",[48,22,52,25],1)]),t])
        got=cell_marker_evidence(p,t,PROFILE)
        self.assertEqual([(r["marker"],r["row"],r["column"]) for r in got["references"]],[("a",0,0)])
        self.assertEqual(len(got["marker_run_diagnostics"]),3)

    def test_inline_numeric_note_requires_exact_immediate_marker_and_grid(self):
        from table_note_evidence import inline_numeric_note_scope,build_note_projection
        cfg=dict(PROFILE,inline_numeric_note_max_gap_pt=6)
        t=el("",[10,20,90,70],1,"table")
        t.source_table={"sha256":"grid","cell_bboxes":[[[10,20,50,70],[50,20,90,70]]],
                        "numeric_rule_recovery":{"source_character_projection_verified":True}}
        def run(text,b,flags,size):
            return {"text":text,"bbox":b,"flags":flags,"font":"Test","size_pt":size,"line":0}
        marker=el("a",[55,22,58,28],0,runs=[run("a",[55,22,58,28],1,6)])
        note=el("a Correct source note.",[12,72,84,82],2,runs=[
            run("a",[12,72,15,78],0,6),run(" Correct source note.",[15,72,84,82],0,10)])
        after=el("Unrelated prose.",[12,95,84,99],3)
        source=page(1,[marker,t,note,after])
        refs=cell_marker_evidence(source,t,cfg)["references"]
        self.assertEqual(len(refs),1)
        scope=inline_numeric_note_scope(source,t,refs,cfg)
        self.assertIsNotNone(scope)
        result=build_note_projection(scope,refs,cfg)
        self.assertEqual(result["locators"],{(1,2)})
        self.assertEqual(result["metadata"]["reference_token_count"],1)
        self.assertIsNone(inline_numeric_note_scope(source,t,refs,PROFILE))
        self.assertIsNone(inline_numeric_note_scope(source,t,[],cfg))
        # A parser may emit different logical lines while the spans are on
        # the same rendered baseline and the source label remains separated.
        from copy import deepcopy
        split=deepcopy(source)
        split.elements[2].runs[1]["line"]=1
        split.elements[2].runs[1]["text"]="Correct source note."
        split.elements[2].text="a\nCorrect source note."
        self.assertIsNotNone(build_note_projection(
            inline_numeric_note_scope(split,split.elements[1],refs,cfg),refs,cfg))
        spaced=deepcopy(source)
        spaced.elements[2].runs.insert(1,run(" ",[15,69,22,82],0,10))
        spaced.elements[2].runs[2]["text"]="Correct source note."
        spaced.elements[2].runs[2]["bbox"][0]=22
        self.assertIsNotNone(build_note_projection(
            inline_numeric_note_scope(spaced,spaced.elements[1],refs,cfg),refs,cfg))
        for change in ("mismatch","distance","competing","unproved","next_line","excess_indent"):
            from copy import deepcopy
            p=deepcopy(source)
            grid=p.elements[1]
            if change=="mismatch":p.elements[2].runs[0]["text"]="b"
            if change=="distance":p.elements[2].bbox.y0=80
            if change=="competing":p.elements[3].bbox.y0=84
            if change=="unproved":grid.source_table["numeric_rule_recovery"]["source_character_projection_verified"]=False
            if change=="next_line":p.elements[2].runs[1]["bbox"][1]+=10
            if change=="excess_indent":p.elements[2].runs[1]["bbox"][0]+=20
            self.assertIsNone(inline_numeric_note_scope(p,grid,refs,cfg),change)

    def test_invalid_profile(self):
        with self.assertRaises(ValueError):
            settings({**PROFILE,"caption_pattern":".*"})
        with self.assertRaises(ValueError):
            settings({**PROFILE,"max_following_pages":100})



class DefinitionCandidateTests(unittest.TestCase):
    def test_small_separate_labels_indent_and_repeated_footer(self):
        from table_note_evidence import definition_candidates,link_marker_candidates,build_note_projection
        def block(order,text,y,x=20,size=10,marker=None):
            runs=[]
            if marker is not None:
                runs.append({"text":marker,"size_pt":6,"bbox":[10,y,12,y+6],"line":0})
                runs.append({"text":" "+text,"size_pt":size,"bbox":[x,y,x+40,y+10],"line":0})
                raw=marker+" "+text
                x=10
            else:
                raw=text
                runs=[{"text":text,"size_pt":size,"bbox":[x,y,x+40,y+10],"line":0}]
            return {"reading_order":order,"text":raw,"bbox":[x,y,x+45,y+10],"runs":runs}
        def source(n,marker):
            return {"physical_page":n,"page_height":100,"source_blocks":[
                *([block(0,"Notes: original",20,x=10)] if n==2 else []),
                block(1,"Start",35,marker=marker),block(2,"end.",46),
                block(3,"Repeated footer\n"+str(n)+"/Document",88,x=9)]}
        scope={"status":"NEXT_DIFFERENT_CAPTION","note_pages":[source(2,"a"),source(3,"b")]}
        result=definition_candidates(scope,PROFILE)
        self.assertEqual(result["status"],"STRUCTURAL_CANDIDATE")
        self.assertEqual([d["source_block_orders"] for d in result["definitions"]],[[1,2],[1,2]])
        self.assertEqual(len(result["footer_candidates"]),2)
        self.assertTrue(result["all_source_blocks_accounted"])
        self.assertFalse(result["note_body_ranges_verified"])
        linked=link_marker_candidates([{"marker":"a, b"}],result,PROFILE)
        self.assertEqual([x["definition_page"] for x in linked["links"]],[2,3])
        self.assertFalse(linked["note_semantics_verified"])
        projection=build_note_projection(scope,[{"marker":"a, b"}],PROFILE)
        self.assertEqual(projection["metadata"]["definition_count"],2)
        self.assertEqual(projection["metadata"]["reference_token_count"],2)
        self.assertEqual(projection["locators"],{(2,0),(2,1),(2,2),(3,1),(3,2)})
        self.assertEqual(projection["records"][1]["source_blocks"][1]["text"],"end.")
        self.assertIsNone(build_note_projection(scope,[{"marker":"a"}],PROFILE))
        self.assertIsNone(build_note_projection(scope,[{"marker":"a, b, c"}],PROFILE))
        scope["note_pages"][0]["source_blocks"][1]["text"]="altered source"
        self.assertIsNone(build_note_projection(scope,[{"marker":"a, b"}],PROFILE))
        scope["note_pages"][0]["source_blocks"][1]["text"]="a Start"
        scope["note_pages"][1]["source_blocks"].insert(2,block(9,"Unrelated",70,x=4))
        result=definition_candidates(scope,PROFILE)
        self.assertEqual(result["status"],"REVIEW_REQUIRED")
        self.assertFalse(link_marker_candidates([{"marker":"a"}],result,PROFILE)["links"])
