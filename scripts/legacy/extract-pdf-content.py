"""Best-effort PDF -> content.json extractor (a STARTING POINT, not a finished transcription).

    extract-pdf-content.py SOURCE.pdf OUT_DIR [--dpi 220] [--no-crops] [--min-figure-pt 60]

Writes OUT_DIR/content.json (format: references/content-schema.md, schema: references/content.schema.json),
OUT_DIR/review.md (every decision the script was not sure about, to be fixed by an agent or a human),
OUT_DIR/content.md (page-by-page outline) and OUT_DIR/charts/*.png (crops of embedded raster figures).

What it does, per page (PyMuPDF only, no OCR, no GUI):
  - text lines with font size / bold -> chapter_title ("제3장 ...", "Chapter 3"), headings (numbering patterns
    "1." "1.1" "Ⅰ." "가." "1)" "(1)" "①", the heading marker "□", or bold/larger-than-body style), bullets (marker
    glyphs, level from the marker's indent), notes ("※", "자료:", "주)"), paragraphs; wrapped lines are joined.
  - find_tables() -> table blocks: cells, merged cells from the cell boxes ({r,c,rowspan,colspan}), header rows
    and repeated header rows from bold rows, "stacked" cells ("235\\n(84.5%)" in a row whose first cell is a single
    label) split into two rows with a vertical merge.
  - captions "<표 n>" "[그림 n]" "표 n." "Table n:" kept character for character, attached to the nearest table
    (tables) or figure (embedded raster images) above or below; "(단위: %)" -> unit; "자료:/주)" below -> note.
  - embedded raster figures -> chart blocks + PNG crop. Bar direction is guessed from bar geometry; series and
    categories are derived from the table with the same title ONLY for the two layouts it recognises; otherwise the
    chart has empty series that the agent must fill from the image (check-content.py fails until it is filled).
  - page_break_hint per page (+ printed_page), page numbers / repeated running headers dropped and listed,
    table-of-contents pages -> toc_item.

What it does NOT do: scanned pages (no OCR), vector charts (reported, not extracted), multi-column reading order,
text boxes floating over tables, footnotes, formulas. Treat content.json as a draft: read review.md, open the page
images, fix content.json, run check-content.py until it passes.

Exit codes: 0 content.json written and valid against the schema; 1 written but schema-invalid (see review.md);
2 input error.
"""
import argparse
import difflib
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict, deque
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]  # own folder + scripts/
from content_blocks import NUMBER, caption_prefix, squeeze, table_row_groups, validate_schema, table_structure_errors

TOTAL_LABELS = {"합계", "계", "전체", "총계", "소계", "total", "sum", "all"}
BOLD_FONT = re.compile(r"(bold|black|heavy|semibold|demi|[-_ ]bol$|[-_ ]bd$)", re.I)
PAGE_NUMBER = re.compile(r"^\s*[-–—‒―~]?\s*(?:page\s*|p\.\s*)?\d{1,4}\s*(?:/\s*\d{1,4})?\s*[-–—‒―~]?\s*$", re.I)
CAPTION = re.compile(r"^\s*[<〈\[(「]?\s*(표|그림|도표|도|차트|Table|TABLE|Figure|FIGURE|Fig\.?|Chart)\s*\d")
CHAPTER = re.compile(r"^(?P<num>제\s*\d+\s*[장부편]|Chapter\s+\d+|CHAPTER\s+\d+|PART\s+\d+|Part\s+\d+)\s*(?P<rest>.*)$")
NUMBERED = [  # (regex, level, kind)
    (re.compile(r"^(?P<n>\d{1,2}(?:\.\d{1,2})+)\.?(?=\s|$)\s*(?P<t>.*)$"), None, "arabic-multi"),
    (re.compile(r"^(?P<n>\d{1,2}\.)(?!\d)\s*(?P<t>.*)$"), 1, "arabic"),
    (re.compile(r"^(?P<n>[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ]+\.?)\s*(?P<t>.*)$"), 1, "roman"),
    (re.compile(r"^(?P<n>[가-하]\.)\s+(?P<t>.*)$"), 3, "hangul"),
    (re.compile(r"^(?P<n>\d{1,2}\))\s*(?P<t>.*)$"), 3, "paren"),
    (re.compile(r"^(?P<n>\(\d{1,2}\))\s*(?P<t>.*)$"), 4, "parens"),
    (re.compile(r"^(?P<n>[①-⑮])\s*(?P<t>.*)$"), 4, "circled"),
]
HEADING_MARKERS = "□▣"
BULLET_MARKERS = "❍○●◦•▪▫◆◇▶▷►‣∙·ㆍ■"
DASH_MARKERS = "-–—*"
UNIT = re.compile(r"^[\(\[<]?\s*단위\s*[:：]?\s*(?P<u>[^)\]>]+?)\s*[\)\]>]?$")
NOTE_START = re.compile(r"^(주\s*[\)\:：]|\*|자료\s*[\):：]|출처\s*[\):：]|Source\s*[:：]|Note\s*[:：]|※)", re.I)
LEADER = re.compile(r"^(?P<t>.*?\S)[\s.·…ㆍ\-]{3,}(?P<p>\d{1,4})$")


class Review:
    def __init__(self):
        self.items = []

    def add(self, page, what, why, level="check"):
        self.items.append(dict(page=page, level=level, what=what, why=why))


# ----------------------------------------------------------------------------- page reading

def line_style(spans):
    chars = Counter()
    bold = 0
    total = 0
    for s in spans:
        n = len(s["text"].strip())
        if not n:
            continue
        chars[round(s["size"] * 2) / 2] += n
        total += n
        if (s["flags"] & 16) or BOLD_FONT.search(s["font"]):
            bold += n
    size = chars.most_common(1)[0][0] if chars else 0
    return size, bool(total) and bold / total >= 0.8


def read_page(page):
    """-> dict(lines, images, spans). Line: text, x0,y0,x1,y1, size, bold."""
    d = page.get_text("dict")
    lines, images, spans = [], [], []
    for b in d["blocks"]:
        if b["type"] == 1:
            images.append(tuple(b["bbox"]))
            continue
        for ln in b["lines"]:
            text = unicodedata.normalize("NFC", "".join(s["text"] for s in ln["spans"]).strip())
            for s in ln["spans"]:
                if s["text"].strip():
                    x0, y0, x1, y1 = s["bbox"]
                    spans.append(((x0 + x1) / 2, (y0 + y1) / 2, len(s["text"].strip()),
                                  bool((s["flags"] & 16) or BOLD_FONT.search(s["font"]))))
            if not text:
                continue
            size, bold = line_style(ln["spans"])
            x0, y0, x1, y1 = ln["bbox"]
            lines.append(dict(text=text, x0=x0, y0=y0, x1=x1, y1=y1, size=size, bold=bold))
    return dict(lines=lines, images=images, spans=spans)


def inside(box, x, y, pad=1.0):
    return box[0] - pad <= x <= box[2] + pad and box[1] - pad <= y <= box[3] + pad


# ----------------------------------------------------------------------------- tables

def edge_index(edges, v):
    return min(range(len(edges)), key=lambda i: abs(edges[i] - v))


def cluster(values, tol=1.5):
    out = []
    for v in sorted(values):
        if out and v - out[-1][-1] <= tol:
            out[-1].append(v)
        else:
            out.append([v])
    return [sum(g) / len(g) for g in out]


def row_is_bold(spans, bbox):
    inside_spans = [(n, b) for cx, cy, n, b in spans if inside(bbox, cx, cy, 0.5)]
    total = sum(n for n, _ in inside_spans)
    return bool(total) and sum(n for n, b in inside_spans if b) / total >= 0.9


def parse_table(t, spans, review, page_no):
    """T is a dict made right after find_tables (PyMuPDF keeps table text in module globals that the next
    find_tables call overwrites, so the text must be extracted page by page): bbox, raw, rows[(bbox, cells)]."""
    raw = t["raw"]
    nr, nc = len(raw), max(len(r) for r in raw)
    cells = [c for _, c in t["rows"]]
    xs = cluster([c[0] for row in cells for c in row if c] + [c[2] for row in cells for c in row if c])
    ys_end = [b[3] for b, _ in t["rows"]]
    merges = []
    for r, row in enumerate(cells):
        for j, c in enumerate(row):
            if not c:
                continue
            cs = edge_index(xs, c[2]) - edge_index(xs, c[0])
            rs = 1
            while r + rs < nr and ys_end[r + rs - 1] < c[3] - 2:
                rs += 1
            if cs > 1 or rs > 1:
                merges.append(dict(r=r, c=j, rowspan=max(rs, 1), colspan=max(cs, 1)))
    grid = [[(c or "").strip() for c in (raw[r] + [None] * (nc - len(raw[r])))] for r in range(nr)]
    bold = [row_is_bold(spans, t["rows"][r][0]) for r in range(nr)]
    header_rows = 0
    while header_rows < nr and bold[header_rows]:
        header_rows += 1
    if header_rows in (0, nr):
        header_rows = 1
        review.add(page_no, "table header_rows", "header_rows defaulted to 1 (no bold header row found)")
    repeated = [r for r in range(header_rows, nr) if bold[r] and not bold[r - 1] and sum(1 for c in grid[r] if c) > 1]
    if repeated:
        review.add(page_no, "table repeated_header_rows %s" % repeated, "bold row in the table body treated as a repeated header")

    # stacked cells: a body row whose non-first cells hold k lines each ("235\n(84.5%)") becomes k rows
    lines = [[c.split("\n") if c else [""] for c in row] for row in grid]
    new_rows, rmap = [], []
    split_at = {}
    kind_of = {}
    for r in range(nr):                                       # pass 1: which rows are stacked, and with how many lines
        counts = [len(lines[r][j]) for j in range(1, nc) if grid[r][j]]
        k = Counter(n for n in counts if n >= 2).most_common(1)
        k = k[0][0] if k else 1
        if k >= 2 and r >= header_rows and counts.count(k) >= max(2, (len(counts) + 1) // 2):
            kind_of[r] = k
    # the first column is a label column that gets a vertical merge unless it is stacked in EVERY stacked row
    # (a label that wraps onto 2 lines looks exactly like a 2-line stacked cell otherwise)
    first_stacked = bool(kind_of) and all(len(lines[r][0]) == k for r, k in kind_of.items())
    for r in range(nr):
        k = kind_of.get(r, 1)
        rmap.append(len(new_rows))
        if r not in kind_of:
            new_rows.append([" ".join(x.strip() for x in c.split("\n")).strip() for c in grid[r]])
            continue
        split_at[r] = k
        sub = [[""] * nc for _ in range(k)]
        for j in range(nc):
            L = lines[r][j]
            if len(L) == k and (j > 0 or first_stacked):
                for i in range(k):
                    sub[i][j] = L[i].strip()
            else:
                sub[0][j] = " ".join(x.strip() for x in L).strip()
                if grid[r][j]:
                    merges.append(dict(r=-r - 1, c=j, rowspan=k, colspan=1, pending=True))
        new_rows.extend(sub)
    if split_at:
        review.add(page_no, "table: %d rows with stacked cells split (new rows %s)" % (
            len(split_at), ", ".join("%d-%d" % (rmap[r], rmap[r] + k - 1) for r, k in list(split_at.items())[:6]) + (" ..." if len(split_at) > 6 else "")),
            "a body row whose cells hold k stacked lines became k rows, the single-line cells got a vertical merge; check against the page image")
    if repeated:
        repeated = [rmap[r] for r in repeated]
    out_merges = []
    for m in merges:
        if m.get("pending"):
            r = -m["r"] - 1
            out_merges.append(dict(r=rmap[r], c=m["c"], rowspan=m["rowspan"], colspan=1))
            continue
        r2 = m["r"] + m["rowspan"]
        end = rmap[r2] if r2 < nr else len(new_rows)
        out_merges.append(dict(r=rmap[m["r"]], c=m["c"], rowspan=end - rmap[m["r"]], colspan=m["colspan"]))
    out_merges.sort(key=lambda m: (m["r"], m["c"]))
    if out_merges:
        review.add(page_no, "table: %d merged cells (r,c,rowspan,colspan) %s" % (len(out_merges), [(m["r"], m["c"], m["rowspan"], m["colspan"]) for m in out_merges][:4]),
                   "merges come from the cell boxes and the stacked-cell split; compare with the page image", "info")
    return new_rows, out_merges, header_rows, repeated


# ----------------------------------------------------------------------------- charts

def bar_orientation(pix):
    """('vertical'|'horizontal'|None, votes). Counts elongated coloured blobs (bars); squares (legend swatches) ignored."""
    try:
        import numpy as np
    except ImportError:
        return None, (0, 0)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].astype(int)
    step = max(1, pix.width // 280)
    a = a[::step, ::step]
    mask = ((a.max(2) - a.min(2)) > 45) & (a.max(2) < 250)
    h, w = mask.shape
    seen = np.zeros_like(mask)
    vert = horiz = 0
    for y0 in range(h):
        for x0 in range(w):
            if not mask[y0, x0] or seen[y0, x0]:
                continue
            q = deque([(y0, x0)])
            seen[y0, x0] = True
            ys, xs = [], []
            while q:
                y, x = q.popleft()
                ys.append(y)
                xs.append(x)
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < h and 0 <= xx < w and mask[yy, xx] and not seen[yy, xx]:
                        seen[yy, xx] = True
                        q.append((yy, xx))
            bh, bw = max(ys) - min(ys) + 1, max(xs) - min(xs) + 1
            if len(ys) < 12 or max(bh, bw) < 4 * min(bh, bw) ** 0.5 + 1:
                continue
            if bh > 1.4 * bw:
                vert += 1
            elif bw > 1.4 * bh:
                horiz += 1
    if vert + horiz < 2:
        return None, (vert, horiz)
    return ("vertical" if vert >= horiz else "horizontal"), (vert, horiz)


def numbers_of(text):
    return [float(n) for n in NUMBER.findall((text or "").replace("..", "."))]


def derive_series(table):
    """(categories, [(name, values)], unit, how) from a table with stacked 'count / (ratio)' rows or 'one row per
    group with a last value column'; None when the layout is not one of those."""
    rows, hdr = table["rows"], table.get("header_rows", 1)
    groups = table_row_groups(table)
    body = [g for g in groups if squeeze(g[0]).lower() not in TOTAL_LABELS and g[0]]
    if len(body) < 1 or len(rows[0]) < 3:
        return None
    stacked = any(len(g[1]) > 1 for g in groups)
    cats = [g[0] for g in body]
    if stacked:
        pct = [g for g in body if any("%" in rows[r][j] for r in g[1][1:] for j in range(2, len(rows[0])))]
        if len(pct) == len(body):                       # layout B: header columns are the series, "(84.5%)" sub-row
            cols = [j for j in range(2, len(rows[0])) if rows[0][j] and squeeze(rows[0][j]).lower() not in TOTAL_LABELS]
            series = []
            for j in cols:
                vals = []
                for g in body:
                    r = next(r for r in g[1] if "%" in rows[r][j])
                    n = numbers_of(rows[r][j])
                    vals.append(n[0] if n else None)
                series.append((rows[0][j], vals))
            return cats, series, "%", "stacked rows, percentage sub-row per header column"
        names = []                                       # layout A: sub-row labels are the series, last column holds values
        for g in body:
            for r in g[1]:
                if rows[r][1] and rows[r][1] not in names:
                    names.append(rows[r][1])
        series = []
        for nme in names:
            vals = []
            for g in body:
                r = next((r for r in g[1] if rows[r][1] == nme), None)
                n = numbers_of(rows[r][-1]) if r is not None else []
                vals.append(n[0] if n else None)
            series.append((nme, vals))
        sample = next((rows[r][-1] for g in body for r in g[1] if rows[r][-1]), "")
        unit = re.sub(r"[\d.,\s%-]", "", sample) or ("%" if "%" in sample else None)
        return cats, series, unit, "stacked rows, one sub-row per series, last column holds the value"
    cols = [j for j in range(1, len(rows[0])) if squeeze(rows[0][j]).lower() not in TOTAL_LABELS
            and all(numbers_of(rows[g[1][0]][j]) for g in body)]
    if not cols:
        return None
    series = [(rows[0][j], [numbers_of(rows[g[1][0]][j])[0] for g in body]) for j in cols]
    sample = rows[body[0][1][0]][cols[0]]
    unit = "%" if "%" in sample else (re.sub(r"[\d.,\s-]", "", sample) or None)
    return cats, series, unit, "one row per category, numeric columns are the series"


# ----------------------------------------------------------------------------- text structure

def start_kind(text):
    """What a line's first characters say about the paragraph it starts: (kind, info)."""
    if CAPTION.match(text) and caption_prefix(text):
        return "caption", None
    m = CHAPTER.match(text)
    if m:
        return "chapter", m
    if text[0] in HEADING_MARKERS:
        return "headmark", None
    if text[0] == "※":
        return "note", None
    if text[0] in BULLET_MARKERS or (text[0] in DASH_MARKERS and text[1:2].isspace()):
        return "bullet", None
    for rx, level, name in NUMBERED:
        m = rx.match(text)
        if m and m["t"]:
            return "numbered", (m, level, name)
    return None, None


def build_paragraphs(lines, body, col_x1):
    paras = []
    for ln in lines:
        kind, info = start_kind(ln["text"])
        cur = paras[-1] if paras else None
        cont = False
        if cur and kind is None:
            prev = cur["lines"][-1]
            pitch = ln["y0"] - prev["y0"]
            h = max(prev["y1"] - prev["y0"], ln["y1"] - ln["y0"])
            same_style = abs(ln["size"] - prev["size"]) < 0.6 and ln["bold"] == prev["bold"]
            cont = 0 <= pitch <= 1.5 * h
            if cur["kind"] == "chapter" and not cur["chapter_title_done"]:
                cont = pitch <= 4 * h                         # "제3장" / "내외국인 비교" on two lines of different size
                cur["chapter_title_done"] = True
            elif not same_style:
                cont = False
            elif cur["kind"] in ("bullet", "numbered", "headmark", "note"):
                cont = cont and ln["x0"] >= cur["x0"] - 3
            elif cur["kind"] is None and (ln["x0"] > prev["x0"] + 6 or prev["x1"] < col_x1 - 8 * prev["size"]):
                cont = False                                  # indented first line / short last line starts a paragraph
        if cont:
            cur["lines"].append(ln)
            continue
        paras.append(dict(kind=kind, info=info, lines=[ln], x0=ln["x0"], chapter_title_done=False))
        if kind == "chapter" and not info["rest"].strip():
            paras[-1]["chapter_title_done"] = False
        elif kind == "chapter":
            paras[-1]["chapter_title_done"] = True
    return paras


def para_text(p):
    return " ".join(l["text"] for l in p["lines"]).strip()


def heading_style(p, body):
    l = p["lines"][0]
    return l["size"] >= body * 1.12 or (l["bold"] and l["size"] >= body * 0.97)


# ----------------------------------------------------------------------------- main extraction

def extract(pdf_path, out_dir, dpi, crops, min_fig):
    import fitz
    doc = fitz.open(pdf_path)
    review = Review()
    pages = []
    for pno, page in enumerate(doc, 1):
        data = read_page(page)
        data["rect"] = page.rect
        data["page"] = page                              # tables keep a reference to their page object
        try:
            found = page.find_tables().tables
        except Exception as error:                        # find_tables can fail on odd pages
            found = []
            review.add(pno, "find_tables failed", str(error), "error")
        data["tables"] = []
        for t in found:
            raw = t.extract()
            if len(t.rows) >= 2 and t.col_count >= 2 and sum(1 for r in raw for c in r if c) >= 0.4 * len(t.rows) * t.col_count:
                data["tables"].append(dict(bbox=tuple(t.bbox), raw=raw, rows=[(tuple(r.bbox), list(r.cells)) for r in t.rows]))
        if len(found) != len(data["tables"]):
            review.add(pno, "%d boxed regions ignored as tables" % (len(found) - len(data["tables"])),
                       "fewer than 2 rows/columns or mostly empty; their text stays in the text flow")
        data["figures"] = [b for b in data["images"] if (b[2] - b[0]) >= min_fig and (b[3] - b[1]) >= min_fig
                           and (b[2] - b[0]) * (b[3] - b[1]) < 0.85 * data["rect"].width * data["rect"].height]
        small = len(data["images"]) - len(data["figures"])
        if small:
            review.add(pno, "%d images skipped" % small, "smaller than %d pt or page-sized (logo/background)" % min_fig, "info")
        pages.append(data)

    # drop page numbers and running headers/footers
    band = lambda d, l: l["y0"] < 0.08 * d["rect"].height or l["y1"] > 0.92 * d["rect"].height
    printed = {}
    repeat = Counter()
    for pno, d in enumerate(pages, 1):
        for l in d["lines"]:
            if band(d, l) and not PAGE_NUMBER.match(l["text"]):
                repeat[re.sub(r"\d+", "#", l["text"])] += 1
    running = {k for k, n in repeat.items() if n >= 3 and n >= 0.4 * len(pages)}
    dropped_numbers = Counter()
    for pno, d in enumerate(pages, 1):
        keep = []
        for l in d["lines"]:
            if band(d, l) and PAGE_NUMBER.match(l["text"]):
                printed[pno] = re.sub(r"\D", "", l["text"].split("/")[0])
                dropped_numbers[re.sub(r"\d+", "#", l["text"])] += 1
            elif band(d, l) and re.sub(r"\d+", "#", l["text"]) in running:
                review.add(pno, "running header/footer dropped: %r" % l["text"][:40], "repeated on several pages", "info")
            else:
                keep.append(l)
        d["lines"] = keep
    if printed:
        first = sorted(printed)[0]
        review.add(first, "printed page numbers dropped (%s)" % ", ".join("%s" % k for k in dropped_numbers),
                   "page_break_hint.printed_page holds them (page %d prints %s); pass --first-page-number %s to build.py "
                   "and keep --page-number-regex for check-content.py" % (first, printed[first], printed[first]), "info")

    # body size and column edge
    sizes = Counter()
    for d in pages:
        tb = [t["bbox"] for t in d["tables"]]
        for l in d["lines"]:
            if not any(inside(b, (l["x0"] + l["x1"]) / 2, (l["y0"] + l["y1"]) / 2) for b in tb):
                sizes[l["size"]] += len(l["text"])
    body = sizes.most_common(1)[0][0] if sizes else 10.0

    blocks, outline = [], []
    chapters_seen = {}
    marker_x = defaultdict(list)
    bullet_blocks = []
    unnumbered_heads = []
    figure_no = 0
    headmark_count = 0
    for pno, d in enumerate(pages, 1):
        page = d["page"]
        hint = dict(type="page_break_hint", page=pno)
        if pno in printed:
            hint["printed_page"] = printed[pno]
        blocks.append(hint)
        tb = [t["bbox"] for t in d["tables"]]
        fb = d["figures"]
        flow = [l for l in d["lines"] if not any(inside(b, (l["x0"] + l["x1"]) / 2, (l["y0"] + l["y1"]) / 2) for b in tb)]
        in_fig = [l for l in flow if any(inside(b, (l["x0"] + l["x1"]) / 2, (l["y0"] + l["y1"]) / 2, 0) for b in fb)]
        if in_fig:
            review.add(pno, "%d text lines inside a figure box dropped" % len(in_fig), "chart/figure labels: %r ..." % in_fig[0]["text"][:30])
        flow = [l for l in flow if l not in in_fig]
        flow.sort(key=lambda l: (round(l["y0"] / 2), l["x0"]))
        if not flow and not d["tables"] and not fb:
            review.add(pno, "page has no text, table or figure", "scanned page? OCR is outside this script", "warn")
        wide = [l for l in flow if len(l["text"]) >= 15]
        two_col = sum(1 for a in wide for b in wide if a is not b and a["x1"] < b["x0"] - 10 and abs(a["y0"] - b["y0"]) < 3)
        if two_col >= 3:
            review.add(pno, "possible multi-column layout", "reading order here is top to bottom, left to right per line; verify "
                       "and use check-content.py --skip-order-check if the columns are intentional", "warn")
        drawings = [dr for dr in page.get_drawings() if dr.get("fill") and not any(inside(b, dr["rect"].x0, dr["rect"].y0) for b in tb)]
        if len(drawings) >= 12 and not fb:
            review.add(pno, "%d filled vector shapes outside tables" % len(drawings),
                       "possible VECTOR chart or diagram: not extracted; its labels may appear as paragraphs", "warn")
        col_x1 = max([l["x1"] for l in flow if len(l["text"]) >= 20], default=d["rect"].width)
        paras = build_paragraphs(flow, body, col_x1)

        # table-of-contents page?
        numbered = [p for p in paras if p["kind"] == "numbered" and p["info"][2] in ("arabic", "roman")]
        leaders = [p for p in paras if LEADER.match(para_text(p))]
        others = [p for p in paras if p not in numbered and p["kind"] not in ("chapter",) and p not in leaders]
        is_toc = len(numbered) >= 3 and (len(others) <= 1 and not d["tables"] and not fb or len(leaders) >= 0.6 * len(numbered))
        if is_toc:
            review.add(pno, "page treated as table of contents (%d items)" % len(numbered),
                       "numbered lines with no body text on the page; change toc_item to heading if this is a real body page")

        # captions
        caps = []
        for p in paras:
            if p["kind"] == "caption":
                text = para_text(p)
                caps.append(dict(para=p, text=text, prefix=caption_prefix(text)[0], kind=caption_prefix(text)[1],
                                 y0=p["lines"][0]["y0"], y1=p["lines"][-1]["y1"], x0=p["x0"], used=False))
        for c in caps:
            c["para"]["is_caption"] = True

        def nearest_caption(box, kind):
            best = None
            for c in caps:
                if c["used"] or c["kind"] != kind:
                    continue
                if 0 <= box[1] - c["y1"] <= 70:
                    dist, pos = box[1] - c["y1"], "above"
                elif 0 <= c["y0"] - box[3] <= 70:
                    dist, pos = c["y0"] - box[3], "below"
                else:
                    continue
                if best is None or dist < best[0]:
                    best = (dist, c, pos)
            if best:
                best[1]["used"] = True
                return best[1], best[2]
            return None, "none"

        events = []   # (y, order, block)
        table_blocks = []
        for t in d["tables"]:
            rows, merges, hdr, rep = parse_table(t, d["spans"], review, pno)
            cap, pos = nearest_caption(t["bbox"], "table")
            block = dict(type="table", caption=cap["text"] if cap else None, caption_position=pos, header_rows=hdr,
                         rows=rows, merges=merges, unit=None, note=None, source_page=pno, source_bbox=[round(v, 1) for v in t["bbox"]])
            if rep:
                block["repeated_header_rows"] = rep
            if not cap:
                review.add(pno, "table without caption (rows %d x %d)" % (len(rows), len(rows[0])), "no <표 n>/Table n caption within 70 pt; caption set to null")
            tbx = t["bbox"]
            zone = [tbx[0], min(tbx[1], cap["y0"] if cap else 1e9), tbx[2], max(tbx[3], cap["y1"] if cap else -1)]
            table_blocks.append((block, zone))
            events.append((zone[1], 1, block))
        chart_blocks = []
        for b in fb:
            cap, pos = nearest_caption(b, "figure")
            figure_no += 1
            num = re.search(r"\d+(?:[.\-]\d+)*", cap["prefix"]).group(0).replace(".", "_") if cap else "p%d_%d" % (pno, figure_no)
            crop = None
            ori, votes = None, (0, 0)
            if crops:
                pix = page.get_pixmap(matrix=fitz.Matrix(dpi / 72, dpi / 72), clip=fitz.Rect(b))
                crop = "charts/figure-%s.png" % num
                (Path(out_dir) / "charts").mkdir(parents=True, exist_ok=True)
                pix.save(str(Path(out_dir) / crop))
                small = fitz.Pixmap(pix, 0) if pix.alpha else pix
                ori, votes = bar_orientation(small)
            block = dict(type="chart", caption=cap["text"] if cap else "", caption_position=pos,
                         chart_type="horizontal_bar" if ori == "horizontal" else ("bar" if ori == "vertical" else "unknown"),
                         categories=[], series=[], unit=None, duplicates_table=None, crop=crop, page=pno,
                         storage="embedded_raster_image", value_source="not read: fill from the crop",
                         source_bbox=[round(v, 1) for v in b])
            if ori:
                block["orientation"] = ori
            review.add(pno, "chart %s: type %s guessed from bar geometry (vertical blobs %d, horizontal %d)" %
                       (cap["prefix"] if cap else crop, block["chart_type"], votes[0], votes[1]),
                       "look at %s; line/pie/stacked charts are not recognised" % crop)
            if not cap:
                review.add(pno, "figure without caption on page %d" % pno, "no <그림 n> caption within 70 pt; caption is empty (schema requires text: fill it)", "warn")
            zone = [b[0], min(b[1], cap["y0"] if cap else 1e9), b[2], max(b[3], cap["y1"] if cap else -1)]
            chart_blocks.append((block, zone))
            events.append((zone[1], 1, block))

        # chart <-> table pairing on this page and derived series
        for block, zone in chart_blocks:
            title = re.sub(r"^\s*\S+\s*\d+\S*\s*", "", block["caption"]) if block["caption"] else ""
            cands = [tb_ for tb_, _ in table_blocks if tb_["caption"]]
            twin = next((t for t in cands if squeeze(re.sub(r"^\s*\S+\s*\d+\S*\s*", "", t["caption"])) == squeeze(title) and title), None)
            if not twin and cands and block["caption"]:
                score = lambda t: difflib.SequenceMatcher(None, squeeze(title), squeeze(re.sub(r"^\s*\S+\s*\d+\S*\s*", "", t["caption"]))).ratio()
                best = max(cands, key=score)
                if score(best) >= 0.7:
                    twin = best
                    review.add(pno, "chart %s paired with %s by similar title" % (block["caption"][:10], best["caption"][:10]), "titles are not identical")
            if not twin:
                review.add(pno, "chart %s has no table with the same title on page %d" % (block["caption"][:12], pno),
                           "series/categories left empty: read them off the crop (check-content.py fails until filled)", "warn")
                continue
            block["duplicates_table"] = caption_prefix(twin["caption"])[0]
            got = derive_series(twin)
            if not got:
                review.add(pno, "chart %s: table layout not recognised" % block["caption"][:12], "fill categories/series from %s" % twin["caption"][:12], "warn")
                continue
            cats, series, unit, how = got
            block["categories"] = cats
            block["series"] = [dict(name=n, values=v) for n, v in series]
            block["unit"] = unit
            block["value_source"] = "derived from %s (%s)" % (block["duplicates_table"], how)
            review.add(pno, "chart %s: series derived from %s (%s)" % (block["caption"][:12], block["duplicates_table"], how),
                       "values are the table's, not read from the image: compare with the crop (legend order, decimals, %s)" % ("'..' typos" if any(".." in c for r in twin["rows"] for c in r) else "labels"))
            if unit is None:
                review.add(pno, "chart %s: unit unknown" % block["caption"][:12], "set chart.unit from the image axis/legend", "warn")

        # unit / note lines next to tables and charts
        zones = table_blocks + chart_blocks
        for p in list(paras):
            txt = para_text(p)
            y0, y1 = p["lines"][0]["y0"], p["lines"][-1]["y1"]
            m = UNIT.match(txt)
            for block, zone in zones:
                near_above = 0 <= zone[1] - y1 <= 22 and zone[0] - 5 <= p["x0"] <= zone[2]
                near_below = 0 <= y0 - zone[3] <= 28 and zone[0] - 5 <= p["x0"] <= zone[2]
                if m and (near_above or near_below or (zone[1] - 5 <= y0 <= zone[3] + 5 and p["x0"] > (zone[0] + zone[2]) / 2)) and not block.get("unit") and block["type"] == "table":
                    block["unit"] = m["u"].strip()
                    paras.remove(p)
                    review.add(pno, "unit %r attached to %s" % (block["unit"], (block["caption"] or "table")[:12]), "taken from a '단위:' line", "info")
                    break
                if m and block["type"] == "chart" and (near_above or near_below) and not block.get("unit"):
                    block["unit"] = m["u"].strip()
                    paras.remove(p)
                    break
                if NOTE_START.match(txt) and near_below and block["type"] == "table" and not block.get("note"):
                    block["note"] = txt
                    paras.remove(p)
                    review.add(pno, "note attached to %s: %r" % ((block["caption"] or "table")[:12], txt[:30]), "line directly below the table", "info")
                    break

        # text paragraphs -> blocks
        pbl = []
        for p in paras:
            if p.get("is_caption"):
                c = next(c for c in caps if c["para"] is p)
                if c["used"]:
                    continue
                review.add(pno, "orphan caption %r" % c["text"][:30], "no table/figure within 70 pt; kept as a paragraph", "warn")
                pbl.append((p["lines"][0]["y0"], 0, dict(type="paragraph", text=c["text"], source_page=pno)))
                continue
            text, l0 = para_text(p), p["lines"][0]
            box = [round(min(l["x0"] for l in p["lines"]), 1), round(l0["y0"], 1), round(max(l["x1"] for l in p["lines"]), 1), round(p["lines"][-1]["y1"], 1)]
            kind, info = p["kind"], p["info"]
            b = None
            if kind == "chapter":
                num, rest = re.sub(r"\s+", "", info["num"]) if info["num"].startswith("제") else info["num"], info["rest"].strip()
                if len(p["lines"]) > 1 and not rest:
                    rest = " ".join(l["text"] for l in p["lines"][1:])
                elif len(p["lines"]) > 1:
                    rest = (rest + " " + " ".join(l["text"] for l in p["lines"][1:])).strip()
                b = dict(type="chapter_title", text=(num + " " + rest).strip(), number=num, title=rest)
                if num in chapters_seen and chapters_seen[num] != pno:
                    b["role"] = "running_title_on_body_start"
                    review.add(pno, "chapter title %r again on page %d" % (b["text"], pno), "role set to running_title_on_body_start (cover title seen on page %d)" % chapters_seen[num], "info")
                chapters_seen.setdefault(num, pno)
            elif kind == "caption":
                b = dict(type="paragraph", text=text)
            elif kind == "headmark":
                headmark_count += 1
                b = dict(type="heading", level=2, number=None, marker=text[0], text=text[1:].strip())
            elif kind == "note":
                b = dict(type="note", text=text)
            elif kind == "bullet":
                m = text[0]
                b = dict(type="bullet", level=1, marker=m, text=text[1:].strip())
                marker_x[m].append(p["x0"])
                bullet_blocks.append(b)
                b["_x"] = p["x0"]
            elif kind == "numbered":
                m, level, name = info
                num, rest = m["n"], m["t"].strip()
                if len(p["lines"]) > 1:
                    rest = (rest + " " + " ".join(l["text"] for l in p["lines"][1:])).strip()
                if is_toc and name in ("arabic", "roman"):
                    tp = LEADER.match(num + " " + rest)
                    b = dict(type="toc_item", number=num, text=(LEADER.match(rest)["t"] if LEADER.match(rest) else rest))
                    if LEADER.match(rest):
                        b["target_page"] = LEADER.match(rest)["p"]
                elif heading_style(p, body):
                    lv = level or (num.count(".") + (0 if num.endswith(".") else 1))
                    if level is None:
                        lv = min(6, len(num.rstrip(".").split(".")))
                    b = dict(type="heading", level=lv, number=num, text=rest)
                else:
                    b = dict(type="bullet", level=1, marker=num, text=rest)
                    marker_x[num].append(p["x0"])
                    bullet_blocks.append(b)
                    b["_x"] = p["x0"]
                    review.add(pno, "numbered line %r at body size treated as bullet (marker %r)" % (text[:20], num), "change to heading if it is one")
            elif heading_style(p, body):
                b = dict(type="heading", level=0, number=None, text=text, _size=l0["size"])
                unnumbered_heads.append(b)
                review.add(pno, "heading %r chosen by font style only (size %.1f, bold %s)" % (text[:25], l0["size"], l0["bold"]),
                           "no numbering; level assigned by size rank", "check")
            else:
                b = dict(type="paragraph", text=text)
            b.update(source_page=pno, source_bbox=box)
            pbl.append((l0["y0"], 0, b))
        events.extend(pbl)
        events.sort(key=lambda e: (e[0], e[1]))
        blocks.extend(e[2] for e in events)

    # levels for bullets (by marker indent) and unnumbered headings (by size)
    order = sorted(marker_x, key=lambda m: sorted(marker_x[m])[len(marker_x[m]) // 2])
    levels, last = {}, None
    for m in order:
        x = sorted(marker_x[m])[len(marker_x[m]) // 2]
        if last is None or x - last > 4:
            levels[m] = (max(levels.values()) + 1) if levels else 1
        else:
            levels[m] = levels[order[order.index(m) - 1]]
        last = x
    for b in bullet_blocks:
        b["level"] = levels[b["marker"]]
        b.pop("_x", None)
    if len(levels) > 1:
        review.add(0, "bullet levels by marker indent: %s" % levels, "verify nested bullets", "check")
    hs = sorted({b["_size"] for b in unnumbered_heads}, reverse=True)
    for b in unnumbered_heads:
        b["level"] = hs.index(b.pop("_size")) + 1
    if headmark_count:
        review.add(0, "%d lines starting with '%s' are headings (level 2)" % (headmark_count, "/".join(HEADING_MARKERS)),
                   "policy: □ is a heading marker; if the source uses it as a list marker change them to bullet", "check")
    for b in blocks:
        for k in [k for k, v in b.items() if k.startswith("_")]:
            b.pop(k)
    return blocks, review, len(pages), printed


def write_outputs(blocks, review, out_dir, pdf_path, npages, printed):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "content.json").write_text(json.dumps(blocks, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    errors = validate_schema(blocks)
    for b in blocks:
        if b["type"] == "table" and not errors:
            errors += table_structure_errors(b)
    counts = Counter(b["type"] for b in blocks)
    md = ["# 내용 추출 개요 (extract-pdf-content.py)", "", "원본: %s (%d쪽)" % (Path(pdf_path).name, npages), "",
          "블록: " + ", ".join("%s %d" % kv for kv in sorted(counts.items())), ""]
    for b in blocks:
        t = b["type"]
        if t == "page_break_hint":
            md.append("\n## 원본 %d쪽%s" % (b["page"], " (인쇄 쪽번호 %s)" % b["printed_page"] if b.get("printed_page") else ""))
        else:
            md.append("- %s: %s" % (t, str(b.get("caption") or b.get("text") or "")[:100]))
    (out / "content.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    rv = ["# 검토 목록 (review.md)", "",
          "이 파일은 extract-pdf-content.py가 확신하지 못한 결정의 전체 목록이다. content.json은 **초안**이다.",
          "아래를 쪽 이미지와 대조해 content.json을 고치고, check-content.py가 통과할 때까지 반복한다.", ""]
    if errors:
        rv += ["## 스키마 오류 (먼저 고칠 것)", ""] + ["- " + e for e in errors[:40]] + [""]
    rv += ["## 다음 단계", "", "```", "check-content.py %s content.json --json check.json" % Path(pdf_path).name, "```",
           "- 종료 코드 1이면 check.json의 unmapped(원문에 있는데 블록에 없는 줄), strings_not_verbatim_in_source, chart_vs_table을 고친다.",
           "- 쪽번호를 지웠다면 build.py에 `--first-page-number %s`를 준다." % (printed[sorted(printed)[0]] if printed else "<첫 쪽번호>"), ""]
    for level, title in (("error", "오류"), ("warn", "경고 (사람이 채워야 함)"), ("check", "확인 필요"), ("info", "참고")):
        items = [i for i in review.items if i["level"] == level]
        if items:
            rv += ["## %s (%d)" % (title, len(items)), ""]
            rv += ["- %s %s: %s" % ("p.%d" % i["page"] if i["page"] else "문서", i["what"], i["why"]) for i in items]
            rv.append("")
    (out / "review.md").write_text("\n".join(rv), encoding="utf-8")
    return errors


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("source", type=Path)
    cli.add_argument("out_dir", type=Path)
    cli.add_argument("--dpi", type=int, default=220, help="resolution of figure crops")
    cli.add_argument("--no-crops", action="store_true", help="do not write figure crops (charts then have no crop/orientation)")
    cli.add_argument("--min-figure-pt", type=float, default=60, help="images smaller than this (pt) are not figures")
    a = cli.parse_args()
    if not a.source.is_file() or a.source.suffix.lower() != ".pdf":
        cli.exit(2, "Input error: SOURCE must be an existing .pdf\n")
    try:
        blocks, review, npages, printed = extract(a.source, a.out_dir, a.dpi, not a.no_crops, a.min_figure_pt)
    except Exception as error:
        cli.exit(2, "Input error: %s\n" % error)
    errors = write_outputs(blocks, review, a.out_dir, a.source, npages, printed)
    counts = Counter(b["type"] for b in blocks)
    print("wrote %s: %s; %d review items (%d need action)" % (a.out_dir / "content.json", dict(counts), len(review.items),
          sum(1 for i in review.items if i["level"] in ("error", "warn"))))
    if errors:
        print("schema-invalid: %d errors, see review.md" % len(errors), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
