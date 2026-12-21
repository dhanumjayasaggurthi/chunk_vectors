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
         "max_following_pages","caption_top_fraction","cell_tolerance_pt","max_evidence_bytes"}


def settings(value):
    if not isinstance(value,dict) or set(value)!=_FIELDS:
        raise ValueError("Expected complete table note evidence profile")
    for k in ("caption_pattern","continued_pattern","notes_start_pattern","marker_pattern"):
        v=value[k]
        if not isinstance(v,str) or not 1<=len(v)<=512:
            raise ValueError("Invalid note evidence "+k)
        p=re.compile(v)
        if p.search(""):
            raise ValueError("Empty matching note evidence pattern")
        if k=="caption_pattern" and not {"table_id","title"}<=p.groupindex.keys():
            raise ValueError("Caption requires table_id and title groups")
    for k,low,high in (("max_following_pages",1,32),("max_evidence_bytes",1024,16_000_000)):
        if type(value[k]) is not int or not low<=value[k]<=high:
            raise ValueError("Invalid note evidence "+k)
    for k,low,high in (("caption_top_fraction",.05,.5),("cell_tolerance_pt",0,2)):
        if type(value[k]) not in (int,float) or not math.isfinite(value[k]) or not low<=value[k]<=high:
            raise ValueError("Invalid note evidence "+k)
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


def collect_note_scope(pages,fragments,profile):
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
        scope.append({"physical_page":n,"caption":cap,"source_blocks":[_record(el) for el in blocks]})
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
