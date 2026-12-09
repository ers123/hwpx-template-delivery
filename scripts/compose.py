"""Compose a document in the format of a template: clone the template's own paragraphs/tables, fill text.

    compose.py TEMPLATE.hwpx CONTENT.json OUTPUT.hwpx

The role map comes from analyze-template.py (no hand-written roles.json). The first `keep_first`
top-level paragraphs (cover, band, callout, header/footer carriers, secPr) are kept verbatim; the rest is
rebuilt from CONTENT blocks (see extract-content.py). Rules:
  * paragraph/charPr/style IDs are copied from the exemplar, never created;
  * marker prefixes ("□ ", "○ ") follow the exemplar's convention;
  * tables are rebuilt from the exemplar's header cells and per-column body cells; vertical/horizontal
    merges become cellSpan; the caption keeps its automatic number and only the title text changes;
  * every other ZIP part is copied unchanged; line-layout caches (linesegarray) of touched paragraphs are
    dropped so Hangul lays them out again.
Not covered yet (reported as warnings, never silently dropped): multi-run
paragraphs (extra runs are merged into the first text run), nested tables inside cells, multi-section bodies.
"""
import argparse
import copy
import importlib.util
import json
import re
import sys
from collections import Counter
from pathlib import Path
from statistics import median
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parent))
from validate_hwpx import validate  # noqa: E402
from hwpx_parts import strip_cache, sniff as sniff_image, MIME as IMAGE_MIME, is_list_table, list_row_entries, choose_options, _squash, kid, kids, ln, preamble_slots, cell_own_text as cell_text_of, fill_blanks, is_placeholder as placeholder_text, paragraph_fields, wrapper_slots, set_cell_text, set_slot_text, slot_text, table_fields, tags  # noqa: E402
import hwpx_bytes as HB  # noqa: E402
import chart_ml  # noqa: E402
from chapters import Chapters  # noqa: E402
import front_matter as FRONT  # noqa: E402
import fidelity as FID  # noqa: E402
import like_blocks as LB  # noqa: E402

_spec = importlib.util.spec_from_file_location("analyze_template", Path(__file__).resolve().parent / "analyze-template.py")
AT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(AT)

HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
PREFIX = re.compile(r"^(\S)\s+(?=\S)")
DEFAULT_ROLE = {"heading": ["heading_level1", "heading_level2", "heading_level3", "lead_statement"],
                "bullet": ["bullet_body", "sub_bullet", "lead_statement", "note_line"],
                "note": ["note_line", "sub_bullet", "bullet_body"],
                "paragraph": ["bullet_body", "sub_bullet", "lead_statement", "note_line"],
                "spacer": ["spacer_paragraph", "table_spacer"],
                "table": ["data_table", "data_table_wide"]}


def clone_top(el):
    """Copy of a top-level paragraph to use as a new one. A clone must not carry the section definition (secPr: page
    size/orientation/margins, headers) or a column definition: Hancom would start a new section at the copy."""
    c = copy.deepcopy(el)
    for x in [y for y in c.iter() if ln(y) in ("secPr", "colPr")]:      # directly in the run (converted files) or inside an hp:ctrl
        par = x.getparent()
        par.remove(x)
        if ln(par) == "ctrl" and not len(par) and par.getparent() is not None:
            par.getparent().remove(par)
    return c


def set_text(p, text, warnings=None):
    """Put `text` into the paragraph's first text run; other text runs are removed (reported)."""
    runs = kids(p, "run")
    with_t = [r for r in runs if kids(r, "t")]
    first = with_t[0] if with_t else (runs[0] if runs else etree.SubElement(p, "{%s}run" % HP))
    ts = kids(first, "t")
    t0 = ts[0] if ts else etree.SubElement(first, "{%s}t" % HP)
    for c in list(t0):
        t0.remove(c)
    t0.text = text
    for extra in ts[1:]:
        first.remove(extra)
    for r in with_t[1:]:
        if warnings is not None:
            warnings.append("multi-run paragraph: extra text runs merged into the first run")
        for t in kids(r, "t"):
            r.remove(t)
        if not len(r):
            p.remove(r)


def tags_any(el, names):
    return any(next(iter(tags(el, n)), None) is not None for n in names)


class Composer:
    def __init__(self, template):
        self.template = Path(template)
        self.res, self.feats = AT.analyze(template)
        self.doc = AT.Doc(template)
        self.sec_idx = self.res["structure"]["body_section"]
        self.sec_name = self.doc.sections[self.sec_idx]
        self.root = self.doc.trees[self.sec_name]
        self.tops = self.doc.tops_by[self.sec_name]
        self.fe = {(f["sec"], f["i"]): f for f in self.feats}
        self.fe_body = {k: f for k, f in self.fe.items() if k[0] == self.sec_idx}
        self.warnings = []
        self.touched = set()
        self.top_replace = {}      # section name -> [(first, last, new paragraphs)]: top-level lists whose length changed
        self.dirty = set()         # id() of top-level paragraphs changed in place (cover slots, picture slots)
        self.new_bin = []          # (zip name, bytes, manifest id, mime) of pictures added by the content
        self._bin_n = None
        self.kwn = {}              # paraPr id -> id of its "keep with next paragraph" twin (added to header.xml on write)
        self.new_parts = []        # (zip name, bytes) of native chart parts added by the content
        self.part_override = {}    # zip name -> new bytes (existing chart parts whose data was replaced)
        self.used_ids = set()
        for el in self.root.iter():
            v = el.get("id")
            if v and v.isdigit():
                self.used_ids.add(int(v))
        # new ids stay inside the signed 32-bit range (2147483648 etc. are sentinels used by pictures)
        self.next_id = max([v for v in self.used_ids if v < 2 ** 31 - 1] + [1_000_000_000]) + 1
        pg = kid(next(iter(tags(self.root, "pagePr"))), "margin") if list(tags(self.root, "pagePr")) else None
        pp = next(iter(tags(self.root, "pagePr")), None)
        if pp is not None and pg is not None:
            m = {k: int(pg.get(k, "0")) for k in ("top", "bottom", "header", "footer", "left", "right")}
            self.body_h = int(pp.get("height")) - m["top"] - m["bottom"] - m["header"] - m["footer"]
        else:
            self.body_h = 68000

    def fresh(self):
        while self.next_id in self.used_ids:
            self.next_id += 1
        self.used_ids.add(self.next_id)
        return str(self.next_id)

    def est_cell_height(self, text, width, char_id, line_gap=1.7, pad=1000):
        """Rough height of a cell's text (hwpunit): lines from character widths (CJK 1em, others 0.5em)."""
        pt = (self.doc.head.char(char_id) or {}).get("pt") or 10
        em = pt * 100
        avail = max(width - 2 * 510, em)
        lines = 0
        for para in text.split(chr(10)):
            w = sum(em if ord(ch) > 0x2E80 else em * 0.55 for ch in para)
            lines += max(1, -(-int(w) // int(avail)))
        return int(lines * em * line_gap + pad)

    def exemplar(self, block):
        wanted = ([block["role"]] if block.get("role") else []) + DEFAULT_ROLE.get(block["type"], [])
        for r in wanted:
            v = self.res["roles"].get(r)
            if v and v.get("paragraph") is not None:     # style ids are document-global, so the exemplar may sit in any section
                return r, (v["section"], v["paragraph"])
        if block["type"] in ("heading", "bullet", "note", "paragraph"):     # no role found: the template's most common running-text paragraph
            texts = [f for f in self.fe_body.values() if f["kind"] == "text" and len(f["text"]) > 20]
            if texts:
                g = Counter(AT.group_key(f) for f in texts).most_common(1)[0][0]
                f0 = next(f for f in texts if AT.group_key(f) == g)
                self.warnings.append(f"no template role for {block['type']!r}; using the template's most common long paragraph style")
                return "fallback_body", (f0["sec"], f0["i"])
        return None, None

    def top_of(self, key):
        sec, i = key
        return self.doc.tops_by[self.doc.sections[sec]][i]

    def prefix_of(self, idx):
        f = self.fe[idx]
        m = PREFIX.match(f["text"]) if f["marker"] in ("bullet", "box", "arrow", "note", "symbol") else None
        return f["text"][:m.end()] if m else ""

    def text_block(self, b):
        role, idx = self.exemplar(b)
        if idx is None:
            st = self.pick_style(b)
            if st is None:
                self.warnings.append(f"no exemplar or style for {b['type']!r} block; skipped: {str(b.get('text'))[:30]}")
                return None
            self.warnings.append(f"no example paragraph for {b['type']!r}; built from the template style {st[1]!r}")
            p = self.synth_paragraph(st, b.get("text", ""))
            if "page_break" in b:
                p.set("pageBreak", "1" if b["page_break"] else "0")
            return p
        p = clone_top(self.top_of(idx))
        strip_cache(p)
        set_text(p, self.prefix_of(idx) + b.get("text", ""), self.warnings)
        p.set("id", self.fresh())
        if "page_break" in b:
            p.set("pageBreak", "1" if b["page_break"] else "0")
        return p

    def spacer_block(self, b):
        role, idx = self.exemplar(b)
        if idx is None:
            st = self.pick_style({"type": "bullet"})
            return self.synth_paragraph(st, "") if st else None
        p = clone_top(self.top_of(idx)); strip_cache(p); p.set("id", self.fresh())
        return p

    # ---------------------------------------------------------------- styles-only templates
    def style_catalog(self):
        """Named styles of header.xml: [(id, name, paraPrIDRef, charPrIDRef)]."""
        if getattr(self, "_styles", None) is None:
            root = etree.fromstring(self.doc.z.read("Contents/header.xml"))
            self._styles = [(e.get("id"), e.get("name") or "", e.get("paraPrIDRef"), e.get("charPrIDRef"))
                            for e in root.iter() if ln(e) == "style" and e.get("type", "PARA") == "PARA"]
        return self._styles

    def pick_style(self, block):
        """Style for a block when the template shows no example paragraph (blank document with only its style set)."""
        cat = self.style_catalog()
        by_name = {name: st for st in cat for name in [st[1]]}
        if block["type"] == "heading":
            level = int(block.get("level") or (int(str(block["role"])[-1]) if str(block.get("role", "")).startswith("heading_level") else 1))
            for cand in (f"개요 {level}", "제목", "Heading %d" % level, "Outline %d" % level):
                if cand in by_name:
                    return by_name[cand]
            for st in cat:
                if re.search(r"제목|heading|title", st[1], re.I):
                    return st
        for cand in ("본문", "Body", "바탕글", "Normal"):
            if cand in by_name:
                return by_name[cand]
        return cat[0] if cat else None

    def synth_paragraph(self, st, text):
        p = etree.Element("{%s}p" % HP, id=self.fresh(), paraPrIDRef=st[2], styleIDRef=st[0], pageBreak="0", columnBreak="0", merged="0")
        run = etree.SubElement(p, "{%s}run" % HP, charPrIDRef=st[3])
        etree.SubElement(run, "{%s}t" % HP).text = text
        return p

    def plain_border_fill(self):
        """Id of a header borderFill with solid lines on all four sides (for tables of a styles-only template)."""
        root = etree.fromstring(self.doc.z.read("Contents/header.xml"))
        for e in root.iter():
            if ln(e) == "borderFill":
                sides = {ln(c): c.get("type") for c in e if ln(c) in ("leftBorder", "rightBorder", "topBorder", "bottomBorder")}
                if len(sides) == 4 and all(v == "SOLID" for v in sides.values()):
                    return e.get("id")
        return "0"

    def plain_table(self, b):
        """A simple grid table from the template's own body style and a solid-border fill (no table to clone)."""
        rows = b["rows"]
        R, C = len(rows), max(len(r) for r in rows)
        st = self.pick_style({"type": "bullet"})
        bf = self.plain_border_fill()
        tw = self.text_width()
        colw = self.content_widths(rows, b.get("header_rows", 1), C, tw)
        p = etree.Element("{%s}p" % HP, id=self.fresh(), paraPrIDRef=st[2], styleIDRef=st[0], pageBreak="0", columnBreak="0", merged="0")
        run = etree.SubElement(p, "{%s}run" % HP, charPrIDRef=st[3])
        tbl = etree.SubElement(run, "{%s}tbl" % HP, id=self.fresh(), zOrder="0", numberingType="TABLE", textWrap="TOP_AND_BOTTOM", textFlow="BOTH_SIDES",
                               lock="0", dropcapstyle="None", pageBreak="CELL", repeatHeader="1", rowCnt=str(R), colCnt=str(C), cellSpacing="0",
                               borderFillIDRef=bf, noAdjust="0")
        etree.SubElement(tbl, "{%s}sz" % HP, width=str(tw), widthRelTo="ABSOLUTE", height=str(R * 2000), heightRelTo="ABSOLUTE", protect="0")
        etree.SubElement(tbl, "{%s}pos" % HP, treatAsChar="0", affectLSpacing="0", flowWithText="1", allowOverlap="0", holdAnchorAndSO="0",
                         vertRelTo="PARA", horzRelTo="COLUMN", vertAlign="TOP", horzAlign="LEFT", vertOffset="0", horzOffset="0")
        etree.SubElement(tbl, "{%s}outMargin" % HP, left="141", right="141", top="141", bottom="141")
        etree.SubElement(tbl, "{%s}inMargin" % HP, left="510", right="510", top="141", bottom="141")
        for r in range(R):
            tr = etree.SubElement(tbl, "{%s}tr" % HP)
            for c in range(C):
                tc = etree.SubElement(tr, "{%s}tc" % HP, name="", header="1" if r < b.get("header_rows", 1) else "0", hasMargin="0", protect="0",
                                      editable="0", dirty="0", borderFillIDRef=bf)
                sub = etree.SubElement(tc, "{%s}subList" % HP, id="", textDirection="HORIZONTAL", lineWrap="BREAK", vertAlign="CENTER",
                                       linkListIDRef="0", linkListNextIDRef="0", textWidth="0", textHeight="0", hasTextRef="0", hasNumRef="0")
                for line in (rows[r][c] if c < len(rows[r]) else "").split(chr(10)):
                    sub.append(self.synth_paragraph(st, line))
                etree.SubElement(tc, "{%s}cellAddr" % HP, colAddr=str(c), rowAddr=str(r))
                etree.SubElement(tc, "{%s}cellSpan" % HP, colSpan="1", rowSpan="1")
                etree.SubElement(tc, "{%s}cellSz" % HP, width=str(colw[c]), height="2000")
                etree.SubElement(tc, "{%s}cellMargin" % HP, left="0", right="0", top="0", bottom="0")
        etree.SubElement(run, "{%s}t" % HP)
        return p

    # ---------------------------------------------------------------- tables
    @staticmethod
    def content_widths(rows, hdr, C, W):
        """Column widths proportional to the typical text length of the column (min 10 percent of the table)."""
        def weight(c):
            vals = sorted(len(r[c]) for r in rows[hdr:] if c < len(r)) or [1]
            head = max([len(r[c]) for r in rows[:hdr] if c < len(r)] or [0]) * 1.6   # a header must not wrap letter by letter
            return max(4.0, min(40.0, max(vals[len(vals) // 2], head) + 3))
        wt = [weight(c) for c in range(C)]
        raw = [max(0.12, w / sum(wt)) for w in wt]
        tot = sum(raw)
        out = {c: int(W * raw[c] / tot) for c in range(C)}
        out[C - 1] += W - sum(out.values())
        return out

    def table_block(self, b):
        role, idx = self.exemplar({"type": "table", "role": b.get("role")})
        if idx is None:
            self.warnings.append("template has no data table to clone")
            return None
        p = clone_top(self.top_of(idx)); strip_cache(p)
        tbl = next(iter(tags(p, "tbl")))
        old_trs = kids(tbl, "tr")
        pos = {}
        for tr in old_trs:
            for tc in kids(tr, "tc"):
                a, s, z = kid(tc, "cellAddr"), kid(tc, "cellSpan"), kid(tc, "cellSz")
                pos[(int(a.get("rowAddr")), int(a.get("colAddr")))] = (tc, int(s.get("rowSpan")), int(s.get("colSpan")), int(z.get("width")), int(z.get("height")))
        C_old = int(tbl.get("colCnt"))
        header_old = sorted({r for tr in old_trs for r in [int(kid(kids(tr, "tc")[0], "cellAddr").get("rowAddr"))] if all(t.get("header") == "1" for t in kids(tr, "tc"))})
        hdr_rows_old = len(header_old) or 1
        # column widths from the first row
        colw = {c: v[3] for (r, c), v in pos.items() if r == 0 and v[2] == 1}
        # header prototypes per (header row, col)
        hproto = {(r, c): v for (r, c), v in pos.items() if r < hdr_rows_old}
        # body prototypes per col: most common (borderFill, paraPr, charPr) among non-header cells
        body_by_col = {}
        for (r, c), v in pos.items():
            if r >= hdr_rows_old:
                tc = v[0]
                sig = (tc.get("borderFillIDRef"), next(iter(tags(tc, "p"))).get("paraPrIDRef"),
                       (next(iter(tags(tc, "run")), None) is not None and next(iter(tags(tc, "run"))).get("charPrIDRef")))
                body_by_col.setdefault(c, []).append((sig, v))
        bproto = {}
        for c, lst in body_by_col.items():
            top = Counter(sig for sig, _ in lst).most_common(1)[0][0]
            bproto[c] = next(v for sig, v in lst if sig == top)
        unit_h = int(median(v[4] for (r, c), v in pos.items() if r >= hdr_rows_old and v[1] == 1)) if any(
            r >= hdr_rows_old and v[1] == 1 for (r, c), v in pos.items()) else 2000
        header_h = int(median(v[4] for v in hproto.values())) if hproto else unit_h

        rows, merges = b["rows"], b.get("merges", [])
        hdr_rows = hdr_rows_given = b.get("header_rows", 1)
        R, C = len(rows), max(len(r) for r in rows)
        if C != C_old:
            self.warnings.append(f"table has {C} columns but the exemplar has {C_old}; columns are mapped by position and the exemplar's total width is re-divided")
            W = sum(colw.get(c, 0) for c in range(C_old)) or sum(colw.values())
            if W < 0.6 * self.text_width():
                W = self.text_width()                    # a small form-field table as exemplar: use the full text width
            colw = self.content_widths(rows, hdr_rows_given, C, W)
        else:
            W = sum(colw.get(c, 0) for c in range(C))
            def avg_len(c):
                vals = [len(r[c]) for r in rows[hdr_rows_given:] if c < len(r)] or [0]
                return sum(vals) / len(vals)
            if W and any(colw.get(c, 0) < 0.12 * W and avg_len(c) > 6 for c in range(C)):
                colw = self.content_widths(rows, hdr_rows_given, C, max(W, int(0.6 * self.text_width())) if W < 0.6 * self.text_width() else W)
                self.warnings.append("exemplar column widths do not fit the new text; widths were set from the content")
        span = {(m["r"], m["c"]): (m.get("rowspan", 1), m.get("colspan", 1)) for m in merges}
        covered = set()
        for (r, c), (rs, cs) in span.items():
            for rr in range(r, r + rs):
                for cc in range(c, c + cs):
                    if (rr, cc) != (r, c):
                        covered.add((rr, cc))
        for tr in old_trs:
            tbl.remove(tr)
        given = b.get("row_heights")          # optional stored geometry (self-reproduction / exact copies)
        if given is not None and len(given) != R:
            self.warnings.append("row_heights length differs from rows; ignored")
            given = None
        rh = [(given[r] if given else (header_h if r < hdr_rows else unit_h)) for r in range(R)]
        total_h = sum(rh)
        for r in range(R):
            tr = etree.SubElement(tbl, "{%s}tr" % HP)
            is_hdr = r < hdr_rows
            row_h = rh[r]
            for c in range(C):
                if (r, c) in covered:
                    continue
                rs, cs = span.get((r, c), (1, 1))
                if is_hdr:
                    key = (min(r, hdr_rows_old - 1), min(c, C_old - 1))
                    proto = hproto.get(key) or next(iter(hproto.values()))
                else:
                    proto = bproto.get(min(c, max(bproto))) or next(iter(bproto.values()))
                tc = copy.deepcopy(proto[0])
                a, s, z = kid(tc, "cellAddr"), kid(tc, "cellSpan"), kid(tc, "cellSz")
                a.set("rowAddr", str(r)); a.set("colAddr", str(c))
                s.set("rowSpan", str(rs)); s.set("colSpan", str(cs))
                width = sum(colw.get(cc, proto[3]) for cc in range(c, c + cs))
                z.set("width", str(width)); z.set("height", str(sum(rh[r:r + rs])))
                # text: one paragraph per line, cloned from the prototype's first paragraph
                sub = kid(tc, "subList")
                ps = kids(sub, "p")
                base = ps[0]
                for extra in ps[1:]:
                    sub.remove(extra)
                lines = (rows[r][c] if c < len(rows[r]) else "").split("\n")
                base.getparent().remove(base)
                for ln_ in lines:
                    q = copy.deepcopy(base); strip_cache(q)
                    set_text(q, ln_, self.warnings)
                    sub.append(q)
                tr.append(tc)
        # a table that cannot fit on one page must be allowed to break between rows, and then repeat its header
        est = 0
        for r in range(R):
            row_est = rh[r]
            for c in range(C):
                if (r, c) in covered:
                    continue
                rs, cs = span.get((r, c), (1, 1))
                proto = (hproto.get((min(r, hdr_rows_old - 1), min(c, C_old - 1))) if r < hdr_rows else bproto.get(min(c, max(bproto)))) or next(iter(bproto.values()))
                cid = next(iter(tags(proto[0], "run")), None)
                cid = cid.get("charPrIDRef") if cid is not None else None
                w = sum(colw.get(cc, proto[3]) for cc in range(c, c + cs))
                row_est = max(row_est, self.est_cell_height(rows[r][c] if c < len(rows[r]) else "", w, cid) // rs)
            est += row_est
        if est > self.body_h * 0.95 and tbl.get("pageBreak") != "CELL":
            tbl.set("pageBreak", "CELL")
            self.warnings.append(f"table of ~{est} hwpunit exceeds a page: pageBreak set to CELL (header row repeats)")
        if est > self.body_h * 0.95:
            tbl.set("repeatHeader", "1" if hdr_rows else "0")
            pos_el = kid(tbl, "pos")
            if pos_el is not None and pos_el.get("treatAsChar") == "1":   # an inline table can never split across pages
                pos_el.set("treatAsChar", "0")
                pos_el.set("flowWithText", "1")
                self.warnings.append("long table: treatAsChar turned off so that it can flow over pages")
        tbl.set("rowCnt", str(R)); tbl.set("colCnt", str(C))
        sz = kid(tbl, "sz")
        if sz is not None:
            sz.set("height", str(total_h))
            sz.set("width", str(sum(colw.get(c, 0) for c in range(C)) or int(sz.get("width"))))
        tbl.set("id", self.fresh())
        cap = kid(tbl, "caption")
        if cap is not None and b.get("caption") is not None:
            ts = tags(cap, "t")
            if ts:
                orig = ts[-1].text or ""
                lead = re.match(r"^[\s>\]\)\.:]*", orig).group(0)
                ts[-1].text = lead + b["caption"]
        elif b.get("caption"):
            self.warnings.append("caption given but the exemplar table has no hp:caption; caption written as a line above the table")
            self._caption_line = b["caption"]
        p.set("id", self.fresh())
        if "page_break" in b:
            p.set("pageBreak", "1" if b["page_break"] else "0")
        return p

    def mark_dirty(self, el):
        """Remember the top-level paragraph that contains `el`: only such paragraphs are re-serialised."""
        if el.getparent() is None:                          # the section root: nothing to mark
            return
        while el.getparent() is not None and el.getparent().getparent() is not None:
            el = el.getparent()
        self.dirty.add(id(el))

    def section_bytes(self, name, keep=None, new=()):
        """Original bytes of a section with only the changed top-level paragraphs replaced.
        keep=None: replace dirty paragraphs only. keep=N: also replace everything from paragraph N on by `new`."""
        data = self.doc.z.read(name)
        root = HB.scan(data)
        spans = [c for c in root.children if c.local == b"p"]
        tops = self.doc.tops_by[name]
        if name in self.doc.wrapper:                         # body lives in a 1x1 layout cell: edit the cell, rewrite its outer paragraph
            outer, sub = self.doc.wrapper[name]
            if keep is not None:
                flat = lambda ps: [re.sub(rb"<(?:\w+:)?linesegarray>.*?</(?:\w+:)?linesegarray>", b"", etree.tostring(q, method="c14n", exclusive=True), flags=re.S) for q in ps]
                grew = flat(kids(sub, "p")[keep:]) != flat(new)           # the same content needs no change to the layout table
                for q in kids(sub, "p")[keep:]:
                    sub.remove(q)
                for e in new:
                    sub.append(e)
                if grew:
                    tbl = next(iter(tags(outer, "tbl")))
                    tbl.set("pageBreak", "CELL")             # a letter longer than its sample must flow over pages
                    pos = kid(tbl, "pos")                    # ...and an inline (treatAsChar) table cannot break across pages
                    if pos is not None:
                        pos.set("treatAsChar", "0")
                self.dirty.add(id(outer))
                keep = None
            tops = kids(self.doc.trees[name], "p")
        if len(spans) != len(tops):
            raise ValueError(f"{name}: byte scan found {len(spans)} paragraphs, parser {len(tops)}")
        ns = HB.root_namespaces(data, root)

        def ser(el):
            return HB.strip_redundant_ns(etree.tostring(el, encoding="UTF-8", with_tail=False), ns)

        limit = len(tops) if keep is None else keep
        ranges = self.top_replace.get(name, [])
        repl = [(sp.start, sp.end, ser(t)) for i, (sp, t) in enumerate(list(zip(spans, tops))[:limit])
                if id(t) in self.dirty and not any(a <= i <= b for a, b, _ in ranges)]
        for a, b, paras in ranges:
            repl.append((spans[a].start, spans[b].end, b"".join(ser(e) for e in paras)))
        if keep is not None:
            blob = b"".join(ser(e) for e in new)
            if keep < len(spans):
                repl.append((spans[keep].start, spans[-1].end, blob))
            else:
                repl.append((root.close_start, root.close_start, blob))
        return HB.splice(data, repl)

    # ---------------------------------------------------------------- table of contents
    def toc_entries(self, tops):
        """Entry paragraphs of a static TOC: an hp:t holding "title<hp:tab/> page". -> [(p, t, tab)] in document order."""
        out = []
        for top in tops:
            for t in tags(top, "t"):
                tab = next((c for c in t if ln(c) == "tab"), None)
                if tab is None:
                    continue
                q = t.getparent()
                while q is not None and ln(q) != "p":
                    q = q.getparent()
                if re.fullmatch(r"\s*\d+\s*", tab.tail or ""):
                    out.append((q, t, tab))
                else:                                      # "title <tab> " followed by a run that holds only the number
                    ts = list(tags(q, "t"))
                    k = ts.index(t)
                    nxt = ts[k + 1] if k + 1 < len(ts) else None
                    if nxt is not None and not len(nxt) and re.fullmatch(r"\s*\d+\s*", nxt.text or "") and not (tab.tail or "").strip():
                        out.append((q, t, tab))
        return out

    @staticmethod
    def toc_number_node(q, t, tab):
        """(element, 'tail'|'text') holding the page number of an entry found by toc_entries."""
        if re.fullmatch(r"\s*\d+\s*", tab.tail or ""):
            return tab, "tail"
        ts = list(tags(q, "t"))
        return ts[ts.index(t) + 1], "text"

    def rebuild_toc(self, blocks, keep, pages=None, depth_limit=False):
        """Replace the entries of the template's table of contents by the headings of the new content.
        Level k heading -> the k-th paragraph style that appears among the template's entries. Page numbers come from
        `pages` ({title: number}) or are placeholders ("0") until update-toc.py fills them from a render."""
        sec, front, found = self.sec_name, self.tops[:keep], self.toc_entries(self.tops[:keep])
        for name in self.doc.sections:                      # cover / contents are often a section of their own
            if found:
                break
            if name != self.sec_name:
                sec, front = name, self.doc.tops_by[name]
                found = self.toc_entries(front)
        if not found:
            return False
        tops, root = self.doc.tops_by[sec], self.doc.trees[sec]
        styles, order = {}, []
        for q, t, tab in found:
            key = (q.get("paraPrIDRef"), next(iter(kids(q, "run"))).get("charPrIDRef"))
            if key not in styles:
                styles[key] = (q, t, tab)
                order.append(key)
        heads = [(b["text"], max(1, int(b.get("level") or (int(b["role"][-1]) if str(b.get("role", "")).startswith("heading_level") else 1))))
                 for b in blocks if b["type"] == "heading"]
        if depth_limit:                                    # outline templates: list only as deep as the template's contents does
            heads = [h for h in heads if h[1] <= len(order)]
        if not heads:
            return False
        # blank paragraph directly before a first-level entry = group separator of the template
        spacer, first_key = None, order[0]
        for q, t, tab in found:
            prev = q.getprevious()
            key = (q.get("paraPrIDRef"), next(iter(kids(q, "run"))).get("charPrIDRef"))
            plain = prev is not None and prev.get("pageBreak") != "1" and not any(
                tags(prev, tag) and list(tags(prev, tag)) for tag in ("ctrl", "secPr", "tbl", "pic", "rect", "container"))   # never clone page-number restarts etc.
            if key == first_key and plain and ln(prev) == "p" and not "".join(prev.itertext()).strip():
                spacer = prev
                break
        home = found[0][0].getparent()                    # all new entries go into the cell/list of the first entry
        pos = list(home).index(found[0][0])
        blank_src = spacer if spacer is not None else found[0][0]
        self.mark_dirty(home)
        in_home = [list(home).index(q) for q, _, _ in found if q.getparent() is home]
        for c in list(home)[min(in_home):max(in_home) + 1]:   # separators and divider lines between the old entries go too
            if ln(c) == "p" and c is not spacer:
                home.remove(c)
        pos = min(in_home)
        parents = {q.getparent() for q, _, _ in found if q.getparent() is not None} | {home}
        for q, t, tab in found:                            # remove the old entries
            par = q.getparent()
            if par is None:                                # already removed with the range between the entries
                continue
            self.mark_dirty(par)
            par.remove(q)
        for par in parents:
            if not [c for c in par if ln(c) == "p"]:       # a cell must keep at least one (blank) paragraph
                blank = copy.deepcopy(blank_src)
                strip_cache(blank)
                for tt in tags(blank, "t"):
                    for c in list(tt):
                        tt.remove(c)
                    tt.text = ""
                par.append(blank)
        new = []
        for i, (title, level) in enumerate(heads):
            key = order[min(level, len(order)) - 1]
            q0, t0, tab0 = styles[key]
            q = copy.deepcopy(q0)
            strip_cache(q)
            t = next(x for x in tags(q, "t") if any(ln(c) == "tab" for c in x))
            tab = next(c for c in t if ln(c) == "tab")
            # text pieces before the tab (numbering runs, title run): the title goes into the last one, the rest is cleared
            pieces = []
            for x in tags(q, "t"):
                pieces.append(x)
                if x is t:
                    break
            label_old = "".join((x.text or "") if x is t else slot_text(x) for x in pieces)
            lead = re.match(r"^\s*", label_old).group(0)
            holder = t if (t.text or "").strip() else pieces[-1]
            for x in pieces:
                if x is not holder:
                    x.text = ""
            holder.text = lead + title
            node, kind = self.toc_number_node(q, t, tab)
            page = str((pages or {}).get(title, 0))
            if kind == "tail":
                node.tail = re.sub(r"\d+", page, node.tail, count=1)
            else:
                node.text = re.sub(r"\d+", page, node.text, count=1)
            q.set("id", self.fresh())
            if spacer is not None and key == first_key and i > 0:
                sp = copy.deepcopy(spacer)
                strip_cache(sp)
                sp.set("id", self.fresh())
                new.append(sp)
            new.append(q)
        for k, el in enumerate(new):
            home.insert(pos + k, el)
        if home is root:                                   # entries are paragraphs of the section: replace that range of the part
            idx = [tops.index(q) for q, _, _ in found if q in tops]
            self.top_replace.setdefault(sec, []).append((min(idx), max(idx), new))
        if sec != self.sec_name:
            self.touched.add(sec)
        self.mark_dirty(home)                              # only the TOC's host paragraph is re-serialised
        self.warnings.append("table of contents rebuilt from the headings; page numbers are placeholders until update-toc.py runs"
                             if not pages else "table of contents rebuilt from the headings")
        return True

    def caption_list_tables(self, keep):
        """Front-matter tables that list the tables / figures. -> [(section, tbl, {tr index: [(cell index, kind, number)]})]"""
        out = []
        scopes = [(self.sec_name, self.tops[:keep])] + [(n, self.doc.tops_by[n]) for n in self.doc.sections if n != self.sec_name]
        for name, tops in scopes:
            for top in tops:
                for tbl in tags(top, "tbl"):
                    rows = {}
                    for k, tr in enumerate(kids(tbl, "tr")):
                        hit = list_row_entries([cell_text_of(c) for c in kids(tr, "tc")])
                        if hit:
                            rows[k] = hit
                    n = sum(len(v) for v in rows.values())
                    if n and is_list_table("".join("".join(x.itertext()) for x in tags(tbl, "t")), n):
                        out.append((name, tbl, rows))
        return out

    @staticmethod
    def set_cell_line(tc, value):
        ts = [t for t in tags(tc, "t")]
        if not ts:
            return
        holder = next((t for t in ts if slot_text(t).strip()), ts[0])
        for t in ts:
            set_slot_text(t, value if t is holder else "")
        for p in tags(tc, "p"):
            strip_cache(p)

    def number_figure_captions(self, content, keep):
        """A template with a list of figures expects numbered figure captions: write "<그림 N> title" on chart and picture
        captions that carry no number of their own (tables are numbered by the template's table caption)."""
        kinds = {kind for _, _, rows in self.caption_list_tables(keep) for hit in rows.values() for _, kind, _ in hit}
        label = next((k for k in ("그림", "사진", "Figure") if k in kinds), None)
        if label is None:
            return content
        blocks, n = [], 0
        for b in content["blocks"]:
            if b["type"] in ("chart", "picture") and b.get("caption"):
                n += 1
                if not re.match(r"^\s*[<\[]?\s*(?:그림|사진|도|Figure)\s*\d+", b["caption"]):
                    b = dict(b, caption=f"<{label} {n}> {b['caption']}")
            blocks.append(b)
        return dict(content, blocks=blocks)

    def rebuild_caption_lists(self, blocks, keep, pages=None):
        """Rewrite the template's table-shaped lists of tables and figures from the captions of the new content.
        Slots are refilled in the order of their old numbers (so two-column and continued lists keep their reading order);
        unused slots are emptied, then empty rows and emptied continuation tables are removed. Page numbers come from
        `pages` ({caption: page}) or are "0" until update-toc.py fills them from a render."""
        found = self.caption_list_tables(keep)
        if not found:
            return False
        lead = re.compile(r"^\s*[<\[]?\s*(?:표|그림|사진|도표|Table|Figure)\s*\d+\s*[>\]]?\s*[.:]?\s*")
        table_caps = [lead.sub("", b["caption"]).strip() for b in blocks if b["type"] == "table" and b.get("caption")]
        figure_caps = [lead.sub("", b["caption"]).strip() for b in blocks if b["type"] in ("chart", "picture") and b.get("caption")]
        slots = {}
        for si, (name, tbl, rows) in enumerate(found):
            trs = kids(tbl, "tr")
            for k, hit in rows.items():
                for i, kind, num in hit:
                    slots.setdefault(kind, []).append((num, si, k, kids(trs[k], "tc")[i:i + 3]))
        used_rows, emptied_rows, filled = set(), set(), {}
        for kind, group in slots.items():
            caps = table_caps if kind in ("표", "Table", "도표") else figure_caps
            group.sort(key=lambda x: x[0])
            for n, (_, si, k, (lc, tc, pc)) in enumerate(group):
                if n < len(caps):
                    old_page = cell_text_of(pc).strip()
                    page = str((pages or {}).get(caps[n], 0)) + ("." if old_page.endswith(".") else "")
                    self.set_cell_line(lc, f"{kind} {n + 1}")
                    self.set_cell_line(tc, caps[n])
                    self.set_cell_line(pc, page)
                    used_rows.add((si, k))
                    filled[si] = filled.get(si, 0) + 1
                else:
                    for c in (lc, tc, pc):
                        self.set_cell_line(c, "")
                    emptied_rows.add((si, k))
            if len(caps) > len(group):
                self.warnings.append(f"list of {kind}: {len(caps)} captions but the template's list has {len(group)} lines; "
                                     f"the last {len(caps) - len(group)} are not listed")
            else:
                self.warnings.append(f"list of {kind} rebuilt: {len(caps)} entries" + ("" if pages else " (page numbers are placeholders until update-toc.py runs)"))
        seen_kinds = set()
        for si, (name, tbl, rows) in enumerate(found):
            kinds = {kind for hit in rows.values() for _, kind, _ in hit}
            drop_table = not filled.get(si) and kinds <= seen_kinds       # an emptied continuation of a list goes entirely
            seen_kinds |= kinds
            host = tbl.getparent()                               # the paragraph that carries the table
            while ln(host) != "p":
                host = host.getparent()
            self.mark_dirty(host)
            if drop_table:
                tbl.getparent().remove(tbl)
                if not tags(host, "tbl") or not list(tags(host, "tbl")):
                    if not "".join("".join(x.itertext()) for x in tags(host, "t")).strip():
                        host.set("pageBreak", "0")                   # nothing left to start a page for
            else:
                self.drop_rows(tbl, sorted(k for s_, k in emptied_rows - used_rows if s_ == si))
            strip_cache(host)                                        # its line cache counts the objects: stale cache = file refused
            if name != self.sec_name:
                self.touched.add(name)
        return True

    def drop_rows(self, tbl, indexes):
        """Remove blank rows from a table (rows without merged cells only), renumbering rows and shrinking the height."""
        trs = kids(tbl, "tr")
        gone = []
        for k in indexes:
            tr = trs[k]
            tcs = kids(tr, "tc")
            if any(cell_text_of(c).strip() for c in tcs):
                continue
            if any(kid(c, "cellSpan") is not None and int(kid(c, "cellSpan").get("rowSpan", "1")) > 1 for c in tcs):
                continue
            row = int(kid(tcs[0], "cellAddr").get("rowAddr"))
            crossed = any(int(kid(c, "cellAddr").get("rowAddr")) < row < int(kid(c, "cellAddr").get("rowAddr")) + int(kid(c, "cellSpan").get("rowSpan", "1"))
                          for t in trs for c in kids(t, "tc") if kid(c, "cellSpan") is not None)
            if not crossed:
                gone.append((row, tr, min(int(kid(c, "cellSz").get("height")) for c in tcs)))
        if not gone:
            return
        for _, tr, _ in gone:
            tbl.remove(tr)
        removed = sorted(r for r, _, _ in gone)
        for tr in kids(tbl, "tr"):
            for c in kids(tr, "tc"):
                a = kid(c, "cellAddr")
                r = int(a.get("rowAddr"))
                a.set("rowAddr", str(r - sum(1 for x in removed if x < r)))
        tbl.set("rowCnt", str(int(tbl.get("rowCnt")) - len(gone)))
        sz = kid(tbl, "sz")
        if sz is not None:
            sz.set("height", str(max(1000, int(sz.get("height")) - sum(h for _, _, h in gone))))

    def front_list_replaced(self, name, old, parent, new):
        """A front-matter list written directly in a section changes the number of top-level paragraphs."""
        if parent is self.doc.trees[name]:
            tops = self.doc.tops_by[name]
            self.top_replace.setdefault(name, []).append((tops.index(old[0]), tops.index(old[-1]), new))

    # ---------------------------------------------------------------- front matter slots
    def apply_slots(self, slots, keep):
        """slots: [{"id": "s3", "text": ...}] or {"s3": ...}, or by old text [{"old": "...", "text": ...}]."""
        if not slots:
            return
        if isinstance(slots, dict):
            slots = [{"id": k, "text": v} for k, v in slots.items()]
        found = preamble_slots(self.tops[:keep])
        if self.sec_name in self.doc.wrapper:                 # the wrapper's header grid (outside the body cell) is front matter too
            found += wrapper_slots(*self.doc.wrapper[self.sec_name], start=len(found))
        by_id = dict(found)
        owner = {}
        for k, name in enumerate(self.doc.sections):          # front/back sections other than the body: ids "x<k>.s<n>"
            if k != self.sec_idx:
                for i, t in preamble_slots(self.doc.tops_by[name]):
                    by_id[f"x{k}.{i}"] = t
                    found.append((f"x{k}.{i}", t))
                    owner[t] = name
        for sl in slots:
            if "id" in sl:
                targets = [by_id[sl["id"]]] if sl["id"] in by_id else []
            else:
                targets = [t for _, t in found if slot_text(t).strip() == sl["old"].strip()] or                           [t for _, t in found if sl["old"] in slot_text(t)]
            if not targets:
                self.warnings.append(f"slot {sl.get('id') or sl.get('old')!r} not found in the front matter; skipped")
                continue
            for t in targets:
                old = slot_text(t)
                if old == sl["text"]:
                    continue
                if len(sl["text"]) > 1.4 * len(old.strip()) + 4:
                    self.warnings.append(f"slot text {sl['text'][:20]!r} is much longer than the original {old.strip()[:20]!r}; the box may overflow")
                partial = "old" in sl and sl["old"].strip() != old.strip()
                if t in owner:
                    self.touched.add(owner[t])
                set_slot_text(t, old.replace(sl["old"], sl["text"]) if partial else sl["text"])
                q = t.getparent()
                while q is not None and ln(q) != "p":
                    q = q.getparent()
                if q is not None:
                    strip_cache(q)
                self.mark_dirty(t)

    def apply_tables(self, specs, keep):
        """Fill the repeating rows of a form table (line items of a quotation, education/career rows of a resume).
        specs: [{"match": "text inside the table", "rows": [[...], ...], "header_rows": n (optional)}]
        Data rows = the blank rows directly below the header (the row holding `match`, or `header_rows`); more values than
        blank rows -> the last blank row is cloned; a closing row with text (합계/계) is left where it is."""
        for spec in specs or []:
            tl = lambda t: "".join("".join(x.itertext()) for x in tags(t, "t"))
            cands = [t for top in self.tops[:keep] for t in tags(top, "tbl") if spec["match"] in tl(t)]
            if not cands:
                self.warnings.append(f"table containing {spec['match']!r} not found among the kept front matter; skipped")
                continue
            tbl = min(cands, key=lambda t: len(tags(t, "tbl")) * 10 ** 6 + len(tl(t)))
            trs = kids(tbl, "tr")
            if spec.get("header_rows") is not None:
                start = int(spec["header_rows"])
            else:
                hit = [i for i, tr in enumerate(trs) if spec["match"] in tl(tr)]
                start = (max(hit) + 1) if hit else 1

            def blank_row(tr):
                tcs = kids(tr, "tc")
                if any(re.sub(r"\s+", "", cell_text_of(c)) in ("계", "합계", "소계", "총계", "총합계", "비고", "특이사항", "합") for c in tcs):
                    return False                                      # a closing row is not a data row
                return bool(tcs) and all(not (kid(c, "cellSpan") is not None and int(kid(c, "cellSpan").get("rowSpan", "1")) > 1) for c in tcs)                     and any(not cell_text_of(c).strip() or placeholder_text(cell_text_of(c)) for c in tcs)                     and all(not cell_text_of(c).strip() or placeholder_text(cell_text_of(c)) or len(cell_text_of(c).strip()) <= 3
                            or re.search(r"X{2,}|0{2,}|OO|○○|\d\.\s*[0O]{2}", cell_text_of(c)) for c in tcs)
            data = []
            for tr in trs[start:]:
                if blank_row(tr):
                    data.append(tr)
                else:
                    break
            if not data:
                self.warnings.append(f"table {spec['match']!r}: no blank data rows below the header; skipped")
                continue
            rows = spec["rows"]
            for _ in range(max(0, len(rows) - len(data))):                  # grow: clone the last blank row
                new = copy.deepcopy(data[-1])
                for x in new.iter():
                    if x.get("id") is not None and x.get("id").isdigit() and ln(x) in ("p", "tbl", "pic"):
                        x.set("id", self.fresh())
                    if ln(x) == "linesegarray":
                        pass
                tbl.insert(tbl.index(data[-1]) + 1, new)
                data.append(new)
            for i, tr in enumerate(kids(tbl, "tr")):
                for tc in kids(tr, "tc"):
                    kid(tc, "cellAddr").set("rowAddr", str(i))
            tbl.set("rowCnt", str(len(kids(tbl, "tr"))))
            for tr, vals in zip(data, rows):
                tcs = kids(tr, "tc")
                if len(vals) > len(tcs):
                    self.warnings.append(f"table {spec['match']!r}: a row has {len(vals)} values for {len(tcs)} cells; extra values ignored")
                for tc, v in zip(tcs, vals):
                    if v is None:
                        continue
                    p = set_cell_text(tc, str(v))
                    strip_cache(p)
                    self.plain_style_for_hint(tc, p)
            for tr in data:
                strip_cache(tr)
            if spec.get("total"):
                self.fill_total(tbl, data, rows, spec["total"])
            self.mark_dirty(tbl)

    def fill_total(self, tbl, data, rows, total):
        """Sum numeric columns of the filled rows into the closing row: total = {"row_match": "합계", "cols": [4, 5]}.
        Numbers are read with thousands separators removed; the result is written with separators (exact decimal arithmetic)."""
        from decimal import Decimal, InvalidOperation
        trs = kids(tbl, "tr")
        after = trs[trs.index(data[-1]) + 1:]
        close = next((tr for tr in after if total.get("row_match", "") in "".join("".join(x.itertext()) for x in tags(tr, "t"))), None)
        if close is None:
            self.warnings.append(f"total row containing {total.get('row_match')!r} not found; totals not written")
            return
        for col in total["cols"]:
            acc, ok = Decimal(0), True
            for vals in rows:
                if col < len(vals) and str(vals[col]).strip():
                    try:
                        acc += Decimal(str(vals[col]).replace(",", "").replace("원", "").strip())
                    except InvalidOperation:
                        ok = False
            if not ok:
                self.warnings.append(f"total column {col}: a value is not a number; the sum skips it")
            tgt = next((tc for tc in kids(close, "tc") if int(kid(tc, "cellAddr").get("colAddr")) == col), None)
            if tgt is None:
                self.warnings.append(f"total column {col}: the closing row has no cell at that column")
                continue
            q = set_cell_text(tgt, f"{acc:,.0f}" if acc == acc.to_integral() else f"{acc:,}")
            strip_cache(q)

    def plain_style_for_hint(self, tc, p):
        """A guide-text cell ("click here to ...") is often red/italic; typed content should look like the form's
        ordinary values: take the character style of a plain (black, upright) value cell of the same table column."""
        def plain(cid):
            c = self.doc.head.char(cid) or {}
            col = (c.get("color") or "#000000").lstrip("#")
            red = len(col) == 6 and col.isalnum() and int(col[0:2], 16) > 160 and int(col[2:4], 16) < 100 and int(col[4:6], 16) < 100
            return not c.get("italic") and not red
        runs = [r for r in kids(p, "run") if kids(r, "t")]
        if not runs or plain(runs[0].get("charPrIDRef")):
            return
        tbl = tc
        while tbl is not None and ln(tbl) != "tbl":
            tbl = tbl.getparent()
        if tbl is None:
            return
        col = kid(tc, "cellAddr").get("colAddr")
        best = None
        for other in tags(tbl, "tc"):
            if other is tc or kid(other, "cellAddr").get("colAddr") != col:
                continue
            sub = kid(other, "subList")
            for q in (kids(sub, "p") if sub is not None else []):
                for r in kids(q, "run"):
                    if kids(r, "t") and plain(r.get("charPrIDRef")):
                        best = best or r.get("charPrIDRef")
        if best:
            for r in runs:
                r.set("charPrIDRef", best)

    def apply_fields(self, fields, keep):
        """Fill the blanks of the kept form tables. fields: {"f4.0.1.1": "text"} or [{"id"|"label": ..., "text": ...}];
        a label may carry "#n" to pick the n-th blank with that label (1-based). Unknown ids/labels are warned about."""
        if not fields:
            return
        if isinstance(fields, dict):
            fields = [{"id" if k.startswith("f") and k[1:2].isdigit() else "label": k, "text": v} if not isinstance(v, list)
                      else {"id" if k.startswith("f") and k[1:2].isdigit() else "label": k, "blanks": v} for k, v in fields.items()]
        found = table_fields(self.tops[:keep]) + paragraph_fields(self.tops[:keep])
        by_id = {f["id"]: f for f in found}
        used = set()
        squash = _squash
        for fl in fields:
            if isinstance(fl.get("blanks"), int) and "choose" not in fl:      # as extracted (a count of blanks): nothing to fill
                continue
            tgt = None
            if "id" in fl:
                tgt = by_id.get(fl["id"])
            else:
                label, _, nth = fl["label"].partition("#")
                want = [squash(x) for x in label.split("|") if x.strip()]
                def hit(f, loose):
                    names = [squash(f["label"]), squash(f.get("head", ""))]
                    if len(want) == 2:                      # "row label|column label"
                        return bool(want[0] and want[1]) and want[0] in names[0] and want[1] in names[1] if loose else (want[0] == names[0] and want[1] == names[1])
                    return any(w == n if not loose else (w in n and n) for w in want for n in names)
                same = [f for f in found if hit(f, False) and f["id"] not in used] or [f for f in found if hit(f, True) and f["id"] not in used]
                if same:
                    tgt = same[int(nth) - 1] if nth.isdigit() and int(nth) <= len(same) else same[0]
            if tgt is None:
                import difflib
                pool = sorted({f["label"] for f in found if f["label"]})
                near = difflib.get_close_matches(str(fl.get("label", fl.get("id", ""))).partition("#")[0].partition("|")[0], pool, n=3, cutoff=0.4)
                self.warnings.append(f"field {fl.get('id') or fl.get('label')!r} not found among the form blanks; skipped" + (f" (similar labels: {', '.join(near)})" if near else ""))
                continue
            used.add(tgt["id"])
            if "choose" in fl:
                node = tgt.get("tc") if tgt.get("tc") is not None else tgt["p"]
                p, n = choose_options(node, fl["choose"])
                if not n:
                    self.warnings.append(f"field {tgt['label'][:16]!r}: no option matches {fl['choose']!r}" + (f" (options: {', '.join(tgt['choices'])})" if tgt.get("choices") else " (the field has no checkbox options)"))
                if p is not None:
                    strip_cache(p)
                    self.mark_dirty(node)
                if "blanks" not in fl and "text" not in fl:
                    continue
            if "blanks" in fl:
                node = tgt.get("tc") if tgt.get("tc") is not None else tgt["p"]
                p = fill_blanks(node, [str(v) for v in fl["blanks"]])
                if p is None:
                    self.warnings.append(f"field {tgt['label'][:16]!r}: no inline blank (parentheses/underscores) to fill")
                else:
                    if len(fl["blanks"]) > tgt.get("blanks", 0):
                        self.warnings.append(f"field {tgt['label'][:16]!r}: {len(fl['blanks'])} values for {tgt.get('blanks', 0)} blanks; extra values ignored")
                    strip_cache(p)
                    self.mark_dirty(node)
                continue
            if tgt.get("tc") is None:
                self.warnings.append(f"field {tgt['label'][:16]!r} is a paragraph: give `blanks`, not `text`")
                continue
            if tgt.get("choices") and "text" in fl:
                self.warnings.append(f"field {tgt['label'][:16]!r} holds checkbox options {tgt['choices']}: give `choose`, not `text`; skipped")
                continue
            if fl["text"] == tgt["text"]:                    # unchanged: leave the bytes alone
                continue
            p = set_cell_text(tgt["tc"], fl["text"])
            sz = kid(tgt["tc"], "cellSz")                    # overflow guard: the cell keeps its stored height, long text would be cut or push the layout
            run = next((r for r in kids(p, "run") if kids(r, "t")), None)
            if sz is not None and run is not None:
                need = self.est_cell_height(fl["text"], int(sz.get("width")), run.get("charPrIDRef"))
                one = self.est_cell_height("가", int(sz.get("width")), run.get("charPrIDRef"))
                if need > 1.3 * int(sz.get("height")) + 400 and need > 2.5 * one:     # rows grow with their text; only several lines more than the cell is a risk
                    self.warnings.append(f"field {tgt['label'][:16]!r}: text needs about {need} hwpunit but the cell is {sz.get('height')} high; it may overflow or grow the row")
            self.plain_style_for_hint(tgt["tc"], p)
            strip_cache(p)
            self.mark_dirty(tgt["tc"])

    # ---------------------------------------------------------------- pictures
    def text_width(self):
        pp = next(iter(tags(self.root, "pagePr")))
        m = kid(pp, "margin")
        return int(pp.get("width")) - int(m.get("left")) - int(m.get("right"))

    def register_image(self, data, ext):
        """Add the image to the package (BinData + manifest entry); returns the binaryItemIDRef."""
        if self._bin_n is None:
            nums = [int(n) for n in re.findall(r"image(\d+)", " ".join(self.doc.z.namelist()))]
            nums += [int(n) for n in re.findall(r'id="image(\d+)"', self.doc.z.read("Contents/content.hpf").decode("utf-8", "ignore"))]
            self._bin_n = max(nums + [0])
        self._bin_n += 1
        ident = f"image{self._bin_n}"
        self.new_bin.append((f"BinData/{ident}.{ext}", data, ident, IMAGE_MIME[ext]))
        return ident

    def set_pic(self, pic, ident, w, h, px_w, px_h, name):
        """Point an hp:pic at a new image and give it the size w x h (hwpunit); all other picture styling stays."""
        def setattrs(tag, **kw):
            for el in tags(pic, tag):
                for k, v in kw.items():
                    el.set(k, str(v))
        setattrs("orgSz", width=w, height=h)
        setattrs("curSz", width=w, height=h)
        setattrs("sz", width=w, height=h)
        setattrs("offset", x=0, y=0)
        setattrs("rotationInfo", centerX=w // 2, centerY=h // 2)
        for tag in ("transMatrix", "scaMatrix"):
            for el in tags(pic, tag):
                for k, v in (("e1", 1), ("e2", 0), ("e3", 0), ("e4", 0), ("e5", 1), ("e6", 0)):
                    el.set(k, str(v))
        setattrs("img", binaryItemIDRef=ident)
        for el in tags(pic, "imgRect"):
            pts = [c for c in el if ln(c).startswith("pt")]
            for c, (x, y) in zip(pts, ((0, 0), (w, 0), (w, h), (0, h))):
                c.set("x", str(x))
                c.set("y", str(y))
        dw, dh = px_w * 75, px_h * 75
        setattrs("imgDim", dimwidth=dw, dimheight=dh)
        setattrs("imgClip", left=0, right=dw, top=0, bottom=dh)
        for el in tags(pic, "shapeComment"):
            el.text = chr(10).join(["그림입니다.", f"원본 그림의 이름: {name}", f"원본 그림의 크기: 가로 {px_w}pixel, 세로 {px_h}pixel"])

    @staticmethod
    def load_image(b):
        src = Path(b["src"])
        data = src.read_bytes()
        ext, pw, ph = sniff_image(data)
        return data, ext, pw, ph, b.get("name") or src.name

    PIC_SKELETON = (
        '<hp:pic xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" xmlns:hc="http://www.hancom.co.kr/hwpml/2011/core" '
        'id="0" zOrder="0" numberingType="PICTURE" textWrap="TOP_AND_BOTTOM" textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" '
        'href="" groupLevel="0" instid="0" reverse="0"><hp:offset x="0" y="0"/><hp:orgSz width="1" height="1"/><hp:curSz width="1" height="1"/>'
        '<hp:flip horizontal="0" vertical="0"/><hp:rotationInfo angle="0" centerX="0" centerY="0" rotateimage="1"/><hp:renderingInfo>'
        '<hc:transMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/><hc:scaMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/>'
        '<hc:rotMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/></hp:renderingInfo>'
        '<hc:img binaryItemIDRef="image1" bright="0" contrast="0" effect="REAL_PIC" alpha="0"/>'
        '<hp:imgRect><hc:pt0 x="0" y="0"/><hc:pt1 x="1" y="0"/><hc:pt2 x="1" y="1"/><hc:pt3 x="0" y="1"/></hp:imgRect>'
        '<hp:imgClip left="0" right="1" top="0" bottom="1"/><hp:inMargin left="0" right="0" top="0" bottom="0"/>'
        '<hp:imgDim dimwidth="1" dimheight="1"/><hp:effects/><hp:sz width="1" widthRelTo="ABSOLUTE" height="1" heightRelTo="ABSOLUTE" protect="0"/>'
        '<hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" vertRelTo="PARA" horzRelTo="PARA" '
        'vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/><hp:outMargin left="0" right="0" top="0" bottom="0"/>'
        '<hp:shapeComment></hp:shapeComment></hp:pic>')

    def pic_exemplar(self):
        """A paragraph of the template that carries a picture (the analyzer's role first, then any); else a synthetic one."""
        def in_flow(top):
            pics = list(tags(top, "pic"))
            if not pics or list(tags(top, "tbl")):
                return False
            pos = next(iter(tags(pics[0], "pos")), None)
            return pos is not None and pos.get("treatAsChar") == "1" and pics[0].get("textWrap") not in ("BEHIND_TEXT", "IN_FRONT_OF_TEXT")

        v = self.res["roles"].get("chart_host_paragraph")
        if v and v.get("paragraph") is not None:
            top = self.top_of((v["section"], v["paragraph"]))
            if in_flow(top):
                return clone_top(top)
        for name in self.doc.sections:
            for t in self.doc.tops_by[name]:
                if in_flow(t):
                    return clone_top(t)
        st = self.pick_style({"type": "bullet"})
        if st is None:
            return None
        self.warnings.append("template has no picture paragraph; a plain picture paragraph was built from its body style")
        q = self.synth_paragraph(st, "")
        run = next(iter(kids(q, "run")))
        for t in kids(run, "t"):
            run.remove(t)
        run.append(etree.fromstring(self.PIC_SKELETON))
        return q

    def picture_block(self, b):
        p = self.pic_exemplar()
        if p is None:
            self.warnings.append("template has no picture paragraph to clone; picture block skipped")
            return []
        data, ext, pw, ph, name = self.load_image(b)
        strip_cache(p)
        pic = next(iter(tags(p, "pic")))
        tw = self.text_width()
        ex_w = int(next(iter(tags(pic, "curSz"))).get("width"))
        if b.get("width"):
            w = int(b["width"])
        elif b.get("width_pct"):
            w = int(tw * float(b["width_pct"]) / 100)
        else:
            w = min(tw, ex_w) if ex_w >= 0.4 * tw else int(tw * 0.8)    # a logo-sized exemplar is not the figure size
        w = min(w, tw)
        h = int(w * ph / pw)
        cap_h = int(self.body_h * 0.85)
        if h > cap_h:
            w, h = int(w * cap_h / h), cap_h
        self.set_pic(pic, self.register_image(data, ext), w, h, pw, ph, name)
        pic.set("textWrap", "TOP_AND_BOTTOM")
        for pos in tags(pic, "pos"):
            for k, v in (("treatAsChar", "1"), ("flowWithText", "1"), ("allowOverlap", "0"), ("vertRelTo", "PARA"), ("horzRelTo", "PARA"),
                         ("vertAlign", "TOP"), ("horzAlign", "LEFT"), ("vertOffset", "0"), ("horzOffset", "0")):
                pos.set(k, v)
        for img in tags(pic, "img"):
            for k, v in (("bright", "0"), ("contrast", "0"), ("effect", "REAL_PIC"), ("alpha", "0")):
                img.set(k, v)
        for el in p.iter():
            if el.tag.endswith("}pic") and el.get("id"):
                el.set("id", self.fresh())
            if el.get("instid"):
                el.set("instid", self.fresh())
        for r in kids(p, "run"):                      # keep only the run that holds the picture
            if not list(tags(r, "pic")):
                p.remove(r)
        p.set("id", self.fresh())
        if "page_break" in b:
            p.set("pageBreak", "1" if b["page_break"] else "0")
        out = [p]
        if b.get("caption"):
            out.append(self.text_block({"type": "note", "text": b["caption"], "role": "figure_caption"}))
        return out

    def chart_to_picture(self, b):
        import tempfile
        spec = importlib.util.spec_from_file_location("render_chart", Path(__file__).resolve().parent / "render_chart.py")
        rc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rc)
        f = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        f.close()
        rc.render(b, f.name)
        return dict(b, type="picture", src=f.name, name="chart.png")

    # ---------------------------------------------------------------- native charts
    CHART_SKELETON = (
        '<hp:chart xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph" id="0" zOrder="0" numberingType="PICTURE" textWrap="TOP_AND_BOTTOM" '
        'textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" chartIDRef="Chart/chart1.xml"><hp:sz width="1" widthRelTo="ABSOLUTE" height="1" '
        'heightRelTo="ABSOLUTE" protect="0"/><hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" '
        'vertRelTo="PARA" horzRelTo="PARA" vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/>'
        '<hp:outMargin left="0" right="0" top="0" bottom="0"/></hp:chart>')

    def template_charts(self):
        """Chart parts of the template: {part name: bytes} in package order."""
        if not hasattr(self, "_tcharts"):
            self._tcharts = {n: self.doc.z.read(n) for n in self.doc.z.namelist() if re.fullmatch(r"Chart/chart\d+\.xml", n)}
        return self._tcharts

    def next_chart_part(self):
        used = [int(m.group(1)) for n in list(self.template_charts()) + [x for x, _ in self.new_parts] for m in [re.fullmatch(r"Chart/chart(\d+)\.xml", n)] if m]
        return f"Chart/chart{max(used + [0]) + 1}.xml"

    @staticmethod
    def chart_family(kind_str):
        k = kind_str.split(":")[0]
        horiz = ":bar" in kind_str
        if k.startswith("bar"):
            return "hbar" if horiz else "bar"
        return {"lineChart": "line", "areaChart": "area", "pieChart": "pie", "doughnutChart": "doughnut"}.get(k, k)

    def chart_xml_for(self, b):
        """chartML bytes of a chart block: the template's own chart restyled with the new data when the template has a
        chart of the same kind (`style`: "template" default | "new"), else a new chart in the skill's plain style."""
        if b.get("from_file"):                          # replicate a chart of an Excel/Word/PowerPoint file as a native Hancom chart
            xml = chart_ml.load_office_chart(b["from_file"], b.get("chart", 0))
            if b.get("series") or b.get("values") is not None:
                xml = chart_ml.retarget_chart(xml, b)
            elif b.get("title"):
                xml = chart_ml.retarget_chart(xml, {"title": b["title"]})
            if not (b.get("width_mm") or b.get("width_pct") or b.get("height_mm")):      # a chart taken from a Hancom file keeps the size it had there
                sz = chart_ml.source_size_mm(b["from_file"], b.get("chart", 0))
                if sz:
                    b["width_mm"], b["height_mm"] = sz
            return xml, f"{Path(b['from_file']).name} chart {b.get('chart', 0)}"
        kind = {"column": "bar"}.get(b.get("kind", "bar"), b.get("kind", "bar"))
        if b.get("style") != "new" and kind not in ("combo", "stacked", "stacked100"):
            for name, xml in self.template_charts().items():
                try:
                    info = chart_ml.read_chart(xml)
                except Exception:
                    continue
                if len(info["kinds"]) == 1 and self.chart_family(info["kind"]) == kind and (b.get("like") in (None, name, Path(name).stem)):
                    try:
                        return chart_ml.retarget_chart(xml, b), f"template chart {name}"
                    except chart_ml.ChartError as e:
                        self.warnings.append(f"template chart {name} could not carry the data ({e}); a new chart was built")
        return chart_ml.build_chart(b), "new"

    def chart_block(self, b):
        """A paragraph with a native chart (hp:chart + Chart/chartN.xml). Falls back to a picture if asked (`as_picture`) or if the
        data cannot be charted natively."""
        if b.get("as_picture"):
            return self.picture_block(self.chart_to_picture(b))
        try:
            xml, origin = self.chart_xml_for(b)
        except (chart_ml.ChartError, KeyError, ValueError, TypeError) as e:
            self.warnings.append(f"chart {b.get('title') or ''!r} could not be written natively ({e}); inserted as a picture")
            return self.picture_block(self.chart_to_picture(b))
        p = self.pic_exemplar()
        if p is None:
            self.warnings.append("template has no paragraph to host a chart; chart skipped")
            return []
        strip_cache(p)
        tw = self.text_width()
        if b.get("width_mm"):
            w = int(float(b["width_mm"]) * 283.465)
        else:
            w = int(tw * float(b.get("width_pct", 85)) / 100)
        w = min(w, tw)
        h = int(float(b["height_mm"]) * 283.465) if b.get("height_mm") else int(w * float(b.get("aspect", 0.5)))
        cap = int(self.body_h * 0.85)
        if h > cap:
            w, h = int(w * cap / h), cap
        part = self.next_chart_part()
        self.new_parts.append((part, xml))
        run = next((r for r in kids(p, "run") if any(ln(x) in ("pic", "ole", "chart", "switch") for x in r.iter())), None)
        if run is None:
            run = next(iter(kids(p, "run")))
        for r in kids(p, "run"):
            if r is not run:
                p.remove(r)
        for x in list(run):
            if ln(x) in ("pic", "ole", "chart", "switch", "t"):
                run.remove(x)
        ch = etree.fromstring(self.CHART_SKELETON)
        ch.set("id", self.fresh())
        ch.set("chartIDRef", part)
        for el in ch.iter():
            if ln(el) == "sz":
                el.set("width", str(w))
                el.set("height", str(h))
        run.append(ch)
        p.set("id", self.fresh())
        if "page_break" in b:
            p.set("pageBreak", "1" if b["page_break"] else "0")
        out = [p]
        if b.get("caption"):
            out.append(self.text_block({"type": "note", "text": b["caption"], "role": "figure_caption"}))
        self.chart_origin = getattr(self, "chart_origin", []) + [origin]
        return out

    def apply_charts(self, specs, keep=0):
        """spec: [{"id": "c0" | "match": "text in the title" | "part": "Chart/chart1.xml", "labels": [...], "series": [...], "title": ...}]
        replaces the data of a chart the template already has, keeping its look (see extract-content `charts`)."""
        if not specs:
            return
        have = self.template_charts()
        names = list(have)
        for sp in specs:
            if sp.get("sig") and FID.block_signature(sp) == sp["sig"]:      # the chart as extracted: leave it alone
                continue
            name = None
            if sp.get("part") in have:
                name = sp["part"]
            elif re.fullmatch(r"c\d+", str(sp.get("id", ""))) and int(sp["id"][1:]) < len(names):
                name = names[int(sp["id"][1:])]
            elif sp.get("match"):
                for n, x in have.items():
                    info = chart_ml.read_chart(self.part_override.get(n, x))
                    if sp["match"] in info["title"] or any(sp["match"] in s["name"] for s in info["series"]):
                        name = n
                        break
            if name is None:
                self.warnings.append(f"chart {sp.get('id') or sp.get('match') or sp.get('part')!r} not found in the template; skipped")
                continue
            try:
                self.part_override[name] = chart_ml.retarget_chart(self.part_override.get(name, have[name]), sp)
            except chart_ml.ChartError as e:
                self.warnings.append(f"chart {name}: {e}; unchanged")
            if sp.get("width_mm") or sp.get("height_mm"):
                self.resize_chart(name, sp.get("width_mm"), sp.get("height_mm"), keep)

    def resize_chart(self, name, width_mm, height_mm, keep):
        """Give the chart anchored to part `name` a new box (mm); a missing side keeps its ratio. Anchors in the body
        section (kept part) and in other sections are found; the layout cache of their paragraph is dropped."""
        done = 0
        scopes = [(None, t) for t in self.tops[:keep]] + [(n, t) for n in self.doc.sections if n != self.sec_name for t in self.doc.tops_by[n]]
        for owner, top in scopes:
            for el in tags(top, "chart"):
                if el.get("chartIDRef") != name:
                    continue
                sz = next(iter(tags(el, "sz")))
                w0, h0 = int(sz.get("width")), int(sz.get("height"))
                w = int(float(width_mm) * 283.465) if width_mm else (int(w0 * float(height_mm) * 283.465 / h0) if h0 else w0)
                h = int(float(height_mm) * 283.465) if height_mm else (int(h0 * w / w0) if w0 else h0)
                w = min(w, self.text_width()) if owner is None else w
                sz.set("width", str(w))
                sz.set("height", str(h))
                strip_cache(top)
                if owner is not None:
                    self.touched.add(owner)
                self.mark_dirty(el)
                done += 1
        if not done:
            self.warnings.append(f"chart {name} is not in the kept part of the document; its size was not changed")

    # ---------------------------------------------------------------- copy what did not change
    def carry(self, b, tops):
        """A block that came from this template: copied as it is when untouched; a changed text block keeps its paragraph
        and every run's look. -> the paragraph, or None when the block has to be built from a pattern."""
        src = FID.source_of(b, tops)
        if src is None:
            return None
        same = FID.block_signature(b) == b.get("sig")
        text_edit = b["type"] in ("heading", "bullet", "note", "paragraph") and not tags_any(src, ("tbl", "pic"))
        if not same and not (text_edit or b["type"] == "table"):
            return None
        p = copy.deepcopy(src)
        if not same and b["type"] == "table":
            if not FID.edit_table(p, b, self.warnings, FRONT.rewrite):
                self.warnings.append(f"table from paragraph {b['source']}: its rows/columns changed, so it is built again from a pattern; check it in a render")
                return None
        if b["source"] in self.used_sources:                 # the same paragraph used twice needs ids of its own
            p.set("id", self.fresh())
            for obj in list(tags(p, "tbl")) + list(tags(p, "pic")):
                obj.set("id", self.fresh())
        self.used_sources.add(b["source"])
        if not same and text_edit:
            old = FRONT.line_text(p)
            text = b.get("prefix", "") + b.get("text", "")
            if text != old:
                FRONT.rewrite(p, text, self.warnings, f"block from paragraph {b['source']}")
        if "page_break" in b and not same:
            p.set("pageBreak", "1" if b["page_break"] else "0")
        return p

    # ---------------------------------------------------------------- keep a heading with the object under it
    def keep_with_next(self, p):
        """Stop a heading/caption from being left alone at the bottom of a page when a chart, picture or table follows it:
        the paragraph gets a twin of its paragraph property with "keep with next paragraph" switched on (everything else equal)."""
        orig = p.get("paraPrIDRef")
        if orig is None:
            return
        if orig not in self.kwn:
            hdr = self.doc.z.read("Contents/header.xml").decode("utf-8")
            m = re.search(r'<hh:paraPr id="%s"[^>]*?(?:/>|>.*?</hh:paraPr>)' % re.escape(orig), hdr, re.S)
            if not m or 'keepWithNext="1"' in m.group(0):
                self.kwn[orig] = orig if m else None
            else:
                ids = [int(x) for x in re.findall(r'<hh:paraPr id="(\d+)"', hdr)] + [int(v) for v in self.kwn.values() if v and v.isdigit()]
                self.kwn[orig] = str(max(ids) + 1)
        if self.kwn.get(orig):
            p.set("paraPrIDRef", self.kwn[orig])

    def patch_header(self, payload):
        """header.xml with the twin paragraph properties added (called when the package is written)."""
        twins = {o: n for o, n in self.kwn.items() if n and n != o}
        if not twins:
            return payload
        hdr = payload.decode("utf-8")
        add = ""
        for orig, new in twins.items():
            m = re.search(r'<hh:paraPr id="%s"[^>]*?(?:/>|>.*?</hh:paraPr>)' % re.escape(orig), hdr, re.S)
            block = m.group(0).replace('id="%s"' % orig, 'id="%s"' % new, 1)
            block = re.sub(r'keepWithNext="\d"', 'keepWithNext="1"', block, count=1)
            add += block
        hdr = hdr.replace("</hh:paraProperties>", add + "</hh:paraProperties>", 1)
        cnt = re.search(r'<hh:paraProperties itemCnt="(\d+)"', hdr)
        if cnt:
            hdr = hdr.replace(cnt.group(0), '<hh:paraProperties itemCnt="%d"' % (int(cnt.group(1)) + len(twins)), 1)
        return hdr.encode("utf-8")

    def apply_pictures(self, spec, keep):
        """spec: {"p0": "new.png"}; ids enumerate the pictures of the front matter (p<n>; other sections x<k>.p<n>)."""
        if not spec:
            return
        pics, owner = {}, {}
        for n, el in enumerate(e for t in self.tops[:keep] for e in tags(t, "pic")):
            pics[f"p{n}"] = el
        for k, name in enumerate(self.doc.sections):
            if k != self.sec_idx:
                for n, el in enumerate(e for t in self.doc.tops_by[name] for e in tags(t, "pic")):
                    pics[f"x{k}.p{n}"] = el
                    owner[f"x{k}.p{n}"] = name
        for pid, path in spec.items():
            el = pics.get(pid)
            if el is None:
                self.warnings.append(f"picture slot {pid!r} not found; skipped")
                continue
            data, ext, pw, ph, name = self.load_image({"src": path})
            sz = next(iter(tags(el, "sz")))
            bw, bh = int(sz.get("width")), int(sz.get("height"))
            scale = min(bw / pw, bh / ph)                 # contain inside the original box
            self.set_pic(el, self.register_image(data, ext), max(1, int(pw * scale)), max(1, int(ph * scale)), pw, ph, name)
            if pid in owner:
                self.touched.add(owner[pid])
            q = el.getparent()
            while q is not None and ln(q) != "p":
                q = q.getparent()
            if q is not None:
                strip_cache(q)
            self.mark_dirty(el)

    # ---------------------------------------------------------------- sections
    def sections_to_drop(self, spec):
        """spec: {"keep": [0, 26]} (indexes; everything else is dropped) or {"drop": [1, 2, ...]}. The body section
        is never dropped. Without a spec every other section stays verbatim (reported when there are several)."""
        names = self.doc.sections
        if not spec:
            if len(names) > 1:
                self.warnings.append(f"multi-section template ({len(names)} sections): sections other than the body section are kept verbatim; "
                                     "use content 'sections': {'keep': [...]} to drop the rest")
            return set()
        if "keep" in spec:
            idx = {i for i in range(len(names)) if i not in set(spec["keep"])}
        else:
            idx = set(spec.get("drop", []))
        idx.discard(self.sec_idx)
        return {names[i] for i in idx}

    @staticmethod
    def fix_manifest(payload, drop, rename=None, new_bin=()):
        txt_ = payload.decode("utf-8")
        for name in drop:
            ident = re.escape(Path(name).stem)
            txt_ = re.sub(r'<opf:item\b[^>]*\bid="%s"[^>]*/>' % ident, "", txt_)
            txt_ = re.sub(r'<opf:itemref\b[^>]*\bidref="%s"[^>]*/>' % ident, "", txt_)
        # renumber the surviving sections (two passes through placeholders so that names never collide)
        for old, new in (rename or {}).items():
            a, b = Path(old).stem, Path(new).stem
            if a != b:
                txt_ = re.sub(r'(id|idref)="%s"' % a, r'\g<1>="@@%s"' % b, txt_)
                txt_ = txt_.replace('href="%s"' % old, 'href="@@%s"' % new)
        txt_ = txt_.replace("@@", "")
        if new_bin:
            items = "".join(f'<opf:item id="{i}" href="{n}" media-type="{m}" isEmbeded="1"/>' for n, _, i, m in new_bin)
            txt_ = txt_.replace("</opf:manifest>", items + "</opf:manifest>", 1)
        return txt_.encode("utf-8")

    # ---------------------------------------------------------------- assemble
    @staticmethod
    def preview_text(section_blobs, limit=1023):
        """Text for Preview/PrvText.txt (what a file browser shows): paragraphs one per line, a table as <cell><cell>.
        Hancom keeps about the first 1 kB; the preview of an edited document must not show the template's old text."""
        lines = []
        for blob in section_blobs:
            root = etree.fromstring(blob, etree.XMLParser(resolve_entities=False, no_network=True))
            for top in kids(root, "p"):
                own = "".join("".join(t.itertext()) for r in kids(top, "run") for t in kids(r, "t"))
                cells = ["".join("".join(t.itertext()) for t in tags(tc, "t")).strip() for tc in tags(top, "tc")]
                lines.append((own + "".join(f"<{c}>" for c in cells if c)).strip())
            if sum(len(x) + 2 for x in lines) > limit:
                break
        return (chr(13) + chr(10)).join(lines)[:limit].encode("utf-8")

    def compose(self, content, out):
        if "blocks" not in content:                        # filling a form (slots / fields / tables only): the body stays as it is
            content = dict(content, blocks=[], keep_first=len(self.tops))
        keep = content.get("keep_first") or 0
        for i, top in enumerate(self.tops):                # the paragraph holding secPr (page setup, headers) is never replaced
            if list(tags(top, "secPr")):
                if keep <= i:
                    self.warnings.append(f"keep_first raised to {i + 1}: paragraph {i} holds the section definition (secPr)")
                    keep = i + 1
                break
        lines = FRONT.for_template(self.doc, self.sec_name, keep)         # numbered on the untouched template
        originals = {i: FRONT.line_text(p) for i, _, p in lines}
        self.apply_slots(content.get("slots"), keep)
        self.like = LB.Builder(self, content.get("footnotes"))
        if content.get("clear_kept_objects"):                  # kept paragraphs give their page setup only (no cover picture, boxes)
            for top in self.tops[:keep]:
                for el in [x for x in top.iter() if ln(x) in ("pic", "container", "rect", "tbl", "ellipse", "line", "polygon", "ole", "chart")]:
                    if el.getparent() is not None and not any(ln(a) in ("pic", "container", "rect", "tbl") for a in el.iterancestors()):
                        el.getparent().remove(el)
                for t in top.iter("{%s}t" % HP):
                    if t.getparent() is not None and ln(t.getparent()) == "run" and t.getparent().getparent() is top:
                        t.text = ""
                self.mark_dirty(top)
        for spec in content.get("front_retitle") or []:        # a title kept in the front matter (contents box, cover) rewritten in place
            hits = [x for top in self.tops[:keep] for x in top.iter("{%s}p" % HP)
                    if "".join(t.text or "" for t in x.iter("{%s}t" % HP)).strip() == spec["old"].strip()]
            for x in hits:
                self.like.put_text(x, spec["text"])
                if chr(10) in spec["text"]:
                    LB.grow_text_box(x, spec["text"].count(chr(10)), self.like.head, self.warnings)
                self.mark_dirty(x)
            if not hits:
                self.warnings.append(f"front_retitle: {spec['old']!r} not found in the front matter")
        if content.get("toc_lists"):                          # static contents lists named anew (pour.py: the chapter that changed)
            found = LB.toc_lists(self.tops, keep)
            for spec in content["toc_lists"]:
                k = int(spec["list"])
                if 0 <= k < len(found):
                    LB.rebuild_toc_list(self, found[k], spec["titles"], self.warnings)
                else:
                    self.warnings.append(f"toc_lists: there is no contents list {k} (found {len(found)})")
        if content.get("toc_insert"):                         # new entries in a contents list (pour.py: new sections and headings)
            flat = [e for lst in LB.toc_lists(self.tops, keep) for e in lst]
            for spec in sorted(content["toc_insert"], key=lambda x: -int(x["after"])):
                k = int(spec["after"])
                items = [(flat[int(x["like"])], x["title"]) for x in spec["entries"] if 0 <= int(x["like"]) < len(flat)]
                if 0 <= k < len(flat) and items:
                    LB.insert_toc_entries(self, flat[k], items, self.warnings)
                else:
                    self.warnings.append(f"toc_insert: contents entry {k} not found ({len(flat)} entries); nothing added")
        if content.get("toc_replace"):                        # a new body: the contents list names the new titles only
            flat = [e for lst in LB.toc_lists(self.tops, keep) for e in lst]
            items = [(flat[int(x["like"])], x["title"]) for x in content["toc_replace"] if 0 <= int(x["like"]) < len(flat)]
            if flat and items:
                LB.replace_toc_entries(self, flat, items, self.warnings)
        self.apply_fields(content.get("fields"), keep)
        self.apply_tables(content.get("tables"), keep)
        dropped_early = self.sections_to_drop(content.get("sections"))
        lines = [x for x in lines if x[1] not in dropped_early]
        touched, changed, left = FRONT.apply(lines, content.get("front"), self.warnings, originals, self.front_list_replaced,
                                            FRONT.char_metrics(self.doc.z.read("Contents/header.xml").decode("utf-8")))
        for el in changed:
            self.mark_dirty(el)
        self.touched |= {n for n in touched if n != self.sec_name}
        self.front_unchanged = []
        if content.get("blocks") and keep < len(self.tops):               # a new report was poured: old wording must not slip through
            self.front_unchanged = left
            if left and (content.get("front") or any(i.split(".")[0] != f"F{self.sec_idx}" for i in [x["id"] for x in left])):
                self.warnings.append(f"{len(left)} front-matter line(s) still carry the template's wording (see front_unchanged): "
                                     "rewrite them with `front`, or list the ids that should stay in front.keep")
        if keep >= len(self.tops) and content.get("blocks"):
            self.warnings.append("the template is a pure form (everything is kept): blocks are appended after it and may overlap its floating objects; fill the blanks with `fields` instead")
        self.apply_pictures(content.get("pictures"), keep)
        self.apply_charts(content.get("charts"), keep)
        new = []
        outline, original = None, content
        given = content.get("blocks", [])
        template_tops = list(self.tops)
        heads = [b for b in given if b.get("type") == "heading"]
        in_place = bool(heads) and all(FID.source_of(b, template_tops) is not None for b in heads)
        same_heads = bool(given) and (FID.same_structure(given, template_tops, ("heading", "keep")) or in_place)
        if in_place and not FID.same_structure(heads, template_tops, ("heading",)):
            self.warnings.append("heading wording changed in place: contents and chapter pages were left as they are (set toc: true to rebuild, or fix their wording)")
        if same_heads:                                       # the template's own headings: contents and chapter pages stay as they are
            content = dict(content, toc=content.get("toc", False), outline_headings=content.get("outline_headings", False))
        if bool(given) and FID.same_structure(given, template_tops, ("table", "chart", "picture", "keep")):
            content = dict(content, caption_lists=content.get("caption_lists", False))
        self.used_sources = set()
        if content.get("outline_headings", True) is not False and self.sec_name not in self.doc.wrapper:
            found = Chapters(self)
            if found.active and any(b["type"] == "heading" for b in content.get("blocks", [])):
                outline = found
        if outline is not None:                             # headings follow the template's Hancom outline numbering
            content = outline.prepare(content)
            original = content
            before = len(content["blocks"])
            keep, content, new = outline.anchor_first(content, keep)
            if len(content["blocks"]) < before:
                for p in new:
                    if content.get("keep_heading_with_next", True):
                        self.keep_with_next(p)
            if content.get("chapter_dividers", True) is not False:
                outline.update_front_divider(keep)
        # Seam rule: whether the first body block starts a new page is a property of the template (what its
        # preamble already did), not of the content, so it takes the template's own value at that position.
        seam = self.tops[keep].get("pageBreak") if keep < len(self.tops) else None
        prev_t = None
        prepared_captions = None
        if content.get("caption_lists", True) is not False and self.sec_name not in self.doc.wrapper:
            content = prepared_captions = self.number_figure_captions(content, keep)
        for bi, b in enumerate(content["blocks"]):
            if "like" in b:                                  # built like a template paragraph (any format the template shows)
                new.extend(self.like.build(b))
                prev_t = b.get("type")
                continue
            if "source" in b:
                done = self.carry(b, template_tops)
                if done is not None:
                    new.append(done)
                    prev_t = None if b["type"] != "heading" else "heading"
                    continue
                if b["type"] == "keep":
                    self.warnings.append(f"keep block (paragraph {b.get('source')}) does not belong to this template; skipped: {b.get('text', '')[:30]!r}")
                    continue
            if b["type"] in ("table", "chart", "picture") and prev_t == "heading" and new and content.get("keep_heading_with_next", True):
                self.keep_with_next(new[-1])
            prev_t = b["type"]
            if bi == 0 and seam is not None and not new and b["type"] in ("heading", "table", "bullet", "note", "paragraph"):
                b = dict(b, page_break=(seam == "1"))
            t = b["type"]
            if t == "heading" and outline is not None and b.get("bare"):
                if bi == 0 and not new:
                    b = dict(b, page_break=(seam == "1"))
                paras, head = outline.heading_block(b, new, content.get("chapter_dividers", True) is not False)
                new.extend(paras)
                if content.get("keep_heading_with_next", True):
                    for p in paras[paras.index(head):]:
                        self.keep_with_next(p)
                continue
            if t in ("heading", "bullet", "note", "paragraph"):
                new.extend(x for x in [self.text_block(b)] if x is not None)
            elif t == "spacer":
                new.extend(x for x in [self.spacer_block(b)] if x is not None)
            elif t == "table":
                tb = self.table_block(b)
                if tb is not None:
                    line = getattr(self, "_caption_line", None)
                    self._caption_line = None
                    if line:
                        new.extend(x for x in [self.text_block({"type": "note", "text": line})] if x is not None)
                        if new and content.get("keep_heading_with_next", True):
                            self.keep_with_next(new[-1])
                    new.append(tb)
                elif self.pick_style({"type": "bullet"}) is not None:
                    if b.get("caption"):
                        new.extend(x for x in [self.text_block({"type": "note", "text": b["caption"]})] if x is not None)
                    new.append(self.plain_table(b))
                    self.warnings.append("no table to copy: plain grid table built from the template's body style")
                else:                      # nothing to clone: keep the data as running text rather than lose it
                    if b.get("caption"):
                        new.extend(x for x in [self.text_block({"type": "note", "text": b["caption"]})] if x is not None)
                    for row in b["rows"]:
                        new.extend(x for x in [self.text_block({"type": "bullet", "text": " | ".join(c.replace(chr(10), " ") for c in row)})] if x is not None)
                    self.warnings.append("table content written as ' | '-separated text lines (the template has no table to copy)")
            elif t == "picture":
                new.extend(self.picture_block(b))
            elif t == "chart":
                new.extend(self.chart_block(b))
            else:
                self.warnings.append(f"block type {t!r} not supported yet; skipped: {str(b)[:60]}")
        unused = [k for k in (content.get("footnotes") or {}) if str(k) not in self.like.fn_used]
        if unused:
            self.warnings.append(f"footnote text(s) {unused} never referenced by a [^n] mark")
        if outline is not None:                             # the contents list shows the numbers Hancom will draw
            content = dict(content, blocks=[dict(b, text=b["title"]) if b["type"] == "heading" else b for b in original["blocks"]])
            if prepared_captions is not None:
                content = dict(content, blocks=self.number_figure_captions(content, keep)["blocks"])
        if content.get("toc", True) is not False and self.sec_name not in self.doc.wrapper:
            self.rebuild_toc(content["blocks"], keep, content.get("toc_pages"), depth_limit=outline is not None)
        if content.get("caption_lists", True) is not False and self.sec_name not in self.doc.wrapper:
            self.rebuild_caption_lists(content["blocks"], keep, content.get("toc_pages"))
        data = self.section_bytes(self.sec_name, keep=keep, new=new)
        out = Path(out)
        drop = self.sections_to_drop(content.get("sections"))
        kept = [n for n in self.doc.sections if n not in drop]
        rename = {n: f"Contents/section{k}.xml" for k, n in enumerate(kept)}     # Hancom wants section0..N-1 without gaps
        with ZipFile(self.template) as zin, ZipFile(out, "w") as zout:
            for info in zin.infolist():
                if info.filename in drop:
                    continue
                if info.filename == "Preview/PrvText.txt":
                    payload = self.preview_text([data if n == self.sec_name else (self.section_bytes(n) if n in self.touched else zin.read(n)) for n in kept])
                elif info.filename == self.sec_name:
                    payload = data
                elif info.filename in self.part_override:
                    payload = self.part_override[info.filename]
                elif info.filename in self.touched:
                    payload = self.section_bytes(info.filename)
                else:
                    payload = zin.read(info.filename)
                if info.filename == "Contents/header.xml" and self.kwn:
                    payload = self.patch_header(payload)
                if info.filename == "Contents/content.hpf" and (content.get("front") or {}).get("doc_title"):
                    from xml.sax.saxutils import escape
                    title = escape(content["front"]["doc_title"]).encode("utf-8")
                    payload = re.sub(rb"<opf:title>[^<]*</opf:title>|<opf:title\s*/>", lambda m: b"<opf:title>" + title + b"</opf:title>", payload, count=1)
                if info.filename == "Contents/content.hpf" and (drop or self.new_bin):
                    payload = self.fix_manifest(payload, drop, rename, self.new_bin)
                elif drop and info.filename == "Contents/header.xml":
                    payload = re.sub(rb'secCnt="\d+"', b'secCnt="%d"' % (len(self.doc.sections) - len(drop)), payload, count=1)
                zi = copy.copy(info)
                if drop and info.filename in rename:
                    zi.filename = rename[info.filename]
                zout.writestr(zi, payload, compress_type=ZIP_STORED if info.filename == "mimetype" else info.compress_type)
            for name, blob, _, _ in self.new_bin:
                zout.writestr(name, blob, compress_type=ZIP_DEFLATED)
            for name, blob in self.new_parts:
                zout.writestr(name, blob, compress_type=ZIP_DEFLATED)
        before_e, before_w = validate(self.template)           # findings the template already had are not the output's fault
        after_e, after_w = validate(out)
        errors = [e for e in after_e if e not in before_e]
        self.warnings += [w for w in after_w if w not in before_w]
        return {"blocks_in": len(content["blocks"]), "paragraphs_out": len(new), "kept_first": keep,
                "warnings": sorted(set(self.warnings)), "errors": errors, "front_unchanged": self.front_unchanged[:80]}


CONTRACT = """compose.py TEMPLATE CONTENT.json OUTPUT.hwpx            (--contract prints this; --example prints a sample CONTENT.json)

CONTENT.json keys (all optional; without blocks the whole document is kept and only slots/fields/tables change;
run extract-content.py first: it gives keep_first, slots, fields, suggest_mode):
  keep_first   int    paragraphs before this index are kept byte-for-byte (cover, front matter). A pure form keeps everything.
  slots        [{"id": "s3", "text": ...} | {"old": "text in the form", "text": ...}]   texts of the kept front matter
  fields       [{"id": "f4.0.1.2"|"label": "성명"|"진찰료|본인부담금"|"label#2", "text": ...}
                {"id": "p9"|"label": ..., "blanks": ["2026", "11", "25"]}                blanks of a form (cells, inline blanks)
                {"label": "성별", "choose": "여"}  /  {"label": "관심분야", "choose": ["문화", "예술"]}]  tick checkbox/radio options (□ ○ -> ☑ ●)
  tables       [{"match": "품명", "rows": [[...], ...], "header_rows": n, "total": {"row_match": "합계", "cols": [4, 5]}}]
                                                                                           repeating rows (items, career rows); totals summed exactly
  pictures     [{"replace": n | "src": path, ...}]     replace an existing picture
  charts       [{"id": "c0" | "match": "text in title", "labels": [...], "series": [{"name","values"}], "title": ..., "min", "max", "width_mm", "height_mm"}]
                                                          new data (and size) for a chart the template already has (look unchanged)
  sections     {"keep": [0, 26]}                       multi-section templates: which section files stay
  front         new wording for the kept cover / submission letter / notes, form unchanged (ids: extract-content `front_lines`):
                {"replace": {"old phrase": "new"},  "lines": {"F0.3": "new line"},  "keep": ["F0.9"],  "doc_title": "...",
                 "lists": [{"under": "일러두기", "items": ["...", "formula: {{개체1}}"]}]}  (or {"from": id, "to": id, ...})
                {{개체N}} marks an inline object that stays; the report's front_unchanged lists lines left as they were
  outline_headings  false to switch off: templates numbered with Hancom outline headings get new headings in those
                styles (level 1 = chapter; typed numbers are removed, Hancom numbers them) and the old opening headings go
  chapter_dividers  false to switch off: "제N장" divider pages are rewritten and repeated for every level 1 heading
  caption_lists false to skip rebuilding table-shaped lists of tables / figures (from table and chart/picture captions)
  keep_heading_with_next  false to switch off: a heading/caption directly above a table, chart or picture is kept on its page
  toc          false to skip rebuilding a static table of contents;  toc_pages: {"title": page}
  blocks       [{"type": "heading"|"bullet"|"note"|"paragraph"|"spacer", "text": ..., "role": optional, "page_break": optional}
                {"type": "table", "rows": [[...]], "merges": [...], "header_rows": 1, "caption": ...}
                {"type": "chart", "kind": "bar|hbar|stacked|stacked100|line|area|pie|doughnut|combo", "title": ..., "labels": [...],
                 "series": [{"name": ..., "values": [...], "type": "bar|line", "axis": "secondary"}], "unit": "%", "format": "#,##0",
                 "colors": [...], "data_labels": true, "legend": "b|r|t|l|false", "min": 0, "max": 100, "width_pct": 85, "height_mm": 70,
                 "sort": "desc|asc", "top": 5, "transform": "share|growth|cumulative|index",       formulate: derived numbers
                 "style": "template|new", "as_picture": false, "caption": ...}      native Hancom chart (restyled from the template's chart if it has one)
                {"type": "chart", "from_file": "doc.hwpx|doc.hwp|book.xlsx|.docx|.pptx", "chart": 0, [new labels/series/title]}   replicate a chart of a Hancom/Office file
                {"type": "picture", "src": path, "caption": ...}]
Output JSON: {"warnings": [...], "errors": [...]}. Exit 1 = structural errors: do not deliver. Read every warning.
Which mode? extract-content.py "suggest_mode": "fill" -> slots/fields/tables, no blocks; "pour" -> blocks.
"""

EXAMPLE = {"keep_first": 0, "slots": [], "fields": [{"label": "성명", "text": "홍길동"}, {"id": "p9", "blanks": ["2026", "11", "25"]}],
           "tables": [{"match": "품명", "rows": [["노트북", "15인치", "3", "1,200,000", "3,600,000", "360,000", ""]],
                       "total": {"row_match": "합계", "cols": [4, 5]}}],
           "blocks": [{"type": "heading", "text": "1. 개요"}, {"type": "bullet", "text": "첫 항목"},
                      {"type": "table", "rows": [["구분", "값"], ["A", "1"]], "header_rows": 1}]}


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):                    # Korean text must not crash a cp949 console
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    if "--contract" in sys.argv:
        print(CONTRACT)
        sys.exit(0)
    if "--example" in sys.argv:
        print(json.dumps(EXAMPLE, ensure_ascii=False, indent=1))
        sys.exit(0)
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("template", type=Path)
    ap.add_argument("content", type=Path)
    ap.add_argument("output", type=Path)
    a = ap.parse_args()
    rep = Composer(a.template).compose(json.loads(a.content.read_text(encoding="utf-8")), a.output)
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    if rep["errors"]:
        print("FAILED: the output has structural errors (see \"errors\")", file=sys.stderr)
        sys.exit(1)
