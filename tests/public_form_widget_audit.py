"""Read-only public AcroForm audit: selected state, inherited value and pixels.

Rendering with and without annotations is compared, not interpreted as a
clinical answer or a valid normal appearance. Reports contain counts only.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def value_category(doc, xref):
    seen = set()
    current = xref
    while current not in seen and len(seen) < 64:
        seen.add(current)
        kind, value = doc.xref_get_key(current, "V")
        if kind != "null":
            scope = "direct" if current == xref else "ancestor"
            suffix = ("off_name" if (kind, value) == ("name", "/Off")
                      else "empty_name" if (kind, value) == ("name", "/")
                      else "empty_string" if (kind, value) == ("string", "")
                      else "other_value")
            return f"{scope}_{suffix}"
        pk, parent = doc.xref_get_key(current, "Parent")
        if pk == "null":
            return "absent"
        if pk != "xref":
            return "unresolved_parent"
        current = int(parent.split()[0])
    return "unresolved_parent_chain"


def audit(path, expected_digest):
    import fitz
    from pdf_processor import _form_widget_elements
    with open(path, "rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    if digest != expected_digest:
        raise ValueError("Source SHA-256 mismatch")
    totals = Counter()
    values = Counter()
    statuses = Counter()
    per_page = []
    with fitz.open(path) as doc:
        for page in doc:
            count = Counter()
            for widget in page.widgets():
                if widget.field_type not in (fitz.PDF_WIDGET_TYPE_CHECKBOX,
                                             fitz.PDF_WIDGET_TYPE_RADIOBUTTON):
                    continue
                count["button_widgets"] += 1
                appearance = doc.xref_get_key(widget.xref, "AS")
                states = widget.button_states() or {}
                if appearance == ("name", "/Off"):
                    count["selected_off"] += 1
                if "Off" not in (states.get("normal") or []):
                    count["normal_off_missing"] += 1
                if "Off" in (states.get("down") or []):
                    count["down_off_present"] += 1
                values[value_category(doc, widget.xref)] += 1
                rect = widget.rect
                if rect.is_empty or not page.rect.contains(rect) or rect.width*rect.height*25 > 1_000_000:
                    count["crop_not_compared"] += 1
                    continue
                a = page.get_pixmap(matrix=fitz.Matrix(5, 5), clip=rect, annots=True)
                b = page.get_pixmap(matrix=fitz.Matrix(5, 5), clip=rect, annots=False)
                equal = (a.width, a.height, a.n, a.samples) == (b.width, b.height, b.n, b.samples)
                count["annotation_pixel_equal" if equal else "annotation_pixel_different"] += 1
            for element in _form_widget_elements(page):
                statuses[json.loads(element.text.removeprefix("PDF form widget "))["state"]] += 1
            per_page.append({"physical_page": page.number + 1, **count})
            totals.update(count)
        pages = doc.page_count
    return {"source_sha256": digest, "source_pages": pages, "renderer": fitz.VersionBind,
            "counts": dict(totals), "field_value_categories": dict(values),
            "projected_states": dict(statuses), "pages": per_page,
            "rendered_mark_truth_inferred": False, "clinical_answer_inferred": False,
            "scope": "Raw appearance/value diagnostics and annotation-on/off crop pixel comparison only"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", required=True, type=Path)
    parser.add_argument("--source-sha256", required=True)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    if args.report.resolve() == args.pdf.resolve():
        parser.error("Report cannot overwrite original")
    result = audit(args.pdf, args.source_sha256)
    args.report.write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
