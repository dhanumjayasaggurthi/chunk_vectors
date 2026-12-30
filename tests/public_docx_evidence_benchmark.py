"""Official public DOCX acceptance; no original persisted after temporary test."""
import json
import sys
import tempfile
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
import hashlib
import requests

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from docx_evidence import capture,verify,read_evidence,iter_logical_blocks,W,STORY

def original_grid_signatures(xml):
    """Independent direct OOXML inventory of table/row/cell ownership.

    Compare source tokens, physical order, spans and vertical merge
    instructions. Do not use retained-manifest locators or grid code.
    """
    ns=lambda name:f"{{{W}}}{name}"
    result=[]
    def val(node,path,default):
        prop=node.find(path)
        return default if prop is None else prop.get(ns("val"))
    def walk(node,table=None,row=None,cell=None):
        if node.tag==ns("tbl"):
            table={"declared_columns":len(node.findall(f"{ns('tblGrid')}/{ns('gridCol')}")) or None,
                   "rows":[]}
            result.append(table)
            row=cell=None
        elif node.tag==ns("tr"):
            row={"grid_before":int(val(node,f"{ns('trPr')}/{ns('gridBefore')}","0")),
                 "grid_after":int(val(node,f"{ns('trPr')}/{ns('gridAfter')}","0")),
                 "cells":[]}
            table["rows"].append(row)
            cell=None
        elif node.tag==ns("tc"):
            merge=val(node,f"{ns('tcPr')}/{ns('vMerge')}","ABSENT")
            cell={"column_span":int(val(node,f"{ns('tcPr')}/{ns('gridSpan')}","1")),
                  "vertical_merge":merge if merge is not None else "continue",
                  "tokens":[]}
            row["cells"].append(cell)
        elif node.tag==ns("t") and cell is not None:
            cell["tokens"].append(node.text or "")
        for child in node:
            walk(child,table,row,cell)
    walk(xml)
    return result


def check(item,cfg,download):
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        source=root/"public.docx"
        with requests.get(item["url"],stream=True,timeout=(download["connect_timeout"],download["read_timeout"])) as response:
            response.raise_for_status()
            size=0
            with source.open("wb") as out:
                for data in response.iter_content(65536):
                    size+=len(data)
                    if size>download["max_download_bytes"]:
                        raise ValueError("Public fixture exceeds download budget")
                    out.write(data)
        with source.open("rb") as original:
            source_sha256=hashlib.file_digest(original,"sha256").hexdigest()
        expected={}
        asset_sha={}
        expected_text={}
        expected_grids={}
        with zipfile.ZipFile(source) as z:
            for part in z.namelist():
                if STORY.fullmatch(part):
                    xml=ET.fromstring(z.read(part))
                    expected_text[part]=[node.text or "" for node in xml.iter(f"{{{W}}}t")]
                    expected_grids[part]=original_grid_signatures(xml)
                    for tag in ("p","tbl","tr","tc","t","gridSpan","vMerge"):
                        key="w:"+tag
                        expected[key]=expected.get(key,0)+sum(1 for _ in xml.iter(f"{{{W}}}{tag}"))
                elif part.startswith("word/media/") and not part.endswith("/"):
                    asset_sha[part]=hashlib.sha256(z.read(part)).hexdigest()
        kw=dict(policy_id="public-benchmark",authorized_derivatives=True,config=cfg)
        out=root/"retained"
        cold=capture(source,out,**kw)
        cid=cold["capture_id"]
        assert expected["w:p"]>0 and expected["w:tbl"]>0, expected
        for k,count in expected.items():
            assert cold["counts"].get(k,0)==count,(k,count,cold["counts"].get(k))
        assert capture(source,out,**kw)["skipped_verified"]
        source.unlink()
        post=verify(out,cid,config=cfg)
        data=read_evidence(out,cid,config=cfg)
        # Compare every source text token, in original within-story order,
        # not just aggregate counts or a substring match. A nested paragraph
        # can be emitted separately, so reconcile via stable token paths.
        observed={}
        block_counts={}
        block_ids=set()
        logical_blocks={}
        for block in iter_logical_blocks(out,cid,config=cfg):
            assert block["block_id"] not in block_ids
            block_ids.add(block["block_id"])
            logical_blocks[block["block_id"]]=block
            assert "page_start" not in block and "page_end" not in block
            kind=block["kind"]
            block_counts[kind]=block_counts.get(kind,0)+1
            for segment in block["segments"]:
                if segment["tag"]=="w:t":
                    loc=segment["locator"]
                    observed.setdefault(loc["part"],[]).append((loc["token_path"],segment["text"]))
        for part,text in expected_text.items():
            actual=[value for _,value in sorted(observed.get(part,[]))]
            assert actual==text, f"Logical text token mismatch in {part}"
        for kind,tag in (("paragraph","w:p"),("table","w:tbl"),("row","w:tr"),("cell","w:tc")):
            assert block_counts.get(kind,0)==expected.get(tag,0)
        from docx_evidence import table_grids_from_blocks
        grids=list(table_grids_from_blocks(logical_blocks.values(),max_slots=cfg["max_xml_nodes"]))
        observed_grids={}
        for grid in grids:
            assert "page_start" not in grid
            signature={"declared_columns":grid["declared_columns"],"rows":[]}
            for row in grid["rows"]:
                cells=[]
                for cell in row["cells"]:
                    segments=[s for p in cell["paragraphs"] for s in p["segments"] if s["tag"]=="w:t"]
                    tokens=[s["text"] for s in sorted(segments,key=lambda s:s["locator"]["token_path"])]
                    cells.append({"column_span":cell["column_span"],
                        "vertical_merge":cell["vertical_merge"],"tokens":tokens})
                signature["rows"].append({"grid_before":row["grid_before"],
                                          "grid_after":row["grid_after"],"cells":cells})
            observed_grids.setdefault(grid["locator"]["part"],[]).append(signature)
        for part,expected_grid in expected_grids.items():
            assert observed_grids.get(part,[])==expected_grid, f"OOXML table cell/span/text mismatch: {part}"
        assert len(grids)==expected["w:tbl"]
        grid_review=[{"table_id":g["table_id"],"issues":g["issues"]} for g in grids if g["issues"]]
        from reuse_materialize import prepare_docx_document
        profile=download["materialization_profile"]
        rows,prepared=prepare_docx_document(out,cid,profile,config=cfg,
                                            doc_id="docx:"+item["name"],file_name=item["name"]+".docx")
        expected_chars=sum(len("".join(s["text"] for s in b["segments"]))
                           for b in logical_blocks.values() if b["kind"] in ("paragraph","unscoped_text")
                           and not b["review_context"] and "".join(s["text"] for s in b["segments"]).strip())
        seen={}
        for row in rows:
            assert row[8:10]==(None,None)
            meta=json.loads(row[13])
            parts=[]
            for span in meta["logical_spans"]:
                block=logical_blocks[span["block_id"]]
                assert not block["review_context"]
                value="".join(s["text"] for s in block["segments"])
                start,end=span["char_start"],span["char_end"]
                assert 0<=start<end<=len(value)
                piece=value[start:end]
                assert hashlib.sha256(piece.encode()).hexdigest()==span["text_sha256"]
                parts.append(piece)
                seen.setdefault(span["block_id"],[]).append((start,end))
            assert "\n".join(parts)==row[6]
        for ranges in seen.values():
            ordered=sorted(ranges)
            assert all(a[1]<=b[0] for a,b in zip(ordered,ordered[1:]))
        assert sum(end-start for ranges in seen.values() for start,end in ranges)==prepared["indexed_source_characters"]
        assert prepared["indexed_source_characters"]+prepared["withheld_split_whitespace_characters"]==expected_chars
        assert prepared["quality"]["structural_errors"]==0
        for asset in data["assets"]:
            assert asset_sha[asset["part"]]==asset["sha256"]
        assert not list(out.rglob("*.docx"))
        assert not list(out.rglob("*.xml"))
        return {"source":item["name"],"source_bytes":size,"source_sha256":source_sha256,"counts":expected,
                "prepared_logical_chunks":len(rows),"logical_chunk_token_max":prepared["quality"]["token_max"],
                "table_grid_source_parity":True,"explicit_table_grids":len(grids)-len(grid_review),
                "table_grids_requiring_review":grid_review,
                "indexed_source_characters":prepared["indexed_source_characters"],"withheld_review_blocks":prepared["withheld_review_blocks"],
                "logical_block_counts":block_counts,"exact_native_text_tokens":sum(map(len,expected_text.values())),
                "asset_parts":post["asset_parts"],"unique_assets":post["unique_assets"],
                "source_media_parts":len(asset_sha),"chart_parts":post["chart_parts"],
                "story_parts":post["story_parts"],"unresolved_count":len(post["unresolved"]),
                "unrecognized_or_wrapper_tag_count":len(data["unrecognized_or_wrapper_tags"]),
                "capture_seconds":cold["elapsed_seconds"],"verified_after_source_removal":True}

def main():
    config=json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    cfg=json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
    reports=[]
    for item in config["sources"]:
        try:
            report=check(item,cfg,config)
            report["status"]="PASS_SOURCE_LOGICAL_EVIDENCE"
        except requests.RequestException as exc:
            report={"source":item["name"],"status":"FAILED_ACQUISITION",
                    "error":type(exc).__name__+": "+str(exc)}
        except Exception as exc:
            report={"source":item["name"],"status":"FAILED_VALIDATION",
                    "error":type(exc).__name__+": "+str(exc)}
        print(json.dumps(report),flush=True)
        reports.append(report)
    Path(sys.argv[3]).write_text(json.dumps(reports,indent=2),encoding="utf-8")
    return 1 if any(not r["status"].startswith("PASS_") for r in reports) else 0

if __name__=="__main__":
    raise SystemExit(main())
