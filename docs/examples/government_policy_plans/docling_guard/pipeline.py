"""Local extension; never modifies installed Docling or changes engines by filename.

    * Existing layout/table models still receive the original PDFium cells.
    * Character-derived lines repair only eligible digital text regions.
    * A character-inventory mismatch aborts the page repair and enters review.
    * Original FormulaItems remain in document.json. A separate export copy
      preserves undecoded formula orig as plain text, with sidecar warnings.

Validated against Docling 2.134.0 / docling-core 2.100.0 / pypdfium2 5.14.0.
"""

import itertools
import math
import re
from collections import Counter
from dataclasses import replace
from statistics import median
from threading import Lock

import pypdfium2.raw as pdfium_c
from docling_core.types.doc import BoundingBox, CoordOrigin, DocItemLabel, TextItem
from docling_core.types.doc.page import BoundingRectangle, TextCell

from docling.backend.pypdfium2_backend import _rect_to_display_frame
from docling.datamodel.base_models import Cluster
from docling.models.postprocessing.reading_order_rb import ReadingOrderPredictor
from docling.models.stages.page_assemble.page_assemble_model import PageAssembleModel
from docling.pipeline.standard_pdf_pipeline import StandardPdfPipeline
from docling.utils.locks import pypdfium2_lock

from .geometry import (
    Glyph,
    Line,
    contiguous_runs,
    lines_from_glyphs,
    overlap,
    text_with_source_spaces,
)


def inventory(text):
    return Counter(re.sub(r"\s|\x02", "", text))


def source_lines(backend):
    """Use PDFium character Unicode and coordinates, not broad rectangle re-querying."""
    size = backend.get_size()
    glyphs = []
    unsupported = []
    unmapped = 0
    characters = {}
    with pypdfium2_lock:
        native_page = backend._require_page()
        rotation = native_page.get_rotation()
        if not backend.text_page:
            backend.text_page = native_page.get_textpage()
        tp = backend.text_page
        for i in range(tp.count_chars()):
            codepoint = pdfium_c.FPDFText_GetUnicode(tp, i)
            if not codepoint:
                unmapped += 1
                continue
            text = chr(codepoint)
            characters[i] = text
            if text in "\r\n\t" or ord(text) < 32:
                continue
            angle = (
                math.degrees(pdfium_c.FPDFText_GetCharAngle(tp, i)) + rotation
            ) % 360
            box = tp.get_charbox(i)
            x0, y0, x1, y1 = _rect_to_display_frame(box, rotation, size)
            _, font_y0, _, font_y1 = _rect_to_display_frame(
                tp.get_charbox(i, loose=True), rotation, size
            )
            if min(angle, 360 - angle) > 12 and not text.isspace():
                unsupported.append([x0, size.height - y1, x1, size.height - y0])
            if x1 <= x0 or y1 <= y0:
                if not text.isspace():
                    unmapped += 1
                continue
            glyphs.append(
                Glyph(
                    text,
                    x0,
                    size.height - y1,
                    x1,
                    size.height - y0,
                    i,
                    size.height - (font_y0 + font_y1) / 2,
                    font_y1 - font_y0,
                )
            )
    lines = [
        replace(
            line_value,
            text=text_with_source_spaces(line_value.glyph_indices, characters),
        )
        for line_value in lines_from_glyphs(glyphs)
    ]
    return lines, {
        "non_horizontal_glyphs": len(unsupported),
        "non_horizontal_glyph_boxes": unsupported,
        "unmapped_glyphs": unmapped,
    }


def line_cell(line, index):
    return TextCell(
        index=index,
        text=line.text,
        orig=line.text,
        from_ocr=False,
        rect=BoundingRectangle.from_bounding_box(
            BoundingBox(
                l=line.left,
                t=line.top,
                r=line.right,
                b=line.bottom,
                coord_origin=CoordOrigin.TOPLEFT,
            )
        ),
    )


REPAIR_LABELS = {DocItemLabel.TEXT, DocItemLabel.LIST_ITEM}
PROTECTED_LABELS = {
    DocItemLabel.TABLE,
    DocItemLabel.PICTURE,
    DocItemLabel.FORMULA,
    DocItemLabel.SECTION_HEADER,
    DocItemLabel.CAPTION,
    DocItemLabel.FOOTNOTE,
    DocItemLabel.PAGE_HEADER,
    DocItemLabel.PAGE_FOOTER,
}


def collapse_interleaved_regions(clusters):
    """Join overlapping plain-text regions only when their source lines alternate.

    A-B-A-B is evidence of an interrupted paragraph partition, rather than two
    successive paragraphs. Side-by-side columns cannot satisfy the x-overlap gate.
    """
    eligible = [
        c
        for c in clusters
        if c.label == DocItemLabel.TEXT
        and c.cells
        and not c.children
        and not any(x.from_ocr for x in c.cells)
    ]
    parent = {c.id: c.id for c in eligible}

    def find(i):
        while parent[i] != i:
            i = parent[i]
        return i

    for i, a in enumerate(eligible):
        for b in eligible[i + 1 :]:
            width = min(a.bbox.r - a.bbox.l, b.bbox.r - b.bbox.l)
            if (
                width <= 0
                or min(a.bbox.r, b.bbox.r) - max(a.bbox.l, b.bbox.l) < 0.8 * width
            ):
                continue
            if min(a.bbox.b, b.bbox.b) <= max(a.bbox.t, b.bbox.t):
                continue
            cells = [
                (x.rect.to_bounding_box().t, label)
                for label, c in [("A", a), ("B", b)]
                for x in c.cells
            ]
            labels = [label for _, label in sorted(cells)]
            if sum(x != y for x, y in itertools.pairwise(labels)) >= 3:
                parent[find(b.id)] = find(a.id)
    groups = {}
    for c in eligible:
        groups.setdefault(find(c.id), []).append(c)
    replacements = {}
    events = []
    for group in groups.values():
        if len(group) < 2:
            continue
        leader = min(group, key=lambda c: c.id)
        merged = leader.model_copy(deep=True)
        merged.cells = [cell for c in group for cell in c.cells]
        merged.bbox = BoundingBox(
            l=min(c.bbox.l for c in group),
            t=min(c.bbox.t for c in group),
            r=max(c.bbox.r for c in group),
            b=max(c.bbox.b for c in group),
            coord_origin=CoordOrigin.TOPLEFT,
        )
        for c in group:
            replacements[c.id] = [merged] if c.id == leader.id else []
        events.append(
            {
                "kind": "merge_interleaved_body_regions",
                "clusters": [c.id for c in group],
            }
        )
    return [x for c in clusters for x in replacements.get(c.id, [c])], events


class LineAwareAssembleModel(PageAssembleModel):
    def __init__(self, original, audit, lock):
        super().__init__(original.options)
        self.audit = audit
        self.lock = lock

    def __call__(self, conv_res, page_batch):
        for page in page_batch:
            record = {"page": page.page_no, "repairs": [], "warnings": [], "lines": []}
            if page.predictions.layout and page._backend and page._backend.is_valid():
                self.repair(page, record)
            key = (conv_res.input.document_hash, page.page_no)
            with self.lock:
                self.audit[key] = record
            yield from super().__call__(conv_res, [page])

    def repair(self, page, record):
        clusters, pending_repairs = collapse_interleaved_regions(
            page.predictions.layout.clusters
        )
        eligible = [
            c
            for c in clusters
            if c.label in REPAIR_LABELS
            and not c.children
            and c.cells
            and not any(x.from_ocr for x in c.cells)
        ]
        if not eligible:
            structured = any(
                c.cells
                and any(x.text.strip() for x in c.cells)
                and c.label
                in {
                    DocItemLabel.TABLE,
                    DocItemLabel.SECTION_HEADER,
                    DocItemLabel.CAPTION,
                    DocItemLabel.FOOTNOTE,
                }
                for c in clusters
            )
            if structured:
                record.setdefault("notes", []).append({"kind": "no_body_repair_needed"})
                return
            source_cells = page.parsed_page.textline_cells if page.parsed_page else []
            source_count = sum(len(x.text.strip()) for x in source_cells)
            record["warnings"].append(
                {
                    "kind": "body_layout_unavailable"
                    if source_count
                    else "no_digital_body_text",
                    "needs_review": True,
                    "source_character_count": source_count,
                    "note": "Check the original page: it may be scanned, blank, a cover, or lack usable body regions.",
                }
            )
            return
        lines, diagnostics = source_lines(page._backend)
        record.update(diagnostics)
        if diagnostics["unmapped_glyphs"]:
            record["warnings"].append(
                {
                    "kind": "unmapped_source_glyphs",
                    "needs_review": True,
                    "count": diagnostics["unmapped_glyphs"],
                }
            )
        body_rotated = [
            b
            for b in diagnostics["non_horizontal_glyph_boxes"]
            if any(
                c.bbox.l <= (b[0] + b[2]) / 2 <= c.bbox.r
                and c.bbox.t <= (b[1] + b[3]) / 2 <= c.bbox.b
                for c in eligible
            )
        ]
        if body_rotated:
            record["warnings"].append(
                {"kind": "rotated_text_preserved", "needs_review": True}
            )
            return
        protected = [c for c in clusters if c not in eligible]
        assigned = {c.id: [] for c in eligible}
        for line in lines:
            ranked = sorted(
                [(overlap(line, c.bbox), c) for c in eligible],
                key=lambda x: (-x[0], x[1].id),
            )
            score, best = ranked[0]
            protected_overlap = max(
                (overlap(line, c.bbox) for c in protected), default=0
            )
            if score >= 0.90 and protected_overlap < score:
                assigned[best.id].append(line)
        old = "".join(cell.text for c in eligible for cell in c.cells)
        new = "".join(line.text for ls in assigned.values() for line in ls)
        if inventory(old) != inventory(new):
            record["warnings"].append(
                {
                    "kind": "source_inventory_mismatch",
                    "needs_review": True,
                    "old_only": dict(inventory(old) - inventory(new)),
                    "source_only": dict(inventory(new) - inventory(old)),
                }
            )
            return
        next_id = max(c.id for c in clusters) + 1
        replacements = {}
        all_lines = [line_value for ls in assigned.values() for line_value in ls]
        for c in eligible:
            own = assigned[c.id]
            others = [
                line_value
                for other_id, ls in assigned.items()
                if other_id != c.id
                for line_value in ls
            ]
            runs = contiguous_runs(own, others)
            replacements[c.id] = []
            for j, run in enumerate(runs):
                replacement = c.model_copy(deep=True)
                replacement.id = c.id if j == 0 else next_id
                if j:
                    next_id += 1
                replacement.cells = [
                    line_cell(line_value, all_lines.index(line_value))
                    for line_value in run
                ]
                replacement.bbox = BoundingBox(
                    l=min(line_value.left for line_value in run),
                    t=min(line_value.top for line_value in run),
                    r=max(line_value.right for line_value in run),
                    b=max(line_value.bottom for line_value in run),
                    coord_origin=CoordOrigin.TOPLEFT,
                )
                replacements[c.id].append(replacement)
            if len(runs) > 1:
                record["repairs"].append(
                    {
                        "kind": "split_interleaved_text_region",
                        "cluster": c.id,
                        "runs": len(runs),
                    }
                )
        page.predictions.layout.clusters = [
            x for c in clusters for x in replacements.get(c.id, [c])
        ]
        record["repairs"].extend(pending_repairs)
        record["lines"] = [
            {
                "text": line_value.text,
                "bbox": [
                    line_value.left,
                    line_value.top,
                    line_value.right,
                    line_value.bottom,
                ],
                "glyph_indices": line_value.glyph_indices,
            }
            for line_value in sorted(
                all_lines, key=lambda line_value: line_value.order_key
            )
        ]
        divergent = [
            line_value.text for line_value in all_lines if line_value.source_backtrack
        ]
        if divergent:
            record["warnings"].append(
                {
                    "kind": "line_source_order_divergence",
                    "needs_review": True,
                    "lines": divergent,
                }
            )
        record["repairs"].append(
            {
                "kind": "body_rebuilt_from_source_lines",
                "line_count": len(all_lines),
                "character_inventory_preserved": True,
            }
        )


class TopHeadingOrderPredictor(ReadingOrderPredictor):
    """Conservative correction for a centered heading above all page body text.

    Never globally sorts columns by y. Mid-page and ambiguous multi-column
    headings retain the upstream order and can be flagged by the audit.
    """

    def __init__(self):
        super().__init__()
        self.last_changes = []

    def predict_reading_order(self, page_elements, page_separators=None):
        ordered = super().predict_reading_order(page_elements, page_separators)
        self.last_changes = []
        for page_no in sorted({e.page_no for e in ordered}):
            body = [
                e for e in ordered if e.page_no == page_no and e.label in REPAIR_LABELS
            ]
            if not body:
                continue
            first_body_top = max(e.t for e in body)
            wide = [e for e in body if (e.r - e.l) >= 0.65 * e.page_size.width]
            headings = [
                e
                for e in ordered
                if e.page_no == page_no
                and e.label == DocItemLabel.SECTION_HEADER
                and e.b >= first_body_top
                and 0.3 * e.page_size.width < (e.l + e.r) / 2 < 0.7 * e.page_size.width
            ]
            for h in sorted(headings, key=lambda e: -e.t):
                if not any(w.l <= h.l and h.r <= w.r for w in wide):
                    continue
                downstream = [
                    e
                    for e in ordered
                    if e.page_no == page_no
                    and e.label in REPAIR_LABELS | {DocItemLabel.SECTION_HEADER}
                    and e.t <= h.b
                ]
                target = next(iter(downstream), None)
                if target and ordered.index(h) > ordered.index(target):
                    before = ordered.index(h)
                    ordered.remove(h)
                    ordered.insert(ordered.index(target), h)
                    self.last_changes.append(
                        {
                            "page": page_no,
                            "kind": "top_heading_reordered",
                            "text": h.text,
                            "before": before,
                            "after": ordered.index(h),
                        }
                    )
        return ordered


class GuardedPdfPipeline(StandardPdfPipeline):
    def _init_models(self):
        super()._init_models()
        self.guard_audit = {}
        self.guard_lock = Lock()
        self.assemble_model = LineAwareAssembleModel(
            self.assemble_model, self.guard_audit, self.guard_lock
        )
        self.reading_order_model.ro_model = TopHeadingOrderPredictor()


def export_with_original_formulas(document):
    """Return a separate export document and warnings; retain the source JSON intact."""
    export_doc = document.model_copy(deep=True)
    warnings = []
    for i, item in enumerate(export_doc.texts):
        if item.label == DocItemLabel.FORMULA and not item.text and item.orig.strip():
            data = item.model_dump()
            data.update(label=DocItemLabel.TEXT, text=item.orig)
            for p in data.get("prov", []):
                p["charspan"] = (0, len(item.orig))
            export_doc.texts[i] = TextItem.model_validate(data)
            warnings.append(
                {
                    "kind": "undecoded_formula_original_preserved",
                    "needs_review": True,
                    "ref": item.self_ref,
                    "pages": [p.page_no for p in item.prov],
                    "text": item.orig,
                }
            )
    return export_doc, warnings
