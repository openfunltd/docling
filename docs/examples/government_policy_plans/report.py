# ruff: noqa: RUF001
# Keep Traditional Chinese punctuation and frozen source excerpts intact.
"""Build the final report from machine outputs. No case-specific content repair."""

import csv
import html
import json
from collections import Counter
from pathlib import Path

from io_utils import STYLE, dump
from markdown_it import MarkdownIt
from models import Outcome, SourceManifest

LABELS = {
    "source_text_encoding_suspect": "文字層疑似錯碼",
    "sparse_or_empty_text_layer": "可用文字層稀少／空白",
    "no_matching_ruled_grid": "無可靠對應格線",
    "source_glyph_assignment_unsafe": "字元缺碼、方向或歸格不安全",
    "grid_has_gaps_or_overlaps": "格線缺口或重疊",
    "sparse_text_layer_in_large_grid": "表格大但可讀文字太少",
    "unmatched_vector_grid": "格線候選未對上模型表格",
    "table_semantics_and_cross_page_review": "欄位語意與跨頁承接需驗收",
    "picture_semantics_not_ocr": "圖片語意未OCR",
    "automatic_numbering_not_fully_rebuilt": "自動編號未完整重建",
    "merged_and_nested_table_semantics": "合併／巢狀表語意需驗收",
    "legacy_doc_objects_not_fully_verified": "舊DOC物件未全面驗收",
    "page_layout_and_semantics_not_fully_verified": "版面與語意未全面人工驗收",
}


def link(label: str, target: str) -> str:
    return (
        "["
        + label.replace("[", "［").replace("]", "］")
        + "]("
        + target.replace("(", "%28").replace(")", "%29")
        + ")"
    )


def table(headers: list[str], rows: list[list]) -> str:
    def clean(v):
        return str(v).replace("|", "／").replace("\n", "；")

    return (
        "| "
        + " | ".join(headers)
        + " |\n|"
        + "|".join("---" for _ in headers)
        + "|\n"
        + "".join("| " + " | ".join(clean(v) for v in row) + " |\n" for row in rows)
        + "\n"
    )


def comparison(
    sid: str, label: str, image: str, markdown: str, reader: str, raw: str, url: str
) -> str:
    def esc(t):
        return html.escape(t, quote=True)

    return (
        '<section class="case-comparison" id="case-'
        + sid
        + '" data-case="'
        + sid
        + '"><div class="compare-grid"><figure><figcaption>'
        + esc(label)
        + ' · <a href="'
        + esc(url)
        + '">官方原檔</a></figcaption><img loading="lazy" src="'
        + esc(image)
        + '" alt="原頁"></figure><div><select data-default-method="final" disabled><option value="final">最終自動轉換結果</option></select><div role="tablist"><button role="tab" data-view="markdown" id="'
        + sid
        + '-tab-markdown">實際Markdown</button><button role="tab" data-view="reader" id="'
        + sid
        + '-tab-reader">轉換閱讀版</button></div><div class="compare-version" data-method="final"><div class="compare-panel" role="tabpanel" data-view="markdown" id="'
        + sid
        + '-final-markdown" hidden><pre><code>'
        + esc(raw).replace("\n", "&#10;").replace("\r", "&#13;")
        + '</code></pre></div><div class="compare-panel" role="tabpanel" data-view="reader" id="'
        + sid
        + '-final-reader"><iframe src="'
        + esc(reader)
        + '" title="轉換閱讀版" loading="lazy" sandbox="allow-same-origin"></iframe></div></div><p><a href="'
        + esc(markdown)
        + '">下載Markdown</a> · <a href="'
        + esc(reader)
        + '">獨立閱讀</a></p></div></div></section>'
    )


def build_report(
    manifest: SourceManifest, outcomes: list[Outcome], output: Path
) -> None:
    by_id = {s.id: s for s in manifest.samples}
    success = [o for o in outcomes if o.status != "error"]
    metrics = Counter()
    for result in success:
        metrics.update(
            {
                k: v
                for k, v in result.metrics.items()
                if isinstance(v, (int, float)) and not k.endswith("_proxy")
            }
        )
    table_records = []
    unmatched = []
    for result in success:
        if result.format != "PDF":
            continue
        for path in sorted((output / result.output).glob("page-*-table-*.json")):
            table_records.append(json.loads(path.read_text(encoding="utf-8")))
        unmatched += json.loads(
            (output / result.output / "unmatched-grid-candidates.json").read_text(
                encoding="utf-8"
            )
        )
    records = []
    for result in outcomes:
        sample = by_id[result.id]
        record = {
            "sample_id": result.id,
            "機關或縣市": "、".join(dict.fromkeys(c.unit for c in sample.coverage)),
            "年度": sample.year,
            "格式": sample.format,
            "官方原始資料網址": sample.download_url,
            "官方來源頁": sample.source_page or "",
            "原檔SHA256": sample.sha256,
            "自動轉換結果": result.status,
            "原PDF頁碼": "、".join(map(str, result.pages)),
            "表格結果": f"模型{result.metrics.get('model_tables', 0)}；座標{result.metrics.get('coordinate_tables', 0)}；保留模型{result.metrics.get('retained_model_tables', 0)}"
            if result.format == "PDF"
            else f"原生表{result.metrics.get('output_tables', 0)}；合併起點{result.metrics.get('merged_origin_cells', 0)}",
            "自動檢查旗標": "；".join(
                dict.fromkeys(
                    LABELS.get(flag.kind, flag.kind) for flag in result.review
                )
            ),
            "人工檢查標記": bool(result.review),
            "Markdown": result.output + "/sample.md" if result.output else "",
            "閱讀版": result.output + "/sample.html" if result.output else "",
            "稽核JSON": result.output + "/audit.json" if result.output else "",
            "錯誤": result.error or "",
        }
        records.append(record)
    with (output / "per-file-results.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    compact_tables = []
    for r in table_records:
        compact_tables.append(
            {
                "sample_id": r["sample_id"],
                "原頁碼": r["original_page"],
                "table_ref": r["table_ref"],
                "處理結果": "已採座標重建"
                if r["status"] == "repaired_candidate"
                else "保留模型輸出",
                "未套用原因": LABELS.get(r.get("reason"), r.get("reason", "")),
                "字元數": r.get("glyph_count", 0),
                "內容或合併結構有變": r.get("content_or_spans_changed", False),
                "人工檢查": "欄位語意、表頭／邏輯列及跨頁承接",
                "官方來源": r["source_url"],
            }
        )
    if compact_tables:
        with (output / "table-review.csv").open(
            "w", encoding="utf-8-sig", newline=""
        ) as stream:
            writer = csv.DictWriter(stream, fieldnames=list(compact_tables[0]))
            writer.writeheader()
            writer.writerows(compact_tables)
    if not compact_tables:
        (output / "table-review.csv").write_text(
            "sample_id,原頁碼,處理結果\n", encoding="utf-8-sig"
        )
    dump(output / "unmatched-grid-candidates.json", unmatched)
    run = json.loads((output / "summary.json").read_text(encoding="utf-8"))
    checks = (
        json.loads((output / "verification.json").read_text(encoding="utf-8"))
        if (output / "verification.json").is_file()
        else {}
    )
    md = """# 政府施政計畫資料研究報告

## 最終採用的自動化轉換方式

**單一CLI從官方原檔自動執行；不需要瀏覽器操作、AI對話、人工改字、人工歸欄或手動製作預覽圖。**

"""
    md += table(
        ["來源", "最終轉換方法", "自動輸出"],
        [
            [
                "ODT／DOCX",
                "原生XML解析，不做版面AI推論",
                "全文Markdown、HTML合併／巢狀表、CSV、結構與設定XML、原嵌入圖片",
            ],
            [
                "歷史DOC",
                "LibreOffice無介面轉DOCX，再走相同XML解析",
                "正規化DOCX、轉換結果與原始DOC雜湊；不沿用人工預先轉好的檔案",
            ],
            [
                "PDF",
                "Docling＋PDFium本機版面／表格模型；正文座標校正；可靠原格線＋字元座標重建表格",
                "逐頁MD／HTML、合併表HTML／CSV／JSON、原字元索引與格界、圖片、原頁PNG與頁碼映射",
            ],
            [
                "無法安全處理的內容",
                "規則自動產生旗標，保留原檔／模型結果並繼續處理其他文件",
                "待查核清單、失敗原因、可重跑的結果；不把旗標視為已恢復內容",
            ],
            [
                "報告及驗證",
                "程式依當次輸出產生全文報告、逐檔清單與原頁並排介面",
                "來源／版本／雜湊／模型權重紀錄、檢查結果及程式套組",
            ],
        ],
    )
    md += "Docling的版面／表格辨識是本機機器學習模型；字元座標修正、XML解析與品質規則是確定性的程式。流程未呼叫雲端LLM，也未啟用OCR。**自動化完成不等於內容無損：人工只在後續驗收例外及業務語意時介入，轉換流程不等待人工逐檔操作。**\n\n"
    md += "程式入口：`python run.py --manifest fixtures/official-sources.json --input-root ORIGINALS --output OUTPUT --model-cache MODEL_CACHE --model-lock fixtures/model-lock.json`。輸出目錄須為空；續跑需以`--resume`核對程式、輸入清單、依賴及模型權重一致。已存在的轉換結果不作為首次執行的輸入。\n\n"
    md += (
        "固定依賴：Docling2.134.0、docling-core2.100.0、PDFium5.14.0、pdfplumber0.11.9、pypdf6.21.4、Markdown-it4.2.0；Office轉換另需LibreOffice與中文字型。實際系統、所有模型檔案雜湊及依賴版本另見"
        + link("執行紀錄", "run-identity.json")
        + "。\n\n"
    )
    md += (
        "官方來源盤點沿用固定原檔快照："
        + manifest.source_basis
        + "。不代表已重新檢查目前官網，也未自動發現所有新增年度或新分冊。\n\n"
    )
    md += (
        "下載與清單："
        + link("逐檔結果CSV", "per-file-results.csv")
        + "｜"
        + link("表格檢查CSV", "table-review.csv")
        + "｜"
        + link("格線候選JSON", "unmatched-grid-candidates.json")
        + "｜"
        + link("自動驗證", "verification.json")
        + "｜"
        + link("執行摘要", "summary.json")
        + "。\n\n"
    )
    md += "## 1. 自動化實測範圍與結果\n\n"
    md += table(
        ["項目", "最終結果"],
        [
            [
                "文件",
                f"{len(outcomes)}份；完成{run['completed']}份、錯誤{run['errors']}份；全部由CLI處理",
            ],
            ["格式", str(dict(Counter(o.format for o in outcomes)))],
            [
                "PDF範圍",
                f"{int(metrics['original_pdf_pages']):,}個原檔頁；實際轉換{int(metrics['sample_pages'])}個明列抽樣頁",
            ],
            [
                "PDF表格",
                f"模型辨識{int(metrics['model_tables'])}表；座標重建{int(metrics['coordinate_tables'])}表；保留模型{int(metrics['retained_model_tables'])}表",
            ],
            [
                "座標守恆",
                f"{int(metrics['coordinate_glyphs']):,}個字元；{int(metrics['coordinate_merged_cells'])}個合併格；全部重建表逐字元歸格檢查",
            ],
            [
                "表格差異",
                f"{int(metrics['content_or_span_changes'])}張的格內配置或合併關係不同；不是已確認錯誤數",
            ],
            [
                "未配對格線",
                str(int(metrics["unmatched_grid_candidates"]))
                + "個候選，可能是漏表、框線或圖，不自動插入",
            ],
            [
                "原生表格",
                str(int(metrics["output_tables"]))
                + "張全文原生表；合併／巢狀結構用HTML／JSON保留",
            ],
            [
                "正文與標題",
                f"正文重組{int(metrics['body_rebuilds'])}次、頂端標題重排{int(metrics['heading_reorders'])}次、交錯區合併{int(metrics['interleaved_merges'])}次",
            ],
            [
                "圖像",
                f"模型辨識{int(metrics['pictures'])}個圖片；原生文件圖像參照{int(metrics['native_image_nodes'])}個；原頁預覽自動生成",
            ],
            [
                "自動驗證",
                f"{checks.get('checks_executed', '尚未完成')}項；結果{checks.get('passed', '尚未完成')}；不是逐字人工正確率",
            ],
        ],
    )
    md += "PDF樣本頁碼由來源清單明列，未指定頁碼的PDF會處理整本。此次不是5,335頁全頁驗收；所有歷史年度與其他局處分冊未全部轉換。\n\n"
    md += "## 2. 哪些事情自動處理，哪些仍要檢查\n\n"
    md += table(
        ["項目", "自動處理", "仍需人工驗收的邊界"],
        [
            [
                "原檔／ZIP",
                "原檔和ZIP成員SHA256驗證、展開、原始URL與頁碼紀錄",
                "年度／版本／局處清單是否符合收錄範圍；新來源發現不屬本轉換器",
            ],
            [
                "DOC與預覽",
                "Headless LibreOffice正規化、字型設定及第一頁預覽；PDF全部測試頁自動渲染",
                "舊物件、字型替代、重排是否符合原頁；不以預覽成敗改寫正文",
            ],
            [
                "正文／標題",
                "依原始字元位置重組符合安全條件的正文行和頂端標題；字元不一致時放棄修正並標記",
                "任意多欄閱讀順序、政策段落歸屬與圖形文字",
            ],
            [
                "表格",
                "過濾背景矩形的假格線；依實體格界唯一歸格；檢查字元遺失、重複、缺口與合併格",
                "無橫線的邏輯列、表頭意義與跨頁接續；格線可還原版面，不能自動證明業務語意",
            ],
            [
                "字碼與低文字頁",
                "對全PDF自動偵測疑似錯碼或稀疏文字層，保留原頁",
                "錯碼修復、OCR或圖形字轉文尚未執行；旗標也可能包含封面、空白頁等正常情況",
            ],
            [
                "編號／書籤／圖像",
                "原生編號節點、書籤及原XML另存；圖像依原檔或模型擷取，不靠手動截圖補入",
                "自動編號未完整重建、書籤跳轉、色彩／虛線／圖例語意未全部重建",
            ],
            [
                "驗證",
                "通用守恆檢查＋獨立固定案例回歸測試；預期答案不被轉換器讀取",
                "測試覆蓋不等於所有原頁語意正確；人工觀察不被當成可自動恢復的內容",
            ],
        ],
    )
    reasons = Counter(
        r.get("reason") for r in table_records if r["status"] != "repaired_candidate"
    )
    md += table(
        ["無法安全重建表格的原因", "張數"],
        [[LABELS.get(k, k), v] for k, v in reasons.items()],
    )
    md += "## 3. 具體例子與原頁證據\n\n"
    md += "原頁PNG及原生文件重排預覽均由相同CLI生成。右側顯示實際產出的Markdown／閱讀版，沒有人工修改數字、分欄或補圖。以下是固定回歸樣本，不是從新文件自動挑出的最佳案例。\n\n"
    case_file = Path(__file__).resolve().parent / "fixtures/cases.json"
    cases = json.loads(case_file.read_text(encoding="utf-8"))
    for case in cases:
        matching = [o for o in success if o.id == case["id"]]
        if not matching:
            continue
        outcome = matching[0]
        sample = by_id[outcome.id]
        folder = output / outcome.output
        is_pdf = sample.format == "PDF"
        number = case.get("page")
        if is_pdf and number not in outcome.pages:
            continue
        image = folder / (
            f"original-page-{number:04d}.png" if is_pdf else "native-first-page.png"
        )
        mdpath = folder / (f"original-page-{number:04d}.md" if is_pdf else "sample.md")
        md += "### " + case["label"] + "\n\n"
        md += (
            "狀態："
            + outcome.status
            + "；"
            + (
                "PDF物理頁" + str(number)
                if is_pdf
                else "原生XML全文，左側為第一頁重排預覽"
            )
            + "。"
            + link("官方原始檔", sample.download_url)
            + "。\n\n"
        )
        own = [
            r
            for r in table_records
            if r["sample_id"] == outcome.id and r["original_page"] == number
        ]
        if own:
            md += table(
                ["表格", "自動處理結果", "來源字元數"],
                [
                    [
                        r["table_ref"],
                        "座標重建"
                        if r["status"] == "repaired_candidate"
                        else LABELS.get(r.get("reason"), r.get("reason", "")),
                        r.get("glyph_count", "未重建"),
                    ]
                    for r in own
                ],
            )
        flags = [
            LABELS.get(flag.kind, flag.kind)
            for flag in outcome.review
            if flag.page in [None, number]
        ]
        md += "人工檢查標記：" + "；".join(dict.fromkeys(flags)) + "。\n\n"
        if image.is_file():
            md += (
                comparison(
                    outcome.id,
                    case["label"],
                    str(image.relative_to(output)),
                    str(mdpath.relative_to(output)),
                    str(mdpath.with_suffix(".html").relative_to(output)),
                    mdpath.read_text(encoding="utf-8"),
                    sample.download_url,
                )
                + "\n\n"
            )
    md += "## 4. 中央與縣市文件覆蓋\n\n"
    roster = json.loads(
        (Path(__file__).resolve().parent / "fixtures/roster.json").read_text(
            encoding="utf-8"
        )
    )

    def unit_samples(name: str) -> list[Outcome]:
        return [
            o
            for o in outcomes
            if any(
                c.unit == name and c.sample_role in ["primary", "zip_member"]
                for c in by_id[o.id].coverage
            )
        ]

    md += table(
        ["中央機關", "文件／最終結果", "未驗證"],
        [
            [
                a["agency"],
                "、".join(
                    link(str(by_id[o.id].year) + " " + o.format, "#sample-" + o.id)
                    for o in unit_samples(a["agency"])
                )
                or "未取得完整規劃文件",
                "未以預算書或上級段落替代；歷史未全測",
            ]
            for a in roster["central"]
        ],
    )
    md += table(
        ["縣市", "官方更新入口", "文件／結果", "分冊限制"],
        [
            [
                c["county"],
                link("更新入口", c["update_entry"]),
                "、".join(
                    link(str(by_id[o.id].year) + " " + o.format, "#sample-" + o.id)
                    for o in unit_samples(c["county"])
                ),
                c["scope"],
            ]
            for c in roster["counties"]
        ],
    )
    md += "## 5. 逐份自動化結果\n\n"
    for row in records:
        sid = row["sample_id"]
        sample = by_id[sid]
        md += (
            '<h3 id="sample-'
            + sid
            + '">'
            + html.escape(
                str(row["機關或縣市"])
                + " "
                + str(sample.year)
                + " "
                + sample.format
                + (" " + sample.archive_member if sample.archive_member else "")
            )
            + "</h3>\n\n"
        )
        md += link("官方原始檔", sample.download_url)
        if row["Markdown"]:
            md += (
                "｜"
                + link("Markdown", row["Markdown"])
                + "｜"
                + link("閱讀版", row["閱讀版"])
                + "｜"
                + link("稽核JSON", row["稽核JSON"])
            )
        md += (
            "\n\n- 自動處理："
            + row["自動轉換結果"]
            + "；"
            + row["表格結果"]
            + "。\n- 範圍："
            + (
                "PDF頁碼" + row["原PDF頁碼"]
                if sample.format == "PDF"
                else "原生XML全文"
            )
            + "。\n- 人工檢查："
            + (row["自動檢查旗標"] or "自動規則未發現異常；不等於全文正確")
            + "。\n"
        )
        if row["錯誤"]:
            md += "- 錯誤：" + row["錯誤"] + "。\n"
        md += "\n"
    md += "## 6. 驗證與限制\n\n"
    md += "來源雜湊、PDF抽頁字元／座標、表格字元唯一歸格、合併格覆蓋、圖片引用、原生表數與正文文字對照由程式檢查；具體金額與表頭由獨立回歸測試檢查，轉換器不讀取測試答案。成功代表流程可自動執行，不代表每份文件已無損驗收。\n\n"
    md += (
        "中央未取得文件："
        + "、".join(manifest.unobtained_units)
        + "。其他86份分冊、所有歷史／前身機關、所有原頁、跨頁表格、向量圖語意與圖形編號仍未全數驗證。未實作OCR、政策事實判定、官網更新發現或正式資料庫匯入。\n\n"
    )
    md += (
        "原頁並排介面有離線Tab狀態與連結檢查；整份HTML瀏覽器版面尚未驗證。會議依據："
        + link("歐噴資料庫討論會", manifest.meeting)
        + "。\n"
    )
    renderer = MarkdownIt("commonmark", {"html": True}).enable("table")
    css = (
        STYLE
        + "main{max-width:1580px;margin:auto}.compare-grid{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:18px}.compare-grid>*{min-width:0}.case-comparison{margin:24px 0 42px}figure{margin:0}figcaption{font-size:14px}figure img{width:100%;height:auto}.compare-panel{height:740px;overflow:auto;border:1px solid #ccc}.compare-panel iframe{width:100%;height:100%;border:0}.compare-panel pre{padding:14px;margin:0;font-size:13px;white-space:pre-wrap}[hidden]{display:none!important}button[aria-selected=true]{font-weight:bold;background:#dceee5}button{padding:10px 14px;cursor:pointer}body{background:#f7f9f8}table{display:block;overflow:auto}h2{margin-top:42px;border-bottom:1px solid #ccc}a{color:#087265}iframe{background:white}@media(max-width:850px){.compare-grid{grid-template-columns:1fr}.compare-panel{height:620px}}"
    )
    script = (Path(__file__).resolve().parent / "comparison.js").read_text(
        encoding="utf-8"
    )
    (output / "report.md").write_text(md, encoding="utf-8")
    (output / "report.html").write_text(
        '<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>政府施政計畫資料研究報告</title><style>'
        + css
        + "</style></head><body><main>"
        + renderer.render(md)
        + "</main><script>"
        + script
        + "</script></body></html>",
        encoding="utf-8",
    )
