# Verified unattended conversion results

The source run completed with the final program files. The execution code hash is
`1c7afaaba1bd3845a094277ba4a173284525099f174e05b16a736fa925a0ee99`. The source manifest and model hashes are in
`results/run-identity.json`. Original government files and model weights are not
included in this repository.

| Item | Result |
| --- | --- |
| Official documents | 95 completed, 0 conversion errors |
| Formats | 54 PDF, 36 ODT, 3 DOCX, 2 DOC |
| PDF scope | 335 configured pages from 5,335 original pages |
| Native scope | 41 full XML documents, including 2 DOC files normalized in the run |
| Model tables | 214 |
| Tables rebuilt from original rules and glyph coordinates | 186 |
| Tables retained for review | 28 |
| Source table glyphs conserved | 77587 |
| Physical merged cells | 743 |
| Unmatched grid candidates | 36 |
| Native tables | 375 |
| Native automatic-numbering nodes not fully rebuilt | 1467 |
| Local model pictures | 41 |
| Automatic source/Office preview images | 376 |
| Source encoding flags | 327 original pages flagged by PDFium text rules |
| Output checks | 1864 passed |
| Unit/regression tests | 25 passed |
| Report local references | 417 checked, 0 broken |
| Offline UI state checks | 54 passed across 9 comparison cards |
| Repository checks | make validate passed |

All conversion, DOC normalization, source preview rendering, media extraction,
table assignment, output verification, and report assembly ran without a browser,
chat AI, manual cell assignment, text replacement, or manual screenshot. Docling
still uses local machine learning for layout and table detection. OCR is disabled.
Expected amounts and headings are used only in independent verification.

The source snapshots follow the earlier official-source inventory. They are not
proof of current website coverage. The seven unavailable central documents,
86 untested local department components, other years, full-book continuity,
all table semantics, graphic text, numbering, and bookmark navigation remain
outside complete validation. Review flags are part of the output; they do not
block the unattended conversion. No-flag output is not a correctness guarantee.
The HTML browser layout has not been tested. No database ingestion or website
update discovery is implemented.

The detailed generated report is recreated by `run.py`. The per-file and table
CSV files in `results/` retain official URLs and review marks. Their generated
Markdown/HTML target files are produced under the chosen output directory, not
stored in GitHub.
