"""Fill the page numbers of a static table of contents from a render of the document.

    update-toc.py IN.hwpx OUT.hwpx --pdf RENDER.pdf --first-page N
    update-toc.py IN.hwpx OUT.hwpx --hancom            (Windows + Hancom 2022: renders and reads the first page number itself)

A static TOC entry is one text "Title<tab> 12". For every entry the page that holds the matching heading line
(searched after the TOC's own pages) is looked up in the rendered PDF; the number written is the one PRINTED on that page (margin of the render), or
N + PDF page index when the document prints no page numbers. Only the digits
of the entry's page number change (byte-preserving; the layout cache of an edited paragraph is dropped).
Table-shaped lists of tables/figures (cells "표 3 | title | 12.") are filled the same way from the caption lines.
Entries whose heading is not found are left untouched and reported (exit code 1).
compose.py rebuilds the entry titles from the new headings first (page numbers are placeholders "0").
"""
import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile
import copy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hwpx_bytes as HB  # noqa: E402
from hwpx_parts import is_list_table, list_row_entries  # noqa: E402

SECTION = re.compile(r"^Contents/section\d+\.xml$")
norm = lambda s: re.sub(r"\s+", "", s)


def entries(data):
    """-> [(title, number_start, number_end, paragraph_node)] for TOC entries in one section's bytes.
    Two shapes: "Title<tab/> 12" in one text, or "Title<tab/> " followed by a text that holds only the number."""
    root = HB.scan(data)
    out = []
    for t in HB.find_all(root, b"t"):
        for i, c in enumerate(t.children):
            if c.local != b"tab":
                continue
            p = t.parent
            while p is not None and p.local != b"p":
                p = p.parent
            nxt = t.children[i + 1].start if i + 1 < len(t.children) else t.close_start
            tail = data[c.end:nxt]
            span = None
            if re.fullmatch(rb"\s*\d+\s*", tail):
                span = (c.end, nxt)
            elif not tail.strip():
                ts = [x for x in HB.find_all(p, b"t")]
                k = ts.index(t)
                if k + 1 < len(ts) and not ts[k + 1].children and re.fullmatch(rb"\s*\d+\s*", data[ts[k + 1].open_end:ts[k + 1].close_start]):
                    span = (ts[k + 1].open_end, ts[k + 1].close_start)
            if span is None:
                continue
            parts = []
            for x in HB.find_all(p, b"t"):                    # all text of the paragraph up to the tab = the entry's label
                if x is t:
                    parts.append(data[x.open_end:c.start])
                    break
                parts.append(data[x.open_end:x.close_start])
            title = re.sub(rb"<[^>]*>", b"", b"".join(parts)).decode("utf-8").replace("&amp;", "&").strip()
            out.append((title, span[0], span[1], p))
    return out


def list_entries(data):
    """Entries of table-shaped lists of tables/figures -> [(kind, title, number_start, number_end, paragraph_node)]."""
    root = HB.scan(data)
    out = []

    def text(node):
        return "".join(re.sub(rb"<[^>]*>", b"", data[x.open_end:x.close_start]).decode("utf-8") for x in HB.find_all(node, b"t"))

    for tbl in HB.find_all(root, b"tbl"):
        mine = []
        for tr in (c for c in tbl.children if c.local == b"tr"):
            cells = [c for c in tr.children if c.local == b"tc"]
            for i, kind, _ in list_row_entries([text(c) for c in cells]):
                digits = [x for x in HB.find_all(cells[i + 2], b"t") if re.search(rb"\d", data[x.open_end:x.close_start])]
                if not digits or digits[0].children:
                    continue
                t = digits[0]
                p = t.parent
                while p is not None and p.local != b"p":
                    p = p.parent
                title = text(cells[i + 1]).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&").strip()
                mine.append((kind, title, t.open_end, t.close_start, p))
        if mine and is_list_table(text(tbl), len(mine)):
            out.extend(mine)
    return out


def listing_pages(lines, titles):
    """Pages that are a list of tables/figures themselves: they show many of the listed titles as bare lines."""
    nt = [norm(t) for t in titles]
    if not nt:
        return set()
    hits = [sum(1 for t in nt if any(t == l or (len(t) > 12 and t[:12] in l) for l in ls)) for ls in lines]
    need = min(5, max(2, math.ceil(len(nt) / 3)))
    return {i for i, h in enumerate(hits) if h >= need}


def front_list_pages(lines, titles):
    """The leading run of listing pages. A later page that merely repeats several titles (the body) is not a list."""
    found = sorted(listing_pages(lines, titles))
    out = set()
    for i in found:
        if out and i > max(out) + 2:
            break
        out.add(i)
    return out


def page_of_captions(lines, captions, skip=()):
    """captions: [(kind, title)] in list order -> {(kind, title): PDF page index or None}. `lines`: squashed text lines per
    page; pages in `skip` (the lists themselves) and everything before them are ignored; each kind is searched forward, so
    repeated titles stay in order."""
    after = (max(skip) + 1) if skip else 0
    floor, result = {}, {}
    for kind, title in captions:
        key = norm(title)
        head = key[:24]
        for i in range(floor.get(kind, after), len(lines)):
            if any((key in l and len(l) <= len(key) + 14) or (len(key) > 24 and head in l and len(l) <= len(key) + 14) for l in lines[i]):
                result[(kind, title)] = i
                floor[kind] = i
                break
        else:
            result[(kind, title)] = None
    return result


def pdf_lines(pdf_path):
    import pymupdf
    out = []
    for page in pymupdf.open(pdf_path):
        out.append([norm("".join(sp["text"] for sp in l["spans"])) for b in page.get_text("dict")["blocks"] for l in b.get("lines", [])])
    return out


FOLIO = re.compile(r"[-–—‐−·|]*\s*(\d{1,4})\s*[-–—‐−·|]*")


def printed_numbers(pdf_path):
    """The page number printed in the top or bottom margin of every page: {page index: number}. Only numbers that run in
    step with a neighbouring page are trusted (a stray figure in a margin is ignored)."""
    import pymupdf
    raw = {}
    for i, page in enumerate(pymupdf.open(pdf_path)):
        h = page.rect.height
        for b in page.get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                y = (l["bbox"][1] + l["bbox"][3]) / 2
                m = FOLIO.fullmatch("".join(sp["text"] for sp in l["spans"]).strip())
                if m and (y > h * 0.88 or y < h * 0.09):
                    raw[i] = int(m.group(1))
    return {i: n for i, n in raw.items() if any(j in raw and raw[j] - n == j - i for j in (i - 2, i - 1, i + 1, i + 2))}


def number_of_page(index, printed, first_page):
    """Printed number of PDF page `index`. A page without one (hidden number) is counted from the next numbered page;
    a document that prints no numbers falls back to first_page + index."""
    if index in printed:
        return printed[index]
    later = [j for j in printed if j > index]
    earlier = [j for j in printed if j < index]
    for j in ([min(later)] if later else []) + ([max(earlier)] if earlier else []):
        n = printed[j] + index - j
        if n > 0:
            return n
    return first_page + index


def drop_running(lines):
    """Lines repeated on at least 40 % of the pages (and on 3 or more) are a page header/footer: removed from the pages
    that carry that header (2 or more of those lines). A page holding one of them alone (a divider "첨부. 설문지" whose
    name is also a header tab) keeps it."""
    from collections import Counter
    if len(lines) < 4:
        return lines
    count = Counter(l for ls in lines for l in set(ls))
    running = {l for l, n in count.items() if n >= 3 and n >= 0.4 * len(lines)}
    return [[l for l in ls if l not in running] if len(running & set(ls)) >= 2 else ls for ls in lines]


def page_of_titles(pdf_path, titles, skip=()):
    """-> ({title: PDF page index or None}, TOC page indexes). A title the contents list holds more than once (the same
    section name in a summary chapter and in the analysis chapter) maps to a list: one page per entry, in list order.
    Running text (a page header or footer that repeats the chapter names on most pages) is not a heading and is ignored."""
    lines = drop_running(pdf_lines(pdf_path))
    num = re.compile(r"^(제\d+[장절]\.?|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ]+\.?|\d+[.)]|[가-하][.)])")
    strip_num = lambda s: num.sub("", s) or s
    full = [norm(t) for t in titles]
    bare = [strip_num(t) for t in full]
    # a TOC page has lines "title ...... 12" (title followed by leaders and a number); a body page only has the bare heading
    leader = lambda t, l: t in l and re.search(re.escape(t) + r".{2,}\d+$", l) is not None
    hits = [sum(1 for t in bare if any(leader(t, l) for l in ls)) for ls in lines]
    need = min(len(bare), max(2, math.ceil(len(bare) / 2)))
    toc_pages = {i for i, h in enumerate(hits) if h >= need}
    front = toc_pages | set(skip)
    dividers = {i for i, ls in enumerate(lines) if len(ls) <= 20 and any(re.fullmatch(r"제\d{1,2}[장편부]", l) for l in ls)}
    skip = set(skip) | dividers                            # a chapter divider page repeats the titles of its sections
    after = (max(front) + 1) if front else 0
    order = [i for i in list(range(after, len(lines))) + list(range(0, after)) if i not in set(skip)]
    result, floor, seen = {}, 0, {}
    for title, f, b in zip(titles, full, bare):
        found = None
        taken = seen.get(title, -1)                           # the same name again: a later heading than the last one
        for key in (f, b):                                    # the heading with its number first, then without it
            for strict_floor in (True, False):                # headings come in document order
                for i in order:
                    if strict_floor and i < floor or (taken >= 0 and i <= taken and i >= after):
                        continue
                    # on a TOC page only a bare heading line counts (the TOC's own "title ..... n" lines do not)
                    if any(key == l or (i not in toc_pages and key in l and len(l) <= len(key) + 10) for l in lines[i]):
                        found = i
                        break
                if found is not None:
                    break
            if found is not None:
                break
        if found is not None and found >= after:
            floor = found
            seen[title] = found
        if titles.count(title) > 1:
            result.setdefault(title, []).append(found)
        else:
            result[title] = found
    return result, sorted(toc_pages)


def apply(src, out, pages, cap_pages=None):
    report = []
    with ZipFile(src) as zin, ZipFile(out, "w") as zout:
        for info in zin.infolist():
            payload = zin.read(info.filename)
            if SECTION.match(info.filename):
                data = payload
                repl, dropped = [], set()
                queue = {t: list(v) for t, v in pages.items() if isinstance(v, list)}
                found = [(t, s, e, p, queue[t].pop(0) if t in queue and queue[t] else (None if t in queue else pages.get(t)))
                         for t, s, e, p in entries(data)]
                found += [(t, s, e, p, (cap_pages or {}).get((k, t))) for k, t, s, e, p in list_entries(data)]
                for title, s, e, p, new in found:
                    old = data[s:e].decode()
                    report.append({"title": title, "old": old.strip(), "new": new})
                    if new is None:
                        continue
                    text = re.sub(r"\d+", str(new), old, count=1)
                    if text != old:
                        repl.append((s, e, text.encode()))
                        if len(old.strip()) != len(str(new)) and p is not None:
                            for c in p.children:
                                if c.local == b"linesegarray" and c.start not in dropped:
                                    dropped.add(c.start)
                                    repl.append((c.start, c.end, b""))
                payload = HB.splice(data, repl) if repl else data
            zi = copy.copy(info)
            zout.writestr(zi, payload, compress_type=ZIP_STORED if info.filename == "mimetype" else info.compress_type)
    return report


def hancom(script_dir, hwpx):
    tmp = Path(tempfile.mkdtemp())
    pdf, log, info = tmp / "r.pdf", tmp / "r.json", tmp / "i.json"
    for args in (["render", str(hwpx), str(pdf), str(log)], ["info", str(hwpx), str(info)]):
        subprocess.run([sys.executable, "-X", "utf8", str(script_dir / "hancom_finalize.py")] + args, check=True)
    page_info = next(r for r in json.loads(info.read_text(encoding="utf-8")) if r["step"] == "page_info")
    return pdf, int(page_info["first_page"])


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):                    # Korean text must not crash a cp949 console
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--pdf", type=Path)
    ap.add_argument("--first-page", type=int, default=1)
    ap.add_argument("--hancom", action="store_true")
    a = ap.parse_args()
    if a.hancom:
        a.pdf, a.first_page = hancom(Path(__file__).resolve().parent, a.src)
    if not a.pdf:
        sys.exit("give --pdf (and --first-page) or --hancom")
    with ZipFile(a.src) as z:
        titles = [t for n in z.namelist() if SECTION.match(n) for t, *_ in entries(z.read(n))]
        captions = [(k, t) for n in z.namelist() if SECTION.match(n) for k, t, *_ in list_entries(z.read(n))]
    lines = pdf_lines(a.pdf)
    skip = front_list_pages(lines, [t for _, t in captions])
    found, toc_pages = page_of_titles(a.pdf, titles, skip) if titles else ({}, [])
    cap_found = page_of_captions(lines, captions, skip | set(toc_pages)) if captions else {}
    printed = printed_numbers(a.pdf)
    to_number = lambda i: None if i is None else number_of_page(i, printed, a.first_page)
    pages = {t: [to_number(x) for x in i] if isinstance(i, list) else to_number(i) for t, i in found.items()}
    cap_pages = {k: None if i is None else number_of_page(i, printed, a.first_page) for k, i in cap_found.items()}
    rep = apply(a.src, a.out, pages, cap_pages)
    print(json.dumps({"toc_pdf_pages": [p + 1 for p in toc_pages], "entries": rep}, ensure_ascii=False, indent=1))
    if any(r["new"] is None for r in rep):
        print("FAILED: heading not found for " + "; ".join(r["title"] for r in rep if r["new"] is None), file=sys.stderr)
        sys.exit(1)
