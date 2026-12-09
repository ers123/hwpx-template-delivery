"""Look at template blocks while writing roles.json (read-only).

    dump-block.py INPUT.hwpx list [--section 0] [--from N --to M]   one line per top-level paragraph
    dump-block.py INPUT.hwpx xml N [--section 0] [--max 6000]       raw XML of top-level paragraph N
    dump-block.py INPUT.hwpx table N [--section 0] [--cells 60]     cell-by-cell summary of tables/pictures in N
    dump-block.py INPUT.hwpx style c48 p44 b67                      resolve charPr / paraPr / borderFill ids

Indexes are 0-based among the top-level hp:p of the section, the same numbering
inspect-hwpx.py and roles.json use.
"""
import argparse
import json
import re
import sys
from pathlib import Path
from zipfile import ZipFile

from lxml import etree as E

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]  # own folder + scripts/
from hwpx_parts import Header, kid, kids, ln, own_text, parse, section_names, tags, top_paragraphs


def table_summary(tbl, indent=0, limit=60):
    pad = " " * indent
    sz, pos = kid(tbl, "sz"), kid(tbl, "pos")
    print(pad + f"TBL rows={tbl.get('rowCnt')} cols={tbl.get('colCnt')} bf={tbl.get('borderFillIDRef')} "
                f"pageBreak={tbl.get('pageBreak')} repeatHeader={tbl.get('repeatHeader')} "
                f"sz={sz.get('width')}x{sz.get('height')} treatAsChar={pos.get('treatAsChar') if pos is not None else None}")
    cap = kid(tbl, "caption")
    if cap is not None:
        print(pad + f" CAPTION side={cap.get('side')} {''.join(cap.itertext()).strip()[:80]!r}")
    n = 0
    for tr in kids(tbl, "tr"):
        for tc in kids(tr, "tc"):
            n += 1
            if n > limit:
                print(pad + " ...")
                return
            ad, sp, cs, sl = kid(tc, "cellAddr"), kid(tc, "cellSpan"), kid(tc, "cellSz"), kid(tc, "subList")
            ps = kids(sl, "p") if sl is not None else []
            info = []
            for p in ps:
                runs = kids(p, "run")
                objs = [ln(c) for r in runs for c in r if ln(c) in ("tbl", "pic")]
                chars = ",".join(sorted({r.get("charPrIDRef") or "" for r in runs}))
                info.append(f"p{p.get('paraPrIDRef')}/s{p.get('styleIDRef')}/c{chars}:{own_text(p)[:25]!r}{objs or ''}")
            print(pad + f" tc({ad.get('rowAddr')},{ad.get('colAddr')}) span={sp.get('rowSpan')}x{sp.get('colSpan')} "
                        f"w={cs.get('width')} h={cs.get('height')} bf={tc.get('borderFillIDRef')} hdr={tc.get('header')} "
                        f"va={sl.get('vertAlign') if sl is not None else None} | " + " ; ".join(info))
            for p in ps:
                for r in kids(p, "run"):
                    for c in r:
                        if ln(c) == "tbl":
                            table_summary(c, indent + 4, limit)
                        elif ln(c) == "pic":
                            pic_summary(c, indent + 4)


def pic_summary(pic, indent=0):
    img = next(iter(tags(pic, "img")), None)
    sz, org = kid(pic, "sz"), kid(pic, "orgSz")
    print(" " * indent + f"PIC bin={img.get('binaryItemIDRef') if img is not None else None} "
          f"sz={sz.get('width')}x{sz.get('height')} "
          f"org={org.get('width') if org is not None else None}x{org.get('height') if org is not None else None} "
          f"textWrap={pic.get('textWrap')}")


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("input", type=Path)
    cli.add_argument("command", choices=["list", "xml", "table", "style"])
    cli.add_argument("args", nargs="*")
    cli.add_argument("--section", type=int, default=0)
    cli.add_argument("--from", dest="start", type=int, default=0)
    cli.add_argument("--to", dest="stop", type=int)
    cli.add_argument("--max", type=int, default=6000)
    cli.add_argument("--cells", type=int, default=60)
    a = cli.parse_args()
    with ZipFile(a.input) as z:
        if a.command == "style":
            head = Header(z)
            for token in a.args:
                kind = {"c": head.char, "p": head.para, "b": head.border}.get(token[:1])
                if kind is None:
                    cli.error(f"style ids look like c48, p44, b67 (got {token})")
                print(token, json.dumps(kind(token[1:]), ensure_ascii=False))
            return
        names = section_names(z)
        if not 0 <= a.section < len(names):
            cli.error(f"section {a.section} not in 0..{len(names) - 1}")
        tops = top_paragraphs(parse(z, names[a.section]))
    if a.command == "list":
        for i, p in list(enumerate(tops))[a.start:a.stop]:
            runs = kids(p, "run")
            flags = sorted({ln(c) for r in runs for c in r if ln(c) in ("tbl", "pic", "ctrl", "secPr", "chart", "ole")})
            chars = ",".join(dict.fromkeys(r.get("charPrIDRef") or "" for r in runs))
            print(i, f"p{p.get('paraPrIDRef')}", f"s{p.get('styleIDRef')}", f"c{chars}",
                  "PB" if p.get("pageBreak") == "1" else "-", ",".join(flags) or "-",
                  own_text(p)[:60].replace("\n", " "))
        return
    if not a.args:
        cli.error("paragraph index required")
    p = tops[int(a.args[0])]
    if a.command == "xml":
        print(re.sub(r' xmlns:\w+="[^"]+"', "", E.tostring(p, encoding="unicode"))[:a.max])
    else:
        for r in kids(p, "run"):
            for c in r:
                if ln(c) == "tbl":
                    table_summary(c, 0, a.cells)
                elif ln(c) == "pic":
                    pic_summary(c)


if __name__ == "__main__":
    main()
