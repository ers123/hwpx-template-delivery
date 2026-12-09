"""Automatic template analysis: infer the role map (roles.json draft) of an HWPX template.

    analyze-template.py TEMPLATE.hwpx --out DIR

Writes DIR/roles.auto.json (roles + structure + evidence + confidence) and DIR/roles.auto.md
(what to check by eye). It reads the package only; the template is never modified.

How it decides (no template-specific constants):
  1. every top-level paragraph of the body section gets features: kind (text/empty/table/picture),
     marker family of its first characters (bullet, box, roman, 1. / 1) / Q1. ...), dominant font size,
     bold, paraPr margins/indent/alignment, hp:caption of tables, pictures, merged cells ...
  2. paragraphs sharing paraPr + dominant charPr + kind form a style group;
  3. each group gets rule scores for every role (bullet body, heading, caption label, spacer, cover,
     band, chart block, data table, TOC ...); the best-scoring group per role becomes its exemplar;
  4. confidence = rule score; anything below CONFIDENT is listed under "needs_human".

Ideas credited, not code: airmang/python-hwpx `harvest` (pick title/heading/body by font height and
frequency), Canine89/hwpxskill `hwpx_slots` (editable-slot view). Exit 0 = written.
"""
import argparse
import json
import re
import sys
from collections import Counter, OrderedDict, defaultdict
from pathlib import Path
from statistics import median
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hwpx_parts import Header, kid, kids, ln, manifest, own_text, parse, section_names, tags, top_paragraphs, txt  # noqa: E402

CONFIDENT = 0.6

BULLET_CH = "○●◦•·ㅇ▪▫‣-–—"
BOX_CH = "□■◆◇▣◈"
ARROW_CH = "▶▷►▸→"
NOTE_CH = "※*＊"
RE_ROMAN = re.compile(r"^[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+[.\s]")
RE_NUM_DOT = re.compile(r"^\d+\.\s*\S")
RE_NUM_PAREN = re.compile(r"^\d+\)\s*\S")
RE_PAREN_NUM = re.compile(r"^\(\d+\)\s*\S")
RE_HANGUL_DOT = re.compile(r"^[가-힣]\.\s*\S")
RE_QUESTION = re.compile(r"^S?Q\d+[.\s]")
RE_CHAPTER = re.compile(r"제\s*\d+\s*장|^\s*첨부\s*[.:]|^\s*부록")
RE_CAPTION = re.compile(r"^[<\[(]?\s*(표|그림|Table|Figure|Fig)\s*\d*\s*[>\])]?")
RE_BRACKET = re.compile(r"^\[[^\]]{1,30}\]$")
RE_SENTENCE_END = re.compile(r"(다|음|함|임|됨|요|까|니다)\.?$")
RE_TOC = re.compile(r"목\s*차|차\s*례|순\s*서|contents", re.I)
RE_UNIT = re.compile(r"^[(\[]?\s*단위\s*[:：]")


def clip(s, n=60):
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n] + "…"


def marker_family(text):
    t = text.strip()
    if not t:
        return None
    c = t[0]
    if 0xE000 <= ord(c) <= 0xF8FF or ord(c) >= 0xF0000:   # Hancom symbol-font bullets (private use area)
        return "symbol"
    if c in BULLET_CH:
        return "bullet"
    if c in BOX_CH:
        return "box"
    if c in ARROW_CH:
        return "arrow"
    if c in NOTE_CH:
        return "note"
    if RE_CHAPTER.search(t[:12]):
        return "chapter"
    if RE_QUESTION.match(t):
        return "question"
    if RE_ROMAN.match(t):
        return "roman"
    if RE_NUM_DOT.match(t):
        return "num_dot"
    if RE_NUM_PAREN.match(t):
        return "num_paren"
    if RE_PAREN_NUM.match(t):
        return "paren_num"
    if RE_HANGUL_DOT.match(t):
        return "hangul_dot"
    if RE_BRACKET.match(t):
        return "bracket"
    if RE_CAPTION.match(t):
        return "caption"
    return None


class Doc:
    def __init__(self, path):
        self.path = Path(path)
        self.z = ZipFile(path)
        self.head = Header(self.z)
        self.items = manifest(self.z)
        self.sections = section_names(self.z)
        self.trees = {n: parse(self.z, n) for n in self.sections}
        # body section = the one with the most top-level paragraphs
        self.tops_by = {n: top_paragraphs(self.trees[n]) for n in self.sections}
        # A letter/notice whose whole content sits in one 1x1 layout table: the cell's paragraphs are the body.
        self.wrapper = {}                    # section name -> (outer top-level paragraph, the cell's subList)
        for n in self.sections:
            w = self.find_wrapper(self.tops_by[n])
            if w:
                self.wrapper[n] = w
                self.tops_by[n] = kids(w[1], "p")
        chars = {n: sum(len(txt(p)) for p in self.tops_by[n]) for n in self.sections}
        self.section_chars = chars
        # default body section = the one with the most text (a page-per-section template has no single
        # "big" section; analyze() refines this to the section that holds the most role exemplars)
        self.body = max(self.sections, key=lambda n: chars[n])
        self.root = self.trees[self.body]
        self.tops = self.tops_by[self.body]
        self.masters = {n: parse(self.z, n) for n in self.z.namelist() if n.startswith("Contents/masterpage")}

    @staticmethod
    def find_wrapper(tops):
        """(outer paragraph, subList) for a letter/notice whose content sits inside table cells: exactly one top-level
        paragraph has text, and one cell (the deepest that qualifies) holds >= 60% of that text in >= 3 paragraphs
        (the big body cell of a school letter, or the single cell of a 1x1 layout table). Otherwise None."""
        full = [p for p in tops if txt(p).strip()]
        if len(full) != 1:
            return None
        outer = full[0]
        total = len(txt(outer))
        best = None
        for tc in tags(outer, "tc"):
            sub = kid(tc, "subList")
            if sub is None or len(kids(sub, "p")) < 3 or len(txt(sub)) < 0.6 * total:
                continue
            if best is None or len(txt(sub)) < len(txt(best)):
                best = sub
        return (outer, best) if best is not None else None

    def dominant_char(self, p):
        """(charPrIDRef, pt, bold) of the run holding most of the paragraph's own text."""
        best, w = None, -1
        for r in kids(p, "run"):
            n = sum(len("".join(t.itertext())) for t in kids(r, "t"))
            if n > w:
                best, w = r, n
        cid = best.get("charPrIDRef") if best is not None else None
        c = self.head.char(cid) or {}
        return cid, c.get("pt"), bool(c.get("bold")), c.get("color")


def table_features(doc, tbl):
    cells = [tc for tr in kids(tbl, "tr") for tc in kids(tr, "tc")]
    spans = [kid(tc, "cellSpan") for tc in cells]
    fills = 0
    for tc in cells:
        b = doc.head.border(tc.get("borderFillIDRef"))
        if b and (b.get("fill") or b.get("gradient")):
            fills += 1
    pts, texts = [], []
    for tc in cells:
        t = txt(tc).strip()
        texts.append(t)
        for r in tags(tc, "run"):
            c = doc.head.char(r.get("charPrIDRef")) or {}
            if c.get("pt") and "".join(r.itertext()).strip():
                pts.append(c["pt"])
    cap = kid(tbl, "caption")
    first_row = kids(tbl, "tr")[0] if kids(tbl, "tr") else None
    first_row_bold = False
    if first_row is not None:
        for r in tags(first_row, "run"):
            if "".join(r.itertext()).strip():
                first_row_bold = bool((doc.head.char(r.get("charPrIDRef")) or {}).get("bold"))
                break
    return {
        "rows": int(tbl.get("rowCnt", 0)), "cols": int(tbl.get("colCnt", 0)),
        "merged": sum(1 for s in spans if s is not None and (s.get("rowSpan") != "1" or s.get("colSpan") != "1")),
        "header_cells": sum(tc.get("header") == "1" for tc in cells),
        "filled_cells": fills, "pictures": len(tags(tbl, "pic")),
        "nested_tables": len(tags(tbl, "tbl")) - 0,
        "max_pt": max(pts) if pts else None, "median_pt": median(pts) if pts else None,
        "non_empty_cells": sum(1 for t in texts if t), "cells": len(cells),
        "first_text": clip(texts[0], 40) if texts else "", "all_text": clip(" ".join(texts), 120),
        "caption": ({"side": cap.get("side"), "text": clip(txt(cap), 60), "auto_number": bool(tags(cap, "autoNum"))}
                    if cap is not None else None),
        "first_row_bold": first_row_bold,
        "width": (kid(tbl, "sz").get("width") if kid(tbl, "sz") is not None else None),
    }


def paragraph_features(doc, i, p):
    runs = kids(p, "run")
    direct = [c for r in runs for c in r]
    tbl = next((c for c in direct if ln(c) == "tbl"), None)
    pic = next((c for c in direct if ln(c) in ("pic", "chart", "ole")), None)
    text = own_text(p).strip()
    cid, pt, bold, color = doc.dominant_char(p)
    para = doc.head.para(p.get("paraPrIDRef")) or {}
    mk = marker_family(text)
    hd = (para.get("heading") or {}).get("type")      # automatic bullet / numbering of the paragraph shape
    if mk is None and hd in ("BULLET", "NUMBER"):
        mk = "auto_bullet" if hd == "BULLET" else "auto_number"
    f = {"i": i, "paraPr": p.get("paraPrIDRef"), "style": p.get("styleIDRef"), "char": cid, "pt": pt, "bold": bold,
         "page_break": p.get("pageBreak") == "1", "para": para, "text": text, "chars": len(text),
         "marker": mk, "mchar": text[0] if mk in ("bullet", "box", "arrow", "note", "symbol") else None,
         "sentence": bool(RE_SENTENCE_END.search(text)) if text else False}
    if tbl is not None:
        f["kind"] = "table"
        f["table"] = table_features(doc, tbl)
        f["pt"] = f["table"]["max_pt"] or pt
        f["has_ctrl"] = {"header": bool(tags(p, "header")), "footer": bool(tags(p, "footer")), "secPr": bool(tags(p, "secPr"))}
    elif pic is not None:
        f["kind"] = "picture"
    elif any(ln(c) in ("container", "rect", "equation") for c in direct):
        f["kind"] = "object"
        f["obj_text"] = clip(txt(p), 80)
    else:
        f["kind"] = "text" if text else "empty"
    return f


def group_key(f):
    """Exact style identity (paraPr, style, charPr, kind): same key => identical clone result."""
    return (f["paraPr"], f["style"], f["char"], "table" if f["kind"] == "table" else f["kind"])


def sem_key(f):
    """Semantic signature used for clustering. Real documents vary paraPr per paragraph (indent tweaks), so
    exact IDs split one visual role into many groups; this signature merges them."""
    bucket = round((f["pt"] or 0) * 2) / 2
    if f["kind"] == "table":
        t = f["table"]
        return ("table", f.get("table_class"), t["rows"] == 1, min(t["cols"], 6))
    if f["kind"] == "text":
        # bold only separates unmarked text; a marker already defines the role (bold varies run by run)
        return ("text", f["marker"], f["mchar"], bucket, f["bold"] if f["marker"] is None else None, f["para"].get("align"))
    if f["kind"] == "empty":
        return ("empty", bucket, f["para"].get("align"))
    return (f["kind"],)


def indent_info(para):
    m = para.get("margin") or {}
    left = int(m.get("left", 0) or 0)
    intent = int(m.get("intent", 0) or 0)
    return left, intent


def build_groups(feats):
    groups = OrderedDict()
    for f in feats:
        g = groups.setdefault(sem_key(f), {"key": sem_key(f), "members": [], "kind": f["kind"]})
        g["members"].append(f)
    for g in groups.values():
        ms = g["members"]
        texts = [m for m in ms if m["chars"]]
        g["n"] = len(ms)
        g["idx"] = [m["i"] for m in ms]
        g["chars_total"] = sum(m["chars"] for m in ms)
        g["avg_chars"] = (g["chars_total"] / len(texts)) if texts else 0
        g["pt"] = Counter(m["pt"] for m in ms if m["pt"]).most_common(1)[0][0] if any(m["pt"] for m in ms) else None
        g["bold"] = Counter(m["bold"] for m in ms).most_common(1)[0][0]
        mk = Counter(m["marker"] for m in texts if m["marker"])
        g["marker_rate"] = {k: v / len(texts) for k, v in mk.items()} if texts else {}
        g["marker"] = mk.most_common(1)[0][0] if mk else None
        mc = Counter(m["mchar"] for m in texts if m["mchar"])
        g["mchar"] = mc.most_common(1)[0][0] if mc else None
        g["sentence_rate"] = (sum(m["sentence"] for m in texts) / len(texts)) if texts else 0
        g["page_breaks"] = sum(m["page_break"] for m in ms)
        g["align"] = ms[0]["para"].get("align")
        g["left"], g["intent"] = indent_info(ms[0]["para"])
        g["paraPr"], g["style"], g["char"] = ms[0]["paraPr"], ms[0]["style"], ms[0]["char"]
    return groups


def representative(g):
    ms = g["members"]
    if g["kind"] == "text":
        med = median(m["chars"] for m in ms)
        return min(ms, key=lambda m: (abs(m["chars"] - med), m["i"]))
    return ms[len(ms) // 2] if g["kind"] == "table" else ms[0]


def next_nonempty(feats, f):
    for j in range(f["g"] + 1, len(feats)):
        if feats[j]["sec"] != f["sec"]:
            return None
        if feats[j]["kind"] != "empty":
            return feats[j]
    return None


def prev_nonempty(feats, f):
    for j in range(f["g"] - 1, -1, -1):
        if feats[j]["sec"] != f["sec"]:
            return None
        if feats[j]["kind"] != "empty":
            return feats[j]
    return None


# ---------------------------------------------------------------- table classification
def classify_table(f, feats):
    t = f["table"]
    txt_all = t["all_text"]
    reasons = []
    if RE_TOC.search(t["first_text"]) or RE_TOC.search(txt_all[:12]):
        return "toc", 0.9, ["first cell reads 목차"]
    if (RE_CHAPTER.search(txt_all) and t["rows"] >= 3 and (t["max_pt"] or 0) >= 18) or \
            (t["rows"] >= 5 and t["merged"] >= 3 and (t["max_pt"] or 0) >= 20 and t["non_empty_cells"] <= 3):
        return "cover", 0.85 if RE_CHAPTER.search(txt_all) else 0.65, ["large-type merged table with chapter title" if RE_CHAPTER.search(txt_all) else "large-type merged table, few text cells"]
    if t["pictures"] >= 1 and t["rows"] <= 5:
        return "chart_block", 0.85, [f"{t['rows']}x{t['cols']} table holding a picture"]
    if t["rows"] == 1 and 2 <= t["cols"] <= 4 and (t["max_pt"] or 0) >= 14 and f["bold"]:
        return "band", 0.75, ["one-row bold title strip"]
    if t["rows"] == 1 and t["cols"] == 1 and t["non_empty_cells"] == 1 and marker_family(t["first_text"]) in ("roman", "chapter"):
        return "band", 0.7, ["1x1 strip starting with a section/chapter numeral"]
    if t["rows"] == 1 and t["cols"] == 1 and t["non_empty_cells"] == 1:
        return "callout_box", 0.7, ["1x1 table with text"]
    if t["rows"] >= 3 and t["cols"] >= 5 and (t["median_pt"] or 99) <= 10.5:
        return "data_table_wide", 0.8, [f"{t['rows']}x{t['cols']} small-type grid"]
    if t["rows"] >= 2 and t["cols"] >= 2:
        sc = 0.7 + (0.1 if t["caption"] else 0) + (0.05 if t["header_cells"] or t["first_row_bold"] else 0)
        return "data_table", min(sc, 0.9), [f"{t['rows']}x{t['cols']} grid" + (" with in-table caption" if t["caption"] else "")]
    return "table_other", 0.3, ["unclassified table"]


# ---------------------------------------------------------------- role inference
def analyze(path):
    doc = Doc(path)
    feats = []
    for si, name in enumerate(doc.sections):
        for i, p in enumerate(doc.tops_by[name]):
            f = paragraph_features(doc, i, p)
            f["sec"], f["sec_name"], f["g"] = si, name, len(feats)
            feats.append(f)
    for f in feats:
        if f["kind"] == "table":
            f["table_class"], f["table_score"], f["table_reasons"] = classify_table(f, feats)
    groups = build_groups(feats)
    text_groups = [g for g in groups.values() if g["kind"] == "text"]
    roles, evidence = OrderedDict(), {}

    def put(role, g, member, score, reasons, alt=None):
        if role in roles and roles[role]["confidence"] >= score:
            return
        roles[role] = {"exemplar_path": f"{member['sec_name'].split('/')[-1]} /hs:sec/hp:p[{member['i']}]",
                       "section": member["sec"], "paragraph": member["i"], "paraPrIDRef": member["paraPr"], "styleIDRef": member["style"],
                       "charPrIDRef": member["char"], "group_size": g["n"] if g else 1, "confidence": round(score, 2),
                       "reasons": reasons, "example": clip(member["text"] or (member.get("table") or {}).get("first_text", ""), 50),
                       "props": {"pt": member["pt"], "bold": member["bold"], "align": member["para"].get("align")}}
        if alt:
            roles[role]["alternatives"] = alt

    # body text group: most characters
    body_g = max(text_groups, key=lambda g: g["chars_total"], default=None)
    body_pt = body_g["pt"] if body_g else 10

    # --- bullets
    bullets = [g for g in text_groups
               if (g["marker_rate"].get("bullet", 0) + g["marker_rate"].get("auto_bullet", 0)) >= 0.6 and g["avg_chars"] >= 15 and g["n"] >= 2]
    arrows = [g for g in text_groups if g["marker_rate"].get("arrow", 0) >= 0.6]
    if bullets:
        gb = max(bullets, key=lambda g: g["chars_total"])
        put("bullet_body", gb, representative(gb), 0.9 if gb["sentence_rate"] > 0.5 else 0.75,
            [f"{gb['n']} paragraphs start with '{gb['mchar'] if 'mchar' in gb else gb['marker']}'", f"sentence-like rate {gb['sentence_rate']:.0%}"],
            alt=[g["idx"][:3] for g in bullets if g is not gb])
        subs = sorted([g for g in bullets if g is not gb], key=lambda g: -g["chars_total"])
        if subs:   # the next bullet family (another marker character, e.g. '-' under 'ㅇ') is the sub level
            put("sub_bullet", subs[0], representative(subs[0]), 0.7 if subs[0]["n"] >= 3 else 0.55,
                [f"{subs[0]['n']} paragraphs with a second bullet marker", f"indent {subs[0]['left']} vs {gb['left']}"])
    for g in arrows:
        put("sub_bullet", g, representative(g), 0.65, [f"{g['n']} paragraphs start with '{g['marker']}' (summary line)"])
    notes = [g for g in text_groups if g["marker_rate"].get("note", 0) >= 0.6 and g["n"] >= 2]
    if notes:
        gn = max(notes, key=lambda g: g["n"])
        put("note_line", gn, representative(gn), 0.7, [f"{gn['n']} lines start with a note marker (※ or *), {gn['pt']}pt"])
    leads = [g for g in text_groups if g["marker_rate"].get("box", 0) >= 0.6 and g["sentence_rate"] > 0.5 and g["n"] >= 2]
    if leads:
        gl = max(leads, key=lambda g: g["n"])
        put("lead_statement", gl, representative(gl), 0.6, [f"{gl['n']} sentence paragraphs starting with a box marker (level-1 statement, not a heading)"])

    # --- caption labels: text groups followed by a table, bracket/caption pattern or short bold
    cap_groups = []
    for g in text_groups:
        followed = [m for m in g["members"] if (nx := next_nonempty(feats, m)) is not None and nx["kind"] == "table"]
        rate = len(followed) / g["n"]
        patt = g["marker_rate"].get("bracket", 0) + g["marker_rate"].get("caption", 0)
        if g["n"] >= 2 and rate >= 0.7 and g["avg_chars"] <= 40 and (patt >= 0.6 or g["bold"]):
            cap_groups.append((g, rate, patt))
    if cap_groups:
        g, rate, patt = max(cap_groups, key=lambda x: (x[2], x[0]["n"]))
        put("table_caption", g, representative(g), 0.8 if patt >= 0.6 else 0.6,
            [f"{rate:.0%} of {g['n']} are directly followed by a table", f"bracket/caption pattern {patt:.0%}"])

    # --- headings
    capset = {id(g) for g, *_ in cap_groups}
    heads = []
    for g in text_groups:
        if id(g) in capset or g in bullets or g in arrows:
            continue
        mk = g["marker"]
        if g["avg_chars"] > 80 or g["sentence_rate"] > 0.3 or mk in ("question", "chapter", "note"):
            continue
        looks = (g["bold"] or (g["pt"] or 0) >= body_pt + 1 or mk in ("box", "roman", "num_dot", "num_paren", "symbol", "auto_number"))
        if looks and (g["pt"] or 0) >= (body_pt - 2):
            heads.append(g)
    if heads:
        top = max(g["n"] for g in heads)
        main = sorted([g for g in heads if g["n"] >= 0.4 * top and g["n"] >= 2], key=lambda g: (-(g["pt"] or 0), -g["n"]))
        if not main:
            main = sorted(heads, key=lambda g: (-g["n"], -(g["pt"] or 0)))[:1]
        # level 1 = the most frequent group among those at least as large as the body text (the dominant
        # section-heading style); deeper levels = remaining frequent groups with a smaller or equal size
        lvl1 = max(main, key=lambda g: g["n"] * (1.0 if (g["pt"] or 0) >= body_pt else 0.3))
        deeper = sorted([g for g in main if g is not lvl1 and (g["pt"] or 0) <= (lvl1["pt"] or 0)],
                        key=lambda g: (-(g["pt"] or 0), -g["n"]))
        ordered = [lvl1] + deeper
        for lvl, g in enumerate(ordered[:3], 1):
            conf = 0.85 if lvl == 1 and g["n"] >= 3 else 0.7 if g["n"] >= 2 else 0.55
            why = [f"{g['n']} short {'bold ' if g['bold'] else ''}{g['pt']}pt paragraphs", f"marker '{g['marker']}'", f"page breaks before {g['page_breaks']}"]
            if g["marker"] in ("auto_number", "auto_bullet"):
                # automatic numbering cannot tell a heading from a numbered list item without a human look
                conf = min(conf, 0.55)
                why.append("automatic numbering: heading or list item? (confirm by eye)")
            put(f"heading_level{lvl}", g, representative(g), conf, why)
        others = [g for g in heads if g not in ordered[:3]]
        if others:
            roles.setdefault("_other_headings", {"groups": [{"indices": g["idx"][:4], "pt": g["pt"], "marker": g["marker"], "n": g["n"]} for g in others]})

    # --- questionnaire styles (optional, informational)
    qs = [g for g in text_groups if g["marker_rate"].get("question", 0) >= 0.6]
    if qs:
        gq = max(qs, key=lambda g: g["n"])
        put("question_stem", gq, representative(gq), 0.7, ["Q1./SQ1. stems"])

    # --- spacers
    empties = [g for g in groups.values() if g["kind"] == "empty" and g["n"] >= 2]
    gb = bullets and max(bullets, key=lambda g: g["chars_total"])
    for g in sorted(empties, key=lambda g: -g["n"]):
        # immediate neighbours only: a run of consecutive empties must not all count as "before the table"
        prev_text_bullet = sum(1 for m in g["members"] if m["i"] > 0 and gb and sem_key(feats[m["g"] - 1]) == gb["key"])
        before_table = sum(1 for m in g["members"] if m["g"] + 1 < len(feats) and feats[m["g"] + 1]["sec"] == m["sec"] and feats[m["g"] + 1]["kind"] == "table")
        same_style = gb and (g["pt"], g["align"]) == (gb["pt"], gb["align"])
        if "spacer_paragraph" not in roles and (same_style or prev_text_bullet >= 0.5 * g["n"]):
            put("spacer_paragraph", g, representative(g), 0.8 if same_style else 0.6,
                [f"{g['n']} empty paragraphs", "same style as bullet body" if same_style else "follows bullet body"])
        elif "table_spacer" not in roles and before_table >= 0.7 * g["n"]:
            put("table_spacer", g, representative(g), 0.65, [f"{before_table}/{g['n']} empty paragraphs sit directly before a table"])

    # --- tables
    tgroups = defaultdict(list)
    for f in feats:
        if f["kind"] == "table":
            tgroups[f["table_class"]].append(f)
    best = lambda cls: max(tgroups[cls], key=lambda f: (f["table_score"], f["table"]["rows"])) if tgroups.get(cls) else None
    for cls, role in (("cover", "chapter_title_page"), ("band", "band"), ("callout_box", "callout_box"), ("toc", "toc")):
        ms = tgroups.get(cls)
        if not ms:
            continue
        pick = Counter(sem_key(m) for m in ms).most_common(1)[0][0]
        mem = [m for m in ms if sem_key(m) == pick]
        if cls == "cover":
            f = next((m for m in mem if RE_CHAPTER.search(m["table"]["all_text"])), mem[0])
        elif cls == "toc":
            f = mem[0]          # the first table is the full TOC; later ones are its continuation pages
        else:
            f = mem[len(mem) // 2]
        put(role, groups[pick], f, f["table_score"], f["table_reasons"] + [f"{len(ms)} such table(s)"])
    # chart block (table) or picture paragraph
    if tgroups.get("chart_block"):
        pick = Counter(sem_key(m) for m in tgroups["chart_block"]).most_common(1)[0][0]
        mem = [m for m in tgroups["chart_block"] if sem_key(m) == pick]
        put("chart_host_paragraph", groups[pick], mem[len(mem) // 2], 0.85, [f"{len(tgroups['chart_block'])} picture-bearing tables"])
    else:
        pics = [f for f in feats if f["kind"] == "picture"]
        if pics:
            def text_width(f):
                root = doc.trees[f["sec_name"]]
                pg = next(iter(tags(root, "pagePr")), None)
                mg = next(iter(tags(root, "margin")), None)
                return (int(pg.get("width")) - int(mg.get("left", 0)) - int(mg.get("right", 0))) if pg is not None and mg is not None else None

            def pic_width(f):
                el = next(iter(tags(doc.tops_by[f["sec_name"]][f["i"]], "pic")), None)
                sz = kid(el, "sz") if el is not None else None
                return int(sz.get("width")) if sz is not None and sz.get("width", "").isdigit() else None
            scored = []
            for f in pics:
                w = pic_width(f)
                tw = text_width(f)
                ratio = (w / tw) if (w and tw) else None
                scored.append((ratio or 0, f, ratio))
            ratio, f, _r = max(scored, key=lambda x: x[0])
            conf = 0.75 if (_r is not None and _r >= 0.5) else 0.5
            put("chart_host_paragraph", groups[sem_key(f)], f, conf,
                [f"picture paragraph, {'%.0f%%' % (_r * 100) if _r is not None else 'unknown'} of text width"
                 + ("" if conf >= 0.7 else " (small: decoration or chart?)")])
    # data tables: wide grids first, else the class with most members
    wide, std = tgroups.get("data_table_wide"), tgroups.get("data_table")
    pool = wide or std
    if pool:
        pick = Counter(sem_key(m) for m in pool).most_common(1)[0][0]
        mem = [m for m in pool if sem_key(m) == pick]
        f = max(mem, key=lambda m: m["table"]["rows"])
        put("data_table", groups[pick], f, f["table_score"],
            f["table_reasons"] + [f"{len(pool)} tables of this class", f"{len(mem)} share the paragraph style"],
            alt=[{"class": c, "count": len(v)} for c, v in tgroups.items() if v is not pool])

    for f in feats:   # TOC drawn as a text box / container object instead of a table
        if f["kind"] == "object" and RE_TOC.search(f.get("obj_text", "")[:24]) and "toc" not in roles:
            put("toc", None, f, 0.7, ["container object whose text starts with 목차/순서"])

    # --- header / footer / master pages
    hf = []
    for sname, sroot in doc.trees.items():
        for n in sroot.iter():
            if ln(n) in ("header", "footer"):
                hf.append({"section": sname.split("/")[-1], "type": ln(n), "text": clip(txt(n), 80),
                           "page_number": bool([x for x in tags(n, "autoNum") if x.get("numType") == "PAGE"] or tags(n, "pageNum"))})
        if len(hf) > 40:
            break
    masters = [{"part": n, "text": clip(txt(t), 80)} for n, t in doc.masters.items() if txt(t).strip()]
    running = {"where": "ctrl" if hf else ("masterpage" if masters else "none"), "old_title": next((h["text"] for h in hf if h["type"] == "footer" and h["text"]), None)}

    # --- structure
    # body section = where most of the main role exemplars live (falls back to the largest by text)
    main_roles = ("heading_level1", "bullet_body", "data_table", "table_caption", "chart_host_paragraph", "sub_bullet")
    sec_votes = Counter(roles[r]["section"] for r in main_roles if r in roles)
    body_idx = sec_votes.most_common(1)[0][0] if sec_votes else doc.sections.index(doc.body)
    spread = sorted({v["section"] for r, v in roles.items() if not r.startswith("_")})
    cover_f = roles.get("chapter_title_page")
    band_f = roles.get("band")
    cap_auto = [f["table"]["caption"]["auto_number"] for f in feats if f["kind"] == "table" and f["table"]["caption"]]
    structure = OrderedDict(
        body_section=body_idx, other_sections="drop" if len(doc.sections) > 1 else "keep",
        cover={"kind": "table" if cover_f else "none"},
        band={"kind": "table2" if band_f else "none"},
        running_title=running,
        captions={"table": {"mode": "auto_number" if cap_auto and all(cap_auto) else ("literal" if cap_auto is not None else "literal")},
                  "caption_location": "in_table" if cap_auto else ("label_paragraph" if "table_caption" in roles else "none")},
        metrics="auto")

    unresolved = [{"role": r, "confidence": v["confidence"], "why": v["reasons"]} for r, v in roles.items() if not r.startswith("_") and v["confidence"] < CONFIDENT]
    expected = ["chapter_title_page", "heading_level1", "bullet_body", "data_table"]
    missing = [r for r in expected if r not in roles]
    out = OrderedDict(
        meta={"template": Path(path).name, "analyzer": "analyze-template v2", "body_section": doc.sections[body_idx], "sections": len(doc.sections),
              "role_exemplar_sections": spread, "multi_section_roles": len(spread) > 1,
              "top_level_paragraphs": len(feats), "style_groups": len(groups), "body_pt": body_pt,
              "charts_native": sum(1 for n in doc.z.namelist() if n.startswith("Chart/")),
              "charts_images": sum(len(tags(r, "pic")) for r in doc.trees.values())},
        roles=roles, structure=structure, headers_footers=hf, master_pages=masters,
        needs_human={"low_confidence": unresolved, "not_found": missing},
        groups=[{"key": list(g["key"]), "n": g["n"], "idx": g["idx"][:8], "pt": g["pt"], "bold": g["bold"], "marker": g["marker"],
                 "kind": g["kind"]} for g in groups.values()])
    return out, feats


def render_md(a):
    L = [f"# 양식 자동 분석: {a['meta']['template']}", "",
         f"구역 {a['meta']['sections']}개 (본문 구역 {a['meta']['body_section']}), 최상위 문단 {a['meta']['top_level_paragraphs']}개, 서식 묶음 {a['meta']['style_groups']}개.", "",
         "| 역할 | 문단 | 신뢰도 | 예시 | 근거 |", "|---|---|---|---|---|"]
    for r, v in a["roles"].items():
        if r.startswith("_"):
            continue
        L.append(f"| {r} | s{v['section']}:p{v['paragraph']} | {v['confidence']} | {v['example']} | {'; '.join(v['reasons'])} |")
    L += ["", "## 사람이 확인할 것", ""]
    nh = a["needs_human"]
    L += [f"- 신뢰도 낮음: {x['role']} ({x['confidence']}) — {'; '.join(x['why'])}" for x in nh["low_confidence"]] or ["- 신뢰도 낮은 역할 없음"]
    L += [f"- 찾지 못함: {r}" for r in nh["not_found"]]
    oh = a["roles"].get("_other_headings")
    if oh:
        L.append(f"- 같은 양식 안의 다른 제목 서식: {oh['groups']}")
    L += ["", "구조 추정: " + json.dumps(a["structure"], ensure_ascii=False)]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):                    # Korean text must not crash a cp949 console
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("input", type=Path)
    cli.add_argument("--out", type=Path, required=True, help="output directory")
    args = cli.parse_args()
    result, _ = analyze(args.input)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "roles.auto.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    (args.out / "roles.auto.md").write_text(render_md(result), encoding="utf-8")
    print(f"{args.out}: {len([r for r in result['roles'] if not r.startswith('_')])} roles, "
          f"{len(result['needs_human']['low_confidence'])} low-confidence, missing: {result['needs_human']['not_found']}")
