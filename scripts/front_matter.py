"""Front matter (cover, submission letter, reading notes, running headers): free wording, fixed form.

Every text line of the parts that are kept from the template gets a stable id ("F<section>.<n>"). Lines the composer
rebuilds by itself (contents, lists of tables/figures, chapter dividers, opening outline headings) are not listed.
A rewrite never adds or changes a style: unchanged words keep their run, new words take the run of the words they
replace, inline objects (equations, pictures) stay where their {{개체N}} mark is, and lists grow or shrink by cloning
the template's own item paragraphs. Whatever is left untouched is reported, so old wording cannot slip through.
"""
import copy
import difflib
import re
import unicodedata

from hwpx_parts import is_list_table, kid, kids, list_row_entries, cell_own_text, ln, set_slot_text, slot_text, tags

TOKEN = re.compile(r"\d+|[A-Za-z]+|[가-힣]+|\s|.", re.S)
MARK = re.compile(r"\{\{개체\d+\}\}")
INLINE = ("equation", "pic", "rect", "ellipse", "line", "container", "ole", "chart")
LABEL_ONLY = re.compile(r"^[<〈【\[◆■□▣\s]*(목\s*차|차\s*례|표\s*목\s*차|그\s*림\s*목\s*차|제\s*출\s*문|일\s*러\s*두\s*기)[>〉】\]\s]*$|^[^:：]{1,6}[:：]$")


def segments(p):
    """-> (groups, objects): the paragraph's text nodes split at its inline objects."""
    groups, objects = [[]], []
    for run in kids(p, "run"):
        for child in run:
            if ln(child) == "t":
                groups[-1].append(child)
            elif ln(child) in INLINE:
                objects.append(child)
                groups.append([])
    return groups, objects


def line_text(p):
    groups, _ = segments(p)
    out = []
    for k, g in enumerate(groups):
        if k:
            out.append("{{개체%d}}" % k)
        out.append("".join(slot_text(t) for t in g))
    return "".join(out)


def spread(nodes, new):
    """Write `new` over a run of text nodes, keeping each word in the run it came from."""
    old = [slot_text(t) for t in nodes]
    if "".join(old) == new:
        return
    if len(nodes) == 1:
        set_slot_text(nodes[0], new)
        return
    a = TOKEN.findall("".join(old))
    b = TOKEN.findall(new)
    owner, pos, k, end = [], 0, 0, len(old[0])
    for tok in a:                                             # which node holds each old word (by its first character)
        while pos >= end and k < len(old) - 1:
            k += 1
            end += len(old[k])
        owner.append(k)
        pos += len(tok)
    parts = [""] * len(nodes)
    last = next((i for i, t in enumerate(old) if t.strip()), 0)
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            for i, j in zip(range(i1, i2), range(j1, j2)):
                last = max(last, owner[i])
                parts[last] += b[j]
            continue
        if j1 == j2:
            continue
        if i2 > i1:                                           # replaced words take the run that held most of the old ones
            weight = {}
            for i in range(i1, i2):
                weight[owner[i]] = weight.get(owner[i], 0) + len(a[i].strip())
            last = max(last, max(weight, key=weight.get))
        parts[last] += "".join(b[j1:j2])
    for t, text in zip(nodes, parts):
        set_slot_text(t, text)


def drop_cache(p):
    cache = kid(p, "linesegarray")
    if cache is not None:
        p.remove(cache)


def char_metrics(header_xml):
    """{charPr id: (height, width ratio, letter spacing)} for Hangul text."""
    out = {}
    for m in re.finditer(r'<hh:charPr id="(\d+)"[^>]*?height="(\d+)".*?</hh:charPr>', header_xml, re.S):
        ratio = re.search(r'<hh:ratio hangul="(\d+)"', m.group(0))
        space = re.search(r'<hh:spacing hangul="(-?\d+)"', m.group(0))
        out[m.group(1)] = (int(m.group(2)), int(ratio.group(1)) / 100 if ratio else 1.0, int(space.group(1)) / 100 if space else 0.0)
    return out


def estimate(p, metrics):
    """Rough advance width of a paragraph's own text in HWPUNIT."""
    total = 0.0
    for run in kids(p, "run"):
        h, ratio, space = metrics.get(run.get("charPrIDRef"), (1000, 1.0, 0.0))
        for t in kids(run, "t"):
            for c in slot_text(t):
                full = unicodedata.east_asian_width(c) in "WF"
                total += h * ratio * (1.0 if full else 0.5) * (1 + space)
    return total


def single_line_room(p):
    """Line width the template gave this paragraph when it stood on one line in a table cell, else None."""
    cache = kid(p, "linesegarray")
    sub = p.getparent()
    if cache is None or sub is None or ln(sub) != "subList" or ln(sub.getparent()) != "tc" or len(kids(cache, "lineseg")) != 1:
        return None
    return int(kids(cache, "lineseg")[0].get("horzsize", "0")) or None


def fit_one_line(p, room, metrics, warnings, ident):
    """A line the template held on one line must not wrap now: use the cell's own "한 줄로 입력" (letter spacing is
    tightened only if the text really is too wide). No new styles are created."""
    need = estimate(p, metrics)
    if not room or need <= room * 0.97 or "\n" in line_text(p):
        return
    sub = p.getparent()
    cache_free = all(len(kids(kid(q, "linesegarray"), "lineseg")) == 1 for q in kids(sub, "p") if kid(q, "linesegarray") is not None)
    if need > room * 1.4 or not cache_free:
        warnings.append(f"front line {ident}: wider than the place it has (about {need / room:.1f}x); shorten it or check the wrap in a render")
        return
    sub.set("lineWrap", "SQUEEZE")
    warnings.append(f"front line {ident}: fits tightly, so its cell was set to \"한 줄로 입력\" (keeps one line); check it in a render")


def rewrite(p, new, warnings, ident, metrics=None):
    room = single_line_room(p) if metrics else None
    changed_text = new != line_text(p)
    groups, objects = segments(p)
    pieces = MARK.split(new)
    if len(pieces) != len(groups):
        warnings.append(f"front line {ident}: keep the {len(objects)} object mark(s) {{{{개체N}}}} in the new text; the object(s) were kept at the end")
        pieces = [new if k == 0 else "" for k in range(len(groups))]
        pieces[0] = MARK.sub("", new)
    for group, piece in zip(groups, pieces):
        if group:
            spread(group, piece)
        elif piece:
            warnings.append(f"front line {ident}: there is no text position there; {piece[:20]!r} was not written")
    drop_cache(p)
    if room and changed_text:
        fit_one_line(p, room, metrics, warnings, ident)
    q = p.getparent()
    while q is not None:
        if ln(q) == "p":
            drop_cache(q)
        q = q.getparent()


def is_toc_line(p):
    ts = [t for run in kids(p, "run") for t in kids(run, "t")]
    for k, t in enumerate(ts):
        tab = next((c for c in t if ln(c) == "tab"), None)
        if tab is not None:
            tail = (tab.tail or "").strip() or ("".join(ts[k + 1].itertext()).strip() if k + 1 < len(ts) else "")
            if tail.isdigit():
                return True
    return False


def managed_tables(tops, divider_reader):
    """Tables the composer rebuilds itself: lists of tables/figures and chapter dividers."""
    out = []
    for top in tops:
        if divider_reader is not None and divider_reader(top):
            out.extend(tags(top, "tbl"))
            continue
        for tbl in tags(top, "tbl"):
            n = sum(len(list_row_entries([cell_own_text(c) for c in kids(tr, "tc")])) for tr in kids(tbl, "tr"))
            if n and is_list_table("".join("".join(t.itertext()) for t in tags(tbl, "t")), n):
                out.append(tbl)
    return out


def for_template(doc, body_name, keep):
    """The editable lines of a template, leaving out what the composer rebuilds (shared by extraction and composing)."""
    from types import SimpleNamespace

    from chapters import Chapters
    chap = Chapters(SimpleNamespace(doc=doc, tops=doc.tops_by[body_name], sec_name=body_name))
    skip = None
    if chap.active and body_name not in doc.wrapper:
        body = {id(p) for p in doc.tops_by[body_name]}
        skip = lambda p: id(p) in body and chap.props.get(p.get("paraPrIDRef")) is not None
    return collect(doc, body_name, keep, chap.read_divider, skip)


def collect(doc, body_name, keep, divider_reader=None, skip=None):
    """-> [(id, section name, paragraph)] for every editable front-matter line, in document order."""
    out = []
    for k, name in enumerate(doc.sections):
        tops = doc.tops_by[name][:keep] if name == body_name else doc.tops_by[name]
        hidden = {p for tbl in managed_tables(tops, divider_reader) for p in tags(tbl, "p")}   # keep the elements: bare id() values get reused
        n = 0
        for top in tops:
            for p in [top] + [q for q in tags(top, "p") if q is not top]:
                if p in hidden or is_toc_line(p) or (skip is not None and skip(p)):
                    continue
                if not MARK.sub("", line_text(p)).strip():
                    continue
                out.append((f"F{k}.{n}", name, p))
                n += 1
    return out


def place_of(p):
    q = p.getparent()
    while q is not None:
        if ln(q) in ("header", "footer", "footNote", "endNote"):
            return ln(q)
        if ln(q) == "tc":
            return "table"
        if ln(q) == "drawText":
            return "textbox"
        q = q.getparent()
    return "body"


def width(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in MARK.sub("", text))


def list_block(lines, spec, warnings):
    """The consecutive paragraphs a list edit replaces: from/to ids, or everything listed under a heading line."""
    by_id = {i: p for i, _, p in lines}
    if spec.get("from"):
        a, b = by_id.get(spec["from"]), by_id.get(spec.get("to", spec["from"]))
        if a is None or b is None or a.getparent() is not b.getparent():
            warnings.append(f"front list {spec.get('from')}..{spec.get('to')}: the two lines must exist in the same cell or text flow; skipped")
            return []
        sib = list(a.getparent())
        return sib[sib.index(a):sib.index(b) + 1]
    squash = lambda s: re.sub(r"[\s◆■□▣<>〈〉【】\[\]]", "", s)
    head = next((p for _, _, p in lines if squash(line_text(p)) == squash(spec.get("under", ""))), None)
    if head is None:
        warnings.append(f"front list under {spec.get('under')!r}: heading line not found; skipped")
        return []
    listed = {id(p) for _, _, p in lines}
    sib = list(head.getparent())
    block = [p for p in sib[sib.index(head) + 1:] if ln(p) == "p"]
    if not any(id(p) in listed for p in block):                # the items sit in the table cell after the heading's cell
        cell = head
        while cell is not None and ln(cell) != "tc":
            cell = cell.getparent()
        if cell is not None:
            table = cell.getparent().getparent()
            cells = [c for tr in kids(table, "tr") for c in kids(tr, "tc")]
            for nxt in cells[cells.index(cell) + 1:]:
                block = kids(kid(nxt, "subList"), "p")
                if any(id(p) in listed for p in block):
                    break
    while block and id(block[-1]) not in listed:
        block = block[:-1]
    if not block:
        warnings.append(f"front list under {spec.get('under')!r}: no items found below it; skipped")
    return block


def top_gap(sub):
    """Free space above the text of a vertically centred cell, from the template's own line layout (None if unknown)."""
    cell = sub.getparent()
    size = kid(cell, "cellSz")
    ends = [int(s.get("vertpos")) + int(s.get("vertsize")) for p in kids(sub, "p") for c in kids(p, "linesegarray") for s in kids(c, "lineseg")]
    if size is None or not ends:
        return None
    margin = cell_margin(cell)
    return max(0, (int(size.get("height")) - int(margin["top"]) - int(margin["bottom"]) - max(ends)) // 2)


def cell_margin(cell):
    own = kid(cell, "cellMargin")
    if cell.get("hasMargin") == "1" and own is not None:
        return {k: own.get(k, "0") for k in ("left", "right", "top", "bottom")}
    table = cell.getparent().getparent()
    inner = kid(table, "inMargin")
    return {k: (inner.get(k, "0") if inner is not None else "0") for k in ("left", "right", "top", "bottom")}


def anchor_top(sub, gap):
    """Top-align a cell, keeping the free space the template showed above its text as the cell's own top margin."""
    cell = sub.getparent()
    margin = cell_margin(cell)
    sub.set("vertAlign", "TOP")
    own = kid(cell, "cellMargin")
    if own is None or not gap:
        return
    margin["top"] = str(int(margin["top"]) + gap)
    for k, v in margin.items():
        own.set(k, v)
    cell.set("hasMargin", "1")


def rewrite_list(block, items, warnings, name):
    texts = [p for p in block if MARK.sub("", line_text(p)).strip()]
    blanks = [p for p in block if p not in texts]
    spaced = len(blanks) * 2 >= len(texts) - 1 > 0
    common = max(texts, key=lambda p: (sum(q.get("paraPrIDRef") == p.get("paraPrIDRef") for q in texts), -len(segments(p)[1])))
    parent, at = block[0].getparent(), list(block[0].getparent()).index(block[0])
    before = sum(width(line_text(p)) for p in texts)
    centred = ln(parent) == "subList" and parent.get("vertAlign") == "CENTER" and ln(parent.getparent()) == "tc"
    gap = top_gap(parent) if centred else None                  # measured before anything is changed
    new = []
    for k, text in enumerate(items):
        wanted = len(MARK.findall(text))
        if wanted:                                              # an item that keeps an object copies the item that has it
            sample = next((p for p in texts if len(segments(p)[1]) == wanted), None)
            if sample is None:
                warnings.append(f"front list {name}: no template item holds {wanted} object(s); the mark was dropped from {text[:20]!r}")
                sample, text = common, MARK.sub("", text)
        elif len(items) == len(texts) and not segments(texts[k])[1]:
            sample = texts[k]
        else:
            sample = common
        p = copy.deepcopy(sample)
        rewrite(p, text, warnings, f"{name}[{k}]")
        if spaced and new:
            gap = copy.deepcopy(blanks[0])
            drop_cache(gap)
            new.append(gap)
        new.append(p)
    for p in block:
        parent.remove(p)
    for k, p in enumerate(new):
        parent.insert(at + k, p)
    after = sum(width(t) for t in items)
    if centred and after < before * 0.8:                       # a shorter list must not sink to the middle of a full-page cell
        anchor_top(parent, gap)
        warnings.append(f"front list {name}: the shorter list is aligned to the top of its cell, where the original one started")
    q = parent
    while q is not None:
        if ln(q) == "p":
            drop_cache(q)
        q = q.getparent()
    if after > before * 1.15 + 20:
        warnings.append(f"front list {name}: the new items are {after / max(before, 1):.1f} times as long as the old ones; check the page in a render")
    return new


def apply(lines, spec, warnings, original=None, on_list=None, metrics=None):
    """Apply a `front` edit. -> (changed sections, changed elements, [unchanged lines still to review]).
    on_list(section, old paragraphs, parent, new paragraphs) is told about every replaced list."""
    spec = spec or {}
    unknown = set(spec) - {"replace", "lines", "lists", "keep", "doc_title"}
    if unknown:
        warnings.append(f"front: unknown key(s) {sorted(unknown)}")
    by_id = {i: (name, p) for i, name, p in lines}
    original = original or {i: line_text(p) for i, _, p in lines}
    touched, changed, done, gone = set(), [], set(), set()

    def mark(name, p):
        touched.add(name)
        changed.append(p)

    blocks = [(entry, list_block(lines, entry, warnings)) for entry in spec.get("lists", [])]   # found before any edit
    edits = spec.get("lines") or {}
    if isinstance(edits, list):
        edits = {e["id"]: e["text"] for e in edits}
    for ident, text in edits.items():
        if ident not in by_id:
            warnings.append(f"front line {ident!r} not found; skipped")
            continue
        name, p = by_id[ident]
        old = original[ident]
        rewrite(p, text, warnings, ident, metrics)
        if width(text) > width(old) * 1.3 + 8 and "\n" not in text:
            warnings.append(f"front line {ident}: much longer than the original ({old.strip()[:24]!r}); it may wrap or overflow, check a render")
        done.add(ident)
        mark(name, p)
    for entry, block in blocks:
        if not block:
            continue
        ids = [i for i, _, p in lines if p in block]
        name = by_id[ids[0]][0]
        parent = block[0].getparent()
        added = rewrite_list(block, entry.get("items", []), warnings, entry.get("under") or entry.get("from"))
        if on_list is not None:
            on_list(name, block, parent, added)
        done.update(ids)
        gone.update(ids)
        mark(name, parent)
    for old, new in (spec.get("replace") or {}).items():
        pattern = re.compile(r"\s*".join(re.escape(c) for c in old if not c.isspace()))
        hits = 0
        for ident, name, p in lines:
            if ident in done or ident in gone:
                continue
            text = line_text(p)
            if old in text:
                result = text.replace(old, new)
            elif pattern.search(text):                          # the same words, spaced differently
                result = pattern.sub(lambda m: new, text)
            else:
                continue
            rewrite(p, result, warnings, ident, metrics)
            mark(name, p)
            hits += 1
        if not hits:
            warnings.append(f"front replace: {old!r} not found in the front matter (a phrase split over several lines needs `lines`)")
    keep = set(spec.get("keep") or []) | set(edits)             # a line written on purpose is reviewed, even if unchanged
    left = []
    for ident, name, p in lines:
        if ident in gone or ident in keep:
            continue
        text = line_text(p)
        if text == original[ident] and not LABEL_ONLY.match(text.strip()):
            left.append({"id": ident, "text": text.strip()})
    return touched, changed, left
