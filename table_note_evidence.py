"""Read-only, source-located evidence for explicitly captioned table notes.

Uses existing native rich runs and grid geometry; no new database fields,
provider calls, implicit pagination or changes to the original grid.
A page scope or a superscript locator is not a verified note-body boundary.
"""
from __future__ import annotations

import json
import math
import re

_FIELDS={"caption_pattern","continued_pattern","notes_start_pattern","marker_pattern",
         "max_following_pages","caption_top_fraction","cell_tolerance_pt","max_evidence_bytes",
         "definition_marker_pattern","marker_separator_pattern","definition_marker_max_size_ratio",
         "definition_min_indent_pt","definition_indent_tolerance_pt","definition_max_gap_pt",
         "footer_top_fraction","footer_number_pattern","max_definitions"}


def settings(value):
    if not isinstance(value,dict) or not _FIELDS<=set(value) or not set(value)-_FIELDS<={"stop_at_verified_section","inline_numeric_note_max_gap_pt"}:
        raise ValueError("Expected complete table note evidence profile")
    for k in ("caption_pattern","continued_pattern","notes_start_pattern","marker_pattern",
              "definition_marker_pattern","marker_separator_pattern","footer_number_pattern"):
        v=value[k]
        if not isinstance(v,str) or not 1<=len(v)<=512:
            raise ValueError("Invalid note evidence "+k)
        p=re.compile(v)
        if p.search(""):
            raise ValueError("Empty matching note evidence pattern")
        if k=="caption_pattern" and not {"table_id","title"}<=p.groupindex.keys():
            raise ValueError("Caption requires table_id and title groups")
    for k,low,high in (("max_following_pages",1,32),("max_evidence_bytes",1024,16_000_000),
                       ("max_definitions",1,512)):
        if type(value[k]) is not int or not low<=value[k]<=high:
            raise ValueError("Invalid note evidence "+k)
    for k,low,high in (("caption_top_fraction",.05,.5),("cell_tolerance_pt",0,2),
                       ("definition_marker_max_size_ratio",.3,.95),("definition_min_indent_pt",1,32),
                       ("definition_indent_tolerance_pt",0,3),("definition_max_gap_pt",0,20),
                       ("footer_top_fraction",.75,.98)):
        if type(value[k]) not in (int,float) or not math.isfinite(value[k]) or not low<=value[k]<=high:
            raise ValueError("Invalid note evidence "+k)
    if "stop_at_verified_section" in value and type(value["stop_at_verified_section"]) is not bool:
        raise ValueError("stop_at_verified_section must be boolean")
    if "inline_numeric_note_max_gap_pt" in value:
        gap=value["inline_numeric_note_max_gap_pt"]
        if type(gap) not in (int,float) or not math.isfinite(gap) or not 0<gap<=10:
            raise ValueError("Invalid inline numeric note gap")
    return dict(value)


def _box(el):
    return [el.bbox.x0,el.bbox.y0,el.bbox.x1,el.bbox.y1]


def _native(page):
    return sorted((el for el in page.elements if getattr(el.element_type,"value","")=="text"),
                  key=lambda el:(el.bbox.y0,el.bbox.x0,el.reading_order))


def _text_identity(value):
    return " ".join(value.split()).casefold()


def _caption(page,cfg,*,before=None):
    """Match one explicit caption within a bounded upper source region."""
    upper=min(page.height*cfg["caption_top_fraction"],before if before is not None else page.height)
    items=[el for el in _native(page) if el.bbox.y1<=upper]
    parts=[]
    spans=[]
    pos=0
    for el in items:
        text=str(el.text or "")
        parts.append(text)
        spans.append((pos,pos+len(text),el))
        pos+=len(text)+1
    text="\n".join(parts)
    if len(text.encode("utf-8"))>32768:
        return None
    matches=list(re.finditer(cfg["caption_pattern"],text))
    if len(matches)!=1:
        return None
    match=matches[0]
    touched=[el for a,b,el in spans if a<match.end() and match.start()<b]
    if not touched:
        return None
    return {"identity":[_text_identity(match["table_id"]),_text_identity(match["title"])],
            "source_caption":match.group(0),"bottom":max(el.bbox.y1 for el in touched),
            "continued":bool(re.search(cfg["continued_pattern"],text[:match.end()])),
            "element_orders":[el.reading_order for el in touched]}


def _record(el):
    # Exact source text and native runs are retained, not a paraphrase.
    return {"reading_order":el.reading_order,"bbox":_box(el),"text":el.text,
            "runs":getattr(el,"runs",None) or []}


def collect_note_scope(pages,fragments,profile,*,verified_section_starts=None):
    """Collect adjacent explicitly captioned note pages without assigning body ranges.

    Stop at any competing grid, changed/ambiguous caption, missing page,
    or configured cap. Keep ALL native blocks below the caption (including
    possible footer text); the body boundary is intentionally unverified.
    """
    cfg=settings(profile)
    fragments=sorted(fragments,key=lambda el:el.table_continuity["fragment_index"])
    if not fragments:
        raise ValueError("Expected source table fragments")
    info=fragments[0].table_continuity
    numbers=info["source_pages"]
    by_page={p.page_number:p for p in pages}
    if len(by_page)!=len(pages) or len(numbers)!=len(fragments):
        raise ValueError("Invalid note scope source page inventory")
    caps=[]
    for n,el in zip(numbers,fragments):
        page=by_page[n]
        cap=_caption(page,cfg,before=el.bbox.y0)
        if cap is None:
            return {"table_id":info["table_id"],"note_pages":[],"status":"CAPTION_UNRESOLVED",
                    "boundary_verified":False,"note_body_ranges_verified":False}
        caps.append(cap)
    identity=caps[0]["identity"]
    if any(cap["identity"]!=identity for cap in caps):
        return {"table_id":info["table_id"],"note_pages":[],"status":"CAPTION_CONFLICT",
                "boundary_verified":False,"note_body_ranges_verified":False}
    scope=[]
    status="PAGE_LIMIT_REACHED"
    for n in range(numbers[-1]+1,numbers[-1]+cfg["max_following_pages"]+1):
        page=by_page.get(n)
        if page is None or page.error or page.is_blank:
            status="MISSING_OR_UNUSABLE_PAGE"
            break
        cap=_caption(page,cfg)
        if cap is None:
            # A corroborated next section can close the scope, but only
            # when its exact source title is the first native body block.
            titles=(verified_section_starts or {}).get(n,())
            first=next((el for el in _native(page) if el.text.strip()),None)
            if (cfg.get("stop_at_verified_section") and scope and first
                    and first.bbox.y1<=page.height*cfg["caption_top_fraction"]
                    and _text_identity(first.text) in {_text_identity(t) for t in titles}):
                status="NEXT_VERIFIED_SECTION"
            else:
                status="NEXT_CAPTION_UNRESOLVED"
            break
        if cap["identity"]!=identity:
            status="NEXT_DIFFERENT_CAPTION"
            break
        if any(getattr(el.element_type,"value","")=="table" for el in page.elements):
            status="COMPETING_TABLE_ON_NOTE_PAGE"
            break
        if not cap["continued"]:
            status="CONTINUATION_MARKER_MISSING"
            break
        blocks=[el for el in _native(page) if el.bbox.y0>=cap["bottom"]]
        if not blocks:
            status="NO_NATIVE_NOTE_BLOCKS"
            break
        if not scope and not re.search(cfg["notes_start_pattern"],str(blocks[0].text or "")):
            status="NOTE_SECTION_START_UNRESOLVED"
            break
        scope.append({"physical_page":n,"page_width":page.width,"page_height":page.height,
                      "caption":cap,"source_blocks":[_record(el) for el in blocks]})
        if len(json.dumps(scope,ensure_ascii=False).encode("utf-8"))>cfg["max_evidence_bytes"]:
            raise ValueError("TABLE_NOTE_EVIDENCE_BYTE_LIMIT")
    return {"table_id":info["table_id"],"caption_identity":identity,
            "note_pages":scope,"status":status,
            "boundary_verified":False,"note_body_ranges_verified":False}


def cell_marker_evidence(page,element,profile):
    """Locate separately encoded superscript runs inside exactly one source cell.

    Use the existing native MuPDF flags; the superscript flag is parser
    evidence, not a guarantee that every printed superscript was detected.
    Unflagged ordinary letters and ambiguous overlaps are not promoted.
    """
    cfg=settings(profile)
    grid=element.source_table
    if grid is None:
        raise ValueError("Expected original table grid")
    marker=re.compile(cfg["marker_pattern"])
    tolerance=cfg["cell_tolerance_pt"]
    cells=[(i,j,b) for i,row in enumerate(grid["cell_bboxes"])
           for j,b in enumerate(row) if b is not None]
    refs=[]
    diagnostics=[]
    tablebox=_box(element)
    for el in _native(page):
        for index,run in enumerate(getattr(el,"runs",None) or []):
            text=str(run["text"]).strip()
            if not marker.fullmatch(text):
                continue
            b=run["bbox"]
            x,y=(b[0]+b[2])/2,(b[1]+b[3])/2
            if not (tablebox[0]<=x<tablebox[2] and tablebox[1]<=y<tablebox[3]):
                continue
            hits=[(i,j) for i,j,c in cells if c[0]<=x<c[2] and c[1]<=y<c[3]
                  and c[0]-tolerance<=b[0] and c[1]-tolerance<=b[1]
                  and b[2]<=c[2]+tolerance and b[3]<=c[3]+tolerance]
            record={"physical_page":page.page_number,"marker":text,
                    "element_order":el.reading_order,"run_index":index,
                    "bbox":list(b),"flags":run["flags"],"font":run["font"],
                    "size_pt":run["size_pt"],"candidate_cells":[list(hit) for hit in hits]}
            diagnostics.append(record)
            if run["flags"]&1 and len(hits)==1:
                i,j=hits[0]
                refs.append({**record,"row":i,"column":j,"grid_sha256":grid["sha256"]})
    result={"references":refs,"marker_run_diagnostics":diagnostics,
            "all_markers_detected":False,"note_body_ranges_verified":False}
    if len(json.dumps(result,ensure_ascii=False).encode("utf-8"))>cfg["max_evidence_bytes"]:
        raise ValueError("TABLE_MARKER_EVIDENCE_BYTE_LIMIT")
    return result



def _body_runs(block):
    return [r for r in block["runs"] if str(r["text"]).strip()]


def _definition_start(block,cfg):
    """A separate small leading label followed by explicitly indented source text."""
    runs=_body_runs(block)
    if len(runs)<2 or not re.fullmatch(cfg["definition_marker_pattern"],runs[0]["text"].strip()):
        return None
    mark,body=runs[:2]
    if body["size_pt"]<=0 or not 0<mark["size_pt"]<=body["size_pt"]*cfg["definition_marker_max_size_ratio"]:
        return None
    if body["bbox"][0]-mark["bbox"][2]<cfg["definition_min_indent_pt"]:
        return None
    if abs(body["bbox"][1]-mark["bbox"][1])>body["size_pt"]:
        return None
    return {"marker":mark["text"].strip(),"marker_run":mark,
            "marker_x":mark["bbox"][0],"body_x":body["bbox"][0]}


def _raw_run_text(block):
    parts=[]
    line=None
    for run in block["runs"]:
        if line is not None and run["line"]!=line:
            parts.append("\n")
        parts.append(run["text"])
        line=run["line"]
    return "".join(parts)


def _inline_definition(block,cfg):
    """Exact single-line small marker immediately followed by body text."""
    runs=_body_runs(block)
    if len(runs)<2 or not re.fullmatch(cfg["definition_marker_pattern"],runs[0]["text"].strip()):
        return None
    mark,body=runs[:2]
    words=block["text"].split(maxsplit=1)
    # Parser line IDs and whitespace-only spans differ by MuPDF version.
    # Require the same physical baseline and a separated source label; never
    # accept a genuine second body line or infer an absent marker. Permit
    # up to one body-font em of whitespace: newer parsers can separate the
    # leading space into its own span, moving the nonempty body span right.
    if (len(words)!=2 or words[0]!=mark["text"].strip()
            or not 0<mark["size_pt"]<=body["size_pt"]*cfg["definition_marker_max_size_ratio"]
            or not -1<=body["bbox"][0]-mark["bbox"][2]<=body["size_pt"]
            or abs(mark["bbox"][1]-body["bbox"][1])>body["size_pt"]*0.5
            or any(abs(r["bbox"][1]-body["bbox"][1])>body["size_pt"]*0.5 for r in runs[1:])
            or not block["text"].rstrip().endswith(".")):
        return None
    return {"marker":mark["text"].strip(),"marker_run":mark,
            "source_block_orders":[block["reading_order"]],"source_text":_raw_run_text(block)}


def inline_numeric_note_scope(page,element,references,cfg,diagnostic=None):
    """Bound a single immediate same-page note to one proven numeric grid.

    Competing elements, ambiguous markers, distant notes or unmatched blocks
    fail closed. Never rewrite the literal cell value using the note.
    """
    gap=cfg.get("inline_numeric_note_max_gap_pt")
    recovery=element.source_table.get("numeric_rule_recovery",{})
    if diagnostic is not None:
        diagnostic.update(reference_runs=len(references),grid_bbox=_box(element))
    if not gap or not recovery.get("source_character_projection_verified") or not references:
        if diagnostic is not None:
            diagnostic["reason"]="NO_VERIFIED_GRID_OR_REFERENCE"
        return None
    tokens={t for r in references for t in re.split(cfg["marker_separator_pattern"],r["marker"])}
    if len(tokens)!=1:
        if diagnostic is not None:
            diagnostic["reason"]="AMBIGUOUS_REFERENCE_TOKENS"
        return None
    box=_box(element)
    below=sorted((el for el in page.elements if el is not element and el.bbox.y0>=box[3]),
                 key=lambda el:(el.bbox.y0,el.bbox.x0,el.reading_order))
    if not below:
        if diagnostic is not None:
            diagnostic["reason"]="NO_FOLLOWING_ELEMENT"
        return None
    note=below[0]
    b=_box(note)
    if diagnostic is not None:
        diagnostic.update(note_bbox=b,note_order=note.reading_order,
            next_top=below[1].bbox.y0 if len(below)>1 else None,
            run_shapes=[{k:r.get(k) for k in ("line","size_pt","bbox","flags")} for r in note.runs or []])
    if (getattr(note.element_type,"value","")!="text"
            or not 0<=b[1]-box[3]<=gap or b[0]<box[0] or b[2]>box[2]
            or (len(below)>1 and below[1].bbox.y0-b[3]<=gap)):
        if diagnostic is not None:
            diagnostic["reason"]="UNBOUNDED_OR_COMPETING_FOLLOWING_ELEMENT"
        return None
    record=_record(note)
    definition=_inline_definition(record,cfg)
    if definition is None or {definition["marker"]}!=tokens:
        if diagnostic is not None:
            diagnostic["reason"]="UNVERIFIED_INLINE_DEFINITION"
        return None
    if diagnostic is not None:
        diagnostic["reason"]="INLINE_SOURCE_SCOPE_VERIFIED"
    return {"status":"INLINE_NUMERIC_RULE_NOTE","note_pages":[
        {"physical_page":page.page_number,"page_width":page.width,"page_height":page.height,
         "source_blocks":[record]}]}



def _footer_signature(page,block,cfg):
    # Only a bottom-region block containing an explicit page-number pattern,
    # whose whole normalized text recurs elsewhere, can be a footer candidate.
    if block["bbox"][1]<page["page_height"]*cfg["footer_top_fraction"]:
        return None
    raw=block["text"]
    pattern=cfg["footer_number_pattern"]
    if len(list(re.finditer(pattern,raw)))!=1:
        return None
    return _text_identity(re.sub(pattern,"<page-number>",raw))


def definition_candidates(scope,profile):
    """Conservative hanging-indent segmentation of captioned note source blocks.

    Full scope remains authoritative. Unknown blocks, conflicting indentation,
    duplicate markers and missing continuation boundaries fail the candidate.
    Do not infer note text, attach prose across pages, or remove source blocks.
    """
    cfg=settings(profile)
    pages=scope.get("note_pages",[])
    result={"status":"REVIEW_REQUIRED","definitions":[],"general_note_blocks":[],
            "footer_candidates":[],"unassigned_blocks":[],"all_source_blocks_accounted":False,
            "note_body_ranges_verified":False}
    if scope.get("status")=="INLINE_NUMERIC_RULE_NOTE" and cfg.get("inline_numeric_note_max_gap_pt"):
        if len(pages)==1 and len(pages[0]["source_blocks"])==1:
            definition=_inline_definition(pages[0]["source_blocks"][0],cfg)
            if definition:
                definition["physical_page"]=pages[0]["physical_page"]
                result.update(status="STRUCTURAL_CANDIDATE",definitions=[definition],
                              all_source_blocks_accounted=True)
                return result
        result["reason"]="INLINE_NOTE_UNRESOLVED"
        return result
    if scope.get("status") not in {"NEXT_DIFFERENT_CAPTION","NEXT_VERIFIED_SECTION"} or not pages:
        result["reason"]="UNRESOLVED_CAPTION_SCOPE"
        return result
    signatures={}
    for page in pages:
        for block in page["source_blocks"]:
            sig=_footer_signature(page,block,cfg)
            if sig:
                signatures.setdefault(sig,set()).add(page["physical_page"])
    # Shared footer signature must occur on more than one distinct page.
    repeated={sig for sig,seen in signatures.items() if len(seen)>=2}
    starts=[]
    for page in pages:
        for block in page["source_blocks"]:
            start=_definition_start(block,cfg)
            if start:
                starts.append(start)
    if not starts or len(starts)>cfg["max_definitions"]:
        result["reason"]="MISSING_OR_EXCESS_DEFINITION_STARTS"
        return result
    marker_x,body_x=starts[0]["marker_x"],starts[0]["body_x"]
    tol=cfg["definition_indent_tolerance_pt"]
    if any(abs(start["marker_x"]-marker_x)>tol or abs(start["body_x"]-body_x)>tol for start in starts):
        result["reason"]="INCONSISTENT_DEFINITION_INDENT"
        return result
    seen=set()
    assigned=set()
    for page_index,page in enumerate(pages):
        n=page["physical_page"]
        current=None
        last_bottom=None
        footer_seen=False
        for block in page["source_blocks"]:
            key=(n,block["reading_order"])
            locator={"physical_page":n,"reading_order":block["reading_order"],"bbox":block["bbox"]}
            start=_definition_start(block,cfg)
            sig=_footer_signature(page,block,cfg)
            if sig in repeated and not start:
                result["footer_candidates"].append(locator)
                footer_seen=True
                assigned.add(key)
                continue
            if footer_seen:
                result["unassigned_blocks"].append(locator)
                continue
            if start:
                if start["marker"] in seen:
                    result["reason"]="DUPLICATE_NOTE_DEFINITION"
                    return result
                seen.add(start["marker"])
                current={"marker":start["marker"],"physical_page":n,"marker_run":start["marker_run"],
                         "source_block_orders":[block["reading_order"]],"source_text":_raw_run_text(block)}
                result["definitions"].append(current)
                assigned.add(key)
                last_bottom=block["bbox"][3]
                continue
            # Only the explicitly labelled initial general note is accepted.
            if (page_index==0 and current is None and not result["general_note_blocks"]
                    and re.search(cfg["notes_start_pattern"],block["text"])):
                result["general_note_blocks"].append(locator)
                assigned.add(key)
                continue
            runs=_body_runs(block)
            if (current is not None and last_bottom is not None and runs
                    and abs(block["bbox"][0]-body_x)<=tol
                    and all(run["bbox"][0]>=body_x-tol for run in runs)
                    and -tol<=block["bbox"][1]-last_bottom<=cfg["definition_max_gap_pt"]):
                current["source_block_orders"].append(block["reading_order"])
                current["source_text"]+="\n"+_raw_run_text(block)
                assigned.add(key)
                last_bottom=block["bbox"][3]
            else:
                result["unassigned_blocks"].append(locator)
    expected={(page["physical_page"],b["reading_order"]) for page in pages for b in page["source_blocks"]}
    result["all_source_blocks_accounted"]=assigned==expected and not result["unassigned_blocks"]
    if result["all_source_blocks_accounted"] and len(result["definitions"])==len(starts):
        result["status"]="STRUCTURAL_CANDIDATE"
    else:
        result["reason"]="UNASSIGNED_OR_AMBIGUOUS_SOURCE_BLOCKS"
    if len(json.dumps(result,ensure_ascii=False).encode("utf-8"))>cfg["max_evidence_bytes"]:
        raise ValueError("TABLE_DEFINITION_EVIDENCE_BYTE_LIMIT")
    return result


def link_marker_candidates(references,definitions,profile):
    """Link exact source marker tokens to unique candidate definitions.

    Never claim full reference recall or independently verified note semantics.
    """
    cfg=settings(profile)
    by_marker={}
    if definitions.get("status")=="STRUCTURAL_CANDIDATE":
        for definition in definitions["definitions"]:
            by_marker.setdefault(definition["marker"],[]).append(definition)
    links=[]
    unresolved=[]
    for reference in references:
        for token in re.split(cfg["marker_separator_pattern"],reference["marker"]):
            found=by_marker.get(token,[])
            if len(found)==1:
                definition=found[0]
                links.append({"reference":reference,"marker":token,
                              "definition_page":definition["physical_page"],
                              "definition_block_orders":definition["source_block_orders"]})
            else:
                unresolved.append({"reference":reference,"marker":token})
    result={"links":links,"unresolved":unresolved,"all_reference_runs_accounted":not unresolved,
            "all_printed_references_detected":False,"note_semantics_verified":False}
    if len(json.dumps(result,ensure_ascii=False).encode("utf-8"))>cfg["max_evidence_bytes"]:
        raise ValueError("TABLE_REFERENCE_LINK_EVIDENCE_BYTE_LIMIT")
    return result

NOTE_BLOCKS_HEADER="[SOURCE TABLE NOTES — JSON BLOCKS]"


def build_note_projection(scope,references,profile):
    """Promote only completely source-owned, unambiguous note associations.

    Source strings remain exact staged text. Structural association is not
    independent rendered-PDF verification or a claim of universal marker recall.
    Return None on insufficient evidence; callers must keep all ordinary prose.
    """
    import hashlib
    cfg=settings(profile)
    definitions=definition_candidates(scope,cfg)
    if (definitions["status"]!="STRUCTURAL_CANDIDATE"
            or not definitions["all_source_blocks_accounted"] or not references):
        return None
    linked=link_marker_candidates(references,definitions,cfg)
    if (linked["unresolved"] or {x["marker"] for x in linked["links"]}
            != {x["marker"] for x in definitions["definitions"]}):
        return None
    blocks={}
    for page in scope["note_pages"]:
        for block in page["source_blocks"]:
            key=(page["physical_page"],block["reading_order"])
            if key in blocks:
                return None
            blocks[key]=block
    claimed=set()
    records=[]
    def compact(value):
        return "".join(value.split())
    def add(marker,keys,definition_text=None):
        values=[]
        if not keys:
            return False
        for key in keys:
            block=blocks.get(key)
            if (block is None or key in claimed or not block["runs"]
                    or not block["text"].strip()
                    or compact(_raw_run_text(block))!=compact(block["text"])):
                return False
            claimed.add(key)
            values.append({"physical_page":key[0],"reading_order":key[1],
                           "text":block["text"],
                           "text_sha256":hashlib.sha256(block["text"].encode("utf-8")).hexdigest()})
        if definition_text is not None and compact(definition_text)!=compact(
                "\n".join(v["text"] for v in values)):
            return False
        records.append({"kind":"table_note","marker":marker,"source_blocks":values})
        return True
    for general in definitions["general_note_blocks"]:
        if not add(None,[(general["physical_page"],general["reading_order"])]):
            return None
    for definition in definitions["definitions"]:
        if not add(definition["marker"],[(definition["physical_page"],n)
                    for n in definition["source_block_orders"]],definition["source_text"]):
            return None
    footers={(x["physical_page"],x["reading_order"]) for x in definitions["footer_candidates"]}
    if claimed & footers or claimed|footers!=set(blocks):
        return None
    metadata={"status":"SOURCE_ASSOCIATION_VERIFIED","source_pages":sorted({p for p,_ in claimed}),
              "definition_count":len(definitions["definitions"]),
              "reference_token_count":len(linked["links"]),"source_block_count":len(claimed),
              "reference_links":linked["links"],"independent_note_semantics_verified":False,
              "full_printed_reference_recall_verified":False}
    if len(json.dumps({"records":records,"metadata":metadata},ensure_ascii=False).encode("utf-8"))>cfg["max_evidence_bytes"]:
        raise ValueError("TABLE_NOTE_PUBLICATION_EVIDENCE_BYTE_LIMIT")
    return {"records":records,"metadata":metadata,"locators":claimed}


def note_publications(struct,groups,profile,*,verified_section_starts=None,diagnostics=None):
    """Find exclusive note owners before projection; conflicts remain prose."""
    from collections import Counter
    cfg=settings(profile)
    pages={p.page_number:p for p in struct.pages}
    if len(pages)!=len(struct.pages):
        raise ValueError("Ambiguous source physical page inventory")
    proposed={}
    for tid,fragments in groups.items():
        info=fragments[0].table_continuity
        numbers=info["source_pages"]
        if (not numbers or any(n not in pages for n in numbers)
                or any(not el.source_table.get("cell_bboxes") for el in fragments)):
            continue
        nearby=[pages[n] for n in numbers]
        for n in range(numbers[-1]+1,numbers[-1]+cfg["max_following_pages"]+1):
            if n in pages:
                nearby.append(pages[n])
        scope=collect_note_scope(nearby,fragments,cfg,verified_section_starts=verified_section_starts)
        captioned=scope.get("status") in {"NEXT_DIFFERENT_CAPTION","NEXT_VERIFIED_SECTION"} and bool(scope["note_pages"])
        inline_enabled=(cfg.get("inline_numeric_note_max_gap_pt") and len(fragments)==len(numbers)==1
                        and fragments[0].source_table.get("numeric_rule_recovery",{}).get("source_character_projection_verified"))
        references=[]
        if captioned or inline_enabled:
            for n,fragment in zip(numbers,fragments):
                references.extend(cell_marker_evidence(pages[n],fragment,cfg)["references"])
        inline_diagnostic=None
        if inline_enabled and not captioned:
            inline_diagnostic={} if diagnostics is not None else None
            inline=inline_numeric_note_scope(pages[numbers[0]],fragments[0],references,cfg,inline_diagnostic)
            if inline is not None:
                scope=inline
        diagnostic={"table_id":tid,"grid_pages":numbers,"scope_status":scope.get("status"),
                    "note_pages":[p["physical_page"] for p in scope["note_pages"]]}
        if inline_diagnostic is not None:
            diagnostic["inline_numeric_evidence"]=inline_diagnostic
        if diagnostics is not None:
            diagnostics.append(diagnostic)
        if scope.get("status") not in {"NEXT_DIFFERENT_CAPTION","NEXT_VERIFIED_SECTION","INLINE_NUMERIC_RULE_NOTE"} or not scope["note_pages"]:
            continue
        if diagnostics is not None:
            defs=definition_candidates(scope,cfg)
            linked=link_marker_candidates(references,defs,cfg)
            diagnostic.update(definition_status=defs["status"],definition_reason=defs.get("reason"),
                detected_definitions=[d["marker"] for d in defs["definitions"]],
                unassigned_blocks=defs["unassigned_blocks"],detected_reference_runs=len(references),
                linked_reference_tokens=len(linked["links"]),unresolved_reference_tokens=len(linked["unresolved"]))
        projection=build_note_projection(scope,references,cfg)
        if diagnostics is not None:
            diagnostic["source_projection_verified"]=projection is not None
        if projection is None:
            continue
        # A reading-order locator must identify exactly one source text element.
        unique=True
        for n in projection["metadata"]["source_pages"]:
            counts=Counter(el.reading_order for el in pages[n].elements)
            if any(counts[o]!=1 for p,o in projection["locators"] if p==n):
                unique=False
                break
        if unique:
            proposed[tid]=projection
    counts=Counter(key for value in proposed.values() for key in value["locators"])
    accepted={tid:value for tid,value in proposed.items()
              if all(counts[key]==1 for key in value["locators"])}
    owners={key for value in accepted.values() for key in value["locators"]}
    return accepted,owners

