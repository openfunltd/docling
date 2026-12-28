"""Exercise real PDF glyphs, native XML, ZIP integrity, and unsafe input paths."""

import hashlib
import json
import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

import pdfplumber
import pypdfium2
from io_utils import resolve_input
from models import Options, Sample
from native_xml import convert_native
from pdf_pipeline import source_quality, vector_geometry
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from table_coordinates import repair_table


def ruled_pdf(path: Path, numeric_only: bool = False, rotated: bool = False) -> None:
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=220)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {
            NameObject("/Font"): DictionaryObject(
                {NameObject("/F1"): writer._add_object(font)}
            )
        }
    )
    commands = ["0 0 0 rg"]
    for x in [20, 100, 180, 280]:
        commands.append(f"{x} 60 0.5 120 re f")
    for y in [60, 140, 180]:
        commands.append(f"20 {y} 260 0.5 re f")
    # Gray text rectangles must not create false columns or rows.
    commands += ["0.9 g 110 151 62 12 re f", "0 g"]
    items = [
        (25, 160, "Administrative type"),
        (110, 160, "Amount"),
        (190, 160, "Remarks"),
        (25, 100, "Administration"),
        (110, 100, "40,292"),
        (190, 100, "No personnel cost"),
    ]
    if numeric_only:
        items = [(110, 100, "40,292")]
    for x, y, text in items:
        matrix = (
            f"0 1 -1 0 {x} {y}" if rotated and text == "40,292" else f"1 0 0 1 {x} {y}"
        )
        commands.append(f"BT /F1 7 Tf {matrix} Tm ({text}) Tj ET")
    stream = DecodedStreamObject()
    stream.set_data("\n".join(commands).encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    with path.open("wb") as output:
        writer.write(output)


def prediction() -> dict:
    return {
        "self_ref": "#/tables/0",
        "prov": [
            {
                "page_no": 1,
                "bbox": {
                    "l": 20,
                    "t": 180,
                    "r": 280,
                    "b": 60,
                    "coord_origin": "BOTTOMLEFT",
                },
            }
        ],
        "data": {"num_rows": 2, "num_cols": 3, "table_cells": []},
    }


class CoordinateTests(unittest.TestCase):
    def test_real_glyph_centers_recover_amount_column_and_ignore_gray_background(
        self,
    ) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "table.pdf"
            ruled_pdf(path)
            with pdfplumber.open(path) as source:
                geometry = vector_geometry(source.pages[0])
            pdf = pypdfium2.PdfDocument(path)
            page = pdf[0]
            result = repair_table(page, prediction(), geometry)
            page.close()
            pdf.close()
            self.assertEqual(result["status"], "repaired_candidate")
            self.assertEqual(result["num_cols"], 3)
            amount = next(
                c
                for c in result["table_data"]["table_cells"]
                if c["start_row_offset_idx"] == 1 and c["start_col_offset_idx"] == 1
            )
            self.assertEqual(amount["text"], "40,292")
            self.assertEqual(
                len(result["glyph_ledger"]),
                len({g["source_index"] for g in result["glyph_ledger"]}),
            )

    def test_large_grid_with_numeric_only_layer_is_not_accepted_as_complete(
        self,
    ) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sparse.pdf"
            ruled_pdf(path, numeric_only=True)
            with pdfplumber.open(path) as source:
                geometry = vector_geometry(source.pages[0])
            pdf = pypdfium2.PdfDocument(path)
            page = pdf[0]
            result = repair_table(page, prediction(), geometry)
            page.close()
            pdf.close()
            self.assertEqual(result["reason"], "sparse_text_layer_in_large_grid")

    def test_ambiguous_grid_does_not_get_arbitrary_assignment(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "table.pdf"
            ruled_pdf(path)
            with pdfplumber.open(path) as source:
                geometry = vector_geometry(source.pages[0])
            geometry["tables"] *= 2
            pdf = pypdfium2.PdfDocument(path)
            page = pdf[0]
            result = repair_table(page, prediction(), geometry)
            page.close()
            pdf.close()
            self.assertEqual(result["reason"], "ambiguous_ruled_grid")

    def test_rotated_cell_glyphs_are_flagged(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "table.pdf"
            ruled_pdf(path, rotated=True)
            with pdfplumber.open(path) as source:
                geometry = vector_geometry(source.pages[0])
            pdf = pypdfium2.PdfDocument(path)
            page = pdf[0]
            result = repair_table(page, prediction(), geometry)
            page.close()
            pdf.close()
            self.assertEqual(result["reason"], "source_glyph_assignment_unsafe")

    def test_encoding_and_sparse_checks_do_not_call_a_model(self) -> None:
        self.assertIn("source_text_encoding_suspect", source_quality("ÀÉÚ" * 100))
        self.assertIn("sparse_or_empty_text_layer", source_quality("0 621 621"))
        self.assertEqual(source_quality("重要施政計畫及年度目標" * 30), [])


class NativeAndInputTests(unittest.TestCase):
    def test_nested_native_table_text_is_preserved_without_office_or_ai(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "native.odt"
            xml = """<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0"><office:body><office:text><text:p>年度計畫</text:p><table:table><table:table-row><table:table-cell><text:p>外表</text:p><table:table><table:table-row><table:table-cell><text:p>內表目標</text:p></table:table-cell></table:table-row></table:table></table:table-cell></table:table-row></table:table></office:text></office:body></office:document-content>"""
            with zipfile.ZipFile(source, "w") as archive:
                archive.writestr("content.xml", xml)
            sample = {
                "id": "a" * 16,
                "format": "ODT",
                "year": 115,
                "coverage": [{"unit": "測試機關"}],
                "download_url": "https://example.gov.tw/plan.odt",
            }
            result = convert_native(sample, root / "out", source)
            self.assertEqual(result["output_tables"], 2)
            self.assertEqual(
                result["text_comparison"]["missing_character_instances"], 0
            )
            self.assertIn(
                "內表目標", (root / "out/sample.html").read_text(encoding="utf-8")
            )

    def test_wrong_snapshot_hash_is_rejected_before_conversion(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "original.pdf").write_bytes(b"changed source")
            sample = Sample(
                id="a" * 16,
                input="original.pdf",
                sha256="0" * 64,
                format="PDF",
                title="Test",
                version="test",
                download_url="https://example.gov.tw/source.pdf",
                coverage=[],
            )
            options = Options(root, root / "out", None, "soffice", False, False, True)
            with self.assertRaisesRegex(ValueError, "hash mismatch"):
                resolve_input(sample, options, root / "out")

    def test_input_path_cannot_escape_library(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = Sample(
                id="a" * 16,
                input="../outside.pdf",
                sha256="0" * 64,
                format="PDF",
                title="Test",
                version="test",
                download_url="https://example.gov.tw/source.pdf",
                coverage=[],
            )
            options = Options(root, root / "out", None, "soffice", False, False, True)
            with self.assertRaisesRegex(ValueError, "under --input-root"):
                resolve_input(sample, options, root / "out")

    def test_zip_member_bytes_are_checked_independently(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "source.zip"
            with zipfile.ZipFile(archive, "w") as stream:
                stream.writestr("plan.pdf", b"wrong member")
            digest = hashlib.sha256(archive.read_bytes()).hexdigest()
            sample = Sample(
                id="a" * 16,
                input="source.zip",
                sha256="0" * 64,
                format="PDF",
                title="Test",
                version="test",
                download_url="https://example.gov.tw/source.zip",
                coverage=[],
                archive_member="plan.pdf",
                archive_sha256=digest,
            )
            options = Options(root, root / "out", None, "soffice", False, False, True)
            with self.assertRaisesRegex(ValueError, "member hash mismatch"):
                resolve_input(sample, options, root / "out")


if __name__ == "__main__":
    unittest.main()


class ReportCompositionTests(unittest.TestCase):
    def test_source_markdown_links_stay_literal_inside_comparison_panel(self) -> None:
        from markdown_it import MarkdownIt
        from report import comparison
        from verify import PageReferences

        raw = "原文\n\n[合併結構](tables.json)\n\n![縣徽](assets/logo.jpeg)"
        card = comparison(
            "source",
            "原頁",
            "source.png",
            "converted/source.md",
            "converted/source.html",
            raw,
            "https://example.gov.tw/source",
        )
        rendered = MarkdownIt("commonmark", {"html": True}).render(card)
        parser = PageReferences()
        parser.feed(rendered)
        self.assertNotIn("tables.json", parser.references)
        self.assertNotIn("assets/logo.jpeg", parser.references)
        self.assertIn("converted/source.html", parser.references)
        self.assertIn("&#10;", card)
