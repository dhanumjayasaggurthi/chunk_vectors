"""Conservative two-column, numeric-key tables anchored by visible split rules.

Only existing native page characters are used. Inferred body row boundaries are
explicit provenance, not a claim that physical horizontal lines bound every row.
No document names, page numbers, clinical labels or provider calls.
"""
from __future__ import annotations

from decimal import Decimal
import re

_FIELDS={"min_column_rule_width_pt","rule_tolerance_pt","max_header_gap_pt",
         "max_row_gap_pt","min_body_rows","max_body_rows"}


def settings(value):
    if value is None:
        return None
    if not isinstance(value,dict) or set(value)!=_FIELDS:
        raise ValueError("Invalid numeric ruled table settings")
    for k,lo,hi in (("min_column_rule_width_pt",20,200),("rule_tolerance_pt",.1,2),
                    ("max_header_gap_pt",1,15),("max_row_gap_pt",2,20)):
        if type(value[k]) not in (int,float) or not lo<=value[k]<=hi:
            raise ValueError("Invalid numeric ruled table "+k)
    for k,lo,hi in (("min_body_rows",3,20),("max_body_rows",3,512)):
        if type(value[k]) is not int or not lo<=value[k]<=hi:
            raise ValueError("Invalid numeric ruled table "+k)
    if value["max_body_rows"]<value["min_body_rows"]:
        raise ValueError("Invalid numeric ruled table row limits")
    return dict(value)


def recover(page,policy,existing=(),*,x_tolerance=1.0):
    """Return exact source-character tables only with a unique two-cell rule.

    A header above the rule must have two textual cells. Contiguous body
    rows must have two cells and strictly increasing numeric keys. All row
    glyphs must agree with pdfplumber's actual cell projection. A competing
    detected grid, crossing glyph, ambiguous body, or oversized run is rejected.
    """
    from pdfplumber.table import Table
    from pdfplumber.utils import extract_text
    cfg=settings(policy)
    if cfg is None:
        return []
    tol=cfg["rule_tolerance_pt"]
    edges=sorted((e for e in page.edges if e.get("orientation")=="h"
                  and e["x1"]-e["x0"]>=cfg["min_column_rule_width_pt"]),key=lambda e:e["top"])
    bands=[]
    for edge in edges:
        if not bands or edge["top"]-bands[-1][0]["top"]>tol:
            bands.append([])
        bands[-1].append(edge)
    rules=[]
    for band in bands:
        segments=sorted(set((round(e["x0"],3),round(e["x1"],3)) for e in band))
        if len(segments)==2 and 0<=segments[1][0]-segments[0][1]<=tol:
            rules.append((segments[0][0],(segments[0][1]+segments[1][0])/2,
                          segments[1][1],sum(e["top"] for e in band)/len(band)))
    if not rules:
        return []
    lines=page.extract_text_lines(return_chars=True)
    found=[]
    key_pattern=re.compile(r"^[0-9]+(?:\.[0-9]+)?[+\uf02b]?$")
    def split(line,x0,divider,x1):
        groups=[[],[]]
        for char in line["chars"]:
            if char["text"].isspace():
                continue
            if char["x0"]<x0-.5 or char["x1"]>x1+.5 or char["x0"]<divider<char["x1"]:
                return None
            groups[int((char["x0"]+char["x1"])/2>=divider)].append(char)
        if not all(groups):
            return None
        return [extract_text(group,x_tolerance=x_tolerance).strip() for group in groups]
    def overlaps(a,b):
        return max(a[0],b[0])<min(a[2],b[2]) and max(a[1],b[1])<min(a[3],b[3])
    def compact(value):
        return "".join(value.split())
    for x0,mid,x1,y in rules:
        before=[(i,l) for i,l in enumerate(lines) if l["bottom"]<=y and y-l["bottom"]<=cfg["max_header_gap_pt"]]
        if len(before)!=1:
            continue
        i,header=before[0]
        h=split(header,x0,mid,x1)
        if (not h or key_pattern.fullmatch(compact(h[0])) or
                not all(any(c.isalpha() for c in value) for value in h)):
            continue
        rows=[header]
        values=[h]
        prev=y
        keys=[]
        for line in lines[i+1:]:
            if line["top"]<y or line["top"]-prev>cfg["max_row_gap_pt"]:
                break
            cells=split(line,x0,mid,x1)
            if not cells or not key_pattern.fullmatch(compact(cells[0])):
                break
            number=Decimal(compact(cells[0]).rstrip("+\uf02b"))
            if keys and number<=keys[-1]:
                # Ambiguous or reset numeric sequence: do not truncate.
                keys=[]
                break
            keys.append(number)
            rows.append(line)
            values.append(cells)
            prev=line["bottom"]
            if len(keys)>cfg["max_body_rows"]:
                break
        if not cfg["min_body_rows"]<=len(keys)<=cfg["max_body_rows"]:
            continue
        ys=[max(0,header["top"]-2),y]+[(a["bottom"]+b["top"])/2 for a,b in zip(rows[1:],rows[2:])]+[rows[-1]["bottom"]+2]
        table=Table(page,[(a,top,b,bottom) for top,bottom in zip(ys,ys[1:]) for a,b in [(x0,mid),(mid,x1)]])
        if any(overlaps(table.bbox,other.bbox) for other in (*existing,*found)):
            continue
        extracted=table.extract(x_tolerance=x_tolerance)
        if [[compact(c) for c in row] for row in extracted]!=[[compact(c) for c in row] for row in values]:
            continue
        table.numeric_rule_recovery={"version":1,"header_rule_y":y,"divider_x":mid,
            "inferred_body_row_bounds":True,"source_character_projection_verified":True}
        found.append(table)
    return found
