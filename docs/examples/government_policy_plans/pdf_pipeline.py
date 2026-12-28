"""Run the guarded layout model, then rebuild safe tables from source coordinates."""

import csv
import hashlib
import html
import json
import shutil
from collections import Counter
from pathlib import Path

import pdfplumber
import pypdfium2 as pdfium
import pypdfium2.raw as raw
from docling_core.types.doc import DoclingDocument, ImageRefMode
from guarded_pdf import convert
from io_utils import dump, write_markdown
from models import Sample
from pdfplumber.utils import rect_to_edges
from pypdf import PdfReader
from table_coordinates import iou, repair_table, top_bbox


def character_signature(page: pdfium.PdfPage) -> str:
    text = page.get_textpage()
    records = [
        (raw.FPDFText_GetUnicode(text, i), text.get_charbox(i))
        for i in range(text.count_chars())
    ]
    text.close()
    return hashlib.sha256(
        json.dumps([page.get_size(), page.get_rotation(), records]).encode()
    ).hexdigest()


def source_quality(text: str) -> list[str]:
    characters = [c for c in text if not c.isspace()]
    n = len(characters)
    cjk = sum("\u3400" <= c <= "\u9fff" for c in characters)
    extended = sum("\u00c0" <= c <= "\u024f" for c in characters)
    flags = []
    if n > 150 and cjk / n < 0.15 and extended / n > 0.15:
        flags.append("source_text_encoding_suspect")
    if n < 40:
        flags.append("sparse_or_empty_text_layer")
    return flags


def vector_geometry(page: pdfplumber.page.Page) -> dict:
    # Filled text backgrounds are not borders. Thin rectangles can be real rules.
    edges = [e for e in page.edges if e["object_type"] == "line"]
    for rect in page.rects:
        w, h = rect["width"], rect["height"]
        if (min(w, h) <= 2 and max(w, h) >= 4) or (min(w, h) >= 18 and rect["stroke"]):
            edges.extend(
                e for e in rect_to_edges(rect) if max(e["width"], e["height"]) >= 4
            )
    vertical = [e for e in edges if e["orientation"] == "v"]
    horizontal = [e for e in edges if e["orientation"] == "h"]
    settings = {
        "vertical_strategy": "explicit",
        "horizontal_strategy": "explicit",
        "explicit_vertical_lines": vertical,
        "explicit_horizontal_lines": horizontal,
    }
    found = (
        page.find_tables(settings)
        if len(vertical) >= 2 and len(horizontal) >= 2
        else []
    )
    tables = []
    for table in found:
        cells = sorted(
            {tuple(c) for row in table.rows for c in row.cells if c is not None}
        )
        tables.append({"bbox": list(table.bbox), "cells": [list(c) for c in cells]})
    return {"width": page.width, "height": page.height, "tables": tables}


def table_html(data: dict) -> str:
    parts = ["<table><tbody>"]
    for row in range(data["num_rows"]):
        parts.append("<tr>")
        cells = sorted(
            (c for c in data["table_cells"] if c["start_row_offset_idx"] == row),
            key=lambda c: c["start_col_offset_idx"],
        )
        for cell in cells:
            tag = "th" if cell.get("column_header") else "td"
            attrs = ""
            if cell["row_span"] > 1:
                attrs += ' rowspan="' + str(cell["row_span"]) + '"'
            if cell["col_span"] > 1:
                attrs += ' colspan="' + str(cell["col_span"]) + '"'
            parts.append(
                "<"
                + tag
                + attrs
                + ">"
                + html.escape(cell["text"]).replace("\n", "<br>")
                + "</"
                + tag
                + ">"
            )
        parts.append("</tr>")
    return "".join(parts) + "</tbody></table>"


def render_page(page: pdfium.PdfPage, target: Path) -> None:
    bitmap = page.render(scale=1.5)
    bitmap.to_pil().save(target)
    bitmap.close()


def verify_table(page: pdfium.PdfPage, repaired: dict) -> None:
    """Re-query the source independently. Every eligible glyph must appear once."""
    text = page.get_textpage()
    height = page.get_height()
    box = repaired["source_grid_bbox"]
    source = {}
    for i in range(text.count_chars()):
        code = raw.FPDFText_GetUnicode(text, i)
        char = chr(code) if code else ""
        line_value, b, r, t = text.get_charbox(i)
        cx, cy = (line_value + r) / 2, height - (b + t) / 2
        if (
            char
            and not char.isspace()
            and box[0] <= cx < box[2]
            and box[1] <= cy < box[3]
        ):
            source[i] = char
    ledger = repaired["glyph_ledger"]
    if len(ledger) != len({g["source_index"] for g in ledger}):
        raise ValueError("A source glyph appears twice")
    if source != {g["source_index"]: g["character"] for g in ledger}:
        raise ValueError("A source glyph was lost or changed")
    if Counter(source.values()) != Counter(
        c
        for cell in repaired["table_data"]["table_cells"]
        for c in cell["text"]
        if not c.isspace()
    ):
        raise ValueError("Table text differs from source characters")
    assigned = []
    occupancy = [[0] * repaired["num_cols"] for _ in range(repaired["num_rows"])]
    for cell in repaired["cells_with_glyph_indices"]:
        bounds = cell["bbox"]
        assigned.extend(cell["source_glyph_indices"])
        for i in cell["source_glyph_indices"]:
            line_value, b, r, t = text.get_charbox(i)
            if not (
                bounds["l"] <= (line_value + r) / 2 < bounds["r"]
                and bounds["t"] <= height - (b + t) / 2 < bounds["b"]
            ):
                raise ValueError("A glyph is assigned outside its source cell")
        for row in range(cell["start_row_offset_idx"], cell["end_row_offset_idx"]):
            for col in range(cell["start_col_offset_idx"], cell["end_col_offset_idx"]):
                occupancy[row][col] += 1
    text.close()
    if Counter(assigned) != Counter(source.keys()) or any(
        n != 1 for row in occupancy for n in row
    ):
        raise ValueError("Cell partition has a gap, overlap, or repeated glyph")


def save_csv(path: Path, data: dict) -> None:
    grid = [[""] * data["num_cols"] for _ in range(data["num_rows"])]
    for cell in data["table_cells"]:
        grid[cell["start_row_offset_idx"]][cell["start_col_offset_idx"]] = cell["text"]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream).writerows(grid)


def convert_pdf(
    sample: Sample, source: Path, dest: Path, converter: object, previews: bool
) -> dict:
    original_pdf = pdfium.PdfDocument(source)
    pages = (
        sample.pages
        if sample.pages is not None
        else list(range(1, len(original_pdf) + 1))
    )
    if (
        not pages
        or len(set(pages)) != len(pages)
        or any(n < 1 or n > len(original_pdf) for n in pages)
    ):
        raise ValueError("Invalid or repeated physical page number")
    mini = dest / "selected-input.pdf"
    selected = pdfium.PdfDocument.new()
    selected.import_pages(original_pdf, [n - 1 for n in pages])
    selected.save(mini)
    for i, n in enumerate(pages):
        a, b = original_pdf[n - 1], selected[i]
        if character_signature(a) != character_signature(b):
            raise ValueError(
                "Page selection changed Unicode, glyph boxes, size, or rotation"
            )
        a.close()
        b.close()
    selected.close()
    quality = []
    for i in range(len(original_pdf)):
        page = original_pdf[i]
        text = page.get_textpage()
        quality.append({"page": i + 1, "flags": source_quality(text.get_text_range())})
        text.close()
        page.close()
    raw_dir = dest / "model"
    _, _, status = convert(converter, mini, raw_dir)
    if status["status"] != "ConversionStatus.SUCCESS":
        raise RuntimeError("Docling conversion did not complete: " + status["status"])
    original = json.loads(
        (raw_dir / "export-document.json").read_text(encoding="utf-8")
    )
    fixed = json.loads(json.dumps(original))
    model_bytes = (raw_dir / "export-document.json").read_bytes()
    records = []
    page_records = []
    grids = []
    with pdfplumber.open(source) as geometry_pdf:
        for ti, predicted in enumerate(original["tables"]):
            selected_page = predicted["prov"][0]["page_no"]
            number = pages[selected_page - 1]
            geometry = vector_geometry(geometry_pdf.pages[number - 1])
            page = original_pdf[number - 1]
            result = (
                repair_table(page, predicted, geometry)
                if len(predicted["prov"]) == 1
                else {
                    "status": "needs_review",
                    "reason": "multi_page_table_requires_review",
                }
            )
            result.update(
                {
                    "sample_id": sample.id,
                    "original_page": number,
                    "selected_page": selected_page,
                    "table_ref": predicted["self_ref"],
                    "source_url": sample.download_url,
                    "model_table_data": predicted["data"],
                }
            )
            if result["status"] == "repaired_candidate":
                verify_table(page, result)
                fixed["tables"][ti]["data"] = result["table_data"]
                a, b = (
                    predicted["data"]["table_cells"],
                    result["table_data"]["table_cells"],
                )

                def key(c):
                    return (
                        c["start_row_offset_idx"],
                        c["end_row_offset_idx"],
                        c["start_col_offset_idx"],
                        c["end_col_offset_idx"],
                        "".join(c["text"].split()),
                    )

                result["content_or_spans_changed"] = Counter(map(key, a)) != Counter(
                    map(key, b)
                )
                result["source_model_inventory_different"] = Counter(
                    "".join("".join(c["text"].split()) for c in a)
                ) != Counter("".join("".join(c["text"].split()) for c in b))
            result["manual_semantic_review_required"] = True
            dump(dest / f"page-{number:04d}-table-{ti + 1:03d}.json", result)
            records.append(result)
            page.close()
        # Table data is the only part changed by this stage.
        restored = json.loads(json.dumps(fixed))
        for a, b in zip(original["tables"], restored["tables"]):
            b["data"] = a["data"]
        if (
            restored != original
            or (raw_dir / "export-document.json").read_bytes() != model_bytes
        ):
            raise ValueError(
                "Table repair changed the source model or non-table content"
            )
        for asset_dir in raw_dir.glob("export-document_artifacts"):
            shutil.copytree(asset_dir, dest / asset_dir.name, dirs_exist_ok=True)
        dump(dest / "export-document.json", fixed)
        document = DoclingDocument.model_validate(fixed)
        whole = []
        for selected_no, number in enumerate(pages, 1):
            tables = [
                t
                for t in document.tables
                if any(p.page_no == selected_no for p in t.prov)
            ]
            markdown = document.export_to_markdown(
                page_no=selected_no,
                traverse_pictures=True,
                image_mode=ImageRefMode.REFERENCED,
            )
            for j, table in enumerate(tables, 1):
                old = table.export_to_markdown(doc=document)
                if old not in markdown:
                    raise ValueError("Cannot locate the table export")
                markdown = markdown.replace(
                    old, table_html(table.data.model_dump(mode="json")), 1
                )
                save_csv(
                    dest / f"original-page-{number:04d}-table-{j:02d}.csv",
                    table.data.model_dump(mode="json"),
                )
            write_markdown(dest / f"original-page-{number:04d}.md", markdown)
            whole.append(f"## PDF第{number}頁\n\n" + markdown)
            dump(
                dest / f"original-page-{number:04d}-tables.json",
                [t.model_dump(mode="json") for t in tables],
            )
            geometry = vector_geometry(geometry_pdf.pages[number - 1])
            model_boxes = [
                top_bbox(t["prov"][0], geometry["height"])
                for t in original["tables"]
                if t["prov"][0]["page_no"] == selected_no
            ]
            unmatched = [
                g
                for g in geometry["tables"]
                if len(g["cells"]) >= 4
                and not any(iou(g["bbox"], b) >= 0.65 for b in model_boxes)
            ]
            grids.extend(
                {
                    "sample_id": sample.id,
                    "original_page": number,
                    "bbox": g["bbox"],
                    "cells": len(g["cells"]),
                    "manual_review_required": True,
                }
                for g in unmatched
            )
            page = original_pdf[number - 1]
            if previews:
                render_page(page, dest / f"original-page-{number:04d}.png")
            text = page.get_textpage()
            source_text = text.get_text_range()
            text.close()
            page.close()
            dump(
                dest / f"source-pdfium-{number:04d}.json",
                {"text": source_text, "quality_flags": quality[number - 1]["flags"]},
            )
            own = [r for r in records if r["original_page"] == number]
            page_records.append(
                {
                    "original_page": number,
                    "selected_page": selected_no,
                    "model_tables": len(tables),
                    "coordinate_tables": sum(
                        r["status"] == "repaired_candidate" for r in own
                    ),
                    "retained_model_tables": sum(
                        r["status"] != "repaired_candidate" for r in own
                    ),
                    "unmatched_grids": len(unmatched),
                    "quality_flags": quality[number - 1]["flags"],
                }
            )
    original_pdf.close()
    write_markdown(
        dest / "sample.md",
        "[官方原始檔](" + sample.download_url + ")\n\n" + "\n\n".join(whole),
    )
    annotations = []
    reader = PdfReader(source)
    for n, page in enumerate(reader.pages, 1):
        for annotation in page.get("/Annots", []):
            obj = annotation.get_object()
            annotations.append(
                {
                    "page": n,
                    "subtype": str(obj.get("/Subtype")),
                    "rect": str(obj.get("/Rect")),
                    "destination": str(obj.get("/Dest")),
                    "action": str(obj.get("/A")),
                }
            )
    dump(dest / "annotations.json", annotations)
    dump(dest / "source-quality-all-pages.json", quality)
    dump(dest / "page-map.json", page_records)
    dump(dest / "unmatched-grid-candidates.json", grids)
    return {
        "pages": pages,
        "total_pages": len(quality),
        "table_records": records,
        "unmatched_grids": grids,
        "source_quality": quality,
        "page_records": page_records,
        "model_review_queue": json.loads(
            (raw_dir / "review-queue.json").read_text(encoding="utf-8")
        ),
        "body_events": json.loads(
            (raw_dir / "source-lines.json").read_text(encoding="utf-8")
        ),
        "model_status": status,
        "pictures": len(document.pictures),
        "annotations": len(annotations),
        "all_coordinate_checks_passed": True,
    }
