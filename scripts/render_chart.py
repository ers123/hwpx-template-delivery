"""Render a simple chart block to PNG with Pillow only (no matplotlib), Korean-capable.

Block: {"type": "chart", "kind": "bar" | "hbar" | "line" | "pie",
        "title": "...", "labels": ["A", "B"], "series": [{"name": "2024", "values": [1, 2]}],   # pie: one series
        "unit": "%", "colors": ["#1f4e79", ...], "size": [1600, 900]}
Used for `"as_picture": true` chart blocks only: compose.py writes native Hancom charts by default (chart_ml.py). A
picture chart is the fallback for viewers without chart support; keep the data in the content JSON to redraw it.
"""
import math
import os
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

PALETTE = ["#1f4e79", "#c0504d", "#4f9a62", "#e0a030", "#7f6fb0", "#3aa7b9", "#8c8c8c", "#b5651d"]
FONT_CANDIDATES = [
    "C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/NanumGothic.ttf",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc", "/System/Library/Fonts/AppleSDGothicNeo.ttc",
    "/Library/Fonts/AppleGothic.ttf",
]
BOLD_CANDIDATES = ["C:/Windows/Fonts/malgunbd.ttf", "C:/Windows/Fonts/NanumGothicBold.ttf"]


def font(size, bold=False):
    for path in (BOLD_CANDIDATES if bold else []) + FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def nice_max(v):
    if v <= 0:
        return 1.0
    e = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * e:
            return m * e
    return 10 * e


def fmt(v, unit=""):
    s = f"{v:,.0f}" if abs(v - round(v)) < 1e-9 else f"{v:,.1f}"
    return s + unit


def series_of(b):
    if b.get("series"):
        return [(s.get("name", ""), [float(x) for x in s["values"]]) for s in b["series"]]
    return [("", [float(x) for x in b.get("values", [])])]


def render(b, out):
    W, H = (b.get("size") or [1600, 900])
    colors = b.get("colors") or PALETTE
    kind = b.get("kind", "bar")
    labels = [str(x) for x in b.get("labels", [])]
    series = series_of(b)
    unit = b.get("unit", "")
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    f_t, f_l, f_s = font(int(H * 0.05), True), font(int(H * 0.034)), font(int(H * 0.03))
    top = 24
    if b.get("title"):
        tw = d.textlength(b["title"], font=f_t)
        d.text(((W - tw) / 2, 18), b["title"], fill="#222222", font=f_t)
        top = 18 + int(H * 0.075)
    named = [n for n, _ in series if n]
    legend_h = int(H * 0.07) if (len(series) > 1 and named) or kind == "pie" else 0
    bottom = H - 20 - legend_h

    if kind == "pie":
        vals = series[0][1]
        total = sum(vals) or 1
        r = min(W * 0.28, (bottom - top) / 2 - 10)
        cx, cy = W * 0.36, (top + bottom) / 2
        ang = -90.0
        for i, v in enumerate(vals):
            sweep = 360 * v / total
            d.pieslice([cx - r, cy - r, cx + r, cy + r], ang, ang + sweep, fill=colors[i % len(colors)], outline="white", width=3)
            mid = math.radians(ang + sweep / 2)
            if sweep > 14:
                lab = f"{v / total * 100:.0f}%"
                tw = d.textlength(lab, font=f_s)
                d.text((cx + math.cos(mid) * r * 0.62 - tw / 2, cy + math.sin(mid) * r * 0.62 - f_s.size / 2), lab, fill="white", font=f_s)
            ang += sweep
        lx, ly = W * 0.68, cy - len(vals) * f_l.size * 0.8
        for i, v in enumerate(vals):
            d.rectangle([lx, ly + i * f_l.size * 1.6, lx + f_l.size, ly + i * f_l.size * 1.6 + f_l.size], fill=colors[i % len(colors)])
            d.text((lx + f_l.size * 1.4, ly + i * f_l.size * 1.6 - 2), f"{labels[i] if i < len(labels) else ''}  {fmt(v, unit)}", fill="#222222", font=f_l)
        img.save(out)
        return out

    allv = [v for _, vs in series for v in vs]
    vmax = nice_max(max(allv + [0]))
    vmin = 0.0 if min(allv + [0]) >= 0 else -nice_max(-min(allv))
    left = 24 + int(d.textlength(fmt(vmax, unit), font=f_s)) + 24
    right = W - 30
    plot_t, plot_b = top + 10, bottom - int(f_l.size * 1.9)
    horizontal = kind == "hbar"
    if horizontal:
        left = 24 + int(max([d.textlength(x, font=f_l) for x in labels] + [60])) + 20
        plot_b = bottom - int(f_s.size * 1.8)
    n = len(labels)
    ticks = 5
    for t in range(ticks + 1):
        val = vmin + (vmax - vmin) * t / ticks
        if horizontal:
            x = left + (right - left) * t / ticks
            d.line([x, plot_t, x, plot_b], fill="#e0e0e0", width=2)
            lab = fmt(val, unit)
            d.text((x - d.textlength(lab, font=f_s) / 2, plot_b + 6), lab, fill="#555555", font=f_s)
        else:
            y = plot_b - (plot_b - plot_t) * t / ticks
            d.line([left, y, right, y], fill="#e0e0e0", width=2)
            lab = fmt(val, unit)
            d.text((left - 10 - d.textlength(lab, font=f_s), y - f_s.size / 2), lab, fill="#555555", font=f_s)
    d.line([left, plot_b, right, plot_b] if not horizontal else [left, plot_t, left, plot_b], fill="#444444", width=3)

    def pos(v):
        frac = (v - vmin) / (vmax - vmin or 1)
        return (left + (right - left) * frac) if horizontal else (plot_b - (plot_b - plot_t) * frac)

    slot = ((plot_b - plot_t) if horizontal else (right - left)) / max(n, 1)
    if kind in ("bar", "hbar"):
        k = len(series)
        bw = slot * 0.7 / k
        for si, (_, vs) in enumerate(series):
            for i, v in enumerate(vs[:n]):
                off = slot * 0.15 + bw * si
                if horizontal:
                    y0 = plot_t + slot * i + off
                    d.rectangle([pos(0), y0, pos(v), y0 + bw], fill=colors[si % len(colors)])
                    d.text((pos(v) + 6, y0 + bw / 2 - f_s.size / 2), fmt(v, unit), fill="#333333", font=f_s)
                else:
                    x0 = left + slot * i + off
                    d.rectangle([x0, pos(v), x0 + bw, pos(0)], fill=colors[si % len(colors)])
                    lab = fmt(v, unit)
                    d.text((x0 + bw / 2 - d.textlength(lab, font=f_s) / 2, pos(v) - f_s.size * 1.3), lab, fill="#333333", font=f_s)
    else:                                                    # line
        for si, (_, vs) in enumerate(series):
            pts = [(left + slot * (i + 0.5), pos(v)) for i, v in enumerate(vs[:n])]
            c = colors[si % len(colors)]
            if len(pts) > 1:
                d.line(pts, fill=c, width=5, joint="curve")
            for (x, y), v in zip(pts, vs):
                d.ellipse([x - 8, y - 8, x + 8, y + 8], fill=c, outline="white", width=2)
                lab = fmt(v, unit)
                d.text((x - d.textlength(lab, font=f_s) / 2, y - f_s.size * 1.7), lab, fill="#333333", font=f_s)
    for i, lab in enumerate(labels):
        if horizontal:
            d.text((left - 12 - d.textlength(lab, font=f_l), plot_t + slot * (i + 0.5) - f_l.size / 2), lab, fill="#222222", font=f_l)
        else:
            tw = d.textlength(lab, font=f_l)
            d.text((left + slot * (i + 0.5) - tw / 2, plot_b + 10), lab, fill="#222222", font=f_l)
    if legend_h and named:
        x = left
        y = H - 20 - legend_h + 6
        for si, (name, _) in enumerate(series):
            d.rectangle([x, y + 4, x + f_l.size * 0.9, y + 4 + f_l.size * 0.9], fill=colors[si % len(colors)])
            d.text((x + f_l.size * 1.3, y), name, fill="#222222", font=f_l)
            x += f_l.size * 1.3 + d.textlength(name, font=f_l) + 40
    img.save(out)
    return out


if __name__ == "__main__":
    import json
    blk = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print(render(blk, sys.argv[2]))
