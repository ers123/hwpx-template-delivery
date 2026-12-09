"""Blocks built "like" a template paragraph: {"like": N, ...} clones top-level paragraph N of the body section and
puts new content into it. Works for any paragraph the template has, so a new report can use every format the
template shows (section titles, label boxes, captions, figure blocks with a unit row, data tables with header /
total / body / last-row looks) without the skill knowing that format in advance. Nothing new is created in
header.xml: text keeps the exemplar's runs, a bold lead uses a bold twin charPr the template already has, a
footnote uses the template's footnote style.

Block shapes (type is informative; what the exemplar holds decides how content goes in):
  {"like": 26, "text": "1. 분석 목적"}                                  text paragraph; "**lead**: rest" and "[^3]" allowed
  {"like": 33, "text": "코스별 세부"}                                    the text inside a box/label (table or shape) is replaced
  {"like": 39, "rows": [[...], ...], "unit": "(단위 : %)"}              table: rows rebuilt from the exemplar's row/column looks
  {"like": 31, "src": "fig.png", "unit": "(단위 : %)"}                  figure block (table or paragraph holding a picture)
  "page_break": true|false on any of them.
Content-level "footnotes": {"1": "text", ...} resolves the [^n] marks.
"""
import copy
import re
from pathlib import Path

from lxml import etree

HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
HC = "http://www.hancom.co.kr/hwpml/2011/core"
HH = "http://www.hancom.co.kr/hwpml/2011/head"


def q(t):
    return "{%s}%s" % (HP, t)


def ln(el):
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


TOTAL_WORDS = ("합계", "전체", "총계", "소계", "Total", "TOTAL", "total")
WEIGHT = re.compile(r"\s*(Extra\s*Bold|ExtraBold|Semi\s*Bold|SemiBold|Bold|Heavy|Black|Medium|Light|Thin|Regular|굵은|진한|가는|중간)\s*", re.I)


LEGEND_LINE = 1400        # HWPUNIT a legend line above a chart takes (8 pt text, 140-170 % line spacing)


def legend_rect(oid, colour, size):
    """An inline filled square (legend key) as an hp:rect: borderless, `size` HWPUNIT wide and high."""
    c = "#" + colour.lstrip("#").upper()
    s = int(size)
    return (f'<hp:rect xmlns:hp="{HP}" xmlns:hc="{HC}" id="{oid}" zOrder="0" numberingType="PICTURE" textWrap="TOP_AND_BOTTOM" '
            f'textFlow="BOTH_SIDES" lock="0" dropcapstyle="None" href="" groupLevel="0" instid="{oid}" ratio="0">'
            f'<hp:offset x="0" y="0"/><hp:orgSz width="{s}" height="{s}"/><hp:curSz width="{s}" height="{s}"/><hp:flip horizontal="0" vertical="0"/>'
            f'<hp:rotationInfo angle="0" centerX="{s // 2}" centerY="{s // 2}" rotateimage="1"/><hp:renderingInfo>'
            '<hc:transMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/><hc:scaMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/>'
            '<hc:rotMatrix e1="1" e2="0" e3="0" e4="0" e5="1" e6="0"/></hp:renderingInfo>'
            '<hp:lineShape color="#000000" width="33" style="NONE" endCap="FLAT" headStyle="NORMAL" tailStyle="NORMAL" headfill="1" tailfill="1" '
            'headSz="SMALL_SMALL" tailSz="SMALL_SMALL" outlineStyle="NORMAL" alpha="0"/>'
            f'<hc:fillBrush><hc:winBrush faceColor="{c}" hatchColor="#000000" alpha="0"/></hc:fillBrush>'
            '<hp:shadow type="NONE" color="#B2B2B2" offsetX="0" offsetY="0" alpha="0"/>'
            f'<hc:pt0 x="0" y="0"/><hc:pt1 x="{s}" y="0"/><hc:pt2 x="{s}" y="{s}"/><hc:pt3 x="0" y="{s}"/>'
            f'<hp:sz width="{s}" widthRelTo="ABSOLUTE" height="{s}" heightRelTo="ABSOLUTE" protect="0"/>'
            '<hp:pos treatAsChar="1" affectLSpacing="0" flowWithText="1" allowOverlap="0" holdAnchorAndSO="0" vertRelTo="PARA" horzRelTo="PARA" '
            'vertAlign="TOP" horzAlign="LEFT" vertOffset="0" horzOffset="0"/><hp:outMargin left="0" right="0" top="0" bottom="0"/>'
            '<hp:shapeComment>범례</hp:shapeComment></hp:rect>')


# ---------------------------------------------------------------- header lookups
class Header:
    def __init__(self, xml_bytes):
        self.root = etree.fromstring(xml_bytes)
        self.faces = {}
        for ff in self.root.iter("{%s}fontface" % HH):
            if ff.get("lang") == "HANGUL":
                for f in ff.iter("{%s}font" % HH):
                    self.faces[f.get("id")] = f.get("face") or ""
        self.chars = {c.get("id"): c for c in self.root.iter("{%s}charPr" % HH)}
        self.styles = [s for s in self.root.iter("{%s}style" % HH)]

    def char_desc(self, cid):
        c = self.chars.get(cid)
        if c is None:
            return None
        fr = c.find("{%s}fontRef" % HH)
        face = self.faces.get(fr.get("hangul") if fr is not None else None, "")
        bold = c.find("{%s}bold" % HH) is not None or bool(re.search(r"bold|heavy|black|굵은|진한", face, re.I))
        return {"height": c.get("height"), "color": c.get("textColor"), "face": face, "family": WEIGHT.sub("", face).strip(),
                "bold": bold, "fontref": None if fr is None else fr.get("hangul"),
                "underline": (c.find("{%s}underline" % HH) is not None and c.find("{%s}underline" % HH).get("type") not in (None, "NONE"))}

    def bold_twin(self, cid):
        """A charPr the template already has that looks like `cid` in bold (same size, colour, font family)."""
        base = self.char_desc(cid)
        if base is None:
            return None
        if base["bold"]:
            return cid
        best = None
        for other in self.chars:
            d = self.char_desc(other)
            if not d["bold"] or d["height"] != base["height"] or d["color"] != base["color"] or d["underline"] != base["underline"]:
                continue
            score = 2 if d["fontref"] == base["fontref"] else (1 if d["family"] and d["family"] == base["family"] else 0)
            if score and (best is None or score > best[0]):
                best = (score, other)
        return best[1] if best else None

    def centered_para(self, used=()):
        """A paraPr the template already has that centres a plain line (no numbering, no indents): for a figure legend.
        Ones the body already uses come first."""
        best = None
        for p in self.root.iter("{%s}paraPr" % HH):
            al = p.find(".//{%s}align" % HH)
            hd = p.find(".//{%s}heading" % HH)
            if al is None or al.get("horizontal") != "CENTER" or (hd is not None and hd.get("type") not in (None, "NONE")):
                continue
            if any(int(m.get("value", 0) or 0) for m in p.iter() if ln(m) in ("left", "right", "intent")):
                continue
            ls = p.find(".//{%s}lineSpacing" % HH)
            pct = int(ls.get("value", 160)) if ls is not None and ls.get("type") == "PERCENT" else 999
            key = (0 if p.get("id") in used else 1, abs(pct - 130))
            if best is None or key < best[0]:
                best = (key, p.get("id"))
        return best[1] if best else None

    def style_by_name(self, *names):
        for s in self.styles:
            if (s.get("name") or "").strip().lower() in [n.lower() for n in names] or (s.get("engName") or "").strip().lower() in [n.lower() for n in names]:
                return s
        return None


# ---------------------------------------------------------------- text with inline marks
MARK = re.compile(r"\*\*(.+?)\*\*|\[\^(\w+)\]")


def segments(text):
    """'**lead**: rest[^1]' -> [("bold", "lead"), ("text", ": rest"), ("fn", "1")]"""
    out, pos = [], 0
    for m in MARK.finditer(text):
        if m.start() > pos:
            out.append(("text", text[pos:m.start()]))
        out.append(("bold", m.group(1)) if m.group(1) is not None else ("fn", m.group(2)))
        pos = m.end()
    if pos < len(text):
        out.append(("text", text[pos:]))
    return out


class Builder:
    def __init__(self, comp, footnotes=None):
        self.c = comp
        self.head = Header(comp.doc.z.read("Contents/header.xml"))
        self.footnotes = {str(k): v for k, v in (footnotes or {}).items()}
        self.fn_used = []
        self._fn_shape = None

    # ---------------- footnotes
    def fn_shape(self):
        """(paraPr, style id, charPr, suffix char) of a footnote, from a footnote the template has or its footnote style."""
        if self._fn_shape is None:
            shape = None
            for name in self.c.doc.sections:
                for fn in self.c.doc.trees[name].iter(q("footNote")):
                    p = fn.find(".//" + q("p"))
                    r = p.find(q("run")) if p is not None else None
                    fmt = fn.find(".//" + q("autoNumFormat"))
                    if p is not None and r is not None:
                        shape = (p.get("paraPrIDRef"), p.get("styleIDRef"), r.get("charPrIDRef"),
                                 (fmt.get("suffixChar") if fmt is not None else ")") or ")")
                        break
                if shape:
                    break
            if shape is None:
                st = self.head.style_by_name("각주", "Footnote", "footnote text")
                suffix = ")"
                for fp in self.c.root.iter(q("footNotePr")):
                    fmt = fp.find(q("autoNumFormat"))
                    if fmt is not None:
                        suffix = fmt.get("suffixChar") or ""
                    break
                if st is not None:
                    shape = (st.get("paraPrIDRef"), st.get("id"), st.get("charPrIDRef"), suffix)
            self._fn_shape = shape or False
        return self._fn_shape or None

    def footnote_ctrl(self, key):
        text = self.footnotes.get(str(key))
        shape = self.fn_shape()
        if text is None or shape is None:
            self.c.warnings.append(f"footnote [^{key}] " + ("has no text" if text is None else "cannot be built: the template has no footnote style") + "; mark dropped")
            return None
        n = len(self.fn_used) + 1
        self.fn_used.append(key)
        para_pr, style, char_pr, suffix = shape
        ctrl = etree.Element(q("ctrl"))
        fn = etree.SubElement(ctrl, q("footNote"), number=str(n), suffixChar=str(ord(suffix[0])) if suffix else "0", instId=self.c.fresh())
        sl = etree.SubElement(fn, q("subList"), id="", textDirection="HORIZONTAL", lineWrap="BREAK", vertAlign="TOP",
                              linkListIDRef="0", linkListNextIDRef="0", textWidth="0", textHeight="0", hasTextRef="0", hasNumRef="0")
        p = etree.SubElement(sl, q("p"), id="0", paraPrIDRef=para_pr, styleIDRef=style, pageBreak="0", columnBreak="0", merged="0")
        r = etree.SubElement(p, q("run"), charPrIDRef=char_pr)
        an = etree.SubElement(etree.SubElement(r, q("ctrl")), q("autoNum"), num=str(n), numType="FOOTNOTE")
        etree.SubElement(an, q("autoNumFormat"), type="DIGIT", userChar="", prefixChar="", suffixChar=suffix, supscript="0")
        etree.SubElement(r, q("t")).text = " " + text
        return ctrl

    # ---------------- text into a paragraph
    def put_text(self, p, text):
        """Replace the text of paragraph p (top-level or inside a cell/shape), keeping its first text run's look."""
        runs = p.findall(q("run"))
        text_runs = [r for r in runs if r.find(q("t")) is not None or not len(r)]
        base = (text_runs or runs or [None])[0]
        cid = base.get("charPrIDRef") if base is not None else "0"
        children = list(p)
        pos = children.index(base) if base is not None else (
            children.index(p.find(q("linesegarray"))) if p.find(q("linesegarray")) is not None else len(children))
        for r in text_runs:                                   # runs holding objects or controls stay where they are
            pos -= 1 if list(p).index(r) < pos else 0
            p.remove(r)
        bold = None
        new_runs = []
        for kind, val in segments(text):
            if kind == "fn":
                ctrl = self.footnote_ctrl(val)
                if ctrl is not None:
                    if not new_runs:
                        new_runs.append(etree.Element(q("run"), charPrIDRef=cid))
                    new_runs[-1].append(ctrl)
                continue
            use = cid
            if kind == "bold":
                bold = self.head.bold_twin(cid) if bold is None else bold
                if bold:
                    use = bold
                else:
                    self.c.warnings.append(f"bold text {val[:20]!r}: the template has no bold twin of charPr {cid}; written plain")
            last = new_runs[-1] if new_runs else None
            if not (last is not None and last.get("charPrIDRef") == use and len(last) and last[-1].tag == q("t")):
                last = etree.Element(q("run"), charPrIDRef=use)
                etree.SubElement(last, q("t"))
                new_runs.append(last)
            t = last[-1]
            for k, piece in enumerate(val.split(chr(10))):         # chr(10) = a line break inside the paragraph
                if k:
                    lb = etree.SubElement(t, q("lineBreak"))
                    lb.tail = piece
                elif len(t):
                    t[-1].tail = (t[-1].tail or "") + piece
                else:
                    t.text = (t.text or "") + piece
        if not new_runs:
            r = etree.Element(q("run"), charPrIDRef=cid)
            etree.SubElement(r, q("t"))
            new_runs.append(r)
        for k, r in enumerate(new_runs):
            p.insert(pos + k, r)

    # ---------------- entry point
    def build(self, b):
        idx = int(b["like"])
        if not 0 <= idx < len(self.c.tops):
            self.c.warnings.append(f"like {idx}: no such paragraph in the template body; block skipped")
            return []
        p = copy.deepcopy(self.c.tops[idx])
        for cache in list(p.iter(q("linesegarray"))):
            cache.getparent().remove(cache)
        for el in list(p.iter(q("secPr"))) + [c for c in p.iter(q("ctrl")) if c.find(q("colPr")) is not None
                                               or c.find(q("header")) is not None or c.find(q("footer")) is not None]:
            if el.getparent() is not None:                      # never duplicate the section/column definition, nor a page
                el.getparent().remove(el)                       # header/footer (the new block takes the one in force where it lands)
        p.set("id", self.c.fresh())
        for el in p.iter():
            if ln(el) in ("tbl", "pic", "container", "rect", "ellipse", "line", "polygon", "curve", "arc", "textart", "equation", "ole") and el.get("id") not in (None, "0"):
                el.set("id", self.c.fresh())
            if el.get("instid") not in (None, "0"):
                el.set("instid", self.c.fresh())
        tbl = next((c for c in p.iter(q("tbl"))), None)
        pic = next((c for c in p.iter(q("pic"))), None)
        if b.get("chart") and pic is not None:
            self.native_figure(p, tbl, pic, b)
        elif b.get("src"):
            if pic is None:
                self.c.warnings.append(f"like {idx}: the exemplar holds no picture; picture block skipped")
                return []
            self.figure(p, tbl, pic, b)
        elif b.get("rows") is not None:
            if tbl is None:
                self.c.warnings.append(f"like {idx}: the exemplar holds no table; table block skipped")
                return []
            self.table(tbl, b)
        elif "text" in b and b.get("old"):
            hit = [x for x in p.iter(q("p")) if "".join(t.text or "" for t in x.iter(q("t"))).strip() == b["old"].strip()]
            if hit:
                self.put_text(hit[0], b["text"])
                if chr(10) in b["text"]:
                    grow_text_box(hit[0], b["text"].count(chr(10)), self.head, self.c.warnings)
            else:
                self.c.warnings.append(f"like {idx}: text {b['old']!r} not found in the exemplar; nothing replaced")
        elif "text" in b:
            if tbl is None and not any(ln(e) in ("rect", "container", "ellipse") for e in p.iter()):
                self.put_text(p, b["text"])
            else:
                self.box_text(p, b["text"], idx)
        if "page_break" in b:
            p.set("pageBreak", "1" if b["page_break"] else "0")
        return [p]

    def box_text(self, p, text, idx):
        """The text of a label/box exemplar (a table or shape with a short text): the longest text paragraph inside gets it."""
        inner = [x for x in p.iter(q("p")) if x is not p and "".join(t.text or "" for t in x.iter(q("t"))).strip()]
        if not inner:
            self.c.warnings.append(f"like {idx}: no text inside the box exemplar; text not placed: {text[:30]!r}")
            return
        own = lambda x: "".join(t.text or "" for t in x.iter(q("t"))).strip()
        m = re.match(r"^\s*(\S{1,4}[.)])\s+(.+)$", text)
        if len(inner) >= 2 and re.fullmatch(r"\S{1,4}[.)]", own(inner[0])) and m:
            self.put_text(inner[0], m.group(1) + " ")         # "Ⅰ. | 출퇴근 실태": the number and the title in their own cells
            self.put_text(inner[1], " " + m.group(2))
            for x in inner[2:]:
                self.put_text(x, "")
            return
        target = max(inner, key=lambda x: len(own(x)))
        self.put_text(target, text)

    # ---------------- figure block with a native (editable) Hancom chart in place of the picture
    def native_figure(self, p, tbl, pic, b):
        import chart_ml
        xml = chart_ml.build_chart(b["chart"])
        ex_w = int(pic.find(q("curSz")).get("width") or 0) or int(pic.find(q("sz")).get("width"))
        ex_h = int(pic.find(q("curSz")).get("height") or 0) or int(pic.find(q("sz")).get("height"))
        w = int(b.get("width") or ex_w)
        h = int(b.get("height") or (w * ex_h / ex_w if ex_w else w * 0.5))
        h = min(h, int(self.c.body_h * 0.45))
        part = self.c.next_chart_part()
        self.c.new_parts.append((part, xml))
        ch = etree.fromstring(self.c.CHART_SKELETON)
        ch.set("id", self.c.fresh())
        ch.set("chartIDRef", part)
        for el in ch.iter():
            if ln(el) == "sz":
                el.set("width", str(w))
                el.set("height", str(h))
        spec = b["chart"]
        keys = [(s.get("name", ""), c) for s, c in zip(spec.get("series") or [], spec.get("colors") or [])]
        legend_h = LEGEND_LINE if spec.get("legend") == "outside" and len(keys) > 1 else 0
        if legend_h:                                   # the legend line takes its height from the chart, the box keeps its size
            for el in ch.iter():
                if ln(el) == "sz":
                    el.set("height", str(h - legend_h))
        pic.getparent().replace(pic, ch)
        if tbl is not None:
            self._unit_cell(tbl, ch, b, part)
        if legend_h:
            self._legend(tbl, ch, keys, part)

    def _legend(self, tbl, ch, keys, name):
        """A legend line above the chart: a small filled square (a rectangle object, no new styles) and the series name for
        each series, centred with a paraPr the template has, in the charPr of the unit line (else the chart's own)."""
        p = ch
        while ln(p) != "p":
            p = p.getparent()
        cpr = p.find(q("run")).get("charPrIDRef")
        if tbl is not None:
            for x in tbl.iter(q("run")):
                if ch not in x.iter() and "".join(t.text or "" for t in x.iter(q("t"))).strip():
                    cpr = x.get("charPrIDRef")
                    break
        used = {x.get("paraPrIDRef") for name_ in self.c.doc.sections for x in self.c.doc.trees[name_].iter(q("p"))}
        ppr = self.head.centered_para(used)
        if ppr is None:
            self.c.warnings.append(f"figure {name}: the template has no centred paragraph shape; the legend line is left-aligned")
        leg = etree.Element(q("p"), {k: v for k, v in p.attrib.items()})
        if ppr:
            leg.set("paraPrIDRef", ppr)
        size = int(int(self.head.chars[cpr].get("height", 800)) * 0.7) if cpr in self.head.chars else 560
        for i, (label, colour) in enumerate(keys):
            r = etree.SubElement(leg, q("run"), {"charPrIDRef": cpr})
            if i:
                etree.SubElement(r, q("t")).text = "     "
            r.append(etree.fromstring(legend_rect(self.c.fresh(), colour, size)))
            etree.SubElement(r, q("t")).text = " " + label
        p.addprevious(leg)
        tc = leg.getparent()
        while tc is not None and ln(tc) != "tc":
            tc = tc.getparent()
        sz = tc.find(q("cellSz")) if tc is not None else None
        if sz is not None:
            sz.set("height", str(int(sz.get("height")) + LEGEND_LINE))

    UNIT_LIKE = re.compile(r"^\s*[(（<\[]?\s*(단위|unit|base|자료|출처|주\s*[):：])", re.I)

    def _unit_cell(self, tbl, obj, b, name):
        """Size the cell holding the chart/picture, then fill the box's text cells: a cell whose exemplar text reads like a
        unit line ("(단위: ...)", "base = ...") takes the block's unit, any other text cell (a question or title band)
        takes its caption. Text the box has no cell for is reported, never dropped silently."""
        holder = next(tc for tc in tbl.iter(q("tc")) if obj in tc.iter())
        sz = holder.find(q("cellSz"))
        if sz is not None:
            m = holder.find(q("cellMargin"))
            pad = (int(m.get("top", 0)) + int(m.get("bottom", 0))) if m is not None else 0
            sz.set("height", str(int(obj.find(q("sz")).get("height")) + pad + 200))
        text = lambda x: "".join(t.text or "" for t in x.iter(q("t"))).strip()
        cells = [tc for tc in tbl.iter(q("tc")) if tc is not holder]
        slots = {"unit": [], "caption": []}
        for tc in cells:
            for x in tc.iter(q("p")):
                if text(x):
                    slots["unit" if self.UNIT_LIKE.match(text(x)) else "caption"].append(x)
        empty = [x for tc in cells for x in tc.iter(q("p")) if not text(x)]
        for key in ("unit", "caption"):
            val = b.get(key)
            if slots[key]:
                self.put_text(slots[key][0], val or "")
                for x in slots[key][1:]:
                    self.put_text(x, "")
                if not val and key == "caption":
                    self.c.warnings.append(f"figure {name}: its box has a title/question cell, but the block has no caption; the cell is left empty")
            elif val and not slots["unit"] and not slots["caption"] and empty:
                self.put_text(empty[0], val)
                empty = empty[1:]
            elif val:
                self.c.warnings.append(f"figure {name}: the exemplar box has no cell for the {key} {val!r}; written nowhere")

    # ---------------- figure block
    def figure(self, p, tbl, pic, b):
        data, ext, pw, ph, name = self.c.load_image(b)
        ex_w = int(pic.find(q("curSz")).get("width") or 0) or int(pic.find(q("sz")).get("width"))
        tw = self.c.text_width()
        w = int(b.get("width") or min(ex_w if ex_w >= 0.4 * tw else int(tw * 0.9), tw))
        h = int(w * ph / pw)
        ex_h = int(pic.find(q("sz")).get("height") or 0) if pic.find(q("sz")) is not None else 0
        # as tall as the template's own figure is fine (its text then stays the size it was drawn at)
        cap = int(b.get("max_height") or max(self.c.body_h * 0.45, min(ex_h, self.c.body_h * 0.85)))
        if h > cap:
            w, h = int(w * cap / h), cap
        self.c.set_pic(pic, self.c.register_image(data, ext), w, h, pw, ph, name)
        if tbl is not None:
            self._unit_cell(tbl, pic, b, name)

    # ---------------- tables
    @staticmethod
    def cell_text(tc):
        return "".join(t.text or "" for t in tc.iter(q("t"))).strip()

    @staticmethod
    def is_num(s):
        return bool(re.fullmatch(r"[-−+]?\(?[\d,]*\.?\d+\)?%?|-|", s.strip()))

    def row_looks(self, tbl):
        trs = tbl.findall(q("tr"))
        cells = [tr.findall(q("tc")) for tr in trs]
        full = [i for i, cs in enumerate(cells) if all((c.find(q("cellSpan")).get("rowSpan"), c.find(q("cellSpan")).get("colSpan")) == ("1", "1") for c in cs)]
        ncol = int(tbl.get("colCnt"))
        complete = [i for i in full if len(cells[i]) == ncol] or full or list(range(len(trs)))
        head = complete[0]
        total = next((i for i in complete[1:] if any(w in self.cell_text(cells[i][0]) for w in TOTAL_WORDS)), None)
        nums = [i for i in complete[1:] if i != total and sum(bool(self.cell_text(c)) and self.is_num(self.cell_text(c)) for c in cells[i][1:]) >= 1]
        group = next((i for i in complete[1:] if i != total and self.cell_text(cells[i][0]) and not any(self.cell_text(c) for c in cells[i][1:])), None)
        body_pool = nums or [i for i in complete[1:] if i != total] or [head]
        last = complete[-1] if len(complete) > 1 else head
        body = next((i for i in body_pool if i != last), body_pool[0])
        return {"head": cells[head], "total": cells[total] if total is not None else None, "group": cells[group] if group is not None else None,
                "body": cells[body], "last": cells[last]}

    @staticmethod
    def est(s, pt):
        w = 0
        for ch in s:
            o = ord(ch)
            w += 1.0 if o > 0x2E80 else (0.56 if ch.isdigit() else (0.3 if ch in ",.'" else (0.35 if ch in "()-−·/: " else (0.9 if ch == "%" else 0.6))))
        return int(w * pt * 100)

    def widths(self, rows, total_w, margin, pt, tpl_widths):
        ncol = len(rows[0])
        if len(tpl_widths) == ncol:                              # same shape as the exemplar: its own column widths
            return [int(x * total_w / sum(tpl_widths)) for x in tpl_widths[:-1]] + [None], margin
        body = rows[1:] or rows
        text_cols = [c for c in range(ncol) if c == 0 or not all(self.is_num(r[c]) for r in body)]
        for m, use_head in ((margin, True), (margin, False), (int(margin * 0.55), False), (int(margin * 0.28), False)):
            pad = 2 * m + 150
            need, capped = [], []
            for c in range(ncol):
                pool = [r for r in body if not (c == 0 and any(w in r[0] for w in TOTAL_WORDS))] or body   # total labels may wrap
                longest = max(self.est(r[c], pt) for r in pool)
                if c in text_cols:
                    cap = int(total_w * (0.26 if c == 0 else 0.18))
                    if longest + pad > cap and c != 0:
                        capped.append(c)
                    need.append(min(longest + pad, cap))   # long text wraps
                else:
                    head_word = max((self.est(w, pt) for w in rows[0][c].split()), default=0) if use_head else 0
                    need.append(max(longest, head_word) + pad)
            if sum(need) <= total_w:
                extra = total_w - sum(need)
                # spare width goes to the text columns that had to wrap, else to the number columns
                grow = capped or [c for c in range(ncol) if c not in text_cols] or list(range(1, ncol)) or [0]
                ws = list(need)
                for c in grow:
                    ws[c] += extra / len(grow)
                return [int(x) for x in ws[:-1]] + [None], m
        ws = [int(x * total_w / sum(need)) for x in need]
        self.c.warnings.append(f"table {rows[0][:3]}: too wide for the page even with narrow cell padding; columns squeezed")
        return ws[:-1] + [None], int(margin * 0.28)

    def table(self, tbl, b):
        rows = [[str(x) for x in r] for r in b["rows"]]
        ncol = max(len(r) for r in rows)
        rows = [r + [""] * (ncol - len(r)) for r in rows]
        looks = self.row_looks(tbl)
        tpl_widths = [int(tc.find(q("cellSz")).get("width")) for tc in looks["head"]] if len(looks["head"]) == int(tbl.get("colCnt")) else []
        total_w = int(tbl.find(q("sz")).get("width"))
        inm = tbl.find(q("inMargin"))
        margin = int(inm.get("left", 510)) if inm is not None else 510
        body_cell = looks["body"][min(1, len(looks["body"]) - 1)]
        r0 = body_cell.find(".//" + q("run"))
        pt = ((self.c.doc.head.char(r0.get("charPrIDRef")) or {}).get("pt") or 9) if r0 is not None else 9
        ws, m = self.widths(rows, total_w, margin, pt, tpl_widths)
        ws[-1] = total_w - sum(ws[:-1])
        if m != margin:
            for tc_m in [inm] if inm is not None else []:
                tc_m.set("left", str(m)); tc_m.set("right", str(m))
            self.c.warnings.append(f"table {rows[0][:3]}: cell padding {margin} -> {m} so the columns fit")
        old_trs = tbl.findall(q("tr"))
        insert_at = list(tbl).index(old_trs[0])
        for tr in old_trs:
            tbl.remove(tr)
        hdr = int(b.get("header_rows", 1))
        total_rows = set(b.get("total_rows") or [])
        if looks["total"] is not None:                        # a summary block at the end (total + reference rows) shares the total look
            first_total = next((ri for ri in range(hdr, len(rows)) if any(w in rows[ri][0] for w in TOTAL_WORDS)), None)
            if first_total is not None and len(rows) - first_total <= 3:
                total_rows |= set(range(first_total, len(rows)))
        heights = [int(tc.find(q("cellSz")).get("height") or 0) for tr in old_trs[1:] for tc in tr.findall(q("tc"))
                   if tc.find(q("cellSpan")).get("rowSpan") == "1"]
        body_h = min([h for h in heights if h > 0] or [1000])
        head_h = min(int(looks["head"][0].find(q("cellSz")).get("height") or body_h), int(body_h * 1.6))
        for ri, row in enumerate(rows):
            if ri < hdr:
                kind = "head"
            elif ri in total_rows or (looks["total"] is not None and any(w in row[0] for w in TOTAL_WORDS)):
                kind = "total"
            elif looks["group"] is not None and row[0].strip() and not any(x.strip() for x in row[1:]):
                kind = "group"
            elif ri == len(rows) - 1:
                kind = "last"
            else:
                kind = "body"
            proto = looks[kind] or looks["body"]
            mid = proto[1:-1] or proto
            tr = etree.Element(q("tr"))
            for ci, val in enumerate(row):
                src = proto[0] if ci == 0 else (proto[-1] if ci == ncol - 1 else mid[min(len(mid) - 1, 1 if len(mid) > 1 else 0)])
                tc = copy.deepcopy(src)
                for cache in list(tc.iter(q("linesegarray"))):
                    cache.getparent().remove(cache)
                sl = tc.find(q("subList"))
                ps = sl.findall(q("p"))
                for extra in ps[1:]:
                    sl.remove(extra)
                self.put_text(ps[0], val)
                tc.find(q("cellAddr")).set("colAddr", str(ci))
                tc.find(q("cellAddr")).set("rowAddr", str(ri))
                tc.find(q("cellSpan")).set("colSpan", "1")
                tc.find(q("cellSpan")).set("rowSpan", "1")
                tc.find(q("cellSz")).set("width", str(ws[ci]))
                tc.find(q("cellSz")).set("height", str(head_h if kind == "head" else body_h))   # a minimum: Hangul grows it
                tc.set("name", "")
                tr.append(tc)
            tbl.insert(insert_at + ri, tr)
        tbl.set("rowCnt", str(len(rows)))
        tbl.set("colCnt", str(ncol))
        cap = tbl.find(q("caption"))
        unit = b.get("unit")
        if cap is not None:
            ps = [x for x in cap.iter(q("p"))]
            if unit:
                self.put_text(ps[0], unit)
                for x in ps[1:]:
                    x.getparent().remove(x)
            else:
                tbl.remove(cap)
        elif unit:
            self.c.warnings.append(f"table {rows[0][:3]}: the exemplar table has no caption slot for the unit {unit!r}; give the unit its own block")


# ---------------------------------------------------------------- contents lists (static "Title<tab> 12" entries)
def toc_entry_title(p):
    """'Title' when paragraph p is a static contents entry ('Title<tab/> 12'), else None."""
    for t in p.iter(q("t")):
        tab = t.find(q("tab"))
        if tab is not None and re.fullmatch(r"\s*\d*\s*", tab.tail or ""):
            return ((t.text or "") + "".join((c.text or "") + (c.tail or "") for c in t if c is not tab and list(t).index(c) < list(t).index(tab))).strip()
    return None


def toc_lists(tops, upto):
    """Contents entry lists in the first `upto` top-level paragraphs: [[entry paragraph, ...], ...] in document order.
    Entries that share one container (a table cell, or the section itself) and follow each other form one list."""
    lists = []
    for top in tops[:upto]:
        groups = []                                  # [(container element, [entries])]; the element itself is the key
        for p in top.iter(q("p")):
            if p is top and any(True for _ in top.iter(q("tbl"))):
                continue
            if toc_entry_title(p) is not None:
                par = p.getparent()
                for g in groups:
                    if g[0] is par:
                        g[1].append(p)
                        break
                else:
                    groups.append((par, [p]))
        lists += [g[1] for g in groups]
    return lists


def rebuild_toc_list(comp, entries, titles, warnings):
    """Rewrite one contents list so it names `titles` (page numbers 0; update-toc.py fills them). The first entry
    keeps the look of the template's first entry, the others the look of its second; blank separators between the
    template's entries are repeated while the list is not longer than the template's, else dropped (the list must
    still fit its box)."""
    parent = entries[0].getparent()
    sib = list(parent)
    first_i, last_i = sib.index(entries[0]), sib.index(entries[-1])
    between = [x for x in sib[first_i:last_i + 1] if x not in entries]
    sep = between[0] if between and len(between) >= len(entries) - 1 else None
    if sep is not None and len(titles) > len(entries):
        warnings.append(f"contents list grew from {len(entries)} to {len(titles)} entries: blank lines between entries dropped so it fits its box")
        sep = None
    protos = [entries[0], entries[1] if len(entries) > 1 else entries[0]]
    seg = entries[0].find(".//" + q("lineseg"))
    line_h = (int(seg.get("vertsize", 0)) + int(seg.get("spacing", 0))) if seg is not None else 1600
    n_before = len(parent.findall(q("p")))
    for x in sib[first_i:last_i + 1]:
        parent.remove(x)
    pos = first_i
    for k, title in enumerate(titles):
        if k and sep is not None:
            s = copy.deepcopy(sep)
            for c in list(s.iter(q("linesegarray"))):
                c.getparent().remove(c)
            parent.insert(pos, s)
            pos += 1
        e = copy.deepcopy(protos[0 if k == 0 else 1])
        for c in list(e.iter(q("linesegarray"))):
            c.getparent().remove(c)
        for t in e.iter(q("t")):
            tab = t.find(q("tab"))
            if tab is not None:
                for c in list(t):
                    if c is not tab:
                        t.remove(c)
                t.text = title
                tab.tail = " 0"
                break
        parent.insert(pos, e)
        pos += 1
    for c in list(parent.getparent().iter(q("linesegarray"))) if parent.getparent() is not None else []:
        c.getparent().remove(c)
    grow = (len(parent.findall(q("p"))) - n_before) * line_h
    if grow > 0:
        absorb_growth(parent, grow, line_h, warnings)
    comp.mark_dirty(parent)


def insert_toc_entries(comp, after, items, warnings):
    """Add contents entries right after entry paragraph `after`: items = [(prototype entry paragraph, title)]. Each new
    entry is a copy of its prototype (an entry of the same level elsewhere in the list: same paragraph and character
    shape, same tab leader, same leading spaces) with the title replaced and page number 0 (update-toc.py fills it). A
    blank line goes before a new entry only when the template puts one before its prototype. The box the list sits in
    gives back spare row height for the new lines."""
    parent = after.getparent()
    sib = list(parent)
    i = sib.index(after)
    blank = lambda x: x is not None and ln(x) == "p" and not "".join(t.text or "" for t in x.iter(q("t"))).strip() \
        and not any(ln(c) in ("tbl", "pic", "ctrl") for c in x.iter())

    def sep_before(proto):
        prev = proto.getprevious()
        return prev if blank(prev) and prev.getprevious() is not None and toc_entry_title(prev.getprevious()) is not None else None
    seg = after.find(".//" + q("lineseg"))
    line_h = (int(seg.get("vertsize", 0)) + int(seg.get("spacing", 0))) if seg is not None else 1600
    n_before = len(parent.findall(q("p")))
    pos = i + 1
    for proto, title in items:
        sep = sep_before(proto)
        if sep is not None:
            x = copy.deepcopy(sep)
            for c in list(x.iter(q("linesegarray"))):
                c.getparent().remove(c)
            parent.insert(pos, x)
            pos += 1
        e = copy.deepcopy(proto)
        for c in list(e.iter(q("linesegarray"))):
            c.getparent().remove(c)
        if e.get("id") not in (None, "0", "2147483648"):
            e.set("id", comp.fresh())
        for t in e.iter(q("t")):
            tab = t.find(q("tab"))
            if tab is not None:
                lead = re.match(r"^[ \u3000]*", t.text or "").group(0)     # the list's own indent of that level
                for c in list(t):
                    if c is not tab:
                        t.remove(c)
                t.text = lead + title.strip()
                tab.tail = " 0"
                break
        parent.insert(pos, e)
        pos += 1
    for c in list(parent.getparent().iter(q("linesegarray"))) if parent.getparent() is not None else []:
        c.getparent().remove(c)
    grow = (len(parent.findall(q("p"))) - n_before) * line_h
    if grow > 0:
        absorb_growth(parent, grow, line_h, warnings)
    warnings.append(f"contents: {len(items)} entr{'y' if len(items) == 1 else 'ies'} added after {toc_entry_title(after)!r}")
    comp.mark_dirty(parent)


def replace_toc_entries(comp, flat, items, warnings):
    """A contents list for a new body: the new entries (copies of template entries of the same level) go where the first
    template entry stands, every template entry after it goes, with the blank lines between them. A box or cell that
    held template entries only is left empty (its frame stays) and reported."""
    first = flat[0]
    protos = [(copy.deepcopy(pr), t) for pr, t in items]             # prototypes may be among the entries that go
    holders = {e.getparent() for e in flat}
    insert_toc_entries(comp, first, protos, warnings)
    for e in flat:
        parent = e.getparent()
        if parent is None:
            continue
        prev = e.getprevious()
        if prev is not None and ln(prev) == "p" and not "".join(t.text or "" for t in prev.iter(q("t"))).strip() \
                and not any(ln(c) in ("tbl", "pic", "ctrl") for c in prev.iter()) and prev.getprevious() is not None \
                and toc_entry_title(prev.getprevious()) is not None:
            parent.remove(prev)                    # the blank line that separated it from the entry above
        if len(parent.findall(q("p"))) > 1:
            parent.remove(e)
        else:                                      # a cell keeps one (empty) paragraph: Hangul refuses an empty cell
            for r in e.findall(q("run")):
                for c in list(r):
                    r.remove(c)
            for c in list(e.iter(q("linesegarray"))):
                c.getparent().remove(c)
        comp.mark_dirty(parent)
    # a contents page whose box lost all its entries (a continuation page of a long template list) goes as a whole;
    # a box sharing its page with kept entries stays (an empty cell)
    def top_of(x):
        while x.getparent() is not None and ln(x.getparent()) != "sec":
            x = x.getparent()
        return x
    tops = []
    for h in holders:
        t = top_of(h)
        if t not in tops:
            tops.append(t)
    gone = 0
    for t in tops:
        if any(toc_entry_title(x) is not None for x in t.iter(q("p"))) or t.getparent() is None:
            continue
        if any(ln(c) in ("secPr", "header", "footer", "colPr") for c in t.iter()):
            continue                                   # it carries the section setup or a page header: keep it
        if t not in comp.tops:
            continue
        i = comp.tops.index(t)
        nxt = comp.tops[i + 1] if i + 1 < len(comp.tops) else None
        if t.get("pageBreak") == "1" and nxt is not None and nxt.get("pageBreak") != "1":
            nxt.set("pageBreak", "1")                  # what followed keeps starting a new page
            comp.mark_dirty(nxt)
        comp.top_replace.setdefault(comp.sec_name, []).append((i, i, []))   # the writer drops the paragraph
        gone += 1
    if gone:
        warnings.append(f"contents: {gone} contents page(s) of the template left empty by the new list were removed")


def _para_need(p, line_h):
    objs = [int(sz.get("height", 0)) for o in p.iter() if ln(o) in ("tbl", "pic", "container", "rect") for sz in [o.find(q("sz"))] if sz is not None]
    return max([line_h] + objs)


def absorb_growth(sublist, grow, line_h, warnings):
    """A contents box that got `grow` HWPUNIT taller must still fit its page: take the height back from rows of the
    same table that are taller than their content needs (fixed spacing), bottom row first. The rows keep at least
    what their content needs; the remainder is reported."""
    tc = sublist.getparent()
    tbl = tc.getparent().getparent() if tc is not None and tc.getparent() is not None else None
    if tbl is None or ln(tbl) != "tbl":
        return
    my_row = int(tc.find(q("cellAddr")).get("rowAddr"))
    rows = {}
    for cell in tbl.iter(q("tc")):
        if cell.getparent().getparent() is not tbl:
            continue
        a = cell.find(q("cellAddr"))
        rows.setdefault(int(a.get("rowAddr")), []).append(cell)
    left = grow
    taken = 0
    for r in sorted(rows, reverse=True):
        if r == my_row or left <= 0:
            continue
        single = [c for c in rows[r] if c.find(q("cellSpan")).get("rowSpan") == "1"]
        if not single:
            continue
        need = 0
        for c in single:
            m = c.find(q("cellMargin"))
            pad = int(m.get("top", 0)) + int(m.get("bottom", 0)) if m is not None else 0
            sl = c.find(q("subList"))
            need = max(need, pad + sum(_para_need(x, line_h) for x in (sl.findall(q("p")) if sl is not None else [])))
        h = max(int(c.find(q("cellSz")).get("height")) for c in single)
        cut = min(max(0, h - need), left)
        if cut <= 0:
            continue
        for c in single:
            c.find(q("cellSz")).set("height", str(int(c.find(q("cellSz")).get("height")) - cut))
        for c in (x for cs in rows.values() for x in cs):              # cells spanning this row shrink too
            a, sp = c.find(q("cellAddr")), c.find(q("cellSpan"))
            r0, n = int(a.get("rowAddr")), int(sp.get("rowSpan"))
            if n > 1 and r0 <= r < r0 + n:
                c.find(q("cellSz")).set("height", str(int(c.find(q("cellSz")).get("height")) - cut))
        left -= cut
        taken += cut
    if left > 0:                                       # second step: bottom padding of the grown cell and of empty rows below it
        targets = [tc] + [c for r in sorted(rows) if r > my_row for c in rows[r]
                          if c.find(q("cellSpan")).get("rowSpan") == "1" and not "".join(t.text or "" for t in c.iter(q("t"))).strip()]
        for c in targets:
            m = c.find(q("cellMargin"))
            if m is None or left <= 0:
                continue
            b = int(m.get("bottom", 0))
            if b:
                m.set("bottom", "0")
                if c is not tc:
                    sz_c = c.find(q("cellSz"))
                    row_cells = [x for x in rows[int(c.find(q("cellAddr")).get("rowAddr"))] if x.find(q("cellSpan")).get("rowSpan") == "1"]
                    for x in row_cells:
                        x.find(q("cellSz")).set("height", str(max(0, int(x.find(q("cellSz")).get("height")) - b)))
                        mx = x.find(q("cellMargin"))
                        if mx is not None:
                            mx.set("bottom", "0")
                left -= b
                taken += b
    sz = tbl.find(q("sz"))
    if sz is not None and taken:
        sz.set("height", str(int(sz.get("height")) + grow - taken))
    warnings.append(f"contents box grew by {grow} HWPUNIT: {taken} taken back from rows with spare height"
                    + ("" if left <= 0 else f"; {left} could not be absorbed, check that the contents page still fits"))


def grow_text_box(p, extra_lines, head, warnings):
    """A text box (drawText of a rect, possibly inside a grouped container) whose text gained line breaks grows by that
    many lines; its top edge stays where it is and the group grows with it."""
    rect = p
    while rect is not None and ln(rect) != "rect":
        rect = rect.getparent()
    if rect is None:
        return
    run = p.find(q("run"))
    pt_h = int((head.chars.get(run.get("charPrIDRef")) if run is not None else None).get("height", 1000)) if run is not None and head.chars.get(run.get("charPrIDRef")) is not None else 1000
    add = int(extra_lines * pt_h * 1.6)
    org_h = int(rect.find(q("orgSz")).get("height"))
    scas = rect.find(q("renderingInfo")).findall("{%s}scaMatrix" % HC)
    own = scas[-1]
    cur = org_h * float(own.get("e5"))
    own.set("e5", "%.6f" % ((cur + add) / org_h))
    for c in list(rect.iter(q("linesegarray"))):
        c.getparent().remove(c)
    cont = rect.getparent()
    if cont is not None and ln(cont) == "container":
        for tag in ("orgSz", "sz"):
            el = cont.find(q(tag))
            if el is not None:
                el.set("height", str(int(el.get("height")) + add))
        ri = cont.find(q("rotationInfo"))
        if ri is not None:
            ri.set("centerY", str(int(cont.find(q("orgSz")).get("height")) // 2))
    warnings.append(f"text box grew by {extra_lines} line(s) ({add} HWPUNIT) for a title with a line break")
