"""Measure what a rendered PDF actually looks like, to compare output against the template render.

    measure-pdf.py RENDER.pdf [--pages 4,15] [--png DIR --dpi 110] [--json out.json]

Per page: page size, text spans grouped by (font size, font name) with character counts,
the first line y-positions of the dominant size (line pitch), x-extents of long horizontal
rules (table/box widths) and image boxes. Run it on the template render and on the output
render and compare the pages that hold the same role (body, table, chart block).
--png writes page images for visual inspection (pNN.png).
"""
import argparse
import json
from collections import Counter
from pathlib import Path

import fitz


def measure(page):
    spans, lines = Counter(), []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for s in line["spans"]:
                if s["text"].strip():
                    spans[(round(s["size"], 1), s["font"].split("+")[-1])] += len(s["text"])
            if line["spans"]:
                lines.append((round(line["spans"][0]["size"], 1), round(line["bbox"][1], 1)))
    top = spans.most_common(1)[0][0][0] if spans else None
    ys = sorted({y for size, y in lines if size == top})
    pitch = Counter(round(b - a, 1) for a, b in zip(ys, ys[1:]) if 0 < b - a < 60)
    rules = sorted({(round(d["rect"].x0, 1), round(d["rect"].x1, 1)) for d in page.get_drawings()
                    if d["rect"].width > 200 and d["rect"].height < 1.5})
    return {"size_pt": [round(page.rect.width, 1), round(page.rect.height, 1)],
            "text": [{"pt": k[0], "font": k[1], "chars": v} for k, v in spans.most_common(8)],
            "dominant_pt": top, "line_pitch_pt": [p for p, _ in pitch.most_common(3)],
            "rule_x_extents": rules[:12],
            "images": [[round(v) for v in i["bbox"]] for i in page.get_image_info()],
            "text_bottom_pt": round(max((b[3] for b in page.get_text("blocks")), default=0), 1)}


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("pdf", type=Path)
    cli.add_argument("--pages", help="comma-separated 1-based pages (default: all)")
    cli.add_argument("--png", type=Path)
    cli.add_argument("--dpi", type=int, default=110)
    cli.add_argument("--json", type=Path)
    a = cli.parse_args()
    with fitz.open(a.pdf) as pdf:
        wanted = [int(n) for n in a.pages.split(",")] if a.pages else range(1, len(pdf) + 1)
        result = {"file": str(a.pdf), "page_count": len(pdf), "pages": {}}
        if a.png:
            a.png.mkdir(parents=True, exist_ok=True)
        for n in wanted:
            page = pdf[n - 1]
            result["pages"][str(n)] = measure(page)
            if a.png:
                page.get_pixmap(dpi=a.dpi).save(a.png / f"p{n:02d}.png")
    out = json.dumps(result, ensure_ascii=False, indent=1)
    if a.json:
        a.json.write_text(out + "\n", encoding="utf-8")
        print(f"{a.json}: {result['page_count']} pages")
    else:
        print(out)


if __name__ == "__main__":
    main()
