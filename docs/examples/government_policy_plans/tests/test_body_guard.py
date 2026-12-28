# ruff: noqa: RUF001
# Preserve source punctuation used by the geometry regression.
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from docling_core.types.doc import (
    BoundingBox,
    CoordOrigin,
    DocItemLabel,
    DoclingDocument,
    ProvenanceItem,
    Size,
    TableCell,
    TableData,
)
from docling_core.types.doc.page import BoundingRectangle, TextCell
from docling_guard.audit import audit_document, audit_line_ledger
from docling_guard.geometry import Glyph, lines_from_glyphs, text_with_source_spaces
from docling_guard.pipeline import (
    LineAwareAssembleModel,
    TopHeadingOrderPredictor,
    collapse_interleaved_regions,
    export_with_original_formulas,
)

from docling.datamodel.base_models import Cluster
from docling.models.postprocessing.reading_order_rb import (
    PageElement,
    ReadingOrderPredictor,
)


def element(cid, text, left, top, right, bottom, label=DocItemLabel.TEXT):
    return PageElement(
        cid=cid,
        text=text,
        page_no=1,
        page_size=Size(width=600, height=840),
        label=label,
        l=left,
        t=top,
        r=right,
        b=bottom,
        coord_origin=CoordOrigin.BOTTOMLEFT,
    )


class GuardTests(unittest.TestCase):
    def test_parser_order_is_not_visual_line_order(self):
        glyphs = [
            Glyph("乙", 10, 30, 20, 40, 0),
            Glyph("甲", 10, 10, 20, 20, 7),
            Glyph("B", 20, 30, 30, 40, 1),
            Glyph("A", 20, 10, 30, 20, 8),
        ]
        self.assertEqual(
            [line_value.text for line_value in lines_from_glyphs(glyphs)],
            ["甲A", "乙B"],
        )

    def test_same_height_columns_are_separate(self):
        glyphs = [Glyph("左", 10, 10, 20, 20, 0), Glyph("右", 100, 10, 110, 20, 1)]
        self.assertEqual(
            [line_value.text for line_value in lines_from_glyphs(glyphs)], ["左", "右"]
        )

    def test_overhanging_glyph_does_not_move_comma(self):
        glyphs = [
            Glyph("加", 389.7, 604.5, 401.7, 613.3, 207),
            Glyph("，", 406.7, 607.5, 408.6, 610.6, 208),
            Glyph("雖", 406.1, 604.1, 423.9, 614, 209),
            Glyph("然", 425.7, 604.1, 435.3, 614, 210),
        ]
        self.assertEqual(
            "".join(line_value.text for line_value in lines_from_glyphs(glyphs)),
            "加，雖然",
        )

    def test_zero_area_spaces_are_not_lost(self):
        characters = {0: "1", 1: ".", 2: " ", 3: "辨", 4: "認"}
        self.assertEqual(text_with_source_spaces([0, 1, 3, 4], characters), "1. 辨認")

    def test_decimal_point_uses_font_baseline_not_ink_center(self):
        glyphs = [
            Glyph("1", 0, 0, 5, 9, 0, 5, 12),
            Glyph("2", 6, 0, 11, 9, 1, 5, 12),
            Glyph(".", 12, 8, 13, 9, 2, 5, 12),
            Glyph("2", 14, 0, 19, 9, 3, 5, 12),
            Glyph("下", 0, 20, 10, 30, 5, 25, 12),
        ]
        self.assertEqual(
            [line_value.text for line_value in lines_from_glyphs(glyphs)],
            ["12.2", "下"],
        )

    def test_same_row_list_marker_precedes_body_despite_different_ink_tops(self):
        glyphs = [
            Glyph("2", 10, 3, 15, 12, 0, 8, 12),
            Glyph(".", 16, 10, 17, 12, 1, 8, 12),
            Glyph("對", 40, 1, 50, 13, 3, 8, 12),
            Glyph("與", 51, 1, 61, 13, 4, 8, 12),
        ]
        self.assertEqual(
            [line_value.text for line_value in lines_from_glyphs(glyphs)],
            ["2.", "對與"],
        )

    def test_centered_heading_precedes_left_greeting(self):
        items = [
            element(0, "章節標題", 225.54, 780, 369, 765, DocItemLabel.SECTION_HEADER),
            element(1, "短問候語", 56.7, 740, 224.7, 730),
            element(2, "全欄正文", 56.7, 705, 541, 647),
        ]
        self.assertNotEqual(
            ReadingOrderPredictor().predict_reading_order(items)[0].text, "章節標題"
        )
        self.assertEqual(
            TopHeadingOrderPredictor().predict_reading_order(items)[0].text, "章節標題"
        )

    def test_columns_do_not_become_row_interleaving(self):
        items = [
            element(0, "左上", 30, 780, 260, 760),
            element(1, "左下", 30, 700, 260, 680),
            element(2, "右上", 330, 780, 560, 760),
            element(3, "右下", 330, 700, 560, 680),
        ]
        actual = [
            e.text for e in TopHeadingOrderPredictor().predict_reading_order(items)
        ]
        self.assertEqual(actual, ["左上", "左下", "右上", "右下"])

    def test_midpage_column_heading_not_promoted_to_top(self):
        items = [
            element(0, "前段", 30, 780, 260, 730),
            element(1, "小節", 30, 710, 260, 690, DocItemLabel.SECTION_HEADER),
            element(2, "後段", 30, 680, 260, 630),
            element(3, "右欄", 330, 780, 560, 600),
        ]
        expected = [e.cid for e in ReadingOrderPredictor().predict_reading_order(items)]
        self.assertEqual(
            [e.cid for e in TopHeadingOrderPredictor().predict_reading_order(items)],
            expected,
        )

    def test_empty_formula_export_retains_orig_without_mutating_source(self):
        doc = DoclingDocument(name="example")
        doc.add_page(page_no=1, size=Size(width=600, height=840))
        item = doc.add_text(
            label=DocItemLabel.FORMULA,
            text="",
            orig="房屋及建築 2年",
            prov=ProvenanceItem(
                page_no=1,
                charspan=(0, 0),
                bbox=BoundingBox(
                    l=30, t=200, r=260, b=180, coord_origin=CoordOrigin.BOTTOMLEFT
                ),
            ),
        )
        fixed, queue = export_with_original_formulas(doc)
        self.assertIn("房屋及建築 2年", fixed.export_to_markdown())
        self.assertNotIn("$$", fixed.export_to_markdown())
        self.assertEqual(item.text, "")
        self.assertEqual(item.label, DocItemLabel.FORMULA)
        self.assertEqual(len(queue), 1)
        self.assertTrue(queue[0]["needs_review"])
        self.assertEqual(fixed.body.children, doc.body.children)

    def test_decoded_math_is_not_replaced_by_orig(self):
        doc = DoclingDocument(name="math")
        doc.add_text(label=DocItemLabel.FORMULA, text="x^2", orig="x2")
        fixed, queue = export_with_original_formulas(doc)
        self.assertIn("$$x^2$$", fixed.export_to_markdown())
        self.assertFalse(queue)

    def test_ledger_duplicate_is_not_a_silent_pass(self):
        result = audit_line_ledger(
            {"lines": [{"glyph_indices": [1, 2]}, {"glyph_indices": [2, 3]}]}
        )
        self.assertEqual(result[0]["glyph_indices"], [2])

    def test_export_audit_detects_reverse_order_even_with_same_text_count(self):
        doc = DoclingDocument(name="reverse")
        doc.add_page(page_no=1, size=Size(width=600, height=840))
        for text, top, bottom in [
            ("應在後面的段落", 500, 450),
            ("應在前面的段落", 700, 650),
        ]:
            doc.add_text(
                label=DocItemLabel.TEXT,
                text=text,
                prov=ProvenanceItem(
                    page_no=1,
                    charspan=(0, len(text)),
                    bbox=BoundingBox(
                        l=30,
                        t=top,
                        r=550,
                        b=bottom,
                        coord_origin=CoordOrigin.BOTTOMLEFT,
                    ),
                ),
            )
        self.assertIn(
            "same_column_upward_jump", [w["kind"] for w in audit_document(doc)]
        )

    def test_mixed_financial_amounts_enter_review_without_changing_values(self):
        doc = DoclingDocument(name="table")
        doc.add_page(page_no=1, size=Size(width=600, height=840))
        cell = TableCell(
            text="(1,126,681)6,521,620",
            start_row_offset_idx=0,
            end_row_offset_idx=1,
            start_col_offset_idx=0,
            end_col_offset_idx=1,
            row_span=1,
            col_span=1,
        )
        table = doc.add_table(
            data=TableData(num_rows=1, num_cols=1, table_cells=[cell]),
            prov=ProvenanceItem(
                page_no=1,
                charspan=(0, 0),
                bbox=BoundingBox(
                    l=20, t=700, r=500, b=300, coord_origin=CoordOrigin.BOTTOMLEFT
                ),
            ),
        )
        self.assertIn(
            "possibly_merged_amounts", [w["kind"] for w in audit_document(doc)]
        )
        self.assertEqual(table.data.table_cells[0].text, "(1,126,681)6,521,620")

    def test_table_only_page_is_not_misreported_as_needing_ocr(self):
        box = BoundingBox(l=20, t=30, r=500, b=300, coord_origin=CoordOrigin.TOPLEFT)
        cell = TextCell(
            index=0,
            text="表格文字",
            orig="表格文字",
            rect=BoundingRectangle.from_bounding_box(box),
            from_ocr=False,
        )
        cluster = Cluster(
            id=0, label=DocItemLabel.TABLE, bbox=box, confidence=1, cells=[cell]
        )
        page = SimpleNamespace(
            predictions=SimpleNamespace(layout=SimpleNamespace(clusters=[cluster]))
        )
        record = {"warnings": [], "repairs": [], "lines": []}
        LineAwareAssembleModel.repair(Mock(), page, record)
        self.assertFalse(record["warnings"])
        self.assertEqual(record["notes"][0]["kind"], "no_body_repair_needed")


if __name__ == "__main__":
    unittest.main()
