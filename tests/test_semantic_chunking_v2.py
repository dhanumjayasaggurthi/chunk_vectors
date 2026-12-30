"""Quality and performance-shape tests for semantic v2 chunk projections."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from pdf_processor import BBox, DocumentStructure, ElementType, PageContent, PageElement, TocEntry


def document_with_continued_table(*, header_change=False, gap=False):
    pages=[]
    for number in range(1,5):
        header=["Subject ID","Adverse Events"] if not (header_change and number==3) else ["Patient","Events"]
        rows=[header]+[[f"ROW-{number}-{i}", f"Headache {number}-{i}"] for i in range(7)]
        table=PageElement(
            element_type=ElementType.TABLE,
            bbox=BBox(40,70 if number>1 else 130,550,745),
            text="| Subject ID | Adverse Events |\n|------------|----------------|\n"+
                 "\n".join(f"| {r[0]} | {r[1]} |" for r in rows[1:]),
            reading_order=1,
            source_table={"max_columns":2,"source_cells":rows},
        )
        text=PageElement(
            element_type=ElementType.TEXT,bbox=BBox(50,10,550,55),
            text="Safety details continue across the following pages.",
            reading_order=0,
        )
        pages.append(PageContent(
            page_number=number+(1 if gap and number>=3 else 0),
            width=612,height=792,
            elements=[text,table],
            raw_text=text.text,has_tables=True,
        ))
    return DocumentStructure(
        file_path="test.pdf",file_name="test.pdf",doc_id="a"*64,
        page_count=5 if gap else 4,
        pages=pages,toc=[TocEntry(1,"3. Safety",1)],has_toc=True,
    )


def config(**overrides):
    result={
        "strategy":"toc_then_semantic","boundary_mode":"semantic_v2",
        "min_tokens":25,"max_tokens":100,"overlap_tokens":20,
        "preserve_headers":True,"small_section_policy":"keep",
        "tokenizer":"cl100k_base","table_row_mode":"rows",
        "table_continuation":"conservative","max_table_pages":8,
        "table_edge_fraction":0.25,"table_x_tolerance":0.05,
    }
    result.update(overrides)
    return result


class SemanticChunkV2Tests(unittest.TestCase):
    def test_wrapped_labeled_title_requires_aligned_value_and_complete_runs(self):
        from semantic_chunking_v2 import wrapped_title_field_matches
        from processing_profile import load_profile
        cfg=load_profile("profiles/regulatory_strict_prose.example.yml")["chunking"]["paragraph_layout"]
        def run(text,x,y,end,bold=True,font="Body"):
            return {"text":text,"font":font,"size_pt":10,"line":0,"bold":bold,
                    "bbox":[x,y,end,y+11]}
        def block(runs,order):
            b=[min(r["bbox"][0] for r in runs),min(r["bbox"][1] for r in runs),
               max(r["bbox"][2] for r in runs),max(r["bbox"][3] for r in runs)]
            return PageElement(ElementType.TEXT,BBox(*b),text=" ".join(r["text"] for r in runs),
                               reading_order=order,runs=runs)
        title=block([run("TITLE:",10,10,40),run("A LONG TITLE",70,10,170)],0)
        continuation=block([run("CONTINUES HERE",70,26,160)],1)
        next_label=block([run("DATE:",10,48,40),run("TODAY",70,48,100)],2)
        page=PageContent(page_number=1,width=200,height=300,elements=[])
        self.assertEqual(wrapped_title_field_matches(page,[title,continuation,next_label],cfg),
                         {0:(2,("TITLE: A LONG TITLE","CONTINUES HERE"))})
        for wrong in (block([run("CONTINUATION",50,26,160)],1),
                      block([run("CONTINUATION",70,36,160)],1),
                      block([run("CONTINUATION",70,26,160,font="Other")],1)):
            self.assertEqual(wrapped_title_field_matches(page,[title,wrong,next_label],cfg),{})
        continuation.text+=" unmatched"
        self.assertEqual(wrapped_title_field_matches(page,[title,continuation,next_label],cfg),{})
        self.assertEqual(wrapped_title_field_matches(page,[title,continuation,next_label],{}),{})

    def test_strict_layout_join_retains_source_slices_and_repeated_footers(self):
        from semantic_chunking_v2 import chunk_semantic_v2
        from processing_profile import load_profile
        policy=load_profile("profiles/regulatory_strict_prose.example.yml")["chunking"]
        def block(text,x,y,order,*,font="Body",line_width=400):
            lines=text.splitlines()
            return PageElement(ElementType.TEXT,BBox(x,y,x+line_width,y+12*len(lines)),
                text=text,reading_order=order,runs=[
                    {"text":line,"font":font,"size_pt":10,"line":i,"bbox":[x,y+i*12,x+line_width,y+(i+1)*12]}
                    for i,line in enumerate(lines)])
        def make_doc(continuation="and continues\non the next page.",font="Body",x=40,barrier=False):
            pages=[]
            for n in range(1,4):
                elements=[block("The source begins\nand remains unfinished",40,700,0)] if n==1 else [
                    block(continuation,x,40,0,font=font)] if n==2 else [block("A complete paragraph.\nAnother line.",40,50,0)]
                if n==1 and barrier:
                    elements.append(PageElement(ElementType.IMAGE,BBox(0,740,20,745),reading_order=1,
                        visual_asset={"source":"synthetic"}))
                elements.append(block("Repeated source footer\n"+str(n)+"/Document",40,770,2))
                pages.append(PageContent(page_number=n,width=600,height=800,elements=elements))
            return DocumentStructure(file_path="layout.pdf",file_name="layout.pdf",doc_id="a"*64,
                page_count=3,pages=pages)
        rows=chunk_semantic_v2(make_doc(),policy)
        row=next(r for r in rows if "The source begins" in r.chunk_text)
        self.assertIn("unfinished and continues",row.chunk_text)
        self.assertTrue(row.chunk_metadata["cross_page_paragraph_joined"])
        sources=row.chunk_metadata["prose_source_units"]
        self.assertEqual([s["paragraph_index"] for s in sources[:2]],[0,0])
        self.assertEqual([row.chunk_text[s["char_start"]:s["char_end"]] for s in sources[:2]],
                         ["The source begins and remains unfinished","and continues on the next page."])
        self.assertEqual(sum(len(r.chunk_metadata.get("source_page_furniture",[])) for r in rows),3)
        self.assertFalse(any("Repeated source footer" in r.chunk_text for r in rows))
        footer_only=make_doc()
        footer_only.pages[1].elements=footer_only.pages[1].elements[1:]
        result=chunk_semantic_v2(footer_only,policy)
        self.assertTrue(any("2/Document" in r.chunk_text for r in result))
        self.assertEqual(sum(len(r.chunk_metadata.get("source_page_furniture",[])) for r in result),2)
        for doc in (make_doc(font="Other"),make_doc(x=90),make_doc(continuation="New paragraph.\nSeparate text."),
                    make_doc(barrier=True)):
            result=chunk_semantic_v2(doc,policy)
            self.assertFalse(any(r.chunk_metadata["cross_page_paragraph_joined"] for r in result))

    def test_layout_configuration_rejects_invalid_values(self):
        from processing_profile import load_profile,validate_profile
        from copy import deepcopy
        base=load_profile("profiles/regulatory_strict_prose.example.yml")
        for key,value in (("min_repeated_pages",1),("page_edge_fraction",.9),
                          ("join_same_page","true"),("footer_number_pattern",".*")):
            profile=deepcopy(base)
            profile["chunking"]["paragraph_layout"][key]=value
            with self.assertRaises(ValueError):
                validate_profile(profile)

    def test_printed_toc_requires_unique_corroborated_offset_and_source_heading(self):
        from semantic_chunking_v2 import verified_printed_toc, chunk_semantic_v2
        from processing_profile import load_profile
        policy=load_profile("profiles/regulatory_strict_prose.example.yml")["chunking"]
        cfg=dict(policy["printed_toc"],min_confirmations=2,min_entries_per_page=2)
        policy=dict(policy,printed_toc=cfg)
        def page(n,*texts):
            return PageContent(page_number=n,width=600,height=800,
                elements=[PageElement(ElementType.TEXT,BBox(0,i*20,500,(i+1)*20),
                    text=t,reading_order=i) for i,t in enumerate(texts)])
        doc=DocumentStructure(file_path="test.pdf",file_name="test.pdf",doc_id="e"*64,
            page_count=5,pages=[page(1,"1. Safety........ 2","2. Results........ 3",
                                      "3. Unmatched........ 4"),
                                page(3,"Before heading.","1. SAFETY","First body."),
                                page(4,"2. Results","Second body."),
                                page(5,"Not a heading.")])
        toc=verified_printed_toc(doc,cfg)
        self.assertEqual([(x.title,x.page_number) for x in toc],
                         [("1. Safety",3),("2. Results",4)])
        chunks=chunk_semantic_v2(doc,policy)
        named=[c for c in chunks if c.section_title=="1. SAFETY"]
        self.assertEqual(len(named),1)
        self.assertEqual(named[0].chunk_text,"1. SAFETY\n\nFirst body.")
        self.assertNotIn("Before heading.",named[0].chunk_text)
        self.assertEqual(verified_printed_toc(doc,dict(cfg,min_confirmations=3)),[])
        # Equal support for two offsets is ambiguous; do not guess.
        doc.pages.extend([page(6,"1. Safety"),page(7,"2. Results")])
        self.assertEqual(verified_printed_toc(doc,cfg),[])


    def test_wrapped_printed_toc_heading_is_one_source_unit(self):
        from semantic_chunking_v2 import verified_printed_toc, chunk_semantic_v2
        from processing_profile import load_profile
        policy=load_profile("profiles/regulatory_strict_prose.example.yml")["chunking"]
        policy=dict(policy,printed_toc=dict(policy["printed_toc"],
                    min_confirmations=2,min_entries_per_page=2))
        def page(n,*texts):
            return PageContent(page_number=n,width=600,height=800,
                elements=[PageElement(ElementType.TEXT,BBox(0,i*20,500,(i+1)*20),
                    text=t,reading_order=i) for i,t in enumerate(texts)])
        doc=DocumentStructure(file_path="test.pdf",file_name="test.pdf",doc_id="f"*64,
            page_count=4,pages=[page(1,"Appendix A\nSchedule of Activities........ 2",
                                      "2. Results........ 3"),
                                page(3,"Appendix A\nSchedule of Activities","Body."),
                                page(4,"2. Results","Second body.")])
        self.assertEqual([x.title for x in verified_printed_toc(doc,policy["printed_toc"])],
                         ["Appendix A Schedule of Activities","2. Results"])
        rows=chunk_semantic_v2(doc,policy)
        target=[c for c in rows if c.section_title=="Appendix A Schedule of Activities"]
        self.assertEqual(len(target),1)
        self.assertEqual(target[0].chunk_text,"Appendix A Schedule of Activities\n\nBody.")

    def test_font_specific_prose_symbol_projection_preserves_source_hash(self):
        import hashlib
        from semantic_chunking_v2 import chunk_semantic_v2
        from processing_profile import load_profile
        policy=load_profile("profiles/regulatory_strict_prose.example.yml")["chunking"]
        text="Dose \uf0b1 5; unknown \uf0b1."
        runs=[{"text":"Dose ","font":"Body","line":0},{"text":"\uf0b1","font":"Symbol","line":0},
              {"text":" 5; unknown \uf0b1.","font":"Body","line":0}]
        el=PageElement(ElementType.TEXT,BBox(20,20,500,40),text=text,reading_order=0,runs=runs)
        doc=DocumentStructure(file_path="test.pdf",file_name="test.pdf",doc_id="a"*64,page_count=1,
            pages=[PageContent(page_number=1,width=600,height=800,elements=[el])])
        row=chunk_semantic_v2(doc,policy)[0]
        self.assertEqual(row.chunk_text,"Dose ± 5; unknown \uf0b1.")
        source=row.chunk_metadata["prose_source_units"][0]
        self.assertEqual(source["source_text_sha256"],hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(source["symbol_mappings"][0]["source"],"\uf0b1")
        self.assertEqual(el.text,text)

    def test_cross_block_heading_requires_exact_title_bold_alignment_and_adjacency(self):
        from semantic_chunking_v2 import chunk_semantic_v2,verified_printed_toc
        from processing_profile import load_profile
        policy=load_profile("profiles/regulatory_strict_prose.example.yml")["chunking"]
        policy=dict(policy,printed_toc=dict(policy["printed_toc"],min_confirmations=2,min_entries_per_page=2))
        def element(text,order,box,bold=True):
            return PageElement(ElementType.TEXT,BBox(*box),text=text,reading_order=order,
                runs=[{"text":text,"font":"Bold","size_pt":14,"bold":bold,"line":0,"bbox":list(box)}])
        def make(second_bold=True,x=150,barrier=False):
            pages=[
                PageContent(page_number=1,width=600,height=800,elements=[
                    element("Appendix A The wrapped heading........ 2",0,[40,50,500,64]),
                    element("2. Results........ 3",1,[40,70,500,84])]),
                PageContent(page_number=3,width=600,height=800,elements=[
                    element("Appendix A The wrapped",0,[100,50,500,64]),
                    *([PageElement(ElementType.IMAGE,BBox(0,64,30,65),reading_order=1,
                                    visual_asset={"source":"test"})] if barrier else []),
                    element("heading",2,[x,64,x+300,78],second_bold),
                    element("Body paragraph.",3,[100,100,500,114],False)]),
                PageContent(page_number=4,width=600,height=800,elements=[
                    element("2. Results",0,[100,50,500,64]),element("Results.",1,[100,80,500,94],False)])]
            return DocumentStructure(file_path="test.pdf",file_name="test.pdf",doc_id="f"*64,page_count=4,pages=pages)
        doc=make()
        toc=verified_printed_toc(doc,policy["printed_toc"],policy["paragraph_layout"])
        self.assertIn("Appendix A The wrapped heading",[t.title for t in toc])
        row=next(r for r in chunk_semantic_v2(doc,policy) if r.section_title=="Appendix A The wrapped heading")
        self.assertEqual(row.chunk_text,"Appendix A The wrapped heading\n\nBody paragraph.")
        self.assertEqual([s["paragraph_index"] for s in row.chunk_metadata["prose_source_units"]],[0,0,1])
        for bad in (make(second_bold=False),make(x=20),make(barrier=True)):
            self.assertFalse(verified_printed_toc(bad,policy["printed_toc"],policy["paragraph_layout"]))

    def test_json_rows_preserve_null_empty_and_source_row_provenance(self):
        from semantic_chunking_v2 import chunk_semantic_v2
        from processing_profile import load_profile
        doc=document_with_continued_table()
        doc.pages=doc.pages[:1]
        doc.page_count=1
        table=doc.pages[0].elements[1]
        rows=[["Activity","Visit",None],["", "−0.5","x|\n y"]]
        table.source_table={"max_columns":3,"source_cells":rows}
        policy=load_profile("profiles/regulatory_strict_prose.example.yml")["chunking"]
        raw=next(c for c in chunk_semantic_v2(doc,policy)
                 if c.chunk_metadata.get("table_storage_mode")=="whole_v1")
        decoded=[json.loads(line) for line in raw.chunk_text.splitlines() if line.startswith("{")]
        self.assertEqual(decoded[0]["column_count"],3)
        self.assertEqual([record["cells"] for record in decoded[1:]],rows)
        self.assertEqual([record["source_row_index"] for record in decoded[1:]],[0,1])
        self.assertEqual(raw.chunk_metadata["table_header_projection"],"json_rows_v1")
        self.assertFalse(raw.chunk_metadata["embedding_eligible"])

    def test_strict_prose_whole_or_standalone_and_exact_source_ownership(self):
        from semantic_chunking_v2 import chunk_semantic_v2
        import hashlib
        paragraphs=["First short paragraph.", "Second short paragraph.",
                    " ".join("long original paragraph" for _ in range(100)),
                    "Final short paragraph."]
        def document(values):
            return DocumentStructure(file_path="strict.pdf",file_name="strict.pdf",
                doc_id="c"*64,page_count=1,pages=[PageContent(page_number=1,
                width=612,height=792,elements=[PageElement(ElementType.TEXT,
                    BBox(1,10+i*20,500,25+i*20),text=p,reading_order=i)
                    for i,p in enumerate(values)])])
        policy=config(prose_policy="strict_section_v1",table_storage_mode="whole_v1",
                      overlap_tokens=0,preserve_headers=False,max_tokens=100)
        small=chunk_semantic_v2(document(paragraphs[:2]),policy)
        self.assertEqual([c.chunk_text for c in small],["\n\n".join(paragraphs[:2])])
        self.assertEqual(small[0].section_title,"Default section")
        large=chunk_semantic_v2(document(paragraphs),policy)
        self.assertEqual([c.chunk_text for c in large],paragraphs)
        self.assertEqual([c.chunk_index for c in large],list(range(4)))
        self.assertTrue(large[2].chunk_metadata["oversized_paragraph_preserved"])
        self.assertEqual([c.chunk_metadata["prose_source_units"][0]["text_sha256"]
                          for c in large],[hashlib.sha256(p.encode()).hexdigest() for p in paragraphs])
        self.assertTrue(all(not c.chunk_metadata["overlap_copied"] for c in large))
        with self.assertRaises(ValueError):
            chunk_semantic_v2(document(paragraphs),dict(policy,overlap_tokens=1))

    def test_bounded_strict_prose_keeps_paragraphs_and_boundaries(self):
        from semantic_chunking_v2 import Unit, _strict_groups
        units=[Unit("aaaa",1,1,("A",),"text"),
               Unit("bbbb",1,1,("A",),"text"),
               Unit("cc",1,1,("A",),"text"),
               Unit("long paragraph",1,1,("A",),"text"),
               Unit("tail",1,1,("A",),"text"),
               Unit("",1,1,("A",),"table_boundary"),
               Unit("after",1,1,("A",),"text"),
               Unit("heading",2,2,("B",),"text",section_boundary=True)]
        groups=list(_strict_groups(units,10,len,bounded_paragraphs=True))
        self.assertEqual([[x.text for x in g] for g in groups],
            [["aaaa","bbbb"],["cc"],["long paragraph"],["tail"],["after"],["heading"]])
        self.assertEqual([u for g in groups for u in g],[u for u in units if u.text])

    def test_strict_prose_table_gap_and_heading_are_boundaries(self):
        from semantic_chunking_v2 import Unit, _strict_groups
        units=[Unit("first",1,1,("A",),"text"),
               Unit("",1,1,("A",),"table_boundary"),
               Unit("second",1,1,("A",),"text"),
               Unit("heading",1,1,("A",),"text",section_boundary=True),
               Unit("body",1,1,("A",),"text"),
               Unit("after gap",3,3,("A",),"text")]
        self.assertEqual([[u.text for u in g] for g in _strict_groups(units,100,len)],
                         [["first"],["second"],["heading","body"],["after gap"]])

    def test_strict_profile_is_opt_in_and_embedding_limit_is_explicit(self):
        from processing_profile import load_profile, validate_profile
        from reuse_materialize import compose_embedding_text
        from copy import deepcopy
        from types import SimpleNamespace
        old=load_profile("profiles/regulatory_whole_tables.example.yml")
        strict=load_profile("profiles/regulatory_strict_prose.example.yml")
        self.assertNotIn("prose_policy",old["chunking"])
        self.assertNotEqual(old["_fingerprint"],strict["_fingerprint"])
        for changes in ({"overlap_tokens":1},{"preserve_headers":True},
                        {"small_section_policy":"merge_forward"},
                        {"merge_cross_page_paragraphs":True},{"prose_policy":"unknown"}):
            invalid=deepcopy(strict)
            invalid["chunking"].update(changes)
            with self.assertRaises(ValueError):
                validate_profile(invalid)
        with self.assertRaisesRegex(ValueError,"Composed embedding input exceeds"):
            compose_embedding_text(SimpleNamespace(chunk_text="word "*300),
                                   ["chunk_text"],{},max_tokens=100)

    def test_captioned_multirow_continuation_requires_caption_marker_and_geometry(self):
        from table_continuity import link_tables, iter_logical_table_rows
        from processing_profile import load_profile
        policy=load_profile('profiles/regulatory_whole_tables.example.yml')['chunking']
        doc=document_with_continued_table()
        doc.pages=doc.pages[:2]
        header=[['Activity','Visit',None],[None,'Day 1','Day 7']]
        boxes=[[[40,130,200,170],[200,130,550,150],None],
               [None,[200,150,375,170],[375,150,550,170]],
               [[40,170,200,190],[200,170,375,190],[375,170,550,190]]]
        for i,page in enumerate(doc.pages):
            page.elements[0].text=('Schedule (cont.)\n' if i else '')+'Table 1 Assessment visits'
            page.elements[1].source_table={'max_columns':3,'source_cells':header+[[f'Activity {i}','x','']], 'cell_bboxes':boxes}
            page.elements[1].text='source physical cells'
        groups=link_tables(doc,policy)
        self.assertEqual(len(groups),1)
        rows=list(iter_logical_table_rows(next(iter(groups.values()))))
        self.assertEqual([row for _,_,row in rows],header+[['Activity 0','x',''],['Activity 1','x','']])
        self.assertEqual(doc.pages[1].elements[1].table_continuity['repeated_header_rows'],2)
        doc.pages[1].elements[0].text='Table 1 Assessment visits'
        self.assertEqual(len(link_tables(doc,policy)),2)
        doc.pages[1].elements[0].text='Schedule (cont.)\nTable 2 Different visits'
        self.assertEqual(len(link_tables(doc,policy)),2)
        doc.pages[1].elements[0].text='Schedule (cont.)\nTable 1 Assessment visits'
        import copy
        doc.pages[1].elements[1].source_table['cell_bboxes']=copy.deepcopy(boxes)
        doc.pages[1].elements[1].source_table['cell_bboxes'][2][1][2]+=50
        self.assertEqual(len(link_tables(doc,policy)),2)

    def test_keyed_linkage_requires_source_binding_caption_and_column_geometry(self):
        from open_sided_grid import recover_open_sided_grid,keyed_source_grid
        from test_open_sided_grid import fixture
        from table_continuity import link_tables,iter_logical_table_rows
        from processing_profile import load_profile
        import copy
        profile=load_profile("profiles/regulatory_open_sided_extraction.example.yml")
        policy=profile["chunking"]
        p=fixture()
        p.chars.append({**p.chars[0],"text":"F","top":44,"bottom":46,"doctop":44})
        _,candidate=recover_open_sided_grid(p)
        grid=keyed_source_grid(candidate,0)
        doc=document_with_continued_table()
        doc.pages=doc.pages[:2]
        for page in doc.pages:
            page.width=100
            page.height=60
            page.elements[0].bbox=BBox(10,0,90,9)
            page.elements[0].text="Table 1—Example source table—Continued"
            page.elements[1].bbox=BBox(*candidate["bbox"])
            page.elements[1].source_table=copy.deepcopy(grid)
            page.open_sided_band_evidence={"candidate":candidate}
        groups=link_tables(doc,policy)
        self.assertEqual(len(groups),1)
        fragments=next(iter(groups.values()))
        self.assertFalse(fragments[0].table_continuity["logical_rows_verified"])
        self.assertEqual(fragments[0].table_continuity["method"],"captioned_keyed_physical_v1")
        self.assertEqual(len(list(iter_logical_table_rows(fragments))),7)
        doc.pages[1].elements[0].text="Table 2—Another table—Continued"
        self.assertEqual(len(link_tables(doc,policy)),2)
        doc.pages[1].elements[0].text="Table 1—Example source table—Continued"
        doc.pages[1].open_sided_band_evidence=None
        self.assertEqual(len(link_tables(doc,policy)),2)
        self.assertEqual(len(link_tables(doc,config())),2)

    def test_grid_glyph_parity_only_suppresses_complete_duplicate_blocks(self):
        from semantic_chunking_v2 import grid_text_duplicate_evidence
        policy={"table_text_dedup_mode":"grid_glyph_parity_v1","table_text_dedup_tolerance_pt":1.0}
        grid=PageElement(ElementType.TABLE,BBox(10,10,90,50),reading_order=2,
                         source_table={"format":"pdfplumber_cells_v1","sha256":"source",
                         "source_cells":[["A","x"],["B",""]],
                         "cell_bboxes":[[[10,10,60,30],[60,10,90,30]],
                                        [[10,30,60,50],[60,30,90,50]]]})
        a=PageElement(ElementType.TEXT,BBox(15,15,80,25),text="A x",reading_order=3,
                      runs=[{"text":"A x","bbox":[15,15,80,25]}])
        b=PageElement(ElementType.TEXT,BBox(15,35,25,45),text="B",reading_order=4,
                      runs=[{"text":"B","bbox":[15,35,25,45]}])
        footer=PageElement(ElementType.TEXT,BBox(15,55,25,65),text="A",reading_order=5)
        page=PageContent(1,100,100,elements=[grid,a,b,footer])
        duplicate,report=grid_text_duplicate_evidence(page,page.elements,policy)
        self.assertEqual(duplicate,{id(a),id(b)})
        self.assertEqual(report[0]["status"],"GRID_GLYPH_PARITY")
        b.text="B 7"
        self.assertEqual(grid_text_duplicate_evidence(page,page.elements,policy)[0],set())
        b.text="B"; b.runs[0]["bbox"]=[15,35,25,55]
        self.assertEqual(grid_text_duplicate_evidence(page,page.elements,policy)[0],set())
        b.runs[0]["bbox"]=[15,35,25,45]
        self.assertEqual(grid_text_duplicate_evidence(page,page.elements,{})[0],set())

    def test_whole_table_profile_keeps_complete_grid_and_one_summary(self):
        import tiktoken
        from processing_profile import load_profile
        from reuse_materialize import prepare_document, quality_summary
        doc=document_with_continued_table()
        profile=load_profile("profiles/regulatory_whole_tables.example.yml")
        rows=prepare_document(doc,profile)
        raw=[row for row in rows if json.loads(row[13]).get("table_storage_mode")=="whole_v1"]
        self.assertEqual(len(raw),1)
        row=raw[0]
        meta=json.loads(row[13])
        self.assertEqual(row[8:10],(1,4))
        self.assertEqual(json.loads(row[14]),["table"])
        self.assertFalse(meta["embedding_eligible"])
        for page in range(1,5):
            for index in range(7):
                self.assertEqual(row[6].count(f"ROW-{page}-{index}"),1)
        summary=rows[row[3]+1]
        self.assertEqual(json.loads(summary[13])["source_chunk_id"],row[0])
        self.assertEqual(json.loads(summary[14]),["table_summary"])
        self.assertLessEqual(len(tiktoken.get_encoding("cl100k_base").encode(summary[6])),
                             profile["chunking"]["max_tokens"])
        self.assertEqual(quality_summary(rows,profile["chunking"])["structural_errors"],0)

    def test_whole_grid_preserves_blank_positions_and_multilevel_header(self):
        from semantic_chunking_v2 import chunk_semantic_v2
        from processing_profile import load_profile
        doc=document_with_continued_table()
        doc.pages=doc.pages[:1]
        doc.page_count=1
        table=doc.pages[0].elements[1]
        table.source_table={"max_columns":4,"source_cells":[
            ["Activity","Visit",None,None],["", "Day 1","Day 7","Day 14"],
            ["ECG","X","","X"],["Blood","","X",""],["Dose","−0.005","0","12.45"]]}
        policy=load_profile("profiles/regulatory_whole_tables.example.yml")["chunking"]
        raw=next(c for c in chunk_semantic_v2(doc,policy)
                 if c.chunk_metadata.get("table_storage_mode")=="whole_v1")
        self.assertIn("| Activity | Visit |  |  |",raw.chunk_text)
        self.assertIn("|  | Day 1 | Day 7 | Day 14 |",raw.chunk_text)
        self.assertIn("| ECG | X |  | X |",raw.chunk_text)
        self.assertIn("| Blood |  | X |  |",raw.chunk_text)
        self.assertIn("| Dose | −0.005 | 0 | 12.45 |",raw.chunk_text)
        self.assertEqual(table.source_table["source_cells"][0][2],None)
        policy={**policy,"whole_table_max_bytes":16}
        with self.assertRaisesRegex(ValueError,"WHOLE_TABLE_BYTE_LIMIT"):
            chunk_semantic_v2(doc,policy)

    def test_final_pdf_order_remaps_all_links(self):
        import hashlib
        from reuse_materialize import finalize_pdf_rows, quality_summary
        def row(i, page, text, **extra):
            return (str(i), "doc", "profile", i, "test.pdf", "test.pdf",
                    text, text, page, page, "Safety", "[]", "{}",
                    json.dumps({"section_id": "section", **extra}), '["text"]', "{}")
        rows = [
            row(0, 1, "Native one"),
            row(1, 3, "Table first", table_id="t"),
            row(2, 3, "Table second", table_id="t"),
            row(3, 50, "Native final"),
            row(4, 3, "Summary", source_kind="table_summary", table_id="t", source_chunk_id="1"),
            row(5, 2, "OCR two", source_kind="ocr"),
            row(6, 18, "Visual eighteen", source_kind="visual_model"),
        ]
        final = finalize_pdf_rows(rows)
        self.assertEqual([r[8] for r in final], [1,2,3,3,3,18,50])
        self.assertEqual([r[6] for r in final],
                         ["Native one","OCR two","Table first","Table second","Summary",
                          "Visual eighteen","Native final"])
        self.assertCountEqual([r[6] for r in rows], [r[6] for r in final])
        self.assertEqual(json.loads(final[4][13])["source_chunk_id"], final[2][0])
        for i, r in enumerate(final):
            meta=json.loads(r[13])
            self.assertEqual(r[3], i)
            self.assertEqual(r[0], hashlib.sha256(("profile"+chr(0)+"doc"+chr(0)+str(i)).encode()).hexdigest())
            self.assertEqual(meta["section_chunk_index"], i)
            self.assertEqual(meta["previous_chunk_id"], final[i-1][0] if i else None)
            self.assertEqual(meta["next_chunk_id"], final[i+1][0] if i+1<len(final) else None)
        self.assertEqual(finalize_pdf_rows(final), final)
        self.assertEqual(quality_summary(final, config())["structural_errors"], 0)

    def test_native_duplicate_removed_only_inside_matching_cell(self):
        from semantic_chunking_v2 import _units
        doc=document_with_continued_table()
        page=doc.pages[0]
        table=page.elements[1]
        table.source_table["cell_bboxes"]=[[[40,130,100,150],[100,130,550,150]],
                                          [[40,150,100,170],[100,150,550,170]]]
        inside=PageElement(ElementType.TEXT,BBox(45,152,95,166),text="ROW-1-0",reading_order=2)
        outside=PageElement(ElementType.TEXT,BBox(40,750,100,765),text="ROW-1-0",reading_order=3)
        page.elements.extend([inside,outside])
        units=list(_units(doc,config()))
        native=[u for u in units if u.kind=="text" and u.text=="ROW-1-0"]
        self.assertEqual(len(native),1)
        self.assertTrue(any(u.kind=="table" and "ROW-1-0" in u.text for u in units))
        self.assertIn(inside,page.elements)

    def test_later_data_row_is_not_a_continuation_header(self):
        from table_continuity import _header
        from semantic_chunking_v2 import _has_header
        doc=document_with_continued_table()
        table=doc.pages[0].elements[1]
        table.source_table["source_cells"]=[["",None],["Visit","Week 12"],["Labs","X"]]
        self.assertEqual(_header(table),())
        self.assertFalse(_has_header(table))

    def test_physical_body_retrieval_is_versioned_and_never_logical(self):
        from configurable_chunking import chunk_with_profile
        from open_grid_recovery import FORMAT, _canonical
        from table_extractor import _json_bytes
        from processing_profile import validate_profile, load_profile
        from reuse_materialize import prepare_document, quality_summary
        import hashlib
        import tiktoken
        doc=document_with_continued_table()
        table=doc.pages[0].elements[1]
        table.bbox=BBox(40,50,550,120)
        cells=[["Code","Description","Rate"]]
        grid={"format":"pdfplumber_cells_v1","source_cells":cells,
              "cell_bboxes":[[[40,50,100,120],[100,50,400,120],[400,50,550,120]]],
              "row_count":1,"max_columns":3,"sha256":hashlib.sha256(_json_bytes(cells)).hexdigest()}
        table.source_table=grid
        table.text="| Code | Description | Rate |\n| --- | --- | --- |"
        body_cells=[[f"PHYSICAL_{i:02d}","multilingual 日本語 dose example",""] for i in range(1,13)]
        body={"format":FORMAT,"logical_rows_verified":False,"header_bbox":[40,50,550,120],
              "column_boundaries":[40,100,400,550],"line_boundaries":[120+20*i for i in range(13)],
              "physical_cells":body_cells,
              "nonspace_characters":sum(sum(not x.isspace() for x in cell) for row in body_cells for cell in row)}
        body["sha256"]=hashlib.sha256(_canonical(body)).hexdigest()
        table.physical_table_body=body
        original=json.dumps([grid,body],sort_keys=True)
        policy=config(max_tokens=100,min_tokens=60,overlap_tokens=20,
                      small_section_policy="merge_forward",table_summary_mode="extractive")
        off=chunk_with_profile(doc,policy)
        self.assertFalse(any("PHYSICAL_01" in c.chunk_text for c in off))
        active={**policy,"physical_table_body_mode":"lines"}
        chunks=chunk_with_profile(doc,active)
        physical=[c for c in chunks if "physical_table_body" in c.content_types]
        self.assertGreater(len(physical),1)
        enc=tiktoken.get_encoding("cl100k_base")
        indices=[]
        for c in physical:
            self.assertLessEqual(len(enc.encode(c.chunk_text)),100)
            self.assertEqual(c.content_types,["physical_table_body"])
            self.assertIn("logical rows unverified",c.chunk_text)
            self.assertEqual((c.page_start,c.page_end),(1,1))
            meta=c.chunk_metadata
            self.assertNotIn("table_id",meta)
            self.assertNotIn("table_summaries",meta)
            self.assertFalse(meta["overlap_copied"])
            info=meta["physical_table_body"]
            self.assertFalse(info["logical_rows_verified"])
            self.assertEqual(info["physical_body_sha256"],body["sha256"])
            self.assertEqual(info["source_header_sha256"],grid["sha256"])
            indices.extend(info["physical_line_indices"])
        self.assertEqual(indices,list(range(1,13)))
        text="\n".join(c.chunk_text for c in physical)
        for i in range(1,13):
            self.assertEqual(text.count(f"PHYSICAL_{i:02d}"),1)
        self.assertIn("日本語",text)
        self.assertEqual(json.dumps([grid,body],sort_keys=True),original)
        self.assertFalse(any(c.chunk_metadata.get("table_source_pages")==[1,2,3,4] for c in chunks))
        p=load_profile("profiles/regulatory_semantic_v2_example.yml")
        p["chunking"].update(active)
        validate_profile(p)
        rows=prepare_document(doc,p)
        self.assertEqual(quality_summary(rows,p["chunking"])["structural_errors"],0)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"profile.json"
            raw={k:v for k,v in p.items() if k!="_fingerprint"}
            path.write_text(json.dumps(raw),encoding="utf-8")
            enabled=load_profile(str(path))
            raw["chunking"].pop("physical_table_body_mode")
            path.write_text(json.dumps(raw),encoding="utf-8")
            self.assertNotEqual(enabled["_fingerprint"],load_profile(str(path))["_fingerprint"])
        p["chunking"]["table_row_mode"]="legacy"
        with self.assertRaises(ValueError):
            validate_profile(p)

    def test_optional_extractive_summary_once_per_table_and_lossless(self):
        from configurable_chunking import chunk_with_profile
        doc=document_with_continued_table()
        original=json.dumps([page.elements[1].source_table for page in doc.pages],sort_keys=True)
        baseline=chunk_with_profile(doc,config())
        with_summary=chunk_with_profile(doc,config(table_summary_mode="extractive"))
        disabled=chunk_with_profile(doc,config(table_summary_mode="none"))
        self.assertEqual([c.chunk_text for c in baseline],[c.chunk_text for c in with_summary])
        self.assertEqual([c.chunk_text for c in baseline],[c.chunk_text for c in disabled])
        summaries=[s for c in with_summary for s in c.chunk_metadata.get("table_summaries",[])]
        self.assertEqual(len(summaries),1)
        summary=summaries[0]
        self.assertEqual(summary["projected_rows"],29)
        self.assertEqual(summary["status"],"EXTRACTIVE_SAMPLES_ONLY")
        for sample in summary["samples"]:
            self.assertEqual(sample["cells"],doc.pages[sample["page"]-1].elements[1].source_table["source_cells"][sample["row_index"]])
        self.assertIn("ROW-4-6",summary["text"])
        self.assertFalse(any("table_summaries" in c.chunk_metadata or "table_structure_summary" in c.chunk_metadata for c in disabled))
        self.assertEqual(json.dumps([page.elements[1].source_table for page in doc.pages],sort_keys=True),original)

    def test_small_tables_remain_isolated_and_preserve_source_identity(self):
        from configurable_chunking import chunk_with_profile
        import tiktoken
        tables=[]
        for i in range(8):
            rows=[["Endpoint","Result"],[f"Result-{i}","Observed"]]
            tables.append(PageElement(
                ElementType.TABLE,BBox(60,80+i*70,520,120+i*70),
                text=f"| Endpoint | Result |\n| --- | --- |\n| Result-{i} | Observed |",
                source_table={"max_columns":2,"source_cells":rows},
                reading_order=i,
            ))
        page=PageContent(page_number=1,width=612,height=792,
                         raw_text="Reported safety outcomes.",
                         elements=tables,has_tables=True)
        doc=DocumentStructure(
            file_path="safety.pdf",file_name="safety.pdf",doc_id="f"*64,
            page_count=1,pages=[page],
            toc=[TocEntry(1,"4. Safety results",1)],has_toc=True,
        )
        base=config(max_tokens=180,min_tokens=100,overlap_tokens=0,
                    small_section_policy="keep")
        baseline=chunk_with_profile(doc,base)
        packed=chunk_with_profile(doc,{
            **base,"small_section_policy":"merge_forward",
            "small_chunk_max_pages":1,"small_chunk_max_tables":3,
        })
        self.assertEqual(len(packed),len(baseline))
        tokenizer=tiktoken.get_encoding("cl100k_base")
        for c in packed:
            self.assertLessEqual(len(tokenizer.encode(c.chunk_text)),180)
        all_text="\n".join(c.chunk_text for c in packed)
        for i in range(8):
            self.assertEqual(all_text.count(f"Result-{i}"),1)
        baseline_ids={
            c.chunk_metadata["table_id"] for c in baseline
            if "table_id" in c.chunk_metadata
        }
        packed_ids=set()
        for chunk in packed:
            metadata=chunk.chunk_metadata
            packed_ids.update(metadata.get("table_ids",[
                metadata["table_id"]] if metadata.get("table_id") else []))
            self.assertIn("table_id",metadata)
            self.assertLessEqual(len(metadata.get("table_ids",[])),1)
            self.assertEqual(chunk.content_types,["table"])
            self.assertEqual(chunk.page_start,1)
            self.assertEqual(chunk.page_end,1)
        self.assertEqual(packed_ids,baseline_ids)
        self.assertEqual(len(baseline_ids),8)
        self.assertTrue(all(
            tab.source_table["source_cells"][1][0]==f"Result-{index}"
            for index,tab in enumerate(tables)
        ))

    def test_packing_never_crosses_different_section_or_unknown_page(self):
        from configurable_chunking import chunk_with_profile
        pages=[]
        for pg,heading in ((1,"Safety"),(2,"Efficacy")):
            pages.append(PageContent(
                page_number=pg,width=612,height=792,
                raw_text=f"Data_{pg} for section {heading}",
                elements=[PageElement(ElementType.TEXT,BBox(50,100,550,160),
                                      text=f"Data_{pg} for section {heading}")],
            ))
            pages[-1].source_section_title=heading
        doc=DocumentStructure(
            file_path="s.pdf",file_name="s.pdf",doc_id="9"*64,
            page_count=2,pages=pages,
        )
        packed=chunk_with_profile(doc,config(
            max_tokens=180,min_tokens=120,overlap_tokens=0,
            small_section_policy="merge_forward",
            small_chunk_max_pages=2,table_row_mode="legacy",
            table_continuation="none",
        ))
        self.assertEqual(len(packed),2)
        self.assertEqual({c.page_start for c in packed},{1,2})
        self.assertEqual(len({c.chunk_metadata["section_id"] for c in packed}),2)
        self.assertFalse(any("Data_1" in c.chunk_text and "Data_2" in c.chunk_text
                             for c in packed))

    def test_packed_materialized_neighbors_and_source_lineage(self):
        from processing_profile import load_profile
        from reuse_materialize import prepare_document, quality_summary
        document=document_with_continued_table()
        p=load_profile("profiles/regulatory_page_stage_example.yml")
        p["chunking"].update(config(max_tokens=180,min_tokens=120,
                                    small_section_policy="merge_forward",
                                    small_chunk_max_pages=2,
                                    small_chunk_max_tables=3))
        rows=prepare_document(document,p)
        summary=quality_summary(rows,p["chunking"])
        self.assertEqual(summary["structural_errors"],0)
        self.assertEqual(summary["chunks_above_budget"],0)
        self.assertGreaterEqual(summary["logical_tables"],1)
        for i,row in enumerate(rows):
            meta=json.loads(row[13])
            self.assertEqual(meta["previous_chunk_id"],
                             rows[i-1][0] if i else None)
            self.assertEqual(meta["next_chunk_id"],
                             rows[i+1][0] if i+1<len(rows) else None)

    def test_four_page_table_is_one_logical_table_and_row_chunks(self):
        from configurable_chunking import chunk_with_profile
        import tiktoken
        document=document_with_continued_table()
        chunks=chunk_with_profile(document,config(max_tokens=94))
        table_chunks=[c for c in chunks if "table_id" in c.chunk_metadata]
        self.assertGreaterEqual(len(table_chunks),4)
        self.assertEqual(len({c.chunk_metadata["table_id"] for c in table_chunks}),1)
        encoder=tiktoken.get_encoding("cl100k_base")
        for chunk in chunks:
            self.assertLessEqual(len(encoder.encode(chunk.chunk_text)),94)
        ids="\n".join(chunk.chunk_text for chunk in table_chunks)
        for pg in range(1,5):
            for n in range(7):
                self.assertIn(f"ROW-{pg}-{n}",ids)
        self.assertTrue(all(
            c.chunk_metadata["table_continuation_verified"] for c in table_chunks
        ))
        self.assertTrue(all(
            c.chunk_metadata["table_fragment_count"]==4 for c in table_chunks
        ))
        self.assertTrue(all(
            c.chunk_metadata["table_source_pages"]==[1,2,3,4] for c in table_chunks
        ))
        self.assertTrue(all(
            c.chunk_metadata["table_summary_status"]=="STRUCTURAL_ONLY"
            for c in table_chunks
        ))
        self.assertTrue(all("Subject ID" in c.chunk_text for c in table_chunks))
        # No source page table is mutated by reconstruction.
        for page in document.pages:
            source=page.elements[1].source_table["source_cells"]
            self.assertEqual(source[0],["Subject ID","Adverse Events"])
            self.assertEqual(len(source),8)

    def test_table_text_and_boundaries_independent_of_document_identity(self):
        import hashlib
        import tiktoken
        from configurable_chunking import chunk_with_profile
        encoder=tiktoken.get_encoding("cl100k_base")
        # Use different path-derived IDs with different hash token lengths.
        identities=[hashlib.sha256(("intake/"+str(i)+"/test.pdf").encode()).hexdigest()
                    for i in range(8)]
        expected=None
        all_table_ids=set()
        for i,identity in enumerate(identities):
            doc=document_with_continued_table()
            doc.doc_id=identity
            doc.file_path=f"/intake/{i}/test.pdf"
            chunks=chunk_with_profile(doc,config(max_tokens=94))
            observed=[(x.chunk_text,x.page_start,x.page_end,x.section_title)
                      for x in chunks]
            if expected is None:
                expected=observed
            self.assertEqual(observed,expected)
            ids={x.chunk_metadata["table_id"] for x in chunks
                 if "table_id" in x.chunk_metadata}
            self.assertEqual(len(ids),1)
            self.assertTrue(ids.isdisjoint(all_table_ids))
            all_table_ids.update(ids)
            for chunk in chunks:
                self.assertLessEqual(len(encoder.encode(chunk.chunk_text)),94)
                for table_id in ids:
                    self.assertNotIn(table_id[:16],chunk.chunk_text)
        self.assertEqual(len(all_table_ids),len(identities))

    def test_mismatch_or_gap_never_merges_unrelated_tables(self):
        from configurable_chunking import chunk_with_profile
        for doc in [
            document_with_continued_table(header_change=True),
            document_with_continued_table(gap=True),
        ]:
            chunks=chunk_with_profile(doc,config(max_tokens=94))
            ids={c.chunk_metadata["table_id"] for c in chunks
                 if "table_id" in c.chunk_metadata}
            self.assertGreater(len(ids),1)

    def test_streamed_four_page_table_projection_has_source_row_citations(self):
        from table_continuity import link_tables, iter_logical_table_rows
        document=document_with_continued_table()
        groups=link_tables(document,config())
        self.assertEqual(len(groups),1)
        source=list(groups.values())[0]
        original=[list(el.source_table["source_cells"]) for el in source]
        rows=list(iter_logical_table_rows(source))
        self.assertEqual(len(rows),29)  # Four source grids x 8 rows, 3 repeated headers.
        self.assertEqual([page for page,idx,row in rows if idx==0],[1])
        self.assertEqual(rows[0][2],["Subject ID","Adverse Events"])
        self.assertEqual(rows[-1][0],4)
        self.assertEqual(rows[-1][2][0],"ROW-4-6")
        for el,original_rows in zip(source,original):
            self.assertEqual(el.source_table["source_cells"],original_rows)
        with self.assertRaisesRegex(ValueError,"fragment count"):
            list(iter_logical_table_rows(source[:2]))

    def test_semantic_implementation_version_rotates_profile_identity(self):
        import hashlib
        import json
        from processing_profile import load_profile
        v2=load_profile("profiles/regulatory_semantic_v2_example.yml")
        same=load_profile("profiles/regulatory_semantic_v2_example.yml")
        self.assertEqual(v2["_fingerprint"],same["_fingerprint"])
        legacy_source=dict(v2)
        legacy_source.pop("_fingerprint")
        old_hash=hashlib.sha256(json.dumps(
            legacy_source,sort_keys=True,separators=(",",":"),
            ensure_ascii=False,
        ).encode("utf-8")).hexdigest()
        self.assertNotEqual(v2["_fingerprint"],old_hash)
        old=load_profile("profiles/regulatory_page_stage_example.yml")
        old_source=dict(old)
        old_source.pop("_fingerprint")
        self.assertEqual(old["_fingerprint"],hashlib.sha256(json.dumps(
            old_source,sort_keys=True,separators=(",",":"),
            ensure_ascii=False,
        ).encode("utf-8")).hexdigest())

    def test_persisted_profile_versioned_chunk_ids_resolve_neighbors(self):
        from processing_profile import load_profile
        from reuse_materialize import prepare_document,quality_summary
        p=load_profile("profiles/regulatory_page_stage_example.yml")
        p["chunking"].update(config(max_tokens=94))
        rows=prepare_document(document_with_continued_table(),p)
        self.assertGreater(len(rows),4)
        for i,row in enumerate(rows):
            metadata=json.loads(row[13])
            self.assertEqual(
                metadata["previous_chunk_id"],
                rows[i-1][0] if i else None,
            )
            self.assertEqual(
                metadata["next_chunk_id"],
                rows[i+1][0] if i+1<len(rows) else None,
            )
        report=quality_summary(rows,p["chunking"])
        self.assertEqual(report["structural_errors"],0)

    def test_no_header_separator_prevents_cross_page_false_positive(self):
        from configurable_chunking import chunk_with_profile
        doc=document_with_continued_table()
        for page in doc.pages:
            table=page.elements[1]
            table.text=table.text.replace("|------------|----------------|", "")
        chunks=chunk_with_profile(doc,config(max_tokens=94))
        tables={
            c.chunk_metadata["table_id"]
            for c in chunks if c.chunk_metadata.get("table_id")
        }
        self.assertEqual(len(tables),4)

    def test_sentence_boundaries_and_neighbor_links(self):
        from configurable_chunking import chunk_with_profile
        long_text=" ".join(
            f"Sentence {i:03d} describes the original clinical assessment clearly."
            for i in range(45)
        )
        document=DocumentStructure(
            file_path="notes.pdf",file_name="notes.pdf",doc_id="b"*64,
            page_count=2,
            toc=[TocEntry(1,"2. Clinical Assessment",1)],
            pages=[
                PageContent(page_number=1,width=612,height=792,
                            elements=[PageElement(ElementType.TEXT,BBox(1,1,500,400),
                                                  text=long_text)]),
                PageContent(page_number=2,width=612,height=792,
                            elements=[PageElement(ElementType.TEXT,BBox(1,1,500,400),
                                                  text="Final patient assessment follows on this page.")]),
            ],
        )
        chunks=chunk_with_profile(
            document,config(max_tokens=65,table_row_mode="legacy",table_continuation="none")
        )
        self.assertGreater(len(chunks),3)
        self.assertEqual(len({c.chunk_metadata["section_id"] for c in chunks}),1)
        for idx,c in enumerate(chunks):
            self.assertEqual(
                c.chunk_metadata["previous_chunk_id"],
                chunks[idx-1].chunk_id if idx else None,
            )
            self.assertEqual(
                c.chunk_metadata["next_chunk_id"],
                chunks[idx+1].chunk_id if idx+1<len(chunks) else None,
            )
            self.assertLessEqual(len(__import__("tiktoken").get_encoding(
                "cl100k_base").encode(c.chunk_text)),65)
        complete="\n".join(c.chunk_text for c in chunks)
        for i in range(45):
            self.assertIn(f"Sentence {i:03d} describes",complete)

    def test_adjacent_page_paragraph_join_is_opt_in_and_provenanced(self):
        from configurable_chunking import chunk_with_profile
        first="This report described a clinically meaningful"
        second="outcome after the follow-up period."
        doc=DocumentStructure(
            file_path="x",file_name="x",doc_id="d"*64,page_count=2,
            toc=[TocEntry(1,"Study Results",1)],
            pages=[
                PageContent(page_number=1,width=612,height=792,
                    elements=[PageElement(ElementType.TEXT,BBox(10,10,400,750),
                                          text=first)]),
                PageContent(page_number=2,width=612,height=792,
                    elements=[PageElement(ElementType.TEXT,BBox(10,50,400,700),
                                          text=second)]),
            ],
        )
        joined=chunk_with_profile(doc,config(
            max_tokens=120,merge_cross_page_paragraphs=True,
            table_row_mode="legacy",table_continuation="none",
        ))
        self.assertTrue(any(
            "meaningful outcome" in c.chunk_text and
            c.chunk_metadata["cross_page_paragraph_joined"]
            for c in joined
        ))
        self.assertEqual(joined[0].page_start,1)
        self.assertEqual(joined[0].page_end,2)
        separate=chunk_with_profile(doc,config(
            max_tokens=120,merge_cross_page_paragraphs=False,
            table_row_mode="legacy",table_continuation="none",
        ))
        self.assertFalse(any(c.chunk_metadata["cross_page_paragraph_joined"]
                             for c in separate))
        self.assertEqual(doc.pages[0].elements[0].text,first)
        self.assertEqual(doc.pages[1].elements[0].text,second)

    def test_cross_page_paragraph_not_joined_without_page_edge_evidence(self):
        from configurable_chunking import chunk_with_profile
        doc=DocumentStructure(
            file_path="x",file_name="x",doc_id="e"*64,page_count=2,
            pages=[
                PageContent(page_number=1,width=612,height=792,
                    elements=[PageElement(ElementType.TEXT,BBox(50,70,500,250),
                                          text="A study described a statistically meaningful")]),
                PageContent(page_number=2,width=612,height=792,
                    elements=[PageElement(ElementType.TEXT,BBox(50,200,500,350),
                                          text="outcome after further observation.")]),
            ],
        )
        chunks=chunk_with_profile(doc,config(
            max_tokens=120,merge_cross_page_paragraphs=True,
            page_join_edge_fraction=0.20,
            table_row_mode="legacy",table_continuation="none",
        ))
        self.assertFalse(any(
            c.chunk_metadata["cross_page_paragraph_joined"] for c in chunks
        ))
        self.assertFalse(any(
            "meaningful outcome" in c.chunk_text for c in chunks
        ))

    def test_long_indivisible_unicode_uses_lossless_character_fallback(self):
        from configurable_chunking import chunk_with_profile
        original="語"*800
        doc=DocumentStructure(
            file_path="x",file_name="x",doc_id="c"*64,page_count=1,
            pages=[PageContent(page_number=1,width=100,height=100,
                elements=[PageElement(ElementType.TEXT,BBox(0,0,90,90),text=original)])],
        )
        chunks=chunk_with_profile(doc,config(
            max_tokens=45,overlap_tokens=0,preserve_headers=False,
            table_row_mode="legacy",table_continuation="none",
        ))
        self.assertEqual("".join(c.chunk_text for c in chunks),original)
        self.assertTrue(any(
            "oversized_paragraph_word_fallback" in
            c.chunk_metadata.get("exceptional_splits",[]) for c in chunks
        ))

    def test_profile_validation_and_existing_metadata_survive(self):
        from processing_profile import load_profile, validate_profile
        from configurable_chunking import chunk_with_profile
        from metadata_extractor import attach_metadata
        profile=load_profile("profiles/regulatory_page_stage_example.yml")
        profile["chunking"].update(config())
        validate_profile(profile)
        document=document_with_continued_table()
        chunks=chunk_with_profile(document,profile["chunking"])
        attach_metadata(document,chunks,{"document":{},"chunk":{},
                                         "inherit_document_fields":True})
        self.assertTrue(any("table_id" in c.chunk_metadata for c in chunks))
        self.assertTrue(all("section_id" in c.chunk_metadata for c in chunks))
        profile["chunking"]["boundary_mode"]="v1"
        with self.assertRaisesRegex(ValueError,"semantic-v2"):
            validate_profile(profile)


if __name__=="__main__":
    unittest.main()
