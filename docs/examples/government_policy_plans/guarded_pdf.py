#!/usr/bin/env python3
"""Fixed-PDFium conversion with source-line repairs and an automatic review queue."""

import argparse
import csv
import hashlib
import html
import json
import re
import warnings
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from docling_core.types.doc import ImageRefMode
from docling_guard import GuardedPdfPipeline, export_with_original_formulas
from docling_guard.audit import audit_document, audit_line_ledger

from docling.backend.pypdfium2_backend import PyPdfiumDocumentBackend
from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions, TableFormerMode
from docling.document_converter import DocumentConverter, PdfFormatOption


def code_fingerprint():
    files = [
        Path(__file__),
        *sorted((Path(__file__).parent / "docling_guard").glob("*.py")),
    ]
    return hashlib.sha256(b"".join(p.read_bytes() for p in files)).hexdigest()


def make_converter():
    opts = PdfPipelineOptions(
        do_ocr=False,
        do_table_structure=True,
        generate_picture_images=True,
        generate_parsed_pages=True,
    )
    opts.table_structure_options.mode = TableFormerMode.ACCURATE
    return DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(
                backend=PyPdfiumDocumentBackend,
                pipeline_cls=GuardedPdfPipeline,
                pipeline_options=opts,
            )
        }
    )


def convert(converter, source, destination, page_range=(1, 9223372036854775807)):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    result = converter.convert(Path(source), page_range=page_range)
    result.document.save_as_json(
        destination / "document.json", image_mode=ImageRefMode.REFERENCED
    )
    export_doc, formula_warnings = export_with_original_formulas(result.document)
    export_doc.save_as_json(
        destination / "export-document.json", image_mode=ImageRefMode.REFERENCED
    )
    export_doc.save_as_markdown(
        destination / "document.md",
        image_mode=ImageRefMode.REFERENCED,
        traverse_pictures=True,
    )
    pipeline = converter._get_pipeline(InputFormat.PDF)
    events = [
        v
        for (hash_, _), v in pipeline.guard_audit.items()
        if hash_ == result.input.document_hash
    ]
    queue = list(formula_warnings) + audit_document(export_doc)
    pages = []
    for page in sorted(result.document.pages):
        raw = export_doc.export_to_markdown(page_no=page, traverse_pictures=True)
        (destination / f"page-{page:03d}.md").write_text(raw)
        event = next(
            (e for e in events if e["page"] == page),
            {"page": page, "warnings": [], "repairs": [], "lines": []},
        )
        event["repairs"].extend(
            c
            for c in pipeline.reading_order_model.ro_model.last_changes
            if c["page"] == page
        )
        event["warnings"].extend(audit_line_ledger(event))
        normalized = re.sub(r"\s|\\", "", html.unescape(raw))
        missing = [
            line["text"]
            for line in event["lines"]
            if re.sub(r"\s", "", pipeline.assemble_model.sanitize_text([line["text"]]))
            not in normalized
        ]
        if missing:
            event["warnings"].append(
                {
                    "kind": "body_lines_not_contiguous_in_export",
                    "needs_review": True,
                    "lines": missing,
                }
            )
        for warning in event["warnings"]:
            queue.append({"page": page, **warning})
        pages.append(event)
    status = {
        "status": str(result.status),
        "source": str(Path(source).resolve()),
        "source_hash": result.input.document_hash,
        "pages": list(result.document.pages),
        "backend": "PDFium (fixed)",
        "ocr": False,
        "pipeline": "GuardedPdfPipeline",
        "review_items": len(queue),
        "quality_status": "needs_review" if queue else "no_automatic_flags",
        "implementation_hash": code_fingerprint(),
        "versions": {p: version(p) for p in ["docling", "docling-core", "pypdfium2"]},
        "limits": "Automatic diagnostics and selected regression checks do not establish full human reading-order accuracy.",
    }
    (destination / "conversion.json").write_text(
        json.dumps(status, ensure_ascii=False, indent=2)
    )
    (destination / "source-lines.json").write_text(
        json.dumps(pages, ensure_ascii=False, indent=2)
    )
    (destination / "review-queue.json").write_text(
        json.dumps(queue, ensure_ascii=False, indent=2)
    )
    with (destination / "review-queue.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=["page", "kind", "context"])
        writer.writeheader()
        for item in queue:
            writer.writerow(
                {
                    "page": item.get("page", ",".join(map(str, item.get("pages", [])))),
                    "kind": item["kind"],
                    "context": json.dumps(item, ensure_ascii=False),
                }
            )
    return result, export_doc, status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--pages", help="Inclusive range, e.g. 5-7. Omit to convert the whole file."
    )
    args = parser.parse_args()
    page_range = (1, 9223372036854775807)
    if args.pages:
        p = [int(s) for s in args.pages.split("-")]
        page_range = (p[0], p[-1])
    _, _, status = convert(make_converter(), args.pdf, args.output, page_range)
    print(json.dumps(status, ensure_ascii=False))


if __name__ == "__main__":
    main()
