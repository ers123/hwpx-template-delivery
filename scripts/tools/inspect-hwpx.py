"""Template inventory of an HWPX package as JSON (read-only).

    inspect-hwpx.py INPUT.hwpx [--out inventory.json] [--full]

Default output is a compact summary sized for reading: page setup, master pages,
headers/footers/page numbers, role candidates (top-level paragraphs grouped by
paraPr/style/charPr with the properties resolved from header.xml), tables, pictures,
chart storage and broken references. --full adds every paragraph and table cell
(large: megabytes on a real report).

Paragraph indexes are 0-based positions among the top-level hp:p of a section.
Exit 0: no broken references. Exit 1: broken references found (JSON still written).
Exit 2: unreadable package.
"""
import argparse
import hashlib
import json
import sys
from collections import Counter, OrderedDict
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from lxml import etree as E

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]  # own folder + scripts/
from hwpx_parts import Header, kid, kids, ln, manifest, own_text, parse, section_names, tags, top_paragraphs, txt

NONE_IDS = ("", "4294967295")
REFS = {"paraPrIDRef": "paraPr", "charPrIDRef": "charPr", "styleIDRef": "style",
        "borderFillIDRef": "borderFill", "nextStyleIDRef": "style", "tabPrIDRef": "tabPr"}


def clip(s, n=60):
    s = " ".join(s.split())
    return s if len(s) <= n else s[:n] + "…"


def table_info(tbl):
    sz, pos, cap = kid(tbl, "sz"), kid(tbl, "pos"), kid(tbl, "caption")
    cells = [tc for tr in kids(tbl, "tr") for tc in kids(tr, "tc")]
    spans = [kid(tc, "cellSpan") for tc in cells]
    info = {"rows": int(tbl.get("rowCnt", 0)), "cols": int(tbl.get("colCnt", 0)),
            "width": sz.get("width") if sz is not None else None,
            "height": sz.get("height") if sz is not None else None,
            "borderFill": tbl.get("borderFillIDRef"), "repeatHeader": tbl.get("repeatHeader"),
            "pageBreak": tbl.get("pageBreak"),
            "treatAsChar": pos.get("treatAsChar") if pos is not None else None,
            "merged_cells": sum(1 for s in spans if s is not None and
                                (s.get("rowSpan") != "1" or s.get("colSpan") != "1")),
            "header_cells": sum(tc.get("header") == "1" for tc in cells),
            "cell_borderFills": dict(Counter(tc.get("borderFillIDRef") for tc in cells).most_common(8)),
            "pictures": len(tags(tbl, "pic")), "nested_tables": len(tags(tbl, "tbl")),
            "first_cell": clip(txt(cells[0]), 40) if cells else ""}
    if cap is not None:
        info["caption"] = {"side": cap.get("side"), "text": clip(txt(cap))}
    return info


def pic_info(pic, items):
    img = next(iter(tags(pic, "img")), None)
    sz = kid(pic, "sz")
    ref = img.get("binaryItemIDRef") if img is not None else None
    return {"binaryItemIDRef": ref, "href": items.get(ref),
            "size": [sz.get("width"), sz.get("height")] if sz is not None else None}


def kind_of(p):
    runs = kids(p, "run")
    direct = [c for r in runs for c in r]
    for c in direct:
        if ln(c) == "tbl":
            return f"table {c.get('rowCnt')}x{c.get('colCnt')}"
    for name in ("pic", "chart", "ole", "equation", "container", "rect"):
        if any(ln(c) == name for c in direct):
            return name
    return "text" if own_text(p).strip() else "empty"


def inspect(path, full=False):
    with ZipFile(path) as z:
        bad = z.testzip()
        if bad:
            raise ValueError(f"Corrupt ZIP member: {bad}")
        names = z.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate ZIP members")
        items = manifest(z)
        sections = section_names(z)
        if not sections:
            raise ValueError("No sections found in package spine")
        head = Header(z)
        xml_parts = {n: parse(z, n) for n in names if n.endswith((".xml", ".hpf"))}

        warnings = [f"Manifest item {i} points to absent member {h}" for i, h in items.items() if h not in names]
        defined = {k: {n.get("id") for n in tags(head.root, k)} for k in set(REFS.values())}
        for name, tree in xml_parts.items():
            for node in tree.iter():
                for attr, table in REFS.items():
                    v = node.get(attr)
                    if v is not None and v not in NONE_IDS and v not in defined[table]:
                        warnings.append(f"{name}: {attr}={v} is not defined in header.xml ({ln(node)})")
                v = node.get("binaryItemIDRef")
                if v is not None and v not in NONE_IDS and v not in items:
                    warnings.append(f"{name}: binaryItemIDRef={v} is not in the manifest")

        used_char = set()
        result = OrderedDict(
            file=str(path), sha256=hashlib.sha256(Path(path).read_bytes()).hexdigest(),
            parts=sorted(n for n in names if not n.startswith("BinData/")),
            section_count=len(sections), warnings=sorted(set(warnings)),
            master_pages=[{"part": n, "type": t.get("type"), "text": clip(txt(t), 120),
                           "pictures": len(tags(t, "pic"))}
                          for n, t in xml_parts.items() if n.startswith("Contents/masterpage")],
            sections=[])
        for name in sections:
            tree = xml_parts[name]
            tops = top_paragraphs(tree)
            where = {p: i for i, p in enumerate(tops)}

            def top_index(node):
                while node is not None and node not in where:
                    node = node.getparent()
                return where.get(node) if node is not None else None

            page = {}
            for n in tree.iter():
                if ln(n) in ("pagePr", "margin", "startNum", "visibility") and ln(n.getparent()) in ("secPr", "pagePr"):
                    page.setdefault(ln(n), dict(n.attrib))
                elif ln(n) == "colPr":
                    page.setdefault("colPr", dict(n.attrib))
            hf = [{"type": ln(n), "paragraph": top_index(n), "applyPageType": n.get("applyPageType"),
                   "text": clip(txt(n), 100), "tables": len(tags(n, "tbl")), "pictures": len(tags(n, "pic")),
                   "page_number": bool([x for x in tags(n, "autoNum") if x.get("numType") == "PAGE"]
                                       or tags(n, "pageNum"))}
                  for n in tree.iter() if ln(n) in ("header", "footer")]
            hiding = sorted({top_index(n) for n in tags(tree, "pageHiding")})

            groups = OrderedDict()
            for i, p in enumerate(tops):
                chars = tuple(dict.fromkeys(r.get("charPrIDRef") for r in kids(p, "run")))
                used_char.update(c for c in chars if c)
                key = (p.get("paraPrIDRef"), p.get("styleIDRef"), chars, kind_of(p))
                g = groups.setdefault(key, {"count": 0, "paragraphs": [], "pageBreak": 0, "examples": []})
                g["count"] += 1
                g["pageBreak"] += p.get("pageBreak") == "1"
                if len(g["paragraphs"]) < 12:
                    g["paragraphs"].append(i)
                text = own_text(p).strip() or txt(p).strip()
                if text and len(g["examples"]) < 3:
                    g["examples"].append(clip(text))
            roles = [{"paraPrIDRef": pp, "styleIDRef": st, "charPrIDRef": list(chars), "kind": kind,
                      "style": head.style_name(st), **g,
                      "para": head.para(pp), "char": [head.char(c) for c in chars[:3]]}
                     for (pp, st, chars, kind), g in groups.items()]

            tables, pictures = [], []
            for i, p in enumerate(tops):
                for r in kids(p, "run"):
                    for c in r:
                        if ln(c) == "tbl":
                            tables.append({"paragraph": i, **table_info(c)})
                for pic in tags(p, "pic"):
                    pictures.append({"paragraph": i, "in_table": any(ln(a) == "tbl" for a in pic.iterancestors()),
                                     **pic_info(pic, items)})
            counts = Counter(ln(n) for n in tree.iter())
            native = {k: counts[k] for k in ("chart", "ole") if counts.get(k)}
            sec = OrderedDict(
                part=name, top_level_paragraphs=len(tops), all_paragraphs=counts.get("p", 0),
                page=page, headers_footers=hf, page_hiding_paragraphs=hiding,
                objects={k: counts[k] for k in ("tbl", "pic", "chart", "ole", "equation", "footNote", "endNote",
                                                "header", "footer", "autoNum", "pageNum", "fieldBegin",
                                                "caption", "pageHiding", "secPr") if counts.get(k)},
                charts={"native_objects": native, "chart_parts": [n for n in names if n.startswith("Chart/")],
                        "note": "native chart objects present: keep Chart/ parts and verify in Hangul" if native
                                else "no native chart objects: charts, if any, are pictures"},
                role_candidates=roles, tables=tables, pictures=pictures)
            if full:
                sec["paragraphs"] = [{"index": i, "attributes": dict(p.attrib), "text": txt(p),
                                      "run_styles": [r.get("charPrIDRef") for r in kids(p, "run")]}
                                     for i, p in enumerate(tops)]
                sec["cells"] = [{"paragraph": top_index(t), "table_attributes": dict(t.attrib),
                                 "cells": [{"attributes": dict(c.attrib), "text": txt(c),
                                            "layout": {ln(n): dict(n.attrib) for n in c
                                                       if ln(n) in ("cellAddr", "cellSpan", "cellSz", "cellMargin")}}
                                           for c in tags(t, "tc")]} for t in tags(tree, "tbl")]
            result["sections"].append(sec)
        faces = [(head.char(c) or {}) for c in used_char]
        result["fonts_used"] = sorted({f for d in faces for f in (d.get("hangul"), d.get("latin")) if f})
        result["styles"] = [{"id": s.get("id"), "name": s.get("name"), "paraPrIDRef": s.get("paraPrIDRef"),
                             "charPrIDRef": s.get("charPrIDRef")} for s in tags(head.root, "style")]
        result["assets"] = {n: z.getinfo(n).file_size for n in names if n.startswith(("BinData/", "Chart/"))}
        return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("input", type=Path)
    cli.add_argument("--out", type=Path, help="write JSON here instead of stdout")
    cli.add_argument("--full", action="store_true", help="include every paragraph and cell (large)")
    args = cli.parse_args()
    try:
        data = inspect(args.input, args.full)
    except (ValueError, KeyError, OSError, BadZipFile, E.XMLSyntaxError) as error:
        cli.exit(2, f"Cannot inspect HWPX: {error}\n")
    text = json.dumps(data, ensure_ascii=False, indent=1)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")
        print(f"{args.out}: {len(text)} chars, {len(data['warnings'])} warnings")
    else:
        print(text)
    sys.exit(1 if data["warnings"] else 0)
