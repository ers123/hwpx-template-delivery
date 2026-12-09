"""Check that content.json transcribes the source completely, in order, and adds nothing.

    check-content.py SOURCE CONTENT.json [--page-number-regex REGEX] [--ignore-line REGEX ...]
                     [--skip-order-check] [--json report.json]

SOURCE is a PDF (text and line positions read with PyMuPDF) or a UTF-8 text/Markdown file (for DOCX or XLSX
sources, export the text first; there is no position, so the order check is skipped). Checks, in report order:

  schema         content.json validates against references/content.schema.json, tables are rectangular, merges
                 stay inside the grid and do not overlap, cells hidden by a merge are empty.
  numbers        the multiset of numbers in SOURCE equals the multiset in content.json (both directions).
  verbatim       every heading / bullet / paragraph / note / chapter_title / toc_item / caption / table-cell
                 string occurs in SOURCE (whitespace ignored). `unit` is exempt (it is often derived).
  coverage       reverse direction: every non-trivial SOURCE text line (one with at least one letter) is found
                 inside a block's strings; lines that are in no block are listed as `unmapped`. Page numbers
                 (--page-number-regex) and --ignore-line matches are exempt, as is text inside the source_bbox
                 of a chart block (chart labels).
  order          reading order: walking the SOURCE lines top to bottom, the block each line belongs to must not
                 move backwards (per page). Not meaningful for multi-column pages or text beside a table:
                 use --skip-order-check there and say so in the report to the user.
  pages          page_break_hint count equals the number of SOURCE pages; a line sits in a block of its own page.
  charts         a chart with duplicates_table: categories keep the table's row (or column) order, every series
                 value occurs in that category's row group, series order matches the table's (warning only);
                 series lengths equal the category count; every chart has at least one series.

Exit codes: 0 all checks pass (warnings may remain, they are listed under "warnings");
            1 at least one check failed (stop: fix content.json, never the numbers);
            2 input error (unreadable SOURCE or content.json, bad arguments).
"""
import argparse
import difflib
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]  # own folder + scripts/
from content_blocks import (NUMBER, caption_prefix, caption_title, load, source_strings, squeeze,
                            table_row_groups, table_structure_errors, validate_schema)

TOTAL_LABELS = {"합계", "계", "전체", "총계", "소계", "total", "sum", "all"}
FREE_KINDS = ("unit", "toc_page")          # strings not expected verbatim in SOURCE


def read_source(path, page_number_regex):
    """-> pages: [{'text': str, 'lines': [(y0, x0, x1, y1, text)]}]. PDF lines come from PyMuPDF line boxes."""
    pages = []
    if path.suffix.lower() == ".pdf":
        import fitz
        with fitz.open(path) as pdf:
            for page in pdf:
                lines = []
                for b in page.get_text("dict")["blocks"]:
                    for ln in b.get("lines", []) if b["type"] == 0 else []:
                        text = "".join(s["text"] for s in ln["spans"]).strip()
                        if text:
                            x0, y0, x1, y1 = ln["bbox"]
                            lines.append((y0, x0, x1, y1, unicodedata.normalize("NFC", text)))
                lines.sort(key=lambda v: (round(v[0] / 2), v[1]))
                pages.append({"text": page.get_text(), "lines": lines})
    else:
        text = path.read_text(encoding="utf-8")
        pages.append({"text": text, "lines": [(i, 0, 0, i, ln.strip()) for i, ln in enumerate(text.splitlines()) if ln.strip()]})
    if page_number_regex:
        for p in pages:
            p["text"] = re.sub(page_number_regex, "", p["text"])
    return pages


def block_strings(b):
    """Strings a block can legitimately account for a SOURCE line with (squeezed)."""
    out = [s for _, s in source_strings(b) if s]
    t = b["type"]
    if t == "chapter_title":
        out += [b.get("number") or "", b.get("title") or ""]
    if t == "table":
        out += [b.get("note") or "", b.get("unit") or ""]
    if t == "chart":
        out += list(b.get("categories", [])) + [s.get("name", "") for s in b.get("series", [])] + [b.get("note") or ""]
    return [squeeze(s) for s in out if squeeze(s)]


NUMBER_MARKER = re.compile(r"^(?:\d{1,2}[.)]|\(\d{1,2}\)|[①-⑮]|[가-하]\.|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫ]+\.?)")


def core(line):
    """Squeezed line without leading bullet symbols; a leading list number is stripped too (bullet.marker may hold it
    and the template may renumber), so the result is only used as a fallback after the full line failed."""
    return re.sub(r"^[^\w]+", "", squeeze(line))


def page_of_blocks(blocks):
    """Source page of each block from page_break_hint markers (None before the first marker)."""
    page, out = None, []
    for b in blocks:
        if b["type"] == "page_break_hint":
            page = b.get("page", (page or 0) + 1)
        out.append(page)
    return out


def coverage_and_order(pages, blocks, ignore, page_number_regex, check_order):
    owner = page_of_blocks(blocks)
    hay = [block_strings(b) if b["type"] != "page_break_hint" else [] for b in blocks]
    has_hints = any(p is not None for p in owner)
    chart_boxes = [(b.get("page") or b.get("source_page") or owner[i], b["source_bbox"])
                   for i, b in enumerate(blocks) if b["type"] == "chart" and b.get("source_bbox")]
    unmapped, misplaced, violations, mapped, nontrivial = [], [], [], 0, 0
    page_re = re.compile(page_number_regex) if page_number_regex else None
    for pno, page in enumerate(pages, 1):
        last = -1
        for y0, x0, x1, y1, text in page["lines"]:
            if page_re and not re.sub(page_re, "", text).strip():
                continue
            if any(re.search(rx, text) for rx in ignore):
                continue
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            if any(p == pno and r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for p, r in chart_boxes):
                continue
            c = core(text)
            if not any(ch.isalpha() for ch in c):
                continue
            nontrivial += 1
            cand = [i for i, h in enumerate(hay) if any(c in s for s in h)]
            if not cand and NUMBER_MARKER.match(c):
                c = NUMBER_MARKER.sub("", c, count=1)
                cand = [i for i, h in enumerate(hay) if any(c in s for s in h)] if c else []
            here = [i for i in cand if owner[i] in (pno, None) or not has_hints]
            if not cand:
                unmapped.append({"page": pno, "y": round(y0, 1), "text": text[:80]})
                continue
            mapped += 1
            if not here:
                misplaced.append({"page": pno, "text": text[:60], "found_in_block": cand[0], "block_page": owner[cand[0]]})
                continue
            ahead = [i for i in here if i >= last]
            pick = ahead[0] if ahead else here[0]
            unique = len(here) == 1 or len(c) >= 8
            if check_order and not ahead and unique and last >= 0:
                violations.append({"page": pno, "text": text[:60], "block": pick, "after_block": last,
                                   "block_type": blocks[pick]["type"]})
            else:
                last = pick
    return {"source_lines_nontrivial": nontrivial, "mapped": mapped, "unmapped": unmapped,
            "found_only_on_another_page": misplaced}, violations


# ------------------------------------------------------------------------------------------ charts

def numbers_of(text):
    return [float(n) for n in NUMBER.findall((text or "").replace("..", "."))]


def match_label(label, candidates):
    """Index of the candidate label best matching LABEL (squeezed equality, then containment, then similarity)."""
    s = squeeze(label)
    for i, c in enumerate(candidates):
        if squeeze(c) == s:
            return i
    for i, c in enumerate(candidates):
        if s and squeeze(c) and (s in squeeze(c) or squeeze(c) in s):
            return i
    best = max(range(len(candidates)), key=lambda i: difflib.SequenceMatcher(None, s, squeeze(candidates[i])).ratio(), default=None)
    if best is not None and difflib.SequenceMatcher(None, s, squeeze(candidates[best])).ratio() >= 0.6:
        return best
    return None


def in_order(values, bucket):
    """True when VALUES appear in BUCKET in that order (not necessarily adjacent)."""
    it = iter(bucket)
    return all(any(abs(abs(v) - x) < 1e-9 for x in it) for v in values)


def chart_checks(blocks):
    errors, warnings = [], []
    tables = [b for b in blocks if b["type"] == "table"]
    for k, b in enumerate(c for c in blocks if c["type"] == "chart"):
        name = (b.get("caption") or f"chart #{k + 1}")[:40]
        cats, series = b.get("categories", []), b.get("series", [])
        if not series:
            errors.append(f"{name}: chart has no series (read the values off the image or the table)")
        for s in series:
            if len(s.get("values", [])) != len(cats):
                errors.append(f"{name}: series '{s.get('name')}' has {len(s.get('values', []))} values for {len(cats)} categories")
        if b.get("orientation") and b.get("chart_type") in ("bar", "horizontal_bar"):
            if (b["orientation"] == "horizontal") != (b["chart_type"] == "horizontal_bar"):
                errors.append(f"{name}: orientation '{b['orientation']}' contradicts chart_type '{b['chart_type']}'")
        ref = b.get("duplicates_table")
        table = next((t for t in tables if ref and (squeeze(t.get("caption")).startswith(squeeze(ref))
                                                    or (caption_prefix(t.get("caption")) or ("",))[0] == ref)), None)
        if ref and table is None:
            errors.append(f"{name}: duplicates_table {ref} matches no table caption")
            continue
        if table is None:
            twin = next((t for t in tables if caption_title(t.get("caption")) and caption_title(t.get("caption")) == caption_title(b.get("caption"))), None)
            if twin and series:
                warnings.append(f"{name}: a table with the same title exists; set duplicates_table to check the values against it")
            continue
        rows, hdr = table["rows"], table.get("header_rows", 1)
        groups = table_row_groups(table)
        row_labels = [g[0] for g in groups]
        hits_rows = [match_label(c, row_labels) for c in cats]
        hits_cols = [match_label(c, rows[0][1:]) for c in cats]
        by_rows = sum(h is not None for h in hits_rows) >= sum(h is not None for h in hits_cols)
        hits, axis = (hits_rows, "row") if by_rows else (hits_cols, "column")
        for c, h in zip(cats, hits):
            if h is None:
                warnings.append(f"{name}: category '{c[:25]}' is not a {axis} label of {ref} (shortened or re-worded label?)")
        found = [h for h in hits if h is not None]
        if found != sorted(set(found)):
            errors.append(f"{name}: category order differs from the order of {axis}s in {ref}")
        body_groups = [g for g in row_labels if squeeze(g).lower() not in TOTAL_LABELS]
        if by_rows and len(cats) < len(body_groups):
            warnings.append(f"{name}: {len(body_groups)} body rows in {ref} but {len(cats)} categories")
        order_bad = []
        for ci, h in enumerate(hits):
            if h is None:
                continue
            if by_rows:
                bucket = [n for r in groups[h][1] for cell in rows[r][1:] for n in numbers_of(cell)]
            else:
                bucket = [n for r in rows[hdr:] for n in numbers_of(r[h + 1])]
            vals = [s["values"][ci] for s in series if ci < len(s.get("values", [])) and s["values"][ci] is not None]
            missing = [v for v in vals if not any(abs(abs(v) - x) < 1e-9 for x in bucket)]
            if missing:
                errors.append(f"{name}: category '{cats[ci][:20]}' values {missing} not in {ref}")
            elif not in_order(vals, bucket):
                order_bad.append(cats[ci][:15])
        if order_bad:
            warnings.append(f"{name}: series order differs from the order the values appear in {ref} (e.g. {order_bad[:3]}); fine if the legend order differs on purpose")
    return errors, warnings


# ------------------------------------------------------------------------------------------ main

def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("source", type=Path)
    cli.add_argument("content", type=Path)
    cli.add_argument("--page-number-regex", default=r"-\s*\d+\s*-",
                     help="printed page numbers to drop from SOURCE before counting ('' to keep)")
    cli.add_argument("--ignore-line", action="append", default=[], metavar="REGEX",
                     help="SOURCE lines matching this regex are exempt from reverse coverage (running headers, legends)")
    cli.add_argument("--skip-order-check", action="store_true", help="multi-column pages or text beside tables")
    cli.add_argument("--json", type=Path)
    a = cli.parse_args()
    try:
        blocks = load(a.content)
        pages = read_source(a.source, a.page_number_regex)
    except Exception as error:
        cli.exit(2, f"Input error: {error}\n")
    text = "\n".join(p["text"] for p in pages)

    schema_errors = validate_schema(blocks)
    structure = [f"{(b.get('caption') or 'table')[:30]}: {e}" for b in blocks
                 if b.get("type") == "table" and not schema_errors for e in table_structure_errors(b)]
    if schema_errors:                       # the later checks assume a valid structure
        report = {"ok": False, "schema_errors": schema_errors[:50]}
        out = json.dumps(report, ensure_ascii=False, indent=2)
        print(out)
        if a.json:
            a.json.write_text(out + "\n", encoding="utf-8")
        print(f"FAIL: {len(schema_errors)} schema errors", file=sys.stderr)
        sys.exit(1)

    strings = [(k, s) for b in blocks for k, s in source_strings(b) if s]
    src, js = Counter(NUMBER.findall(text)), Counter(NUMBER.findall(" ".join(s for _, s in strings)))
    missing, extra = src - js, js - src
    flat = squeeze(text)
    not_verbatim = [f"{k}: {s[:50]}" for k, s in strings if k not in FREE_KINDS and squeeze(s) not in flat]

    is_pdf = a.source.suffix.lower() == ".pdf"
    coverage, violations = coverage_and_order(pages, blocks, a.ignore_line, a.page_number_regex,
                                              check_order=is_pdf and not a.skip_order_check)
    hints = [b for b in blocks if b["type"] == "page_break_hint"]
    page_issues = []
    if hints and is_pdf and len(hints) != len(pages):
        page_issues.append(f"{len(hints)} page_break_hint markers for {len(pages)} source pages")
    if hints and [b.get("page") for b in hints] != list(range(1, len(hints) + 1)):
        page_issues.append("page_break_hint pages are not 1, 2, 3, ... in order")
    first_hint = next((i for i, b in enumerate(blocks) if b["type"] == "page_break_hint"), None)
    if first_hint:
        page_issues.append("blocks appear before the first page_break_hint")
    chart_errors, chart_warnings = chart_checks(blocks)

    total = sum(src.values())
    report = {
        "source_pages": len(pages), "blocks": dict(Counter(b["type"] for b in blocks)),
        "schema_errors": [], "structure_errors": structure,
        "numeric_tokens": {"source": total, "content": sum(js.values()),
                           "in_source_not_content": dict(missing), "in_content_not_source": dict(extra),
                           "coverage_pct": round(100 * (1 - sum(missing.values()) / total), 2) if total else 100.0},
        "strings_not_verbatim_in_source": not_verbatim,
        "reverse_coverage": coverage,
        "order": {"checked": is_pdf and not a.skip_order_check, "violations": violations[:30], "violation_count": len(violations)},
        "page_issues": page_issues,
        "chart_vs_table": chart_errors,
        "warnings": chart_warnings + (
            [f"{len(coverage['found_only_on_another_page'])} source lines are in a block on a different source page (see reverse_coverage)"]
            if coverage["found_only_on_another_page"] else []),
    }
    report["ok"] = not (structure or missing or extra or not_verbatim or coverage["unmapped"]
                        or violations or page_issues or chart_errors)
    out = json.dumps(report, ensure_ascii=False, indent=2)
    if a.json:
        a.json.write_text(out + "\n", encoding="utf-8")
    print(out)
    print(("PASS" if report["ok"] else "FAIL") +
          f": numbers {total - sum(missing.values())}/{total} (+{sum(extra.values())} extra), "
          f"unmapped lines {len(coverage['unmapped'])}/{coverage['source_lines_nontrivial']}, order violations {len(violations)}, "
          f"chart errors {len(chart_errors)}, warnings {len(report['warnings'])}", file=sys.stderr)
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
