"""Verify generated files and isolated source regressions. Never patch outputs."""

import hashlib
import json
import re
import unicodedata
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

from io_utils import dump
from models import Outcome, SourceManifest
from native_xml import compare, visible


class PageReferences(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.references = []
        self.ids = []
        self.tables = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        data = dict(attrs)
        for key in ["href", "src"]:
            if data.get(key):
                self.references.append(data[key])
        if data.get("id"):
            self.ids.append(data["id"])
        if tag == "table":
            self.tables += 1


def verify_outputs(
    manifest: SourceManifest, outcomes: list[Outcome], output: Path, previews: bool
) -> dict:
    checks = Counter()
    failures = []

    def check(ok: bool, kind: str, context: str = "") -> None:
        checks[kind] += 1
        if not ok:
            failures.append({"kind": kind, "context": context})

    results = {o.id: o for o in outcomes}
    for sample in manifest.samples:
        if sample.id not in results:
            continue
        result = results[sample.id]
        folder = output / result.output
        check(result.status != "error", "conversion_completed", sample.id)
        if result.status == "error":
            continue
        check(
            result.automatic and result.source_sha256 == sample.sha256,
            "automatic_source_trace",
            sample.id,
        )
        md = (folder / "sample.md").read_text(encoding="utf-8")
        if sample.format != "PDF":
            audit = json.loads((folder / "audit.json").read_text(encoding="utf-8"))
            parser = PageReferences()
            parser.feed((folder / "sample.html").read_text(encoding="utf-8"))
            check(
                parser.tables == audit["source_tables"] == audit["output_tables"],
                "native_table_count",
                sample.id,
            )
            source = (folder / "source-text.txt").read_text(encoding="utf-8")
            check(
                compare(source, visible(md))["missing_character_instances"] == 0,
                "native_source_text_preserved",
                sample.id,
            )
            for asset in json.loads(
                (folder / "assets.json").read_text(encoding="utf-8")
            )["assets"]:
                check(
                    hashlib.sha256(
                        (folder / asset["local_path"]).read_bytes()
                    ).hexdigest()
                    == asset["sha256"],
                    "native_asset_bytes",
                    sample.id,
                )
            if previews:
                check(
                    (folder / "native-first-page.png").is_file(),
                    "native_automatic_preview",
                    sample.id,
                )
            if sample.format == "DOC":
                check(
                    len(list((folder / "normalized").glob("*.docx"))) == 1,
                    "doc_normalized_in_run",
                    sample.id,
                )
        else:
            fixed = json.loads(
                (folder / "export-document.json").read_text(encoding="utf-8")
            )
            original = json.loads(
                (folder / "model/export-document.json").read_text(encoding="utf-8")
            )
            restored = json.loads(json.dumps(fixed))
            for old, new in zip(original["tables"], restored["tables"]):
                new["data"] = old["data"]
            check(restored == original, "pdf_non_table_content_unchanged", sample.id)
            mapping = json.loads((folder / "page-map.json").read_text(encoding="utf-8"))
            for page in mapping:
                name = f"original-page-{page['original_page']:04d}"
                text = (folder / (name + ".md")).read_text(encoding="utf-8")
                check(
                    text.count("<table>") == page["model_tables"],
                    "pdf_table_html_spans",
                    sample.id + name,
                )
                pictures = [
                    p
                    for p in fixed["pictures"]
                    if p.get("image")
                    and any(v["page_no"] == page["selected_page"] for v in p["prov"])
                ]
                images = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", text)
                check(
                    len(images) == len(pictures),
                    "pdf_picture_references",
                    sample.id + name,
                )
                if previews:
                    check(
                        (folder / (name + ".png")).is_file(),
                        "pdf_automatic_preview",
                        sample.id + name,
                    )
            for path in folder.glob("page-*-table-*.json"):
                record = json.loads(path.read_text(encoding="utf-8"))
                index = int(record["table_ref"].rsplit("/", 1)[1])
                if record["status"] == "repaired_candidate":
                    expected = Counter(g["character"] for g in record["glyph_ledger"])
                    check(
                        expected
                        == Counter(
                            c
                            for cell in record["table_data"]["table_cells"]
                            for c in cell["text"]
                            if not c.isspace()
                        ),
                        "coordinate_source_inventory",
                        str(path.relative_to(output)),
                    )
                    check(
                        fixed["tables"][index]["data"] == record["table_data"],
                        "coordinate_data_used",
                        str(path.relative_to(output)),
                    )
                else:
                    check(
                        fixed["tables"][index] == original["tables"][index],
                        "rejected_table_not_modified",
                        str(path.relative_to(output)),
                    )
        for path in folder.rglob("*.html"):
            parser = PageReferences()
            parser.feed(path.read_text(encoding="utf-8"))
            for reference in parser.references:
                parts = urlsplit(reference)
                if parts.scheme or parts.netloc or not parts.path:
                    continue
                check(
                    (path.parent / unquote(parts.path)).is_file(),
                    "generated_local_reference",
                    str(path.relative_to(output)) + ": " + reference,
                )
    regression_checks(output, results, check)
    result = {
        "passed": not failures,
        "checks_executed": sum(checks.values()),
        "checks": dict(checks),
        "failures": failures,
        "manual_semantic_checks_performed_by_pipeline": False,
        "all_original_pages_verified": False,
        "no_llm_or_manual_content_patch": True,
    }
    dump(output / "verification.json", result)
    return result


def regression_checks(output: Path, results: dict[str, Outcome], check: object) -> None:
    # Frozen expectations belong to validation only. Repair modules never read them.
    def clean(t):
        return "".join(unicodedata.normalize("NFKC", t).split())

    def tables(sid: str, number: int) -> list[dict]:
        return [
            json.loads(p.read_text(encoding="utf-8"))
            for p in (output / "converted" / sid).glob(
                f"page-{number:04d}-table-*.json"
            )
        ]

    sid = "52e8ef5ea492e7f1"
    if sid in results and results[sid].status != "error":
        row = tables(sid, 2)[0]["table_data"]["table_cells"]
        general = next(
            c["start_row_offset_idx"]
            for c in row
            if c["start_col_offset_idx"] == 0 and "一般行政" in clean(c["text"])
        )

        def at(col):
            return next(
                clean(c["text"])
                for c in row
                if c["start_row_offset_idx"] == general
                and c["start_col_offset_idx"] == col
            )

        check(at(2) == "40,292", "gold_amount_correct_column")
        check(at(3) == "不含人事費191,983千元", "gold_remarks_correct_column")
        check(
            Counter(re.findall(r"\d[\d,]*", "\n".join(c["text"] for c in row)))
            == Counter(
                [
                    "40,292",
                    "191,983",
                    "170,899",
                    "193,050",
                    "191,983",
                    "1,067",
                    "404,241",
                ]
            ),
            "gold_all_seven_amounts",
        )
    sid = "e1fc80a5c82f974c"
    if sid in results and results[sid].status != "error":
        t = tables(sid, 12)[0]
        cells = t["table_data"]["table_cells"]
        check(t["num_cols"] == 12, "gold_no_background_phantom_columns")
        check(
            any(clean(c["text"]) == "新增風險對策" for c in cells)
            and any(clean(c["text"]) == "負責單位" for c in cells),
            "gold_separate_risk_headers",
        )
    sid = "9d1c1de17da427ea"
    if sid in results and results[sid].status != "error":
        t = tables(sid, 321)[0]
        check(
            t["status"] == "needs_review"
            and t["reason"] == "sparse_text_layer_in_large_grid",
            "gold_sparse_layer_not_accepted",
        )


def verify_report(output: Path) -> dict:
    parser = PageReferences()
    parser.feed((output / "report.html").read_text(encoding="utf-8"))
    ids = set(parser.ids)
    failures = []
    checked = 0
    for reference in parser.references:
        parts = urlsplit(reference)
        if parts.scheme or parts.netloc:
            continue
        checked += 1
        valid = (
            (output / unquote(parts.path)).is_file()
            if parts.path
            else (not parts.fragment or unquote(parts.fragment) in ids)
        )
        if not valid:
            failures.append(reference)
    result = {
        "passed": not failures,
        "local_references_checked": checked,
        "broken_references": failures,
        "browser_layout_verified": False,
    }
    dump(output / "report-verification.json", result)
    return result
