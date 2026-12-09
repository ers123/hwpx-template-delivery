"""Draw a chart from data (CSV / XLSX sheet) in the look of the template's own charts.

    data_chart.py TEMPLATE.hwpx DATA.csv|DATA.xlsx[#sheet] OUT.png [--kind auto|bar|hbar|stacked100|grouped]
                  [--title TEXT] [--style style.json]

The look is learned from the template, nothing is hard-coded per document:
  colours   from the chart pictures inside the template's figure blocks (main bar colour, accent, neutral grey,
            label grey); a template without chart pictures falls back to a blue palette
  legends   each chart picture's legend, read by Windows OCR (labels and their key colours): a stacked or grouped
            chart whose series the legend names takes its order and key colours ("매우 만족함" = "매우 만족");
            stacked shares with other names take the keys of a legend with as many entries. Without OCR (not
            Windows) the palette above in the data's order
  font      the template's body font (header.xml font face), found among the installed font files by its name
            in any language (e.g. "KoPub돋움체 Medium" -> KoPub Dotum Medium.ttf)
  size      drawn at the width the template's figure picture takes on the page, so its text prints at the size
            set; height from the data (a long horizontal chart squeezes its rows to stay as tall as the template's)
  text      the point size of the text in the template's chart pictures, measured at their size on the page
            (style "text_pt"); without chart pictures the sizes of a 7-inch picture. A legend too wide for the
            picture wraps onto more rows
What the data decides:
  one value column                    bar chart (vertical; horizontal when labels are long and many)
  value columns adding up to ~100      100% stacked horizontal bars, legend on top
  several value columns                grouped bars
  label column repeated (A,값,B,값)     one panel per pair, titled from the value column ("가) ...", "나) ...")
  summary rows at the end (합계/전체/전국…) set apart by a dashed line: the first in the accent colour, the rest grey
Values get labels (+ sign when the data has negatives or the header says 증감/변화/%p). Prints JSON with the style used.
"""
import argparse
import colorsys
import csv
import functools
import os
import io
import json
import re
import sys
import zipfile
from collections import Counter
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import logging  # noqa: E402
logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from PIL import Image  # noqa: E402

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
TOTAL = ("합계", "전체", "총계", "소계", "Total", "total")
REFERENCE = ("전국", "기타", "(참고)", "참고", "평균")
DEFAULT = {"main": "#9DC3E6", "accent": "#5B9BD5", "neutral": "#BFBFBF", "label": "#404040", "axis": "#808080",
           "shades": ["#1F4E79", "#2E75B6", "#5B9BD5", "#9DC3E6", "#BDD7EE"]}


# ---------------------------------------------------------------- learn the look
def _hex(rgb):
    return "#%02X%02X%02X" % tuple(int(x) for x in rgb[:3])


def palette_from_images(images):
    """Main / accent / neutral / label colours from chart pictures (opaque pixels, quantised)."""
    cnt = Counter()
    for im in images:
        im = im.convert("RGBA")
        im.thumbnail((600, 600))
        for r, g, b, a in im.getdata():
            if a < 200:
                continue
            if r > 245 and g > 245 and b > 245:
                continue
            cnt[(r // 8 * 8 + 4, g // 8 * 8 + 4, b // 8 * 8 + 4)] += 1
    if not cnt:
        return None
    sat = lambda c: colorsys.rgb_to_hsv(*[x / 255 for x in c])[1]
    val = lambda c: colorsys.rgb_to_hsv(*[x / 255 for x in c])[2]
    coloured = [(c, n) for c, n in cnt.most_common() if sat(c) > 0.18]
    greys = [(c, n) for c, n in cnt.most_common() if sat(c) <= 0.12]
    if not coloured:
        return None
    main = coloured[0][0]
    h0 = colorsys.rgb_to_hsv(*[x / 255 for x in main])[0]
    accent = next((c for c, n in coloured[1:] if abs(colorsys.rgb_to_hsv(*[x / 255 for x in c])[0] - h0) < 0.08
                   and val(c) < val(main) - 0.06 and n > coloured[0][1] * 0.05), None)
    neutral = next((c for c, n in greys if 0.62 < val(c) < 0.9), (191, 191, 191))
    label = next((c for c, n in greys if val(c) < 0.45), (64, 64, 64))
    h, s, v = colorsys.rgb_to_hsv(*[x / 255 for x in main])
    if accent is None:
        accent = tuple(x * 255 for x in colorsys.hsv_to_rgb(h, min(1, s * 1.6), v * 0.85))
    shades = [_hex([x * 255 for x in colorsys.hsv_to_rgb(h, min(1, s * f), min(1, v * g))])
              for f, g in ((2.6, 0.5), (2.2, 0.72), (1.6, 0.86), (1.0, 1.0), (0.6, 1.0))]
    # the template's own series colours (largest area first), when its charts use more than one hue: categorical
    # palettes (navy, blue, teal ...) are kept as they are instead of being replaced by shades of the main hue
    total = sum(n for _, n in coloured)
    clusters = []                                   # [colour, pixels]: anti-aliased edges join the colour they border
    for c, n in coloured:
        near = next((k for k in clusters if sum((a - b) ** 2 for a, b in zip(c, k[0])) <= 45 ** 2), None)
        if near:
            near[1] += n
        else:
            clusters.append([c, n])
    def blend(c, a, b):                             # c lies on the way from a to b: an edge pixel mix, not a colour
        ab = [y - x for x, y in zip(a, b)]
        t = max(0.0, min(1.0, sum((z - x) * d for z, x, d in zip(c, a, ab)) / (sum(d * d for d in ab) or 1)))
        return sum((z - (x + t * d)) ** 2 for z, x, d in zip(c, a, ab)) < 18 ** 2 and 0.1 < t < 0.9
    series = []
    for c, n in sorted(clusters, key=lambda k: -k[1]):
        if n >= total * 0.006 and not any(blend(c, a, b) for i, a in enumerate(series) for b in series[i + 1:]):
            series.append(c)
    hues = {round(colorsys.rgb_to_hsv(*[x / 255 for x in c])[0] * 12) % 12 for c in series}
    out = {"main": _hex(main), "accent": _hex(accent), "neutral": _hex(neutral), "label": _hex(label),
           "axis": _hex(neutral), "shades": shades}
    if len(series) >= 3 and len(hues) >= 2:
        out["series"] = [_hex(c) for c in series[:8]]
    return out


def _has_glyph(path, ch):
    if not path:
        return False
    from fontTools.ttLib import TTFont
    try:
        return ord(ch) in TTFont(path, fontNumber=0, lazy=True).getBestCmap()
    except Exception:
        return False


def hancom_font_files():
    """Font files Hancom Office installs in its own folder (한컴바탕, 함초롬, 휴먼명조 ...): Hangul uses them, Windows
    does not list them."""
    out = []
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        hnc = Path(base or "") / "Hnc"
        if base and hnc.is_dir():
            out += [str(x) for x in hnc.glob("*/*/Shared/TTF/**/*") if x.suffix.lower() in (".ttf", ".ttc", ".otf")]
    return out


@functools.lru_cache(maxsize=None)
def font_file(face):
    """An installed font file whose name (any language) is `face`, or the closest family member (Windows fonts first,
    then the fonts Hancom Office keeps in its own folder)."""
    from fontTools.ttLib import TTFont, TTCollection
    want = re.sub(r"\s+", "", face or "").lower()
    if not want:
        return None
    best, family = None, []
    for path in sorted(font_manager.findSystemFonts()) + hancom_font_files():
        try:
            fonts = TTCollection(path).fonts if path.lower().endswith(".ttc") else [TTFont(path, lazy=True)]
        except Exception:
            continue
        for f in fonts:
            key = lambda ids: {re.sub(r"\s+", "", str(r)).lower() for r in f["name"].names if r.nameID in ids}
            if want in key((4,)):                     # the face's full name: exactly this face
                return path
            names = key((1, 4, 16))
            if want in names:                         # a family name matches every weight: keep the one nearest regular
                try:
                    weight = f["OS/2"].usWeightClass
                except Exception:
                    weight = 400
                family.append((abs(weight - 400), path))
            elif best is None and any(n and (want.startswith(n) or n.startswith(want)) for n in names):
                best = path
    return min(family)[1] if family else best


_METRICS = {}


def centre_lines(label, font):
    """Hangul draws data labels left-aligned whatever the alignment says: pad each shorter line with leading spaces
    (measured in the chart font) so a multi-line name reads centred, as in the picture charts."""
    lines = label.split(chr(10))
    if len(lines) < 2 or not font:
        return label
    if font not in _METRICS:
        try:
            from fontTools.ttLib import TTFont
            f = TTFont(font, lazy=True)
            _METRICS[font] = (f.getBestCmap(), f["hmtx"])
        except Exception:
            _METRICS[font] = None
    m = _METRICS[font]
    if not m:
        return label
    cmap, hmtx = m
    def width(t):
        return sum(hmtx[cmap[ord(c)]][0] if ord(c) in cmap else 900 for c in t)
    sp = width(" ") or 300
    w = [width(x) for x in lines]
    return chr(10).join(" " * int(round((max(w) - x) / 2 / sp)) + t for t, x in zip(lines, w))


def _ink_rows(im, px_pt):
    """Text lines of a chart picture: runs of rows holding dark grey or black pixels (label colour) -> heights in px.
    Solid dark-grey areas (a grey bar or legend key) are not text: whatever a square of 1.5pt fits in is left out.
    None when the picture is not a chart (mostly white background)."""
    import numpy as np
    from PIL import ImageFilter
    a = np.asarray(im.convert("RGB")).astype(np.int16)
    hi, lo = a.max(axis=2), a.min(axis=2)
    if (lo > 235).mean() < 0.4:
        return None                                   # a photograph or a full-bleed picture, not a chart
    mask = (hi < 128) & (hi - lo < 32)
    k = max(3, int(round(1.5 * px_pt)) | 1)
    m = Image.fromarray((mask * 255).astype(np.uint8))
    solid = np.asarray(m.filter(ImageFilter.MinFilter(k)).filter(ImageFilter.MaxFilter(k))) > 0
    rows = (mask & ~solid).sum(axis=1).tolist()
    out, start = [], None
    for y, n in enumerate(rows + [0]):
        if n >= 2 and start is None:
            start = y
        elif n < 2 and start is not None:
            out.append(y - start)
            start = None
    return out


@functools.lru_cache(maxsize=None)
def _ink_ratio(font):
    """Ink height of a Hangul label line in `font`, per point of font size (about 0.9-1.0 for most Korean fonts)."""
    import matplotlib.pyplot as plt
    fp = font_manager.FontProperties(fname=font) if font else None
    fig = plt.figure(figsize=(4, 0.6), dpi=300)
    fig.text(0.02, 0.3, "전체 남성 여성 30대 40대", fontsize=10, fontproperties=fp, color="#404040")
    buf = io.BytesIO()
    fig.savefig(buf, dpi=300, facecolor="white")
    plt.close(fig)
    rows = _ink_rows(Image.open(buf), 300 / 72) or []
    return max(rows) / (300 / 72) / 10 if rows else 0.95


def text_size(charts, font):
    """The point size of the text in the template's chart pictures: [(image, displayed width in HWPUNIT)] ->
    pt (to 0.5) or None. Each picture's text lines are measured at its size on the page; the median line over all
    chart pictures, divided by the ink height of the chart font, is the size."""
    lines = []
    for im, w in charts:
        if not w:
            continue
        px_pt = im.size[0] / (w / 100)                 # picture pixels per point on the page
        rows = _ink_rows(im, px_pt)
        if rows is None:
            continue
        pts = [h / px_pt for h in rows if 4 <= h / px_pt <= 16]   # 4-16pt of ink: text, not rules or bars
        if len(pts) >= 3:
            lines += pts
    if len(lines) < 3:
        return None
    lines.sort()
    return round(lines[len(lines) // 2] / _ink_ratio(font) * 2) / 2


# ---------------------------------------------------------------- legends of the template's charts
WORDY = re.compile(r"[가-힣A-Za-z0-9]")


def ocr_words(paths, lang="ko"):
    """{path: [{"text", "x", "y", "w", "h"}]} read by the Windows OCR engine; {} elsewhere or when it has no
    recognizer for `lang`."""
    if os.name != "nt" or not paths:
        return {}
    import subprocess
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HERE / "ocr_words.ps1"),
                            lang, *map(str, paths)], capture_output=True, timeout=60 + 10 * len(paths))
        return json.loads(r.stdout.decode("utf-8-sig").strip() or "{}")
    except Exception:
        return {}


def _swatch(rgb, x, y, h):
    """A legend key just left of a word: a filled square or short bar with white around it -> (colour, (x0, y0, x1,
    y1)) or None (a value label inside a bar has the bar running out of the window instead)."""
    import numpy as np
    H = rgb.shape[0]
    x0, y0, y1 = max(0, x - 3 * h), max(0, y - h // 2), min(H, y + h + h // 2)
    reg = rgb[y0:y1, x0:x]
    if reg.shape[1] < h // 2 or reg.shape[0] < h:
        return None
    ink = reg.min(axis=2) < 235
    if ink.sum() < 0.15 * h * h:
        return None
    q = reg // 12
    keys = (q[..., 0] * 10000 + q[..., 1] * 100 + q[..., 2])[ink]
    vals, counts = np.unique(keys, return_counts=True)
    mode = reg[ink][keys == vals[counts.argmax()]].mean(axis=0)
    m = np.abs(reg - mode).max(axis=2) <= 14
    rows, cols = np.nonzero(m.sum(axis=1) >= 0.3 * h)[0], np.nonzero(m.sum(axis=0) >= 0.3 * h)[0]
    if not len(rows) or not len(cols):
        return None
    by0, by1, bx0, bx1 = rows[0], rows[-1] + 1, cols[0], cols[-1] + 1
    bh, bw = by1 - by0, bx1 - bx0
    if not (0.3 * h <= bh <= 1.6 * h and 0.3 * h <= bw <= 2.4 * h and 0.6 <= bw / bh <= 3):
        return None
    if m[by0:by1, bx0:bx1].mean() < 0.85 or by0 == 0 or by1 == reg.shape[0] or bx0 == 0 or bx1 == reg.shape[1]:
        return None
    gap = reg[by0:by1, bx1:]
    if gap.size and (gap.min(axis=2) < 200).mean() > 0.2:
        return None
    return _hex(reg[m].mean(axis=0).round()), (x0 + bx0, y0 + by0, x0 + bx1, y0 + by1)


def _keys_in_band(rgb, y0, y1):
    """Every legend key on a legend row (rows y0..y1, the height of its keys): runs of columns of one solid colour
    over the whole height, white just above and below, about as wide as a key -> [(x0, x1, colour)]."""
    import numpy as np
    H = rgb.shape[0]
    kh = y1 - y0
    band = rgb[y0 + 1:y1 - 1]                          # inside the key's anti-aliased edge
    if band.shape[0] < 2:
        return []
    spread = (band.max(axis=0) - band.min(axis=0)).max(axis=1)
    mean = band.mean(axis=0)
    white = lambda yy: rgb[min(H - 1, max(0, yy))].min(axis=1) > 225
    solid = (spread <= 16) & (band.min(axis=(0, 2)) < 235) & white(y0 - 3) & white(y1 + 2)
    out, x = [], 0
    W = len(solid)
    while x < W:
        if not solid[x]:
            x += 1
            continue
        x1 = x
        while x1 + 1 < W and solid[x1 + 1] and np.abs(mean[x1 + 1] - mean[x]).max() <= 14:
            x1 += 1
        if 0.3 * kh <= x1 + 1 - x <= 3 * kh:
            out.append((x, x1 + 1, _hex(mean[x:x1 + 1].mean(axis=0).round())))
        x = x1 + 1
    return out


def legend_entries(im, words):
    """A chart picture's legend, in reading order: [{"label", "colour"}]. Words OCR read with a key (filled square)
    to their left find the legend's rows; every key on those rows is an entry, named by the words between it and the
    next key ("" when OCR missed them)."""
    import numpy as np
    rgb = np.asarray(im.convert("RGB")).astype(np.int16)
    ws = []
    for w in words:
        t = w.get("text", "")
        lead = re.match(r"[^가-힣A-Za-z0-9(]*", t).group()
        if WORDY.search(t):
            ws.append(dict(w, text=t[len(lead):], probe=bool(lead)))   # "「』기타": the key was read as symbols
    def key(w):
        h = max(8, w["h"])
        k = _swatch(rgb, w["x"], w["y"], h)
        for dx in (range(int(0.8 * h), int(2.2 * h), 2) if w["probe"] and not k else ()):
            k = _swatch(rgb, w["x"] + dx, w["y"], h)    # the key inside the word's box, left of its letters
            if k:
                break
        return k
    seeds = sorted((k for w in ws for k in [key(w)] if k), key=lambda k: (k[1][1] + k[1][3]) / 2)
    if len(seeds) < 2:
        return []
    rows = []
    for c, b in seeds:
        cy = (b[1] + b[3]) / 2
        if rows and abs(cy - rows[-1][0]) < 0.5 * (b[3] - b[1]):
            rows[-1][1].append((c, b))
        else:
            rows.append([cy, [(c, b)]])
    out = []
    for cy, ss in rows:
        y0, y1 = int(np.median([b[1] for _, b in ss])), int(np.median([b[3] for _, b in ss]))
        keys = _keys_in_band(rgb, y0, y1)
        keys += [(b[0], b[2], c) for c, b in ss if not any(k[0] < b[2] and b[0] < k[1] for k in keys)]
        keys.sort()
        for i, (x0, x1, c) in enumerate(keys):
            nxt = keys[i + 1][0] if i + 1 < len(keys) else rgb.shape[1]
            label = [w["text"] for w in sorted(ws, key=lambda w: w["x"])
                     if x1 <= w["x"] + w["w"] / 2 < nxt and abs(w["y"] + w["h"] / 2 - cy) < 0.8 * max(y1 - y0, w["h"])]
            out.append({"label": " ".join(label), "colour": c})
    return out if len(out) >= 2 else []


def chart_legends(images):
    """The legends of the template's chart pictures (Windows OCR reads their labels), one list per picture."""
    import tempfile
    from PIL import ImageOps
    pad = 40                                           # a white margin: OCR misses words touching the picture's edge
    with tempfile.TemporaryDirectory() as d:
        paths = []
        for i, im in enumerate(images):
            p = os.path.join(d, "chart%d.png" % i)
            ImageOps.expand(im.convert("RGB"), pad, "white").save(p)
            paths.append(p)
        words = ocr_words(paths)
        out = []
        for im, p in zip(images, paths):
            ws = [dict(w, x=w["x"] - pad, y=w["y"] - pad) for w in words.get(p) or []]
            leg = legend_entries(im, ws)
            if leg and leg not in out:
                out.append(leg)
        return out


def _norm(s):
    s = re.sub(r"\([^)]*\)", "", s)
    return re.sub(r"[\s·•ㆍ∙‧.,:;/\-]", "", s).lower()


def _likeness(a, b):
    from difflib import SequenceMatcher
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    r = SequenceMatcher(None, a, b).ratio()
    return max(r, 0.8) if a in b or b in a else r     # "매우 만족함" names the template's "매우 만족"


def like_legend(style, names, by_position=False):
    """(order, colours): the data's series in the order of the template chart legend that names the same series,
    each in that legend's key colour. `by_position`: without such a legend, the key colours of a legend with as
    many entries (an "other / don't know" share on a grey key). None when there is neither."""
    legends = style.get("legends") or []
    best = None
    for leg in legends:
        if len(leg) < len(names):
            continue
        pairs = sorted(((_likeness(n, e["label"]), i, j) for i, n in enumerate(names) for j, e in enumerate(leg)), reverse=True)
        got, used = {}, set()
        for s, i, j in pairs:
            if s < 0.6:
                break
            if i not in got and j not in used:
                got[i] = (j, s)
                used.add(j)
        if len(got) < len(names):                      # an entry OCR misread or missed: the rest in order
            if len(leg) != len(names) or 2 * len(got) < len(names):
                continue
            rest = iter(j for j in range(len(leg)) if j not in used)
            got.update({i: (next(rest), 0.5) for i in range(len(names)) if i not in got})
        score = sum(s for _, s in got.values()) - 0.05 * (len(leg) - len(names))
        if best is None or score > best[0]:
            order = sorted(range(len(names)), key=lambda i: got[i][0])
            best = (score, order, [leg[got[i][0]]["colour"] for i in order])
    if best:
        return best[1], best[2]
    same = [tuple(e["colour"] for e in leg) for leg in legends if len(leg) == len(names)]
    if not by_position or not same:
        return None
    grey = lambda c: colorsys.rgb_to_hsv(*[int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)])[1] < 0.12
    fit = lambda cols: sum((OTHER.search(n.strip()) is not None) == grey(c) for n, c in zip(names, cols))
    cnt = Counter(same)
    cols = max(cnt, key=lambda cols: (fit(cols), cnt[cols]))
    return list(range(len(names))), list(cols)


def learn_style(template):
    import like_blocks as LB
    z = zipfile.ZipFile(template)
    head = LB.Header(z.read("Contents/header.xml"))
    # chart pictures: pictures that sit inside a table (figure blocks), with their width on the page
    refs = {}
    for name in z.namelist():
        if re.fullmatch(r"Contents/section\d+\.xml", name):
            xml = z.read(name).decode("utf-8")
            for tbl in re.findall(r"<hp:tbl\b.*?</hp:tbl>", xml, re.S):
                for pic in re.findall(r"<hp:pic\b.*?</hp:pic>", tbl, re.S):
                    ref = re.search(r'binaryItemIDRef="([^"]+)"', pic)
                    sz = re.search(r'<hp:sz width="(\d+)"', pic)
                    if ref:
                        refs.setdefault(ref.group(1), int(sz.group(1)) if sz else 0)
    images = []
    for ref, w in refs.items():
        part = next((n for n in z.namelist() if n.startswith("BinData/") and Path(n).stem == ref), None)
        if part:
            try:
                images.append((Image.open(io.BytesIO(z.read(part))), w))
            except Exception:
                pass
    style = dict(DEFAULT)
    learned = palette_from_images([im for im, _ in images]) if images else None
    if learned:
        style.update(learned)
    style["source"] = "template chart pictures" if learned else "default (no chart picture in the template)"
    # body font: the most used charPr of body text
    sec = z.read("Contents/section0.xml").decode("utf-8")
    cids = Counter(re.findall(r'<hp:run charPrIDRef="(\d+)"><hp:t>[^<]{20,}', sec))
    face = None
    for cid, _ in cids.most_common(5):
        d = head.char_desc(cid)
        if d and d["face"]:
            face = d["face"]
            break
    style["font_face"] = face
    style["font_file"] = font_file(face) if face else None
    pt = text_size(images, style["font_file"])
    if pt:
        style["text_pt"] = pt                          # chart text size on the page, as in the template's charts
    legends = chart_legends([im for im, _ in images]) if images else []
    if legends:
        style["legends"] = legends                     # [[{"label", "colour"}]]: series order and colours per chart
    return style


# ---------------------------------------------------------------- data
def num(s):
    s = str(s).strip().replace(",", "").replace("%", "").replace("−", "-")
    try:
        return float(s)
    except ValueError:
        return None


def read_table(spec):
    path, _, sheet = str(spec).partition("#")
    if path.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        ws = wb[sheet] if sheet else wb.worksheets[0]
        rows = [["" if v is None else str(v) for v in r] for r in ws.iter_rows(values_only=True)]
    else:
        raw = Path(path).read_bytes()
        for enc in ("utf-8-sig", "cp949"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any(c.strip() for c in r)]
    return rows


def panels(rows):
    """[(title, labels, [(series name, values)])]: a label column repeated across the sheet starts a new panel."""
    head, body = rows[0], rows[1:]
    is_label = [all(num(r[c]) is None for r in body if c < len(r) and r[c].strip()) for c in range(len(head))]
    starts = [c for c in range(len(head)) if is_label[c]] or [0]
    out = []
    for k, c0 in enumerate(starts):
        c1 = starts[k + 1] if k + 1 < len(starts) else len(head)
        cols = list(range(c0 + 1, c1))
        labels = [r[c0] for r in body if c0 < len(r) and r[c0].strip()]
        series = [(head[c], [num(r[c]) if c < len(r) else None for r in body if c0 < len(r) and r[c0].strip()]) for c in cols]
        out.append((head[c0] if len(starts) > 1 else "", labels, series))
    if len(out) > 1:
        out = [(s[0][0] if len(s) == 1 else t, l, s) for t, l, s in out]
    return out


# ---------------------------------------------------------------- draw
def group_colours(style, k):
    """Grouped bars: the main (light) colour first, then darker shades of the same hue."""
    return ([style["main"], style["shades"][1], style["shades"][0], style["shades"][2], style["shades"][4]] * 2)[:k]


OTHER = re.compile(r"^(기타|그\s*외|모름|무응답|모르겠다|잘\s*모르겠다)|other|n/?a", re.I)


def stack_colours(style, k, names=None):
    """Stacked shares: the template's series colours when its charts have a categorical palette (an "other / don't know"
    share in grey), else up to five shades of the template hue from dark to light, then greys, never a repeat."""
    names = list(names or [""] * k)
    if style.get("series"):
        pal, out = list(style["series"]), []
        for nm in names:
            out.append(style["neutral"] if OTHER.search(nm.strip()) else (pal.pop(0) if pal else None))
        greys = iter(["#7F7F7F", "#A6A6A6", "#BFBFBF", "#D0D0D0", "#E0E0E0"])
        return [c or next(greys) for c in out]
    blues = [style["shades"][i] for i in (0, 1, 2, 3, 4)][:k]
    greys = ["#7F7F7F", "#A6A6A6", "#BFBFBF", "#D0D0D0", "#E0E0E0", "#EDEDED"]
    return blues + greys[:max(0, k - len(blues))]


def on_dark(col):
    """White value labels on this bar colour: its luminance is low (mid blues and teals too, as template charts
    print them), else the label grey."""
    lin = [(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4) for c in (int(col[i:i + 2], 16) / 255 for i in (1, 3, 5))]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2] < 0.3


def series_look(style, kind, series):
    """(series, colours) for a stacked or grouped chart: in the order and key colours of the template chart legend
    naming the same series (stacked shares also take the colours of a legend with as many entries); else the data's
    own order in the learned palette."""
    like = like_legend(style, [nm for nm, _ in series], by_position=kind == "stacked100")
    if like:
        order, cols = like
        return [series[i] for i in order], cols
    if kind == "stacked100":
        return series, stack_colours(style, len(series), [nm for nm, _ in series])
    return series, group_colours(style, len(series))


def summary_start(labels):
    k = next((i for i, l in enumerate(labels) if any(w in l for w in TOTAL)), None)
    if k is not None and len(labels) - k <= 4:
        return k
    k = next((i for i, l in enumerate(labels) if any(w == l.strip() or l.strip().startswith(w) for w in REFERENCE)), None)
    return k if k is not None and len(labels) - k <= 2 else None


def wrap(label, width=5):
    """Category labels wrap at spaces into lines of about `width` characters; a trailing "(...)" gets its own line."""
    m = re.match(r"^(.+?)\s*(\(.+\))$", label.strip())
    main, paren = (m.group(1), m.group(2)) if m and len(label) > width + 1 else (label, "")
    lines, cur = [], ""
    for w in main.split(" "):
        if cur and len(cur) + 1 + len(w) > width:
            lines.append(cur)
            cur = w
        else:
            cur = (cur + " " + w).strip()
    lines.append(cur)
    if paren:
        lines += [paren] if len(paren) <= width + 3 else paren.split(" ")
    return chr(10).join(lines)


def _legend(ax, ncol, **kw):
    """ax.legend above the plot; the settings are kept so _fit_legends can lay it out again."""
    ax._legend_kw = dict(loc="lower center", bbox_to_anchor=(0.5, 1.0), frameon=False, **kw)
    return ax.legend(ncol=ncol, **ax._legend_kw)


def _fit_legends(fig, axes):
    """A legend wider than the picture (long series names, large text) becomes one legend centred over the whole
    picture, wrapping onto more rows (read left to right) until it fits; the plot moves down to make room.
    A legend that fits is left as it is."""
    W, H = fig.bbox.width, fig.bbox.height
    for ax in axes:
        lg = ax.get_legend()
        if lg is None or not hasattr(ax, "_legend_kw"):
            continue
        fig.canvas.draw()
        bb = lg.get_window_extent()
        if bb.x0 >= 0 and bb.x1 <= W:
            continue
        handles, labels = ax.get_legend_handles_labels()
        kw = {k: v for k, v in ax._legend_kw.items() if k not in ("loc", "bbox_to_anchor")}
        lg.remove()
        n = len(labels)
        top = fig.subplotpars.top if len(axes) == 1 else None
        for ncol in range(n, 0, -1):
            nrow = -(-n // ncol)
            order = [i * ncol + j for j in range(ncol) for i in range(nrow) if i * ncol + j < n]   # matplotlib fills by column
            if len(axes) == 1:
                lg = fig.legend([handles[i] for i in order], [labels[i] for i in order], ncol=ncol,
                                loc="upper center", bbox_to_anchor=(0.5, 1.0), **kw)
            else:                                     # one panel's legend: wrap over its own plot
                lg = ax.legend([handles[i] for i in order], [labels[i] for i in order], ncol=ncol,
                               loc="lower center", bbox_to_anchor=(0.5, 1.0), **kw)
            fig.canvas.draw()
            bb = lg.get_window_extent()
            if bb.width <= W or ncol == 1:
                break
            lg.remove()
        if len(axes) == 1:
            lg.set_in_layout(False)
            fig.tight_layout(rect=(0, 0, 1, 1 - (bb.height + 0.02 * H) / H))


def draw(rows, out, style, kind="auto", title=None, width_in=7.0, max_h_in=None):
    """Draw the chart at `width_in` (the width it takes on the page). With style["text_pt"] (learned from the
    template's chart pictures) the text is that size on the page and a long chart squeezes its rows to stay within
    `max_h_in`; without it the sizes are for a 7-inch picture."""
    if not style.get("font_file"):                     # the template font is not installed: any Korean font, never a box-glyph font
        import render_chart as RC
        style = dict(style, font_file=next((str(Path(f).expanduser()) for f in RC.FONT_CANDIDATES if Path(f).expanduser().exists()), None))
    fp = font_manager.FontProperties(fname=style["font_file"]) if style.get("font_file") else None
    if fp is not None:
        font_manager.fontManager.addfont(style["font_file"])
        plt.rcParams["font.family"] = fp.get_name()
        plt.rcParams["font.weight"] = font_manager.ttfFontProperty(font_manager.get_font(style["font_file"])).weight
    plt.rcParams["axes.unicode_minus"] = False
    ps = panels(rows)
    signed = any(re.search(r"증감|변화|%p|대비", h) for h in rows[0]) or any(
        v is not None and v < 0 for _, _, ss in ps for _, vs in ss for v in vs)
    places = max([len(c.split(".")[1]) for r in rows[1:] for c in r if num(c) is not None and "." in c.strip()] or [0])
    places = min(places, 3)                           # labels show the data's own decimal places
    fmt = lambda v: ("" if v is None else (("+" if signed and v > 0 else "") + ("%.*f" % (places, v))))
    first = ps[0]
    nser = len(first[2])
    sums = [sum(v or 0 for _, vs in first[2] for v in [vs[i]]) for i in range(len(first[1]))]
    if kind == "auto":
        if nser >= 3 and all(95 <= s <= 105 for s in sums if s):
            kind = "stacked100"
        elif nser >= 2:
            kind = "grouped"
        else:
            kind = "hbar" if len(first[1]) > 18 else "bar"
    n = len(ps)
    t = style.get("text_pt")
    scale = t / 7.5 if t else 1.0                     # every text size below scales with the learned size
    fs = lambda x: x * scale
    if kind in ("stacked100", "hbar"):
        if t:
            rows_n = len(first[1])
            top = 3.5 * t / 72                         # legend and margins
            pitch = 3.26 * t / 72                      # a row's height, as on the 7-inch picture
            if max_h_in:
                pitch = max(1.9 * t / 72, min(pitch, (max_h_in - top) / rows_n))
            h_in = top + pitch * rows_n
        else:
            h_in = 0.9 + 0.34 * len(first[1])
    else:
        h_in = (3.4 if n == 1 else 2.6) * (width_in / 7.0 if t else 1)   # stacked panels share one figure box
    fig, axes = plt.subplots(n, 1, figsize=(width_in, h_in * n + 0.25 * (n - 1)), dpi=300)
    axes = [axes] if n == 1 else list(axes)
    lab = style["label"]
    for ax, (ptitle, labels, series) in zip(axes, ps):
        for s in ax.spines.values():
            s.set_visible(False)
        ax.tick_params(length=0, colors=lab, labelsize=fs(7.5))
        cut = summary_start(labels)
        if kind == "stacked100":
            y = list(range(len(labels)))[::-1]
            left = [0.0] * len(labels)
            series, shades = series_look(style, "stacked100", series)
            for (name, vals), col in zip(series, shades):
                vals = [v or 0 for v in vals]
                ax.barh(y, vals, left=left, color=col, height=0.6, label=name, edgecolor="white", linewidth=0.4)
                dark = on_dark(col)
                for yi, l, v in zip(y, left, vals):
                    if v >= 5:
                        ax.text(l + v / 2, yi, "%.*f" % (places, v), ha="center", va="center", fontsize=fs(6.5), color="white" if dark else lab)
                left = [a + b for a, b in zip(left, vals)]
            ax.set_yticks(y)
            groups = [all(v is None for _, vs in series for v in [vs[i]]) for i in range(len(labels))]
            mark = next((m for m in ("▪", "■") if _has_glyph(style.get("font_file"), m)), "")
            ax.set_yticklabels([(mark + " " + l).strip() if g else l for l, g in zip(labels, groups)], fontsize=fs(7.5))
            for tl, g in zip(ax.get_yticklabels(), groups):     # a label row without values heads a group (성별, 연령 ...)
                if g:
                    tl.set_color(style["main"])
                    tl.set_fontweight("bold")
            ax.set_xlim(0, 100)
            ax.set_xticks([])
            _legend(ax, len(series), fontsize=fs(7.5), handlelength=1.2, columnspacing=1.5, labelcolor=lab)
            if cut is not None:
                ax.axhline(y[cut] + 0.5, color="#A6A6A6", linestyle=(0, (3, 3)), linewidth=0.7, zorder=3)
        elif kind == "grouped":
            k = len(series)
            w = 0.8 / k
            series, cols = series_look(style, "grouped", series)
            for j, ((name, vals), col) in enumerate(zip(series, cols)):
                xs = [i + (j - (k - 1) / 2) * w for i in range(len(labels))]
                ax.bar(xs, [v or 0 for v in vals], width=w * 0.9, color=col, label=name)
                for x, v in zip(xs, vals):
                    if v is not None:
                        ax.text(x, v, fmt(v), ha="center", va="bottom" if v >= 0 else "top", fontsize=fs(6), color=lab)
            ax.set_xticks(range(len(labels)))
            ax.set_xticklabels([wrap(l) for l in labels], fontsize=fs(7))
            ax.set_yticks([])
            ax.axhline(0, color=style["axis"], linewidth=0.8)
            _legend(ax, k, fontsize=fs(7.5), labelcolor=lab)
            if cut is not None:
                ax.axvline(cut - 0.5, color="#A6A6A6", linestyle=(0, (3, 3)), linewidth=0.7, zorder=3)
        else:
            vals = series[0][1]
            cols = [style["main"]] * len(labels)
            if cut is not None:
                cols[cut] = style["accent"]
                for i in range(cut + 1, len(labels)):
                    cols[i] = style["neutral"]
            if kind == "hbar":
                y = list(range(len(labels)))[::-1]
                ax.barh(y, [v or 0 for v in vals], color=cols, height=0.55)
                for yi, v in zip(y, vals):
                    if v is not None:
                        ax.text(v, yi, " " + fmt(v), va="center", ha="left" if v >= 0 else "right", fontsize=fs(6.5), color=lab)
                ax.set_yticks(y)
                ax.set_yticklabels(labels)
                ax.set_xticks([])
                ax.axvline(0, color=style["axis"], linewidth=0.8)
            else:
                x = list(range(len(labels)))
                ax.bar(x, [v or 0 for v in vals], color=cols, width=0.55)
                span = (max(v for v in vals if v is not None) - min(min(v for v in vals if v is not None), 0)) or 1
                for xi, v in zip(x, vals):
                    if v is not None:
                        ax.text(xi, v + (0.02 * span if v >= 0 else -0.02 * span), fmt(v), ha="center",
                                va="bottom" if v >= 0 else "top", fontsize=fs(6.5), color=lab)
                ax.set_xticks(x)
                ax.set_xticklabels([wrap(l) for l in labels], fontsize=fs(6.5))
                ax.set_yticks([])
                ax.axhline(0, color=style["axis"], linewidth=0.8)
                lo = min(0, min(v for v in vals if v is not None))
                ax.set_ylim(lo - (0.08 * span if lo < 0 else 0), max(v for v in vals if v is not None) + 0.12 * span)
                if cut is not None:
                    ax.axvline(cut - 0.5, color="#A6A6A6", linestyle=(0, (3, 3)), linewidth=0.7, zorder=3)
        if ptitle and n > 1:
            ax.set_title(ptitle, loc="left", fontsize=fs(8), color=lab, pad=12 if kind != "stacked100" else 22)
    if title:
        fig.suptitle(title, fontsize=fs(9), color=lab)
    fig.tight_layout()
    _fit_legends(fig, axes)
    fig.savefig(out, dpi=300, transparent=False, facecolor="white")
    plt.close(fig)
    return kind


def native_specs(rows, style):
    """The charts draw() makes, as chart_ml specs for native (editable) Hancom charts: [(panel title, spec, kind)],
    one per panel (a sheet with repeated label columns gives several)."""
    ps = panels(rows)
    places = min(max([len(c.split(".")[1]) for r in rows[1:] for c in r if num(c) is not None and "." in c.strip()] or [0]), 3)
    signed = any(re.search(r"증감|변화|%p|대비", h) for h in rows[0]) or any(
        v is not None and v < 0 for _, _, ss in ps for _, vs in ss for v in vs)
    zeros = "0" + ("." + "0" * places if places else "")
    fmt = f"+{zeros};-{zeros};{zeros}" if signed else zeros
    out = []
    fs = lambda x: x * (style["text_pt"] / 7.5) if style.get("text_pt") else x   # as in draw()
    for ptitle, labels, series in ps:
        nser = len(series)
        sums = [sum(v or 0 for _, vs in series for v in [vs[i]]) for i in range(len(labels))]
        kind = "stacked100" if nser >= 3 and all(95 <= x <= 105 for x in sums if x) else ("grouped" if nser >= 2 else "bar")
        cols = None
        if kind != "bar":
            series, cols = series_look(style, kind, series)   # as draw() orders and colours them
        spec = {"kind": "bar", "labels": [centre_lines(wrap(x), style.get("font_file")) for x in labels],   # two or three lines, as draw() writes them
                "font": style.get("font_face"),
                "series": [{"name": n, "values": [v if v is not None else 0 for v in vs]} for n, vs in series],
                "format": fmt, "data_labels": True, "gridlines": False, "value_axis": False, "font_size": fs(8), "gap": 60,
                "names_as_labels": {"size": fs(7 if len(labels) <= 12 else 6.5 if len(labels) <= 15 else 6)},   # Hangul tilts axis names that do not fit; data labels it keeps flat
                "legend": "outside"}                # legend keys in the series colours, drawn by the document
        if kind == "bar":
            cols = [style["main"]] * len(labels)
            cut = summary_start(labels)
            if cut is not None:
                cols[cut] = style["accent"]
                for i in range(cut + 1, len(labels)):
                    cols[i] = style["neutral"]
            spec.update(colors=[style["main"]], point_colors=cols, legend=False)
        elif kind == "grouped":
            spec.update(colors=cols, font_size=fs(7), gap=50)
        else:
            spec.update(kind="stacked100", horizontal=True, reverse_categories=True, colors=cols, format=zeros, labels=labels,
                        label_min=5, font_size=fs(7), gap=40, names_as_labels=None)
            for srs, col in zip(spec["series"], cols):         # white on the dark shades, dark grey on the light ones
                srs["label_color"] = "#FFFFFF" if on_dark(col) else "#404040"
        out.append((ptitle, spec, kind))
    return out


def native_spec(rows, style, title=None):
    """One native chart spec, or (None, reason) when the data has several panels (see native_specs)."""
    specs = native_specs(rows, style)
    if len(specs) != 1:
        return None, "the data has %d panels; a native chart holds one" % len(specs)
    _, spec, kind = specs[0]
    if title:
        spec["title"] = title
    return spec, kind


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("template")
    ap.add_argument("data")
    ap.add_argument("out")
    ap.add_argument("--kind", default="auto")
    ap.add_argument("--title")
    ap.add_argument("--style", help="style.json from an earlier run (skips learning)")
    a = ap.parse_args()
    style = json.load(open(a.style, encoding="utf-8")) if a.style else learn_style(a.template)
    kind = draw(read_table(a.data), a.out, style, a.kind, a.title)
    print(json.dumps({"out": a.out, "kind": kind, "style": style}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    main()
