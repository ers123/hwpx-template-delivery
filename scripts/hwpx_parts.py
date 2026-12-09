"""Shared read-only helpers for HWPX packages (namespace-agnostic, any section count)."""
from lxml import etree as E

PARSER = E.XMLParser(resolve_entities=False, no_network=True)


def ln(x):
    return E.QName(x).localname if isinstance(x.tag, str) else ""


def strip_cache(el):
    """Remove every line-layout cache (linesegarray) under el: Hangul recomputes it, a stale one breaks the file."""
    for x in list(el.iter()):
        if ln(x) == "linesegarray":
            x.getparent().remove(x)


def tags(x, tag):
    return x.xpath('.//*[local-name()=$tag]', tag=tag)


def kids(x, tag):
    return [c for c in x if ln(c) == tag]


def kid(x, tag):
    return next((c for c in x if ln(c) == tag), None)


def txt(x):
    return ''.join(''.join(t.itertext()) for t in tags(x, 't'))


def own_text(p):
    """Text typed directly in a paragraph (not inside nested tables/objects)."""
    return ''.join(''.join(t.itertext()) for r in kids(p, 'run') for t in kids(r, 't'))


def parse(z, name):
    return E.fromstring(z.read(name), PARSER)


def root(z, f):
    return parse(z, 'Contents/' + f + '.xml')


def manifest(z):
    """id -> href from content.hpf."""
    return {n.get('id'): n.get('href') for n in tags(parse(z, 'Contents/content.hpf'), 'item')}


def section_names(z):
    """Section part names in spine order (falls back to sorted names)."""
    hpf = parse(z, 'Contents/content.hpf')
    items = manifest(z)
    names = [items.get(n.get('idref'), '') for n in tags(hpf, 'itemref')]
    names = [n for n in names if n.startswith('Contents/section') and n in z.namelist()]
    if not names:
        names = sorted((n for n in z.namelist() if n.startswith('Contents/section') and n.endswith('.xml')),
                       key=lambda n: int(''.join(filter(str.isdigit, n)) or 0))
    return names


def top_paragraphs(section):
    return kids(section, 'p')


class Header:
    """Resolve charPr / paraPr / borderFill / style ids of header.xml to readable properties."""

    def __init__(self, z):
        self.root = parse(z, 'Contents/header.xml')
        self.fonts = {ff.get('lang'): {f.get('id'): f.get('face') for f in kids(ff, 'font')}
                      for ff in tags(self.root, 'fontface')}
        self._idx = {t: {n.get('id'): n for n in tags(self.root, t)}
                     for t in ('charPr', 'paraPr', 'borderFill', 'style')}

    def char(self, i):
        c = self._idx['charPr'].get(str(i))
        if c is None:
            return None
        ref = kid(c, 'fontRef')
        face = lambda lang: self.fonts.get(lang.upper(), {}).get(ref.get(lang)) if ref is not None else None
        under = kid(c, 'underline')
        d = {'pt': int(c.get('height', '0')) / 100, 'color': c.get('textColor'),
             'bold': kid(c, 'bold') is not None, 'italic': kid(c, 'italic') is not None,
             'hangul': face('hangul'), 'latin': face('latin')}
        if under is not None and under.get('type') not in (None, 'NONE'):
            d['underline'] = under.get('type')
        for name, default in (('ratio', '100'), ('spacing', '0')):
            e = kid(c, name)
            if e is not None and e.get('hangul') not in (None, default):
                d[name] = e.get('hangul')
        return d

    def para(self, i):
        p = self._idx['paraPr'].get(str(i))
        if p is None:
            return None
        d = {}
        a = kid(p, 'align')
        if a is not None:
            d['align'] = a.get('horizontal')
        h = kid(p, 'heading')
        if h is not None and h.get('type') != 'NONE':
            d['heading'] = dict(h.attrib)
        m = tags(p, 'margin')
        if m:
            d['margin'] = {ln(x): x.get('value') for x in m[0] if x.get('value') not in (None, '0')}
        ls = tags(p, 'lineSpacing')
        if ls:
            d['line'] = f"{ls[0].get('type')} {ls[0].get('value')}"
        b = kid(p, 'breakSetting')
        if b is not None:
            keep = {k: v for k, v in b.attrib.items()
                    if k in ('keepWithNext', 'keepLines', 'pageBreakBefore') and v == '1'}
            if keep:
                d['break'] = keep
        return d

    def border(self, i):
        b = self._idx['borderFill'].get(str(i))
        if b is None:
            return None
        d = {}
        for side in ('leftBorder', 'rightBorder', 'topBorder', 'bottomBorder'):
            e = kid(b, side)
            if e is not None and e.get('type') != 'NONE':
                d[side[:-6]] = f"{e.get('type')} {e.get('width')} {e.get('color')}"
        brush = tags(b, 'winBrush')
        if brush and brush[0].get('faceColor') not in (None, 'none'):
            d['fill'] = brush[0].get('faceColor')
        grad = tags(b, 'gradation')
        if grad:
            d['gradient'] = [c.get('value') for c in grad[0]]
        return d

    def style_name(self, i):
        s = self._idx['style'].get(str(i))
        return s.get('name') if s is not None else None


def slot_text(t):
    """Text of an hp:t; a soft line break (hp:lineBreak) reads as a newline character."""
    out = [t.text or ""]
    for c in t:
        out.append(chr(10) if ln(c) == "lineBreak" else "")
        out.append(c.tail or "")
    return "".join(out)


def set_slot_text(t, text):
    """Write text into an hp:t, turning newline characters back into hp:lineBreak (reusing the existing element)."""
    import copy as _c
    brk = next((c for c in t if ln(c) == "lineBreak"), None)
    for c in list(t):
        t.remove(c)
    parts = text.split(chr(10))
    t.text = parts[0]
    for part in parts[1:]:
        b = _c.deepcopy(brk) if brk is not None else t.makeelement(t.tag.rsplit("}", 1)[0] + "}lineBreak", {})
        b.tail = part
        t.append(b)


def preamble_slots(tops):
    """Fillable text slots of the kept front matter (cover, band, callout boxes, text boxes, header tables):
    every non-blank hp:t whose only children are line breaks, in document order. id = "s<N>". Returns [(id, t)]."""
    out = []
    for p in tops:
        for t in p.iter():
            if ln(t) == "t" and all(ln(c) == "lineBreak" for c in t) and slot_text(t).strip():
                out.append((f"s{len(out)}", t))
    return out


import re as _re

_PLACEHOLDER = _re.compile(r"^[\s0Oo○◯□_\-.·,()（）\[\]년월일%~]*$")
_HINT = _re.compile(r"클릭|입력해|입력하|기재해|기재하|작성해|작성하|여기에|이곳")


BLANK = _re.compile(r"\(\s{2,}\)|\[\s{2,}\]|_{3,}|　{2,}|\s{3,}(?=[년월일])|(?<=[:：])\s{3,}")


def _is_placeholder(text):
    return bool(_PLACEHOLDER.match(text)) or (len(text) < 60 and bool(_HINT.search(text)))


def cell_own_text(tc):
    sub = kid(tc, "subList")
    return chr(10).join(own_text(p) for p in (kids(sub, "p") if sub is not None else []))


MARKS = "□☐☑☒■○◯●◎"
OPTION = _re.compile("([" + MARKS + r"])[ \t\u00a0\u3000]*([^" + MARKS + r"\n]*)")
_ROWNO = _re.compile(r"^\(?\d{1,3}[.)]?$|^[가-하][.)]$|^[①-⑳]$")


def choice_options(text):
    """Options of a checkbox/radio line: "□ 남  □ 여" -> (prefix before the first mark, [(mark, option text), ...]).
    A mark without text ("( ○ )") is not an option."""
    ms = list(OPTION.finditer(text))
    if not ms:
        return "", []
    def tidy(o):
        o = o.strip(" ,/" + chr(0xa0) + chr(0x3000))
        if o[-1:] in (")", chr(0xff09)) and "(" not in o and chr(0xff08) not in o:      # the closing bracket of "(□ 동의 □ 미동의)"
            o = o[:-1].strip()
        return o
    opts = [(m.group(1), tidy(m.group(2))) for m in ms]
    return text[:ms[0].start()].strip(" :：" + chr(10) + "("), [(k, o) for k, o in opts if o]


def is_choice(text):
    """Two or more short marked options, or one box with a short answer ("□ 동의함"). Running text with bullets is not a choice."""
    _, opts = choice_options(text)
    if any(len(o) > 24 for _, o in opts):
        return False
    return len(opts) >= 2 or (len(opts) == 1 and opts[0][0] in "□☐" and len(opts[0][1]) <= 14)


def _name(cells, r, c):
    x = cells.get((r, c))
    if not x:
        return ""
    t = cell_own_text(x[0]).strip()
    if not t or _is_placeholder(t) or BLANK.search(t) or _ROWNO.match(t) or is_choice(t):
        return ""
    return t.replace(chr(10), " ")


def _label(cells, r, c):
    """Nearest label to the left, else above."""
    for cc in range(c - 1, -1, -1):
        if _name(cells, r, cc):
            return _name(cells, r, cc)
    for rr in range(r - 1, -1, -1):
        if _name(cells, rr, c):
            return _name(cells, rr, c)
    return ""


def _head(cells, r, c):
    """The label above in the same column (a grid's column heading), looking through blank cells but stopping at
    the first cell that holds text (a label or a sample value)."""
    for rr in range(r - 1, -1, -1):
        x = cells.get((rr, c))
        if not x:
            continue
        t = cell_own_text(x[0]).strip()
        if not t or _is_placeholder(t):
            continue
        return _name(cells, rr, c)
    return ""


def table_fields(tops):
    """Input fields of the tables in `tops` (a form's blanks): cells that are empty or hold only a placeholder
    (blank, "0000년 00월 00일", "( )", "OOO"). Each gets the nearest non-empty label to its left, else above.
    -> [{"id": "f<top>.<table>.<row>.<col>", "label", "text", "tc"}]"""
    out = []
    for ti, top in enumerate(tops):
        for k, tbl in enumerate(tags(top, "tbl")):
            cells = {}
            for tr in kids(tbl, "tr"):
                for tc in kids(tr, "tc"):
                    a, s = kid(tc, "cellAddr"), kid(tc, "cellSpan")
                    if a is None:
                        continue
                    cells[(int(a.get("rowAddr")), int(a.get("colAddr")))] = (tc, int(s.get("colSpan")) if s is not None else 1)
            look = dict(cells)                                  # label lookup sees a merged cell on every coordinate it covers
            for tr in kids(tbl, "tr"):
                for tc in kids(tr, "tc"):
                    a, s = kid(tc, "cellAddr"), kid(tc, "cellSpan")
                    if a is None or s is None:
                        continue
                    r0, c0 = int(a.get("rowAddr")), int(a.get("colAddr"))
                    for dr in range(int(s.get("rowSpan", "1"))):
                        for dc in range(int(s.get("colSpan", "1"))):
                            look.setdefault((r0 + dr, c0 + dc), (tc, 1))
            for (r, c), (tc, cs) in sorted(cells.items()):
                sub = kid(tc, "subList")
                if sub is None or not kids(sub, "p"):
                    continue
                if tags(tc, "tbl"):                            # a nested table is not a blank
                    continue
                text = cell_own_text(tc)
                if text.strip() and is_choice(text):           # checkbox / radio options
                    pre, opts = choice_options(text)
                    out.append({"id": f"f{ti}.{k}.{r}.{c}", "label": pre or _label(look, r, c), "head": _head(look, r, c), "text": text.strip(),
                                "choices": [o for _, o in opts], "tc": tc})
                    continue
                if text.strip() and not _is_placeholder(text):
                    nb = sum(paragraph_blank_count(q) for q in kids(sub, "p"))   # a label cell with blanks inside its sentence: "월 (      )원"
                    if nb:
                        out.append({"id": f"f{ti}.{k}.{r}.{c}", "label": _label(look, r, c), "head": _head(look, r, c),
                                    "text": text.strip(), "blanks": nb, "tc": tc})
                    continue
                nxt = cells.get((r, c + cs))                   # an empty cell in front of a hint/placeholder cell is a spacer column
                if not text.strip() and nxt and _is_placeholder(cell_own_text(nxt[0])) and cell_own_text(nxt[0]).strip():
                    continue
                label = _label(cells, r, c)
                out.append({"id": f"f{ti}.{k}.{r}.{c}", "label": label, "head": _head(look, r, c), "text": text.strip(), "tc": tc})
    return out


def set_cell_text(tc, text):
    """Write `text` into a table cell's first paragraph, keeping that paragraph's run formatting; returns the paragraph."""
    sub = kid(tc, "subList")
    p = kids(sub, "p")[0]
    runs = kids(p, "run")
    if not runs:
        runs = [E.SubElement(p, p.tag.rsplit("}", 1)[0] + "}run", {"charPrIDRef": "0"})]
    with_t = [r for r in runs if kids(r, "t")]
    run = with_t[0] if with_t else runs[0]
    ts = kids(run, "t")
    t = ts[0] if ts else E.SubElement(run, run.tag.rsplit("}", 1)[0] + "}t")
    for extra in ts[1:]:
        run.remove(extra)
    set_slot_text(t, text)
    for r in with_t[1:]:
        for x in kids(r, "t"):
            r.remove(x)
    return p


def _text_nodes(p):
    return [t for r in kids(p, "run") for t in kids(r, "t")]


def paragraph_blank_count(p):
    return len(BLANK.findall("".join(slot_text(t) for t in _text_nodes(p))))


def fill_blanks(node, values):
    """Replace the inline blanks ("(      )", "____", the gap before 년/월/일, the gap after a colon) one by one with
    `values`. Blanks are found in the paragraph's whole text, so a blank split over several text runs still counts.
    A "[  ]" blank keeps its brackets ("[√]"); an empty value ("") skips a blank and leaves it as it is.
    `node` is a table cell or a paragraph; returns the last changed paragraph (None when nothing changed)."""
    todo = list(values)
    last = None
    sub = kid(node, "subList") if ln(node) == "tc" else None
    for p in (kids(sub, "p") if sub is not None else [node]):
        if not todo:
            break
        ts = _text_nodes(p)
        texts = [slot_text(t) for t in ts]
        full = "".join(texts)
        spans = [(m.start(), m.end()) for m in BLANK.finditer(full)][:len(todo)]
        if not spans:
            continue
        starts, pos = [], 0
        for x in texts:
            starts.append(pos)
            pos += len(x)
        vals = []
        for (s0, e0), v in zip(spans, [str(x) for x in todo]):
            gap = full[s0:e0]
            if not v.strip():                                  # an empty value leaves that blank as it is ("[  ]" not ticked)
                v = gap
            elif gap.startswith("["):                          # "[  ]" is a box to tick or count: the brackets stay ("[√]", "[2]")
                v = "[" + v.strip() + "]"
            vals.append(v)
        for (s0, e0), v in reversed(list(zip(spans, vals))):   # right to left keeps earlier offsets valid
            first = True
            for k, x in enumerate(texts):
                a, b = starts[k], starts[k] + len(x)
                lo, hi = max(a, s0), min(b, e0)
                if lo < hi or (first and a <= s0 <= b and s0 == e0):
                    texts[k] = x[:lo - a] + (v if first else "") + x[hi - a:]
                    first = False
        todo = todo[len(spans):]
        for t, new, old in zip(ts, texts, [slot_text(t) for t in ts]):
            if new != old:
                set_slot_text(t, new)
        last = p
    return last


def paragraph_fields(tops):
    """Inline blanks in running paragraphs outside tables (a date line "   년   월   일", "성명: (      )").
    -> [{"id": "p<top>", "label": first words of the paragraph, "text", "blanks": n, "p": top}]"""
    out = []
    for ti, top in enumerate(tops):
        text = own_text(top)
        nb = paragraph_blank_count(top)
        pre, opts = choice_options(text) if not tags(top, "tbl") else ("", [])
        ch = [o for _, o in opts] if is_choice(text) and not tags(top, "tbl") else []
        if nb or ch:
            f = {"id": f"p{ti}", "label": pre or " ".join(text.split())[:30], "head": "", "text": text.strip(), "blanks": nb, "p": top}
            if ch:
                f["choices"] = ch
            out.append(f)
    return out


def _squash(x):
    return _re.sub(r"[\s:：*※()（）\[\]·.,]|필수", "", x)


def choose_options(node, chosen):
    """Tick the options named in `chosen` (checkbox/radio marks of a cell or paragraph); every other option of the same
    line is cleared. A box mark becomes ☑, a circle becomes ●; a ticked mark that is not chosen goes back to □ / ○.
    Returns (last changed paragraph or None, number of options matched)."""
    chosen = [_squash(str(c)) for c in (chosen if isinstance(chosen, (list, tuple)) else [chosen])]
    sub = kid(node, "subList") if ln(node) == "tc" else None
    items = []                                                      # (text nodes, texts, offsets of marks, option text)
    for p in (kids(sub, "p") if sub is not None else [node]):
        ts = _text_nodes(p)
        texts = [slot_text(t) for t in ts]
        full = "".join(texts)
        for m in OPTION.finditer(full):
            items.append((p, ts, texts, m.start(1), _squash(m.group(2)), m.group(1)))
    if not items:
        return None, 0
    exact = [i for i, it in enumerate(items) if it[4] and it[4] in chosen]
    pick = set(exact) if exact else {i for i, it in enumerate(items) if it[4] and any(c and (c in it[4] or it[4] in c) for c in chosen)}
    last, changed = None, set()
    for i, (p, ts, texts, off, opt, mark) in enumerate(items):
        want = ("☑" if mark in "□☐☑☒■" else "●") if i in pick else ("□" if mark in "□☐☑☒■" else "○")
        if want == mark:
            continue
        pos = 0
        for k, x in enumerate(texts):
            if pos <= off < pos + len(x):
                texts[k] = x[:off - pos] + want + x[off - pos + 1:]
                break
            pos += len(x)
        changed.add(id(p))
        last = p
    for p, ts, texts, *_ in {id(it[0]): it for it in items}.values():
        if id(p) in changed:
            for t, new in zip(ts, texts):
                if slot_text(t) != new:
                    set_slot_text(t, new)
    return last, len(pick)


def wrapper_slots(outer, sub, start=0):
    """Text slots of a wrapper paragraph that lie outside the body cell (a letter's header grid: school, title, date)."""
    inside = {id(x) for x in sub.iter()}
    out = []
    for t in outer.iter():
        if id(t) not in inside and ln(t) == "t" and all(ln(c) == "lineBreak" for c in t) and slot_text(t).strip():
            out.append((f"s{start + len(out)}", t))
    return out


def is_placeholder(text):
    """Public name of the placeholder test (blank, "0000년 00월 00일", guide text)."""
    return _is_placeholder(text)


# ---------------------------------------------------------------- table-shaped lists of tables / figures
LIST_LABEL = _re.compile(r"\s*[<\[]?\s*(표|그림|사진|도표|Table|Figure)\s*(\d+)\s*[>\]]?\.?\s*")
LIST_PAGE = _re.compile(r"\s*\d+\s*\.?\s*")


def list_row_entries(texts):
    """Cell texts of one table row -> [(first cell index, kind, number)] for every "표 3 | title | 12." run of cells."""
    out, i = [], 0
    while i + 2 < len(texts):
        m = LIST_LABEL.fullmatch(texts[i])
        if m and texts[i + 1].strip() and LIST_PAGE.fullmatch(texts[i + 2]):
            out.append((i, m.group(1), int(m.group(2))))
            i += 3
        else:
            i += 1
    return out


def is_list_table(all_text, n_entries):
    """A list of tables/figures: several entry runs, or at least one under a "...목차" caption."""
    return n_entries >= 3 or (n_entries >= 1 and "목차" in _re.sub(r"\s+", "", all_text))


# --- images (BinData): type and pixel size without Pillow ---
import struct as _struct

MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "bmp": "image/bmp"}


def sniff(data):
    """-> (ext, width_px, height_px) for PNG/JPEG/GIF/BMP."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        w, h = _struct.unpack(">II", data[16:24])
        return "png", w, h
    if data[:6] in (b"GIF87a", b"GIF89a"):
        w, h = _struct.unpack("<HH", data[6:10])
        return "gif", w, h
    if data[:2] == b"BM":
        w, h = _struct.unpack("<ii", data[18:26])
        return "bmp", w, abs(h)
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            m = data[i + 1]
            if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                i += 2
                continue
            seg = _struct.unpack(">H", data[i + 2:i + 4])[0]
            if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                h, w = _struct.unpack(">HH", data[i + 5:i + 9])
                return "jpg", w, h
            i += 2 + seg
    raise ValueError("unsupported image format (use PNG, JPEG, GIF or BMP)")
