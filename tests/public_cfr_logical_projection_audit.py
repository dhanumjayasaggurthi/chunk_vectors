"""Read-only end-to-end qualification of the pinned CFR Table 1, pages 415–426.

Independent oracle: PyMuPDF original drawn rules and raw character geometry,
not pdfplumber cells or extractor-assigned boxes. Prior manually transcribed
416–419 row, span and selected cell checks remain a separate cross-check.
Only this table and source are qualified; no database writes or provider calls.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

SHA="617775273dda0dfd951a920d3b073a0b11517ffeab23990f0831711d747ab7f4"
PAGES=list(range(415,427))
CAPTION=("TABLE 1—CLASS II EXEMPT ALLERGENS UNDER § 866.5750—"
         "RADIOALLERGOSORBENT (RAST) IMMUNOLOGICAL TEST SYSTEMS")
# Region-specific visual specification for this pinned layout. The independent
# PDF interpreter supplies actual row boundaries, characters and rule positions.
X=(132,184.54,333.84,480)
ROW_COUNTS=(4,68,69,65,67,65,64,71,70,66,65,18)
GLYPH_COUNTS=(282,7652,7982,7427,7768,7353,7497,8205,8316,7566,6675,1806)


def require(condition,message):
    if not condition:
        raise ValueError(message)


def compact(text):
    return "".join(c for c in (text or "") if not c.isspace())


def drawn_cell_oracle(page):
    """Assign glyphs using raw drawing coordinates, retaining per-cell order."""
    lines=[d["rect"] for d in page.get_drawings() if d["type"]=="s"
           and len(d["items"])==1 and d["items"][0][0]=="l"]
    horizontal=sorted(r.y0 for r in lines if abs(r.y0-r.y1)<.05
                      and abs(r.x0-X[0])<.05 and abs(r.x1-X[-1])<.05)
    vertical=[sorted((r.y0,r.y1) for r in lines
                     if abs(r.x0-x)<.05 and abs(r.x1-x)<.05 and r.height>2)
              for x in X[1:-1]]
    require(horizontal and vertical[0] and vertical[0]==vertical[1],
            "Pinned source drawing geometry differs")
    def align(y):
        nearest=min(horizontal,key=lambda h:abs(h-y))
        return nearest if abs(nearest-y)<.2 else y

    bands=[]
    for low,high in vertical[0]:
        low,high=align(low),align(high)
        if bands:
            previous=bands[-1][1]
            require(low>=previous-.2,"Overlapping source rule bands")
            if low-previous>.2:
                require(previous in horizontal and low in horizontal,
                        "Unruled source gap")
                bands.append((previous,low,1))
        bands.append((low,high,3))
    require(bands[0][0] in horizontal,"Source header rule missing")
    rows=[[""]*width for _,_,width in bands]
    for block in page.get_text("rawdict")["blocks"]:
        if block["type"]!=0:
            continue
        for line in block["lines"]:
            for span in line["spans"]:
                for char in span["chars"]:
                    if char["c"].isspace():
                        continue
                    x0,y0,x1,y1=char["bbox"]
                    x,y=(x0+x1)/2,(y0+y1)/2
                    if not (X[0]<=x<X[-1] and bands[0][0]<=y<bands[-1][1]):
                        continue
                    owners=[i for i,(low,high,_) in enumerate(bands) if low<=y<high]
                    require(len(owners)==1,"Source character does not have one row owner")
                    i=owners[0]
                    j=next(j for j in range(3) if X[j]<=x<X[j+1]) if len(rows[i])==3 else 0
                    rows[i][j]+=char["c"]
    return rows,bands


def audit(pdf,profile_path):
    import pymupdf
    import pdfplumber
    from pdf_processor import DocumentStructure
    from processing_profile import load_profile
    from table_extractor import inject_table_text_into_elements
    from public_chunk_preview import source_processor,staged_replay,project_rows
    from public_table_continuation_audit import compare_bands
    from semantic_chunking_v2 import grid_text_duplicate_evidence,layout_elements
    from reuse_materialize import prepare_document

    with pdf.open("rb") as source:
        require(hashlib.file_digest(source,"sha256").hexdigest()==SHA,"Original hash mismatch")
    profile=load_profile(profile_path)
    policy=profile["chunking"]
    require(policy.get("open_sided_projection")=="source_bound_keyed_v1",
            "Explicit keyed source-bound profile required")
    doc=DocumentStructure(str(pdf),pdf.name,"public-cfr-full-table",1171)
    proc=source_processor(pdf,doc.doc_id,pdf.name,profile)
    annotation=json.loads(Path(__file__).with_name("cfr_continuation_annotation.json").read_text())
    selected={a["physical_page"]:a for a in annotation["pages"]}
    pages=[]
    independent={}
    with pymupdf.open(pdf) as source,pdfplumber.open(pdf) as plumber:
        require(source.page_count==len(plumber.pages)==1171,"Original page count mismatch")
        for n in (414,427):
            require(compact(CAPTION) not in compact(source[n-1].get_text()),
                    "Adjacent page unexpectedly contains the same caption")
        for n,expected_rows,expected_glyphs in zip(PAGES,ROW_COUNTS,GLYPH_COUNTS):
            page=source[n-1]
            raw_caption=CAPTION+("—Continued" if n>415 else "")
            require(compact(raw_caption) in compact(page.get_text()),
                    f"Source caption mismatch p{n}")
            oracle,bands=drawn_cell_oracle(page)
            require(len(oracle)==expected_rows and sum(len(v) for row in oracle for v in row)==expected_glyphs,
                    f"Independent source inventory mismatch p{n}")
            independent[n]=(oracle,bands)
            plumber_page=plumber.pages[n-1]
            try:
                native=proc._process_page(source,n-1,plumb_page=plumber_page)
                require(not native.error,f"Native extraction failed p{n}: {native.error}")
                if native.has_tables:
                    inject_table_text_into_elements(native.elements,native.staged_table_results,strict=True)
                pages.append(native)
            finally:
                plumber_page.close()
    doc.pages=pages
    loaded,stage=staged_replay(pages,doc,profile,SHA)
    checks=[]
    expected=[]
    for page in loaded.pages:
        n=page.page_number
        grids=[e for e in page.elements if getattr(e,"source_table",None)]
        require(len(grids)==1 and grids[0].source_table["format"]=="open_sided_ruled_cells_v1",
                f"One keyed grid required p{n}")
        grid=grids[0].source_table
        cells=grid["source_cells"]
        boxes=grid["cell_bboxes"]
        oracle,bands=independent[n]
        require(len(cells)==len(oracle)==len(boxes),f"Wrong row count p{n}")
        # Exact ordered nonspace codepoints in every source cell. Geometry is
        # compared to independent rule locations, allowing parser precision.
        glyph_count=0
        for i,(row,geometry,(low,high,width),original) in enumerate(zip(cells,boxes,bands,oracle)):
            x=(X[0],X[-1]) if width==1 else X
            require(len(row)==len(geometry)==3,f"Nonrectangular source row p{n}:{i}")
            require(width==3 and all(v is not None for v in row+geometry)
                    or width==1 and row[1:]==[None,None] and geometry[1:]==[None,None],
                    f"Source span/null mismatch p{n}:{i}")
            for j in range(width):
                require(compact(row[j])==original[j],
                        f"Ordered source glyph mismatch p{n}:{i}:{j}")
                require(all(abs(a-b)<.21 for a,b in zip(geometry[j],(x[j],low,x[j+1],high))),
                        f"Source cell boundary mismatch p{n}:{i}:{j}")
                glyph_count+=len(original[j])
        if n in selected:
            actual={"bands":[{"kind":"spanning" if any(v is None for v in row) else "segmented",
                              "cells":[{"text":v} for v in row if v is not None]} for row in cells]}
            visual=compare_bands(actual,selected[n],annotation["header"])
            require(visual["header_matches"] and visual["ordered_row_and_span_tokens_match"]
                    and visual["selected_rows_match"],f"Independent visual annotation mismatch p{n}")
        _,dedup=grid_text_duplicate_evidence(page,layout_elements(page,policy),policy)
        require(len(dedup)==1 and dedup[0]["status"]=="GRID_GLYPH_PARITY",
                f"Native retrieval duplicate suppression unproved p{n}")
        checks.append({"physical_page":n,"rows":len(cells),"ordered_cell_glyphs":glyph_count,
                       "source_grid_sha256":grid["sha256"],"drawn_cell_match":True,
                       "visual_annotation_checked":n in selected,"dedup":dedup[0]})
        expected.extend({"physical_page":n,"source_row_index":i,"cells":row}
                        for i,row in enumerate(cells) if n==PAGES[0] or i>0)
    published,_,quality,_=project_rows(prepare_document(loaded,profile),profile)
    raw=[r for r in published if r["chunk_metadata"].get("table_storage_mode")=="whole_v1"]
    summaries=[r for r in published if r["chunk_metadata"].get("source_kind")=="table_summary"]
    require(len(raw)==len(summaries)==1,"Expected one complete raw table and one summary")
    row=raw[0]
    summary=summaries[0]
    meta=row["chunk_metadata"]
    require(meta["table_source_pages"]==PAGES and meta["table_fragment_count"]==len(PAGES)
            and meta["table_source_rows"]==sum(ROW_COUNTS) and meta["table_logical_rows"]==len(expected)
            and meta["table_keyed_projection"]=="source_bound_keyed_v1"
            and meta["table_physical_rule_binding_verified"] is True
            and meta["table_logical_rows_verified"] is False and meta["source_facts_verified"] is False,
            "Raw source lineage mismatch")
    data=row["chunk_text"].split("[SOURCE TABLE — JSON ROWS]\n",1)[1].splitlines()
    require(json.loads(data[0])=={"projection":"json_rows_v1","column_count":3},
            "Raw projection contract mismatch")
    require([json.loads(r) for r in data[1:]]==expected,
            "Published JSON rows differ from original staged source rows")
    require(expected[-1]["cells"]==["","",""],"Original final blank band lost")
    require(row["embedding_processing_note"]=="RAW_TABLE_NO_EMBEDDING"
            and row["native_text"]==row["chunk_text"] and row["chunk_vector"] is None
            and summary["native_text"] is None and summary["embedding_processing_note"] is None
            and summary["chunk_index"]==row["chunk_index"]+1
            and summary["chunk_metadata"]["source_chunk_id"]==row["chunk_id"]
            and summary["chunk_metadata"]["table_id"]==meta["table_id"],
            "Raw embedding exclusion or adjacent derived summary lineage mismatch")
    # Strict prose source locators must not contain suppressed native grid text.
    suppressed={(r["physical_page"],o) for r in checks for o in r["dedup"]["suppressed_block_orders"]}
    for record in published:
        for unit in record["chunk_metadata"].get("prose_source_units",[]):
            require((unit.get("physical_page"),unit.get("reading_order")) not in suppressed,
                    "Suppressed grid text leaked into prose")
    return {"source_sha256":SHA,"source_pdf_pages":1171,"physical_pages":PAGES,
            "source_to_chunk_gate_met":True,"staged_roundtrip":stage,"pages":checks,
            "total_ordered_cell_glyphs":sum(GLYPH_COUNTS),"source_rows":sum(ROW_COUNTS),
            "projected_rows":len(expected),"repeated_header_rows_omitted_from_projection":len(PAGES)-1,
            "publication_chunks":len(published),"raw_table_chunks":1,"summary_chunks":1,
            "raw_table_utf8_bytes":len(row["chunk_text"].encode()),"raw_embedding_excluded":True,
            "exact_source_row_provenance":True,"independent_drawn_cell_ordered_glyph_parity":True,
            "quality":quality,"live_database_verified":False,"logical_rows_universally_verified":False,
            "scope":"Pinned CFR Table 1 only; per-cell ordered nonspace glyphs, drawn geometry and exact persisted source JSON; not a universal logical-row or whitespace/typography guarantee."}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf",required=True,type=Path)
    parser.add_argument("--profile",required=True)
    parser.add_argument("--output",required=True,type=Path)
    options=parser.parse_args()
    report=audit(options.pdf,options.profile)
    options.output.parent.mkdir(parents=True,exist_ok=True)
    options.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({k:v for k,v in report.items() if k not in ("pages","staged_roundtrip")},indent=2))


if __name__=="__main__":
    main()
