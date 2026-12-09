"""Pour a document's content into ANY report template: learn the template's formats, read the content, match
each piece of content to the template format of the same kind, and write a CONTENT.json for compose.py in which
every new block is built "like" a template paragraph (see like_blocks.py). Nothing about a particular template is
hard-coded: the formats come from the template itself (what its paragraphs, tables and figure blocks look like,
their style names, and what usually comes before/after them).

    pour.py TEMPLATE.hwpx SOURCE.md OUT_DIR [--before TEXT | --after TEXT | --replace-body]
            [--retitle "OLD=>NEW" ...] [--compose OUT.hwpx]

OUT_DIR gets  formats.json   the learned formats (kind, level, exemplar paragraph, where it is used) and spacing rules
              plan.md        which template format every content block was given (read it; change content.json if needed)
              content.json   the template's own blocks + the new blocks, ready for compose.py
Where the new content goes: --before/--after a template block whose text starts with TEXT (e.g. a new chapter
before the summary), or --replace-body (the template's body is replaced). --retitle rewrites a kept template
text (a divider title, a section title) in its own format. Footnotes [^n] become real footnotes, "**lead**"
becomes the template's bold twin of the body font, "(단위 ...)" lines go into the unit slot of the next figure/table.

Content kinds read from Markdown: ## section, ### heading, #### heading 2, - bullet (indent = level), plain paragraph,
**bold-only line** label, "그림/표 N | title" captions, "(단위 ...)" units, ![](picture) figures, | tables |,
"주:/자료:/출처:/※" notes, "가) ..." sub-titles, [^n]: footnote texts. "> " quote lines are author notes (skipped).
"""
import argparse
import importlib.util
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import like_blocks as LB  # noqa: E402
import data_chart as DC  # noqa: E402


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


AT = _load("analyze_template", "analyze-template.py")
EX = _load("extract_content", "extract-content.py")

RE_FIG_CAP = re.compile(r"^(?:<|\[)?\s*(그림|도표|차트|Figure|Fig\.)\s*[\dA-Za-z][\d\-–.]*\s*(?:>|\])?\s*[|:.]?\s*")
RE_TBL_CAP = re.compile(r"^(?:<|\[)?\s*(표|Table)\s*[\dA-Za-z][\d\-–.]*\s*(?:>|\])?\s*[|:.]?\s*")
RE_NOTE = re.compile(r"^\s*(주\s*[:)）]|자료\s*[:：]|출처\s*[:：]|※|Note\s*:|Source\s*:)")
RE_UNIT = re.compile(r"^\s*[\(（]\s*(단위|Unit|Base)")
RE_SUB = re.compile(r"^\s*[가-하]\)\s+\S")
RE_UNIT_LIKE = re.compile(r"^\s*[(（<\[]?\s*(단위|unit|base|자료|출처)", re.I)
RE_SECTION_NO = re.compile(r"^\s*([ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+|[IVX]+|제\s*\d+\s*[장편부])\s*[.)]?\s")
HEADING_LEVEL = {"num_dot": 1, "num_paren": 2, "hangul_dot": 3, "paren_num": 4}
NOTE_STYLE = re.compile(r"^주\)?$|주석|출처|자료|^note|source", re.I)
FIG_CAP_STYLE = re.compile(r"그림\s*제목|그림\s*캡션|figure", re.I)
TBL_CAP_STYLE = re.compile(r"표\s*제목|표\s*캡션|table\s*caption", re.I)
CAPTION_STYLE = re.compile(r"캡션|caption", re.I)


def table_numeric(top):
    """Share of numeric cells in a table's body (rows after the first, columns after the first)."""
    P = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
    tbl = next(top.iter(P + "tbl"))
    vals = []
    for tr in tbl.findall(P + "tr")[1:]:
        for tc in tr.findall(P + "tc")[1:]:
            t = "".join(x.text or "" for x in tc.iter(P + "t")).strip()
            if t:
                vals.append(t)
    return round(sum(bool(re.fullmatch(r"[-−+]?\(?[\d,]*\.?\d+\)?%?|-", v)) for v in vals) / max(1, len(vals)), 2)


# ================================================================ 1. learn the template's formats
def learn(template):
    res, feats = AT.analyze(template)
    doc = AT.Doc(template)
    head = LB.Header(doc.z.read("Contents/header.xml"))
    style_name = {s.get("id"): (s.get("name") or "") for s in head.styles}
    sec = res["structure"]["body_section"]
    ex = EX.extract(template)
    first = ex["keep_first"] or 0
    body = [f for f in feats if f["sec"] == sec and f["i"] >= first]

    def kind(f):
        sn = style_name.get(f["style"], "")
        t = f["text"]
        if f["kind"] == "empty":
            return ("note", None) if NOTE_STYLE.search(sn) else ("spacer", None)
        if f["kind"] == "text":
            if RE_FIG_CAP.match(t) or (FIG_CAP_STYLE.search(sn) and not RE_TBL_CAP.match(t)):
                return ("caption_figure", None)
            if RE_TBL_CAP.match(t) or TBL_CAP_STYLE.search(sn):
                return ("caption_table", None)
            if CAPTION_STYLE.search(sn):
                return ("caption_figure", None)
            if RE_NOTE.match(t) or NOTE_STYLE.search(sn):
                return ("note", None)
            if f["marker"] in ("roman", "chapter"):
                return ("section", None)
            if f["marker"] in HEADING_LEVEL:
                return ("heading", HEADING_LEVEL[f["marker"]])
            if f["marker"] == "box" and not f["sentence"] and f["chars"] <= 40:
                return ("heading", 1)                        # "□ 제목": the box marker heads a topic in Korean reports
            if f["marker"] in ("bullet", "auto_bullet", "symbol", "box", "arrow", "auto_number"):
                return ("bullet", None)
            if f["bold"] and f["chars"] <= 25 and not f["sentence"]:
                return ("label", None)
            return ("body", None)
        if f["kind"] == "table":
            t = f["table"]
            cls = f.get("table_class")
            if t["rows"] == 1 and t["non_empty_cells"] <= 3 and not t["pictures"] and cls not in ("toc", "cover") \
                    and RE_SECTION_NO.match(t["all_text"]) and len(t["all_text"]) <= 40:
                return ("section", None)                     # "Ⅰ. | 출퇴근 실태": a numbered section title set in a box
            if cls in ("toc", "cover", "band"):
                return ("decor", None)
            if cls == "chart_block" or t["pictures"]:
                return ("figure", None)
            if t["rows"] == 1 and t["non_empty_cells"] <= 2 and len(t["all_text"]) <= 25:
                return ("label", None)
            if cls == "callout_box" or t["rows"] == 1:
                return ("callout", None)
            return ("table", None)
        if f["kind"] == "picture":
            return ("decor", None) if f["page_break"] else ("figure", None)
        return ("decor", None)

    tops = doc.tops_by[doc.sections[sec]]
    for f in body:
        f["k"], f["lvl"] = kind(f)
    # bullet levels: inside a run of bullets, a bullet indented further than the one above it is one level deeper
    run = []
    for f in body:
        if f["k"] == "bullet":
            left = AT.indent_info(f["para"])[0]
            while run and left < run[-1][0]:
                run.pop()
            if run and left > run[-1][0]:
                run.append((left, run[-1][1] + 1))
            elif not run:
                run.append((left, 1))
            f["lvl"] = run[-1][1]
        elif f["k"] != "spacer":
            run = []
    # regions = stretches between full-page decorations (chapter dividers); the richest is the main exemplar region
    regions, cur = [], []
    for f in body:
        if f["k"] == "decor" and f["page_break"]:
            if cur:
                regions.append(cur)
            cur = []
            continue
        cur.append(f)
    if cur:
        regions.append(cur)
    richness = [len({(f["k"], f["lvl"]) for f in r if f["k"] not in ("spacer", "decor")}) for r in regions]
    order = sorted(range(len(regions)), key=lambda k: (-richness[k], k))
    rank = {f["i"]: order.index(k) for k, r in enumerate(regions) for f in r}

    formats = {}
    grammar = defaultdict(list)                     # (prev kind, next kind) -> [(region rank, [spacer paragraphs])]
    for r in regions:
        prev, prev_any, gap = None, None, []
        run_start_prev = prev_data = None
        for f in r:
            if f["k"] == "spacer":
                gap.append(f["i"])
                continue
            if f["k"] == "decor":
                prev, gap = None, []
                continue
            key = (f["k"], f["lvl"], f["paraPr"], f["style"], f["char"],
                   (f["table"]["cols"] if f["kind"] == "table" else None), f["page_break"])
            fm = formats.setdefault(key, {"kind": f["k"], "level": f["lvl"], "paragraphs": [], "after": Counter(),
                                          "page_break": f["page_break"], "style": style_name.get(f["style"], ""),
                                          "look": [f["style"], f["char"]],
                                          "prefix": (re.match(r"^(\S)\s+", f["text"]).group(0) if f["marker"] in ("bullet", "box", "arrow", "symbol")
                                                     and re.match(r"^(\S)\s+", f["text"]) else ""),
                                          "sample": (f["text"] or (f.get("table") or {}).get("all_text", ""))[:40]})
            fm["paragraphs"].append(f["i"])
            if f["k"] == "bullet" and prev_any == "bullet":
                ctx = run_start_prev
            else:
                ctx = prev_data if prev == "note" and f["k"] != "note" else prev
                run_start_prev = ctx
            fm["after"][ctx or "start"] += 1
            if f["kind"] == "table":
                fm["numeric"] = table_numeric(tops[f["i"]])
                fm["cols"] = f["table"]["cols"]
            if f["k"] == "figure" and "pic_size" not in fm:   # the picture's size on the page (HWPUNIT), for redrawn charts
                sz = next((el for pic in tops[f["i"]].iter() if pic.tag.endswith("}pic")
                           for el in pic if el.tag.endswith("}sz")), None)
                if sz is not None and int(sz.get("width") or 0) > 0:
                    fm["pic_size"] = [int(sz.get("width")), int(sz.get("height") or 0)]
            grammar[(prev or "start", f["k"])].append((rank[f["i"]], gap))
            if f["k"] != "note":
                prev_data = f["k"]
            prev, prev_any, gap = f["k"], f["k"], []
    out = []
    for n, (key, fm) in enumerate(formats.items()):
        fm["id"] = f"F{n}"
        fm["region_rank"] = min(rank[i] for i in fm["paragraphs"])
        fm["like"] = min(fm["paragraphs"], key=lambda i: (rank[i], i))
        fm["after"] = dict(fm["after"])
        out.append(fm)
    gram = {}
    for (a, b), seen in grammar.items():
        seen.sort(key=lambda x: x[0])
        gram[f"{a}>{b}"] = seen[0][1]
    before = {}
    for k in {b for (_, b) in grammar}:
        seqs = [tuple(g) for (a, b), seen in grammar.items() if b == k for _, g in seen]
        if seqs and len(set(seqs)) == 1 and seqs[0]:
            before[k] = list(seqs[0])
    return {"template": str(template), "keep_first": first, "body_section": sec, "formats": out, "spacing": gram,
            "spacing_before": before, "regions": [[r[0]["i"], r[-1]["i"]] for r in regions], "main_region": order[0] if order else None}, ex


# ================================================================ 2. read the content
def read_markdown(path):
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    base = Path(path).parent
    blocks, notes, footnotes = [], [], {}
    i = 0
    while i < len(lines):
        raw = lines[i].rstrip()
        s = raw.strip()
        m = re.match(r"^\[\^(\w+)\]:\s*(.*)$", s)
        if m:
            footnotes[m.group(1)] = m.group(2).strip()
            i += 1
            continue
        if not s or re.fullmatch(r"-{3,}|\*{3,}|_{3,}", s):
            i += 1
            continue
        if s.startswith("<!--"):
            while i < len(lines) and "-->" not in lines[i]:
                i += 1
            i += 1
            continue
        if s.startswith(">"):
            notes.append(f"line {i + 1}: author note skipped: {s[1:].strip()[:60]}")
            i += 1
            continue
        hm = re.match(r"^(#{1,6})\s+(.*)$", s)
        if hm:
            n = len(hm.group(1))
            text = hm.group(2).strip()
            if n == 1:
                blocks.append({"k": "title", "text": text, "line": i + 1})
            elif n == 2:
                blocks.append({"k": "section", "text": text, "line": i + 1})
            else:
                blocks.append({"k": "heading", "lvl": n - 2, "text": text, "line": i + 1})
            i += 1
            continue
        if s.startswith("|"):
            j = i
            rows = []
            while j < len(lines) and lines[j].strip().startswith("|"):
                cells = [c.strip() for c in lines[j].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                    rows.append(cells)
                j += 1
            blocks.append({"k": "table", "rows": rows, "line": i + 1})
            i = j
            continue
        pm = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)", s)
        if pm:
            blocks.append({"k": "figure", "src": str((base / pm.group(2)).resolve()), "alt": pm.group(1), "line": i + 1})
            i += 1
            continue
        bm = re.match(r"^(\s*)[-*+]\s+(.*)$", raw)
        if bm:
            indent = len(bm.group(1).replace("\t", "    "))
            blocks.append({"k": "bullet", "lvl": indent // 2 + 1, "text": bm.group(2).strip(), "line": i + 1})
            i += 1
            continue
        plain = re.sub(r"^\*\*(.+)\*\*$", r"\1", s) if re.fullmatch(r"\*\*[^*]+\*\*", s) else None
        t = plain if plain is not None else s
        if RE_FIG_CAP.match(t):
            blocks.append({"k": "caption_figure", "text": t, "line": i + 1})
        elif RE_TBL_CAP.match(t):
            blocks.append({"k": "caption_table", "text": t, "line": i + 1})
        elif RE_UNIT.match(t):
            blocks.append({"k": "unit", "text": t, "line": i + 1})
        elif RE_NOTE.match(t):
            blocks.append({"k": "note", "text": t, "line": i + 1})
        elif RE_SUB.match(t):
            blocks.append({"k": "subtitle", "text": t, "line": i + 1})
        elif plain is not None:
            blocks.append({"k": "label", "text": plain, "line": i + 1})
        else:
            blocks.append({"k": "body", "text": s, "line": i + 1})
        i += 1
    return blocks, footnotes, notes


# ================================================================ 3. match content to formats
FALLBACK = {"label": [("label", None), ("heading", 9), ("body", None)],
            "subtitle": [("heading", 3), ("caption_table", None), ("label", None), ("body", None)],
            "caption_figure": [("caption_figure", None), ("caption_table", None), ("body", None)],
            "caption_table": [("caption_table", None), ("caption_figure", None), ("label", None), ("body", None)],
            "note": [("note", None), ("body", None)],
            "body": [("body", None), ("bullet", 1)],
            "section": [("section", None), ("heading", 1)]}


def numeric_share(rows):
    cells = [c for r in rows[1:] for c in r[1:] if c.strip()]
    return sum(bool(re.fullmatch(r"[-−+]?[\d,]*\.?\d+%?|-", c.strip())) for c in cells) / max(1, len(cells))


def choose(L, kind, lvl, ctx, extra=None):
    """The template format for a content block: same kind (and level), then the format whose usual predecessor is
    the content's predecessor, then the template's main region, then the most used."""
    fmts = [f for f in L["formats"] if f["kind"] == kind]
    if kind in ("heading", "bullet") and fmts:
        levels = sorted({f["level"] for f in fmts})
        want = min(levels, key=lambda v: (abs(v - (lvl or 1)), v)) if lvl not in levels else lvl
        if kind == "heading" and lvl and lvl > max(levels):
            return None                                      # deeper than any template heading: let the fallback decide
        fmts = [f for f in fmts if f["level"] == want]
    if not fmts:
        return None

    # one look per kind across the new content: the main region's format is the default; a context variant is
    # used only when the template shows it in the same region, or when it has the same style and font (it differs
    # only in paragraph shape, e.g. a page break before a heading that follows a table)
    if kind == "table" and extra is not None:              # text tables and number tables are different formats
        same_type = [f for f in fmts if (f.get("numeric", 0) > 0.6) == (extra["numeric"] > 0.6)]
        fmts = same_type or fmts
    default = min(fmts, key=lambda f: (f["region_rank"], -len(f["paragraphs"]), f["like"]))
    fmts = [f for f in fmts if f is default or f["region_rank"] == default["region_rank"] or f["look"] == default["look"]]

    near = L.get("near")
    nearest = None
    if near is not None:                                   # the chapter the new content lands in: from the last section
        regions = L.get("regions") or []                  # title before it, or from the chapter divider before it
        starts = sorted({i for f in L["formats"] if f["kind"] == "section" for i in f["paragraphs"]} | {r[0] for r in regions})
        chap = lambda i: max([s for s in starts if s <= i], default=-1)
        inside = not regions or any(r[0] <= near <= r[1] for r in regions)    # right after a divider: a new chapter
        here = [f for f in fmts if any(chap(i) == chap(near) for i in f["paragraphs"])] if inside else []
        if here and len(here) < len(fmts):
            nearest = min(here, key=lambda f: (not (ctx in f["after"]), min(abs(i - near) for i in f["paragraphs"])))

    def score(f):
        s = 4 * (ctx in f["after"]) - 2 * f["region_rank"] + 0.1 * len(f["paragraphs"])
        if f is nearest:                                   # inserting: among the formats that fit the context, the one used
            s += 3                                         # nearest the insertion point (the same chapter) wins
        if kind == "table" and extra is not None:
            s += 3 * (1 - abs(f.get("numeric", 0) - extra["numeric"])) + 2 * (f.get("cols") == extra["cols"])
        return s
    return max(fmts, key=score)


def find_data(src, data_dir=None):
    """The data behind a figure: a CSV/XLSX with the picture's name, in --figure-data DIR, next to the picture or in
    a data/ folder beside it. A figure given as a data file itself (![](x.csv)) is its own data."""
    p = Path(src)
    if p.suffix.lower() in (".csv", ".xlsx", ".xlsm"):
        return p
    for d in ([Path(data_dir)] if data_dir else []) + [p.parent, p.parent / "data"]:
        for ext in (".csv", ".xlsx"):
            if (d / (p.stem + ext)).exists():
                return d / (p.stem + ext)
    return None


def plan(L, blocks, footnotes, inserting=False, charts=None):
    charts = charts or {}
    out, report = [], []
    # a template whose figure boxes carry their own title/question band (the box's text is not a unit line): the plain
    # paragraph written right above a figure in the manuscript is that figure's caption and goes into the band
    if any(f["kind"] == "figure" and f["sample"].strip() and not RE_UNIT_LIKE.match(f["sample"]) for f in L["formats"]):
        merged = []
        for b in blocks:
            if b["k"] == "figure" and merged and merged[-1]["k"] == "body" and b["line"] - merged[-1]["line"] <= 2:
                b = dict(b, caption=merged.pop()["text"])
                report.append(f"| {b['line']} | caption | — | the line above the figure goes into the figure box's title band |")
            merged.append(b)
        blocks = merged
    prev = "start"
    prev_data = "start"
    run_ctx = None
    pending_unit = None
    for n, b in enumerate(blocks):
        k = b["k"]
        if k == "title":
            report.append(f"| {b['line']} | title | — | skipped: chapter title (it belongs to the divider and contents; use --retitle) |")
            continue
        if k == "unit":
            nxt = next((x["k"] for x in blocks[n + 1:] if x["k"] != "unit"), None)
            last = out[-1] if out else None
            if nxt not in ("figure", "table", "caption_figure", "caption_table") and last is not None \
                    and last["type"] in ("picture", "table") and not last.get("unit"):
                last["unit"] = b["text"]                 # a unit line right under a figure/table belongs to it
                continue
            if pending_unit:
                report.append(f"| {b['line']} | unit | — | **unit line replaced by the next one before any figure/table**: {pending_unit} |")
            pending_unit = b["text"]
            continue
        fm, used = None, k
        ctx = prev_data if prev == "note" and k != "note" else prev
        if k == "bullet":
            if prev == "bullet":
                ctx = run_ctx
            else:
                run_ctx = ctx
        if k == "table":
            fm = choose(L, "table", None, ctx, {"numeric": numeric_share(b["rows"]), "cols": len(b["rows"][0])})
        elif k == "figure":
            fm = choose(L, "figure", None, ctx)
        elif k in ("heading", "bullet"):
            fm = choose(L, k, b.get("lvl"), ctx)
            if fm is None and k == "heading":
                for alt, lv in FALLBACK["subtitle"]:
                    fm = choose(L, alt, lv, ctx)
                    if fm:
                        used = alt
                        break
        else:
            for alt, lv in FALLBACK.get(k, [(k, None)]):
                fm = choose(L, alt, lv, ctx)
                if fm:
                    used = alt
                    break
        if fm is None:
            fm = choose(L, "body", None, ctx) or choose(L, "bullet", 1, ctx)
            used = "body"
            if fm is None:
                report.append(f"| {b['line']} | {k} | — | **not placed: the template has no format for it and no body text** |")
                continue
        # spacing the template puts between the previous kind and this one
        gap = L["spacing"].get(f"{prev}>{fm['kind']}")
        if gap is None:
            gap = L["spacing_before"].get(fm["kind"], [])
        if not out and inserting:                            # the template's own paragraphs already stand before the insertion point
            gap = []
        for g in gap:
            out.append({"type": "spacer", "like": g})
        blk = {"type": {"section": "heading", "heading": "heading", "bullet": "bullet", "table": "table", "figure": "picture"}.get(fm["kind"], "paragraph"),
               "like": fm["like"], "format": fm["id"]}
        if fm["kind"] == "section":
            blk["new_section"] = True
        if fm["kind"] in ("section", "heading", "caption_figure", "caption_table", "label") or k in ("subtitle", "label"):
            blk["keep_with_next"] = True
        if fm["kind"] == "note":
            blk["note"] = True
        if fm["page_break"]:
            blk["starts_page"] = True                     # the template format itself begins a new page
        if k == "table":
            blk["rows"] = b["rows"]
            if pending_unit:
                blk["unit"], pending_unit = pending_unit, None
        elif k == "figure":
            blk["src"] = b["src"]
            if b.get("caption"):
                blk["caption"] = b["caption"]
            data = find_data(b["src"], charts.get("data_dir")) if charts.get("mode") != "keep" else None
            if data is not None:
                png = Path(charts["out_dir"]) / (Path(b["src"]).stem + ".chart.png")
                png.parent.mkdir(parents=True, exist_ok=True)
                rows = DC.read_table(data)
                size = fm.get("pic_size") if charts["style"].get("text_pt") else None
                kind = DC.draw(rows, str(png), charts["style"],      # drawn at the size it takes on the page
                               **({"width_in": size[0] / 7200, "max_h_in": size[1] / 7200 or None} if size else {}))
                blk["src"], blk["data"] = str(png), str(Path(data).resolve())
                how = "redrawn"
                if charts.get("mode") == "native":
                    specs = DC.native_specs(rows, charts["style"])
                    blk["chart"], how, kind = specs[0][1], "native Hangul chart (editable)", specs[0][2]
                    if len(specs) > 1:                        # panels: one chart each, under its own sub-title
                        blk["panels"] = [(t, sp) for t, sp, _ in specs]
                        how += f", {len(specs)} panels"
                report.append(f"| {b['line']} | chart data | — | {how} from `{Path(data).name}` ({kind}) in the template's chart look |")
            if pending_unit:
                blk["unit"], pending_unit = pending_unit, None
        else:
            pre = fm.get("prefix") or ""
            blk["text"] = b["text"] if not pre or b["text"].startswith(pre.strip()) else pre + b["text"]
        if blk.get("panels"):
            sub = None
            for alt, lv in FALLBACK["subtitle"]:
                sub = choose(L, alt, lv, "figure")
                if sub:
                    break
            for k, (ptitle, sp) in enumerate(blk.pop("panels")):
                if sub is not None:
                    out.append({"type": "paragraph", "like": sub["like"], "text": f"{'가나다라마바사'[k]}) {ptitle}", "keep_with_next": True})
                one = dict(blk, chart=sp)
                if k:
                    one.pop("unit", None)
                out.append(one)
        else:
            out.append(blk)
        report.append(f"| {b['line']} | {k}{'' if b.get('lvl') is None else ' ' + str(b['lvl'])} | {fm['id']} {fm['kind']}"
                      f"{'' if fm['level'] is None else ' ' + str(fm['level'])} (paragraph {fm['like']}, “{fm['sample'][:18]}”) |"
                      f"{' fallback' if used != k else ''} |")
        prev = fm["kind"]
        if prev != "note":
            prev_data = prev
    if pending_unit:
        report.append(f"| — | unit | — | **unit line left over (no figure/table after it)**: {pending_unit} |")
    return out, report


# ================================================================ 4. put it into the template's block list
def inner_texts(top):
    """Texts of the paragraphs in a top-level block, boxes included, page headers/footers it defines excluded."""
    P = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
    skip = {x for c in top.iter(P + "header", P + "footer") for x in c.iter(P + "p")}   # (holds the elements: lxml proxies stay the same)
    return {"".join("".join(t.itertext()) for t in x.iter(P + "t")).strip() for x in top.iter(P + "p") if x not in skip}


def anchor(blocks, where, text, tops):
    """Index in the block list where new content goes for --before/--after TEXT (None when nothing matches).
    TEXT may end in "@N" to take the N-th block that starts with it; a TEXT that several blocks start with and no "@N"
    stops with the list of them (a summary chapter and an analysis chapter often share their section titles)."""
    m = re.fullmatch(r"(.*?)@(\d+)", text)
    text, nth = (m.group(1), int(m.group(2))) if m else (text, None)
    norm = lambda x: re.sub(r"\s+", "", x or "")
    hits = [k for k, b in enumerate(blocks)                # its own text, or inside a kept divider or box
            if norm(b.get("text")).startswith(norm(text)) or (b.get("source") is not None and not b.get("text")
               and any(norm(t).startswith(norm(text)) for t in inner_texts(tops[b["source"]]) if t))]
    if not hits:
        return None
    if nth is None and len(hits) > 1:
        near = lambda k: next((x.get("text") for x in reversed(blocks[:k]) if x.get("type") == "heading" or x.get("new_section")), "")
        raise SystemExit(f"--{where} {text!r}: {len(hits)} template blocks start with it; add @1..@{len(hits)} to pick one "
                         + "; ".join(f"@{n + 1}: after {(near(k) or 'the start')[:30]!r}" for n, k in enumerate(hits)))
    k = hits[(nth or 1) - 1] if (nth or 1) <= len(hits) else None
    if k is None:
        raise SystemExit(f"--{where} {text!r}@{nth}: only {len(hits)} blocks start with it")
    return k if where == "before" else k + 1


def insert(ex, new, where, text, retitles, tops):
    """New blocks into the template's block list; --retitle texts rewritten wherever they stand (also inside boxes)."""
    blocks = ex["blocks"]
    pos = None
    if where != "replace":
        pos = anchor(blocks, where, text, tops)
        if pos is None:
            raise SystemExit(f"--{where} {text!r}: no template block starts with that text")
    for old, neu in retitles:
        hit = [k for k, b in enumerate(blocks) if b.get("source") is not None and old in inner_texts(tops[b["source"]])]
        for k in hit:
            src = blocks[k]
            blocks[k] = {"type": src["type"] if src["type"] not in ("keep", "spacer") else "paragraph", "like": src["source"], "text": neu, "old": old,
                         "source_paragraph": src["source"]}
        ex.setdefault("retitle_slots", []).append({"old": old, "text": neu})     # the same text in the kept front (contents)
    if where == "replace":
        return new
    return blocks[:pos] + new + blocks[pos:]


def chapter_contents(L, blocks, tops):
    """The contents list of the chapter that received new content: {"list": k, "titles": [...]} (k-th list = k-th
    chapter between dividers), or None when the template's lists and chapters do not line up one to one."""
    sections = {i for f in L["formats"] if f["kind"] == "section" for i in f["paragraphs"]}
    regions = L["regions"]
    region_of = lambda i: next((k for k, (a, b) in enumerate(regions) if a <= i <= b), None)
    lists = LB.toc_lists(tops, L["keep_first"])
    if not lists or len(lists) != len(regions):
        return None
    target, titles, cur = None, defaultdict(list), None
    for b in blocks:
        src = b.get("source", b.get("source_paragraph"))
        if src is not None:
            cur = region_of(src)
            if src in sections:
                titles[cur].append(b.get("text") if "like" in b else (b.get("text") or "").strip())
        elif b.get("new_section"):
            target = cur if cur is not None else 0
            titles[target].append(b["text"])
        elif "like" in b and target is None:
            target = cur
    if target is None:
        return None
    old = [LB.toc_entry_title(p) for p in lists[target]]
    return None if old == titles[target] else {"list": target, "titles": titles[target]}


def contents_additions(L, blocks, k, new, tops):
    """Entries for the new section and heading titles in a contents list that is not one list per chapter (one long list
    over several pages or table cells): -> (toc_insert spec or None, reason). The template's entries are matched to its
    body headings in order (a title inside a divider or a box counts); the new entries go right after the last entry
    whose heading stands before the insertion point; each new title copies an entry of the same kind and level (the
    kinds the contents list holds: a list of sections and numbered headings gets both, nothing deeper)."""
    flat = [e for lst in LB.toc_lists(tops, L["keep_first"]) for e in lst]
    if not flat:
        return None, "the template has no contents list"
    titles = [LB.toc_entry_title(e) for e in flat]
    norm = lambda x: re.sub(r"\s+", "", x or "")
    kind_of = {i: (f["kind"], f["level"]) for f in L["formats"] for i in f["paragraphs"]}
    P = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"

    def texts(b):
        out = {norm(b.get("text"))}
        if b.get("source") is not None:
            top = tops[b["source"]]
            out |= {norm(t) for t in inner_texts(top)}
            skip = {x for c in top.iter(P + "header", P + "footer") for x in c.iter(P + "t")}
            out.add(norm("".join("".join(t.itertext()) for t in top.iter(P + "t") if t not in skip)))
        return out - {""}
    where = [None] * len(flat)
    pos = 0
    for n, t in enumerate(titles):
        for j in range(pos, len(blocks)):
            if norm(t) in texts(blocks[j]):
                where[n], pos = j, j + 1
                break
    before = [n for n in range(len(flat)) if where[n] is not None and where[n] < k]
    if not before:
        return None, "no contents entry matches a heading before the insertion point"
    after = before[-1]
    protos = {}                                            # (kind, level) -> entry index, the one nearest the anchor wins
    for n in sorted(range(len(flat)), key=lambda n: abs(n - after)):
        b = blocks[where[n]] if where[n] is not None else None
        key = kind_of.get(b.get("source")) if b is not None else None
        if key and key not in protos and key[0] in ("section", "heading"):
            protos[key] = n
    fmt = {f["id"]: (f["kind"], f["level"]) for f in L["formats"]}
    entries = []
    for b in new:
        key = fmt.get(b.get("format"))
        if key in protos and b.get("text"):
            entries.append({"title": b["text"], "like": protos[key]})
    if not entries:
        return None, "the contents list holds none of the kinds of the new titles"
    return {"after": after, "entries": entries}, None


def contents_on_page(pdf, hwpx, keep_first):
    """Titles of the document's contents entries that the render does not show as "title ..... page" lines."""
    import pymupdf
    doc = AT.Doc(str(hwpx))
    tops = doc.tops_by[doc.sections[0]] if doc.sections else []
    titles = [LB.toc_entry_title(e) for lst in LB.toc_lists(tops, keep_first or len(tops)) for e in lst]
    norm = lambda x: re.sub(r"\s+", "", x or "")
    pages = [norm(pg.get_text()) for pg in pymupdf.open(str(pdf))]
    lost = []
    for t in titles:
        if not any(re.search(re.escape(norm(t)) + r"[·.…‥]{3,}\d+", pg) for pg in pages):
            lost.append(t)
    return lost


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("template")
    ap.add_argument("source")
    ap.add_argument("out_dir")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--before")
    g.add_argument("--after")
    g.add_argument("--replace-body", action="store_true")
    ap.add_argument("--retitle", action="append", default=[], help='"OLD=>NEW": rewrite a kept template text in its own format (body and front)')
    ap.add_argument("--front-retitle", action="append", default=[],
                    help='"OLD=>NEW" for the front matter only (contents box, cover), overriding --retitle there; "\n" in NEW is a line break '
                         "and the text box grows by a line")
    ap.add_argument("--compose", help="also run compose.py and write this HWPX")
    ap.add_argument("--charts", choices=["redraw", "native", "keep"], default="redraw",
                    help="redraw (default): a figure whose data is found (CSV/XLSX, see --figure-data) is drawn again in the "
                         "template's chart look as a picture; native: as an editable Hangul chart object in the same look "
                         "(data in panels stays a picture); keep: the given pictures are used as they are")
    ap.add_argument("--figure-data", help="folder with the figures' data files (same name as the picture)")
    ap.add_argument("--figures-only", action="store_true",
                    help="a document of the figures alone (caption, unit, chart, the note under it) after the template's page "
                         "setup, e.g. with --charts native as an editable chart pack next to a report that uses pictures")
    ap.add_argument("--render", action="store_true",
                    help="with --compose (Windows + Hangul): render, give lone titles at page bottoms a page break, compose again "
                         "(up to 6 rounds), then fill the contents page numbers (update-toc.py). Writes OUT.pdf next to OUT.hwpx")
    a = ap.parse_args()
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    L, ex = learn(a.template)
    (out_dir / "formats.json").write_text(json.dumps(L, ensure_ascii=False, indent=1), encoding="utf-8")
    if not a.source.lower().endswith((".md", ".markdown", ".txt")):
        raise SystemExit("only Markdown sources so far: convert a DOCX/PDF manuscript to Markdown first")
    blocks, footnotes, notes = read_markdown(a.source)
    if a.figures_only:
        keep, figs, under_fig = [], 0, False
        for n, b in enumerate(blocks):
            nxt = blocks[n + 1]["k"] if n + 1 < len(blocks) else None
            nxt2 = blocks[n + 2]["k"] if n + 2 < len(blocks) else None
            if b["k"] == "caption_figure" or b["k"] == "figure" or (b["k"] == "unit" and "figure" in (nxt, nxt2)):
                keep.append(b)
                figs += b["k"] == "figure"
                under_fig = b["k"] == "figure"
            elif b["k"] == "note" and under_fig:              # the notes right under a figure (source line), not a table's
                keep.append(dict(b, text=re.sub(r"\[\^\w+\]", "", b["text"])))
            else:
                under_fig = False
        blocks, footnotes = keep, {}
        notes.append(f"figures only: {figs} figures kept")
    where = "replace" if a.replace_body else ("before" if a.before else ("after" if a.after else "replace"))
    charts = {"mode": a.charts, "data_dir": a.figure_data, "out_dir": str(out_dir / "charts")}
    if a.charts in ("redraw", "native"):
        charts["style"] = DC.learn_style(a.template)
        L["chart_style"] = charts["style"]
        (out_dir / "formats.json").write_text(json.dumps(L, ensure_ascii=False, indent=1), encoding="utf-8")
    doc = AT.Doc(a.template)
    tops = doc.tops_by[doc.sections[L["body_section"]]]
    if where in ("before", "after") and not a.figures_only:
        k = anchor(ex["blocks"], where, a.before or a.after, tops)
        before = [b.get("source") for b in ex["blocks"][:k or 0] if b.get("source") is not None]
        if k and before:
            L["near"] = before[-1]                     # the template paragraph the new content follows
    new, report = plan(L, blocks, footnotes, inserting=where != "replace", charts=charts)
    retitles = [tuple(x.split("=>", 1)) for x in a.retitle]
    content = {k: v for k, v in ex.items() if k in ("keep_first", "slots")}
    if a.figures_only:
        content["keep_first"], content["clear_kept_objects"] = 1, True     # page setup only: no cover, contents or dividers
        content["blocks"] = new
        where = "replace"
    else:
        content["blocks"] = insert(ex, new, where, a.before or a.after, retitles, tops)
    if where != "replace" and not a.figures_only:
        toc = chapter_contents(L, content["blocks"], tops)
        if toc:
            content["toc_lists"] = [toc]
        else:
            spec, why = contents_additions(L, ex["blocks"], anchor(ex["blocks"], where, a.before or a.after, tops), new, tops)
            if spec:
                content["toc_insert"] = [spec]
                notes.append(f"contents: {len(spec['entries'])} new entries after the entry for paragraph list item {spec['after']}")
            else:
                listed = {LB.toc_entry_title(x) for lst in LB.toc_lists(tops, L["keep_first"]) for x in lst}
                missing = [b["text"] for b in new if b.get("new_section") and b.get("text") not in listed]
                if listed and missing:              # never let a new section go missing from the contents unnoticed
                    notes.append(f"contents NOT updated ({why}): these new section titles are not in it (add them by hand): "
                                 + "; ".join(missing))
    if where == "replace" and not a.figures_only and LB.toc_lists(tops, L["keep_first"]):
        spec, why = contents_additions(L, ex["blocks"], len(ex["blocks"]) + 1, new, tops)
        if spec:                                   # a new body: the contents list names the new titles only
            content["toc_replace"] = spec["entries"]
            notes.append(f"contents: rewritten with {len(spec['entries'])} entries for the new body")
        else:
            notes.append(f"contents NOT updated ({why}): the template's contents entries are still there; rewrite them by hand")
    front_texts = set().union(*[inner_texts(t) for t in tops[:L["keep_first"]]]) if L["keep_first"] else set()
    front = {o: n for o, n in retitles}
    front.update(dict(tuple(x.split("=>", 1)) for x in a.front_retitle))
    content["front_retitle"] = [{"old": o, "text": n.replace(chr(92) + "n", chr(10))} for o, n in front.items() if o in front_texts]
    content["slots"] = []
    content["footnotes"] = footnotes
    content["toc"] = False                       # contents pages are updated separately (update-toc.py)
    content["caption_lists"] = False
    content["outline_headings"] = False
    content["chapter_dividers"] = False
    (out_dir / "content.json").write_text(json.dumps(content, ensure_ascii=False, indent=1), encoding="utf-8")
    kinds = Counter(f["kind"] for f in L["formats"])
    md = ["# 양식 학습과 내용 배치", "", f"양식: `{a.template}`  내용: `{a.source}`", "",
          "## 양식에서 찾은 형식", "", "| id | 종류 | 단계 | 본보기 문단 | 쓰인 곳 | 앞에 오는 것 | 예 |", "|---|---|---|---|---|---|---|"]
    for f in L["formats"]:
        md.append(f"| {f['id']} | {f['kind']} | {f['level'] or ''} | {f['like']} | {f['paragraphs'][:6]} | {f['after']} | {f['sample'][:24]} |")
    md += ["", f"형식 종류별 개수: {dict(kinds)}", "", "## 내용 배치", "", "| 줄 | 내용 종류 | 양식 형식 | 비고 |", "|---|---|---|---|"] + report
    if notes:
        md += ["", "## 옮기지 않은 것", ""] + [f"- {x}" for x in notes]
    (out_dir / "plan.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    summary = {"formats": len(L["formats"]), "content_blocks": len(blocks), "new_blocks": len(new), "footnotes": len(footnotes),
               "not_placed": sum("not placed" in r for r in report), "fallbacks": sum(" fallback" in r for r in report), "plan": str(out_dir / "plan.md")}
    attention = [x for x in notes if "NOT" in x] + [r.strip("| ") for r in report if "**" in r]
    if attention:
        summary["attention"] = attention          # things the user must hear about (also in plan.md)
    if a.compose:
        def compose(target):
            r = subprocess.run([sys.executable, "-X", "utf8", str(HERE / "compose.py"), a.template, str(out_dir / "content.json"), str(target)],
                               capture_output=True, text=True, encoding="utf-8")
            summary["compose_exit"] = r.returncode
            try:
                summary["compose"] = json.loads(r.stdout)
            except Exception:
                summary["compose"] = (r.stdout + r.stderr)[-2000:]
            return r.returncode == 0

        def run(script, *args):
            return subprocess.run([sys.executable, "-X", "utf8", str(HERE / script), *map(str, args)], capture_output=True, text=True, encoding="utf-8")

        final = Path(a.compose).resolve()
        ok = compose(final)
        if ok and a.render:
            work = final.with_name(final.stem + ".draft.hwpx")
            pdf = final.with_suffix(".pdf")
            rounds = []
            for rnd in range(1, 7):
                compose(work)
                r = run("hancom_finalize.py", "render", work, pdf, out_dir / "render.json")
                if r.returncode:
                    summary["render"] = "failed: see " + str(out_dir / "render.json")
                    break
                fx = json.loads(run("fix-pages.py", out_dir / "content.json", pdf, "--write").stdout)
                rounds.append(len(fx["orphans"]))
                if not fx["orphans"]:
                    break
            summary["page_fix_rounds"] = rounds
            if "render" not in summary:
                r = run("update-toc.py", work, final, "--pdf", pdf, "--first-page", "1")
                try:
                    rep = json.loads(r.stdout)["entries"]
                    summary["toc"] = {"updated": sum(e["new"] is not None for e in rep),
                                      "left_as_in_template": [e["title"] for e in rep if e["new"] is None]}
                except Exception:
                    summary["toc"] = "update-toc failed: " + (r.stdout + r.stderr)[-300:]
                    final.write_bytes(work.read_bytes())
                rr = run("hancom_finalize.py", "render", final, pdf, out_dir / "render.json")
                summary["render"] = str(pdf) if rr.returncode == 0 else "final render failed"
                if rr.returncode == 0:
                    lost = contents_on_page(pdf, final, L["keep_first"])
                    if lost:                           # a contents box that ran past its page clips the entries at its foot
                        summary.setdefault("attention", []).append(
                            "contents entries not visible on the contents pages (the contents box may run past its page: "
                            "shorten titles, or list fewer levels): " + "; ".join(lost))
                work.unlink(missing_ok=True)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 1 if summary.get("compose_exit") else 0


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    sys.exit(main())
