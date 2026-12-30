"""
pdf_processor.py
================
Core PDF analysis engine for the EPOD pipeline.

For every page of a PDF it:
  1. Extracts native text blocks with bounding boxes (PyMuPDF)
  2. Detects image regions  → flags for Google Vision OCR
  3. Detects table regions  → flags for pdfplumber table extraction
  4. Classifies each region : text | image | table | chart | mixed
  5. Reconstructs reading order  (top-to-bottom, left-to-right)
  6. Returns a PageContent object per page, consumed by chunker.py

Handles:
  - PDFs with thousands of pages (streams page-by-page, low memory)
  - Scanned pages  (no native text → OCR trigger)
  - Mixed pages    (text + embedded images + tables on same page)
  - Corrupt/unreadable pages  (logged, skipped, pipeline continues)
  - Password-protected PDFs   (logged as ERROR, skipped)
  - TOC extraction            (drives section-level chunking)

Dependencies:
    pip install pymupdf pdfplumber pillow
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Optional

# ── lazy imports (so syntax check works without packages installed) ──────────
def _fitz():
    import fitz  # PyMuPDF
    return fitz

def _pdfplumber():
    import pdfplumber
    return pdfplumber

def _Image():
    from PIL import Image
    return Image
# ─────────────────────────────────────────────────────────────────────────────

from config import (
    OCR_RENDER_DPI,
    SCANNED_PAGE_TEXT_THRESHOLD,
    TABLE_SETTINGS,
    CHUNK_MIN_CHARS,
)
from logger import get_logger, DocLogger

logger = get_logger("epod.pdf_processor")


# ─────────────────────────────────────────────────────────────────────────────
# Enums & data classes
# ─────────────────────────────────────────────────────────────────────────────

class ElementType(str, Enum):
    TEXT  = "text"
    IMAGE = "image"
    TABLE = "table"
    CHART = "chart"
    MIXED = "mixed"
    VECTOR_REGION = "vector_region"  # unclassified graphical artifact, not a text table


@dataclass
class BBox:
    """Bounding box in PDF points (origin top-left)."""
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def area(self) -> float:
        return max(0, self.x1 - self.x0) * max(0, self.y1 - self.y0)

    def overlaps(self, other: "BBox", threshold: float = 0.01) -> bool:
        """True if intersection area > threshold fraction of the smaller box."""
        ix0 = max(self.x0, other.x0)
        iy0 = max(self.y0, other.y0)
        ix1 = min(self.x1, other.x1)
        iy1 = min(self.y1, other.y1)
        inter = max(0, ix1 - ix0) * max(0, iy1 - iy0)
        if inter <= 0:
            return False
        min_area = min(self.area, other.area)
        return (inter / min_area) > threshold if min_area > 0 else False


@dataclass
class PageElement:
    """
    A single classified region on a page.
    text is filled immediately for TEXT elements.
    For IMAGE/TABLE/CHART, text is filled after OCR/table extraction.
    """
    element_type: ElementType
    bbox:         BBox
    text:         str        = ""
    image_bytes:  bytes      = field(default=b"", repr=False)  # PNG bytes for OCR
    confidence:   float      = 1.0   # OCR confidence  (0-1)
    reading_order: int       = 0
    runs:          list[dict] = field(default_factory=list)  # optional rich text spans
    language:      str        = ""
    semantic_role: str        = ""
    heading_level: int        = 0
    vector_png:    bytes     = field(default=b"", repr=False)
    approved_asset: dict     = field(default_factory=dict)
    source_table:  dict | None = None  # opt-in unmodified table cell matrix
    visual_asset:  dict = field(default_factory=dict)  # source PDF refs, no fabricated OCR
    unresolved_region: dict = field(default_factory=dict)  # source PDF region, no cell inference


def validate_visual_asset(asset: dict, *, page_number: int | None = None) -> dict:
    """Validate source PDF visual references with no implied OCR or approval."""
    import math
    if not isinstance(asset, dict) or set(asset) != {
        "version", "source", "source_page", "status",
        "numeric_interpretation", "group_type", "fragment_count", "fragments",
    }:
        raise ValueError("Invalid preserved visual metadata")
    if (type(asset["version"]) is not int or asset["version"] != 1
            or asset["source"] != "original_pdf"
            or type(asset["source_page"]) is not int or asset["source_page"] < 1
            or (page_number is not None and asset["source_page"] != page_number)
            or asset["status"] != "PENDING_OCR_OR_VISUAL_ENRICHMENT"
            or asset["numeric_interpretation"] != "NOT_PERFORMED"):
        raise ValueError("Invalid preserved visual provenance/status")
    pieces = asset["fragments"]
    if (not isinstance(pieces, list) or not 1 <= len(pieces) <= 1024
            or type(asset["fragment_count"]) is not int
            or asset["fragment_count"] != len(pieces)
            or asset["group_type"] != (
                "contiguous_image_strips" if len(pieces) > 1 else "single_image"
            )):
        raise ValueError("Invalid preserved image fragment group")
    for part in pieces:
        if not isinstance(part, dict) or set(part) != {
            "xref", "bbox", "pixel_width", "pixel_height",
        }:
            raise ValueError("Invalid preserved image source reference")
        bb=part["bbox"]
        if (type(part["xref"]) is not int or part["xref"] < 0
                or type(part["pixel_width"]) is not int or part["pixel_width"] < 1
                or type(part["pixel_height"]) is not int or part["pixel_height"] < 1
                or not isinstance(bb, list) or len(bb) != 4
                or any(type(x) not in (float,int) or not math.isfinite(x) for x in bb)
                or bb[0] >= bb[2] or bb[1] >= bb[3]):
            raise ValueError("Invalid preserved image geometry/source")
    return asset


def validate_unresolved_region(data: dict, *, page_number: int | None = None) -> dict:
    """Unclassified source-only region; not recovered table or OCR content."""
    if not isinstance(data, dict) or set(data) != {
        "version", "source", "source_page", "detector", "candidate_index",
        "status", "structured_table_recovered",
    }:
        raise ValueError("Invalid unresolved source region")
    if (type(data["version"]) is not int or data["version"] != 1
            or data["source"] != "original_pdf"
            or type(data["source_page"]) is not int or data["source_page"] < 1
            or (page_number is not None and data["source_page"] != page_number)
            or data["detector"] not in ("pdfplumber_table_candidate","vector_outline_density_v1")
            or type(data["candidate_index"]) is not int
            or data["candidate_index"] < 0
            or data["status"] != "PENDING_OCR_OR_VISUAL_ENRICHMENT"
            or data["structured_table_recovered"] is not False):
        raise ValueError("Invalid unresolved source region provenance")
    return data


def _verified_nested_candidate_words(coords, words, plumb_page, native_page,
                                     text_elements, valid_tables) -> bool:
    """Only defer tiny nested empty cells when their native words are retained.

    Compare actual source characters, not just counts. Geometry and the
    independently recovered parent constrain the exception to nested linework.
    No checkbox state or table structure is inferred.
    """
    import math
    if native_page is None or native_page.rotation != 0:
        return False
    bbox = BBox(*coords)
    if not 0 < bbox.area <= 2500:
        return False
    if not any(
        parent.bbox[0] <= bbox.x0 and parent.bbox[1] <= bbox.y0
        and parent.bbox[2] >= bbox.x1 and parent.bbox[3] >= bbox.y1
        and (parent.bbox[2]-parent.bbox[0]) *
            (parent.bbox[3]-parent.bbox[1]) >= 4 * bbox.area
        for parent in valid_tables
    ):
        return False
    # Reject coordinate frames we cannot safely compare.
    if (any(abs(a-b) > 0.1 for a,b in zip(native_page.rect, plumb_page.bbox))
            or native_page.cropbox != native_page.mediabox):
        return False
    def compact(text):
        return "".join(text.split())
    expected = []
    for word in words:
        value = word.get("text")
        if not isinstance(value, str) or not compact(value):
            return False
        wb = BBox(*(float(word[k]) for k in ("x0","top","x1","bottom")))
        if (not all(math.isfinite(v) for v in (wb.x0,wb.y0,wb.x1,wb.y1))
                or not wb.area or not bbox.overlaps(wb)):
            return False
        # Verify the text survives the existing native cleaning/element pass.
        if not any(el.element_type == ElementType.TEXT
                   and el.bbox.overlaps(wb)
                   and compact(value) in compact(el.text)
                   for el in text_elements):
            return False
        expected.append(compact(value))
    # An exact independent region transcription also checks multiplicity and
    # prevents coincidental matching of a word elsewhere on the page.
    return bool(expected) and compact(
        native_page.get_textbox(_fitz().Rect(*coords))
    ) == "".join(expected)


def _verified_raster_caption_words(coords, words, plumb_page, native_page, text_elements):
    """A caption touching a raster-backed empty candidate is not a lost cell."""
    import fitz
    if native_page is None or native_page.rotation != 0:
        return False
    if (any(abs(a-b)>0.1 for a,b in zip(native_page.rect,plumb_page.bbox))
            or native_page.cropbox!=native_page.mediabox):
        return False
    box=fitz.Rect(*coords)
    if box.is_empty or box.is_infinite:
        return False
    def compact(text):
        return "".join(text.split())
    expected="".join(compact(w["text"]) for w in words)
    if not expected or compact(native_page.get_textbox(box))!=expected:
        return False
    # Require a single retained native caption, crossing the top edge by at
    # most three PDF points. Interior text or partial captions fail closed.
    captions=[el for el in text_elements if el.element_type==ElementType.TEXT
              and re.match(r"(?i)^\s*(?:figure|fig\.?)\s+\d+[a-z]?\s*[:.]",el.text)
              and compact(el.text)==expected
              and el.bbox.y0<box.y0<el.bbox.y1<=box.y0+3
              and el.bbox.x0>=box.x0-0.1 and el.bbox.x1<=box.x1+0.1]
    if len(captions)!=1:
        return False
    # A displayed raster must account for nearly all candidate geometry.
    # Keep the entire candidate as unresolved evidence, including its caption.
    return any((fitz.Rect(item["bbox"]) & box).get_area()>=0.90*box.get_area()
               for item in native_page.get_image_info())


def _verified_blank_widget_boundary_words(table, words, plumb_page, native_page,
                                         text_elements, valid_tables):
    """Defer blank interactive field grids with independently retained labels.

    Require a recovered parent, one blank text widget per detected cell, and
    exact native text confined to spans touching the top edge. A populated
    field, interior text, or ambiguous geometry fails closed. This is not
    field extraction, nor evidence that the page is semantically complete.
    """
    import fitz
    if native_page is None or native_page.rotation != 0:
        return False
    if (any(abs(a-b)>0.1 for a,b in zip(native_page.rect,plumb_page.bbox))
            or native_page.cropbox!=native_page.mediabox):
        return False
    box=fitz.Rect(*table.bbox)
    if not any(fitz.Rect(parent.bbox).contains(box) for parent in valid_tables):
        return False
    def compact(text):
        return "".join(text.split())
    expected="".join(compact(w["text"]) for w in words)
    if not expected or compact(native_page.get_textbox(box))!=expected:
        return False
    # The native spans must only touch the top edge; prove each survives
    # the existing text pass, including the date/units in form labels.
    spans=[]
    for block in native_page.get_text("dict",flags=fitz.TEXT_PRESERVE_WHITESPACE)["blocks"]:
        for line in block.get("lines",[]):
            for span in line["spans"]:
                sb=fitz.Rect(span["bbox"])
                value=compact(span["text"])
                if not value or not sb.intersects(box):
                    continue
                if not (sb.y0<box.y0<sb.y1<=box.y0+3
                        and sb.x0>=box.x0-1 and sb.x1<=box.x1+1):
                    return False
                if not any(el.element_type==ElementType.TEXT
                           and el.bbox.overlaps(BBox(*sb))
                           and value in compact(el.text) for el in text_elements):
                    return False
                spans.append(value)
    if "".join(spans)!=expected:
        return False
    cells=[fitz.Rect(cell) for cell in table.cells]
    widgets=[w for w in native_page.widgets() if w.rect.intersects(box)]
    if len(cells)<2 or len(widgets)!=len(cells):
        return False
    if any(w.field_type!=fitz.PDF_WIDGET_TYPE_TEXT or w.field_value!="" for w in widgets):
        return False
    remaining=list(widgets)
    for cell in cells:
        matches=[i for i,w in enumerate(remaining)
                 if abs(w.rect.x0-cell.x0)<=1 and abs(w.rect.x1-cell.x1)<=1
                 and abs(w.rect.y0-cell.y0)<=2.5 and abs(w.rect.y1-cell.y1)<=2.5]
        if len(matches)!=1:
            return False
        remaining.pop(matches[0])
    return not remaining


def _verified_empty_cell_boundary_words(table,words,plumb_page,native_page,text_elements):
    """An empty grid can touch independently retained native text in its gaps.

    Prove no nonspace original glyph center belongs to any detected cell.
    Then require exact independent clipped native text and local retained word
    evidence. This only preserves an unresolved region; it never promotes a
    table, erases native words, infers redaction, or certifies visual content.
    """
    import math
    if native_page is None or native_page.rotation!=0 or native_page.cropbox!=native_page.mediabox:
        return False
    if any(abs(a-b)>.1 for a,b in zip(native_page.rect,plumb_page.bbox)):
        return False
    cells=getattr(table,"cells",None)
    if not cells or len(cells)>10000:
        return False
    if any(len(c)!=4 or not all(math.isfinite(v) for v in c) or c[0]>=c[2] or c[1]>=c[3] for c in cells):
        return False
    coords=tuple(table.bbox)
    # Use original (uncropped) glyph centers, as the table extractor does.
    for ch in plumb_page.chars:
        if not ch["text"].strip():
            continue
        x=(ch["x0"]+ch["x1"])/2
        y=(ch["top"]+ch["bottom"])/2
        if coords[0]<=x<coords[2] and coords[1]<=y<coords[3]:
            if any(a<=x<c and b<=y<d for a,b,c,d in cells):
                return False
    compact=lambda s:"".join(s.split())
    expected=[]
    for word in words:
        value=word.get("text")
        if not isinstance(value,str) or not compact(value):
            return False
        wb=BBox(*(float(word[k]) for k in ("x0","top","x1","bottom")))
        if not wb.area or not all(math.isfinite(v) for v in (wb.x0,wb.y0,wb.x1,wb.y1)):
            return False
        matched=[el for el in text_elements if el.element_type==ElementType.TEXT
                 and el.bbox.overlaps(wb) and compact(value) in compact(el.text)]
        if len(matched)!=1:
            return False
        expected.append(compact(value))
    return bool(expected) and compact(native_page.get_textbox(_fitz().Rect(*coords)))=="".join(expected)


def _preserve_empty_table_candidate(table, raw, plumb_page, page_number: int,
                                    max_regions: int, retained_regions: int,
                                    *, candidate_index: int, native_page=None,
                                    text_elements=(), valid_tables=(), allow_boundary_words=False) -> PageElement:
    """Defer empty candidates with no words or verified native caption/nested words.

    Original PDF bytes + exact page and bbox remain authoritative. We never
    fabricate table cells or store duplicate raster PNGs in native mode.
    """
    import math
    if not isinstance(raw, list) or any(
            not isinstance(row, (list,tuple)) for row in raw):
        raise ValueError("Cannot verify empty-table source cell rows")
    if any(str(value).strip() for row in raw
           for value in row if value is not None):
        raise ValueError("Cannot defer a candidate containing source cell text")
    if retained_regions >= max_regions:
        raise ValueError("VISUAL_REGION_LIMIT_EXCEEDED for unresolved PDF region")
    try:
        coords=tuple(float(value) for value in table.bbox)
        if (len(coords)!=4 or not all(math.isfinite(v) for v in coords)
                or coords[0]>=coords[2] or coords[1]>=coords[3]):
            raise ValueError("Invalid unresolved table candidate geometry")
        if (coords[0]<-1 or coords[1]<-1
                or coords[2]>float(plumb_page.width)+1
                or coords[3]>float(plumb_page.height)+1):
            raise ValueError("Unresolved region outside the original PDF page")
        words = plumb_page.crop(coords).extract_words()
        if words and not (
            _verified_nested_candidate_words(
                coords, words, plumb_page, native_page, text_elements, valid_tables)
            or _verified_raster_caption_words(
                coords, words, plumb_page, native_page, text_elements)
            or _verified_blank_widget_boundary_words(
                table, words, plumb_page, native_page, text_elements, valid_tables)
            or (allow_boundary_words and _verified_empty_cell_boundary_words(
                table,words,plumb_page,native_page,text_elements))
        ):
            raise ValueError("Unresolved table candidate contains source PDF words")
    except (TypeError, AttributeError) as exc:
        raise ValueError("Cannot verify original PDF candidate bounds") from exc
    return PageElement(
        element_type=ElementType.VECTOR_REGION,
        bbox=BBox(*coords),
        unresolved_region={
            "version":1, "source":"original_pdf", "source_page":page_number,
            "detector":"pdfplumber_table_candidate",
            "candidate_index":candidate_index,
            "status":"PENDING_OCR_OR_VISUAL_ENRICHMENT",
            "structured_table_recovered":False,
        },
    )


@dataclass
class TocEntry:
    """One entry from the PDF Table of Contents."""
    level:      int     # 1 = top, 2 = sub-section, etc.
    title:      str
    page_number: int    # 1-based


@dataclass
class PageContent:
    """
    All extracted content for a single page.
    Produced by PDFProcessor and consumed by chunker.py.
    """
    page_number:   int          # 1-based
    width:         float        # page dimensions in points
    height:        float
    elements:      list[PageElement] = field(default_factory=list)
    needs_ocr:     bool          = False   # True → scanned / image-heavy
    is_blank:      bool          = False
    raw_text:      str           = ""      # concatenated text (filled after OCR)
    has_tables:    bool          = False
    has_images:    bool          = False
    error:         str           = ""      # non-empty if page processing failed


@dataclass
class DocumentStructure:
    """
    Full structural analysis of one PDF.
    Passed to chunker.py which uses toc + pages to build chunks.
    """
    file_path:   str
    file_name:   str
    doc_id:      str
    page_count:  int
    toc:         list[TocEntry]       = field(default_factory=list)
    pages:       list[PageContent]    = field(default_factory=list)
    has_toc:     bool                 = False
    error:       str                  = ""   # set if entire PDF failed to open


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

# Regex patterns that suggest a text block is a section heading
_HEADING_PATTERNS = [
    re.compile(r"^\d+(\.\d+)*\s+[A-Z]"),          # "1.2.3 HEADING"
    re.compile(r"^(SECTION|CHAPTER|ANNEX|APPENDIX|PART)\s+\w", re.I),
    re.compile(r"^[A-Z][A-Z\s]{4,40}$"),           # ALL CAPS SHORT LINE
    re.compile(r"^(Executive Summary|Introduction|Conclusion|References)", re.I),
]

def _form_widget_elements(page):
    """Project visible AcroForm button fields without inferring clinical meaning.

    Compare per-widget appearance and recorded field value. Preserve both
    when the state is unresolved. Flattened and XFA forms are not interpreted.
    """
    import json
    import math

    fitz = _fitz()
    result = []
    for widget in page.widgets():
        kind = widget.field_type
        if kind not in (fitz.PDF_WIDGET_TYPE_CHECKBOX, fitz.PDF_WIDGET_TYPE_RADIOBUTTON):
            continue
        flags_type, flags_value = page.parent.xref_get_key(widget.xref, "F")
        if flags_type not in ("int", "null"):
            raise ValueError("Invalid PDF widget visibility flags")
        if flags_type == "int" and int(flags_value) & (1 | 2 | 32):
            continue
        rect = widget.rect
        coords = tuple(float(v) for v in rect)
        if rect.is_empty or not all(math.isfinite(v) for v in coords):
            raise ValueError("Invalid PDF widget geometry")
        appearance_type, appearance_raw = page.parent.xref_get_key(widget.xref, "AS")
        appearance = (appearance_raw[1:] if appearance_type == "name"
                      and appearance_raw.startswith("/") else None)
        normal = (widget.button_states() or {}).get("normal") or []
        on_states = [v for v in normal if isinstance(v, str) and v != "Off"]
        value = widget.field_value
        value_type, value_raw = page.parent.xref_get_key(widget.xref, "V")
        parent_type, _ = page.parent.xref_get_key(widget.xref, "Parent")
        state = "UNRESOLVED"
        state_basis = "unresolved"
        if len(on_states) == 1 and "Off" in normal and isinstance(value, str):
            on = on_states[0]
            if appearance == on and value == on:
                state = "CHECKED"
                state_basis = "field_value_and_appearance"
            elif appearance == "Off" and (
                value == "Off" or
                (kind == fitz.PDF_WIDGET_TYPE_RADIOBUTTON and value and value != on)
            ):
                state = "UNCHECKED"
                state_basis = "field_value_and_appearance"
            elif (kind == fitz.PDF_WIDGET_TYPE_CHECKBOX and appearance == "Off"
                  and value == "" and value_type == "name" and value_raw == "/"
                  and parent_type == "null"):
                # Real standalone CIOMS widgets explicitly select their valid
                # Off normal appearance but store the empty PDF name as /V.
                # This records the visible mark, not an asserted clinical answer.
                # Do not generalize to absent/conflicting/inherited values.
                state = "UNCHECKED"
                state_basis = "off_appearance_explicit_empty_value"
        payload = {
            "type": "checkbox" if kind == fitz.PDF_WIDGET_TYPE_CHECKBOX else "radio_button",
            "state": state,
            "state_basis": state_basis,
            "field_name": widget.field_name,
            "field_label": widget.field_label,
            "recorded_field_value": value,
            "appearance_state": appearance,
            "normal_appearance_states": normal,
            "direct_value_type": value_type,
            "direct_value_raw": value_raw,
            "source_xref": widget.xref,
        }
        result.append(PageElement(
            element_type=ElementType.TEXT, bbox=BBox(*coords),
            text="PDF form widget " + json.dumps(payload, ensure_ascii=False,
                                                 separators=(",", ":"), allow_nan=False),
            semantic_role="form_widget", confidence=0.0 if state == "UNRESOLVED" else 1.0,
        ))
    return result


def _looks_like_heading(text: str, font_size: float, page_median_size: float) -> bool:
    """Heuristic: is this text block a section heading?"""
    t = text.strip()
    if not t or len(t) > 120:
        return False
    if font_size > page_median_size * 1.15:   # notably larger than body text
        return True
    for pat in _HEADING_PATTERNS:
        if pat.match(t):
            return True
    return False


def _median_font_size(blocks: list) -> float:
    """Compute median font size across all text spans on a page."""
    sizes = []
    for b in blocks:
        if b.get("type") != 0:   # 0 = text block
            continue
        for line in b.get("lines", []):
            for span in line.get("spans", []):
                s = span.get("size", 0)
                if s > 0:
                    sizes.append(s)
    if not sizes:
        return 12.0
    sizes.sort()
    return sizes[len(sizes) // 2]


def _clean_text(raw: str) -> str:
    """
    Remove ¶ markers, excessive whitespace, soft hyphens,
    control characters. Keep newlines between paragraphs.
    """
    if not raw:
        return ""
    # Remove paragraph/pilcrow markers
    text = raw.replace("¶", " ")
    # Remove soft hyphen (U+00AD)
    text = text.replace("\u00ad", "")
    # Collapse 3+ consecutive newlines → 2
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Remove control chars except \n \t
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", " ", text)
    # Collapse multiple spaces
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()


def _is_chart(img_bbox: BBox, text_elements: list[PageElement]) -> bool:
    """
    Heuristic: an image is likely a chart/graph if there are numeric
    text elements nearby (axis labels, legends).
    Charts often have very little standalone text compared to their area.
    """
    nearby_text = ""
    for el in text_elements:
        if el.bbox.overlaps(BBox(
            img_bbox.x0 - 20, img_bbox.y0 - 20,
            img_bbox.x1 + 20, img_bbox.y1 + 20,
        ), threshold=0.01):
            nearby_text += el.text

    # If there are numbers/% in nearby text → likely chart
    num_matches = len(re.findall(r"\d+[.,]?\d*\s*%?", nearby_text))
    return num_matches >= 3



def _is_nested_empty_table_artifact(table, cells, valid_tables, plumb_page,
                                    image_elements: list[PageElement]) -> bool:
    """Guarded classification of PDF line-work mistaken for a nested table.

    Never discard a region that contains text, overlaps an image, is not fully
    inside a valid extracted table, or exceeds the bounded tiny-region limit.
    The caller MUST preserve a PNG snapshot of classified vector geometry.
    """
    if not isinstance(cells, list):
        return False
    if any(str(cell).strip() for row in cells if row
           for cell in row if cell is not None):
        return False
    try:
        bbox = BBox(*(float(v) for v in table.bbox))
    except (TypeError, ValueError):
        return False
    if not 0 < bbox.area <= 2500:
        return False
    if any(el.bbox.overlaps(bbox) for el in image_elements):
        return False
    if not any(
        parent is not table
        and parent.bbox[0] <= bbox.x0 and parent.bbox[1] <= bbox.y0
        and parent.bbox[2] >= bbox.x1 and parent.bbox[3] >= bbox.y1
        and (parent.bbox[2]-parent.bbox[0]) *
            (parent.bbox[3]-parent.bbox[1]) >= 4 * bbox.area
        for parent in valid_tables
    ):
        return False
    # A successful table extraction in the parent does NOT license dropping
    # textual content from nested boxes. Require zero source PDF words.
    return not plumb_page.crop(tuple(table.bbox)).extract_words()


# ─────────────────────────────────────────────────────────────────────────────
# Main processor
# ─────────────────────────────────────────────────────────────────────────────

def validate_vector_outline_ocr(value):
    if value is None:
        return None
    if not isinstance(value,dict) or set(value)!={"min_curved_fill_paths","max_native_chars"}:
        raise ValueError("Invalid vector_outline_ocr settings")
    for key,lo,hi in (("min_curved_fill_paths",32,100000),("max_native_chars",0,10000)):
        if type(value[key]) is not int or not lo<=value[key]<=hi:
            raise ValueError("Invalid vector_outline_ocr."+key)
    return dict(value)


def vector_outline_candidate(page,page_number,native_text_len,settings,candidate_index):
    """Flag low-native-text pages with numerous filled curved paths.

    PDF fonts converted to outlines may not appear in text/image inventories.
    Do not guess which paths represent text. Retain the whole original page
    as pending visual OCR, with no generated text or numeric interpretation.
    Native text remains intact; downstream OCR reconciliation is required.
    """
    if not settings or native_text_len>settings["max_native_chars"]:
        return None
    paths=page.get_cdrawings()
    curved=sum(path.get("type") in ("f","fs") and
               any(item[0]=="c" for item in path["items"]) for path in paths)
    if curved<settings["min_curved_fill_paths"]:
        return None
    return PageElement(ElementType.VECTOR_REGION,BBox(0,0,float(page.rect.width),float(page.rect.height)),
        unresolved_region={"version":1,"source":"original_pdf","source_page":page_number,
            "detector":"vector_outline_density_v1","candidate_index":candidate_index,
            "status":"PENDING_OCR_OR_VISUAL_ENRICHMENT","structured_table_recovered":False})


def table_detector_page(plumb_page):
    """Exclude only unpainted-rule white fill rectangles from grid detection.

    Black/colored/stroked rules are retained. White shapes over another
    filled shape or image may contribute actual visible structure; keep
    them. FilteredPage retains the exact source characters and all other
    objects. The original page remains available for evidence and rendering.
    """
    def white_fill(obj):
        color=obj.get("non_stroking_color")
        return (obj.get("object_type")=="rect" and obj.get("fill") is True
                and obj.get("stroke") is False
                and (color==1 or color==(1,) or color==(1,1,1)))
    def overlaps(a,b):
        return (max(a["x0"],b["x0"])<min(a["x1"],b["x1"])
                and max(a["top"],b["top"])<min(a["bottom"],b["bottom"]))
    rects=plumb_page.rects
    candidates=[r for r in rects if white_fill(r)]
    if not candidates:
        return plumb_page
    backgrounds=[r for r in rects if r.get("fill") and not white_fill(r)]
    backgrounds.extend(plumb_page.images)
    backgrounds.extend(c for c in plumb_page.curves if c.get("fill"))
    excluded={id(r) for r in candidates if not any(overlaps(r,b) for b in backgrounds)}
    if not excluded:
        return plumb_page
    return plumb_page.filter(lambda obj: id(obj) not in excluded)


class PDFProcessor:
    """
    Analyses a single PDF file and returns a DocumentStructure.

    Usage:
        proc   = PDFProcessor("path/to/doc.pdf", doc_id="abc123", file_name="doc.pdf")
        struct = proc.process()
        # struct.toc  → list of TocEntry
        # struct.pages → list of PageContent
    """

    def __init__(
        self,
        file_path: str,
        doc_id:    str,
        file_name: str,
        *,
        strict: bool = False,
        max_render_pixels: int | None = None,
        capture_rich_text: bool = False,
        approved_image_assets: dict | None = None,
        capture_table_structure: bool = False,
        max_table_source_json_bytes: int = 8_000_000,
        preserve_uninterpreted_visuals: bool = False,
        max_visual_regions_per_page: int = 256,
        empty_table_policy: str = "fail",
        empty_table_boundary_word_evidence: bool = False,
        profile_page_timings: bool = False,
        experimental_table_prepass: bool = False,
        recover_open_grid_body: bool = False,
        capture_form_widgets: bool = False,
        capture_open_sided_evidence: bool = False,
        open_sided_key_column: int | None = None,
        table_cell_x_tolerance: float | None = None,
        table_symbol_maps: dict | None = None,
        table_ignore_white_fill_edges: bool = False,
        vector_outline_ocr: dict | None = None,
        numeric_ruled_tables: dict | None = None,
    ):
        if type(experimental_table_prepass) is not bool:
            raise ValueError("experimental_table_prepass must be a boolean")
        self.experimental_table_prepass = experimental_table_prepass
        self.table_prepass_stats = {}
        if type(recover_open_grid_body) is not bool:
            raise ValueError("recover_open_grid_body must be boolean")
        if recover_open_grid_body and not (strict and capture_table_structure and preserve_uninterpreted_visuals):
            raise ValueError("Physical grid recovery requires strict structured native preservation")
        self.recover_open_grid_body = recover_open_grid_body
        self.open_grid_stats = {}
        if type(capture_open_sided_evidence) is not bool:
            raise ValueError("capture_open_sided_evidence must be boolean")
        if capture_open_sided_evidence and not (strict and capture_table_structure and preserve_uninterpreted_visuals):
            raise ValueError("Open-sided evidence requires strict structured native preservation")
        self.capture_open_sided_evidence = capture_open_sided_evidence
        if open_sided_key_column is not None:
            from open_sided_grid import validate_key_column
            validate_key_column(open_sided_key_column)
            if not capture_open_sided_evidence or recover_open_grid_body:
                raise ValueError("Keyed open-sided grid requires physical evidence without competing body recovery")
        self.open_sided_key_column=open_sided_key_column
        self.open_sided_keyed_stats={}
        if table_cell_x_tolerance is not None:
            from table_extractor import validate_cell_text_tolerance
            validate_cell_text_tolerance(table_cell_x_tolerance)
            if not (strict and capture_table_structure):
                raise ValueError("Table cell spacing requires strict structured extraction")
        self.table_cell_x_tolerance = table_cell_x_tolerance
        if table_symbol_maps is not None:
            from table_extractor import validate_table_symbol_maps
            validate_table_symbol_maps(table_symbol_maps)
            if table_symbol_maps and not (strict and capture_table_structure):
                raise ValueError("Symbol mapping requires strict structured extraction")
        self.table_symbol_maps=table_symbol_maps or {}
        if type(table_ignore_white_fill_edges) is not bool or (
                table_ignore_white_fill_edges and not (strict and capture_table_structure)):
            raise ValueError("White fill edge filtering requires strict structured extraction")
        self.table_ignore_white_fill_edges=table_ignore_white_fill_edges
        from numeric_ruled_tables import settings as numeric_settings
        self.numeric_ruled_tables=numeric_settings(numeric_ruled_tables)
        if self.numeric_ruled_tables and not (strict and capture_table_structure and table_cell_x_tolerance is not None):
            raise ValueError("Numeric ruled table recovery requires strict structured cell extraction")
        self.vector_outline_ocr=validate_vector_outline_ocr(vector_outline_ocr)
        if self.vector_outline_ocr and not (strict and preserve_uninterpreted_visuals):
            raise ValueError("Vector outline OCR evidence requires strict native preservation")
        self.strict = strict
        self.capture_rich_text = capture_rich_text
        if type(capture_form_widgets) is not bool:
            raise ValueError("capture_form_widgets must be boolean")
        self.capture_form_widgets = capture_form_widgets
        self.approved_image_assets = approved_image_assets or {}
        self.capture_table_structure = capture_table_structure
        self.max_table_source_json_bytes = max_table_source_json_bytes
        self.preserve_uninterpreted_visuals = preserve_uninterpreted_visuals
        self.max_visual_regions_per_page = max_visual_regions_per_page
        if empty_table_policy not in ("fail", "preserve_defer"):
            raise ValueError("Unsupported empty_table_policy")
        if empty_table_policy=="preserve_defer" and not preserve_uninterpreted_visuals:
            raise ValueError("empty_table_policy=preserve_defer requires source preservation")
        self.empty_table_policy = empty_table_policy
        if type(empty_table_boundary_word_evidence) is not bool:
            raise ValueError("empty_table_boundary_word_evidence must be boolean")
        if empty_table_boundary_word_evidence and not (strict and capture_table_structure
                and preserve_uninterpreted_visuals and empty_table_policy=="preserve_defer"):
            raise ValueError("Boundary word evidence requires strict native structured preservation")
        self.empty_table_boundary_word_evidence=empty_table_boundary_word_evidence
        if type(profile_page_timings) is not bool:
            raise ValueError("profile_page_timings must be a boolean")
        self.profile_page_timings = profile_page_timings
        self.profiled_table_detection_seconds = 0.0
        self.profiled_table_extraction_seconds = 0.0
        self.profiled_pages = 0
        self._image_digest_cache: dict[int, tuple[str, int]] = {}
        self.max_render_pixels = max_render_pixels
        self.file_path = file_path
        self.doc_id    = doc_id
        self.file_name = file_name
        self.dlog      = DocLogger(file_name, doc_id, "epod.pdf_processor")

    # ── Public ───────────────────────────────────────────────────────────────

    def process(self) -> DocumentStructure:
        """
        Full analysis of the PDF.
        Returns DocumentStructure even on failure (with .error set).
        """
        fitz = _fitz()
        struct = DocumentStructure(
            file_path=self.file_path,
            file_name=self.file_name,
            doc_id=self.doc_id,
            page_count=0,
        )

        try:
            doc = fitz.open(self.file_path)
        except fitz.FileDataError as e:
            struct.error = f"Cannot open PDF (corrupt?): {e}"
            self.dlog.error(struct.error)
            return struct
        except Exception as e:
            struct.error = f"Unexpected open error: {e}"
            self.dlog.error(struct.error, exc_info=True)
            return struct

        # Password-protected check
        if doc.is_encrypted:
            struct.error = "PDF is password-protected — cannot process"
            self.dlog.error(struct.error)
            doc.close()
            return struct

        struct.page_count = doc.page_count
        self.dlog.info(f"Opened — {doc.page_count} pages")

        # ── Table of Contents ────────────────────────────────────────────────
        struct.toc    = self._extract_toc(doc)
        struct.has_toc = len(struct.toc) > 0
        if struct.has_toc:
            self.dlog.info(f"TOC found — {len(struct.toc)} entries (section-level chunking)")
        else:
            self.dlog.info("No TOC — will use page-level chunking fallback")


        # For large docs (6500+ pages), reload page object every 500 pages to
        # flush PyMuPDF C-heap page cache and prevent OOM accumulation.# ── Page-by-page analysis ────────────────────────────────────────────
        for page_num in range(doc.page_count):
            page_content = self._process_page(doc, page_num)
            struct.pages.append(page_content)

            if (page_num + 1) % 100 == 0:
                self.dlog.info(
                    f"  Pages analysed: {page_num + 1}/{doc.page_count}",
                    extra={"page": page_num + 1}
                )
        # Memory flush for very large docs
            if (page_num + 1) % 500 == 0 and doc.page_count > 1000:
                try:
                    doc.reload_page(doc[page_num])
                except Exception:
                    pass   # non-fatal — just a memory hint

        doc.close()
        ocr_count   = sum(1 for p in struct.pages if p.needs_ocr)
        table_count = sum(1 for p in struct.pages if p.has_tables)
        blank_count = sum(1 for p in struct.pages if p.is_blank)
        error_count = sum(1 for p in struct.pages if p.error)

        self.dlog.info(
            f"Analysis complete — "
            f"OCR needed: {ocr_count}  "
            f"Tables: {table_count}  "
            f"Blank: {blank_count}  "
            f"Page errors: {error_count}"
        )
        return struct

    # ── TOC extraction ────────────────────────────────────────────────────────

    def _extract_toc(self, doc) -> list[TocEntry]:
        """
        Extract PDF bookmark/outline tree as TocEntry list.
        Falls back to heuristic heading detection if no bookmarks found.
        """
        entries = []
        try:
            raw_toc = doc.get_toc(simple=False)   # [[level, title, page, dest], ...]
            for item in raw_toc:
                level = item[0]
                title = _clean_text(str(item[1]))
                page  = int(item[2])
                if title and page > 0:
                    entries.append(TocEntry(level=level, title=title, page_number=page))
        except Exception as e:
            self.dlog.warning(f"TOC extraction failed: {e}")

        return entries

    # ── Single page ───────────────────────────────────────────────────────────

    def iter_page_batches(
        self,
        batch_pages: int = 32,
        completed_pages: set[int] | None = None,
        *,
        max_window_raster_bytes: int = 160_000_000,
        page_observer=None,
    ):
        """Stream bounded page windows, including image-memory backpressure.

        Two PDF handles are opened ONCE for the document. PyMuPDF and
        pdfplumber page objects stay on the calling thread; each page's
        pdfplumber cache is closed immediately. Yielding pauses parsing
        while OCR/table calls and the durable DB checkpoint finish.
        """
        if type(batch_pages) is not int or not 1 <= batch_pages <= 128:
            raise ValueError("batch_pages must be 1..128")
        if (type(max_window_raster_bytes) is not int
                or not 10_000_000 <= max_window_raster_bytes <= 1_000_000_000):
            raise ValueError("max_window_raster_bytes must be 10MB..1GB")
        fitz = _fitz()
        pdfplumber = _pdfplumber()
        completed = completed_pages or set()
        with fitz.open(self.file_path) as doc, pdfplumber.open(self.file_path) as plumb_doc:
            if doc.is_encrypted:
                raise ValueError("Password-protected PDF cannot be staged")
            toc = self._extract_toc(doc)
            count = doc.page_count
            pages = []
            raster_bytes = 0

            def window_result(items):
                return DocumentStructure(
                    file_path=self.file_path,
                    file_name=self.file_name,
                    doc_id=self.doc_id,
                    page_count=count,
                    toc=toc,
                    has_toc=bool(toc),
                    pages=items,
                )

            for i in range(count):
                # Evidence is independent of native checkpoint reuse. The
                # observer runs on the same process-local PDF handle and may
                # fail the document before publishing incomplete evidence.
                if page_observer is not None:
                    page_observer(doc,i+1)
                if i + 1 in completed:
                    continue
                plumb_page = plumb_doc.pages[i]
                try:
                    page = self._process_page(doc, i, plumb_page=plumb_page)
                finally:
                    if hasattr(plumb_page, "close"):
                        plumb_page.close()
                page_bytes = sum(
                    len(element.image_bytes) for element in page.elements
                )
                if page_bytes > max_window_raster_bytes:
                    # The page is explicitly recorded as failed. No silent
                    # image downsampling that may erase microscopic labels.
                    page.error = (
                        "PAGE_RASTER_BUDGET_EXCEEDED: raster bytes "
                        f"{page_bytes} > {max_window_raster_bytes}"
                    )
                    page.elements.clear()
                    page_bytes = 0
                if pages and (
                    len(pages) >= batch_pages
                    or raster_bytes + page_bytes > max_window_raster_bytes
                ):
                    yield window_result(pages)
                    pages = []
                    raster_bytes = 0
                pages.append(page)
                raster_bytes += page_bytes
            if pages:
                yield window_result(pages)

    def _process_page(self, doc, page_num: int, *, plumb_page=None) -> PageContent:
        """
        Analyse one page. Returns PageContent.
        Never raises — all errors are caught and stored in PageContent.error.
        """
        page_1based = page_num + 1
        try:
            page = doc[page_num]
            return self._analyse_page(page, page_1based, plumb_page=plumb_page)
        except Exception as e:
            self.dlog.error(
                f"Page {page_1based} failed: {e}",
                exc_info=True,
                extra={"page": page_1based}
            )
            return PageContent(
                page_number=page_1based,
                width=0, height=0,
                error=str(e),
            )

    def _analyse_page(self, page, page_number: int, *, plumb_page=None) -> PageContent:
        """Core per-page analysis — text, images, tables, reading order."""
        fitz = _fitz()
        rect   = page.rect
        width, height = rect.width, rect.height

        pc = PageContent(
            page_number=page_number,
            width=width,
            height=height,
        )
        pc.rotation = int(page.rotation)
        if self.capture_open_sided_evidence and plumb_page is None:
            raise ValueError("Open-sided evidence requires the staged pdfplumber page")
        # Fail a pathological render before allocating a multi-GB pixmap.
        if self.max_render_pixels is not None and not self.preserve_uninterpreted_visuals:
            scale = OCR_RENDER_DPI / 72.0
            pixels = int(width * scale) * int(height * scale)
            if pixels > self.max_render_pixels:
                raise RuntimeError(
                    f"Page {page_number} requires {pixels} render pixels, "
                    f"max_render_pixels={self.max_render_pixels}"
                )

        # ── 1. Extract raw text dict (blocks with bboxes + font info) ────────
        try:
            text_dict = page.get_text("dict", flags=fitz.TEXT_PRESERVE_WHITESPACE)
            blocks    = text_dict.get("blocks", [])
        except Exception as e:
            pc.error = f"get_text failed: {e}"
            return pc

        median_size = _median_font_size(blocks)

        # ── 2. Text elements ─────────────────────────────────────────────────
        text_elements: list[PageElement] = []
        all_text_parts = []

        for block in blocks:
            if block.get("type") != 0:   # skip image blocks here (handled below)
                continue
            b = block.get("bbox", (0, 0, 0, 0))
            bbox = BBox(b[0], b[1], b[2], b[3])

            # Capture typography in the SAME native text pass; no extra PDF I/O.
            # Legacy runs remain empty unless capture_rich_text is explicitly enabled.
            block_text = ""
            rich_runs = []
            largest_font = 0.0
            if self.capture_rich_text:
                from rich_document import native_run
            for line_index, line in enumerate(block.get("lines", [])):
                for span in line.get("spans", []):
                    block_text += span.get("text", "")
                    if self.capture_rich_text:
                        rich_runs.append(native_run(span, line_index))
                        largest_font = max(largest_font, float(span.get("size") or 0))
                block_text += "\n"

            block_text = _clean_text(block_text)
            if not block_text:
                continue

            all_text_parts.append(block_text)

            el = PageElement(
                element_type=ElementType.TEXT,
                bbox=bbox,
                text=block_text,
                runs=rich_runs,
            )
            if rich_runs and _looks_like_heading(block_text, largest_font, median_size):
                el.semantic_role = "heading"  # heuristic, not a PDF semantic tag
                el.heading_level = 1 if largest_font >= median_size * 1.5 else 2
            text_elements.append(el)

        # ── 3. Image elements ────────────────────────────────────────────────
        image_elements: list[PageElement] = []
        try:
            if self.preserve_uninterpreted_visuals:
                image_elements = self._preserve_visuals(page, page_number)
                img_list = []  # No expensive rasterization before the OCR stage
            else:
                img_list = page.get_images(full=True)
        except Exception as e:
            if self.strict:
                raise RuntimeError(f"Image inventory failed p{page_number}: {e}") from e
            img_list = []

        for img_info in img_list:
            xref = img_info[0]
            pix  = None
            try:
                rects = page.get_image_rects(img_info)
                if not rects:
                    # Image exists in xref table but has no renderable location
                    # on this page (e.g. shared resource, form XObject, etc.)
                    self.dlog.debug(
                        f"Page {page_number}: xref={xref} has no rects — skipped"
                    )
                    continue

                ib   = rects[0]
                bbox = BBox(ib.x0, ib.y0, ib.x1, ib.y1)

                # An explicitly reviewed original source image is matched
                # BEFORE creating a costly 200-DPI OCR raster. Never approve
                # images heuristically by size, page coordinates or logo name.
                if self.approved_image_assets:
                    from approved_images import approved_source_image
                    approval = approved_source_image(
                        page.parent, xref, img_info,
                        self.approved_image_assets, self._image_digest_cache,
                    )
                    if approval:
                        image_elements.append(PageElement(
                            element_type=ElementType.IMAGE,
                            bbox=bbox,
                            text=approval["text"],
                            approved_asset=approval,
                        ))
                        continue

                # The pre-existing small-image policy remains unchanged for
                # non-approved inputs. Unrecognized substantial images must
                # still pass normal OCR/review quality gates.
                if bbox.area < 2500:
                    continue

                # Render image region to PNG bytes for downstream OCR
                clip    = fitz.Rect(ib.x0, ib.y0, ib.x1, ib.y1)
                mat     = fitz.Matrix(OCR_RENDER_DPI / 72, OCR_RENDER_DPI / 72)
                pix     = page.get_pixmap(matrix=mat, clip=clip, alpha=False)
                img_png = pix.tobytes("png")

                # Classify as chart or image
                el_type = ElementType.CHART if _is_chart(bbox, text_elements) \
                          else ElementType.IMAGE
                el = PageElement(
                    element_type=el_type,
                    bbox=bbox,
                    image_bytes=img_png,
                )
                image_elements.append(el)

            except (IndexError, ValueError) as e:
                # IndexError: PyMuPDF internal get_image_rects edge case
                # ValueError: malformed rect / zero-size image
                self.dlog.debug(
                    f"Page {page_number}: image geometry error xref={xref}: {e}"
                )
                if self.strict:
                    raise RuntimeError(
                        f"Image geometry failed p{page_number} xref={xref}: {e}"
                    ) from e
                continue
            except Exception as e:
                self.dlog.debug(
                    f"Page {page_number}: image extract error xref={xref}: {e}"
                )
                if self.strict:
                    raise RuntimeError(
                        f"Image extract failed p{page_number} xref={xref}: {e}"
                    ) from e
                continue
            finally:
                # Explicitly free C-heap pixmap memory — critical for 6500+ page
                # docs where PyMuPDF's C allocator won't release until doc.close()
                if pix is not None:
                    pix = None

        # ── 4. Scanned page detection ────────────────────────────────────────
        #    If native text is almost zero but images exist → needs full OCR
        native_text_len = sum(len(e.text) for e in text_elements)
        if (not self.preserve_uninterpreted_visuals
                and native_text_len < SCANNED_PAGE_TEXT_THRESHOLD and image_elements):
            pc.needs_ocr = True
            # Render entire page for OCR (not just individual images)
            pix = None
            try:
                mat     = fitz.Matrix(OCR_RENDER_DPI / 72, OCR_RENDER_DPI / 72)
                pix     = page.get_pixmap(matrix=mat, alpha=False)
                img_png = pix.tobytes("png")
                # Add as a single IMAGE element covering the whole page
                whole_page_el = PageElement(
                    element_type=ElementType.IMAGE,
                    bbox=BBox(0, 0, width, height),
                    image_bytes=img_png,
                )
                image_elements = [whole_page_el]   # replace partial images
            except Exception as e:
                self.dlog.warning(f"Page {page_number}: full-page render failed: {e}")
                if self.strict:
                    raise RuntimeError(
                        f"Full-page OCR render failed p{page_number}: {e}"
                    ) from e
            finally:
                pix = None   # free C-heap memory immediately

        # ── 5. Table geometry and lossless cells ───────────────────────────
        # The opt-in staged path already owns a live pdfplumber page.
        # Extract each native table ONCE here, preserving small regulatory
        # tables, the exact source bbox, and raw cell content. No second
        # pdfplumber open / find_tables during later OCR-table assembly.
        staged_table_results = None
        physical_body = None
        vector_elements: list[PageElement] = []
        if self.strict and plumb_page is not None:
            from table_extractor import TableExtractor
            extractor = TableExtractor(self.file_path, summarise=False)
            if self.profile_page_timings:
                from time import perf_counter
                started=perf_counter()
            detector_page=table_detector_page(plumb_page) if self.table_ignore_white_fill_edges else plumb_page
            if self.experimental_table_prepass:
                from native_table_prepass import detect_tables
                detected, reason = detect_tables(detector_page, TABLE_SETTINGS)
                self.table_prepass_stats[reason] = self.table_prepass_stats.get(reason, 0) + 1
            else:
                detected = detector_page.find_tables(TABLE_SETTINGS)
            if self.numeric_ruled_tables and not page.rotation and page.cropbox==page.mediabox:
                from numeric_ruled_tables import recover
                detected=list(detected)+recover(detector_page,self.numeric_ruled_tables,detected,
                                                x_tolerance=self.table_cell_x_tolerance)
            if self.profile_page_timings:
                self.profiled_table_detection_seconds += perf_counter()-started
                started=perf_counter()
            from table_extractor import extract_source_cells
            candidates = [
                (idx, table, extract_source_cells(table,self.table_cell_x_tolerance))
                for idx, table in enumerate(detected)
            ]
            assessed = [
                (idx, table, raw, extractor._process_table(
                    raw, page_number, idx, "", allow_short=True,
                    preserve_source=self.capture_table_structure))
                for idx, table, raw in candidates
            ]
            if self.profile_page_timings:
                self.profiled_table_extraction_seconds += perf_counter()-started
                self.profiled_pages += 1
            valid_tables = [table for _, table, _, result in assessed
                            if result is not None]
            staged_table_results = []
            for idx, table, raw, result in assessed:
                if result is None:
                    if (self.empty_table_policy=="preserve_defer"
                            and self.preserve_uninterpreted_visuals):
                        # Retain exact source page/geometry, not inferred cells.
                        # Independently recovered tables still pass unchanged.
                        try:
                            region=_preserve_empty_table_candidate(
                                table, raw, plumb_page, page_number,
                                self.max_visual_regions_per_page,
                                len(vector_elements),
                                candidate_index=idx, native_page=page,
                                text_elements=text_elements, valid_tables=valid_tables,
                                allow_boundary_words=self.empty_table_boundary_word_evidence,
                            )
                        except ValueError as exc:
                            raise RuntimeError(
                                f"Unresolved table candidate p{page_number} index {idx}: {exc}"
                            ) from exc
                        vector_elements.append(region)
                        continue
                    if not _is_nested_empty_table_artifact(
                        table, raw, valid_tables, plumb_page, image_elements
                    ):
                        raise RuntimeError(
                            f"Table {idx} page {page_number} has no recoverable cells"
                        )
                    # Legacy strict behavior unchanged by default.
                    if len(vector_elements) >= 8:
                        raise RuntimeError(
                            f"Too many unclassified vector regions p{page_number}"
                        )
                    png = page.get_pixmap(
                        matrix=fitz.Matrix(2, 2),
                        clip=fitz.Rect(*table.bbox),
                        alpha=False,
                    ).tobytes("png")
                    if sum(len(x.vector_png) for x in vector_elements) + len(png) > 256_000:
                        raise RuntimeError(
                            f"Vector preview page budget exceeded p{page_number}"
                        )
                    if not 0 < len(png) <= 128_000:
                        raise RuntimeError(
                            f"Vector region p{page_number} PNG budget exceeded"
                        )
                    vector_elements.append(PageElement(
                        element_type=ElementType.VECTOR_REGION,
                        bbox=BBox(*table.bbox), vector_png=png,
                    ))
                    continue
                result.bbox = tuple(table.bbox)
                if self.capture_table_structure:
                    from table_extractor import build_source_table, normalized_source_cells
                    source_table=build_source_table(
                        raw, table,
                        max_json_bytes=self.max_table_source_json_bytes,
                        symbol_maps=self.table_symbol_maps,
                    )
                    display=normalized_source_cells(source_table)
                    if display!=raw:
                        result=extractor._process_table(display,page_number,idx,"",
                            allow_short=True,preserve_source=True)
                        if result is None:
                            raise ValueError("Symbol normalization lost a nonempty table")
                        result.bbox=tuple(table.bbox)
                    result.source_table=source_table
                staged_table_results.append(result)
            if self.recover_open_grid_body and detected:
                status="NOT_SINGLE_VALID_GRID"
                if len(detected)==len(staged_table_results)==1 and not page.rotation and page.cropbox==page.mediabox:
                    from open_grid_recovery import recover_open_grid
                    status,physical_body=recover_open_grid(
                        plumb_page,detected,max_json_bytes=self.max_table_source_json_bytes)
                self.open_grid_stats[status]=self.open_grid_stats.get(status,0)+1
            # Retain original source bands even when promotion fails.
            if self.capture_open_sided_evidence and not page.rotation and page.cropbox==page.mediabox:
                if list(plumb_page.bbox)==[0,0,width,height]:
                    from open_sided_grid import recover_open_sided_grid
                    status,candidate=recover_open_sided_grid(plumb_page)
                    if candidate is not None:
                        pc.open_sided_candidate=candidate
                    if self.open_sided_key_column is not None:
                        if candidate is not None:
                            from open_sided_grid import keyed_source_grid, replaceable_detected_grids
                            grid=keyed_source_grid(candidate,self.open_sided_key_column,
                                                   max_json_bytes=self.max_table_source_json_bytes)
                            indices=replaceable_detected_grids(candidate,staged_table_results,plumb_page)
                            if grid is None:
                                status="AMBIGUOUS_KEYED_BANDS"
                            elif indices is None or any(BBox(*candidate["bbox"]).overlaps(v.bbox)
                                                        for v in vector_elements):
                                status="COMPETING_TABLE_REGION"
                            else:
                                result=extractor._process_table(grid["source_cells"],page_number,
                                    len(staged_table_results),"",allow_short=True,preserve_source=True)
                                if result is None:
                                    raise ValueError("Recovered keyed grid has no text")
                                result.bbox=tuple(candidate["bbox"])
                                result.source_table=grid
                                staged_table_results=[r for i,r in enumerate(staged_table_results)
                                                      if i not in indices]+[result]
                                status="KEYED_PHYSICAL_GRID"
                        self.open_sided_keyed_stats[status]=self.open_sided_keyed_stats.get(status,0)+1
            table_bboxes = [BBox(*result.bbox) for result in staged_table_results]
        else:
            table_bboxes = self._detect_table_regions(page, plumb_page=plumb_page)
        table_elements: list[PageElement] = []
        for tb in table_bboxes:
            el = PageElement(
                element_type=ElementType.TABLE,
                bbox=tb,
            )
            if physical_body is not None:
                el.physical_table_body=physical_body
            table_elements.append(el)

        if self.vector_outline_ocr:
            outline=vector_outline_candidate(page,page_number,native_text_len,
                                              self.vector_outline_ocr,len(vector_elements))
            if outline is not None:
                vector_elements.append(outline)

        # ── 6. Blank page check ──────────────────────────────────────────────
        all_elements = text_elements + image_elements + table_elements + vector_elements
        if self.capture_form_widgets and page.first_widget is not None:
            all_elements.extend(_form_widget_elements(page))
        if not all_elements:
            pc.is_blank = True
            return pc

        # ── 7. Reading order sort (top-to-bottom, then left-to-right) ────────
        #    Two-column detection: if median x of elements < page_width/2 and
        #    there's content with median x > page_width/2 → sort by column first
        all_elements = self._sort_reading_order(all_elements, width)
        for i, el in enumerate(all_elements):
            el.reading_order = i

        # ── 8. Assemble PageContent ──────────────────────────────────────────
        pc.elements   = all_elements
        pc.has_tables = len(table_elements) > 0
        if staged_table_results is not None:
            pc.staged_table_results = staged_table_results
        pc.has_images = len(image_elements) > 0 or bool(vector_elements)

        # raw_text = joined text from TEXT elements in reading order
        # (image/table .text filled later by vision_ocr + table_extractor)
        text_parts = [
            e.text for e in all_elements
            if e.element_type == ElementType.TEXT and e.text
        ]
        pc.raw_text = "\n".join(text_parts)

        return pc

    # ── Table region detection ────────────────────────────────────────────────

    def _preserve_visuals(self, page, page_number: int) -> list[PageElement]:
        """Retain source image references without rendering or OCR.

        Adjacent, aligned strips of the same pixel density become ONE
        figure candidate, retaining every original XREF and bbox. These
        are *not* assumed to have been interpreted or transcribed.
        Source PDF hash is captured by page_stage's document version.
        """
        import math
        from figure_recovery import FigureSettings, _adjacent
        limit = self.max_visual_regions_per_page
        if type(limit) is not int or not 2 <= limit <= 1024:
            raise ValueError("Invalid max_visual_regions_per_page")
        raw = page.get_image_info(xrefs=True)
        if len(raw) > limit:
            logger.info("Complex visual inventory page=%s occurrences=%s soft_threshold=%s; preserving all fragments",
                        page_number,len(raw),limit)
        infos = []
        for item in raw:
            coords = item.get("bbox", ())
            if len(coords) != 4 or not all(math.isfinite(float(x)) for x in coords):
                raise ValueError(f"Invalid image bounding box on page {page_number}")
            bbox = [float(x) for x in coords]
            if bbox[0] >= bbox[2] or bbox[1] >= bbox[3]:
                raise ValueError(f"Degenerate image bounding box on page {page_number}")
            width = int(item.get("width") or 0)
            height = int(item.get("height") or 0)
            if width <= 0 or height <= 0:
                raise ValueError(f"Invalid image dimensions on page {page_number}")
            infos.append({
                "xref": int(item.get("xref") or 0),  # zero: inline image; PDF still authoritative
                "bbox": bbox,
                "pixel_width": width,
                "pixel_height": height,
            })
        infos.sort(key=lambda row: (row["bbox"][1], row["bbox"][0], row["xref"]))
        grouping = FigureSettings(max_page_images=limit,
                                  max_fragments=min(limit, 32)).validate()
        groups = []
        current = []
        for item in infos:
            if (current and len(current) < grouping.max_fragments
                    and current[-1]["xref"] > 0 and item["xref"] > 0
                    and _adjacent(current[-1], item, grouping)):
                current.append(item)
            else:
                if current:
                    groups.append(current)
                current = [item]
        if current:
            groups.append(current)
        result = []
        for group in groups:
            bounds = [
                min(row["bbox"][0] for row in group),
                min(row["bbox"][1] for row in group),
                max(row["bbox"][2] for row in group),
                max(row["bbox"][3] for row in group),
            ]
            result.append(PageElement(
                element_type=ElementType.IMAGE,
                bbox=BBox(*bounds),
                visual_asset={
                    "version": 1,
                    "source": "original_pdf",
                    "source_page": page_number,
                    "status": "PENDING_OCR_OR_VISUAL_ENRICHMENT",
                    "numeric_interpretation": "NOT_PERFORMED",
                    "group_type": "contiguous_image_strips" if len(group) > 1 else "single_image",
                    "fragment_count": len(group),
                    "fragments": group,
                },
            ))
        return result

    def _detect_table_regions(self, page, *, plumb_page=None) -> list[BBox]:
        """Find native table bounding boxes while reusing a caller-owned
        pdfplumber page when available. The legacy route still works.
        """
        bboxes = []
        try:
            if plumb_page is None:
                with _pdfplumber().open(self.file_path) as plumb_doc:
                    if page.number >= len(plumb_doc.pages):
                        raise ValueError("Table page index outside PDF")
                    tables = plumb_doc.pages[page.number].find_tables(TABLE_SETTINGS)
                    bboxes = [BBox(*tbl.bbox) for tbl in tables]
            else:
                tables = plumb_page.find_tables(TABLE_SETTINGS)
                bboxes = [BBox(*tbl.bbox) for tbl in tables]
        except Exception as e:
            if self.strict:
                raise RuntimeError(f"Table detection failed page {page.number + 1}: {e}") from e
            self.dlog.debug(f"Table detection failed page {page.number + 1}: {e}")
        return bboxes

    # ── Reading order ──────────────────────────────────────────────────────────

    def _sort_reading_order(
        self,
        elements: list[PageElement],
        page_width: float,
    ) -> list[PageElement]:
        """
        Sort elements into natural reading order.

        Single-column: sort by y0 (top), break ties by x0.
        Two-column:    bucket into left/right column first, then sort by y0 within each.
        """
        if not elements:
            return elements

        # Detect two-column layout:
        # If > 30% of elements have x_centre < page_width/2 AND
        #    > 30% have x_centre > page_width/2  →  two-column
        mid = page_width / 2
        left_count  = sum(1 for e in elements if (e.bbox.x0 + e.bbox.x1) / 2 < mid)
        right_count = sum(1 for e in elements if (e.bbox.x0 + e.bbox.x1) / 2 >= mid)
        total = len(elements)

        is_two_col = (
            total >= 4
            and left_count / total > 0.25
            and right_count / total > 0.25
        )

        if is_two_col:
            left  = [e for e in elements if (e.bbox.x0 + e.bbox.x1) / 2 < mid]
            right = [e for e in elements if (e.bbox.x0 + e.bbox.x1) / 2 >= mid]
            left.sort(key=lambda e: (e.bbox.y0, e.bbox.x0))
            right.sort(key=lambda e: (e.bbox.y0, e.bbox.x0))
            # Interleave: pair rows at similar y positions
            return self._interleave_columns(left, right)
        else:
            elements.sort(key=lambda e: (round(e.bbox.y0 / 5) * 5, e.bbox.x0))
            return elements

    @staticmethod
    def _interleave_columns(
        left: list[PageElement],
        right: list[PageElement],
    ) -> list[PageElement]:
        """
        Merge left and right column elements in y-order.
        Elements at similar y positions are output left-then-right.
        """
        result = []
        li, ri = 0, 0
        while li < len(left) and ri < len(right):
            le, re = left[li], right[ri]
            # Elements within 10 pts vertically are on the "same row"
            if abs(le.bbox.y0 - re.bbox.y0) < 10:
                result.append(le); li += 1
                result.append(re); ri += 1
            elif le.bbox.y0 < re.bbox.y0:
                result.append(le); li += 1
            else:
                result.append(re); ri += 1
        result.extend(left[li:])
        result.extend(right[ri:])
        return result


# ─────────────────────────────────────────────────────────────────────────────
# Convenience function used by main.py
# ─────────────────────────────────────────────────────────────────────────────

def process_pdf(
    file_path: str,
    doc_id:    str,
    file_name: str,
) -> DocumentStructure:
    """
    Top-level entry point for the pipeline.
    Returns DocumentStructure (never raises).
    """
    try:
        proc = PDFProcessor(file_path, doc_id, file_name)
        return proc.process()
    except Exception as e:
        logger.error(f"process_pdf fatal error {file_name}: {e}", exc_info=True)
        return DocumentStructure(
            file_path=file_path,
            file_name=file_name,
            doc_id=doc_id,
            page_count=0,
            error=str(e),
        )


