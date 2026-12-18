"""Experimental, read-only recovery of source-ruled bands with open sides.

Not a production source_table or a logical-row decoder. Uses synchronized
internal vertical segments and repeated full-width horizontal rules. No
annotation coordinates, text patterns, or fill-forward influence discovery.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from statistics import median
import math

from pdfplumber.utils import extract_text


def _near(a, b):
    return abs(a - b) <= .25


def _glyphs(text):
    return Counter(c for c in text if not c.isspace())


def recover_open_sided_grid(page):
    """Return (status, candidate); ambiguous geometry fails closed.

    Coordinates use pdfplumber's top-origin page space. Inferred outer sides
    come from horizontal endpoints; y bands come from matched rule segments.
    Glyph membership is center-based, not a claim about printed ink boundaries.
    """
    if page.rotation or page.bbox[:2] != (0, 0):
        return "UNSUPPORTED_PAGE_GEOMETRY", None
    horizontal, vertical = page.horizontal_edges, page.vertical_edges
    if len(horizontal) + len(vertical) > 4096 or len(page.chars) > 100_000:
        return "PAGE_BUDGET_EXCEEDED", None
    wide = [e for e in horizontal if e["x1"] - e["x0"] >= page.width * .4]
    if len(wide) < 2:
        return "NO_REPEATED_WIDE_RULES", None
    left, right = median(e["x0"] for e in wide), median(e["x1"] for e in wide)
    if any(not _near(e["x0"], left) or not _near(e["x1"], right) for e in wide):
        return "COMPETING_WIDE_RULES", None
    rules = sorted(e["top"] for e in wide)
    if not 0 <= left < right <= page.width or not 0 <= rules[0] < rules[-1] <= page.height:
        return "INVALID_RULE_GEOMETRY", None
    groups = []
    for edge in sorted(vertical, key=lambda e: e["x0"]):
        x = edge["x0"]
        if not left <= x <= right or edge["bottom"] < rules[0]-.25:
            continue
        if min(x-left, right-x) <= .25:
            return "CLOSED_OR_MIXED_SIDES", None
        if not groups or not _near(groups[-1][0]["x0"], x):
            groups.append([])
        groups[-1].append(edge)
    if not 2 <= len(groups) <= 32:
        return "INSUFFICIENT_INTERNAL_RULES", None
    xs = [left] + [median(e["x0"] for e in group) for group in groups] + [right]
    segments = [sorted((e["top"], e["bottom"]) for e in group) for group in groups]
    if not 2 <= len(segments[0]) <= 512 or any(len(s) != len(segments[0]) for s in segments):
        return "UNSYNCHRONIZED_SEGMENTS", None
    if any(not (_near(a, c) and _near(b, d))
           for group in segments[1:] for (a,b),(c,d) in zip(segments[0], group)):
        return "UNSYNCHRONIZED_SEGMENTS", None
    matched = [(median(s[i][0] for s in segments), median(s[i][1] for s in segments))
               for i in range(len(segments[0]))]
    if (not _near(matched[0][0], rules[0]) or matched[-1][1] < rules[-1] or
            any(not (math.isfinite(a) and math.isfinite(b) and 0 <= a < b <= page.height)
                for a,b in matched)):
        return "INVALID_SEGMENT_EXTENT", None
    # A gap is accepted as a spanning band only if both boundaries have real
    # full-width rules. Otherwise the candidate may contain unrelated prose.
    bands = []
    previous = rules[0]
    for start, end in matched:
        if start < previous-.25:
            return "OVERLAPPING_SEGMENTS", None
        if start > previous+.25:
            if not (any(_near(previous,r) for r in rules) and any(_near(start,r) for r in rules)):
                return "UNRULED_GAP", None
            bands.append((previous, start, [left, right], "spanning"))
            previous = start
        if end <= previous:
            return "NONPOSITIVE_NORMALIZED_BAND", None
        bands.append((previous, end, xs, "segmented"))
        previous = end
    if any(not any(_near(r,a) or _near(r,b) for a,b,_,_ in bands) for r in rules):
        return "UNMATCHED_HORIZONTAL_RULE", None
    # Partial or competing horizontal rules inside the candidate can signal
    # a different topology, which this deliberately narrow probe cannot infer.
    if any(left < e["x1"] and e["x0"] < right and rules[0] < e["top"] < previous
           and e not in wide for e in horizontal):
        return "COMPETING_INTERNAL_RULE", None
    result = []
    source_count = 0
    starts = [band[0] for band in bands]
    memberships = [[[] for _ in columns[:-1]] for _,_,columns,_ in bands]
    # Assign each glyph exactly once by half-open geometry, in O(glyphs log bands).
    for ch in page.chars:
        cx=(ch["x0"]+ch["x1"])/2
        cy=(ch["top"]+ch["bottom"])/2
        if not (left <= cx < right and rules[0] <= cy < previous):
            continue
        row = bisect_right(starts,cy)-1
        columns = bands[row][2]
        col = bisect_right(columns,cx)-1
        if ch["text"].strip():
            if ch["x0"] < columns[col]-.5 or ch["x1"] > columns[col+1]+.5:
                return "GLYPH_CROSSES_COLUMN", None
            source_count += 1
        memberships[row][col].append(ch)
    if not source_count:
        return "EMPTY_REGION", None
    for (top,bottom,columns,kind),cells in zip(bands,memberships):
        output = []
        for (a,b),chars in zip(zip(columns,columns[1:]),cells):
            value = extract_text(chars) if chars else ""
            if _glyphs(value) != _glyphs("".join(ch["text"] for ch in chars)):
                return "CELL_CHARACTER_MISMATCH", None
            output.append({"bbox": [a,top,b,bottom], "text": value})
        result.append({"kind": kind, "cells": output})
    return "PHYSICAL_BANDS_ONLY", {
        "format": "open_sided_physical_bands_probe_v1",
        "bbox": [left,rules[0],right,previous],
        "column_boundaries": xs, "bands": result,
        "source_nonspace_glyphs": source_count, "logical_rows_verified": False,
    }

