#!/usr/bin/env python3
"""Turn a real render into chart-height overrides (render-calibrated page fit).

    fit-from-render.py OUTPUT.hwpx BUILD_REPORT.json RENDER.pdf [--safety-mm 5] [--json out.json]

build.py estimates page heights; the estimate is deliberately pessimistic, so charts can
end up smaller than needed (or, rarely, a page is tighter than estimated). This reads the
actual render: for every page that holds a chart it measures the free space between the
last drawn content and the bottom of the body area (from the section's pagePr margins),
then proposes a new chart height so the real slack becomes --safety-mm:
  - slack > safety: grow the chart, never beyond its natural (unsqueezed) height;
  - slack < safety: shrink it by the shortfall.
Prints `--chart-height FIG=PX ...` arguments for the next build.py run and a per-page table.
Pages are matched 1:1 (layout=source: render page N == source page N); if the render's
page count differs from the build's, it refuses (fix pagination first).
"""
import argparse, json, re, sys, zipfile

import fitz  # PyMuPDF

ap = argparse.ArgumentParser()
ap.add_argument("hwpx"); ap.add_argument("report"); ap.add_argument("pdf")
ap.add_argument("--safety-mm", type=float, default=5.0)
ap.add_argument("--json")
a = ap.parse_args()

PT_PER_HWP = 1 / 100.0
sec = None
with zipfile.ZipFile(a.hwpx) as z:
    for n in sorted(z.namelist()):
        if re.match(r"Contents/section\d+\.xml$", n):
            s = z.read(n).decode("utf-8")
            m = re.search(r"<hp:pagePr[^>]*\bwidth=\"(\d+)\"[^>]*\bheight=\"(\d+)\"[^>]*>\s*<hp:margin([^>]*)/>", s)
            if m:
                sec = m
                break
if not sec:
    sys.exit("no pagePr/margin found")
mg = dict(re.findall(r'(\w+)="(\d+)"', sec.group(3)))
page_w = int(sec.group(1)) * PT_PER_HWP
body_bottom = (int(sec.group(2)) - int(mg["bottom"]) - int(mg["footer"])) * PT_PER_HWP
text_w = page_w - (int(mg["left"]) + int(mg["right"]) + int(mg.get("gutter", 0))) * PT_PER_HWP

rep = json.load(open(a.report))
charts = rep["charts"]
pages = [p for p in rep["page_fit"]]
doc = fitz.open(a.pdf)
first_src = min(p["source_page"] for p in pages)
expected_pages = max(p["source_page"] for p in pages)
if len(doc) != expected_pages:
    sys.exit(f"render has {len(doc)} pages, build expects {expected_pages}: fix pagination before fitting")

safety = a.safety_mm * 72 / 25.4
ci = 0
overrides, rows, drop_args = [], [], []
for p in pages:
    n = len(p.get("chart_hwp") or [])
    if not n:
        continue
    page = doc[p["source_page"] - 1]
    ys = [b["bbox"][3] for b in page.get_text("dict")["blocks"] if b["bbox"][3] < body_bottom + 8]
    ys += [d["rect"].y1 for d in page.get_drawings() if d["rect"].y1 < body_bottom + 8 and d["rect"].height < 700]
    ys += [r.y1 for img in page.get_images() for r in page.get_image_rects(img[0])
           if r.y1 < body_bottom + 8 and r.height < 700]
    slack = body_bottom - max(ys)
    # --chart-height turns the builder's own spacer drops off. Give the blank lines back only if the
    # charts still reach their natural height afterwards; otherwise keep them dropped (--drop-spacer):
    # a legible chart matters more than a blank line.
    dropped = [w for w, key in (("caption", "spacer_before_caption_dropped"), ("chart", "spacer_before_chart_dropped"))
               if p.get(key)]
    sp_pt = rep.get("page_fit_method", {}).get("spacer_hwp", 1920) * PT_PER_HWP
    cs = [charts[ci + k] for k in range(n)]
    scales = (p.get("chart_scale") or [1.0] * n)
    def proposal(avail):
        out = []
        for c, sc in zip(cs, scales):
            px_w, px_h = c["px"]
            natural = px_h / sc if sc and sc < 0.999 else px_h
            new = int(px_h + (avail - safety) / (text_w / px_w) / n)
            out.append(min(new, int(natural)) if new > px_h else new)
        return out, [int(c["px"][1] / sc) if sc and sc < 0.999 else c["px"][1] for c, sc in zip(cs, scales)]
    restore = False
    if dropped:
        cand, nat = proposal(slack - len(dropped) * sp_pt)
        restore = all(a_ >= b_ for a_, b_ in zip(cand, nat))
    props, nat = proposal(slack - (len(dropped) * sp_pt if restore else 0))
    if dropped and not restore:
        drop_args.append("%d=%s" % (p["source_page"], "both" if len(dropped) == 2 else dropped[0]))
    for c, new, nt in zip(cs, props, nat):
        fig = re.search(r"\d+", c.get("caption", "") or c["file"]).group(0)
        rows.append(dict(source_page=p["source_page"], figure=fig, px=c["px"][1], natural_px=nt,
                         real_slack_mm=round(slack * 25.4 / 72, 1),
                         spacers="restored" if restore else ("kept dropped" if dropped else "-"), proposed_px=new))
        if new != c["px"][1] or dropped:
            overrides.append(f"{fig}={new}")
    ci += n

for r in rows:
    print("p%(source_page)02d fig %(figure)s: %(px)s px, real slack %(real_slack_mm)s mm, spacers %(spacers)s -> %(proposed_px)s px" % r,
          file=sys.stderr)
args = ["--chart-height " + o for o in overrides] + ["--drop-spacer " + d for d in drop_args]
print(" ".join(args) if args else "# no change")
if a.json:
    json.dump(dict(body_bottom_pt=round(body_bottom, 1), safety_mm=a.safety_mm, rows=rows, overrides=overrides, drop_spacer=drop_args),
              open(a.json, "w"), ensure_ascii=False, indent=1)
