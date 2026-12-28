# ruff: noqa: RUF001
# Keep Traditional Chinese punctuation and frozen source excerpts intact.
"""Parse ODT/DOCX XML without an LLM or rendered-page text extraction."""

import collections
import csv
import hashlib
import html
import json
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "t": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


def local(tag):
    return tag.rsplit("}", 1)[-1]


def attr(e, prefix, name, default=None):
    return e.get("{" + NS[prefix] + "}" + name, default)


def norm(s):
    return "".join(
        c
        for c in unicodedata.normalize("NFKC", s)
        if not c.isspace() and unicodedata.category(c) not in ["Cf", "Cc"]
    )


def compare(source, output):
    a, b = norm(source), norm(output)
    ca, cb = collections.Counter(a), collections.Counter(b)
    lost = ca - cb

    def grams(s):
        return collections.Counter(s[i : i + 5] for i in range(max(0, len(s) - 4)))

    ga, gb = grams(a), grams(b)
    return {
        "reference_characters": len(a),
        "output_characters": len(b),
        "character_retention": round(sum((ca & cb).values()) / len(a), 6)
        if a
        else None,
        "missing_character_instances": sum(lost.values()),
        "missing_character_examples": "".join(
            k * min(v, 8) for k, v in lost.most_common(18)
        ),
        "fivegram_retention": round(sum((ga & gb).values()) / sum(ga.values()), 6)
        if ga
        else None,
    }


class TextOnly(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def visible(s):
    s = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", s)
    p = TextOnly()
    p.feed(s)
    return "".join(p.parts)


def metadata(s):
    names = "、".join(c["unit"] for c in s["coverage"])
    return (
        "# "
        + names
        + " "
        + str(s["year"])
        + "年格式實測\n\n[官方原始檔]("
        + s["download_url"]
        + ")\n\n"
    )


def split_tables(body):
    end = 0
    start = 0
    depth = 0
    for m in re.finditer(r"</?table\b[^>]*>", body):
        closing = m.group().startswith("</")
        if not closing:
            if depth == 0:
                if m.start() > end:
                    yield False, body[end : m.start()]
                start = m.start()
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                end = m.end()
                yield True, body[start:end]
    if end < len(body):
        yield False, body[end:]


def rich_to_html(body):
    chunks = []
    for is_table, part in split_tables(body):
        if is_table:
            chunks.append(part)
        else:
            p = html.escape(part)
            p = re.sub(
                r"!\[([^\]]*)\]\(([^)]+)\)",
                r'<figure><img alt="\1" src="\2"></figure>',
                p,
            )
            p = re.sub(r"\[([^\]]*)\]\(([^)]+)\)", r'<a href="\2">\1</a>', p)
            chunks.append('<div class="prose">' + p + "</div>")
    return "".join(chunks)


def write_html(folder, body):
    # Native table markup, including nested tables, is retained.
    css = "body{font:16px/1.7 system-ui;margin:28px;color:#222}.prose{white-space:pre-wrap}table{border-collapse:collapse;width:100%;margin:18px 0}td,th{border:1px solid #999;padding:6px;vertical-align:top;white-space:pre-wrap}img{max-width:100%}figure{margin:12px 0}"
    (folder / "sample.html").write_text(
        '<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><style>'
        + css
        + "</style><body>"
        + rich_to_html(body)
        + "</body></html>",
        encoding="utf-8",
    )


@dataclass
class NativeTreeParser:
    """Preserve native table hierarchy and source text as separate operations."""

    odt: bool
    dest: Path
    media: dict[str, str]
    rels: dict[str, dict]
    image_refs: list[str]
    external_refs: list[str]
    tables: list[dict]

    def inline(self, e):
        k = local(e.tag)
        if self.odt:
            if k == "s":
                return " " * int(attr(e, "text", "c", "1"))
            if k == "tab":
                return "\t"
            if k == "line-break":
                return "\n"
        else:
            if k in ["pPr", "rPr", "tblPr", "tcPr", "instrText"]:
                return ""
            if k == "tab":
                return "\t"
            if k in ["br", "cr"]:
                return "\n"
        if k in ["image", "blip"]:
            target = (
                attr(e, "xlink", "href")
                if self.odt
                else self.rels.get(attr(e, "r", "embed"), {}).get("Target")
            )
            if target:
                zipname = target.lstrip("./") if self.odt else "word/" + target
                ref = self.media.get(zipname)
                if ref:
                    self.image_refs.append(ref)
                    return (
                        "\n"
                        + (
                            "![原始圖像]("
                            if Path(ref).suffix.lower()
                            in [".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp"]
                            else "[原始圖檔]("
                        )
                        + ref
                        + ")\n"
                    )
                self.external_refs.append(target)
                return "\n[原文件圖像連結](" + target + ")\n"
        text = e.text or "" if self.odt or k in ["t", "delText"] else ""
        for child in e:
            text += self.inline(child)
            if self.odt:
                text += child.tail or ""
        return text + ("\n" if k in ["p", "h"] else "")

    def table(self, e):
        nr = len(self.tables) + 1
        entry = {"index": nr, "rows": [], "source_xml": f"table-{nr:03d}.xml"}
        self.tables.append(entry)
        (self.dest / entry["source_xml"]).write_bytes(ET.tostring(e, encoding="utf-8"))
        if self.odt:

            def own_rows(parent):
                for child in parent:
                    if local(child.tag) == "table-row":
                        yield child
                    elif local(child.tag) in [
                        "table-row-group",
                        "table-header-rows",
                        "table-rows",
                    ]:
                        yield from own_rows(child)

            rows = own_rows(e)
            for ri, row in enumerate(rows):
                cells = []
                for cell in row:
                    k = local(cell.tag)
                    if k not in ["table-cell", "covered-table-cell"]:
                        continue
                    repeat = int(attr(cell, "t", "number-columns-repeated", "1"))
                    if repeat > 200:
                        raise ValueError("ODT repeated cell requires explicit handling")
                    for _ in range(repeat):
                        cells.append(
                            {
                                "text": self.inline(cell),
                                "html": rich_to_html(self.blocks(cell)),
                                "rowspan": int(
                                    attr(cell, "t", "number-rows-spanned", "1")
                                ),
                                "colspan": int(
                                    attr(cell, "t", "number-columns-spanned", "1")
                                ),
                                "covered": k == "covered-table-cell",
                            }
                        )
                for _ in range(int(attr(row, "t", "number-rows-repeated", "1"))):
                    entry["rows"].append(cells)
        else:
            active = {}
            for ri, row in enumerate(e.findall("w:tr", NS)):
                cells = []
                col = 0
                for cell in row.findall("w:tc", NS):
                    grid = cell.find("w:tcPr/w:gridSpan", NS)
                    width = int(attr(grid, "w", "val", "1")) if grid is not None else 1
                    vm = cell.find("w:tcPr/w:vMerge", NS)
                    cont = vm is not None and attr(vm, "w", "val") != "restart"
                    text = self.inline(cell)
                    item = {
                        "text": text,
                        "html": rich_to_html(self.blocks(cell)),
                        "rowspan": 1,
                        "colspan": width,
                        "covered": cont,
                    }
                    if cont and col in active:
                        active[col]["rowspan"] += 1
                        if text.strip():
                            active[col]["text"] += "\n" + text
                            active[col]["html"] += "<br>" + item["html"]
                    elif vm is not None:
                        active[col] = item
                    else:
                        active.pop(col, None)
                    cells.append(item)
                    col += width
                entry["rows"].append(cells)
        out = ['<table data-native-table="' + str(nr) + '">']
        for row in entry["rows"]:
            out.append("<tr>")
            for cell in row:
                if cell["covered"]:
                    continue
                out.append(
                    '<td rowspan="'
                    + str(cell["rowspan"])
                    + '" colspan="'
                    + str(cell["colspan"])
                    + '">'
                    + cell["html"]
                    + "</td>"
                )
            out.append("</tr>")
        out.append("</table>")
        return "\n".join(out)

    def blocks(self, e, depth=0):
        k = local(e.tag)
        if k in ["tracked-changes", "sequence-decls"]:
            return ""
        if k in ["table", "tbl"]:
            return self.table(e)
        if k in ["p", "h"]:
            text = self.inline(e)
            return ("### " if k == "h" else "") + text + "\n\n"
        if k == "list":
            return (
                "".join("- " + self.blocks(c, depth + 1).strip() + "\n" for c in e)
                + "\n"
            )
        return "".join(self.blocks(c, depth) for c in e)


def convert_native(s: dict, dest: Path, source: Path) -> dict:
    dest.mkdir(parents=True, exist_ok=True)
    normalized = s["format"] == "DOC"
    z = zipfile.ZipFile(source)
    odt = s["format"] == "ODT"
    xmlname = "content.xml" if odt else "word/document.xml"
    root = ET.fromstring(z.read(xmlname))
    body = root.find(".//office:text", NS) if odt else root.find("w:body", NS)
    assert body is not None
    tagcounts = collections.Counter(local(e.tag) for e in body.iter())
    assets = []
    media = {}
    for name in z.namelist():
        if name.endswith("/") or not name.startswith(
            ("Pictures/", "word/media/", "word/embeddings/", "word/charts/", "Object ")
        ):
            continue
        if ".." in Path(name).parts:
            raise ValueError("Unsafe archive asset path")
        data = z.read(name)
        target = dest / "assets" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        media[name] = str(target.relative_to(dest))
        assets.append(
            {
                "archive_path": name,
                "local_path": media[name],
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
            }
        )
    rels = {}
    if not odt and "word/_rels/document.xml.rels" in z.namelist():
        for e in ET.fromstring(z.read("word/_rels/document.xml.rels")):
            rels[e.get("Id")] = e.attrib
    (dest / "source-main.xml").write_bytes(z.read(xmlname))
    for name in [
        "styles.xml",
        "word/numbering.xml",
        "word/styles.xml",
        "word/_rels/document.xml.rels",
    ]:
        if name in z.namelist():
            (dest / name.replace("/", "_")).write_bytes(z.read(name))
    image_refs = []
    external_refs = []

    tables = []

    parser = NativeTreeParser(odt, dest, media, rels, image_refs, external_refs, tables)
    converted = parser.blocks(body)
    # Baseline reads all source textual nodes independently of conversion branches.
    source_text = (
        "".join(
            (e.text or "")
            for e in body.iter()
            if local(e.tag) in (["p", "h", "span", "a"] if odt else ["t", "delText"])
        )
        if not odt
        else "".join(body.itertext())
    )
    (dest / "source-text.txt").write_text(source_text, encoding="utf-8")
    main_cmp = compare(source_text, visible(converted))
    (dest / "sample.md").write_text(
        metadata(s)
        + "此檔為原生XML全文轉換；合併儲存格用HTML表格。自動編號格式未完整重建，原設定另存。\n\n"
        + converted,
        encoding="utf-8",
    )
    (dest / "tables.json").write_text(
        json.dumps(tables, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    for t in tables:
        with (dest / f"table-{t['index']:03d}.csv").open(
            "w", newline="", encoding="utf-8-sig"
        ) as f:
            w = csv.writer(f)
            for row in t["rows"]:
                vals = []
                for cell in row:
                    vals.append("" if cell["covered"] else cell["text"])
                    if not odt:
                        vals.extend([""] * (cell["colspan"] - 1))
                w.writerow(vals)
    (dest / "assets.json").write_text(
        json.dumps(
            {
                "assets": assets,
                "inline_image_refs": image_refs,
                "external_refs": external_refs,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    auxiliary = []
    for name in z.namelist():
        if not odt and re.match(
            r"word/(header\d+|footer\d+|footnotes|endnotes|comments)\.xml$", name
        ):
            rr = ET.fromstring(z.read(name))
            text = "".join((e.text or "") for e in rr.iter() if local(e.tag) == "t")
            if text.strip():
                auxiliary.append({"part": name, "text": text})
    if odt and "styles.xml" in z.namelist():
        st = ET.fromstring(z.read("styles.xml"))
        for el in st.iter():
            if local(el.tag) in ["header", "footer", "header-left", "footer-left"]:
                text = "".join(el.itertext())
                if text.strip():
                    auxiliary.append(
                        {"part": "styles.xml:" + local(el.tag), "text": text}
                    )
    (dest / "auxiliary-text.json").write_text(
        json.dumps(auxiliary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    tail = "\n\n[原生表格與合併關係JSON](tables.json)；每張表另存table-NNN.csv，CSV不保留合併儲存格。\n"
    if auxiliary:
        tail += "\n[頁首頁尾等另存文字](auxiliary-text.json)\n"
    (dest / "sample.md").write_text(
        (dest / "sample.md").read_text(encoding="utf-8") + tail, encoding="utf-8"
    )
    write_html(dest, metadata(s) + converted)
    merged = sum(
        c["rowspan"] > 1 or c["colspan"] > 1
        for t in tables
        for row in t["rows"]
        for c in row
        if not c["covered"]
    )
    result = {
        "id": s["id"],
        "mode": "native_full_xml",
        "source_format": s["format"],
        "doc_normalized_to_docx": normalized,
        "source_tables": tagcounts["table"] + tagcounts["tbl"],
        "output_tables": len(tables),
        "source_cells": tagcounts["table-cell"] + tagcounts["tc"],
        "merged_origin_cells": merged,
        "covered_or_vmerge_cells": tagcounts["covered-table-cell"]
        + tagcounts["vMerge"],
        "automatic_numbering_nodes": tagcounts["list-item"] + tagcounts["numPr"],
        "native_image_nodes": tagcounts["image"] + tagcounts["blip"],
        "image_links_written": len(image_refs),
        "extracted_assets": len(assets),
        "external_refs": external_refs,
        "auxiliary_parts": [a["part"] for a in auxiliary],
        "text_comparison": main_cmp,
        "unverified": ["頁面版面與逐字人工校對未全檢", "自動編號樣式未完整重建"]
        if tagcounts["list-item"] + tagcounts["numPr"]
        else ["頁面版面與逐字人工校對未全檢"],
    }
    if normalized:
        result["unverified"] += ["DOC轉DOCX是否遺失舊版特殊物件未全檢"]
    (dest / "audit.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    z.close()
    return result
