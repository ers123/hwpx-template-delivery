"""Structural edits of an existing HWPX (no template needed), byte-preserving.

    edit-doc.py IN.hwpx OUT.hwpx --ops ops.json

ops.json is a list; each op finds its anchor by text and acts on a clone of the anchor, so the new paragraph or
row has exactly the anchor's formatting:

  {"op": "insert_after",  "match": "text inside the anchor paragraph", "text": "new text", "nth": 1}
  {"op": "insert_before", "match": "...", "text": "..."}
  {"op": "delete",        "match": "..."}                      removes the paragraph (never a cell's last paragraph)
  {"op": "add_rows", "table": "text inside the table", "rows": [["a", "b", "c"], ...],
                     "after_row": 3 | "last", "template_row": 3}   clones a row per entry (default: the last row)

`match` is searched in the typed text of every paragraph (tables included); "nth" (default 1) picks the n-th hit.
Only the top-level paragraphs that contain an edit are written again (the layout cache of changed paragraphs is
dropped); every other byte of every part stays. A refused op (merged rows crossing the insertion point, anchor not
found, paragraph holding the section definition) is reported and the output is not written (exit 1).
The idea of structure edits on a finished document (insert a paragraph like its neighbour, add table rows)
follows airmang/python-hwpx's copy_to / insert_rows; the implementation here is separate.
"""
import argparse
import copy
import json
import sys
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hwpx_bytes as HB  # noqa: E402
from hwpx_parts import E, PARSER, kid, kids, ln, own_text, set_slot_text, strip_cache, tags  # noqa: E402

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

import re  # noqa: E402

SECTION = re.compile(r"^Contents/section\d+\.xml$")


class Refused(Exception):
    pass


def set_par_text(p, text):
    """Typed text of a paragraph := text (first text run keeps its formatting, other text is removed)."""
    runs = kids(p, "run")
    with_t = [r for r in runs if kids(r, "t")]
    run = with_t[0] if with_t else (runs[0] if runs else E.SubElement(p, p.tag.rsplit("}", 1)[0] + "}run", {"charPrIDRef": "0"}))
    ts = kids(run, "t")
    t = ts[0] if ts else E.SubElement(run, run.tag.rsplit("}", 1)[0] + "}t")
    for x in ts[1:]:
        run.remove(x)
    set_slot_text(t, text)
    for r in with_t[1:]:
        for x in kids(r, "t"):
            r.remove(x)
    strip_cache(p)


class Section:
    def __init__(self, data):
        self.data = data
        self.root = E.fromstring(data, PARSER)
        self.tops = kids(self.root, "p")
        self.scan = [c for c in HB.scan(data).children if c.local == b"p"]
        if len(self.scan) != len(self.tops):
            raise ValueError("byte scan and parser disagree on the paragraph count")
        self.dirty = set()
        self.removed = set()
        self.before, self.after = {}, {}               # new top-level paragraphs next to an original one
        self.next_id = max([int(e.get("id")) for e in self.root.iter() if (e.get("id") or "").isdigit() and int(e.get("id")) < 2 ** 31 - 1] + [1_000_000_000]) + 1

    def fresh(self):
        self.next_id += 1
        return str(self.next_id)

    def top_of(self, el):
        while el.getparent() is not self.root:
            el = el.getparent()
        return el

    def find_par(self, match, nth=1):
        hits = [p for p in self.root.iter() if ln(p) == "p" and match in own_text(p)]
        # an outer paragraph holding a table only "matches" through its own runs; cell paragraphs are separate hits
        if len(hits) < nth:
            return None
        return hits[nth - 1]

    def renew_ids(self, el):
        for x in el.iter():
            if x.get("id") is not None and x.get("id").isdigit() and ln(x) in ("p", "tbl", "pic", "container"):
                x.set("id", self.fresh())

    def mark(self, el):
        self.dirty.add(id(self.top_of(el)))

    def result(self):
        ser = lambda el: E.tostring(el, encoding="UTF-8", with_tail=False)
        repl = []
        for sp, top in zip(self.scan, self.tops):
            pre, post = self.before.get(id(top), []), self.after.get(id(top), [])
            if id(top) in self.removed:
                repl.append((sp.start, sp.end, b""))
            elif id(top) in self.dirty or pre or post:
                body = ser(top) if id(top) in self.dirty else self.data[sp.start:sp.end]
                repl.append((sp.start, sp.end, b"".join(ser(x) for x in pre) + body + b"".join(ser(x) for x in post)))
        return HB.splice(self.data, repl) if repl else self.data


def op_insert(sec, op, after):
    p = sec.find_par(op["match"], op.get("nth", 1))
    if p is None:
        raise Refused(f"anchor {op['match']!r} not found")
    if tags(p, "tbl") and p.getparent() is sec.root:
        raise Refused(f"anchor {op['match']!r} is a paragraph that holds a table; anchor on a text paragraph")
    new = copy.deepcopy(p)
    for x in list(new.iter()):                                    # a clone carries text only: drop section definitions and drawings
        if ln(x) in ("secPr", "colPr") and x.getparent() is not None:
            x.getparent().remove(x)
    set_par_text(new, op["text"])
    sec.renew_ids(new)
    par = p.getparent()
    if par is sec.root:
        (sec.after if after else sec.before).setdefault(id(p), []).append(new)
        return
    par.insert(par.index(p) + (1 if after else 0), new)
    sec.mark(p)


def op_delete(sec, op):
    p = sec.find_par(op["match"], op.get("nth", 1))
    if p is None:
        raise Refused(f"paragraph {op['match']!r} not found")
    par = p.getparent()
    if list(tags(p, "secPr")):
        raise Refused("that paragraph holds the section definition (secPr); it is never deleted")
    if par is not sec.root and len(kids(par, "p")) == 1:
        raise Refused("that is the only paragraph of its cell/box; a cell without a paragraph crashes Hancom")
    if par is sec.root:
        sec.removed.add(id(p))
        return
    sec.mark(p)
    par.remove(p)


def op_add_rows(sec, op):
    cands = [t for t in tags(sec.root, "tbl") if op["table"] in "".join("".join(x.itertext()) for x in tags(t, "t"))]
    tbl = min(cands, key=lambda t: len(tags(t, "tbl")) * 10 ** 6 + len("".join("".join(x.itertext()) for x in tags(t, "t")))) if cands else None   # innermost table
    if tbl is None:
        raise Refused(f"table containing {op['table']!r} not found")
    trs = kids(tbl, "tr")
    def plain(tr):
        return all(int((kid(tc, "cellSpan").get("rowSpan", "1") if kid(tc, "cellSpan") is not None else "1")) == 1 for tc in kids(tr, "tc"))
    flat = [i for i, tr in enumerate(trs) if plain(tr)]
    if op.get("template_row") in (None, "last"):                # default: the last row without row-merged cells that has the most columns
        if not flat:
            raise Refused("every row has a cell merged across rows; give template_row explicitly")
        widest = max(len(kids(trs[i], "tc")) for i in flat)
        tpl_i = max(i for i in flat if len(kids(trs[i], "tc")) == widest)
    else:
        tpl_i = int(op["template_row"])
    at = len(trs) - 1 if op.get("after_row") in (None, "last") else int(op["after_row"])
    if not (0 <= tpl_i < len(trs) and 0 <= at < len(trs)):
        raise Refused("row index out of range")
    n = len(op["rows"])
    for i, tr in enumerate(trs):                                  # a merged cell crossing the insertion point would be cut
        for tc in kids(tr, "tc"):
            s = kid(tc, "cellSpan")
            rs = int(s.get("rowSpan", "1")) if s is not None else 1
            if rs > 1 and (i <= at < i + rs - 1 or i == tpl_i):
                raise Refused("a cell merged across rows crosses the insertion point or the template row; pick another template_row/after_row")
    for k, vals in enumerate(op["rows"]):
        new = copy.deepcopy(trs[tpl_i])
        sec.renew_ids(new)
        tcs = kids(new, "tc")
        if len(vals) > len(tcs):
            raise Refused(f"row has {len(vals)} values but the template row has {len(tcs)} cells")
        for j, tc in enumerate(tcs):
            sub = kid(tc, "subList")
            ps = kids(sub, "p")
            for extra in ps[1:]:
                sub.remove(extra)
            set_par_text(ps[0], vals[j] if j < len(vals) else "")
        tbl.insert(tbl.index(trs[at]) + 1 + k, new)
    for i, tr in enumerate(kids(tbl, "tr")):                      # renumber row addresses
        for tc in kids(tr, "tc"):
            kid(tc, "cellAddr").set("rowAddr", str(i))
    tbl.set("rowCnt", str(len(kids(tbl, "tr"))))
    sec.mark(tbl)


def edit_section(data, ops):
    """Apply ops to one section; returns (new bytes, applied count, refusals)."""
    sec = Section(data)
    applied, refused = 0, []
    for op in ops:
        try:
            if op["op"] in ("insert_after", "insert_before"):
                op_insert(sec, op, op["op"] == "insert_after")
            elif op["op"] == "delete":
                op_delete(sec, op)
            elif op["op"] == "add_rows":
                op_add_rows(sec, op)
            else:
                raise Refused(f"unknown op {op['op']!r}")
            applied += 1
        except Refused as e:
            refused.append(f"{op.get('op')}: {e}")
    return sec.result(), applied, refused


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--ops", type=Path, required=True)
    a = ap.parse_args()
    ops = json.loads(a.ops.read_text(encoding="utf-8"))
    total, refusals = 0, []
    with ZipFile(a.src) as zin:
        names = [i.filename for i in zin.infolist()]
        sections = [n for n in names if SECTION.match(n)]
        new = {}
        left = list(ops)
        for n in sections:                         # each op is applied to the first section where its anchor is found
            data = zin.read(n)
            mine, rest = [], []
            for op in left:
                key = op.get("match") or op.get("table")
                present = key in "".join(t.text or "" for t in E.fromstring(data, PARSER).iter() if ln(t) == "t") or any(key in "".join(x.itertext()) for x in E.fromstring(data, PARSER).iter() if ln(x) == "t")
                (mine if present else rest).append(op)
            if mine:
                out_b, ok, ref = edit_section(data, mine)
                new[n] = out_b
                total += ok
                refusals += ref
            left = rest
        refusals += [f"{o.get('op')}: anchor {(o.get('match') or o.get('table'))!r} not found in any section" for o in left]
        if refusals:
            print(json.dumps({"applied": total, "refused": refusals}, ensure_ascii=False, indent=1))
            print("FAILED: nothing written", file=sys.stderr)
            sys.exit(1)
        with ZipFile(a.out, "w") as zout:
            for info in zin.infolist():
                payload = new.get(info.filename, zin.read(info.filename))
                zi = copy.copy(info)
                zout.writestr(zi, payload, compress_type=ZIP_STORED if info.filename == "mimetype" else info.compress_type)
    from validate_hwpx import validate
    errs, _ = validate(a.out)
    print(json.dumps({"applied": total, "refused": [], "errors": errs}, ensure_ascii=False, indent=1))
    sys.exit(1 if errs else 0)
