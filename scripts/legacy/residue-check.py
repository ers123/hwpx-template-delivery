#!/usr/bin/env python3
"""Find template body text that survived into the output where it should not.

    residue-check.py TEMPLATE.hwpx OUTPUT.hwpx [--content content.json] [--roles roles.json]
                     [--allow TEXT ...] [--old-title TEXT ...] [--labels TEXT ...] [--min-chars 10] [--json out.json]

Units taken from the TEMPLATE body (every section part, every paragraph incl. table cells,
excluding header/footer controls): the paragraph text and each sentence of it.
  - long units (>= --min-chars characters, whitespace ignored) count as residue when they occur
    anywhere in the OUTPUT body text;
  - short units (2..min-chars-1 characters, must contain a letter) count only when an output body
    paragraph equals them exactly (cell labels), so short words inside new sentences do not trigger.
A unit is NOT residue when it
  - occurs in content.json (any block string; the new content may legitimately reuse it),
  - is a structural label that repeats by design (default list: 구분 합계 전체 계 소계 단위 비고 ...; --labels adds;
    unit lines '(단위: %)', chapter numbers '제3장.', caption numbers and page numbers always count as structural),
  - matches --allow (substring, whitespace ignored) or roles.json build_profile.selfcheck.intentional_leftovers.
Running titles: text of the template's headers, footers and master pages (plus --old-title and
roles.json structure.running_title.old_title / build_profile old_footer_title) must not appear in the
output's headers, footers, master pages or Preview/PrvText.txt, except for --allow items. (Chapter tab
labels that the template keeps on purpose belong in --allow or intentional_leftovers.)

Exit 0: clean. Exit 1: residue found. Exit 2: input error.
"""
import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parent.parent)]  # own folder + scripts/
from hwpx_parts import PARSER, ln, own_text, section_names, tags, parse  # noqa: E402
from content_blocks import load, source_strings, render_strings, squeeze  # noqa: E402

DEFAULT_LABELS = ["구분", "합계", "전체", "계", "소계", "단위", "비고", "기타", "합", "사례수", "응답자수",
                  "전체", "평균", "표준편차", "항목", "내용", "구분전체", "무응답", "모름", "해당없음"]
STRUCTURAL = re.compile(r"^(?:\(?(?:단위|Base|base|N=|n=)[^)]*\)?|제\d+장\.?|[<\[(]?(?:표|그림)\d+[>\])]?|-?\d+-?)$")
SENTENCE_SPLIT = re.compile(r"(?<=[.?!。])\s+|(?<=다)\.\s*|\n")


def paragraphs(root):
    """[(text, in_running)] for every hp:p of the part; in_running = inside a header/footer control."""
    out = []
    for p in tags(root, "p"):
        t = own_text(p)
        if not t.strip():
            continue
        running = any(ln(a) in ("header", "footer") for a in p.iterancestors())
        out.append((t, running))
    return out


def read_package(path):
    z = zipfile.ZipFile(path)
    body, running, master = [], [], []
    for name in section_names(z):
        for t, r in paragraphs(parse(z, name)):
            (running if r else body).append(t)
    for name in sorted(n for n in z.namelist() if re.match(r"Contents/masterpage\d*\.xml$", n)):
        master += [t for t, _ in paragraphs(parse(z, name))]
    preview = ""
    if "Preview/PrvText.txt" in z.namelist():
        preview = z.read("Preview/PrvText.txt").decode("utf-8", "replace")
    return dict(body=body, running=running, master=master, preview=preview)


def units_of(paragraph):
    sq = squeeze(paragraph)
    units = {sq}
    for s in SENTENCE_SPLIT.split(paragraph):
        if len(squeeze(s)) >= 4:
            units.add(squeeze(s))
    return units


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("template", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--content", type=Path)
    cli.add_argument("--roles", type=Path)
    cli.add_argument("--allow", nargs="*", default=[])
    cli.add_argument("--old-title", nargs="*", default=[])
    cli.add_argument("--labels", nargs="*", default=[])
    cli.add_argument("--min-chars", type=int, default=10)
    cli.add_argument("--json", type=Path)
    a = cli.parse_args()
    try:
        tpl, out = read_package(a.template), read_package(a.output)
        content_blob, old_titles, allow = "", list(a.old_title), list(a.allow)
        if a.content:
            blocks = load(a.content)
            content_blob = "\x00".join(squeeze(s) for b in blocks
                                       for _, s in source_strings(b) + render_strings(b))
        if a.roles:
            roles = json.loads(a.roles.read_text(encoding="utf-8"))
            bp = roles.get("build_profile") or {}
            allow += (bp.get("selfcheck") or {}).get("intentional_leftovers") or []
            rt = (roles.get("structure") or {}).get("running_title") or {}
            old_titles += [x for x in (rt.get("old_title"), bp.get("old_footer_title")) if x]
    except Exception as error:
        cli.exit(2, f"Input error: {error}\n")

    allow_sq = [squeeze(x) for x in allow if x]
    labels = {squeeze(x) for x in DEFAULT_LABELS + a.labels}
    out_body_blob = "\x00".join(squeeze(t) for t in out["body"])
    out_paragraphs = {squeeze(t) for t in out["body"]}

    def excluded(u):
        return (u in labels or STRUCTURAL.match(u) or (content_blob and u in content_blob)
                or any(x and (x in u or u in x) for x in allow_sq))

    body_hits, seen = [], set()
    for text in tpl["body"]:
        for u in sorted(units_of(text), key=len, reverse=True):
            if u in seen or not re.search(r"[A-Za-z가-힣]", u) or excluded(u):
                continue
            seen.add(u)
            long_ = len(u) >= a.min_chars
            if (long_ and u in out_body_blob) or (not long_ and len(u) >= 2 and u in out_paragraphs):
                body_hits.append({"where": "body", "kind": "text" if long_ else "short label",
                                  "text": text if u == squeeze(text) else u, "paragraph": text[:80]})
    # a sentence that is part of an already reported longer unit is the same finding
    reported = [squeeze(h["text"]) for h in body_hits]
    body_hits = [h for h in body_hits if not any(squeeze(h["text"]) != r and squeeze(h["text"]) in r for r in reported)]

    title_units = set()
    for t in tpl["running"] + tpl["master"]:
        sq = squeeze(t)
        if len(sq) >= 4 and re.search(r"[A-Za-z가-힣]", sq):
            title_units.add(sq)
    title_units |= {squeeze(x) for x in old_titles}
    out_places = {"header/footer": "\x00".join(squeeze(t) for t in out["running"]),
                  "masterpage": "\x00".join(squeeze(t) for t in out["master"]),
                  "Preview/PrvText.txt": squeeze(out["preview"])}
    title_hits = []
    for u in sorted(title_units):
        if any(x and (x in u or u in x) for x in allow_sq) or (content_blob and u in content_blob):
            continue
        for place, blob in out_places.items():
            if u in blob:
                title_hits.append({"where": place, "kind": "old running title/header text", "text": u})

    findings = body_hits + title_hits
    report = {"ok": not findings, "template": str(a.template), "output": str(a.output),
              "units_checked": len(seen), "template_body_paragraphs": len(tpl["body"]),
              "allowed": allow, "findings": findings}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if a.json:
        a.json.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(("CLEAN" if not findings else f"RESIDUE: {len(findings)} finding(s)"), file=sys.stderr)
    sys.exit(0 if not findings else 1)


if __name__ == "__main__":
    main()
