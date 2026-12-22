"""Opt-in, exact source reconciliation of whole-page vector-outline OCR.

The native page and durable OCR recognition are immutable.  This adapter
projects only OCR words not already represented by an entire, uniquely
located native block.  No fuzzy matching, label interpretation, or guessed
redaction content. Ambiguous evidence fails closed before publication.
"""
from __future__ import annotations

import hashlib
import math

MODE = "outline_page_words_v1"
DETECTOR = "vector_outline_density_v1"
_TOLERANCE_PT = 2.0  # conservative allowance for font ink bounds + raster rounding


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _box(value):
    if (not isinstance(value, (tuple, list)) or len(value) != 4
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in value)
            or value[0] >= value[2] or value[1] >= value[3]):
        raise ValueError("Outline OCR reconciliation requires valid source bounds")
    return tuple(value)


def _compact(text):
    return "".join(c for c in text if not c.isspace())


def _intersection(a, b):
    return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1]))


def _word_spans(raw, regions, width, height, dpi):
    """Map the OCR provider word stream to exact offsets in its raw text.

    Whitespace is the only ignored character. Region order is evidence from
    the provider, not reconstructed reading order. Any missing/misordered
    nonspace character makes the full-page projection unsafe.
    """
    if (not isinstance(raw, str) or not raw.strip()
            or not isinstance(regions, list) or not regions
            or type(dpi) is not int or not 72 <= dpi <= 400):
        raise ValueError("Outline OCR reconciliation requires exact word evidence")
    positions = [i for i, c in enumerate(raw) if not c.isspace()]
    stream = "".join(raw[i] for i in positions)
    pixel_width = math.ceil(width * dpi / 72)
    pixel_height = math.ceil(height * dpi / 72)
    scale = 72 / dpi
    offset = 0
    words = []
    for index, region in enumerate(regions):
        if not isinstance(region, dict) or region.get("kind") != "word":
            raise ValueError("Outline OCR reconciliation requires word-level geometry")
        text = region.get("text")
        if not isinstance(text, str) or not _compact(text):
            raise ValueError("Outline OCR word has no transcription")
        compact = _compact(text)
        end = offset + len(compact)
        if stream[offset:end] != compact:
            raise ValueError("Outline OCR word stream differs from raw recognition")
        polygon = region.get("polygon")
        if (not isinstance(polygon, list) or len(polygon) != 4
                or any(not isinstance(v, list) or len(v) != 2
                       or type(v[0]) is not int or type(v[1]) is not int
                       or not 0 <= v[0] <= pixel_width or not 0 <= v[1] <= pixel_height
                       for v in polygon)):
            raise ValueError("Outline OCR polygon outside authoritative raster bounds")
        xs, ys = zip(*polygon)
        bb = _box([min(xs)*scale, min(ys)*scale, max(xs)*scale, max(ys)*scale])
        words.append((positions[offset], positions[end-1]+1, compact, bb, index))
        offset = end
    if offset != len(stream):
        raise ValueError("Outline OCR word stream does not cover raw recognition")
    return words


def reconcile_outline_words(raw_text, regions, source_ref, asset_bbox, *,
                            page, width, height, rotation, elements, dpi):
    """Return projected OCR text and exact raw/native span provenance.

    Publication requires a unique retained full-page outline region and
    unrotated positive geometry. Additional visual regions on this page
    are intentionally unsupported: whole-page OCR would overlap those
    independent assets. Native matches must cover whole source blocks
    using exact nonspace text, and the matched OCR words each belong to
    only one block. Original words outside those blocks are unchanged.
    """
    if (type(page) is not int or page < 1 or rotation != 0
            or any(type(v) not in (int, float) or not math.isfinite(v) or v <= 0
                   for v in (width, height))
            or _box(asset_bbox) != (0, 0, width, height)):
        raise ValueError("Outline OCR requires unrotated whole-page source geometry")
    from pdf_processor import validate_unresolved_region
    validate_unresolved_region(source_ref, page_number=page)
    if source_ref["detector"] != DETECTOR:
        raise ValueError("Cannot reconcile non-outline OCR as native duplicates")
    if not isinstance(elements, list) or any(not isinstance(el, dict) for el in elements):
        raise ValueError("Outline OCR requires the retained native page elements")
    visuals = [el for el in elements if el.get("visual_asset") or el.get("unresolved_region")]
    if (len(visuals) != 1 or visuals[0].get("type") != "vector_region"
            or visuals[0].get("unresolved_region") != source_ref
            or _box(visuals[0].get("bbox")) != tuple(asset_bbox)):
        raise ValueError("Outline OCR has missing or competing source visual regions")
    words = _word_spans(raw_text, regions, width, height, dpi)

    native = []
    owners = set()
    for position, el in enumerate(elements):
        if el.get("type") == "table":
            raise ValueError("Outline OCR has competing native table evidence")
        if el.get("type") != "text" or not el.get("text"):
            continue
        if el.get("semantic_role") == "form_widget":
            # Widget projections are generated source records, not printed
            # transcriptions. Whole-page/native reconciliation not qualified.
            raise ValueError("Outline OCR has competing form-widget evidence")
        text = el["text"]
        order = el.get("reading_order")
        if not isinstance(text, str) or not _compact(text):
            raise ValueError("Invalid retained native text")
        if type(order) is not int or order < 0 or order in owners:
            raise ValueError("Ambiguous native source owner")
        owners.add(order)
        bbox = _box(el.get("bbox"))
        if bbox[0] < 0 or bbox[1] < 0 or bbox[2] > width or bbox[3] > height:
            raise ValueError("Native source text lies outside outline page")
        native.append((position, order, bbox, text))

    owned = [[] for _ in native]
    for word in words:
        box = word[3]
        area = (box[2] - box[0]) * (box[3] - box[1])
        matches = []
        for i, (_, _, b, _) in enumerate(native):
            padded = (b[0]-_TOLERANCE_PT, b[1]-_TOLERANCE_PT,
                      b[2]+_TOLERANCE_PT, b[3]+_TOLERANCE_PT)
            overlap = _intersection(box, padded) / area
            if overlap >= .95:
                matches.append(i)
            elif _intersection(box, b) > 0:
                raise ValueError("Outline OCR word partly overlaps a native block")
        if len(matches) > 1:
            raise ValueError("Outline OCR word has competing native owners")
        if matches:
            owned[matches[0]].append(word)

    suppressed = []
    for (pos, order, bbox, text), matches in zip(native, owned):
        if not matches:
            # Native text remains published even if OCR misses the entire block.
            continue
        if "".join(w[2] for w in matches) != _compact(text):
            raise ValueError("Outline OCR/native overlap is not an exact complete block")
        indexes = [w[4] for w in matches]
        if indexes != list(range(indexes[0], indexes[-1]+1)):
            raise ValueError("Outline OCR/native overlap is not a contiguous word span")
        start, end = matches[0][0], matches[-1][1]
        suppressed.append({"native_element_index": pos, "native_reading_order": order,
                           "native_bbox": list(bbox), "native_text_sha256": _sha(text),
                           "raw_char_start": start, "raw_char_end": end,
                           "raw_text_sha256": _sha(raw_text[start:end]),
                           "word_start": indexes[0], "word_end": indexes[-1]+1})
    suppressed.sort(key=lambda x: x["raw_char_start"])

    # Complement of the exact suppressed intervals. Trim only whitespace
    # around the full projection, never introduce a new separator or reorder.
    intervals = []
    cursor = 0
    for item in suppressed:
        a, b = item["raw_char_start"], item["raw_char_end"]
        if cursor > a or b < a:
            raise ValueError("Overlapping OCR/native source spans")
        if cursor < a:
            intervals.append((cursor, a))
        cursor = b
    if cursor < len(raw_text):
        intervals.append((cursor, len(raw_text)))
    while intervals and not raw_text[intervals[0][0]:intervals[0][1]].strip():
        intervals.pop(0)
    while intervals and not raw_text[intervals[-1][0]:intervals[-1][1]].strip():
        intervals.pop()
    if intervals:
        a, b = intervals[0]
        intervals[0] = (a+len(raw_text[a:b])-len(raw_text[a:b].lstrip()), b)
        a, b = intervals[-1]
        intervals[-1] = (a, a+len(raw_text[a:b].rstrip()))
    spans = []
    pieces = []
    out = 0
    for a, b in intervals:
        piece = raw_text[a:b]
        spans.append({"raw_char_start": a, "raw_char_end": b,
                      "projection_char_start": out,
                      "projection_char_end": out+len(piece)})
        pieces.append(piece)
        out += len(piece)
    text = "".join(pieces)
    if not text.strip():
        raise ValueError("Outline OCR yielded no non-native transcription")
    removed = {i for x in suppressed for i in range(x["word_start"], x["word_end"])}
    retained_words = len(words) - len(removed)
    if _compact(text) != "".join(w[2] for w in words if w[4] not in removed):
        raise ValueError("Outline OCR projection lost or duplicated non-native words")
    return text, {"mode": MODE, "raw_text_sha256": _sha(raw_text),
                  "raw_char_count": len(raw_text), "raw_word_count": len(words),
                  "retained_word_count": retained_words,
                  "suppressed_native_blocks": suppressed,
                  "retained_raw_spans": spans,
                  "projection_text_sha256": _sha(text),
                  "ocr_accuracy_verified": False, "reading_order_verified": False,
                  "source_facts_verified": False}
