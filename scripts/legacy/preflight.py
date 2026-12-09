#!/usr/bin/env python3
"""Check, before building, that TEMPLATE + ROLES + CONTENT can produce a clean output.

    preflight.py TEMPLATE.hwpx ROLES.json CONTENT.json [--json out.json]

Checks (each finding is an error or a warning):
  exemplars  every roles.<role>.exemplar_path (and tables[0], structure.cover.toc.line_exemplar_path) that the
             builder reads resolves in the template's body section: top-level paragraph index in range and, if
             an XPath follows hp:p[N], it matches. Roles needed by the content (below) or by build_profile.exemplars
             are errors when they fail; other roles only warn. Roles with "status" (not present) have no path.
  coverage   every content block type has a role: heading level 1/2/3 -> heading_levelN, bullet/paragraph/note ->
             bullet_body, table -> tables[0] (+ table_caption when a table has a caption), chart ->
             chart_host_paragraph (+ a caption role unless structure.chart_block.caption == "row"),
             chapter_title -> chapter_title_page, toc_item -> toc. A needed role that is "not present" is an error.
  capacity   for each content table, an estimate of the cell widths (the same column-width allocation as build.py: stub
             columns at natural width, label column shrunk toward its longest word, value columns share the rest) and the text widths at the exemplar cell's font size; any cell
             whose text needs more lines than the template body/header row holds is a warning (the builder grows
             the row, so this predicts taller rows and page-fit pressure, not breakage). Estimates use the same
             rough glyph metrics as build.py (Hangul = 1 em, digits 0.56, ...), so treat them as hints.

Exit 0: no errors (warnings allowed). Exit 1: errors. Exit 2: input error.
"""
import argparse
import json
import math
import re
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]  # own folder + scripts/
from hwpx_parts import kids, parse, section_names, tags, ln  # noqa: E402
from content_blocks import load  # noqa: E402

NS = {"hp": "http://www.hancom.co.kr/hwpml/2011/paragraph", "hs": "http://www.hancom.co.kr/hwpml/2011/section",
      "hh": "http://www.hancom.co.kr/hwpml/2011/head", "hc": "http://www.hancom.co.kr/hwpml/2011/core"}

DEFAULT_PROTOS = {"header_label": [0, 0], "header_stub": [0, 1], "header_value": [0, 2], "total_label": [1, 0],
                  "total_stub": [1, 1], "total_value": [1, 2], "group_label": [2, 0], "body_label": [3, 0],
                  "body_stub": [3, 1], "body_value": [3, 2]}
TOTAL_LABELS = {"합계", "전체", "계", "소계"}
NUMERIC_RE = re.compile(r"^[\s()\d.,%점명+\-]*\d[\s()\d.,%점명+\-]*$")


# ---- text metrics (same rough model as build.py) ---------------------------------------------
def char_em(ch):
    o = ord(ch)
    if ch == " ":
        return 0.40
    if o >= 0x1100 and not (0x2018 <= o <= 0x201F):
        return 1.0
    if ch.isdigit():
        return 0.56
    if ch.isupper():
        return 0.70
    if ch.islower():
        return 0.55
    if ch in "%&@":
        return 0.95
    return 0.40


def text_w(s, pt100, spacing=0.0):
    return sum(char_em(c) for c in s) * pt100 * (1 + spacing / 100.0)


def wrap_lines(s, width, pt100, spacing=0.0):
    if not s:
        return 1
    lines, cur = 1, 0.0
    space = text_w(" ", pt100, spacing)
    for tok in s.split(" "):
        w = text_w(tok, pt100, spacing)
        need = w if cur == 0 else cur + space + w
        if need <= width:
            cur = need
            continue
        if cur > 0:
            lines += 1
            cur = 0.0
        while w > width:
            lines += 1
            w -= width
        cur = w
    return lines


def is_numeric(s):
    return bool(NUMERIC_RE.match(s or ""))


# ---- exemplar resolution (mirrors build.resolve_exemplar) ----------------------------------------
def resolve(tops, path, nested=True):
    """-> (element or None, error message or None)"""
    m = re.search(r"hp:p\[(\d+)\](.*)$", path or "")
    if not m:
        return None, "exemplar_path has no hp:p[N] (%r)" % (path or "")[:60]
    idx = int(m.group(1))
    if idx >= len(tops):
        return None, "hp:p[%d] out of range (body has %d top-level paragraphs)" % (idx, len(tops))
    rest = m.group(2).strip("/ ")
    if not nested or not rest or rest == "hp:run/hp:tbl" or not re.fullmatch(r"[\w:\[\]/*@='\"]+", rest):
        return tops[idx], None
    try:
        found = tops[idx].xpath(rest, namespaces=NS)
    except Exception as e:
        return None, "XPath error: %s" % e
    return (found[0], None) if found else (None, "XPath %r matches nothing under hp:p[%d]" % (rest, idx))


def cell_at(tbl, r, c):
    for tc in tbl.findall("hp:tr/hp:tc", NS):
        a = tc.find("hp:cellAddr", NS)
        if int(a.get("rowAddr")) == r and int(a.get("colAddr")) == c:
            return tc
    return None


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("template", type=Path)
    cli.add_argument("roles", type=Path)
    cli.add_argument("content", type=Path)
    cli.add_argument("--json", type=Path)
    a = cli.parse_args()
    try:
        z = zipfile.ZipFile(a.template)
        roles = json.loads(a.roles.read_text(encoding="utf-8"))
        blocks = load(a.content)
        structure = roles.get("structure")
        legacy = structure is None
        names = section_names(z)
        body_idx = int((structure or {}).get("body_section", 0))
        sec = parse(z, names[body_idx])
        tops = kids(sec, "p")
        header = parse(z, "Contents/header.xml")
    except Exception as error:
        cli.exit(2, f"Input error: {error}\n")

    errors, warnings = [], []
    rr = roles.get("roles") or {}
    bp = roles.get("build_profile") or {}

    # ---- which roles does the content need? -------------------------------------------------------
    needs = defaultdict(set)                         # role name -> reasons
    types = defaultdict(int)
    cap_style = ((structure or {}).get("chart_block") or {}).get("caption", "row")
    any_table_caption = any(b["type"] == "table" and b.get("caption") for b in blocks)
    for b in blocks:
        t = b["type"]
        types[t] += 1
        if t == "page_break_hint":
            continue
        if t == "heading":
            needs["heading_level%s" % b.get("level", 1)].add("heading level %s" % b.get("level", 1))
        elif t in ("bullet", "paragraph", "note"):
            needs["bullet_body"].add(t)
        elif t == "table":
            needs["@tables[0]"].add("table")
        elif t == "chart":
            needs["chart_host_paragraph"].add("chart")
        elif t == "chapter_title":
            needs["chapter_title_page"].add("chapter_title")
        elif t == "toc_item":
            needs["toc"].add("toc_item")
        else:
            errors.append({"kind": "unknown_block_type", "detail": "block type %r has no role in the builder" % t})
    if any_table_caption:
        needs["@table_caption"].add("table caption")
    if types.get("chart") and cap_style != "row":
        needs["@figure_caption"].add("chart caption (chart_block.caption=%s)" % cap_style)

    def role_ok(name):
        r = rr.get(name)
        return bool(r and r.get("exemplar_path"))

    coverage = []
    for name, why in sorted(needs.items()):
        if name == "@tables[0]":
            ok = bool((roles.get("tables") or [{}])[0].get("exemplar_path")) if roles.get("tables") else False
            coverage.append({"need": "tables[0]", "for": sorted(why), "ok": ok})
            if not ok:
                errors.append({"kind": "role_missing", "role": "tables[0]", "detail": "content has tables but roles.json has no tables[0].exemplar_path"})
            continue
        cands = {"@table_caption": ["table_caption"],
                 "@figure_caption": [r for r in rr if r.startswith("figure_caption")] + ["table_caption"]}.get(name, [name])
        got = [c for c in cands if role_ok(c)]
        coverage.append({"need": name.lstrip("@"), "for": sorted(why), "ok": bool(got), "role": got[0] if got else None})
        if not got:
            state = (rr.get(cands[0]) or {}).get("status", "absent from roles.json")
            errors.append({"kind": "role_missing", "role": name.lstrip("@"), "detail": "needed for %s, but role is: %s" % (", ".join(sorted(why)), state)})

    # ---- exemplar paths ----------------------------------------------------------------------------
    wanted = {r for n in needs for r in ([n] if not n.startswith("@") else [])} | ({"table_caption"} if any_table_caption else set())
    wanted |= {rk for spec in (bp.get("exemplars") or {}).values() for rk in spec[:1] if rk}
    resolved = []
    for name, r in rr.items():
        path = r.get("exemplar_path")
        if not path:
            continue
        el, err = resolve(tops, path, not legacy)
        if err and err.startswith("exemplar_path has no hp:p[N]") and name not in wanted:
            resolved.append({"role": name, "path": path[:90], "ok": None, "error": "free-text path (not machine-resolvable; the builder does not read it)"})
            continue
        resolved.append({"role": name, "path": path[:90], "ok": el is not None, "error": err})
        if err:
            (errors if name in wanted else warnings).append({"kind": "exemplar_unresolved", "role": name, "detail": err})
    tbls = roles.get("tables") or []
    tbl_el = None
    if tbls:
        el, err = resolve(tops, tbls[0].get("exemplar_path"), False)
        if el is not None and el.find("hp:run/hp:tbl", NS) is None:
            el, err = None, "paragraph has no hp:run/hp:tbl"
        resolved.append({"role": "tables[0]", "path": (tbls[0].get("exemplar_path") or "")[:90], "ok": el is not None, "error": err})
        if err:
            errors.append({"kind": "exemplar_unresolved", "role": "tables[0]", "detail": err})
        else:
            tbl_el = el.find("hp:run/hp:tbl", NS)
    lp = (((structure or {}).get("cover") or {}).get("toc") or {}).get("line_exemplar_path")
    if lp:
        el, err = resolve(tops, lp, True)
        resolved.append({"role": "cover.toc.line_exemplar_path", "path": lp[:90], "ok": el is not None, "error": err})
        if err:
            errors.append({"kind": "exemplar_unresolved", "role": "cover.toc", "detail": err})

    # ---- table cell capacity ---------------------------------------------------------------------------
    capacity = []
    if tbl_el is not None:
        protos_spec = bp.get("table_protos") or DEFAULT_PROTOS
        cp = {c.get("id"): (int(c.get("height")), float(c.find("hh:spacing", NS).get("hangul", 0)))
              for c in header.iter("{%s}charPr" % NS["hh"])}
        try:
            protos = {k: cell_at(tbl_el, *rc) for k, rc in protos_spec.items()}
            if any(v is None for v in protos.values()):
                raise KeyError([k for k, v in protos.items() if v is None])
        except Exception as e:
            protos = None
            errors.append({"kind": "table_protos", "detail": "table prototype cells missing in the exemplar table: %s" % e})
        if protos:
            def metrics(k):
                run = protos[k].find("hp:subList/hp:p/hp:run", NS)
                return cp[run.get("charPrIDRef")]
            def size(k, a_):
                return int(protos[k].find("hp:cellSz", NS).get(a_))
            W = int(tbls[0].get("tbl_attrs", {}).get("width") or bp.get("table_width") or tbl_el.find("hp:sz", NS).get("width"))
            mg = protos["body_value"].find("hp:cellMargin", NS)
            margin_lr = int(mg.get("left")) + int(mg.get("right"))
            margin_tb = int(mg.get("top")) + int(mg.get("bottom"))
            label_w, stub_w, val_w = size("body_label", "width"), size("body_stub", "width"), size("body_value", "width")
            row_lines = {}
            for k in ("header_label", "body_label"):
                h = metrics(k)[0]
                row_lines[k] = max(1, int((size(k, "height") - margin_tb) // (h * 1.6)))
            for bi, b in enumerate(blocks):
                if b["type"] != "table":
                    continue
                rows = b["rows"]
                nc = max(len(r) for r in rows)
                hdr = b.get("header_rows", 1)
                body = rows[hdr:]
                kinds = ["label"]
                for c in range(1, nc):
                    vals = [r[c] for r in body if c < len(r) and r[c] != ""]
                    text = sum(1 for v in vals if not is_numeric(v))
                    kinds.append("stub" if vals and text > len(vals) / 2 and "value" not in kinds[1:] else "value")
                covered = {(m["r"] + dr, m["c"] + dc) for m in b.get("merges", []) for dr in range(m["rowspan"])
                           for dc in range(m["colspan"]) if dr or dc}
                spans = {(m["r"], m["c"]): m["colspan"] for m in b.get("merges", [])}
                def proto_of(r, c):
                    k = kinds[c]
                    if r < hdr:
                        return "header_" + k
                    if rows[r][0] in TOTAL_LABELS:
                        return ("total_" if k != "label" else "body_") + k
                    return "body_" + ("value" if k == "label" and is_numeric(rows[r][c]) else k)
                slack = margin_lr + 150
                minw, natw = [0.0] * nc, [0.0] * nc
                for r, row in enumerate(rows):
                    for c, text in enumerate(row):
                        if not text or (r, c) in covered or spans.get((r, c), 1) > 1 or c >= nc:
                            continue
                        h, sp = metrics(proto_of(r, c))
                        natw[c] = max(natw[c], text_w(text, h, sp) + slack)
                        minw[c] = max(minw[c], max(text_w(t, h, sp) for t in text.split(" ")) + slack)
                stub_i = [c for c in range(nc) if kinds[c] == "stub"]
                val_i = [c for c in range(nc) if kinds[c] == "value"]
                widths = [0.0] * nc
                for c in stub_i:
                    widths[c] = max(natw[c], stub_w)
                stub_sum = sum(widths[c] for c in stub_i)
                cap_hard = W - stub_sum - sum(minw[c] for c in val_i)
                cap_pref = W - stub_sum - sum(max(minw[c], val_w) for c in val_i)
                if natw[0] <= cap_pref:
                    w0 = max(natw[0], min(label_w, cap_pref))
                elif natw[0] <= min(cap_hard, label_w):
                    w0 = natw[0]
                else:
                    w0 = max(cap_pref, minw[0])
                w0 = min(w0, cap_hard)
                if w0 < minw[0]:
                    w0 = max(w0, 0.08 * W)
                widths[0] = w0
                rest, free = W - stub_sum - w0, list(val_i)
                while free:
                    share = rest / len(free)
                    tight = [c for c in free if minw[c] > share]
                    if not tight:
                        for c in free:
                            widths[c] = share
                        break
                    for c in tight:
                        widths[c] = minw[c]
                        rest -= minw[c]
                        free.remove(c)
                cap = b.get("caption") or ("table #%d" % bi)
                for r, row in enumerate(rows):
                    for c, text in enumerate(row):
                        if not text or (r, c) in covered or c >= nc:
                            continue
                        h, sp = metrics(proto_of(r, c))
                        w = sum(widths[c:c + spans.get((r, c), 1)]) - margin_lr
                        n = wrap_lines(text, w, h, sp)
                        allowed = row_lines["header_label" if r < hdr else "body_label"]
                        if n > allowed:
                            capacity.append({"table": cap[:50], "row": r, "col": c, "text": text[:40], "lines": n,
                                             "template_row_lines": allowed, "cell_width": int(w),
                                             "font_pt": h / 100})
                # group by (table, column): only report the worst per column
            worst = {}
            for f in capacity:
                key = (f["table"], f["col"])
                if key not in worst or f["lines"] > worst[key]["lines"]:
                    worst[key] = dict(f, count=0)
                worst[key]["count"] += 1
            for f in worst.values():
                warnings.append({"kind": "cell_wraps", "detail": "%s col %d: %d cell(s) wrap to %d lines (template row holds %d); worst row %d %r at %.1fpt in ~%d HWPUNIT"
                                 % (f["table"], f["col"], f["count"], f["lines"], f["template_row_lines"], f["row"], f["text"], f["font_pt"], f["cell_width"]),
                                 **{k: f[k] for k in ("table", "col", "row", "lines", "template_row_lines")}})
            capacity = list(worst.values())

    report = {"ok": not errors, "template": str(a.template), "roles": str(a.roles), "content": str(a.content),
              "block_types": dict(types), "body_section": names[body_idx], "top_level_paragraphs": len(tops),
              "coverage": coverage, "exemplars": resolved, "errors": errors, "warnings": warnings,
              "table_capacity_worst_per_column": capacity}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if a.json:
        a.json.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(("PASS" if not errors else "FAIL") + ": %d error(s), %d warning(s)" % (len(errors), len(warnings)), file=sys.stderr)
    sys.exit(0 if not errors else 1)


if __name__ == "__main__":
    main()
