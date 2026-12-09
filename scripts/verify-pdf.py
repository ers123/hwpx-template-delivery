"""Check a rendered PDF of a composed document against its content JSON.

    verify-pdf.py CONTENT.json RENDER.pdf [AFTER_HWP.pdf]

Reports: pages, content texts that are missing from the render (a table cut off at a page edge shows up here),
text running outside the page width, and - when a second PDF (the render of the .hwp saved by Hancom) is given -
the number of pages that differ in pixels. Exit code 1 when anything is missing or outside the page.
Needs PyMuPDF (and Pillow for the pixel comparison).
"""
import json
import re
import sys
from pathlib import Path

import pymupdf

norm = lambda s: re.sub(r"\s+", "", s)


def texts(block):
    if "text" in block:
        yield block["text"]
    for row in block.get("rows", []):
        for cell in row:
            yield from cell.split("\n")
    if block.get("caption"):
        yield block["caption"]
    if block.get("title"):
        yield block["title"]


def main():
    content = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    doc = pymupdf.open(sys.argv[2])
    full = norm("".join(p.get_text() for p in doc))
    missing = [t[:24] for b in content["blocks"] if b.get("type") != "chart" for t in texts(b)
               if t.strip() and not (norm(t)[:16] in full and norm(t)[-10:] in full)]
    width = doc[0].rect.width
    outside = sum(1 for p in doc for b in p.get_text("blocks") if b[4].strip() and (b[2] > width + 1 or b[0] < -1))
    report = {"pages": len(doc), "missing_text": len(missing), "missing_examples": missing[:5], "text_outside_page": outside}
    if len(sys.argv) > 3:
        from PIL import Image, ImageChops
        other = pymupdf.open(sys.argv[3])
        diff = 0
        for i in range(min(len(doc), len(other))):
            a, b = doc[i].get_pixmap(dpi=60, alpha=False), other[i].get_pixmap(dpi=60, alpha=False)
            if (a.width, a.height) != (b.width, b.height) or ImageChops.difference(
                    Image.frombytes("RGB", (a.width, a.height), a.samples), Image.frombytes("RGB", (b.width, b.height), b.samples)).getbbox():
                diff += 1
        report.update(hwp_pages=len(other), hwp_pages_differing=diff + abs(len(doc) - len(other)))
    print(json.dumps(report, ensure_ascii=False, indent=1))
    sys.exit(1 if missing or outside else 0)


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):                    # Korean text must not crash a cp949 console
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    main()
