"""Extract the body of a template as content blocks (for the self-reproduction test and for quick drafts).

    extract-content.py TEMPLATE.hwpx --out content.json [--keep-first N]

Uses analyze-template.py to decide which paragraph is which role. Paragraphs before --keep-first (cover,
band, callout ... the "preamble") are not extracted; compose.py keeps them verbatim. Default keep-first =
index of the first paragraph that is a heading, bullet or data table.

Block types: heading, bullet, note, paragraph, spacer, table (rows + merges + caption).
Marker prefixes ("□ ", "○ ") are stripped: compose.py re-adds the template's own convention.
"""
import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fidelity as FID  # noqa: E402
import chart_ml  # noqa: E402
from hwpx_parts import kid, kids, paragraph_fields, preamble_slots, wrapper_slots, slot_text, table_fields, tags, txt  # noqa: E402

_spec = importlib.util.spec_from_file_location("analyze_template", Path(__file__).resolve().parent / "analyze-template.py")
AT = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(AT)

PREFIX = re.compile(r"^(\S)\s+(?=\S)")
MARKERS = ("bullet", "box", "arrow", "note", "symbol")


def cell_text(tc):
    """Text of the cell's own paragraphs (one line per paragraph); nested tables are not read."""
    sub = kid(tc, "subList")
    lines = ["".join("".join(t.itertext()) for r in kids(p, "run") for t in kids(r, "t")) for p in (kids(sub, "p") if sub is not None else [])]
    return "\n".join(lines).strip("\n")


def table_block(doc, f):
    tbl = next(iter(tags(doc.tops_by[f["sec_name"]][f["i"]], "tbl")))
    trs = kids(tbl, "tr")
    R, C = int(tbl.get("rowCnt")), int(tbl.get("colCnt"))
    grid = [["" for _ in range(C)] for _ in range(R)]
    merges, header_rows = [], 0
    row_h = [0] * R
    for tr in trs:
        cells = kids(tr, "tc")
        if cells and all(tc.get("header") == "1" for tc in cells):
            header_rows += 1
        for tc in cells:
            a, s = kid(tc, "cellAddr"), kid(tc, "cellSpan")
            r, c = int(a.get("rowAddr")), int(a.get("colAddr"))
            rs, cs = int(s.get("rowSpan")), int(s.get("colSpan"))
            grid[r][c] = cell_text(tc)
            h = int(kid(tc, "cellSz").get("height"))
            row_h[r] = max(row_h[r], h // rs if rs > 1 else h)   # stored height per row (spanning cells split evenly)
            if rs > 1 or cs > 1:
                merges.append({"r": r, "c": c, "rowspan": rs, "colspan": cs})
    cap = kid(tbl, "caption")
    caption = None
    if cap is not None:
        ts = [t for t in tags(cap, "t")]
        caption = "".join(t.text or "" for t in ts[-1:]).lstrip("> ").strip() if ts else None
    return {"type": "table", "caption": caption, "rows": grid, "merges": merges, "header_rows": header_rows or 1,
            "row_heights": row_h}


def is_form_table(top):
    """A table made of labels and blanks (>= 2 blank cells, >= 20% of its cells): a form field table, not a data table."""
    tbl = next(iter(tags(top, "tbl")), None)
    if tbl is None:
        return False
    n = len(tags(tbl, "tc"))
    k = len(table_fields([top]))
    nb = sum(1 for f in table_fields([top]) if f.get("blanks"))
    return k >= 2 and (k >= 0.2 * n or nb >= 3)


def extract(template, keep_first=None):
    res, feats = AT.analyze(template)
    doc_sec = res["structure"]["body_section"]
    feats = [f for f in feats if f["sec"] == doc_sec]
    doc = AT.Doc(template)
    role_of = {}
    for role, v in res["roles"].items():
        if role.startswith("_") or v["section"] != doc_sec:
            continue
        rep = next(f for f in feats if f["i"] == v["paragraph"])
        role_of.setdefault(AT.sem_key(rep), []).append(role)
    body_roles = {"heading_level1": "heading", "heading_level2": "heading", "heading_level3": "heading",
                  "bullet_body": "bullet", "sub_bullet": "bullet", "note_line": "note", "lead_statement": "bullet",
                  "spacer_paragraph": "spacer", "table_spacer": "spacer", "data_table": "table", "data_table_wide": "table"}
    blocks, first, form_seen, text_first = [], None, False, None
    for f in feats:
        kind = None
        for r in role_of.get(AT.sem_key(f), []):
            if r in body_roles:
                kind, role = body_roles[r], r
                break
        if f["kind"] == "table" and kind is None and f.get("table_class") in ("data_table", "data_table_wide"):
            kind, role = "table", "data_table"
        if kind == "table" and first is None and is_form_table(doc.tops_by[f["sec_name"]][f["i"]]):
            kind, role = None, None                     # a form's field table before any body text is part of the preamble
            form_seen = True
        if kind and first is None and kind in ("heading", "bullet", "table"):
            first = f["i"]
        if text_first is None and kind is None and f["kind"] == "text" and len(f["text"]) >= 30 and not form_seen:
            text_first = f["i"]                         # candidate: running text before any heading
        blocks.append((f, kind, role if kind else None))
    n_struct = sum(1 for f, kind, role in blocks if kind in ("heading", "bullet", "table"))
    if text_first is not None and n_struct < 4 and (first is None or text_first < first):
        first = text_first                              # a letter/notice (few headings): its running text is the body itself
    keep = first if keep_first is None else keep_first
    n_body = sum(1 for f, kind, role in blocks if kind in ("heading", "bullet", "table") and f["i"] >= (first or 0))
    n_hb = sum(1 for f, kind, role in blocks if kind in ("heading", "bullet"))
    n_long = sum(1 for f, kind, role in blocks if f["kind"] == "text" and len(f["text"]) >= 30)
    if not form_seen and n_hb < 4 and n_long == 0:        # a title and form tables, no running text: a form (quotation, resume, application)
        form_seen = any(f["kind"] == "table" and is_form_table(doc.tops_by[f["sec_name"]][f["i"]]) for f, kind, role in blocks)
    if keep_first is None and form_seen and (first is None or n_body < 5 or n_hb < 4):
        keep = len(doc.tops_by[doc.sections[doc_sec]])    # a pure form: everything stays, the blanks are filled via fields
    setup = next((i + 1 for i, p in enumerate(doc.tops_by[doc.sections[doc_sec]]) if next(iter(tags(p, "secPr")), None) is not None), 0)
    learned_keep = keep                              # what the form analysis found (used for the pour / fill verdict)
    if doc.sections[doc_sec] not in doc.wrapper:
        keep = max(keep or 0, setup)                 # compose always keeps that paragraph; as a block it would be written twice
    out = []
    for f, kind, role in blocks:
        if f["i"] < (keep or 0):
            continue
        origin = doc.tops_by[f["sec_name"]][f["i"]]
        prefix, before = "", len(out)
        if kind in ("heading", "bullet", "note"):
            m = PREFIX.match(f["text"]) if f["marker"] in MARKERS else None
            prefix = m.group(0) if m else ""
            b = {"type": kind, "text": f["text"][m.end():] if m else f["text"], "role": role}
            if kind == "heading":
                b["page_break"] = bool(f["page_break"])
            out.append(b)
        elif kind == "spacer":
            out.append({"type": "spacer", "role": role})
        elif kind == "table":
            b = table_block(doc, f); b["role"] = role; b["page_break"] = bool(f["page_break"])
            out.append(b)
        else:
            out.append({"type": "keep", "kind": f["kind"], "text": f["text"][:60]})   # not understood: carried as it is
        if len(out) > before:
            FID.stamp(out[-1], f["i"], origin, prefix)
    slots = [{"id": i, "text": slot_text(t)} for i, t in preamble_slots(doc.tops_by[doc.sections[res["structure"]["body_section"]]][:keep or 0])]
    bn = doc.sections[res["structure"]["body_section"]]
    if bn in doc.wrapper:
        slots += [{"id": i, "text": slot_text(t)} for i, t in wrapper_slots(*doc.wrapper[bn], start=len(slots))]
    for k, name in enumerate(doc.sections):
        if k != res["structure"]["body_section"]:
            slots += [{"id": f"x{k}.{i}", "text": slot_text(t)} for i, t in preamble_slots(doc.tops_by[name])]
    fields = [dict({"id": f["id"], "label": f["label"], "head": f["head"], "text": f["text"]}, **({"blanks": f["blanks"]} if f.get("blanks") else {}), **({"choices": f["choices"]} if f.get("choices") else {}))
              for f in table_fields(doc.tops_by[doc.sections[doc_sec]][:keep or 0]) + paragraph_fields(doc.tops_by[doc.sections[doc_sec]][:keep or 0])]
    suggest = "fill" if (learned_keep is not None and learned_keep >= len(doc.tops_by[doc.sections[doc_sec]])) or (len(fields) >= 6 and n_long == 0) else "pour"
    charts = []
    for n, name in enumerate(sorted((x for x in doc.z.namelist() if re.fullmatch(r"Chart/chart\d+\.xml", x)), key=lambda x: int(re.findall(r"\d+", x)[0]))):
        try:
            d = chart_ml.describe(doc.z.read(name))
        except Exception:                                         # an unreadable chart part is not an extraction failure
            continue
        size = None
        for sec in doc.sections:
            for t in doc.tops_by[sec]:
                for el in tags(t, "chart"):
                    if el.get("chartIDRef") == name:
                        sz = next(iter(tags(el, "sz")))
                        size = {"width_mm": round(int(sz.get("width")) / 283.465, 1), "height_mm": round(int(sz.get("height")) / 283.465, 1)}
        charts.append(dict({"id": f"c{n}", "part": name}, **d, **(size or {})))
    res_ = {"suggest_mode": suggest, "keep_first": keep, "slots": slots, "fields": fields, "blocks": out}
    if suggest != "fill":                                         # cover, letters, notes: lines for compose `front`
        import front_matter as FRONT
        total = len(doc.tops_by[doc.sections[doc_sec]])
        at = max(keep or 0, next((i + 1 for i, p in enumerate(doc.tops_by[doc.sections[doc_sec]]) if any(True for _ in tags(p, "secPr"))), 0))
        lines = FRONT.for_template(doc, bn, min(at, total))
        if lines:
            res_["front_lines"] = [{"id": i, "where": FRONT.place_of(p), "text": FRONT.line_text(p)} for i, _, p in lines]
    if charts:
        for c in charts:
            c["sig"] = FID.block_signature(c)                     # unchanged entries are left alone by compose
        res_["charts"] = charts                                   # existing charts: give new data with compose `charts`
    return res_


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):                    # Korean text must not crash a cp949 console
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("template", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--keep-first", type=int, default=None)
    a = ap.parse_args()
    c = extract(a.template, a.keep_first)
    a.out.write_text(json.dumps(c, ensure_ascii=False, indent=1), encoding="utf-8")
    from collections import Counter
    print(a.out, "keep_first", c["keep_first"], dict(Counter(b["type"] for b in c["blocks"])))
