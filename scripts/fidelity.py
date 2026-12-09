"""Lossless by construction: what was not changed is copied, not rebuilt.

extract-content marks every block with where it came from ("source"), a fingerprint of that template paragraph
("mark") and of the block as extracted ("sig"). compose then
  - copies the template paragraph as it is when the block was not touched (any kind, also ones it does not understand),
  - rewrites only the changed words of a text block, keeping each run's look,
  - builds from patterns only what is really new.
"""
import copy
import hashlib
import json
import re

from hwpx_parts import kid, kids, slot_text, tags

OWN_KEYS = ("source", "mark", "sig", "original")


def _hash(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def paragraph_mark(p):
    """Fingerprint of a template paragraph: its text and the objects it holds (not ids or layout caches)."""
    shape = ",".join(f"{k}{sum(1 for _ in tags(p, k))}" for k in ("tbl", "pic", "chart", "equation"))
    return _hash("".join(slot_text(t) for t in tags(p, "t")) + "|" + shape + "|" + str(p.get("paraPrIDRef")))


def block_signature(block):
    return _hash(json.dumps({k: v for k, v in block.items() if k not in OWN_KEYS}, ensure_ascii=False, sort_keys=True))


def edit_table(p, block, warnings, rewrite):
    """New values in the template's own table: same rows, columns and merges -> only the changed cells are rewritten.
    -> True when done; False when the shape changed (the table then has to be built from a pattern)."""
    found = list(tags(p, "tbl"))
    rows = block.get("rows")
    if len(found) < 1 or not rows or block.get("original") is None:
        return False
    tbl, before = found[0], block["original"]
    if (int(tbl.get("rowCnt")), int(tbl.get("colCnt"))) != (len(rows), max(map(len, rows))) or [len(r) for r in rows] != [len(r) for r in before["rows"]]:
        return False
    if block.get("merges", []) != before.get("merges", []):
        return False
    cells = {}
    for tr in kids(tbl, "tr"):
        for tc in kids(tr, "tc"):
            a = kid(tc, "cellAddr")
            cells[(int(a.get("rowAddr")), int(a.get("colAddr")))] = tc
    edits = []
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            if value == before["rows"][r][c]:
                continue
            tc = cells.get((r, c))
            if tc is None:
                return False
            paras = [q for q in kids(kid(tc, "subList"), "p") if "".join(slot_text(t) for run in kids(q, "run") for t in kids(run, "t")).strip()]
            lines = value.split("\n")
            if len(paras) == 1:
                edits.append((paras[0], value, r, c))
            elif len(paras) == len(lines):
                edits += [(q, line, r, c) for q, line in zip(paras, lines)]
            else:
                return False                          # an empty cell or a different number of lines: no place to write safely
    for q, value, r, c in edits:
        rewrite(q, value, warnings, f"table cell ({r},{c})")
    if block.get("caption") != before.get("caption"):
        warnings.append("table caption changed: edit it with `front` or give the table as a new block")
    return True


def stamp(block, index, paragraph, prefix=""):
    block["source"] = index
    block["mark"] = paragraph_mark(paragraph)
    if prefix:
        block["prefix"] = prefix
    block["sig"] = block_signature(block)
    if block.get("type") == "table":                         # remembered so that changed cells can be found
        block["original"] = copy.deepcopy({k: block[k] for k in ("rows", "merges", "caption") if k in block})   # its own copy: edits must not reach it
    return block


def source_of(block, tops):
    """The template paragraph a block came from, if this template really has it there."""
    i = block.get("source")
    if isinstance(i, int) and 0 <= i < len(tops) and paragraph_mark(tops[i]) == block.get("mark"):
        return tops[i]
    return None


def untouched(block, tops):
    return source_of(block, tops) is not None and block_signature(block) == block.get("sig")


def same_structure(blocks, tops, kinds):
    """True when every block of these kinds is still the template's own (so pages derived from them need no rebuild)."""
    return all(untouched(b, tops) for b in blocks if b.get("type") in kinds)
