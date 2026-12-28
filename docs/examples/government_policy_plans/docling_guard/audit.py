"""Independent export diagnostics; flags are review candidates, not accuracy scores."""

import re
import unicodedata
from collections import Counter

from docling_core.types.doc import DocItemLabel, TableItem, TextItem


def audit_document(document):
    warnings = []
    by_page = {}
    for item, _ in document.iterate_items(traverse_pictures=True):
        if isinstance(item, TableItem):
            for i, cell in enumerate(item.data.table_cells):
                text = unicodedata.normalize("NFKC", cell.text)
                amount = re.findall(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", text)
                kinds = []
                if amount and text.count("(") != text.count(")"):
                    kinds.append("unbalanced_amount_parentheses")
                if len(amount) > 1 and re.search(r"\)\s*[$]?\s*\d", text):
                    kinds.append("possibly_merged_amounts")
                for kind in kinds:
                    warnings.append(
                        {
                            "page": item.prov[0].page_no if item.prov else None,
                            "kind": kind,
                            "needs_review": True,
                            "table_ref": item.self_ref,
                            "cell": i,
                            "row": cell.start_row_offset_idx,
                            "column": cell.start_col_offset_idx,
                            "text": cell.text,
                            "note": "Candidate mixed-row or negative-sign issue; not an automatic correction.",
                        }
                    )
        if not isinstance(item, TextItem):
            continue
        for prov in item.prov:
            if prov.page_no not in document.pages:
                continue
            bbox = prov.bbox.to_top_left_origin(
                document.pages[prov.page_no].size.height
            )
            by_page.setdefault(prov.page_no, []).append((item, bbox))
    for page, items in by_page.items():
        text = "".join(item.text for item, _ in items)
        replacement = text.count("\ufffd")
        if replacement:
            warnings.append(
                {
                    "page": page,
                    "kind": "replacement_characters",
                    "needs_review": True,
                    "count": replacement,
                }
            )
        foreign = [
            c
            for c in text
            if any(
                s in unicodedata.name(c, "") for s in ["CYRILLIC", "THAI", "DEVANAGARI"]
            )
        ]
        letters = sum(c.isalpha() for c in text)
        if len(foreign) >= 8 and len(foreign) / max(letters, 1) > 0.10:
            warnings.append(
                {
                    "page": page,
                    "kind": "unusual_script_mix",
                    "needs_review": True,
                    "count": len(foreign),
                    "sample": "".join(foreign[:30]),
                    "note": "Candidate font-mapping problem in a Chinese annual report; not a count of missing characters.",
                }
            )
        seen = set()
        for i, (earlier, a) in enumerate(items):
            if earlier.label not in {DocItemLabel.TEXT, DocItemLabel.LIST_ITEM}:
                continue
            for later, b in items[i + 1 :]:
                if later.label not in {
                    DocItemLabel.TEXT,
                    DocItemLabel.LIST_ITEM,
                    DocItemLabel.SECTION_HEADER,
                }:
                    continue
                width = min(a.r - a.l, b.r - b.l)
                if width <= 0 or min(a.r, b.r) - max(a.l, b.l) < 0.75 * width:
                    continue
                if b.b <= a.t - 2:
                    kind = (
                        "heading_after_lower_body"
                        if later.label == DocItemLabel.SECTION_HEADER
                        else "same_column_upward_jump"
                    )
                    key = (kind, later.self_ref)
                    if key in seen:
                        continue
                    seen.add(key)
                    warnings.append(
                        {
                            "page": page,
                            "kind": kind,
                            "needs_review": True,
                            "earlier_ref": earlier.self_ref,
                            "later_ref": later.self_ref,
                            "earlier_text": earlier.text[:90],
                            "later_text": later.text[:90],
                            "note": "Geometric candidate; human reading order may depend on captions, sidebars or column transitions.",
                        }
                    )
    return warnings


def audit_line_ledger(page_record):
    glyphs = [
        index
        for line in page_record.get("lines", [])
        for index in line.get("glyph_indices", [])
    ]
    duplicated = [index for index, count in Counter(glyphs).items() if count > 1]
    return (
        [
            {
                "kind": "source_glyph_assigned_more_than_once",
                "needs_review": True,
                "glyph_indices": duplicated,
            }
        ]
        if duplicated
        else []
    )
