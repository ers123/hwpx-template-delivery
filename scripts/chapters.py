"""Chapter structure of report templates: Hancom outline headings and chapter divider pages.

Outline headings: a template whose headings use "개요(OUTLINE)" paragraph properties gets its numbers ("제^1장", "^2.",
"^3)") from Hancom. New headings are cloned from those paragraphs and typed numbers are removed from the text.
Chapter dividers: a page made of a table with a "제N장" cell, a chapter-name cell and (optionally) a cell listing the
sections. The first chapter's divider (front matter) is rewritten; a copy, with the blank pages that follow it in the
template, is put before every later chapter.
"""
import copy
import re

from hwpx_parts import cell_own_text, kid, kids, ln, set_slot_text, slot_text, tags

NUMBER = r"(?:\d{1,2}|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+)"
DIVIDER_NO = re.compile(r"\s*(제\s*\d{1,2}\s*[장편부]|(?:PART|Part|CHAPTER|Chapter)\s*" + NUMBER + r")\s*")
LIST_ITEM = re.compile(r"^\s*\d{1,2}\s*[.)]\s*")
OBJECTS = ("tbl", "pic", "rect", "container", "chart", "ole", "equation", "secPr")


def has(el, *names):
    return any(next(iter(tags(el, n)), None) is not None for n in names)


def text_of(p):
    return "".join("".join(t.itertext()) for t in tags(p, "t"))


def own_ts(p):
    """The paragraph's own text nodes: not the headers, footnotes or text boxes carried by its controls."""
    return [t for run in kids(p, "run") for t in kids(run, "t")]


def line_of(p):
    return "".join("".join(t.itertext()) for t in own_ts(p))


def is_blank(p):
    return not text_of(p).strip() and not has(p, *OBJECTS)


def put_line(p, value):
    """Make `value` the whole text of a paragraph (first text node keeps its run's look)."""
    ts = own_ts(p)
    if not ts:
        run = kid(p, "run")
        if run is None:
            return
        t = run.makeelement(run.tag.rsplit("}", 1)[0] + "}t", {})
        run.append(t)
        ts = [t]
    holder = next((t for t in ts if slot_text(t).strip()), ts[0])
    for t in ts:
        for child in list(t):
            t.remove(child)
        t.text = ""
    set_slot_text(holder, value)
    cache = kid(p, "linesegarray")
    if cache is not None:
        p.remove(cache)


def outline_paragraph_props(header_xml):
    """-> ({paraPr id: outline level 0..}, {level: number format such as "제^1장"})"""
    levels = {}
    for m in re.finditer(r'<hh:paraPr id="(\d+)"[^>]*?(?<!/)>(.*?)</hh:paraPr>', header_xml, re.S):
        h = re.search(r'<hh:heading type="OUTLINE"[^>]*?level="(\d+)"', m.group(2))
        if h:
            levels[m.group(1)] = int(h.group(1))
    formats = {}
    num = re.search(r"<hh:numbering id=.*?</hh:numbering>", header_xml, re.S)
    if num:
        for m in re.finditer(r'<hh:paraHead [^>]*?level="(\d+)"[^>]*?(?<!/)>([^<]*)</hh:paraHead>', num.group(0)):
            formats[int(m.group(1)) - 1] = m.group(2)
    return levels, formats


class Chapters:
    def __init__(self, composer):
        self.c = composer
        header = composer.doc.z.read("Contents/header.xml").decode("utf-8")
        self.props, self.formats = outline_paragraph_props(header)
        cands = {}
        for i, p in enumerate(composer.tops):
            level = self.props.get(p.get("paraPrIDRef"))
            if level is not None and line_of(p).strip() and not has(p, "tbl", "pic"):
                cands.setdefault(level, []).append(i)
        self.exemplar, self.blank_after, self.blank_before = {}, {}, {}
        top = cands.get(0, [])                      # does the template itself start (most) chapters on a new page?
        self.chapter_breaks = len(top) > 1 and sum(composer.tops[i].get("pageBreak") == "1" for i in top[1:]) * 2 > len(top) - 1
        tops = composer.tops
        for level, idx in cands.items():
            clean = [i for i in idx if not has(tops[i], "secPr", "ctrl")] or idx
            self.exemplar[level] = copy.deepcopy(tops[clean[0]])
            after = [tops[i + 1] for i in idx if i + 1 < len(tops) and is_blank(tops[i + 1]) and not has(tops[i + 1], "ctrl")]
            if len(after) * 2 > len(idx):
                self.blank_after[level] = copy.deepcopy(after[0])
            before = [tops[i - 1] for i in idx if i > 0 and is_blank(tops[i - 1]) and not has(tops[i - 1], "ctrl")]
            if len(before) * 2 > len(idx):
                self.blank_before[level] = copy.deepcopy(before[0])
        self.active = 0 in cands and 1 in cands and sum(map(len, cands.values())) >= 3
        self.dividers = self._find_dividers()
        self.trailer = self._find_trailer()
        # copies taken now: the originals are edited or replaced later
        self.body_sample = next((copy.deepcopy(d["top"]) for d in sorted(self.dividers, key=lambda d: (d["sec"] != composer.sec_name, -d["items"]))), None)
        self.item_sample = None
        for d in self.dividers:
            if d["items"]:
                paras = kids(kid(d["cells"][2], "subList"), "p")
                self.item_sample = copy.deepcopy(next(p for p in paras if LIST_ITEM.match(text_of(p))))
                break
        self.chapter_no = 0
        self.plan = []                       # [{"name": chapter name, "sections": [names]}] in document order

    # ------------------------------------------------------------ headings
    def number_pattern(self, level):
        fmt = self.formats.get(level, "")
        if "^" not in fmt:
            return None
        body = r"\s*".join(NUMBER.join(re.escape(x) for x in re.split(r"\^\d", piece)) for piece in re.split(r"(?<=제)|(?=[장편부절])", fmt))
        return re.compile(r"^\s*" + body + r"(?:\s+|(?<=[.)장편부절])\s*|$)")

    def level_of(self, b):
        if b.get("level"):
            return int(b["level"])
        role = str(b.get("role", ""))
        if role.startswith("heading_level"):
            return int(role[-1])
        for level in range(4):                                     # a typed number tells the level
            pat = self.number_pattern(level)
            if pat and pat.match(b.get("text", "")):
                return level + 1
        return 2 if self.dividers else 1                           # with divider pages an unmarked heading is a section, never a new chapter

    def number(self, level, counters):
        out = self.formats.get(level - 1, "")
        for k in range(len(counters)):
            out = out.replace(f"^{k + 1}", str(counters[k]))
        return out

    def prepare(self, content):
        """Resolve every heading: level, text without a typed number ("bare") and the numbered title for the contents."""
        counters, blocks, self.plan = [0] * 7, [], []
        for b in content.get("blocks", []):
            if b["type"] == "heading":
                level = self.level_of(b)
                pat = self.number_pattern(level - 1)
                bare = pat.sub("", b.get("text", ""), count=1).strip() if pat else b.get("text", "").strip()
                if level - 1 not in self.exemplar:
                    b = dict(b, level=level, bare=None, title=b.get("text", ""))
                else:
                    counters[level - 1] += 1
                    counters[level:] = [0] * (7 - level)
                    no = self.number(level, counters)
                    b = dict(b, level=level, bare=bare or b.get("text", ""), title=f"{no} {bare}".strip())
                if level == 1:
                    self.plan.append({"name": b["bare"] or b.get("text", ""), "sections": []})
                elif level == 2 and self.plan:
                    self.plan[-1]["sections"].append(b["bare"] or b.get("text", ""))
            blocks.append(b)
        return dict(content, blocks=blocks)

    def heading_paragraph(self, b):
        p = copy.deepcopy(self.exemplar[b["level"] - 1])
        for run in kids(p, "run"):                                 # page setup / page-number commands belong to one place only
            for child in list(run):
                if ln(child) in ("secPr", "ctrl", "tbl", "pic"):
                    run.remove(child)
            if not len(run):
                p.remove(run)
        put_line(p, b["bare"])
        p.set("id", self.c.fresh())
        p.set("pageBreak", "1" if b.get("page_break") else "0")
        return p

    def blank(self, sample):
        p = copy.deepcopy(sample)
        cache = kid(p, "linesegarray")
        if cache is not None:
            p.remove(cache)
        p.set("id", self.c.fresh())
        p.set("pageBreak", "0")
        return p

    def anchor_first(self, content, keep):
        """The template opens its body with its own (old) outline headings, one of which carries the page setup. Turn that
        paragraph into the first new chapter heading and drop the other old headings, keeping their page-number commands.
        -> (new keep, content without the consumed block, [paragraphs to put right after it])"""
        c, tops, blocks = self.c, self.c.tops, content.get("blocks", [])
        if not (keep and blocks and blocks[0]["type"] == "heading" and blocks[0]["level"] == 1 and blocks[0]["bare"]):
            if keep and any(self.props.get(p.get("paraPrIDRef")) is not None and line_of(p).strip() for p in tops[:keep]):
                c.warnings.append("the kept front part of the body still holds the template's headings: start the blocks with a level 1 heading to replace them")
            return keep, content, []
        first = next((i for i, p in enumerate(tops[:keep]) if self.props.get(p.get("paraPrIDRef")) == 0 and line_of(p).strip()), None)
        if first is None:
            return keep, content, []
        rest = tops[first + 1:keep]
        if any(has(p, "tbl", "pic", "secPr") or (line_of(p).strip() and self.props.get(p.get("paraPrIDRef")) is None) for p in rest):
            c.warnings.append("the kept front part of the body holds more than old headings after the chapter title; it was left as it is")
            return keep, content, []
        head = tops[first]
        runs = kids(head, "run")
        for p in rest:
            for ctrl in list(tags(p, "ctrl")):
                runs[0].append(copy.deepcopy(ctrl))
        put_line(head, blocks[0]["bare"])
        c.mark_dirty(head)
        after = [self.blank(self.blank_after[0])] if 0 in self.blank_after else []
        self.chapter_no = 1
        return first + 1, dict(content, blocks=blocks[1:]), after

    def heading_block(self, b, so_far, dividers=True):
        """Paragraphs for one heading: (chapter divider and its blank pages,) blank line, heading, blank line."""
        level, out = b["level"], []
        if level == 1:
            self.chapter_no += 1
            if dividers and self.chapter_no > 1 and self.body_sample is not None:
                sample = copy.deepcopy(self.body_sample)
                self.fill_divider(sample, self.chapter_no)
                sample.set("id", self.c.fresh())
                sample.set("pageBreak", "1")
                for tbl in tags(sample, "tbl"):
                    tbl.set("id", self.c.fresh())
                out.append(sample)
                for t in self.trailer:
                    p = self.blank(t)
                    p.set("pageBreak", t.get("pageBreak", "0"))
                    out.append(p)
            b = dict(b, page_break=b.get("page_break", self.chapter_no > 1 and (self.chapter_breaks or bool(self.dividers))))
        elif level - 1 in self.blank_before and so_far and not is_blank(so_far[-1]) and not b.get("page_break"):
            out.append(self.blank(self.blank_before[level - 1]))
        head = self.heading_paragraph(b)
        out.append(head)
        if level - 1 in self.blank_after:
            out.append(self.blank(self.blank_after[level - 1]))
        return out, head

    # ------------------------------------------------------------ divider pages
    def _find_dividers(self):
        out = []
        for sec in self.c.doc.sections:
            for i, top in enumerate(self.c.doc.tops_by[sec]):
                d = self.read_divider(top)
                if d:
                    out.append(dict(d, sec=sec, i=i, top=top))
        return out

    def read_divider(self, top):
        """-> {"cells": (number cell, name cell, list cell or None), "items": n, "number": n} or None."""
        tbls = list(tags(top, "tbl"))
        if len(tbls) != 1 or len(text_of(top)) > 700:
            return None
        cells = [tc for tr in kids(tbls[0], "tr") for tc in kids(tr, "tc")]
        texts = [cell_own_text(tc).strip() for tc in cells]
        at = next((k for k, t in enumerate(texts) if DIVIDER_NO.fullmatch(t)), None)
        if at is None:
            return None
        filled = [k for k in range(at + 1, len(cells)) if texts[k]]
        if not filled or len([t for t in texts if t]) > 3:         # a data table with a "제1장" cell has many more
            return None
        name = cells[filled[0]]
        lst = cells[filled[1]] if len(filled) > 1 else None
        items = 0
        if lst is not None:
            items = sum(1 for p in kids(kid(lst, "subList"), "p") if LIST_ITEM.match(text_of(p)))
            if not items:
                return None
        else:                                                      # an empty list cell: the one below the name
            a = kid(name, "cellAddr")
            lst = next((tc for tc in cells if int(kid(tc, "cellAddr").get("rowAddr")) == int(a.get("rowAddr")) + int(kid(name, "cellSpan").get("rowSpan", "1"))
                        and kid(tc, "cellAddr").get("colAddr") == a.get("colAddr")), None)
        number = re.search(r"\d+", texts[at])
        return {"cells": (cells[at], name, lst), "items": items, "number": int(number.group()) if number else None}

    def _find_trailer(self):
        """Blank pages the template puts between a divider and the chapter's first page (taken from the body if possible)."""
        for d in sorted(self.dividers, key=lambda d: d["sec"] != self.c.sec_name):
            tops, out = self.c.doc.tops_by[d["sec"]], []
            for p in tops[d["i"] + 1:d["i"] + 6]:
                if not is_blank(p):
                    break
                out.append(p)
            if out:
                return [copy.deepcopy(p) for p in out]
        return []

    def fill_divider(self, top, chapter):
        d = self.read_divider(top)
        plan = self.plan[chapter - 1]
        number_cell, name_cell, list_cell = d["cells"]
        for p in tags(number_cell, "p"):
            if text_of(p).strip():
                put_line(p, re.sub(r"\d+", str(chapter), text_of(p), count=1))
                break
        paras = [p for p in kids(kid(name_cell, "subList"), "p")]
        target = next((p for p in paras if text_of(p).strip()), paras[0])
        old = text_of(target).strip()
        put_line(target, plan["name"])
        for p in paras:
            if p is not target and text_of(p).strip():
                put_line(p, "")
        if len(plan["name"]) > max(12, 2 * len(old)):
            self.c.warnings.append(f"chapter {chapter}: the name {plan['name'][:20]!r} is long for the divider page; check how it wraps")
        if list_cell is not None:
            sub = kid(list_cell, "subList")
            existing = kids(sub, "p")
            sample = self.item_sample if self.item_sample is not None else next((p for p in existing if text_of(p).strip()), existing[0])
            lead = []
            for p in existing:
                if text_of(p).strip():
                    break
                lead.append(p)
            for p in existing:
                if p not in lead:
                    sub.remove(p)
            for k, name in enumerate(plan["sections"], 1):
                p = copy.deepcopy(sample)
                put_line(p, f"{k}. {name}")
                sub.append(p)
            if not kids(sub, "p"):
                p = copy.deepcopy(sample)
                put_line(p, "")
                sub.append(p)
            if len(plan["sections"]) > 9:
                self.c.warnings.append(f"chapter {chapter}: {len(plan['sections'])} sections listed on the divider page; check that they fit")
        cache = kid(top, "linesegarray")
        if cache is not None:
            top.remove(cache)

    def update_front_divider(self, keep):
        """Rewrite the first chapter's divider where it stands (front section or kept part of the body)."""
        front = [d for d in self.dividers if d["number"] in (1, None) and (d["sec"] != self.c.sec_name or d["i"] < keep)]
        if not self.dividers:
            return
        if not self.plan:
            self.c.warnings.append("the template has chapter divider pages but the content has no level 1 heading: they keep their old text")
            return
        for d in front[:1]:
            self.fill_divider(d["top"], 1)
            self.c.mark_dirty(d["top"])
            if d["sec"] != self.c.sec_name:
                self.c.touched.add(d["sec"])
        self.c.warnings.append(f"chapter divider pages rebuilt for {len(self.plan)} chapter(s)"
                               + ("" if front else "; the template has no first-chapter divider before the body"))
