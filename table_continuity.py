"""Conservative cross-page table linkage on already-preserved source cells.

Never modifies source_tables or fabricates missing rows. When a continuation
is ambiguous, it remains separate. Output is lightweight element metadata,
which the existing chunk JSONB metadata column can carry without new tables.
"""
from __future__ import annotations

import hashlib
import re


def _header(element):
    table = getattr(element, "source_table", None) or {}
    cells = table.get("source_cells") or []
    # Only the first physical row can be the repeated header in this
    # continuation contract. Searching later rows can mistake common data
    # for a header and make the projection skip a real first row.
    if not cells or not isinstance(cells[0], list):
        return ()
    values=tuple(re.sub(r"\s+", " ", str(cell or "")).strip().casefold()
                 for cell in cells[0])
    return values if len(values) >= 2 and all(values) else ()


def _candidate(prev_page, prev, page, nxt, *, edge_fraction, x_tolerance):
    prev_data=getattr(prev,"source_table",None)
    next_data=getattr(nxt,"source_table",None)
    if not prev_data or not next_data:
        return False
    if prev_data.get("max_columns") != next_data.get("max_columns"):
        return False
    if prev_data.get("max_columns",0) < 2:
        return False
    # Both page-edge positioning AND a repeated source header are required.
    # Similar widths alone can merge unrelated adjacent regulatory tables.
    if (prev.bbox.y1 < prev_page.height * (1-edge_fraction)
            or nxt.bbox.y0 > page.height * edge_fraction):
        return False
    if (_header(prev) != _header(nxt) or not _header(prev)):
        return False
    # A nonempty first row is not proof of a column header. Require an
    # explicitly rendered source-table Markdown separator on BOTH pages.
    # This avoids joining unrelated tables which happen to share first data
    # values and column geometry.
    sep=re.compile(r"(?m)^\|\s*-{3,}")
    if not sep.search(str(prev.text)) or not sep.search(str(nxt.text)):
        return False
    if (abs(prev.bbox.x0/prev_page.width - nxt.bbox.x0/page.width) > x_tolerance
            or abs(prev.bbox.x1/prev_page.width - nxt.bbox.x1/page.width) > x_tolerance):
        return False
    return True


def _merged_header(element, maximum):
    """Leading merged physical rows only; never discard an ordinary data row."""
    table=element.source_table
    rows=table.get("source_cells") or []
    boxes=table.get("cell_bboxes") or []
    cols=table["max_columns"]
    if len(rows)!=len(boxes):
        return (),()
    header=[]
    for row,geometry in zip(rows,boxes):
        if len(row)!=cols or len(geometry)!=cols:
            return (),()
        if not any(value is None for value in row):
            # A fully bounded body row confirms the physical column positions.
            if not header or not all(box is not None for box in geometry):
                return (),()
            if any((value is None)!=(box is None) for value,box in zip(row,geometry)):
                return (),()
            return tuple(header),tuple((box[0],box[2]) for box in geometry)
        if len(header)>=maximum or any((value is None)!=(box is None)
                                       for value,box in zip(row,geometry)):
            return (),()
        header.append(tuple(None if cell is None else
                            re.sub(r"\s+"," ",str(cell)).strip().casefold()
                            for cell in row))
    return (),()


def _caption_context(page, table, caption, continued, *, keyed_projection=False):
    """Only actual native text above this table, not its own cell values."""
    blocks=[el for el in page.elements
            if getattr(getattr(el,"element_type",None),"value","")=="text"
            and el.bbox.y1<=table.bbox.y0
            and el.bbox.x0<table.bbox.x1 and el.bbox.x1>table.bbox.x0]
    text="\n".join(str(el.text) for el in sorted(blocks,key=lambda e:(e.bbox.y0,e.bbox.x0)))
    if len(text)>32768:
        return "",False
    if keyed_projection:
        # Capture groups distinguish the base caption from continuation suffix;
        # an unrelated "continued" marker elsewhere does not prove linkage.
        matches=list(caption.finditer(text))
        if len(matches)!=1:
            return "",False
        identity=matches[0].group("identity")
        marker=matches[0].group("continued")
        if not identity or (marker and not continued.fullmatch(marker.strip())):
            return "",False
        return " ".join(identity.split()),bool(marker)
    hits={re.sub(r"\s+"," ",m.group(0)).strip().casefold()
          for m in caption.finditer(text)}
    return (next(iter(hits)) if len(hits)==1 else ""),bool(continued.search(text))


def _captioned_header_count(prev_page,prev,page,nxt,*,edge_fraction,x_tolerance,
                            caption,continued,maximum):
    if prev.source_table["max_columns"]!=nxt.source_table["max_columns"]:
        return 0
    if (prev.bbox.y1<prev_page.height*(1-edge_fraction)
            or nxt.bbox.y0>page.height*edge_fraction):
        return 0
    h1,x1=_merged_header(prev,maximum)
    h2,x2=_merged_header(nxt,maximum)
    if not h1 or h1!=h2 or len(h1)<2 or len(x1)!=len(x2):
        return 0
    if any(abs(a/prev_page.width-b/page.width)>x_tolerance
           for left,right in zip(x1,x2) for a,b in zip(left,right)):
        return 0
    c1,_=_caption_context(prev_page,prev,caption,continued)
    c2,marker=_caption_context(page,nxt,caption,continued)
    return len(h1) if c1 and c1==c2 and marker else 0


def _is_keyed(element):
    return (getattr(element,"source_table",None) or {}).get("format")=="open_sided_ruled_cells_v1"


def _keyed_captioned_candidate(prev_page,prev,page,nxt,*,edge_fraction,x_tolerance,caption,continued,keyed_projection=False):
    """Link source-bound keyed fragments, not infer missing or merged body rows.

    A repeated caption plus explicit continuation, exact leading header,
    full normalized header column geometry and matching key-column policy
    are required. Logical row semantics remain unverified independently.
    """
    if not (_is_keyed(prev) and _is_keyed(nxt)):
        return False
    a,b=prev.source_table,nxt.source_table
    if (a["max_columns"]!=b["max_columns"]
            or a["open_sided_grid"]["key_column"]!=b["open_sided_grid"]["key_column"]
            or not _header(prev) or _header(prev)!=_header(nxt)
            or prev.bbox.y1<prev_page.height*(1-edge_fraction)
            or nxt.bbox.y0>page.height*edge_fraction):
        return False
    from open_sided_grid import validate_keyed_binding
    for p,grid in ((prev_page,a),(page,b)):
        evidence=getattr(p,"open_sided_band_evidence",None)
        if not evidence:
            return False
        validate_keyed_binding(grid,evidence["candidate"])
    left,right=a["cell_bboxes"][0],b["cell_bboxes"][0]
    if len(left)!=len(right) or any(box is None for box in left+right):
        return False
    if any(abs(x/prev_page.width-y/page.width)>x_tolerance
           for box1,box2 in zip(left,right) for x,y in zip((box1[0],box1[2]),(box2[0],box2[2]))):
        return False
    c1,_=_caption_context(prev_page,prev,caption,continued,keyed_projection=keyed_projection)
    c2,marker=_caption_context(page,nxt,caption,continued,keyed_projection=keyed_projection)
    return bool(c1 and c1.casefold()==c2.casefold() and marker)


def link_tables(struct, policy):
    mode=policy.get("table_continuation","none")
    if mode not in ("none","conservative","captioned_multirow_v1"):
        raise ValueError("Unsupported cross-page table policy")
    maximum=policy.get("max_table_pages",8)
    edge=policy.get("table_edge_fraction",0.25)
    tolerance=policy.get("table_x_tolerance",0.05)
    if type(maximum) is not int or not 1<=maximum<=64:
        raise ValueError("Invalid max_table_pages")
    if type(edge) not in (float,int) or not 0.05<=edge<=0.45:
        raise ValueError("Invalid table_edge_fraction")
    if type(tolerance) not in (float,int) or not 0.0<=tolerance<=0.2:
        raise ValueError("Invalid table_x_tolerance")
    caption=continued=None
    max_header_rows=0
    if mode=="captioned_multirow_v1":
        if policy.get("table_storage_mode")!="whole_v1":
            raise ValueError("Captioned multirow continuation requires whole_v1")
        caption=re.compile(policy["table_caption_pattern"])
        continued=re.compile(policy["table_continued_pattern"])
        max_header_rows=policy["table_max_header_rows"]
    keyed_projection=policy.get("open_sided_projection")=="source_bound_keyed_v1"
    if keyed_projection and (mode!="captioned_multirow_v1" or not
            {"identity","continued"}.issubset(caption.groupindex)):
        raise ValueError("Invalid source-bound keyed continuation policy")
    skips={}
    pages=sorted(struct.pages,key=lambda p:p.page_number)
    groups=[]
    last_page=None
    last_element=None
    last_group=None
    for page in pages:
        if page.error or page.is_blank:
            last_page=page
            last_element=None
            last_group=None
            continue
        page_tables=[
            el for el in page.elements
            if getattr(getattr(el,"element_type",None),"value","")
               == "table" and getattr(el,"source_table",None)
        ]
        if (keyed_projection and getattr(page,"open_sided_band_evidence",None)
                and not any(_is_keyed(el) for el in page_tables)):
            raise ValueError("OPEN_SIDED_PROJECTION_UNQUALIFIED_BANDS")
        for index,element in enumerate(page_tables):
            if (policy.get("physical_table_body_mode","none")=="lines"
                    and getattr(element,"physical_table_body",None) is not None):
                # A recovered shallow header is not a complete logical grid.
                # Break continuity rather than claiming its body is linked.
                last_group=None
                last_element=None
                continue
            skip=0
            if (mode!="none" and index==0
                    and last_group is not None and last_element is not None
                    and last_page is not None
                    and page.page_number==last_page.page_number+1
                    and len(last_group)<maximum):
                if _is_keyed(last_element) or _is_keyed(element):
                    # Never let a keyed physical grid use heuristic legacy
                    # header detection or link to a different source format.
                    if mode=="captioned_multirow_v1" and _keyed_captioned_candidate(
                            last_page,last_element,page,element,edge_fraction=edge,
                            x_tolerance=tolerance,caption=caption,continued=continued,
                            keyed_projection=keyed_projection):
                        skip=1
                elif _candidate(last_page,last_element,page,element,
                              edge_fraction=edge,x_tolerance=tolerance):
                    skip=1
                elif mode=="captioned_multirow_v1":
                    skip=_captioned_header_count(last_page,last_element,page,element,
                                                edge_fraction=edge,x_tolerance=tolerance,
                                                caption=caption,continued=continued,
                                                maximum=max_header_rows)
                # A mixed header contract within one group is ambiguous.
                if skip and len(last_group)>1 and skip!=skips[id(last_element)]:
                    skip=0
            if keyed_projection and _is_keyed(element):
                from open_sided_grid import validate_keyed_binding
                evidence=getattr(page,"open_sided_band_evidence",None)
                if not evidence:
                    raise ValueError("OPEN_SIDED_PROJECTION_MISSING_BINDING")
                validate_keyed_binding(element.source_table,evidence["candidate"])
                identity,marker=_caption_context(page,element,caption,continued,keyed_projection=True)
                if not identity or not _header(element):
                    raise ValueError("OPEN_SIDED_PROJECTION_UNVERIFIED_CAPTION_OR_HEADER")
                # A continued caption must link to the immediately preceding
                # fragment. Never silently split an oversized/incomplete table.
                if marker and not skip:
                    raise ValueError("OPEN_SIDED_PROJECTION_UNVERIFIED_CONTINUATION")
            skips[id(element)]=skip
            if skip:
                last_group.append((page,element))
            else:
                last_group=[(page,element)]
                groups.append(last_group)
            # Only LAST table on the previous page may continue to FIRST
            # table on the next page.
            last_element=element if index==len(page_tables)-1 else None
        last_page=page
        if not page_tables:
            last_group=None
            last_element=None
    result={}
    for group in groups:
        first_page=group[0][0].page_number
        last_page=group[-1][0].page_number
        group_id=hashlib.sha256(
            f"{struct.doc_id}::table::{first_page}::{group[0][1].reading_order}".encode()
        ).hexdigest()
        pages_in_group=[p.page_number for p,_ in group]
        source_rows=sum(
            len(element.source_table["source_cells"]) for _,element in group
        )
        # Subsequent repeated header rows are retained in original page cells
        # but counted once in the logical table projection.
        effective_rows=source_rows-sum(skips[id(element)] for _,element in group)
        for position,(page,element) in enumerate(group):
            info={
                "table_id":group_id,
                "page_start":first_page,
                "page_end":last_page,
                "fragment_index":position,
                "fragment_count":len(group),
                "source_pages":pages_in_group,
                "continuation_verified":len(group)>1,
                "method":("captioned_keyed_physical_v1" if len(group)>1 and _is_keyed(element)
                          else "captioned_multirow_v1" if any(skips[id(el)]>1 for _,el in group)
                          else "repeated_header_and_page_edge" if len(group)>1 else "single_page"),
                "repeated_header_rows":skips[id(element)],
                "header_cells":list(_header(group[0][1])),
                "source_row_count":source_rows,
                "logical_row_count":effective_rows,
                "column_count":element.source_table["max_columns"],
            }
            if _is_keyed(element):
                info["logical_rows_verified"]=False
                info["source_grid_format"]=element.source_table["format"]
                if keyed_projection:
                    info["keyed_projection"]="source_bound_keyed_v1"
                    info["physical_rule_binding_verified"]=True
                    info["source_caption"]=_caption_context(group[0][0],group[0][1],caption,continued,keyed_projection=True)[0]
            element.table_continuity=info
        result[group_id]=[el for _,el in group]
    return result


def iter_logical_table_rows(fragments, *, normalized=False):
    """Iterate a linked table's original rows in source order, without copying.

    Yield (page_number, source_row_index, original_cell_list) for every
    logical row. Duplicate *verified* continuation header rows are skipped
    only in the derived projection: every original source_table stays intact.
    Caller may stream the iterator into a grounded summary with page citations.
    """
    fragments=list(fragments)
    if not fragments:
        return
    fragments.sort(key=lambda el:getattr(el,"table_continuity",{}).get(
        "fragment_index",-1))
    first=getattr(fragments[0],"table_continuity",{})
    if not first or first.get("fragment_index")!=0:
        raise ValueError("Logical table group has no initial fragment")
    expected=first["fragment_count"]
    if len(fragments)!=expected:
        raise ValueError("Logical table fragment count mismatch")
    header=_header(fragments[0])
    for index,element in enumerate(fragments):
        info=getattr(element,"table_continuity",{})
        if (info.get("table_id")!=first["table_id"]
                or info.get("fragment_index")!=index
                or info.get("fragment_count")!=expected):
            raise ValueError("Logical table fragment provenance mismatch")
        rows=(getattr(element,"source_table",None) or {}).get("source_cells")
        if not isinstance(rows,list):
            raise ValueError("Logical table source cells missing")
        pages=info["source_pages"]
        page_number=pages[index]
        skip=info.get("repeated_header_rows",1 if index>0 and header and _header(element)==header else 0)
        if type(skip) is not int or not 0<=skip<=len(rows) or (index==0 and skip):
            raise ValueError("Invalid repeated header row count")
        if skip>1:
            a,_=_merged_header(fragments[0],skip)
            b,_=_merged_header(element,skip)
            if len(a)!=skip or a!=b:
                raise ValueError("Repeated multirow header source mismatch")
        elif skip==1 and (not header or _header(element)!=header):
            raise ValueError("Repeated source header mismatch")
        if normalized:
            from table_extractor import normalized_source_cells
            rows=normalized_source_cells(element.source_table)
        for row_index,row in enumerate(rows):
            if row_index>=skip:
                yield page_number,row_index,row


def extractive_table_summary(fragments):
    """Bounded description of source rows, not an interpretation of trends."""
    import json
    info=fragments[0].table_continuity
    first=last=None
    count=0
    for page,row_index,row in iter_logical_table_rows(fragments,normalized=True):
        count+=1
        # The first row may be a header; never label it as a clinical result.
        encoded=json.dumps(row,ensure_ascii=False,separators=(",",":"))
        sample={"page":page,"row_index":row_index,"cells":row} if len(encoded)<=400 else None
        if count==1:
            first=sample
        last=sample
    samples=[]
    for sample in (first,last):
        if sample is not None and sample not in samples:
            samples.append(sample)
    text=(f"Source table: {info['column_count']} columns and {count} projected rows "
          f"on physical pages {info['page_start']}–{info['page_end']}.")
    for sample in samples:
        text+=(" Source row on page "+str(sample["page"])+", row index "+
               str(sample["row_index"])+": "+
               json.dumps(sample["cells"],ensure_ascii=False,separators=(",",":"))+".")
    return {"table_id":info["table_id"],"status":"EXTRACTIVE_SAMPLES_ONLY",
            "page_start":info["page_start"],"page_end":info["page_end"],
            "projected_rows":count,"columns":info["column_count"],
            "samples":samples,"text":text,
            "limitations":"Representative source rows only; no inferred trends, comparisons or clinical conclusions."}
