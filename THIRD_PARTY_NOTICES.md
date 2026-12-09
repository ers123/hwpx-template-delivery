# Third-party notices

## Runtime dependencies (installed by `scripts/requirements.txt`, not bundled)

| Package | License | Used for |
|---|---|---|
| python-hwpx 7.0.0 | Apache-2.0 | `.hwp` → `.hwpx` conversion, HWPX reading |
| lxml | BSD-3-Clause | XML editing |
| PyMuPDF | **AGPL-3.0** (or Artifex commercial license) | PDF reading: content extraction, render checks |
| Pillow | MIT-CMU | chart PNGs, pixel comparison |
| matplotlib | matplotlib license (PSF-based) | chart rendering |
| pywin32 (Windows only) | PSF | driving Hancom Office through COM |

**PyMuPDF is AGPL-3.0.** This repository does not ship PyMuPDF; it is installed separately. If you
distribute a product that includes PyMuPDF, or offer one over a network, the AGPL (or an Artifex commercial
license) applies to that distribution. The scripts that import it are `extract-pdf-content.py`,
`check-content.py`, `check-render.py`, `fit-from-render.py`, `measure-pdf.py`, `quality-gate.py`,
`verify-pdf.py` and `hancom_finalize.py` (page-count check).

Hancom Office (Hangul) is commercial software and is not part of this project. Its COM automation and the
optional security module (FilePathCheckerModule) come from Hancom's developer site.

## Ideas credited (no code copied)

| Project | What was taken as an idea |
|---|---|
| [Canine89/hwpxskill](https://github.com/Canine89/hwpxskill) | rewriting `Preview/PrvText.txt`; forcing UTF-8 output on cp949 consoles |
| [jkf87/hwpx-skill](https://github.com/jkf87/hwpx-skill) | native chart part conventions (build.py), pre-check before text replacement (patch-text.py) |
| [airmang/python-hwpx](https://github.com/airmang/python-hwpx) | `copy_to` / `insert_rows` (edit-doc.py), `harvest` heading detection (analyze-template.py) |
| [airmang/hwpx-plugins](https://github.com/airmang/hwpx-plugins), python-hwpx-automation | pre-open structural gate (validate_hwpx.py), chart grammar (chart_ml.py) |

The implementations in this repository were written separately; the header of each script says which idea it follows.
