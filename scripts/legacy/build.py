#!/usr/bin/env python3
"""Template + content -> HWPX in the template's format.

    build.py TEMPLATE.hwpx ROLES.json CONTENT.json OUTPUT.hwpx
             [--report-title TEXT] [--charts-dir DIR] [--font TTF]
             [--chart-orientation template|source] [--report build_report.json]

             [--layout source|template] [--first-page-number N] [--chart-height FIG=PX ...]
             [--chart-mode image|native]

Layout follows the SOURCE (page breaks at page_break_hint, chart type/orientation, TOC,
page numbering); looks follow the TEMPLATE (cloned exemplars, no new char/para styles).
Exceptions, always cloned from an exemplar's own charPr/paraPr and declared in the trace: caption variants, and
cover text that would run into the drawing of its background picture (line spacing, then font size: cover_fit).
Generic parts : package I/O, exemplar cloning, text replacement, table builder
                (any rows/cols/merges, find-or-create borderFill), chart renderer,
                picture swap, manifest sync, id renumbering, page-fit estimate.
The template's construction (which section is the body, cover/band kind, where the running
title lives, chart block layout, caption mode) is declared in roles.json "structure".
build_report.json carries a "trace" (every emitted block -> paragraph index, table/picture id,
typed text, and the package changes the build intends) that selfcheck.py verifies against.
Template-specific values live in PROFILE. Exemplar indexes, chart width/palette, table width
and page geometry are read from roles.json / the template; everything else in PROFILE can be
overridden per template with a "build_profile" object in roles.json (see load_profile and
references/build-rules.md). The literals below are the profile of the template the builder
was developed on and are only the fallback.
The template file is never modified; everything is written to OUTPUT.
"""
from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
import sys
import zipfile
from pathlib import Path

from lxml import etree as ET

NS = {
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph",
    "hs": "http://www.hancom.co.kr/hwpml/2011/section",
    "hc": "http://www.hancom.co.kr/hwpml/2011/core",
    "hh": "http://www.hancom.co.kr/hwpml/2011/head",
    "opf": "http://www.idpf.org/2007/opf/",
}
HP, HC, HH, OPF = ("{%s}" % NS[k] for k in ("hp", "hc", "hh", "opf"))
XML_DECL = b'<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'

# --------------------------------------------------------------------------
# Template profile (explicit, template-specific). Indexes into top-level hp:p.
# --------------------------------------------------------------------------
PROFILE = {
    # role -> (roles.json key, fallback top-level paragraph index)
    "exemplars": {
        "cover": ("chapter_title_page", 89),
        "band": ("group_heading_I_II", 90),          # also carries header/footer ctrls
        "h1": ("heading_level1", 91),
        "h2": ("heading_level2", 133),
        "bullet": ("bullet_body", 92),
        "spacer": ("spacer_paragraph", 95),
        "chart": ("chart_host_paragraph", 96),
        "caption": ("table_caption", 97),
        "table_spacer": (None, 98),
        "table": (None, 99),                          # roles.json tables[0]
    },
    "bullet_prefix": "○ ",
    "h2_number": "{n}) ",                             # template convention "1)"
    "caption_fmt": "[{kind} {num}] {title}",          # template bracket form
    "cover_number_fmt": "제 {n}장. ",                 # as typed in the template cover
    "band_number_cell_width": 5700,                   # widened from 3982 to hold "제3장"
    "old_footer_title": None,                         # None: read from the template footer; set per template in roles.json build_profile
    # data table: (row, col) of prototype cells inside the exemplar table
    "table_protos": {
        "header_label": (0, 0), "header_stub": (0, 1), "header_value": (0, 2),
        "total_label": (1, 0), "total_stub": (1, 1), "total_value": (1, 2),
        "group_label": (2, 0),
        "body_label": (3, 0), "body_stub": (3, 1), "body_value": (3, 2),
    },
    "total_labels": {"합계", "전체", "계", "소계"},
    "toc_exemplar": ("toc", 17),                      # static TOC table; section rows "   1. …"
    "fit_safety": 4500,                               # HWPUNIT kept free per page (estimate error margin)
    "fit_safety_auto": 2000,                          # same, when structure.metrics == "auto" (geometry-based estimate)
    "chart_min_px": 200,
    "chart_min_ratio": 0.6,                           # page fit shrinks a chart to this share of its natural height first,
    "chart_hard_min_ratio": 0.45,                     # then drops the spacer before the chart, then goes down to this (warned)
    "wrap_slack": 0.06,                               # metrics auto: lines are wrapped 6% early (unknown font widths)
    "caption_keep_with_next": True,                   # caption paragraphs get a keepWithNext paraPr (never orphaned)
    # a caption estimated at 98.5-108% of the line gets tighter letter spacing so it stays on one line
    "caption_condense": {"lo": 0.985, "hi": 1.08, "target": 0.95},
    "page_body_height": 68887,                        # 84190 - 4251 - 4250 - 3401 - 3401
    "text_width": 48192,
    # chart look sampled from BinData/image3.PNG and image7.PNG
    "h1_fmt": "{number} {text}",                      # level-1 heading text
    "table_unit_fmt": "단위: {unit}",                 # table's inner unit caption
    # How the template is put together. roles.json "structure" overrides any of this; a roles.json
    # WITHOUT a "structure" object is treated as the original (case 3) template.
    "structure": {
        "body_section": 0,                            # index (spine order) of the section whose exemplars are used
        "other_sections": "drop",                     # drop | keep  (multi-section templates)
        # cover: kind table | native_shapes | none. slots = the cover exemplar's text paragraphs in document order
        "cover": {"kind": "table", "slots": [{"value": "number"}, {"value": "title"}], "toc": {"kind": "cell"}},
        # band: kind table2 (number cell + title cell) | paragraph | none
        "band": {"kind": "table2", "number_fmt": "제{num}장", "title_fmt": " {title}"},
        # running title/page number live in header/footer ctrls (ctrl), in master pages (masterpage) or nowhere
        "running_title": {"where": "ctrl", "old_title": None, "tab_fmt": "제{num}장. {title}"},
        # chart block = a table; caption: row (inside the table) | above | below (own paragraph, role figure_caption)
        "chart_block": {"caption": "row", "caption_row": 0, "picture_row": 1, "note_row": 2,
                        "note_fmt": "(단위: {unit})", "note_base_fmt": "(단위: {unit}, base = {base})"},
        # caption text: literal (caption_fmt) | source (verbatim) | auto_number (template numbering, start = source number)
        "captions": {"table": {"mode": "literal"}, "figure": {"mode": "literal"}},
        "metrics": "profile",                         # profile (literals tuned on case 3) | auto (measured from paraPr/charPr)
    },
    "table_width": 46480,                             # data table width (roles tables[0].tbl_attrs.width)
    # selfcheck.py: template strings that may legitimately remain / must not remain in the output
    "selfcheck": {
        # template-specific: list them in roles.json build_profile.selfcheck for each template
        "intentional_leftovers": [],
        "old_keywords": [],
        "old_preview_keywords": [],
    },
    "chart": {
        "px_width": 1512, "dpi": 250, "hwp_width": 43560,
        "palette": ["#284E9E", "#5F86C9", "#9DB6E0", "#2C7F7D", "#C4C8CD"],
        "palette_2series": ["#284E9E", "#8A9199"],
        "text": "#333333", "axis": "#BFC4CA", "font_pt": 9.0,
        "decimals": {"%": 1, "점": 2},
    },
}

FONT_CANDIDATES = [                                   # first existing file wins; --font overrides
    "C:/Windows/Fonts/malgun.ttf",
    "C:/Windows/Fonts/NanumGothic.ttf",
    "~/Library/Fonts/Pretendard-Regular.otf",
    "~/Library/Fonts/NanumGothic.ttf",
    "/Library/Fonts/NanumGothic.ttf",
    "/System/Library/Fonts/Supplemental/AppleGothic.ttf",
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
]


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_profile(roles: dict, sec=None) -> dict:
    """PROFILE defaults <- values derived from roles.json and the template <- roles["build_profile"].

    Derived: chart px/HWPUNIT width and palette (roles charts[0], meta.chart_palette), data-table
    width (roles tables[0]), text width and page body height (template secPr, when sec is given).
    Anything in roles["build_profile"] wins, so another template is described in roles.json,
    not by editing this file.
    """
    prof = copy.deepcopy(PROFILE)
    derived = {}
    try:
        c0 = roles["charts"][0]
        prof["chart"]["hwp_width"] = int(c0["hwp_size"][0]); derived["chart.hwp_width"] = "roles.charts[0]"
        prof["chart"]["px_width"] = int(c0["px"][0]); derived["chart.px_width"] = "roles.charts[0]"
    except Exception:
        pass
    pal = [c for c in (roles.get("meta", {}).get("chart_palette") or []) if re.fullmatch(r"#[0-9A-Fa-f]{6}", str(c))]
    if pal:
        prof["chart"]["palette"] = pal; derived["chart.palette"] = "roles.meta.chart_palette"
    try:
        prof["table_width"] = int(roles["tables"][0]["tbl_attrs"]["width"]); derived["table_width"] = "roles.tables[0]"
    except Exception:
        pass
    if sec is not None:
        pg = sec.find(".//hp:secPr/hp:pagePr", NS)
        mg = pg.find("hp:margin", NS) if pg is not None else None
        if mg is not None:
            g = lambda e, k: int(e.get(k) or 0)
            prof["text_width"] = g(pg, "width") - g(mg, "left") - g(mg, "right") - g(mg, "gutter")
            prof["page_body_height"] = g(pg, "height") - g(mg, "top") - g(mg, "bottom") - g(mg, "header") - g(mg, "footer")
            derived["text_width"] = derived["page_body_height"] = "template secPr"
    over = roles.get("build_profile") or {}
    prof = _merge(prof, over)
    prof["_legacy"] = "structure" not in roles         # no structure object -> the original template's layout
    prof["structure"] = _merge(prof["structure"], roles.get("structure") or {})
    prof["total_labels"] = set(prof["total_labels"])
    prof["_derived"] = derived
    prof["_overridden"] = sorted(over)
    return prof



# --------------------------------------------------------------------------
# small XML helpers
# --------------------------------------------------------------------------
def parse(data: bytes):
    return ET.fromstring(data)


def serialize(root) -> bytes:
    return XML_DECL + ET.tostring(root, encoding="UTF-8", xml_declaration=False)


def strip_layout(el):
    """Remove cached line layout so Hancom re-flows the paragraph."""
    for ls in list(el.iter(HP + "linesegarray")):
        ls.getparent().remove(ls)


def para_text(p) -> str:
    return "".join("".join(t.itertext()) for t in p.findall("hp:run/hp:t", NS))


def set_text(p, text: str):
    """Replace a paragraph's text, keeping run structure/charPr.

    The whole text goes into the first run that can carry text; other text
    nodes are emptied (runs and their charPr stay, objects/ctrls untouched).
    """
    runs = p.findall("hp:run", NS)
    target = None
    for r in runs:
        if r.find("hp:t", NS) is not None or len(r) == 0:
            target = r
            break
    if target is None:
        target = runs[0]
    first = True
    for r in runs:
        for t in r.findall("hp:t", NS):
            if r is target and first:
                for ch in list(t):
                    t.remove(ch)
                t.text = text
                first = False
            else:
                r.remove(t)
    if first:  # target run had no hp:t
        t = ET.SubElement(target, HP + "t")
        t.text = text
    strip_layout(p)


def cell_paras(tc):
    return tc.find("hp:subList", NS).findall("hp:p", NS)


def table_cell(tbl, row, col):
    for tc in tbl.findall("hp:tr/hp:tc", NS):
        a = tc.find("hp:cellAddr", NS)
        if int(a.get("rowAddr")) == row and int(a.get("colAddr")) == col:
            return tc
    raise KeyError((row, col))


# --------------------------------------------------------------------------
# text metrics (rough, conservative) in HWPUNIT
# --------------------------------------------------------------------------
def char_em(ch: str) -> float:
    o = ord(ch)
    if ch == " ":
        return 0.40
    if o >= 0x1100 and not (0x2018 <= o <= 0x201F):
        return 1.0                                   # Hangul / CJK / full-width symbols
    if ch.isdigit():
        return 0.56
    if ch.isupper():
        return 0.70
    if ch.islower():
        return 0.55
    if ch in "%&@":
        return 0.95
    return 0.40                                      # punctuation, quotes, brackets


def text_w(s: str, pt100: int = 900, spacing: float = 0.0) -> float:
    return sum(char_em(c) for c in s) * pt100 * (1 + spacing / 100.0)


def wrap_lines(s: str, width: float, pt100: int = 900, spacing: float = 0.0, hang: float = 0.0) -> int:
    """Greedy word wrap; returns line count (words longer than a line are split)."""
    if not s:
        return 1
    lines, cur, avail = 1, 0.0, width
    space = text_w(" ", pt100, spacing)
    for tok in s.split(" "):
        w = text_w(tok, pt100, spacing)
        need = w if cur == 0 else cur + space + w
        if need <= avail:
            cur = need
            continue
        if cur > 0:
            lines += 1
            avail = width - hang
            cur = 0.0
        while w > avail:                              # break inside an over-long word
            lines += 1
            w -= avail
            avail = width - hang
        cur = w
    return lines


NUMERIC_RE = re.compile(r"^[\s()\d.,%점명+\-]*\d[\s()\d.,%점명+\-]*$")


def is_numeric(s: str) -> bool:
    return bool(NUMERIC_RE.match(s or ""))


# --------------------------------------------------------------------------
# header.xml: find-or-create borderFill
# --------------------------------------------------------------------------
class BorderFills:
    SIDES = ("leftBorder", "rightBorder", "topBorder", "bottomBorder")

    def __init__(self, header_root):
        self.container = header_root.find(".//hh:borderFills", NS)
        self.by_id = {b.get("id"): b for b in self.container.findall("hh:borderFill", NS)}
        self.cache = {}
        self.created = []
        self.donors = {}                              # border type -> attrib dict

    @staticmethod
    def _canon(bf) -> bytes:
        c = copy.deepcopy(bf)
        c.attrib.pop("id", None)
        return ET.tostring(c, method="c14n")

    def learn_donors(self, ids):
        for i in ids:
            for side in self.SIDES:
                e = self.by_id[i].find("hh:" + side, NS)
                if e is not None:
                    self.donors.setdefault(e.get("type"), dict(e.attrib))

    def intern(self, want, note) -> str:
        """Return the id of an existing identical borderFill, else append `want`."""
        canon = self._canon(want)
        for i, b in self.by_id.items():
            if self._canon(b) == canon:
                return i
        new_id = str(max(int(i) for i in self.by_id) + 1)
        want.set("id", new_id)
        self.container.append(want)
        self.by_id[new_id] = want
        self.container.set("itemCnt", str(len(self.container.findall("hh:borderFill", NS))))
        self.created.append(dict(id=new_id, **note))
        return new_id

    def get(self, base_id: str, left: str, right: str, top: str, bottom: str) -> str:
        key = (base_id, left, right, top, bottom)
        if key in self.cache:
            return self.cache[key]
        want = copy.deepcopy(self.by_id[base_id])
        for side, typ in zip(self.SIDES, (left, right, top, bottom)):
            e = want.find("hh:" + side, NS)
            if e.get("type") != typ:
                if typ not in self.donors:
                    raise SystemExit("no borderFill anywhere in header.xml has a %s border line to copy; the template "
                                     "cannot express this table grid. Available line types: %s" % (typ, sorted(self.donors)))
                e.attrib.clear()
                e.attrib.update(self.donors[typ])
        canon = self._canon(want)
        for i, b in self.by_id.items():
            if self._canon(b) == canon:
                self.cache[key] = i
                return i
        new_id = str(max(int(i) for i in self.by_id) + 1)
        want.set("id", new_id)
        self.container.append(want)
        self.by_id[new_id] = want
        self.container.set("itemCnt", str(len(self.container.findall("hh:borderFill", NS))))
        self.created.append({"id": new_id, "base": base_id, "L": left, "R": right, "T": top, "B": bottom})
        self.cache[key] = new_id
        return new_id


def char_variant(header_root, base_id: str, spacing: int, created: list) -> str:
    """Find-or-create a charPr equal to `base_id` except for letter spacing (%)."""
    cont = header_root.find(".//hh:charProperties", NS)
    items = cont.findall("hh:charPr", NS)
    base = next(c for c in items if c.get("id") == base_id)
    want = copy.deepcopy(base)
    sp = want.find("hh:spacing", NS)
    for k in sp.attrib:
        sp.set(k, str(spacing))

    def canon(e):
        c = copy.deepcopy(e); c.attrib.pop("id", None)
        return ET.tostring(c, method="c14n")
    for c in items:
        if canon(c) == canon(want):
            return c.get("id")
    new_id = str(max(int(c.get("id")) for c in items) + 1)
    want.set("id", new_id)
    cont.append(want)
    cont.set("itemCnt", str(len(cont.findall("hh:charPr", NS))))
    created.append(dict(id=new_id, base=base_id, spacing=spacing))
    return new_id


def para_variant_keep(header_root, base_id: str, created: list) -> str:
    """Find-or-create a paraPr equal to `base_id` except breakSetting keepWithNext="1"."""
    cont = header_root.find(".//hh:paraProperties", NS)
    items = cont.findall("hh:paraPr", NS)
    base = next((c for c in items if c.get("id") == base_id), None)
    bs = next(iter(base.iter(HH + "breakSetting")), None) if base is not None else None
    if bs is None or bs.get("keepWithNext") == "1":
        return base_id
    want = copy.deepcopy(base)
    next(iter(want.iter(HH + "breakSetting"))).set("keepWithNext", "1")

    def canon(e):
        c = copy.deepcopy(e); c.attrib.pop("id", None)
        return ET.tostring(c, method="c14n")
    for c in items:
        if canon(c) == canon(want):
            return c.get("id")
    new_id = str(max(int(c.get("id")) for c in items) + 1)
    want.set("id", new_id)
    cont.append(want)
    cont.set("itemCnt", str(len(cont.findall("hh:paraPr", NS))))
    created.append(dict(id=new_id, base=base_id, keepWithNext=1))
    info = para_pr_info(header_root)[0]               # keep the measuring cache in step
    if base_id in info:
        info[new_id] = info[base_id]
    return new_id


def add_cover_toc(cover, title_p, toc_blocks, toc_exemplar_p, bfs: "BorderFills"):
    """Put TOC lines on the chapter cover, in the cell row right under the title.

    That row's first cell is widened to the full table width (its neighbours in
    the row are merged away or pushed down one row) so the lines do not wrap.
    """
    tbl = cover.find("hp:run/hp:tbl", NS)
    nc = int(tbl.get("colCnt"))
    tw_ = tbl.find("hp:sz", NS).get("width")
    title_tc = title_p.getparent().getparent()
    ta, ts = title_tc.find("hp:cellAddr", NS), title_tc.find("hp:cellSpan", NS)
    row = int(ta.get("rowAddr")) + int(ts.get("rowSpan"))
    trs = tbl.findall("hp:tr", NS)
    in_row = [tc for tc in trs[row].findall("hp:tc", NS)]
    host = next(tc for tc in in_row if tc.find("hp:cellAddr", NS).get("colAddr") == "0")
    if host.find("hp:cellSpan", NS).get("rowSpan") != "1":
        raise SystemExit("cover: cell under the title spans rows; cannot host the TOC")
    row_h = int(host.find("hp:cellSz", NS).get("height"))
    right_bf = None
    for tc in in_row:
        if tc is host:
            continue
        sp, sz, ad = tc.find("hp:cellSpan", NS), tc.find("hp:cellSz", NS), tc.find("hp:cellAddr", NS)
        right_bf = tc.get("borderFillIDRef")
        trs[row].remove(tc)
        if int(sp.get("rowSpan")) > 1:                # push the remainder down one row
            sp.set("rowSpan", str(int(sp.get("rowSpan")) - 1))
            sz.set("height", str(int(sz.get("height")) - row_h))
            ad.set("rowAddr", str(row + 1))
            nxt = trs[row + 1]
            pos = sum(1 for o in nxt.findall("hp:tc", NS) if int(o.find("hp:cellAddr", NS).get("colAddr")) < int(ad.get("colAddr")))
            nxt.insert(pos, tc)
    host.find("hp:cellSpan", NS).set("colSpan", str(nc))
    host.find("hp:cellSz", NS).set("width", tw_)
    if right_bf is not None:                          # keep the frame's right edge
        want = copy.deepcopy(bfs.by_id[host.get("borderFillIDRef")])
        src = bfs.by_id[right_bf].find("hh:rightBorder", NS)
        dst = want.find("hh:rightBorder", NS)
        dst.attrib.clear(); dst.attrib.update(src.attrib)
        host.set("borderFillIDRef", bfs.intern(want, dict(base=host.get("borderFillIDRef"), purpose="cover TOC cell: left+right frame")))
    sub = host.find("hp:subList", NS)
    sub.set("vertAlign", "TOP")
    strip_layout(host)
    prefix = re.match(r"^\s*", para_text(toc_exemplar_p)).group(0)
    lines = []
    for b in toc_blocks:
        p = copy.deepcopy(toc_exemplar_p)
        set_text(p, "%s%s %s" % (prefix, b.get("number", ""), b["text"]))
        sub.append(p)
        lines.append(para_text(p))
    return lines


# --------------------------------------------------------------------------
# table builder
# --------------------------------------------------------------------------
class TableBuilder:
    def __init__(self, exemplar_host_p, borderfills: BorderFills, profile, header_root):
        self.host = exemplar_host_p
        self.tbl = exemplar_host_p.find("hp:run/hp:tbl", NS)
        self.bf = borderfills
        self.profile = profile
        self.protos = {k: table_cell(self.tbl, *rc) for k, rc in profile["table_protos"].items()}
        used = {tc.get("borderFillIDRef") for tc in self.tbl.findall("hp:tr/hp:tc", NS)}
        self.bf.learn_donors(sorted(used, key=int))               # the exemplar's own line styles win
        self.bf.learn_donors(sorted(self.bf.by_id, key=int))      # then any line type found elsewhere in the header
        self.width = int(profile.get("table_width") or self.tbl.find("hp:sz", NS).get("width"))
        sz = lambda k: self.protos[k].find("hp:cellSz", NS)
        self.tpl_label_w = int(sz("body_label").get("width"))
        self.tpl_stub_w = int(sz("body_stub").get("width"))
        self.tpl_val_w = int(sz("body_value").get("width"))
        self.h_header = int(sz("header_label").get("height"))
        self.h_body = int(sz("body_label").get("height"))
        m = self.protos["body_value"].find("hp:cellMargin", NS)
        self.margin_lr = int(m.get("left")) + int(m.get("right"))
        self.margin_tb = int(m.get("top")) + int(m.get("bottom"))
        # font metrics per proto (height, spacing) from header.xml
        self.cp = {}
        for cpr in header_root.iter(HH + "charPr"):
            self.cp[cpr.get("id")] = (int(cpr.get("height")), float(cpr.find("hh:spacing", NS).get("hangul")))
        self.line_pct = 1.6

    def _metrics(self, proto_key):
        run = cell_paras(self.protos[proto_key])[0].find("hp:run", NS)
        return self.cp[run.get("charPrIDRef")]

    # ---- grid analysis --------------------------------------------------
    def analyse(self, block):
        rows = block["rows"]
        nr, nc = len(rows), max(len(r) for r in rows)
        span = {}
        covered = set()
        for m in block.get("merges", []):
            span[(m["r"], m["c"])] = (m["rowspan"], m["colspan"])
            for dr in range(m["rowspan"]):
                for dc in range(m["colspan"]):
                    if (dr, dc) != (0, 0):
                        covered.add((m["r"] + dr, m["c"] + dc))
        header_rows = set(range(block.get("header_rows", 1))) | set(block.get("repeated_header_rows", []))
        body_rows = [r for r in range(nr) if r not in header_rows]
        # column kinds: col 0 = label; later columns whose body cells are mostly text = stub
        kinds = ["label"]
        for c in range(1, nc):
            vals = [rows[r][c] for r in body_rows if (r, c) not in covered and c < len(rows[r]) and rows[r][c] != ""]
            text = sum(1 for v in vals if not is_numeric(v))
            kinds.append("stub" if vals and text > len(vals) / 2 and all(k != "value" for k in kinds[1:]) else "value")
        # groups: a body row starts a group when a row-spanning label cell starts there
        group_start = {r for (r, c), (rs, cs) in span.items() if c == 0 and rs > 1 and r not in header_rows}
        has_groups = bool(group_start)
        row_group_label = {}
        for (r, c), (rs, cs) in span.items():
            if c == 0 and r not in header_rows:
                for dr in range(rs):
                    row_group_label[r + dr] = rows[r][0]
        return dict(rows=rows, nr=nr, nc=nc, span=span, covered=covered, header_rows=header_rows,
                    kinds=kinds, group_start=group_start, has_groups=has_groups,
                    row_group_label=row_group_label, lead_header=block.get("header_rows", 1))

    def cell_role(self, g, r, c):
        text = g["rows"][r][c] if c < len(g["rows"][r]) else ""
        kind = g["kinds"][c]
        if r in g["header_rows"]:
            return "header_" + kind
        total = g["row_group_label"].get(r, g["rows"][r][0]) in self.profile["total_labels"]
        if kind == "label":
            if g["span"].get((r, c), (1, 1))[0] > 1:
                return "group_label"
            return "body_value" if is_numeric(text) else "body_label"
        return ("total_" if total else "body_") + kind

    # ---- column widths --------------------------------------------------
    def col_widths(self, g, warnings):
        W, nc, kinds = self.width, g["nc"], g["kinds"]
        slack = self.margin_lr + 150
        minw, natw = [0.0] * nc, [0.0] * nc
        for r in range(g["nr"]):
            for c in range(nc):
                if (r, c) in g["covered"] or g["span"].get((r, c), (1, 1))[1] > 1:
                    continue
                text = g["rows"][r][c] if c < len(g["rows"][r]) else ""
                if not text:
                    continue
                h, sp = self._metrics(self.cell_role(g, r, c))
                natw[c] = max(natw[c], text_w(text, h, sp) + slack)
                minw[c] = max(minw[c], max(text_w(t, h, sp) for t in text.split(" ")) + slack)
        stubs = [c for c in range(nc) if kinds[c] == "stub"]
        vals = [c for c in range(nc) if kinds[c] == "value"]
        w = [0.0] * nc
        for c in stubs:
            w[c] = max(natw[c], self.tpl_stub_w)
        stub_sum = sum(w[c] for c in stubs)
        need_sum = sum(minw[c] for c in vals)
        cap_hard = W - stub_sum - need_sum
        cap_pref = W - stub_sum - sum(max(minw[c], self.tpl_val_w) for c in vals)
        if natw[0] <= cap_pref:
            w0 = max(natw[0], min(self.tpl_label_w, cap_pref))
        elif natw[0] <= min(cap_hard, self.tpl_label_w):
            w0 = natw[0]                              # short label: keep on one line
        else:
            w0 = max(cap_pref, minw[0])               # long label wraps
        w0 = min(w0, cap_hard)
        if w0 < minw[0]:
            warnings.append("columns do not fit at template font size (label col %d < min %d)" % (w0, minw[0]))
            w0 = max(w0, 0.08 * W)
        w[0] = w0
        # value columns: equal share, but never below a column's own minimum (water-filling)
        rest = W - stub_sum - w0
        free = list(vals)
        while free:
            share = rest / len(free)
            tight = [c for c in free if minw[c] > share]
            if not tight:
                for c in free:
                    w[c] = share
                break
            for c in tight:
                w[c] = minw[c]
                rest -= minw[c]
                free.remove(c)
        wi = [int(round(x)) for x in w]
        wi[-1] += W - sum(wi)                         # exact total
        return wi

    # ---- build ----------------------------------------------------------
    def build(self, block, warnings):
        g = self.analyse(block)
        widths = self.col_widths(g, warnings)
        nr, nc, span, covered = g["nr"], g["nc"], g["span"], g["covered"]
        kinds = g["kinds"]

        def boundary(c):                              # line type between col c and c+1
            if c < 0 or c >= nc - 1:
                return "NONE"
            return "DASH" if kinds[c] == "value" and kinds[c + 1] == "value" else "SOLID"

        # row heights from estimated line counts
        row_h = [self.h_header if r in g["header_rows"] else self.h_body for r in range(nr)]
        spanned = []
        for r in range(nr):
            for c in range(nc):
                if (r, c) in covered:
                    continue
                rs, cs = span.get((r, c), (1, 1))
                text = g["rows"][r][c] if c < len(g["rows"][r]) else ""
                h, sp = self._metrics(self.cell_role(g, r, c))
                usable = sum(widths[c:c + cs]) - self.margin_lr
                n = wrap_lines(text, usable, h, sp)
                need = int((n - 1) * h * self.line_pct + h + self.margin_tb + 180)
                if rs == 1:
                    row_h[r] = max(row_h[r], need)
                else:
                    spanned.append((r, rs, need))
        for r, rs, need in spanned:
            have = sum(row_h[r:r + rs])
            if need > have:
                add = math.ceil((need - have) / rs)
                for i in range(r, r + rs):
                    row_h[i] += add

        host = copy.deepcopy(self.host)
        strip_layout(host)
        host.set("pageBreak", "0")
        tbl = host.find("hp:run/hp:tbl", NS)
        for tr in tbl.findall("hp:tr", NS):
            tbl.remove(tr)
        cap = tbl.find("hp:caption", NS)
        if cap is not None:
            if block.get("unit"):
                set_text(cap.find("hp:subList/hp:p", NS), self.profile["table_unit_fmt"].format(unit=block["unit"]))
            else:
                tbl.remove(cap)                       # source table has no unit line
        tbl.set("rowCnt", str(nr))
        tbl.set("colCnt", str(nc))
        tbl.find("hp:sz", NS).set("height", str(sum(row_h)))
        tbl.find("hp:sz", NS).set("width", str(sum(widths)))

        for r in range(nr):
            tr = ET.SubElement(tbl, HP + "tr")
            for c in range(nc):
                if (r, c) in covered:
                    continue
                rs, cs = span.get((r, c), (1, 1))
                text = g["rows"][r][c] if c < len(g["rows"][r]) else ""
                role = self.cell_role(g, r, c)
                tc = copy.deepcopy(self.protos[role])
                is_header = r in g["header_rows"]
                tc.set("header", "1" if r < g["lead_header"] else "0")
                top = "SOLID" if is_header or (g["has_groups"] and r in g["group_start"]) else "NONE"
                bottom = "SOLID" if is_header or r + rs == nr else "NONE"
                tc.set("borderFillIDRef", self.bf.get(tc.get("borderFillIDRef"),
                                                      boundary(c - 1), boundary(c + cs - 1), top, bottom))
                sub = tc.find("hp:subList", NS)
                ps = sub.findall("hp:p", NS)
                for extra in ps[1:]:
                    sub.remove(extra)
                set_text(ps[0], text)
                a = tc.find("hp:cellAddr", NS)
                a.set("colAddr", str(c)); a.set("rowAddr", str(r))
                s = tc.find("hp:cellSpan", NS)
                s.set("colSpan", str(cs)); s.set("rowSpan", str(rs))
                z = tc.find("hp:cellSz", NS)
                z.set("width", str(sum(widths[c:c + cs]))); z.set("height", str(sum(row_h[r:r + rs])))
                tr.append(tc)
        info = dict(rows=nr, cols=nc, col_kinds=kinds, col_widths=widths, row_heights=row_h,
                    height=sum(row_h), merges=len(span))
        return host, info


# --------------------------------------------------------------------------
# chart renderer (matplotlib, template look)
# --------------------------------------------------------------------------
def _installed_fonts(cache={}):
    """family name (every language in the font's name table, lower-cased, no spaces) -> file."""
    if not cache:
        from matplotlib import font_manager as fm
        for f in sorted(fm.findSystemFonts()):
            try:
                ft = fm.get_font(f)
                fams = {ft.family_name}
                for (_plat, _enc, _lang, name_id), raw in ft.get_sfnt().items():
                    if name_id in (1, 4, 16):
                        for codec in ("utf-16-be", "utf-8", "latin-1"):
                            try:
                                fams.add(raw.decode(codec)); break
                            except Exception:          # noqa: BLE001
                                continue
            except Exception:                          # noqa: BLE001
                continue
            for n in fams:
                cache.setdefault(re.sub(r"\s+", "", n).lower(), f)
    return cache


def template_faces(header_root, exemplars):
    """Hangul font faces of the given exemplar paragraphs (body text first), then every face in the header."""
    fonts = {}
    for ff in header_root.iter(HH + "fontface"):
        if ff.get("lang") == "HANGUL":
            fonts = {f.get("id"): f.get("face") for f in ff.findall("hh:font", NS)}
    chars = {c.get("id"): c for c in header_root.iter(HH + "charPr")}
    faces = []
    for p in exemplars:
        run = p.find("hp:run", NS)
        c = chars.get(run.get("charPrIDRef")) if run is not None else None
        ref = c.find("hh:fontRef", NS) if c is not None else None
        face = fonts.get(ref.get("hangul")) if ref is not None else None
        if face and face not in faces:
            faces.append(face)
    return faces


def pick_font(cli_font, prof=None, header_root=None, exemplars=(), legacy=True):
    """-> (font file, note or None). Order: --font, build_profile.chart.font_files, the template's own body
    font if it is installed (non-legacy role maps), then the generic fallbacks."""
    cands = ([cli_font] if cli_font else []) + list(((prof or {}).get("chart") or {}).get("font_files") or [])
    for f in cands:
        p = os.path.expanduser(f)
        if os.path.exists(p):
            return p, None
    note = None
    if not legacy and header_root is not None:
        faces = template_faces(header_root, exemplars)
        inst = _installed_fonts()
        for face in faces:
            hit = inst.get(re.sub(r"\s+", "", face).lower())
            if hit:
                return hit, None
        note = "template body font %s is not installed on this machine; chart text uses a fallback font" % faces
    for f in FONT_CANDIDATES:
        p = os.path.expanduser(f)
        if os.path.exists(p):
            return p, (note + " (%s)" % os.path.basename(p)) if note else None
    raise SystemExit("no usable Korean font file; pass --font")


def render_chart(block, out_png: Path, cfg, font_path: str, orientation: str, target_h: int | None = None,
                 grow: bool = False):
    """Grouped bar chart in the template look. Returns (px_w, px_h, spec).

    target_h (px): maximum image height. The layout is re-flowed (bar thickness,
    gaps, font) to fit; the image is never squashed. grow=True also enlarges a chart
    whose natural height is below target_h (bars and gaps scale up) so it lands just under it.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager as fm
    from matplotlib.patches import Rectangle

    cats = block["categories"]
    series = block["series"]
    ns, ncat = len(series), len(cats)
    pal = cfg["palette_2series"] if ns == 2 else cfg["palette"]
    colors = [pal[i % len(pal)] for i in range(ns)]
    dec = cfg["decimals"].get(block.get("unit"), 1)
    W, dpi = cfg["px_width"], cfg["dpi"]
    px_pt = dpi / 72.0
    ch0 = cfg["font_pt"] * px_pt                      # glyph box in px (one Hangul em) at template size
    vmax = max(max(s["values"]) for s in series)
    horizontal = orientation == "template" or block.get("chart_type") == "horizontal_bar"

    def tw(s, ch):                                    # px width estimate
        return sum(char_em(c) for c in s) * ch

    def greedy(label, max_px, ch):
        out, cur = [], ""
        for tok in label.split(" "):
            cand = tok if not cur else cur + " " + tok
            if tw(cand, ch) <= max_px or not cur:
                cur = cand
            else:
                out.append(cur); cur = tok
        out.append(cur)
        fixed = []
        for ln in out:                                # hard split of over-long tokens
            while tw(ln, ch) > max_px and len(ln) > 1:
                k = max(1, int(len(ln) * max_px / tw(ln, ch)))
                fixed.append(ln[:k]); ln = ln[k:]
            fixed.append(ln)
        return fixed

    def wrap(label, max_px, ch):
        lines = greedy(label, max_px, ch)
        if len(lines) > 1:                            # balance: narrowest width with the same line count
            w = tw(label, ch) / len(lines)
            while w < max_px:
                cand = greedy(label, w, ch)
                if len(cand) <= len(lines):
                    return cand
                w += ch * 0.5
        return lines

    def fmt(v):
        return ("%." + str(dec) + "f") % v

    def lum(hexcol):
        r, g, b = (int(hexcol[i:i + 2], 16) for i in (1, 3, 5))
        return 0.299 * r + 0.587 * g + 0.114 * b

    # ---- layout (iterate a squeeze factor f until it fits target_h) --------
    f, fs_used = (2.5 if grow and target_h else 1.0), 1.0
    step = 0.985 if grow and target_h else 0.94
    for _ in range(220 if grow and target_h else 40):
        legend_h = 110 if f >= 1 else 92
        if horizontal:
            bar_h = max(12.0, 40 * f)
            gap_in = max(2.0, 4 * f)
            gap_out = max(8.0, 34 * f)
            fs = 1.0 if f >= 1 else max(0.62, min(1.0, bar_h * 1.12 / ch0))
            ch = ch0 * fs
            label_px = max(min(max(tw(c, ch) for c in cats) + 40, 600 if f >= 1 else 680), 240)
            wrapped = [wrap(c, label_px - 40, ch) for c in cats]
            pitch = [max(ns * bar_h + (ns - 1) * gap_in, len(wl) * ch * 1.22) + gap_out for wl in wrapped]
            plot_h = sum(pitch) + (20 if f >= 1 else 8)
            H = int(legend_h + plot_h + (30 if f >= 1 else 14))
        else:
            slot = (W - 80) / ncat
            fs = (1.0 if ncat <= 4 else 0.85 if ncat <= 5 else 0.72) * (1.0 if f >= 1 else max(0.85, f ** 0.5))
            ch = ch0 * fs
            wrapped = [wrap(c, slot * 0.92, ch) for c in cats]
            lab_h = max(len(wl) for wl in wrapped) * ch * 1.32 + 24
            plot_h = max(130.0, 520 * f)
            top_pad = 40 if f >= 1 else 34
            H = int(legend_h + top_pad + plot_h + lab_h + (20 if f >= 1 else 10))
        fs_used = fs
        if target_h is None or H <= target_h or f < 0.12:
            break
        f *= step
    fits = target_h is None or H <= target_h

    fp = fm.FontProperties(fname=font_path, size=cfg["font_pt"])
    fpc = fm.FontProperties(fname=font_path, size=cfg["font_pt"] * fs_used)
    fig = plt.figure(figsize=(W / dpi, H / dpi), dpi=dpi)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, W); ax.set_ylim(H, 0); ax.axis("off")
    txt, axis = cfg["text"], cfg["axis"]

    # legend: centred row of square swatches (template style)
    sw, gap_sw, gap_item = 34, 14, 60
    ly0 = 26 if legend_h >= 110 else 18
    widths = [sw + gap_sw + tw(s["name"], ch0) for s in series]
    total = sum(widths) + gap_item * (ns - 1)
    x = (W - total) / 2
    for s, col, wd in zip(series, colors, widths):
        ax.add_patch(Rectangle((x, ly0), sw, sw, color=col, lw=0))
        ax.text(x + sw + gap_sw, ly0 + sw / 2, s["name"], fontproperties=fp, color=txt, va="center", ha="left")
        x += wd + gap_item

    if horizontal:
        x0, x1 = label_px + 12, W - 36
        scale = (x1 - x0 - tw(fmt(vmax), ch) - 16) / (vmax if vmax > 0 else 1)   # room for outside labels
        if all(abs(sum(s["values"][i] for s in series) - 100) < 0.5 for i in range(ncat)):
            scale = min(scale, (x1 - x0) / 100.0)
        y = legend_h + (10 if f >= 1 else 4)
        ax.plot([x0 - 1.5, x0 - 1.5], [legend_h, legend_h + plot_h], color=axis, lw=1.2, solid_capstyle="butt")
        for i, (wl, p) in enumerate(zip(wrapped, pitch)):
            block_h = ns * bar_h + (ns - 1) * gap_in
            cy = y + (p - gap_out) / 2
            for k, ln in enumerate(wl):
                ly = cy + (k - (len(wl) - 1) / 2) * ch * 1.22
                ax.text(x0 - 26, ly, ln, fontproperties=fpc, color=txt, va="center", ha="right")
            by = cy - block_h / 2
            for s, col in zip(series, colors):
                v = s["values"][i]
                L = v * scale
                ax.add_patch(Rectangle((x0, by), L, bar_h, color=col, lw=0))
                lab = fmt(v)
                if L >= tw(lab, ch) + 28:             # inside, centred (template)
                    ax.text(x0 + L / 2, by + bar_h / 2, lab, fontproperties=fpc, va="center", ha="center",
                            color="#FFFFFF" if lum(col) < 170 else txt)
                else:                                 # too short: outside
                    ax.text(x0 + L + 10, by + bar_h / 2, lab, fontproperties=fpc, va="center", ha="left", color=txt)
                by += bar_h + gap_in
            y += p
    else:
        base = legend_h + top_pad + plot_h
        bw = min(slot * 0.80 / ns, 110)
        vfs = min(1.0, (bw + 2) / tw(fmt(vmax), ch0))   # value labels never wider than a bar
        fpv = fm.FontProperties(fname=font_path, size=cfg["font_pt"] * vfs)
        scale = (plot_h - ch0 * vfs * 1.5) / (vmax if vmax > 0 else 1)
        ax.plot([40, W - 40], [base + 1.5, base + 1.5], color=axis, lw=1.2, solid_capstyle="butt")
        for i, wl in enumerate(wrapped):
            cx = 40 + slot * (i + 0.5)
            bx = cx - (ns * bw + (ns - 1) * 4) / 2
            for s, col in zip(series, colors):
                v = s["values"][i]
                Hh = v * scale
                ax.add_patch(Rectangle((bx, base - Hh), bw, Hh, color=col, lw=0))
                ax.text(bx + bw / 2, base - Hh - 8, fmt(v), fontproperties=fpv, va="bottom", ha="center", color=txt)
                bx += bw + 4
            for k, ln in enumerate(wl):
                ax.text(cx, base + 18 + k * ch * 1.32, ln, fontproperties=fpc, va="top", ha="center", color=txt)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=dpi, facecolor="white")
    plt.close(fig)
    from PIL import Image
    with Image.open(out_png) as im:
        size = im.size
    spec = dict(file=out_png.name, px=list(size), orientation="horizontal" if horizontal else "vertical",
                source_chart_type=block.get("chart_type"), colors=colors, decimals=dec,
                categories=cats, series=series, unit=block.get("unit"), font=os.path.basename(font_path),
                target_px=target_h, squeeze=round(f, 3), label_font_scale=round(fs_used, 3), fits_target=fits)
    return size[0], size[1], spec


def set_picture(pic, bin_id: str, px_w: int, px_h: int, hwp_w: int, name: str):
    hwp_h = int(round(hwp_w * px_h / px_w))
    pic.find("hc:img", NS).set("binaryItemIDRef", bin_id)
    for tag in ("orgSz", "sz"):
        e = pic.find("hp:" + tag, NS)
        e.set("width", str(hwp_w)); e.set("height", str(hwp_h))
    cur = pic.find("hp:curSz", NS)                    # 0x0 means "same as orgSz"; a real size must follow the new picture
    if cur is not None and (cur.get("width"), cur.get("height")) != ("0", "0"):
        cur.set("width", str(hwp_w)); cur.set("height", str(hwp_h))
    for mtx in pic.findall("hp:renderingInfo/*", NS):  # drop the exemplar's leftover scale/offset
        for k, v in zip(("e1", "e2", "e3", "e4", "e5", "e6"), "100010"):
            if mtx.get(k) is not None and float(mtx.get(k)) != float(v):
                mtx.set(k, v)
    rot = pic.find("hp:rotationInfo", NS)
    rot.set("centerX", str(hwp_w // 2)); rot.set("centerY", str(hwp_h // 2))
    r = pic.find("hp:imgRect", NS)
    for tag, (x, y) in zip(("pt0", "pt1", "pt2", "pt3"), ((0, 0), (hwp_w, 0), (hwp_w, hwp_h), (0, hwp_h))):
        e = r.find("hc:" + tag, NS)
        e.set("x", str(x)); e.set("y", str(y))
    clip = pic.find("hp:imgClip", NS)                 # template: 75 units per pixel
    clip.set("left", "0"); clip.set("top", "0")
    clip.set("right", str(px_w * 75)); clip.set("bottom", str(px_h * 75))
    dim = pic.find("hp:imgDim", NS)
    dim.set("dimwidth", str(px_w * 75)); dim.set("dimheight", str(px_h * 75))
    sc = pic.find("hp:shapeComment", NS)
    if sc is not None:
        sc.text = "그림입니다.\n원본 그림의 이름: %s\n원본 그림의 크기: 가로 %dpixel, 세로 %dpixel" % (name, px_w, px_h)
    return hwp_h


# --------------------------------------------------------------------------
# native chart (--chart-mode native): hp:chart anchor + Chart/chartN.xml (OOXML c:chartSpace)
#
# Ground truth: a Hancom-saved HWPX (Hangul 12, three bar/line charts). There the anchor is
#   <hp:chart id zOrder numberingType textWrap textFlow lock dropcapstyle chartIDRef="Chart/chartN.xml">
#     <hp:sz/><hp:pos/><hp:outMargin/></hp:chart>
# and the part is a c:chartSpace with strRef/numRef caches. The element order inside c:ser, c:dLbls,
# c:catAx and c:valAx below is the order Hancom itself writes (it differs from the ECMA-376 schema
# order in places, e.g. c:delete first in c:dLbls, c:crossAx right after c:axPos).
# Hancom wraps its own anchor in hp:switch with an hp:ole (OLE binary) fallback and lists the part in
# no manifest; python-hwpx (add_chart) and jkf87/hwpx-skill (insert-chart, MIT) both emit the bare
# anchor with no OLE, and report that Hancom draws the chart from the chartSpace alone. No code was
# copied from either; the "Sheet1!$B$1" style of dummy cell references follows jkf87's convention.
# --------------------------------------------------------------------------
CHART_XMLNS = ('xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
               'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
               'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"')


def _xesc(s) -> str:
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def chart_num(v) -> str:
    """Shortest text that reads back as the same float (84.5 -> '84.5', 31.0 -> '31')."""
    f = float(v)
    return str(int(f)) if f == int(f) and abs(f) < 1e15 else repr(f)


def native_bar_metrics(ncat: int, ns: int, horizontal: bool, px_width: int):
    """(gapWidth, overlap) that reproduce the bar/gap proportions of render_chart at its natural size."""
    if horizontal:                                    # bar 40, gap inside a group 4, gap between groups 34
        return 85, -10
    slot = (px_width - 80) / max(1, ncat)
    bw = min(slot * 0.80 / ns, 110)
    gap = slot - ns * bw - (ns - 1) * 4
    return int(max(0, min(500, round(100 * gap / bw)))), -int(min(100, round(100 * 4 / bw)))


def chart_space_xml(block, colors, dec: int, cfg, face: str, horizontal: bool) -> bytes:
    """Clustered bar/column c:chartSpace in the template look: palette colours, value labels, legend on
    top, no title (the caption is a paragraph), no value axis/gridlines (like the template's pictures)."""
    cats, series = block["categories"], block["series"]
    ns, ncat = len(series), len(cats)
    sz = int(round(float(cfg["font_pt"]) * 100))
    txt, axis = cfg["text"].lstrip("#").upper(), cfg["axis"].lstrip("#").upper()
    fmt = "0" if dec <= 0 else "0." + "0" * dec
    gap, overlap = native_bar_metrics(ncat, ns, horizontal, cfg["px_width"])
    f = _xesc(face)

    def tx_pr(wrap="none"):
        return ('<c:txPr><a:bodyPr rot="0" vert="horz" wrap="%s" lIns="0" tIns="0" rIns="0" bIns="0" anchor="ctr" anchorCtr="1"/>'
                '<a:p><a:pPr><a:defRPr sz="%d" b="0" i="0" u="none"><a:solidFill><a:srgbClr val="%s"/></a:solidFill>'
                '<a:latin typeface="%s"/><a:ea typeface="%s"/><a:cs typeface="%s"/><a:sym typeface="%s"/></a:defRPr></a:pPr>'
                '<a:endParaRPr/></a:p></c:txPr>' % (wrap, sz, txt, f, f, f, f))

    shows = ('<c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/><c:showSerName val="0"/>'
             '<c:showPercent val="0"/><c:showBubbleSize val="0"/><c:showLeaderLines val="0"/>')
    no_line = '<a:ln w="9525"><a:noFill/></a:ln><a:effectLst/>'
    cat_cache = '<c:ptCount val="%d"/>' % ncat + "".join(
        '<c:pt idx="%d"><c:v>%s</c:v></c:pt>' % (i, _xesc(c)) for i, c in enumerate(cats))
    sers = []
    for i, (s, col) in enumerate(zip(series, colors)):
        letter = chr(66 + i) if i < 25 else "A" + chr(65 + i - 25)
        vals = "".join('<c:pt idx="%d"><c:v>%s</c:v></c:pt>' % (k, chart_num(v)) for k, v in enumerate(s["values"]))
        sers.append(
            '<c:ser><c:idx val="%d"/><c:order val="%d"/>' % (i, i)
            + '<c:tx><c:strRef><c:f>Sheet1!$%s$1</c:f><c:strCache><c:ptCount val="1"/><c:pt idx="0"><c:v>%s</c:v></c:pt>'
              '</c:strCache></c:strRef></c:tx>' % (letter, _xesc(s["name"]))
            + '<c:spPr><a:solidFill><a:srgbClr val="%s"/></a:solidFill>%s</c:spPr>' % (col.lstrip("#").upper(), no_line)
            + '<c:invertIfNegative val="0"/>'
            + '<c:dLbls><c:delete val="0"/><c:spPr><a:noFill/>%s</c:spPr>%s<c:dLblPos val="outEnd"/>%s</c:dLbls>'
              % (no_line, tx_pr(), shows)
            + '<c:cat><c:strRef><c:f>Sheet1!$A$2:$A$%d</c:f><c:strCache>%s</c:strCache></c:strRef></c:cat>' % (ncat + 1, cat_cache)
            + '<c:val><c:numRef><c:f>Sheet1!$%s$2:$%s$%d</c:f><c:numCache><c:formatCode>%s</c:formatCode>'
              '<c:ptCount val="%d"/>%s</c:numCache></c:numRef></c:val></c:ser>'
              % (letter, letter, len(s["values"]) + 1, fmt, len(s["values"]), vals))
    ax_cat, ax_val = "510000001", "510000002"
    bar = ('<c:barChart><c:barDir val="%s"/><c:grouping val="clustered"/><c:varyColors val="0"/>%s'
           '<c:dLbls><c:delete val="0"/><c:dLblPos val="outEnd"/>%s</c:dLbls>'
           '<c:gapWidth val="%d"/><c:overlap val="%d"/><c:axId val="%s"/><c:axId val="%s"/></c:barChart>'
           % ("bar" if horizontal else "col", "".join(sers), shows, gap, overlap, ax_cat, ax_val))
    # horizontal bars: OOXML draws the first category at the bottom; maxMin puts it on top like the source
    cat_ax = ('<c:catAx><c:axId val="%s"/><c:scaling><c:orientation val="%s"/></c:scaling><c:axPos val="%s"/>'
              '<c:crossAx val="%s"/><c:delete val="0"/><c:numFmt formatCode="General" sourceLinked="1"/>'
              '<c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
              '<c:spPr><a:noFill/><a:ln w="9525" cap="flat" cmpd="sng" algn="ctr"><a:solidFill><a:srgbClr val="%s"/></a:solidFill>'
              '<a:round/></a:ln><a:effectLst/></c:spPr>%s<c:crosses val="autoZero"/><c:auto val="1"/><c:lblAlgn val="ctr"/>'
              '<c:lblOffset val="100"/><c:tickMarkSkip val="1"/><c:noMultiLvlLbl val="0"/></c:catAx>'
              % (ax_cat, "maxMin" if horizontal else "minMax", "l" if horizontal else "b", ax_val, axis, tx_pr("square")))
    val_ax = ('<c:valAx><c:axId val="%s"/><c:scaling><c:orientation val="minMax"/><c:min val="0"/></c:scaling>'
              '<c:axPos val="%s"/><c:crossAx val="%s"/><c:delete val="1"/><c:numFmt formatCode="%s" sourceLinked="0"/>'
              '<c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
              '<c:spPr><a:noFill/>%s</c:spPr>%s<c:crosses val="autoZero"/><c:crossBetween val="between"/></c:valAx>'
              % (ax_val, "b" if horizontal else "l", ax_cat, fmt, no_line, tx_pr()))
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?><c:chartSpace %s><c:date1904 val="0"/>'
           '<c:roundedCorners val="0"/><c:chart><c:autoTitleDeleted val="1"/><c:plotArea><c:layout/>%s%s%s'
           '<c:spPr><a:noFill/><a:ln w="9525"><a:noFill/></a:ln></c:spPr></c:plotArea>'
           '<c:legend><c:legendPos val="t"/><c:layout/><c:overlay val="0"/><c:spPr><a:noFill/>%s</c:spPr>%s</c:legend>'
           '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>'
           '<c:spPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:ln w="9525"><a:noFill/></a:ln></c:spPr>%s'
           '</c:chartSpace>' % (CHART_XMLNS, bar, cat_ax, val_ax, no_line, tx_pr(), tx_pr()))
    ET.fromstring(xml.encode("utf-8"))                # must be well-formed before it goes into the package
    return xml.encode("utf-8")


def make_chart_anchor(pic, part: str, hwp_w: int, hwp_h: int):
    """hp:chart taking the place of the exemplar picture: same wrap/flow, hp:pos (treatAsChar) and outMargin."""
    ch = ET.SubElement(pic.getparent(), HP + "chart")
    for k in ("id", "zOrder", "numberingType", "textWrap", "textFlow", "lock", "dropcapstyle"):
        ch.set(k, pic.get(k) or {"numberingType": "PICTURE", "textWrap": "TOP_AND_BOTTOM", "textFlow": "BOTH_SIDES",
                                 "lock": "0", "dropcapstyle": "None"}.get(k, "0"))
    ch.set("chartIDRef", part)
    sz = copy.deepcopy(pic.find("hp:sz", NS))
    sz.set("width", str(hwp_w)); sz.set("height", str(hwp_h))
    ch.append(sz)
    for tag in ("pos", "outMargin"):
        e = pic.find("hp:" + tag, NS)
        if e is None:
            raise SystemExit("chart exemplar picture has no hp:%s; cannot place a native chart like it" % tag)
        ch.append(copy.deepcopy(e))
    for e in ch:
        e.tail = None
    ch.tail = pic.tail
    pic.getparent().replace(pic, ch)
    return ch


# --------------------------------------------------------------------------
# main build
# --------------------------------------------------------------------------
def exemplar_index(roles, key, fallback):
    """0-based top-level paragraph index of a role's exemplar; roles.json first, profile literal last."""
    try:
        if key is None:
            raise KeyError
        m = re.search(r"hp:p\[(\d+)\]", roles["roles"][key]["exemplar_path"])
        return int(m.group(1))
    except Exception:
        return fallback


SHAPE_TAGS = ("tbl", "pic", "rect", "container", "line", "ellipse", "arc", "polygon", "curve", "connectLine",
              "textart", "ole", "equation")


def resolve_exemplar(tops, path, nested=True):
    """exemplar_path -> (element, top-level index). After hp:p[N] (0-based top-level paragraph) the rest is
    an ordinary XPath relative to that paragraph, e.g. .../hp:p[115]/hp:run/hp:tbl/hp:caption/hp:subList/hp:p"""
    m = re.search(r"hp:p\[(\d+)\](.*)$", path or "")
    if not m:
        return None, None
    idx = int(m.group(1))
    if idx >= len(tops):
        raise SystemExit("exemplar_path %r: the body section has only %d top-level paragraphs" % (path, len(tops)))
    rest = m.group(2).strip("/ ")
    if not nested or not rest or rest == "hp:run/hp:tbl" or not re.fullmatch(r"[\w:\[\]/*@='\"]+", rest):
        return tops[idx], idx                         # free-text notes after the index are ignored
    found = tops[idx].xpath(rest, namespaces=NS)
    if not found:
        raise SystemExit("exemplar_path %r matches nothing" % path)
    return found[0], idx


def para_pr_info(header, cache={}):
    key = id(header)
    if key not in cache:
        info = {}
        for pp in header.iter(HH + "paraPr"):
            d = dict(prev=0, next=0, left=0, right=0, intent=0, pct=1.6)
            mg = next(iter(pp.iter(HH + "margin")), None)
            if mg is not None:
                for e in mg:
                    k = ET.QName(e).localname
                    if k in d:
                        d[k] = int(e.get("value") or 0)
            ls = next(iter(pp.iter(HH + "lineSpacing")), None)
            if ls is not None and ls.get("type") == "PERCENT":
                d["pct"] = float(ls.get("value")) / 100
            info[pp.get("id")] = d
        chars = {c.get("id"): (int(c.get("height")), float(c.find("hh:spacing", NS).get("hangul")))
                 for c in header.iter(HH + "charPr")}
        cache[key] = (info, chars)
    return cache[key]


def measure_par(header, p, text_width, slack=0.0):
    """Estimated height (HWPUNIT) of a text paragraph from its paraPr/charPr. An estimate, not a render.
    slack: share of the line width held back when wrapping (pessimistic line count for page fitting)."""
    info, chars = para_pr_info(header)
    d = info.get(p.get("paraPrIDRef"), dict(prev=0, next=0, left=0, right=0, intent=0, pct=1.6))
    run = p.find("hp:run", NS)
    h, sp = chars.get(run.get("charPrIDRef") if run is not None else None, (1000, 0.0))
    width = max(2000, text_width - max(0, d["left"]) - max(0, d["right"]))
    n = wrap_lines(para_text(p), width * (1 - slack), h, sp, hang=max(0, -d["intent"]))
    return int(n * h * d["pct"] + d["prev"] + d["next"])


def _margins(el, name):
    m = el.find("hp:" + name, NS)
    return (int(m.get("top") or 0), int(m.get("bottom") or 0), int(m.get("left") or 0), int(m.get("right") or 0)) if m is not None else (0, 0, 0, 0)


def measure_tbl(header, tbl, slack=0.0):
    """Rendered height of a table whose rows may grow: per row max(cellSz height, cell margins + content).
    Content = the cell's paragraphs; a line holding an inline picture is as tall as the picture; the line-spacing
    extra of the last line in a cell is not drawn. Calibrated on a Hancom Viewer render (chart block: note row
    cellSz 0 + picture row with a trailing empty paragraph)."""
    info, chars = para_pr_info(header)
    t_in = _margins(tbl, "inMargin")
    total = 0
    for tr in tbl.findall("hp:tr", NS):
        row = 0
        for tc in tr.findall("hp:tc", NS):
            csz = tc.find("hp:cellSz", NS)
            span = tc.find("hp:cellSpan", NS)
            if span is not None and int(span.get("rowSpan") or 1) > 1:
                continue
            mt, mb, ml, mr = _margins(tc, "cellMargin") if tc.get("hasMargin") == "1" else t_in
            width = max(2000, int(csz.get("width")) - ml - mr)
            content, last_extra = 0, 0
            for p in tc.findall("hp:subList/hp:p", NS):
                d = info.get(p.get("paraPrIDRef"), dict(prev=0, next=0, left=0, right=0, intent=0, pct=1.6))
                run = p.find("hp:run", NS)
                fh, sp = chars.get(run.get("charPrIDRef") if run is not None else None, (1000, 0.0))
                extra = int(fh * (d["pct"] - 1))
                objs = [o for o in p.iterfind("hp:run/*", NS) if o.find("hp:sz", NS) is not None]
                if objs:
                    lines_h = max(int(o.find("hp:sz", NS).get("height")) + sum(_margins(o, "outMargin")[:2]) for o in objs) + extra
                else:
                    n = wrap_lines(para_text(p), max(2000, width - max(0, d["left"]) - max(0, d["right"])) * (1 - slack),
                                   fh, sp, hang=max(0, -d["intent"]))
                    lines_h = n * (fh + extra)
                content += d["prev"] + lines_h + d["next"]
                last_extra = extra
            row = max(row, int(csz.get("height")), mt + mb + content - last_extra)
        total += row
    return total


def tbl_host_height(header, host, tbl_h):
    """(height, tail) of a paragraph holding one inline (treatAsChar) table of height tbl_h.
    tail = the part after the table's bottom edge that may hang over the page end (line-spacing extra + next)."""
    info, chars = para_pr_info(header)
    d = info.get(host.get("paraPrIDRef"), dict(prev=0, next=0, left=0, right=0, intent=0, pct=1.6))
    run = host.find("hp:run", NS)
    fh = chars.get(run.get("charPrIDRef") if run is not None else None, (1000, 0.0))[0]
    mt, mb, _, _ = _margins(host.find("hp:run/hp:tbl", NS), "outMargin")
    extra = int(fh * (d["pct"] - 1))
    return d["prev"] + mt + tbl_h + mb + extra + d["next"], extra + d["next"]


def make_textbox(proto_rect, paragraphs, x, y, w, h):
    """Clone a native text shape (hp:rect with drawText) to a new place/size holding `paragraphs`."""
    r = copy.deepcopy(proto_rect)
    for tag in ("orgSz", "curSz", "sz"):
        q = r.find("hp:" + tag, NS)
        q.set("width", str(w)); q.set("height", str(h))
    off = r.find("hp:offset", NS)
    if off is not None:
        off.set("x", "0"); off.set("y", "0")
    rot = r.find("hp:rotationInfo", NS)
    if rot is not None:
        rot.set("centerX", str(w // 2)); rot.set("centerY", str(h // 2))
    for mtx in r.findall("hp:renderingInfo/*", NS):
        for k, v in zip(("e1", "e2", "e3", "e4", "e5", "e6"), "100010"):
            mtx.set(k, v)
    for tag, (xx, yy) in zip(("pt0", "pt1", "pt2", "pt3"), ((0, 0), (w, 0), (w, h), (0, h))):
        e = r.find("hc:" + tag, NS)
        if e is not None:
            e.set("x", str(xx)); e.set("y", str(yy))
    pos = r.find("hp:pos", NS)
    pos.set("horzOffset", str(x)); pos.set("vertOffset", str(y))
    dt = r.find("hp:drawText", NS)
    dt.set("lastWidth", str(w))
    sl = dt.find("hp:subList", NS)
    sl.set("vertAlign", "TOP")
    for e in list(sl):
        sl.remove(e)
    for p in paragraphs:
        sl.append(p)
    strip_layout(r)
    return r


# --------------------------------------------------------------------------
# cover fit: text placed over a background picture must stay off its drawing
# --------------------------------------------------------------------------
COVER_FIT = dict(tol=40,             # per-channel distance from the local background colour that counts as drawing
                 pad_x_em=0.6,       # clearance kept around the estimated ink (glyph widths are estimates)
                 pad_y_em=0.5,
                 spacing_step=5, spacing_floor=100,     # line spacing is lowered in 5 % steps, never below 100 %
                 font_step=5, font_floor=80)            # then the font, never below 80 % of the template's size


def header_variant(header_root, kind: str, base_id: str, mutate, note: dict, created: list) -> str:
    """Find-or-create a charPr/paraPr equal to `base_id` except for what mutate(clone) changes."""
    cont = header_root.find(".//hh:" + ("charProperties" if kind == "charPr" else "paraProperties"), NS)
    items = cont.findall("hh:" + kind, NS)
    base = next(c for c in items if c.get("id") == base_id)
    want = copy.deepcopy(base)
    mutate(want)

    def canon(e):
        c = copy.deepcopy(e); c.attrib.pop("id", None)
        return ET.tostring(c, method="c14n")
    for c in items:
        if canon(c) == canon(want):
            return c.get("id")
    new_id = str(max(int(c.get("id")) for c in items) + 1)
    want.set("id", new_id)
    cont.append(want)
    cont.set("itemCnt", str(len(cont.findall("hh:" + kind, NS))))
    created.append(dict(kind=kind, id=new_id, base=base_id, **note))
    para_pr_info.__defaults__[0].pop(id(header_root), None)      # measuring cache is rebuilt with the new id
    return new_id


def cover_backdrops(cover, files, item_href):
    """Pictures of the cover placed in PAPER coordinates -> ([dict(href,x,y,w,h,img)], [why a picture was skipped])."""
    import io
    from PIL import Image
    got, skipped = [], []
    for pic in cover.iter(HP + "pic"):
        img_ = pic.find("hc:img", NS)
        pos, sz = pic.find("hp:pos", NS), pic.find("hp:sz", NS)
        href = item_href.get(img_.get("binaryItemIDRef")) if img_ is not None else None
        if pos is None or sz is None or href not in files:
            continue
        rot = pic.find("hp:rotationInfo", NS)
        if (pos.get("treatAsChar") == "1" or pos.get("vertRelTo") != "PAPER" or pos.get("horzRelTo") != "PAPER"
                or pos.get("vertAlign") != "TOP" or pos.get("horzAlign") != "LEFT"
                or (rot is not None and int(rot.get("angle") or 0) % 360)):
            skipped.append("%s: not an unrotated picture at a PAPER offset" % href)
            continue
        try:
            im = Image.open(io.BytesIO(files[href]))
            im.load()
            if im.mode in ("RGBA", "LA", "P"):                    # transparent parts show the white paper
                im = im.convert("RGBA")
                im = Image.alpha_composite(Image.new("RGBA", im.size, (255, 255, 255, 255)), im)
            im = im.convert("RGB")
        except Exception as e:                                    # WMF/EMF and the like: cannot be judged here
            skipped.append("%s: cannot be decoded (%s)" % (href, type(e).__name__))
            continue
        clip, dim = pic.find("hp:imgClip", NS), pic.find("hp:imgDim", NS)
        if clip is not None and dim is not None and int(dim.get("dimwidth") or 0) > 0 and int(dim.get("dimheight") or 0) > 0:
            fx, fy = im.size[0] / int(dim.get("dimwidth")), im.size[1] / int(dim.get("dimheight"))
            bx = (max(0, round(int(clip.get("left")) * fx)), max(0, round(int(clip.get("top")) * fy)),
                  min(im.size[0], round(int(clip.get("right")) * fx)), min(im.size[1], round(int(clip.get("bottom")) * fy)))
            if bx[2] - bx[0] > 1 and bx[3] - bx[1] > 1 and bx != (0, 0) + im.size:
                im = im.crop(bx)
        got.append(dict(href=href, x=int(pos.get("horzOffset") or 0), y=int(pos.get("vertOffset") or 0),
                        w=int(sz.get("width")), h=int(sz.get("height")), img=im))
    return got, skipped


class Backdrop:
    """Occupancy of one background picture around a text area: pixels that differ from the area's own background colour."""

    def __init__(self, bd, area, tol):
        from PIL import Image, ImageChops
        self.bd, self.img = bd, bd["img"]
        self.sx, self.sy = self.img.size[0] / bd["w"], self.img.size[1] / bd["h"]       # px per HWPUNIT
        box = self.px(area)
        self.usable = box is not None
        if not self.usable:
            return
        crop = self.img.crop(box)
        crop.thumbnail((240, 240), Image.NEAREST)
        self.bg = max(crop.getcolors(240 * 240), key=lambda c: c[0])[1]               # most frequent colour = paper there
        d = ImageChops.difference(self.img, Image.new("RGB", self.img.size, self.bg))
        r, g, b = d.split()
        self.mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v > tol else 0)

    def px(self, rect):
        x0, y0, x1, y1 = rect
        b = (max(0, int((x0 - self.bd["x"]) * self.sx)), max(0, int((y0 - self.bd["y"]) * self.sy)),
             min(self.img.size[0], int(math.ceil((x1 - self.bd["x"]) * self.sx))),
             min(self.img.size[1], int(math.ceil((y1 - self.bd["y"]) * self.sy))))
        return b if b[2] > b[0] and b[3] > b[1] else None

    def occupied(self, rect) -> int:
        b = self.px(rect) if self.usable else None
        return self.mask.crop(b).histogram()[255] if b else 0

    def min_px(self, fh) -> int:
        """Specks smaller than (0.1 em)^2 are compression noise, not drawing."""
        return max(4, int((0.1 * fh * self.sx) * (0.1 * fh * self.sy)))


def textbox_ink(texts, x, y, w, fh, sp, pct, d, align, tm=(0, 0, 0, 0)):
    """Estimated ink rectangle (paper HWPUNIT) of each one-paragraph line of a top-aligned text box.
    Hancom puts the glyphs at the top of the line box, the line-spacing extra below. tm = text margin (top, bottom, left, right)."""
    left, right = x + tm[2] + max(0, d["left"]), x + w - tm[3] - max(0, d["right"])
    avail = max(2000, right - left)
    rects, cy = [], y + tm[0]
    for s in texts:
        n = wrap_lines(s, avail, fh, sp, hang=max(0, -d["intent"]))
        tw = min(avail, text_w(s, fh, sp)) if n == 1 else avail
        x0 = right - tw if align == "RIGHT" else left + (avail - tw) / 2 if align == "CENTER" else left + max(0, d["intent"])
        cy += d["prev"]
        rects.append((x0, cy, min(right, x0 + tw), cy + (n - 1) * fh * pct + fh))
        cy += n * fh * pct + d["next"]
    return rects


def cover_slot_overlap(header, backdrops, p, text):
    """A cover slot paragraph alone in a PAPER-anchored text box: does its estimated ink (no padding: the template put
    the box there) lie on the drawing of a picture behind it? -> record, or None when it cannot be judged. Report only."""
    sl = p.getparent()
    rect = next(iter(p.iterancestors(HP + "rect")), None)
    if rect is None or sl.tag != HP + "subList" or len(sl.findall("hp:p", NS)) != 1 or p.find("hp:run", NS) is None:
        return None
    pos, sz = rect.find("hp:pos", NS), rect.find("hp:sz", NS)
    if pos is None or sz is None or pos.get("treatAsChar") == "1" or pos.get("vertRelTo") != "PAPER" or pos.get("horzRelTo") != "PAPER":
        return None
    x, y, w, h = int(pos.get("horzOffset") or 0), int(pos.get("vertOffset") or 0), int(sz.get("width")), int(sz.get("height"))
    tm = rect.find("hp:drawText/hp:textMargin", NS)
    tm = tuple(int(tm.get(k) or 0) for k in ("top", "bottom", "left", "right")) if tm is not None else (0, 0, 0, 0)
    info, chars = para_pr_info(header)
    d = info.get(p.get("paraPrIDRef"), dict(prev=0, next=0, left=0, right=0, intent=0, pct=1.6))
    fh, sp = chars.get(p.find("hp:run", NS).get("charPrIDRef"), (1000, 0.0))
    ppe = next((c for c in header.iter(HH + "paraPr") if c.get("id") == p.get("paraPrIDRef")), None)
    al = next(iter(ppe.iter(HH + "align")), None) if ppe is not None else None
    r = textbox_ink([text], x, y, w, fh, sp, d["pct"], d, al.get("horizontal") if al is not None else "JUSTIFY", tm)[0]
    lines = int(round((r[3] - r[1] - fh) / (fh * d["pct"]))) + 1
    free = h - tm[0] - tm[1] - (d["prev"] + lines * fh * d["pct"] + d["next"])
    dy = dict(CENTER=free / 2, BOTTOM=free).get(sl.get("vertAlign"), 0)
    r = (r[0], r[1] + dy, r[2], r[3] + dy)
    views = [v for v in (Backdrop(bd, (x, y, x + w, y + h), COVER_FIT["tol"]) for bd in backdrops) if v.usable]
    if not views:
        return None
    occ = sum(v.occupied(r) for v in views)
    return dict(text=text, ink=[int(round(t)) for t in r], lines=lines, occupied_px=occ,
                hit=any(v.occupied(r) >= v.min_px(fh) for v in views), backdrops=[v.bd["href"] for v in views])


def fit_cover_textbox(header, backdrops, texts, paras, x, y, w, h, tm, created):
    """Keep the lines of a cover text box off the drawing of the picture behind it: lower the line spacing, then the
    font size, through cloned paraPr/charPr. Returns the cover_fit record (and re-points `paras` when it adjusts)."""
    C = COVER_FIT
    info, chars = para_pr_info(header)
    pp0, cp0 = paras[0].get("paraPrIDRef"), paras[0].find("hp:run", NS).get("charPrIDRef")
    d = info.get(pp0, dict(prev=0, next=0, left=0, right=0, intent=0, pct=1.6))
    fh0, sp = chars.get(cp0, (1000, 0.0))
    ppe = next(c for c in header.iter(HH + "paraPr") if c.get("id") == pp0)
    al = next(iter(ppe.iter(HH + "align")), None)
    align = al.get("horizontal") if al is not None else "JUSTIFY"
    lss = list(ppe.iter(HH + "lineSpacing"))
    percent = bool(lss) and all(ls.get("type") == "PERCENT" for ls in lss)
    pct0 = int(round(d["pct"] * 100))
    worst = textbox_ink(texts, x, y, w, fh0, sp, d["pct"], d, align, tm)
    area = (x - 2 * fh0, y - 2 * fh0, x + w + 2 * fh0, max(y + h, worst[-1][3]) + 2 * fh0)
    views = [v for v in (Backdrop(bd, area, C["tol"]) for bd in backdrops) if v.usable]
    rec = dict(box=dict(x=x, y=y, w=w, h=h), backdrops=[v.bd["href"] for v in views], align=align,
               template=dict(font_height=fh0, line_spacing_pct=pct0, paraPr=pp0, charPr=cp0),
               rule=dict(tolerance=C["tol"], pad_em=[C["pad_x_em"], C["pad_y_em"]],
                         spacing_floor_pct=C["spacing_floor"], font_floor_pct=C["font_floor"]))
    if not views:
        rec.update(status="not_checked", reason="no decodable PAPER-anchored picture lies behind the box")
        return rec
    rec["background_rgb"] = [list(v.bg) for v in views]

    def judge(fh, pct):
        out = []
        for s, r in zip(texts, textbox_ink(texts, x, y, w, fh, sp, pct / 100, d, align, tm)):
            px_, py_ = C["pad_x_em"] * fh, C["pad_y_em"] * fh
            occ = sum(v.occupied((r[0] - px_, r[1] - py_, r[2] + px_, r[3] + py_)) for v in views)
            hit = any(v.occupied((r[0] - px_, r[1] - py_, r[2] + px_, r[3] + py_)) >= v.min_px(fh) for v in views)
            gap, capped = 4.0, True                   # distance (em) to the nearest drawing, looked for up to 4 em
            for k in range(0, 41):
                g = k / 10 * fh
                if any(v.occupied((r[0] - g, r[1] - g, r[2] + g, r[3] + g)) >= v.min_px(fh) for v in views):
                    gap, capped = k / 10, False
                    break
            out.append(dict(text=s, ink=[int(round(t)) for t in r], occupied_px=occ, hit=hit,
                            clearance_mm=round(gap * fh / 7200 * 25.4, 1), clearance_capped=capped))
        return out

    first = judge(fh0, pct0)
    rec["before"] = first
    if not any(l["hit"] for l in first):
        rec.update(status="clear", lines=first, chosen=dict(font_height=fh0, line_spacing_pct=pct0))
        return rec
    cands = []
    if percent:
        cands += [(fh0, p) for p in range(pct0 - 1 - (pct0 - 1) % C["spacing_step"], C["spacing_floor"] - 1, -C["spacing_step"])
                  if p < pct0]
    low = min([p for _, p in cands] + [pct0])
    for f in range(100 - C["font_step"], C["font_floor"] - 1, -C["font_step"]):
        fh = int(round(fh0 * f / 100 / 50.0)) * 50
        if fh >= fh0 * C["font_floor"] / 100 and fh < fh0 and (fh, low) not in cands:
            cands.append((fh, low))
    tried = [dict(font_height=fh0, line_spacing_pct=pct0, hits=[i for i, l in enumerate(first) if l["hit"]])]
    chosen = None
    for fh, p in cands:
        res = judge(fh, p)
        tried.append(dict(font_height=fh, line_spacing_pct=p, hits=[i for i, l in enumerate(res) if l["hit"]]))
        if not tried[-1]["hits"]:
            chosen = (fh, p, res)
            break
    rec["tried"] = tried
    if chosen is None:
        rec.update(status="unresolved", lines=first, chosen=dict(font_height=fh0, line_spacing_pct=pct0),
                   hit_lines=[l["text"] for l in first if l["hit"]])
        return rec
    fh, p, res = chosen
    pp, cp = pp0, cp0
    if p != pct0:
        pp = header_variant(header, "paraPr", pp0, lambda e: [ls.set("value", str(p)) for ls in e.iter(HH + "lineSpacing")],
                            dict(purpose="cover text box line spacing", line_spacing_pct=p), created)
    if fh != fh0:
        cp = header_variant(header, "charPr", cp0, lambda e: e.set("height", str(fh)),
                            dict(purpose="cover text box font size", height=fh), created)
    for q in paras:
        q.set("paraPrIDRef", pp)
        for r_ in q.findall("hp:run", NS):
            r_.set("charPrIDRef", cp)
    rec.update(status="adjusted", lines=res, chosen=dict(font_height=fh, line_spacing_pct=p, paraPr=pp, charPr=cp))
    return rec


def build(template: Path, roles_path: Path, content_path: Path, output: Path, report_title: str,
          charts_dir: Path, font: str | None, orientation: str, report_path: Path,
          layout: str = "template", first_page: int | None = None, chart_heights: dict | None = None,
          spacer_drops: dict | None = None, chart_mode: str = "image"):
    if chart_mode not in ("image", "native"):
        raise SystemExit("--chart-mode must be image or native")
    native = chart_mode == "native"
    chart_heights = chart_heights or {}
    seed_plan = {pg: dict(drop_spacer="caption" in w or "both" in w, drop_chart_spacer="chart" in w or "both" in w)
                 for pg, w in (spacer_drops or {}).items()}
    roles = json.loads(roles_path.read_text(encoding="utf-8"))
    content = json.loads(content_path.read_text(encoding="utf-8"))
    if isinstance(content, dict):
        content = content.get("blocks", [])
    zin = zipfile.ZipFile(template)
    names = zin.namelist()
    files = {n: zin.read(n) for n in names}
    infos = {i.filename: i for i in zin.infolist()}
    zin.close()
    header = parse(files["Contents/header.xml"])
    hpf = parse(files["Contents/content.hpf"])
    manifest = hpf.find("opf:manifest", NS)
    item_href = {it.get("id"): it.get("href") for it in manifest.findall("opf:item", NS)}

    # ---- sections: pick the body section, drop or keep the others -----------
    spine_secs = [item_href.get(e.get("idref")) for e in hpf.iter(OPF + "itemref")]
    section_names = [n for n in spine_secs if n and re.match(r"Contents/section\d+\.xml$", n) and n in files] or \
        sorted((n for n in names if re.match(r"Contents/section\d+\.xml$", n)),
               key=lambda n: int(re.search(r"\d+", n).group(0)))
    st0 = load_profile(roles)["structure"]
    if not 0 <= int(st0["body_section"]) < len(section_names):
        raise SystemExit("structure.body_section=%s but the template has %d section(s)" % (st0["body_section"], len(section_names)))
    body_name = section_names[int(st0["body_section"])]
    sec = parse(files[body_name])
    tops = sec.findall("hp:p", NS)
    prof = load_profile(roles, sec)
    S = prof["structure"]
    legacy = prof["_legacy"]
    allowed = dict(parts_removed=[], parts_changed={}, parts_added=[], notes=[])
    human = []
    if len(section_names) > 1:
        if S["other_sections"] not in ("drop", "keep"):
            raise SystemExit("structure.other_sections must be 'drop' or 'keep'")
        if S["other_sections"] == "drop":
            keep_mp = {item_href.get(e.get("idRef")) for e in sec.iter(HP + "masterPage")}
            drop = [n for n in section_names if n != body_name]
            for n in drop:
                for e in parse(files[n]).iter(HP + "masterPage"):
                    h = item_href.get(e.get("idRef"))
                    if h and h not in keep_mp and h not in drop:
                        drop.append(h)
            for it in list(manifest.findall("opf:item", NS)):
                if it.get("href") in drop:
                    for ref in list(hpf.iter(OPF + "itemref")):
                        if ref.get("idref") == it.get("id"):
                            ref.getparent().remove(ref)
                    manifest.remove(it)
            for n in drop:
                files.pop(n, None)
            allowed["parts_removed"] += drop
            header.set("secCnt", "1")
            rdf_name = "META-INF/container.rdf"
            if rdf_name in files:
                rdf = parse(files[rdf_name])
                changed = False
                for d in list(rdf):
                    refs = [v for e in d.iter() for v in e.attrib.values()] + list(d.attrib.values())
                    if any(v in drop for v in refs):
                        rdf.remove(d); changed = True
                if changed:
                    files[rdf_name] = serialize(rdf)
                    allowed["parts_changed"][rdf_name] = "entries of the dropped sections removed"
            allowed["notes"].append("sections dropped by structure.other_sections=drop: %s" % ", ".join(drop))
            if body_name != "Contents/section0.xml":   # the remaining section must be section0
                for it in manifest.findall("opf:item", NS):
                    if it.get("href") == body_name:
                        it.set("href", "Contents/section0.xml")
                files["Contents/section0.xml"] = files.pop(body_name)
                allowed["parts_removed"].append(body_name)
                allowed["notes"].append("%s renamed to Contents/section0.xml (untested path: verify in Hangul)" % body_name)
                body_name = "Contents/section0.xml"
        else:
            allowed["notes"].append("other sections kept untouched (structure.other_sections=keep)")

    # ---- exemplars -----------------------------------------------------------
    ex, ex_idx, fallbacks = {}, {}, []
    for k, spec in prof["exemplars"].items():
        rk, fb = (list(spec) + [None])[:2]
        role = (roles.get("roles") or {}).get(rk) if rk else None
        el, idx = resolve_exemplar(tops, role.get("exemplar_path"), not legacy) if role and role.get("exemplar_path") else (None, None)
        if el is None and fb is not None and (legacy or rk is None or k in (roles.get("build_profile") or {}).get("exemplars", {})):
            el, idx = tops[fb], fb
            fallbacks.append(k)
        ex[k], ex_idx[k] = el, idx
    if roles.get("tables"):
        el, idx = resolve_exemplar(tops, roles["tables"][0].get("exemplar_path"), False)
        if el is not None:
            ex["table"], ex_idx["table"] = tops[idx], idx
            if "table" in fallbacks:
                fallbacks.remove("table")
    for need in ("h1", "bullet", "table", "chart", "caption"):
        if ex.get(need) is None:
            raise SystemExit("roles.json gives no exemplar for %r (role %r); see references/role-map.md" % (need, prof["exemplars"][need][0]))

    bfs = BorderFills(header)
    tb = TableBuilder(ex["table"], bfs, prof, header)
    font_path, font_note = pick_font(font, prof, header, [ex[k] for k in ("bullet", "h1") if ex.get(k) is not None], legacy)
    rep = dict(template=str(template), content=str(content_path), exemplars=ex_idx, role_mapping=[],
               h2_numbering=[], tables=[], charts=[], skipped=[], warnings=[], decisions=[], pagination=[],
               profile=dict(derived=prof["_derived"], overridden_by_roles=prof["_overridden"],
                            exemplars_from_profile_fallback=fallbacks, structure=S, legacy_structure=legacy))
    if font_note:
        rep["warnings"].append(font_note + (" [--chart-mode native: this concerns only the sizing PNGs; the native charts name "
                                            "the template's font face]" if native else ""))

    def clone(key, text=None, page_break=None):
        if ex.get(key) is None:
            return None
        p = copy.deepcopy(ex[key])
        if text is not None:
            set_text(p, text)
        elif key != "cover":                          # cover keeps caches of its untouched cells
            strip_layout(p)
        if page_break is not None:
            p.set("pageBreak", "1" if page_break else "0")
        return p

    out = []                                          # new top-level paragraphs
    trace_blocks = []                                 # every emitted block: content index -> elements/texts
    src_layout = layout == "source"
    titles = [(i, b) for i, b in enumerate(content) if b["type"] == "chapter_title"]
    toc_blocks = [(i, b) for i, b in enumerate(content) if b["type"] == "toc_item"]
    src_page_of = {}
    pg = None
    for i, b in enumerate(content):
        if b["type"] == "page_break_hint":
            pg = b.get("page", (pg or 0) + 1)
        else:
            src_page_of[i] = pg
    num, title, cover_i = None, None, None
    if titles:
        cover_i, cover_b = titles[0]
        mnum = re.search(r"\d+", cover_b.get("number") or cover_b["text"])
        num = mnum.group(0) if mnum else ""
        title = cover_b.get("title") or re.sub(r"^제\s*\d+\s*장\.?\s*", "", cover_b["text"])
    fmtv = dict(n=int(num) if num else 0, num=num or "", title=title or "",
                text=titles[0][1]["text"] if titles else "")

    # ---- section run (secPr + colPr) stays in the first emitted paragraph ----
    sec_run = None
    for r_ in tops[0].findall("hp:run", NS):
        if r_.find("hp:secPr", NS) is not None:
            sec_run = copy.deepcopy(r_)
    if sec_run is None:
        raise SystemExit("first paragraph of the body section has no secPr")
    for t_ in sec_run.findall("hp:t", NS):
        sec_run.remove(t_)
    if not legacy:                                    # keep only page setup; front-matter objects stay behind
        for ch in list(sec_run):
            nm = ET.QName(ch).localname
            if not (nm == "secPr" or (nm == "ctrl" and ch.find("hp:colPr", NS) is not None)):
                sec_run.remove(ch)

    # ---- chapter cover -------------------------------------------------------
    cover_pr_created = []                             # charPr/paraPr variants made to keep cover text off its backdrop
    cover_fit = {}
    cover_kind = S["cover"]["kind"] if titles and ex.get("cover") is not None else "none"
    old_cover = []
    started_pages = set()
    if cover_kind != "none":
        old_cover = [para_text(p) for p in ex["cover"].iter(HP + "p") if para_text(p).strip()]
        cover = clone("cover")
        cps = [p for p in cover.iter(HP + "p") if para_text(p).strip()]
        slots = S["cover"]["slots"]
        if len(cps) != len(slots):
            raise SystemExit("cover exemplar has %d text paragraphs but structure.cover.slots lists %d" % (len(cps), len(slots)))
        cover_texts = []
        for p, slot in zip(cps, slots):
            fmt = slot.get("fmt") or (prof["cover_number_fmt"] if slot["value"] == "number" else "{%s}" % slot["value"])
            set_text(p, fmt.format(**fmtv))
            cover_texts.append(fmt.format(**fmtv))
        cover.set("pageBreak", "0")
        cover.insert(0, sec_run)                      # secPr + colPr stay in the first paragraph
        tb_cover = dict(i=cover_i, type="chapter_title", role="cover", source_page=src_page_of.get(cover_i),
                        els=[cover], texts=list(cover_texts), source_text=[title or ""])
        toc_kind = S["cover"].get("toc", {}).get("kind", "none") if (src_layout and toc_blocks) else None
        if toc_kind == "cell":
            ti = exemplar_index(roles, *prof["toc_exemplar"])
            toc_ex = next((p for p in tops[ti].iter(HP + "p") if re.match(r"^\s+\d+\.\s", para_text(p))), None)
            if toc_ex is None:
                raise SystemExit("no TOC section-row exemplar found in template p[%d]" % ti)
            toc_lines = add_cover_toc(cover, cps[-1] if legacy else cps[[s["value"] for s in slots].index("title")],
                                      [b for _, b in toc_blocks], toc_ex, bfs)
            rep["role_mapping"].append(dict(source="toc_item x%d (표지)" % len(toc_blocks),
                                            exemplar="p[%d] 목차 표의 절 행 문단 (paraPr%s/charPr%s)" % (
                                                ti, toc_ex.get("paraPrIDRef"), toc_ex.find("hp:run", NS).get("charPrIDRef")),
                                            text=toc_lines))
        elif toc_kind == "textbox":
            tc_ = S["cover"]["toc"]
            line_ex, _ = resolve_exemplar(tops, tc_["line_exemplar_path"])
            rects = [r_ for r_ in cover.iter(HP + "rect") if r_.find("hp:drawText", NS) is not None]
            if not rects:
                raise SystemExit("structure.cover.toc.kind=textbox needs a native text shape on the cover exemplar")
            line_fmt = tc_.get("line_fmt", "{number} {text}")
            toc_ps, toc_lines = [], []
            for _, b in toc_blocks:
                p = copy.deepcopy(line_ex)
                p.set("pageBreak", "0")
                s_ = line_fmt.format(number=b.get("number", ""), text=b["text"])
                set_text(p, s_)
                toc_ps.append(p); toc_lines.append(s_)
            box = make_textbox(rects[int(tc_.get("clone_shape", 0))], toc_ps, int(tc_["x"]), int(tc_["y"]), int(tc_["w"]), int(tc_["h"]))
            rects[-1].addnext(box)
            # the box may sit on a background picture: keep its lines off the drawing (spacing, then font, else report)
            bpos = box.find("hp:pos", NS)
            if bpos.get("vertRelTo") == "PAPER" and bpos.get("horzRelTo") == "PAPER" and bpos.get("treatAsChar") != "1":
                backs, back_skipped = cover_backdrops(cover, files, item_href)
                tm_ = box.find("hp:drawText/hp:textMargin", NS)
                tm_ = tuple(int(tm_.get(k) or 0) for k in ("top", "bottom", "left", "right")) if tm_ is not None else (0, 0, 0, 0)
                cf = fit_cover_textbox(header, backs, toc_lines, toc_ps, int(tc_["x"]), int(tc_["y"]), int(tc_["w"]),
                                       int(tc_["h"]), tm_, cover_pr_created)
                if back_skipped:
                    cf["pictures_not_judged"] = back_skipped
            else:
                cf = dict(status="not_checked", reason="the cloned text box is not anchored to the PAPER")
            cover_fit["toc"] = cf
            if cf["status"] == "adjusted":
                t0_, c_ = cf["template"], cf["chosen"]
                rep["decisions"].append(
                    "cover TOC: %d of %d lines would run into the drawing of the background picture (%s) at the template's "
                    "%.1f pt / %d%% line spacing; the box now uses %.1f pt / %d%% (cloned paraPr %s, charPr %s). Smallest "
                    "predicted clearance %.1f mm. An estimate from glyph widths: confirm in the render"
                    % (len(cf["tried"][0]["hits"]), len(toc_lines), ", ".join(cf["backdrops"]), t0_["font_height"] / 100,
                       t0_["line_spacing_pct"], c_["font_height"] / 100, c_["line_spacing_pct"], c_["paraPr"], c_["charPr"],
                       min(l["clearance_mm"] for l in cf["lines"])))
            elif cf["status"] == "unresolved":
                human.append(dict(kind="cover_overlap", where="cover TOC", lines=cf["hit_lines"], href=", ".join(cf["backdrops"]),
                                  message="these cover TOC lines are predicted to run over the drawing of the background picture "
                                          "even at %d%% line spacing and %d%% font size, so the box was left at the template's "
                                          "values: %s. Decide: move/resize the box (structure.cover.toc x,y,w,h), shorten the "
                                          "lines, or accept" % (COVER_FIT["spacing_floor"], COVER_FIT["font_floor"],
                                                                " / ".join(cf["hit_lines"]))))
            rep["role_mapping"].append(dict(source="toc_item x%d (표지 글상자)" % len(toc_blocks),
                                            exemplar=tc_["line_exemplar_path"], text=toc_lines))
            rep["decisions"].append("cover TOC is a new native text box at x=%s y=%s w=%s h=%s (HWPUNIT, paper): check the render for overlap"
                                    % (tc_["x"], tc_["y"], tc_["w"], tc_["h"]))
        else:
            toc_lines = None
            if toc_blocks and src_layout:
                rep["skipped"] += [dict(type="toc_item", text="%s %s" % (b.get("number", ""), b["text"]),
                                        reason="structure.cover.toc.kind is none") for _, b in toc_blocks]
        # content-dependent slots (title, not the fixed-length number) sitting in a text box over a picture: report only
        slot_backs = cover_backdrops(cover, files, item_href)[0] if any(True for _ in cover.iter(HP + "pic")) else []
        for p, slot, txt_ in zip(cps, slots, cover_texts):
            sf = cover_slot_overlap(header, slot_backs, p, txt_) if slot_backs and slot["value"] != "number" else None
            if sf is not None:
                cover_fit.setdefault("slots", []).append(dict(slot=slot["value"], **sf))
                if sf["hit"]:
                    human.append(dict(kind="cover_overlap", where="cover %s" % slot["value"], lines=[txt_], href=", ".join(sf["backdrops"]),
                                      message="the cover %s %r (estimated %d line(s)) is predicted to reach the drawing of the "
                                              "background picture; its style was not changed. Check the render and decide: "
                                              "shorten/break the text, move the box, or accept" % (slot["value"], txt_, sf["lines"])))
        rep["cover_fit"] = cover_fit or dict(status="not_applicable", reason="no cover text box over a PAPER-anchored picture")
        if toc_lines is not None:
            for (ti_, b), line in zip(toc_blocks, toc_lines):
                trace_blocks.append(dict(i=ti_, type="toc_item", role="cover_toc", source_page=src_page_of.get(ti_),
                                         els=[cover], texts=[line], source_text=[b["text"]], nested=True))
        out.append(cover)
        trace_blocks.insert(0, tb_cover)
        started_pages.add(src_page_of.get(cover_i))
        rep["role_mapping"].append(dict(source="chapter_title (표지)", exemplar="p[%s]" % ex_idx["cover"], text=cover_texts))
        # a full-page bitmap behind the cover may carry text (an old report title) that XML edits cannot reach
        pw_, ph_ = 59528, 84188
        pgp = sec.find(".//hp:secPr/hp:pagePr", NS)
        if pgp is not None:
            pw_, ph_ = int(pgp.get("width")), int(pgp.get("height"))
        for pic in cover.iter(HP + "pic"):
            sz_ = pic.find("hp:sz", NS)
            if int(sz_.get("width")) * int(sz_.get("height")) >= 0.5 * pw_ * ph_:
                bid = pic.find("hc:img", NS).get("binaryItemIDRef")
                human.append(dict(kind="bitmap_text", where="cover", binaryItemIDRef=bid, href=item_href.get(bid),
                                  message="the cover background is a full-page bitmap; any text drawn in it (for example the "
                                          "template's report title) is still there and was NOT changed or covered. Open the "
                                          "image and decide: replace the bitmap, cover it, or accept it"))
    elif toc_blocks and src_layout:
        rep["skipped"] += [dict(type="toc_item", text="%s %s" % (b.get("number", ""), b["text"]), reason="no cover")
                           for _, b in toc_blocks]
    if first_page is not None:                        # page numbering like the source
        sec_run.find("hp:secPr/hp:startNum", NS).set("page", str(first_page))
        header.find("hh:beginNum", NS).set("page", str(first_page))
        rep["first_page_number"] = first_page

    # ---- band (running chapter title at the top of the body) ----------------
    band_kind = S["band"]["kind"] if len(titles) > 1 and ex.get("band") is not None else "none"
    band = None
    hf_changes = []
    rt = S["running_title"]
    old_footer = prof.get("old_footer_title")
    if band_kind != "none":
        band_i, band_b = titles[1]
        band = clone("band", page_break=True)
        strip_layout(band)                            # host + all nested paragraphs re-flow
    hosts = [e for e in ([out[0]] if out else []) + ([band] if band is not None else [])]
    if rt["where"] == "ctrl":
        if "old_footer_title" not in (roles.get("build_profile") or {}) and rt.get("old_title") is None:
            for h_ in hosts:                          # derive: first text line of the footer
                for ftr in h_.iter(HP + "footer"):
                    old_footer = next((para_text(p) for p in ftr.iter(HP + "p") if para_text(p).strip()), old_footer)
                    break
        elif rt.get("old_title") is not None:
            old_footer = rt["old_title"]
        if report_title is None:
            report_title = old_footer
            rep["warnings"].append("--report-title not given: footer keeps the template title %r" % old_footer)
        old_tab = re.sub(r"\s+", "", "".join(old_cover))  # e.g. "제3장.결과분석"
        new_tab = rt.get("tab_fmt", "제{num}장. {title}").format(**fmtv)
        for h_ in hosts:
            for ctrl in h_.findall("hp:run/hp:ctrl", NS):
                for p in ctrl.iter(HP + "p"):
                    t = para_text(p)
                    if t == old_footer:
                        set_text(p, report_title); hf_changes.append([t, report_title])
                    elif t and old_tab and re.sub(r"\s+", "", t) == old_tab:
                        set_text(p, new_tab); hf_changes.append([t, new_tab])
    elif rt["where"] == "masterpage":
        mps = [item_href.get(e.get("idRef")) for e in sec.iter(HP + "masterPage")]
        mps = [m_ for m_ in mps if m_ in files]
        old_title = rt.get("old_title")
        roots_mp = {m_: parse(files[m_]) for m_ in mps}
        if old_title is None:
            cands = {para_text(p).strip() for r_ in roots_mp.values() for p in r_.iter(HP + "p") if para_text(p).strip()}
            if len(cands) != 1:
                raise SystemExit("structure.running_title.old_title is needed: master pages hold %d different text lines %s"
                                 % (len(cands), sorted(cands)[:5]))
            old_title = cands.pop()
        if report_title is None:
            report_title = old_title
            rep["warnings"].append("--report-title not given: master pages keep the template title %r" % old_title)
        for m_, r_ in roots_mp.items():
            hit = False
            for p in r_.iter(HP + "p"):
                if para_text(p).strip() == old_title and report_title != old_title:
                    set_text(p, report_title); hit = True
                    hf_changes.append([old_title, report_title, m_])
            if hit:
                files[m_] = serialize(r_)
                allowed["parts_changed"][m_] = "running title %r -> %r" % (old_title, report_title)
        old_footer = old_title
    elif rt["where"] != "none":
        raise SystemExit("structure.running_title.where must be ctrl, masterpage or none")
    if band is not None:
        if band_kind == "table2":
            band_tbl = band.find("hp:run/hp:tbl", NS)
            cells = band_tbl.findall("hp:tr/hp:tc", NS)
            btexts = [S["band"].get("number_fmt", "제{num}장").format(**fmtv), S["band"].get("title_fmt", " {title}").format(**fmtv)]
            set_text(cell_paras(cells[0])[0], btexts[0])
            set_text(cell_paras(cells[1])[0], btexts[1])   # exemplar keeps a leading space
            w_total = int(band_tbl.find("hp:sz", NS).get("width"))
            w0 = prof["band_number_cell_width"]
            cells[0].find("hp:cellSz", NS).set("width", str(w0))
            cells[1].find("hp:cellSz", NS).set("width", str(w_total - w0))
        elif band_kind == "paragraph":
            btexts = [S["band"].get("text_fmt", "{text}").format(**dict(fmtv, text=band_b["text"]))]
            set_text(band, btexts[0])
        else:
            raise SystemExit("structure.band.kind must be table2, paragraph or none")
        if not out:                                   # no cover: the band opens the document
            band.set("pageBreak", "0")
            band.insert(0, sec_run)
        out.append(band)
        trace_blocks.append(dict(i=band_i, type="chapter_title", role="band", source_page=src_page_of.get(band_i),
                                 els=[band], texts=btexts, source_text=[title or ""]))
        started_pages.add(src_page_of.get(band_i))
        rep["role_mapping"].append(dict(source="chapter_title (본문 첫머리 running title)", exemplar="p[%s] 그룹 제목 띠" % ex_idx["band"],
                                        text=btexts if band_kind != "table2" else ["제%s장" % num, " " + title]))
    rep["header_footer_changes"] = hf_changes

    # ---- body blocks (run once, or twice when charts must be fitted to pages) ----
    H = prof["page_body_height"]
    TW = prof["text_width"]
    auto_m = S["metrics"] == "auto"
    SAFETY = prof["fit_safety_auto"] if auto_m else prof["fit_safety"]
    WSL = float(prof.get("wrap_slack") or 0.0)
    img_base = max([int(mm.group(1)) for it in hpf.iter(OPF + "item")
                    for mm in [re.match(r"image(\d+)$", it.get("id") or "")] if mm] or [0])

    def mh(el, legacy_value):                         # paragraph height: profile literal or measured
        if el is None:
            return 0
        return measure_par(header, el, TW, WSL) if auto_m else legacy_value

    if band is None:
        BAND_H = 0
    elif auto_m:
        bt = band.find("hp:run/hp:tbl", NS)
        BAND_H = (int(bt.find("hp:sz", NS).get("height")) + 600) if bt is not None else measure_par(header, band, TW)
    else:
        BAND_H = 4026 + 284 + 1600
    cap_cp = ex["caption"].find("hp:run", NS).get("charPrIDRef")
    cap_pt = tb.cp[cap_cp][0]
    charpr_created = []
    table_cache = {}
    CB = S["chart_block"]
    cap_modes = S["captions"]
    cap_re = re.compile(r"^[<\[]\s*(표|그림)\s*(\d+)\s*[>\]]\s*(.*)$")
    first_body_page = max([p_ for p_ in started_pages if p_ is not None] or [1])
    # native charts: part numbers continue after any Chart/ part the template keeps; text uses the template's body font
    chart_base = max([int(mm.group(1)) for n_ in files for mm in [re.match(r"Chart/chart(\d+)\.xml$", n_)] if mm] or [0])
    native_face = None
    if native:
        faces = template_faces(header, [ex[k] for k in ("bullet", "h1") if ex.get(k) is not None])
        native_face = prof["chart"].get("native_font") or (faces[0] if faces else None)
        if not native_face:
            raise SystemExit("--chart-mode native: no Hangul font face found on the body exemplars; set build_profile.chart.native_font")

    def caption_text(kind_key, raw):
        """-> (text to type, parsed (kind, num, title) or None)."""
        m = cap_re.match(raw)
        mode = cap_modes[kind_key]["mode"]
        if mode == "auto_number":
            if not m:
                raise SystemExit("captions.%s.mode=auto_number but caption %r has no <표 n>/[그림 n] number" % (kind_key, raw))
            return m.group(3), m
        if mode == "source" or not m:
            return raw, m
        return prof["caption_fmt"].format(kind=m.group(1), num=m.group(2), title=m.group(3)), m

    def bullet_h(text):
        return wrap_lines(text, TW, 1200, -7, hang=1754) * 1920

    def run(plan):
        """plan: {page: {"chart_hwp": [..], "drop_spacer": bool}} (source layout only)."""
        body = []
        r = dict(role_mapping=[], h2_numbering=[], tables=[], charts=[], skipped=[], warnings=[], pagination=[],
                 captions_condensed=[])
        st = dict(y=BAND_H, page=first_body_page if band is None else 2, hint_el=None, hint_y=None, pending=False)
        if legacy:
            st["page"] = 2
        page_y, page_charts = {st["page"]: BAND_H}, {}
        page_tail, page_forced, keep = {}, {}, []
        new_bin = []
        new_parts = []                                # native charts: (part name, chartSpace bytes)
        blocks_t = []
        cur = [None]
        cnt = dict(h1=0, h2=0, chart=0, img=img_base)
        prev_type = "band"
        hint_pending = False

        def new_page(reason):
            st["page"] += 1
            st["y"] = 0
            st["hint_el"] = None
            r["pagination"].append(dict(page=st["page"], reason=reason))

        def add(el, h, spacer=False, tail=0):
            if el is None:
                return
            if src_layout:
                if st["pending"]:
                    if spacer:
                        return                        # no spacer at the top of a page
                    el.set("pageBreak", "1")
                    st["pending"] = False
                    st["y"] = 0
                    r["pagination"].append(dict(page=st["page"], reason="source page boundary"))
                st["y"] += h
                page_y[st["page"]] = st["y"]
                page_tail[st["page"]] = tail
                body.append(el)
                if cur[0] is not None:
                    cur[0]["els"].append(el)
                return
            if el.get("pageBreak") != "1" and st["y"] + h > H:   # natural overflow
                st["page"] += 1; st["y"] = 0; st["hint_el"] = None
                r["pagination"].append(dict(page=st["page"], reason="overflow(estimate)"))
            st["y"] += h
            body.append(el)
            if cur[0] is not None:
                cur[0]["els"].append(el)

        for bi, b in enumerate(content):
            t = b["type"]
            if t == "page_break_hint":
                if src_layout:
                    st["page"] = b["page"]
                    st["pending"] = bool(body) if legacy else (b["page"] not in started_pages)
                else:
                    hint_pending = True
                continue
            if t == "chapter_title":
                if not any(tb_["i"] == bi for tb_ in trace_blocks):
                    r["skipped"].append(dict(type=t, text=b["text"], reason="no cover/band slot for this chapter_title"))
                continue                               # cover / band
            if t == "toc_item":
                if not src_layout:
                    r["skipped"].append(dict(type=t, text="%s %s" % (b.get("number", ""), b["text"]),
                                             reason="template chapter cover has no mini-TOC slot"))
                continue
            cur[0] = dict(i=bi, type=t, role=None, source_page=src_page_of.get(bi), els=[], texts=[], source_text=[])
            if t == "heading" and b["level"] == 1:
                cnt["h1"] += 1; cnt["h2"] = 0
                pb = cnt["h1"] > 1 and not src_layout  # template: 2nd+ level-1 headings start a page
                s_ = prof["h1_fmt"].format(number=b.get("number") or "", text=b["text"]).strip()
                el = clone("h1", s_, page_break=pb)
                if pb:
                    new_page("heading1 %s" % b["number"])
                add(el, mh(el, 284 + 1400 + 1400))
                hint_pending = False
                cur[0].update(role="h1", texts=[s_], source_text=[b["text"]])
                r["role_mapping"].append(dict(source="heading L1 %s" % b.get("number"), exemplar="p[%s]" % ex_idx["h1"]))
            elif t == "heading":
                cnt["h2"] += 1
                label = prof["h2_number"].format(n=cnt["h2"])
                pb = prev_type != "heading" and not src_layout   # template: "1)" starts a page
                key = "h2" if ex.get("h2") is not None else "h1"
                el = clone(key, label + b["text"], page_break=pb)
                if pb:
                    new_page("heading2 %s" % label.strip())
                add(el, mh(el, 284 + 1300 + 1300))
                hint_pending = False
                cur[0].update(role=key, texts=[label + b["text"]], source_text=[b["text"]])
                r["h2_numbering"].append(dict(source="%s %s" % (b.get("marker", ""), b["text"]), output=label + b["text"]))
                r["role_mapping"].append(dict(source="heading L2 %s" % b.get("marker", ""), exemplar="p[%s]" % ex_idx[key]))
            elif t in ("bullet", "paragraph", "note"):
                key = "bullet" if t == "bullet" or ex.get(t) is None else t
                if prev_type == "table":
                    sp_ = clone("spacer", page_break=False)
                    add(sp_, mh(sp_, 1920), spacer=True)
                s_ = (prof["bullet_prefix"] if key == "bullet" else "") + b["text"]
                el = clone(key, s_, page_break=False)
                if hint_pending:
                    st["hint_el"], st["hint_y"] = el, st["y"]
                    hint_pending = False
                add(el, mh(el, bullet_h(b["text"])))
                cur[0].update(role=key, texts=[s_], source_text=[b["text"]])
            elif t == "chart":
                cnt["chart"] += 1
                pg_plan = plan.get(st["page"], {})
                k = len(page_charts.setdefault(st["page"], []))
                tgt_hwp = (pg_plan.get("chart_hwp") or [None] * (k + 1))[k]
                tgt_px = int(tgt_hwp * prof["chart"]["px_width"] / prof["chart"]["hwp_width"]) if tgt_hwp else None
                fig = re.search(r"\d+", b.get("caption") or "")
                forced = chart_heights.get(int(fig.group(0))) if fig else None
                if forced:                            # explicit --chart-height wins over the page-fit plan
                    tgt_px = forced
                page_forced.setdefault(st["page"], []).append(bool(forced))
                png = charts_dir / ("chart_%02d.png" % cnt["chart"])
                pw, ph, spec = render_chart(b, png, prof["chart"], font_path, orientation, tgt_px, grow=bool(forced))
                if native:                            # the PNG only sizes the block (and stays in --charts-dir as a preview)
                    bin_id = href = None
                    part = "Chart/chart%d.xml" % (chart_base + cnt["chart"])
                else:
                    cnt["img"] += 1
                    bin_id = "image%d" % cnt["img"]
                    href = "BinData/%s.png" % bin_id
                    new_bin.append((bin_id, href, png))
                host = clone("chart", page_break=False)
                ctbl = host.find("hp:run/hp:tbl", NS)
                rows = ctbl.findall("hp:tr/hp:tc", NS)
                texts = []
                cap_el = None
                if CB["caption"] == "row":
                    ctext, cm = b["caption"], cap_re.match(b["caption"])
                    set_text(cell_paras(rows[CB["caption_row"]])[0], ctext)
                    texts.append(ctext)
                else:
                    ctext, cm = caption_text("figure", b["caption"])
                    cap_el = clone("figure_caption" if ex.get("figure_caption") is not None else "caption", ctext, page_break=False)
                    texts.append(ctext)
                pic = rows[CB["picture_row"]].find(".//hp:pic", NS)
                if native:
                    hwp_h = int(round(prof["chart"]["hwp_width"] * ph / pw))
                    new_parts.append((part, chart_space_xml(b, spec["colors"], spec["decimals"], prof["chart"], native_face,
                                                            spec["orientation"] == "horizontal")))
                    pic = make_chart_anchor(pic, part, prof["chart"]["hwp_width"], hwp_h)
                    spec.update(mode="native", part=part, font_face=native_face,
                                number_format="0" if spec["decimals"] <= 0 else "0." + "0" * spec["decimals"])
                    spec.pop("font", None)            # the PNG's font file is not what the native chart uses
                else:
                    hwp_h = set_picture(pic, bin_id, pw, ph, prof["chart"]["hwp_width"], png.name)
                    spec["mode"] = "image"
                ex_tbl = ex["chart"].find("hp:run/hp:tbl", NS)
                old_pic_h = int(ex["chart"].find(".//hp:pic/hp:sz", NS).get("height"))
                pad = max(0, int(table_cell(ex_tbl, CB["picture_row"], 0).find("hp:cellSz", NS).get("height")) - old_pic_h)
                rows[CB["picture_row"]].find("hp:cellSz", NS).set("height", str(hwp_h + pad))
                note = ""
                if CB.get("note_row") is not None:
                    note = CB["note_fmt"].format(unit=b["unit"]) if b.get("unit") else ""
                    if b.get("base"):
                        note = CB["note_base_fmt"].format(unit=b["unit"], base=b["base"])
                    set_text(cell_paras(rows[CB["note_row"]])[0], note)
                    if note:
                        inner_t = sorted(([(CB["caption_row"], ctext)] if CB["caption"] == "row" else []) + [(CB["note_row"], note)])
                        texts = ([ctext] if CB["caption"] == "above" else []) + [x for _, x in inner_t] + \
                                ([ctext] if CB["caption"] == "below" else [])
                th = sum(int(c.find("hp:cellSz", NS).get("height")) for c in rows)
                ctbl.find("hp:sz", NS).set("height", str(th))
                block_h, block_tail = (th + 566 + 1200, 0) if not auto_m else \
                    tbl_host_height(header, host, measure_tbl(header, ctbl, WSL))
                cap_h_ = mh(cap_el, 0)
                if not src_layout and st["y"] + 1920 + block_h + cap_h_ > H:   # keep the chart block whole
                    (cap_el if cap_el is not None else host).set("pageBreak", "1"); new_page("chart block does not fit")
                elif not (src_layout and pg_plan.get("drop_chart_spacer")):
                    sp_ = clone("spacer", page_break=False)
                    add(sp_, mh(sp_, 1920), spacer=True)
                if cap_el is not None and CB["caption"] == "above":
                    add(cap_el, cap_h_)
                    keep.append(cap_el)               # caption above: it stays with the chart block
                add(host, block_h, tail=block_tail)
                if cap_el is not None and CB["caption"] == "below":
                    add(cap_el, cap_h_)
                    keep.append(host)                 # caption below: the chart block stays with it
                st["hint_el"] = None
                page_charts[st["page"]].append(hwp_h)
                spec.update(caption=b["caption"], binaryItemIDRef=bin_id, href=href,
                            hwp_size=[prof["chart"]["hwp_width"], hwp_h], note=note, page=st["page"])
                r["charts"].append(spec)
                cur[0].update(role="chart", texts=texts, source_text=[cm.group(3) if cm else b["caption"]], pic=pic,
                              bin_id=bin_id, href=href, px=[pw, ph], part=part if native else None,
                              orientation=spec["orientation"], hwp_size=[prof["chart"]["hwp_width"], hwp_h], caption=dict(
                                  mode="row" if CB["caption"] == "row" else cap_modes["figure"]["mode"],
                                  kind=cm.group(1) if cm else None, num=int(cm.group(2)) if cm else None,
                                  el=cap_el if cap_el is not None else cell_paras(rows[CB["caption_row"]])[0]))
            elif t == "table":
                cap_text, m = caption_text("table", b["caption"])
                key = id(b)
                if key not in table_cache:
                    warn = []
                    table_cache[key] = tb.build(b, warn) + (warn,)
                host0, info0, warn = table_cache[key]
                host, info = copy.deepcopy(host0), dict(info0)
                cap = clone("caption", cap_text, page_break=False)
                cap_sp = 0
                cc = prof.get("caption_condense")
                if src_layout and cc:                 # avoid a one-word second line without touching the text
                    est = text_w(cap_text, cap_pt, 0)
                    if cc["lo"] * TW < est <= cc["hi"] * TW:
                        cap_sp = -max(1, math.ceil((1 - cc["target"] * TW / est) * 100))
                        cap.find("hp:run", NS).set("charPrIDRef", char_variant(header, cap_cp, cap_sp, charpr_created))
                        r["captions_condensed"].append(dict(caption=cap_text, est_width=int(est), line_width=TW, spacing_pct=cap_sp))
                cap_h = mh(cap, 284 + 2080 * wrap_lines(cap_text, TW, cap_pt, cap_sp))
                tsp = clone("table_spacer", page_break=False)
                tsp_h = mh(tsp, 1600) if tsp is not None else 0
                host_h, host_tail = (info["height"] + 540, 0) if not auto_m else tbl_host_height(header, host, info["height"])
                need = cap_h + tsp_h + host_h
                fits = st["y"] + 1920 + need <= H
                drop = src_layout and plan.get(st["page"], {}).get("drop_spacer")
                if src_layout:
                    if prev_type != "heading" and not drop:
                        sp_ = clone("spacer", page_break=False)
                        add(sp_, mh(sp_, 1920), spacer=True)
                elif not fits and st["y"] > 0:
                    if st["hint_el"] is not None:     # source also broke the page in this lead-in
                        st["hint_el"].set("pageBreak", "1")
                        moved = st["y"] - st["hint_y"]
                        new_page("table %s: break moved to source page-break hint" % (m.group(2) if m else ""))
                        st["y"] = moved
                        sp_ = clone("spacer", page_break=False)
                        add(sp_, mh(sp_, 1920))
                    else:
                        cap.set("pageBreak", "1")     # template pattern: caption + table on a new page
                        new_page("table %s does not fit" % (m.group(2) if m else ""))
                elif prev_type != "heading":
                    sp_ = clone("spacer", page_break=False)
                    add(sp_, mh(sp_, 1920))
                add(cap, cap_h)
                add(tsp, tsp_h)
                add(host, host_h, tail=host_tail)
                keep += [cap] + ([tsp] if tsp is not None else [])
                st["hint_el"] = None
                hint_pending = False
                info.update(caption=cap_text, source_caption=b["caption"], warnings=warn, est_page=st["page"])
                r["tables"].append(info)
                r["warnings"] += ["%s: %s" % (cap_text[:8], w) for w in warn]
                tbl_el = host.find("hp:run/hp:tbl", NS)
                inner = tbl_el.find("hp:caption", NS)
                cur[0].update(role="table", texts=[cap_text] + ([para_text(p) for p in inner.iter(HP + "p")] if inner is not None else []),
                              source_text=[m.group(3) if m else b["caption"]], table=tbl_el, width=info0.get("width"),
                              caption=dict(mode=cap_modes["table"]["mode"], kind=m.group(1) if m else None,
                                           num=int(m.group(2)) if m else None, el=cap))
            else:
                raise SystemExit("no template role for content block type %r" % t)
            blocks_t.append(cur[0])
            cur[0] = None
            prev_type = "bullet" if t in ("paragraph", "note") else t
        r["est_pages"] = st["page"]
        r["_fit"] = (page_tail, page_forced, keep)
        r["_parts"] = new_parts
        return body, r, new_bin, page_y, page_charts, blocks_t

    body, r, new_bin, page_y, page_charts, blocks_t = run(seed_plan if src_layout else {})
    if src_layout:
        # Page fit: every source page must fit one page of THIS template (H = secPr body height). A page that
        # is estimated to overflow gets its charts re-rendered lower (re-flowed, aspect of the marks kept),
        # never below chart_min_ratio of the natural height; --chart-height charts are left alone.
        px_per = prof["chart"]["px_width"] / prof["chart"]["hwp_width"]
        min_hwp = int(prof["chart_min_px"] / px_per)
        ratio = float(prof.get("chart_min_ratio") or 0.0)
        hard = min(ratio, float(prof.get("chart_hard_min_ratio") or ratio))
        sp_probe = clone("spacer", page_break=False)
        SP_H = mh(sp_probe, 1920) if sp_probe is not None else 0
        plan, natural = {pg: dict(v) for pg, v in seed_plan.items()}, {pg: list(v) for pg, v in page_charts.items()}
        passes = 0
        for _ in range(3):
            page_tail, page_forced, _k = r["_fit"]
            new_plan = {pg: dict(v) for pg, v in plan.items()}
            for pg, y in sorted(page_y.items()):
                over = y - page_tail.get(pg, 0) + SAFETY - H
                charts = page_charts.get(pg, [])
                if over <= 0 or not charts or all(page_forced.get(pg, [])):
                    continue
                floors = [max(min_hwp, int(ratio * n_)) for n_ in natural[pg]]
                tot = sum(charts)
                was_drop = bool(plan.get(pg, {}).get("drop_spacer"))
                drop = was_drop or over > 0.30 * tot
                if drop and not was_drop:
                    over -= SP_H if auto_m else 1920
                new = [max(f_, int(hh - over * hh / tot)) for hh, f_ in zip(charts, floors)]
                left = over - (tot - sum(new))
                drop_cs = bool(plan.get(pg, {}).get("drop_chart_spacer"))
                if left > 0:                          # charts at the floor and still over: spacer before the chart, then the hard floor
                    if not drop_cs:
                        drop_cs = True
                        left -= SP_H if auto_m else 1920
                    if left > 0:
                        tot2 = sum(new)
                        new = [max(max(min_hwp, int(hard * n_)), int(hh - left * hh / tot2)) for hh, n_ in zip(new, natural[pg])]
                new_plan[pg] = dict(drop_spacer=drop, drop_chart_spacer=drop_cs, chart_hwp=new)
            if new_plan == plan:
                break
            plan = new_plan
            passes += 1
            body, r, new_bin, page_y, page_charts, blocks_t = run(plan)
        page_tail, page_forced, _k = r["_fit"]
        fit = []
        for pg in sorted(page_y):
            y = page_y[pg] - page_tail.get(pg, 0)
            nat, now = natural.get(pg, []), page_charts.get(pg, [])
            row = dict(source_page=pg, printed_page=(first_page + pg - 1) if first_page else None, est_height=y,
                       budget=H, slack=H - y, chart_hwp=now, chart_natural_hwp=nat,
                       chart_scale=[round(a_ / b_, 3) for a_, b_ in zip(now, nat)],
                       spacer_before_caption_dropped=bool(plan.get(pg, {}).get("drop_spacer")),
                       spacer_before_chart_dropped=bool(plan.get(pg, {}).get("drop_chart_spacer")))
            fit.append(row)
            if pg in plan and any(a_ < b_ for a_, b_ in zip(now, nat)):
                rep["decisions"].append("page fit: source page %d would overflow the template page; chart height %s -> %s HWPUNIT (%s of natural)%s%s"
                                        % (pg, nat, now, ", ".join("%d%%" % round(100 * a_ / b_) for a_, b_ in zip(now, nat)),
                                           ", spacer before the table caption dropped" if row["spacer_before_caption_dropped"] else "",
                                           ", spacer before the chart dropped" if row["spacer_before_chart_dropped"] else ""))
            if pg in plan and any(a_ < int(ratio * b_) - 300 for a_, b_ in zip(now, nat)):
                r["warnings"].append("page %d: a chart is below %d%% of its natural height (%s); check that it is still legible, or shorten the page another way"
                                     % (pg, round(ratio * 100), ", ".join("%d%%" % round(100 * a_ / b_) for a_, b_ in zip(now, nat))))
            if y > H:
                r["warnings"].append("page %d (source page %d) is estimated to OVERFLOW by %d HWPUNIT (%.1f mm)%s" % (
                    pg, pg, y - H, (y - H) / 283.46,
                    "; charts are already at the %d%% floor: ask the user what to shorten" % round(hard * 100) if now else ""))
            elif y > H - SAFETY:
                r["warnings"].append("page %d is tight: estimated slack %d HWPUNIT (%.1f mm) < safety margin" % (pg, H - y, (H - y) / 283.46))
        rep["page_fit"] = fit
        rep["page_fit_method"] = dict(metrics=S["metrics"], page_body_height=H, text_width=TW, safety=SAFETY,
                                      chart_min_ratio=ratio, chart_hard_min_ratio=hard, wrap_slack=WSL if auto_m else 0.0, passes=passes,
                                      spacer_hwp=(SP_H if auto_m else 1920))
    # ---- captions never part from their table/chart: keepWithNext paraPr variants ----
    parapr_created = []
    keep_els = r.pop("_fit")[2] if prof.get("caption_keep_with_next") else []
    r.pop("_fit", None)
    new_parts = r.pop("_parts")
    for el in keep_els:
        el.set("paraPrIDRef", para_variant_keep(header, el.get("paraPrIDRef"), parapr_created))
    rep["paraPr_created"] = parapr_created
    rep["keep_with_next_paragraphs"] = len(keep_els)
    rep["chart_height_overrides"] = {str(k): v for k, v in chart_heights.items()}
    rep.update({k: (rep.get(k, []) + v if isinstance(v, list) else v) for k, v in r.items()})
    rep["charPr_created"] = charpr_created
    if not out:                                       # neither cover nor band: the first block opens the document
        if not body:
            raise SystemExit("nothing to build: content has no blocks")
        body[0].set("pageBreak", "0")
        body[0].insert(0, sec_run)
    out += body
    trace_blocks += blocks_t

    # ---- auto-numbered captions: numbering starts at the source's first number ----
    numbering_changes = []
    for kind_key in ("figure", "table"):
        if cap_modes[kind_key]["mode"] != "auto_number":
            continue
        caps = [tb_["caption"] for tb_ in blocks_t if tb_["role"] == ("chart" if kind_key == "figure" else "table")]
        if not caps:
            continue
        nums = [c["num"] for c in caps]
        pp = {p.get("id"): p for p in header.iter(HH + "paraPr")}.get(caps[0]["el"].get("paraPrIDRef"))
        hd = next(iter(pp.iter(HH + "heading")), None) if pp is not None else None
        if hd is None or hd.get("type") != "NUMBER":
            raise SystemExit("captions.%s.mode=auto_number but the caption exemplar's paraPr has no NUMBER heading" % kind_key)
        nb = next((n_ for n_ in header.iter(HH + "numbering") if n_.get("id") == hd.get("idRef")), None)
        if nb is None:
            raise SystemExit("numbering %s not found in header.xml" % hd.get("idRef"))
        nb.set("start", str(nums[0]))
        ph0 = nb.find("hh:paraHead", NS)
        ph0.set("start", str(nums[0]))
        numbering_changes.append(dict(kind=kind_key, numbering_id=nb.get("id"), start=nums[0], format=ph0.text, numbers=nums))
        if nums != list(range(nums[0], nums[0] + len(nums))):
            rep["warnings"].append("%s captions are auto-numbered from %d but the source numbers are not consecutive: %s"
                                   % (kind_key, nums[0], nums))
        rep["decisions"].append("%s captions use the template's automatic numbering %r starting at %d (source numbers %d-%d); "
                                "the typed text is the title only" % (kind_key, ph0.text, nums[0], nums[0], nums[-1]))
    rep["numbering_changes"] = numbering_changes

    # ---- replace body ------------------------------------------------------
    for p in tops:
        sec.remove(p)
    for p in out:
        sec.append(p)

    # unique object ids / z-order
    n = 0
    for el in sec.iter(*[HP + t_ for t_ in SHAPE_TAGS + (("chart",) if native else ())]):
        n += 1
        el.set("id", str(900000000 + 2 * n))
        el.set("zOrder", str(n))
        if el.get("instid") is not None:
            el.set("instid", str(900000000 + 2 * n + 1))

    # ---- manifest / BinData sync --------------------------------------------
    used = {e.get("binaryItemIDRef") for e in sec.iter(HC + "img")}
    used |= {e.get("binaryItemIDRef") for e in header.iter(HC + "img")}
    for nme, data in files.items():
        if nme.endswith(".xml") and nme not in (body_name, "Contents/header.xml"):
            used |= set(re.findall(r'binaryItemIDRef="([^"]+)"', data.decode("utf-8", "ignore")))
    removed = []
    for it in list(manifest.findall("opf:item", NS)):
        href = it.get("href")
        if href.startswith("BinData/") and it.get("id") not in used:
            manifest.remove(it); files.pop(href, None); removed.append(href)
    first_non_bin = next((i for i, it in enumerate(manifest) if not it.get("href").startswith("BinData/")), len(manifest))
    for k, (bin_id, href, png) in enumerate(new_bin):
        it = ET.Element(OPF + "item")
        it.set("id", bin_id); it.set("href", href); it.set("media-type", "image/png"); it.set("isEmbeded", "1")
        manifest.insert(first_non_bin + k, it)
        files[href] = png.read_bytes()
    # native charts: Chart/chartN.xml parts. Hancom itself lists chart parts in no manifest; an opf:item is added
    # all the same (jkf87/hwpx-skill does, and package tools then see the part) unless chart.native_manifest is false.
    chart_manifest = bool(prof["chart"].get("native_manifest", True))
    for part, data in new_parts:
        files[part] = data
        allowed["parts_added"].append(part)
        if chart_manifest:
            it = ET.SubElement(manifest, OPF + "item")
            it.set("id", re.sub(r"\W", "", part.split("/")[-1].rsplit(".", 1)[0])); it.set("href", part)
            it.set("media-type", "application/xml")
    if native:
        allowed["notes"].append("native charts: %d Chart/ part(s) added%s; the template's chart pictures left the package"
                                % (len(new_parts), " and listed in the content.hpf manifest" if chart_manifest else ""))
        rep["decisions"].append("charts are native Hangul chart objects (hp:chart -> Chart/chartN.xml, OOXML chartSpace), font %r; "
                                "the PNGs in the charts directory were only used to size the blocks and are not in the package"
                                % native_face)
    rep["chart_mode"] = chart_mode
    rep["bindata"] = dict(removed=removed, added=[h for _, h, _ in new_bin], kept=sorted(u for u in used if u))
    rep["borderFills_created"] = bfs.created

    # ---- preview text -------------------------------------------------------
    if "Preview/PrvText.txt" in files:
        lines = []
        for p in sec.iter(HP + "p"):
            s = para_text(p).strip()
            if s:
                lines.append(s)
        files["Preview/PrvText.txt"] = "\r\n".join(lines)[:1000].encode("utf-8")
    if "Preview/PrvImage.png" in files:
        human.append(dict(kind="stale_preview", where="Preview/PrvImage.png",
                          message="the package thumbnail is still the template's first page (cosmetic; Hangul rewrites it on save)"))

    files[body_name] = serialize(sec)
    files["Contents/header.xml"] = serialize(header)
    files["Contents/content.hpf"] = serialize(hpf)

    # ---- build trace: what was emitted where, and which package changes are intended ----
    top_index = {id(p): i for i, p in enumerate(out)}

    def top_of(el):
        while el is not None and id(el) not in top_index:
            el = el.getparent()
        return top_index.get(id(el)) if el is not None else None

    t_blocks = []
    for tb_ in trace_blocks:
        e = dict(i=tb_["i"], type=tb_["type"], role=tb_["role"], source_page=tb_["source_page"],
                 paras=sorted({top_of(x) for x in tb_["els"]}), texts=tb_["texts"], source_text=tb_["source_text"])
        if tb_.get("nested"):
            e["nested"] = True
        if tb_.get("pic") is not None and tb_.get("part"):
            e.update(chart_id=tb_["pic"].get("id"), chart_part=tb_["part"], px=tb_["px"], hwp_size=tb_["hwp_size"],
                     orientation=tb_["orientation"])
        elif tb_.get("pic") is not None:
            e.update(pic_id=tb_["pic"].get("id"), bin_id=tb_["bin_id"], href=tb_["href"], px=tb_["px"])
        if tb_.get("table") is not None:
            e.update(table_id=tb_["table"].get("id"), width=int(tb_["table"].find("hp:sz", NS).get("width")))
        if tb_.get("caption"):
            c = tb_["caption"]
            e["caption"] = dict(mode=c["mode"], kind=c["kind"], num=c["num"], para=top_of(c["el"]))
        t_blocks.append(e)
    t_blocks.sort(key=lambda e: (e["paras"][0] if e["paras"] else -1, e["i"]))
    allowed["parts_changed"].update({body_name: "body replaced", "Contents/header.xml": "see header_changes",
                                     "Contents/content.hpf": "manifest/spine synced"})
    if "Preview/PrvText.txt" in files:
        allowed["parts_changed"]["Preview/PrvText.txt"] = "regenerated from the new body"
    header_changes = []
    if bfs.created:
        header_changes.append("borderFill +%d" % len(bfs.created))
    for kind_, made, why in (("charPr", charpr_created, "caption letter-spacing variants"),
                             ("paraPr", parapr_created, "keepWithNext variants for captions")):
        fit_ = [c for c in cover_pr_created if c["kind"] == kind_]
        if made or fit_:
            header_changes.append("%s +%d (%s)" % (kind_, len(made) + len(fit_), "; ".join(
                t for t in (why if made else "", "%d cover-fit variant(s)" % len(fit_) if fit_ else "") if t)))
    if first_page is not None:
        header_changes.append("beginNum@page=%d" % first_page)
    if allowed["parts_removed"]:
        header_changes.append("secCnt=1")
    header_changes += ["numbering %s start=%d" % (c["numbering_id"], c["start"]) for c in numbering_changes]
    rep["trace"] = dict(
        version=1, body_section=body_name, layout=layout, first_page_number=first_page, report_title=report_title,
        blocks=t_blocks,
        skipped=[dict(i=i, type=b["type"]) for i, b in enumerate(content)
                 if b["type"] not in ("page_break_hint",) and not any(e["i"] == i for e in t_blocks)],
        running_title=dict(where=rt["where"], old=old_footer, new=report_title, changes=hf_changes),
        cover=dict(kind=cover_kind, page_hiding=bool(out and list(out[0].iter(HP + "pageHiding"))) if cover_kind != "none" else False,
                   fit_created=cover_pr_created),
        band=dict(kind=band_kind),
        secpr_changes=(["startNum@page"] if first_page is not None else []),
        header_changes=header_changes, numbering_changes=numbering_changes,
        keep_with_next=dict(enabled=bool(prof.get("caption_keep_with_next")), paras=sorted({top_of(x) for x in keep_els}),
                            paraPr_created=parapr_created),
        allowed_changes=allowed, bindata=dict(removed=removed, added=[h for _, h, _ in new_bin]),
        kept_template_text=list(prof["selfcheck"]["intentional_leftovers"]),
        forbidden_keywords=list(prof["selfcheck"]["old_keywords"]),
        forbidden_preview_keywords=list(prof["selfcheck"]["old_preview_keywords"]),
        chart=dict(px_width=prof["chart"]["px_width"], hwp_width=prof["chart"]["hwp_width"], mode=chart_mode,
                   parts=[p_ for p_, _ in new_parts], manifest=chart_manifest if native else None),
        human_checks=human)
    rep["human_checks"] = human
    for h_ in human:
        if h_["kind"] != "stale_preview":
            rep["warnings"].append("HUMAN CHECK (%s): %s [%s]" % (h_["where"], h_["message"], h_.get("href", "")))

    # ---- write package (mimetype first, stored) -----------------------------
    order = [n for n in names if n in files] + [n for n in files if n not in names]
    order.sort(key=lambda n: (n != "mimetype",))
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w") as zout:
        for nme in order:
            zi = zipfile.ZipInfo(nme, date_time=(1980, 1, 1, 0, 0, 0))
            stored = nme == "mimetype" or nme.startswith("BinData/") or (nme in infos and infos[nme].compress_type == zipfile.ZIP_STORED)
            zi.compress_type = zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED
            zi.external_attr = infos[nme].external_attr if nme in infos else 0
            zout.writestr(zi, files[nme])
    rep["output"] = str(output)
    rep["chart_font"] = font_path
    rep["chart_orientation"] = orientation
    rep["layout"] = layout
    report_path.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("template", type=Path)
    ap.add_argument("roles", type=Path)
    ap.add_argument("content", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--report-title", default=None,
                    help="running title for the footer; without it the template's title stays (warning)")
    ap.add_argument("--charts-dir", type=Path, default=None)
    ap.add_argument("--font", default=None)
    ap.add_argument("--chart-orientation", choices=["template", "source"], default="source",
                    help="source (default): keep the source's bar direction; template: horizontal bars like the template images")
    ap.add_argument("--report", type=Path, default=None)
    ap.add_argument("--layout", choices=["template", "source"], default="source",
                    help="source (default): page breaks only at the source's page boundaries (page_break_hint), "
                         "TOC items on the cover, charts sized so each source page fits; "
                         "template: the template's own pagination rules")
    ap.add_argument("--first-page-number", type=int, default=None,
                    help="page number of the first page (cover); e.g. 61 so that the first body page prints 62")
    ap.add_argument("--chart-height", action="append", default=[], metavar="FIG=PX",
                    help="force the PNG height (px, at the template chart width) of one chart by the number in "
                         "its caption, e.g. 50=680; repeatable. Overrides the page-fit plan: read the "
                         "tight/overflow warnings afterwards")
    ap.add_argument("--drop-spacer", action="append", default=[], metavar="PAGE=caption|chart|both",
                    help="(layout source) remove the blank line before the table caption and/or the chart on this "
                         "source page even when its charts are forced with --chart-height; fit-from-render.py emits it")
    ap.add_argument("--chart-mode", choices=["image", "native"], default="image",
                    help="image (default): charts are PNG pictures in the template's chart block; native: editable Hangul "
                         "chart objects (hp:chart + Chart/chartN.xml) of the same size in the same block")
    a = ap.parse_args(argv)
    try:
        heights = {int(k): int(v) for k, v in (x.split("=", 1) for x in a.chart_height)}
    except ValueError:
        ap.error("--chart-height expects FIG=PX, e.g. 50=680")
    drops = {}
    for x in a.drop_spacer:
        k, _, v = x.partition("=")
        if not k.isdigit() or v not in ("caption", "chart", "both"):
            ap.error("--drop-spacer expects PAGE=caption|chart|both")
        drops[int(k)] = "both" if drops.get(int(k)) not in (None, v) else v
    out_dir = a.output.resolve().parent
    rep = build(a.template, a.roles, a.content, a.output, a.report_title,
                a.charts_dir or out_dir / "charts", a.font, a.chart_orientation,
                a.report or out_dir / "build_report.json", a.layout, a.first_page_number, heights, drops, a.chart_mode)
    print("wrote %s | tables %d, charts %d, est pages %d, new borderFills %d, warnings %d" % (
        a.output, len(rep["tables"]), len(rep["charts"]), rep["est_pages"], len(rep["borderFills_created"]), len(rep["warnings"])))
    for w in rep["warnings"]:
        print("WARNING:", w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
