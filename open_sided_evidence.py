"""Versioned, read-only physical-band evidence for a pinned original PDF.

Separate from source_table and physical_table_body: those formats assert
different topology. The opt-in staged page JSON record preserves evidence
without projecting it into text elements or chunks.
"""
from __future__ import annotations

import hashlib
import json
import math
import re

FORMAT = "open_sided_band_evidence_v1"
PAGE_RECORD_TYPE = "open_sided_band_evidence"
MAX_BYTES = 8_000_000
CANDIDATE_FORMAT = "open_sided_physical_bands_probe_v1"


def _canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _finite(values, length=None):
    return (isinstance(values, list) and (length is None or len(values) == length)
            and all(type(v) in (int, float) and math.isfinite(v) for v in values))


def _digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _check_geometry(candidate, page_bbox):
    required = {"format", "bbox", "column_boundaries", "bands",
                "source_nonspace_glyphs", "logical_rows_verified"}
    if (not isinstance(candidate, dict) or set(candidate) != required
            or candidate["format"] != CANDIDATE_FORMAT
            or candidate["logical_rows_verified"] is not False):
        raise ValueError("Not an unverified physical-band candidate")
    box, xs, bands = (candidate[k] for k in ("bbox", "column_boundaries", "bands"))
    if (not _finite(page_bbox, 4) or page_bbox[:2] != [0, 0]
            or not _finite(box, 4) or not _finite(xs) or not 4 <= len(xs) <= 34
            or any(a >= b for a,b in zip(xs,xs[1:]))
            or not 0 <= box[0] < box[2] <= page_bbox[2]
            or not 0 <= box[1] < box[3] <= page_bbox[3]
            or [xs[0],xs[-1]] != [box[0],box[2]]
            or not isinstance(bands,list) or not 2 <= len(bands) <= 1024
            or type(candidate["source_nonspace_glyphs"]) is not int
            or not 1 <= candidate["source_nonspace_glyphs"] <= 100_000):
        raise ValueError("Invalid physical-band bounds or budget")
    previous = box[1]
    empty_leading, empty = [], []
    text_nonspace = 0
    text_length = 0
    for i,band in enumerate(bands):
        if not isinstance(band,dict) or set(band)!={"kind","cells"}:
            raise ValueError("Invalid physical band")
        if band["kind"] not in ("segmented","spanning"):
            raise ValueError("Unknown physical band kind")
        columns = xs if band["kind"] == "segmented" else [xs[0],xs[-1]]
        cells = band["cells"]
        if not isinstance(cells,list) or len(cells)!=len(columns)-1:
            raise ValueError("Invalid physical band cell count")
        bottom = None
        values = []
        for (left,right),cell in zip(zip(columns,columns[1:]),cells):
            if (not isinstance(cell,dict) or set(cell)!={"bbox","text"}
                    or not _finite(cell["bbox"],4) or not isinstance(cell["text"],str)):
                raise ValueError("Invalid physical cell")
            a,top,b,end=cell["bbox"]
            if (a!=left or b!=right or top!=previous or not top<end<=box[3]
                    or (bottom is not None and end!=bottom)):
                raise ValueError("Cell geometry not a contiguous physical band")
            bottom=end
            values.append(cell["text"])
            text_length+=len(cell["text"])
            if text_length>MAX_BYTES:
                raise ValueError("Physical evidence text budget exceeded")
            text_nonspace+=sum(not ch.isspace() for ch in cell["text"])
        if not any(v.strip() for v in values):
            empty.append(i)
        elif band["kind"]=="segmented" and not values[0].strip():
            empty_leading.append(i)
        previous=bottom
    if previous!=box[3] or not text_nonspace:
        raise ValueError("Incomplete or empty physical evidence")
    return {"empty_leading_bands":empty_leading,"empty_bands":empty,
            "text_nonspace_codepoints":text_nonspace,
            "row_associations":"NOT_VERIFIED"}


def build_evidence(candidate, *, source_sha256, physical_page, page_bbox,
                   max_bytes=MAX_BYTES):
    """Bind geometry and verbatim cell text to physical page and source hash."""
    if not _digest(source_sha256) or type(physical_page) is not int or physical_page<1:
        raise ValueError("Invalid original source identity")
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_BYTES:
        raise ValueError("Invalid evidence byte budget")
    diagnostics=_check_geometry(candidate,page_bbox)
    data={"format":FORMAT,"source_sha256":source_sha256,"physical_page":physical_page,
          "page_bbox":page_bbox,"candidate":candidate,"diagnostics":diagnostics}
    data["sha256"]=hashlib.sha256(_canonical(data)).hexdigest()
    encoded=_canonical(data)
    if len(encoded)>max_bytes:
        raise ValueError("Physical evidence exceeds byte budget")
    # Detached copy; later source candidate mutation cannot change the envelope.
    return json.loads(encoded)


def validate_evidence(data, *, source_sha256, physical_page, page_bbox, max_bytes=MAX_BYTES):
    if not isinstance(data,dict) or set(data)!={"format","source_sha256","physical_page",
                                                "page_bbox","candidate","diagnostics","sha256"}:
        raise ValueError("Invalid evidence envelope")
    if (data["format"]!=FORMAT or data["source_sha256"]!=source_sha256
            or data["physical_page"]!=physical_page or data["page_bbox"]!=page_bbox):
        raise ValueError("Physical evidence source binding mismatch")
    rebuilt=build_evidence(data["candidate"],source_sha256=source_sha256,
                           physical_page=physical_page,page_bbox=page_bbox,max_bytes=max_bytes)
    supplied={k:v for k,v in data.items() if k!="sha256"}
    if (rebuilt!=data or not _digest(data["sha256"])
            or hashlib.sha256(_canonical(supplied)).hexdigest()!=data["sha256"]):
        raise ValueError("Physical evidence integrity mismatch")
    return rebuilt

