"""Use physical vector cells and PDFium glyph centers. Never replace expected text."""

import itertools
import math
import unicodedata
from collections import Counter

import pypdfium2.raw as raw
from docling_guard.geometry import Glyph, lines_from_glyphs, text_with_source_spaces


def iou(a, b):
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1])
    )
    return intersection / max(
        (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - intersection,
        1e-9,
    )


def top_bbox(prov, height):
    b = prov["bbox"]
    return (
        [b["l"], height - b["t"], b["r"], height - b["b"]]
        if b["coord_origin"] == "BOTTOMLEFT"
        else [b["l"], b["t"], b["r"], b["b"]]
    )


def repair_table(pdf_page, predicted, geometry):
    width, height = pdf_page.get_size()
    region = top_bbox(predicted["prov"][0], height)
    ranked = sorted(
        [(iou(region, t["bbox"]), t) for t in geometry["tables"]],
        key=lambda pair: pair[0],
        reverse=True,
    )
    if not ranked or ranked[0][0] < 0.65:
        return {"status": "needs_review", "reason": "no_matching_ruled_grid"}
    if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < 0.10:
        return {"status": "needs_review", "reason": "ambiguous_ruled_grid"}
    physical = ranked[0][1]
    # A full-width caption outside Docling's table region is kept as its existing TextItem.
    cells = [
        c
        for c in physical["cells"]
        if region[0] <= (c[0] + c[2]) / 2 <= region[2]
        and region[1] <= (c[1] + c[3]) / 2 <= region[3]
    ]
    if not cells:
        return {"status": "needs_review", "reason": "empty_matching_grid"}
    bounds = [
        min(c[0] for c in cells),
        min(c[1] for c in cells),
        max(c[2] for c in cells),
        max(c[3] for c in cells),
    ]
    if iou(region, bounds) < 0.90:
        return {
            "status": "needs_review",
            "reason": "grid_does_not_cover_predicted_table",
            "grid_bbox": bounds,
            "predicted_bbox": region,
        }
    xs = sorted({x for c in cells for x in [c[0], c[2]]})
    ys = sorted({y for c in cells for y in [c[1], c[3]]})
    nr, nc = len(ys) - 1, len(xs) - 1
    if any(b - a < 1 for a, b in itertools.pairwise(xs)) or any(
        b - a < 1 for a, b in itertools.pairwise(ys)
    ):
        return {"status": "needs_review", "reason": "subpoint_grid_fragment"}
    area = sum((c[2] - c[0]) * (c[3] - c[1]) for c in cells)
    if abs(area - (bounds[2] - bounds[0]) * (bounds[3] - bounds[1])) > 1.0:
        return {"status": "needs_review", "reason": "grid_has_gaps_or_overlaps"}
    occupancy = [[0] * nc for _ in range(nr)]
    for c in cells:
        for row in range(ys.index(c[1]), ys.index(c[3])):
            for col in range(xs.index(c[0]), xs.index(c[2])):
                occupancy[row][col] += 1
    if any(v != 1 for row in occupancy for v in row):
        return {"status": "needs_review", "reason": "grid_partition_not_unique"}
    tp = pdf_page.get_textpage()
    characters = {}
    assigned = {i: [] for i in range(len(cells))}
    ledger = []
    source_chars = []
    warnings = []
    if pdf_page.get_rotation() != 0:
        tp.close()
        return {
            "status": "needs_review",
            "reason": "rotated_page_not_supported_by_probe",
        }
    for index in range(tp.count_chars()):
        code = raw.FPDFText_GetUnicode(tp, index)
        ch = chr(code) if code else ""
        characters[index] = ch
        if ch.isspace():
            continue
        line_value, b, r, t = tp.get_charbox(index)
        box = [line_value, height - t, r, height - b]
        cx = (line_value + r) / 2
        cy = height - (b + t) / 2
        if not (bounds[0] <= cx < bounds[2] and bounds[1] <= cy < bounds[3]):
            continue
        if not ch:
            warnings.append(
                {"kind": "unmapped_glyph", "source_index": index, "bbox": box}
            )
            continue
        if ord(ch) < 32 or ch == "\ufffd" or unicodedata.category(ch) == "Co":
            warnings.append(
                {"kind": "unreadable_source_glyph", "source_index": index, "bbox": box}
            )
            continue
        angle = math.degrees(raw.FPDFText_GetCharAngle(tp, index)) % 360
        if min(angle, 360 - angle) > 12:
            warnings.append(
                {"kind": "rotated_table_glyph", "source_index": index, "bbox": box}
            )
            continue
        hits = [
            i for i, c in enumerate(cells) if c[0] <= cx < c[2] and c[1] <= cy < c[3]
        ]
        if len(hits) != 1:
            warnings.append(
                {
                    "kind": "ambiguous_cell_assignment",
                    "source_index": index,
                    "bbox": box,
                    "cells": hits,
                }
            )
            continue
        _, fb, _, ft = tp.get_charbox(index, loose=True)
        glyph = Glyph(
            ch, box[0], box[1], box[2], box[3], index, height - (fb + ft) / 2, ft - fb
        )
        assigned[hits[0]].append(glyph)
        source_chars.append(ch)
        ledger.append(
            {
                "source_index": index,
                "character": ch,
                "bbox_top_left": box,
                "center": [cx, cy],
                "physical_cell_index": hits[0],
            }
        )
    tp.close()
    if warnings:
        return {
            "status": "needs_review",
            "reason": "source_glyph_assignment_unsafe",
            "warnings": warnings,
        }
    if not source_chars:
        return {"status": "needs_review", "reason": "no_digital_table_glyphs"}
    if (
        len(source_chars) < 30
        and len(cells) > 4
        and (bounds[2] - bounds[0]) * (bounds[3] - bounds[1]) > 10000
    ):
        return {"status": "needs_review", "reason": "sparse_text_layer_in_large_grid"}
    cjk = sum("\u3400" <= c <= "\u9fff" for c in source_chars)
    extended = sum("\u00c0" <= c <= "\u024f" for c in source_chars)
    if (
        len(source_chars) > 150
        and cjk / len(source_chars) < 0.15
        and extended / len(source_chars) > 0.15
    ):
        return {"status": "needs_review", "reason": "source_text_encoding_suspect"}
    headers = [
        c["bbox"]
        for c in predicted["data"]["table_cells"]
        if c.get("column_header") and c.get("bbox")
    ]
    output = []
    for i, box in enumerate(cells):
        lines = lines_from_glyphs(assigned[i])
        if any(line.source_backtrack for line in lines):
            return {"status": "needs_review", "reason": "cell_source_order_divergence"}
        text = "\n".join(
            text_with_source_spaces(line.glyph_indices, characters) for line in lines
        )
        row0 = ys.index(box[1])
        row1 = ys.index(box[3])
        col0 = xs.index(box[0])
        col1 = xs.index(box[2])
        header = False
        for h in headers:
            hx = (h["l"] + h["r"]) / 2
            hy = (h["t"] + h["b"]) / 2
            if box[0] <= hx < box[2] and box[1] <= hy < box[3]:
                header = True
        output.append(
            {
                "bbox": {
                    "l": box[0],
                    "t": box[1],
                    "r": box[2],
                    "b": box[3],
                    "coord_origin": "TOPLEFT",
                },
                "row_span": row1 - row0,
                "col_span": col1 - col0,
                "start_row_offset_idx": row0,
                "end_row_offset_idx": row1,
                "start_col_offset_idx": col0,
                "end_col_offset_idx": col1,
                "text": text,
                "column_header": header,
                "row_header": False,
                "row_section": False,
                "fillable": False,
                "source_glyph_indices": [g.source_index for g in assigned[i]],
            }
        )

    def nonspace(text):
        return Counter(c for c in text if not c.isspace())

    if nonspace("".join(source_chars)) != nonspace("".join(c["text"] for c in output)):
        return {"status": "needs_review", "reason": "character_inventory_changed"}
    if len({line_value["source_index"] for line_value in ledger}) != len(ledger):
        return {"status": "needs_review", "reason": "glyph_assigned_twice"}
    output.sort(key=lambda c: (c["start_row_offset_idx"], c["start_col_offset_idx"]))
    clean_cells = [
        {k: v for k, v in c.items() if k != "source_glyph_indices"} for c in output
    ]
    return {
        "status": "repaired_candidate",
        "source_grid_bbox": bounds,
        "column_boundaries": xs,
        "row_boundaries": ys,
        "num_rows": nr,
        "num_cols": nc,
        "glyph_count": len(ledger),
        "source_inventory_preserved": True,
        "cells_with_glyph_indices": output,
        "glyph_ledger": ledger,
        "table_data": {"num_rows": nr, "num_cols": nc, "table_cells": clean_cells},
    }
