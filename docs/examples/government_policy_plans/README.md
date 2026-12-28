# Unattended government policy plan conversion

This example converts official government policy plan files with one CLI command.
It supports PDF, ODT, DOCX, DOC, and PDF members of a ZIP file.
The source manifest contains 95 fixed official documents from central government
agencies and 22 local governments in Taiwan. It specifies 335 PDF test pages.
These pages are not a full conversion test of all 5,335 original PDF pages.

The conversion needs no browser, chat AI, manual cell assignment, text replacement,
or manual screenshot. Human review remains a separate quality task. The CLI emits
review flags and continues through the manifest. It does not wait for review.

See [verified source-run results](RESULTS.md) and the machine records in
[results/](results/).

## Conversion methods

| Input | Method | Output |
| --- | --- | --- |
| ODT / DOCX | Native XML parser | Full text Markdown, nested/merged HTML tables, CSV, XML, original media |
| DOC | Headless LibreOffice to DOCX, then the same XML parser | Normalized DOCX and all native outputs |
| PDF | Docling with fixed PDFium backend; source-line repair; physical table rules and original glyph coordinates | Markdown, HTML tables with spans, CSV, table JSON, glyph ledger, images, source page PNGs |
| Unsafe table or unreadable text layer | Keep the model result and emit a review flag | Source trace, diagnostics, retained model output |
| Report | Generate from the same run | Full report, per-file CSV, table review CSV, verification JSON |

Docling uses local machine learning models for layout and table detection.
The coordinate repair itself uses deterministic code. No cloud LLM is called.
OCR is disabled. Coordinates cannot recover missing or corrupt Unicode, graphic
numbering, or image text. A completed run is not proof of lossless content.

## Setup

Use Python 3.12. The code uses Python 3.10+ syntax. The full source run was tested
with Python 3.12. Install LibreOffice and CJK fonts for DOC normalization and
Office previews. On Debian/Ubuntu:

```bash
sudo apt-get install libreoffice-writer fonts-noto-cjk
```

On macOS, install LibreOffice and CJK fonts. The program creates a temporary
fontconfig file for the headless process. It does not change user font settings.

From this directory:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python fetch_models.py --cache ./model-cache
```

`fetch_models.py` downloads the exact model revisions in `fixtures/model-lock.json`
and verifies every required model file. Use a separate cache for this example.
The bootstrap step needs internet access. Conversion is offline by default.
It does not need API keys. The runtime records dependency versions and model hashes.
A new model revision requires a new test run.

## Run

Put official files in an input directory. Use the `input` names in
`fixtures/official-sources.json`. ZIP members are extracted and checked by the CLI.
You can also use `--download` to fetch missing files from their official URLs.
The download must match the stored snapshot hash. Changed bytes are rejected.
The program does not replace a snapshot with a new web version silently.

```bash
.venv/bin/python run.py \
  --manifest fixtures/official-sources.json \
  --input-root ./originals \
  --output ./outputs/full-run \
  --model-cache ./model-cache \
  --model-lock fixtures/model-lock.json
```

Open `outputs/full-run/report.html` after the run. All image references are local
relative paths. PDF previews show physical source pages. Office previews show
LibreOffice's first-page reflow, not an original printed page.

The output directory must be empty for a new run. `--resume` requires matching
code, source manifest, selected IDs, dependency versions, model files, and options.
Source bytes are checked again before a completed result is reused.

For a smoke test, add one or more `--ids SOURCE_ID` arguments. `--no-previews`
skips view images. The default generates all test-page PNGs and Office previews.
For new PDF records, omit `pages` or use `null` to process the whole PDF.
The sample page list is configuration, not an AI-selected extraction step.

Exit codes:

- `0`: conversion and automatic verification completed, possibly with review flags.
- `2`: one or more source files could not be converted; other files were processed.
- `3`: output verification failed.
- `1`: invalid configuration or another CLI error.

## Outputs

- `report.html` / `report.md`: methods first, then final results and side-by-side cases.
- `per-file-results.csv`: every source, page scope, outcome, and review flag.
- `table-review.csv`: every detected table, repair result, and review reason.
- `unmatched-grid-candidates.json`: physical grids that did not match a model table.
- `outcomes.json`, `summary.json`, `verification.json`, `report-verification.json`.
- `run-identity.json` / `models.json`: exact source, code, dependency, and weight identity.
- `converted/ID/`: text, reader, table CSV/JSON, source media, page previews, and audit.
- PDF `model/`: untouched Docling model data and source-line audit.
- PDF `page-NNNN-table-NNN.json`: original cells, repaired cells, and source glyph ledger.
- Native `assets/`, `source-main.xml`, table XML, style/numbering XML, and auxiliary text.

The main stages never read expected amounts or policy phrases. Expected values are
isolated in `verify.py` and tests. They verify regressions; they do not repair text.

## Tests and package

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
.venv/bin/python bundle.py --output ./government-policy-pipeline.zip
.venv/bin/python tests/verify_ui.py outputs/full-run --node node
```

The tests use real PDF glyphs and rules, not a mock cell-assignment model. They
cover wrong-column numbers, gray rectangles, ambiguous grids, sparse layers,
rotation, nested XML tables, source hashes, ZIP members, and body/heading/formula
repairs. The fixed official cases also run at the end of the CLI when included.
`tests/check_tabs.js` tests the report's UI state offline with Node.js. It is a UI
test helper, not a dependency of the conversion pipeline.

The ZIP contains program code, source metadata, tests, and docs. It excludes
original government files, model weights, generated conversion output, and caches.
The repository's MIT license applies to the example code. Official source files
and model weights retain their own terms.

## Limits

The program does not discover new agency pages, years, versions, or ZIP members.
It does not implement scheduled source-update monitoring or database ingestion.
The source registry follows the earlier official-source research snapshot.
Review flags can include normal covers and blank pages. No-flag output is not a
full correctness guarantee. Table semantics, logical rows without rules,
cross-page continuity, automatic numbering, bookmarks, image colors/legends,
legacy Office objects, and unreadable text need separate verification or repair.
