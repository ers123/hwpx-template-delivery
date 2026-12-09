r"""Check a rendered PDF of the output against content.json and, optionally, the source PDF.

    check-render.py CONTENT.json RENDER.pdf [--source SOURCE.pdf] [--layout source|template]
                    [--strip TEXT ...] [--sub 'REGEX=>REPL' ...] [--skip-types toc_item ...]
                    [--json report.json]

Content: every block string of content.json is searched in the render text in document
order (whitespace ignored). Reports missing and out-of-order strings.
Page structure: content.json carries page_break_hint markers (source pages). In --layout source
(default) every source page must map to exactly one rendered page with a constant offset,
so page count and page breaks follow the source. --layout template only reports the mapping.
--source adds a numeric-token and Hangul-character diff between source and render.
--strip removes running header/footer text once per page; --sub rewrites expected strings
when the template restyles them (e.g. '^<표(\d+)>=>[표\1]').
Exit 0: pass. Exit 1: content missing/out of order, or page structure differs in source layout.
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import fitz

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]  # own folder + scripts/
from content_blocks import NUMBER, load, render_strings, squeeze, with_source_pages


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("content", type=Path)
    cli.add_argument("render", type=Path)
    cli.add_argument("--source", type=Path)
    cli.add_argument("--layout", choices=["source", "template"], default="source")
    cli.add_argument("--strip", nargs="*", default=[])
    cli.add_argument("--sub", nargs="*", default=[])
    cli.add_argument("--skip-types", nargs="*", default=[])
    cli.add_argument("--window", type=int, default=400,
                     help="how far ahead (characters) a string may be found before it counts as out of order")
    cli.add_argument("--json", type=Path)
    a = cli.parse_args()
    try:
        blocks = load(a.content)
        pdf = fitz.open(a.render)
        subs = [(re.compile(s.split("=>", 1)[0]), s.split("=>", 1)[1]) for s in a.sub]
    except Exception as error:
        cli.exit(2, f"Input error: {error}\n")

    pages = []
    for page in pdf:
        t = squeeze(page.get_text())
        for s in a.strip:
            t = t.replace(squeeze(s), "", 1)
        pages.append(t)
    full, starts, acc = "".join(pages), [], 0
    for t in pages:
        starts.append(acc)
        acc += len(t)

    def page_of(i):
        return max(k for k, s in enumerate(starts) if i >= s) + 1

    pos, found, expected, problems = 0, Counter(), Counter(), []
    placed = defaultdict(set)  # source page -> rendered pages of its blocks
    for src_page, block in with_source_pages(blocks):
        if block["type"] in a.skip_types:
            continue
        first = None
        for kind, text in render_strings(block):
            s = squeeze(text)
            for rx, repl in subs:
                s = rx.sub(repl, s)
            if not s:
                continue
            expected[kind] += 1
            j = full.find(s, pos)
            if j < 0 or j - pos > a.window:
                k = full.find(s)
                problems.append({"kind": kind, "text": text[:60], "source_page": src_page,
                                 "problem": "out of order" if k >= 0 else "MISSING",
                                 "render_page": page_of(k) if k >= 0 else None})
                if 0 <= j:
                    first = j if first is None else first
                continue
            found[kind] += 1
            first = j if first is None else first
            pos = j + len(s)
        if src_page is not None and first is not None:
            placed[src_page].add(page_of(first))

    mapping = {str(k): sorted(v) for k, v in sorted(placed.items())}
    offsets = {min(v) - k for k, v in placed.items()}
    split = [k for k, v in placed.items() if len(v) > 1]
    structure_ok = bool(placed) and len(offsets) == 1 and not split
    report = {"render_pages": len(pdf), "source_pages_in_content": len(placed),
              "expected": dict(expected), "found": dict(found), "problems": problems,
              "page_structure": {"layout": a.layout, "matches_source": structure_ok if placed else None,
                                 "source_page_to_render_pages": mapping,
                                 "source_pages_split_across_render_pages": split,
                                 "page_offsets": sorted(offsets)}}
    if a.source:
        with fitz.open(a.source) as src:
            st = [p.get_text() for p in src]
        ot = [p.get_text() for p in pdf]
        num = lambda ts: Counter(n for t in ts for n in NUMBER.findall(t))
        han = lambda ts: Counter(c for t in ts for c in t if "가" <= c <= "힣")
        s_num, o_num, s_han, o_han = num(st), num(ot), han(st), han(ot)
        report["source_diff"] = {
            "source_pages": len(st), "render_pages": len(ot),
            "numbers_only_in_source": dict(s_num - o_num), "numbers_only_in_render": dict(o_num - s_num),
            "hangul_chars": {"source": sum(s_han.values()), "render": sum(o_han.values()),
                             "only_in_source": sum((s_han - o_han).values()),
                             "only_in_render": sum((o_han - s_han).values())},
            "note": "differences should be explainable: page numbers, running headers/footers, "
                    "numbering markers the template restyles, deliberately omitted blocks"}
    ok = not problems and (a.layout == "template" or structure_ok or not placed)
    report["ok"] = ok
    out = json.dumps(report, ensure_ascii=False, indent=2)
    if a.json:
        a.json.write_text(out + "\n", encoding="utf-8")
    print(out)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
