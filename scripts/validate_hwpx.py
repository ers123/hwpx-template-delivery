"""Structural check of an HWPX package that needs no Hancom (runs anywhere).

    validate_hwpx.py FILE.hwpx [--json]          exit 1 when there is an error, 0 otherwise

Errors (Hancom refuses or crashes on these):
  zip          not a readable ZIP; `mimetype` is not the first entry or is compressed
  xml          a part that is not well-formed XML
  manifest     content.hpf lists a file that is not in the package; a section file is missing, or the section
               files are not numbered 0..N-1 without gaps
  cell         a table cell without any paragraph; a cell address outside the table's rowCnt/colCnt
  reference    a chart anchor whose Chart/chartN.xml is missing or has no series;
               a paragraph/run/cell refers to a charPr/paraPr/style/borderFill id that header.xml does not define;
               a picture refers to a binary item the manifest or package lacks
Warnings:
  duplicate    two paragraphs/objects share one id inside a section
  count        rowCnt/colCnt of a table differ from its rows/cells

The check is read-only. compose.py runs it on every output and reports the findings in `warnings` / `errors`.
(The idea of a pre-open structural gate follows the validator in airmang's HWPX skill bundle (github.com/airmang/hwpx-plugins); the checks here are written
from the OWPML structure and from crashes seen in Hancom 2022.)
"""
import json
import re
import sys
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from lxml import etree

SECTION = re.compile(r"^Contents/section(\d+)\.xml$")


def local(x):
    return etree.QName(x).localname if isinstance(x.tag, str) else ""


def validate(path):
    errors, warnings = [], []
    try:
        z = ZipFile(path)
    except (BadZipFile, OSError) as e:
        return [f"zip: not a readable package ({e})"], []
    with z:
        infos = z.infolist()
        names = [i.filename for i in infos]
        if not infos or infos[0].filename != "mimetype":
            errors.append("zip: `mimetype` must be the first entry")
        elif infos[0].compress_type != 0:
            errors.append("zip: `mimetype` must be stored without compression")
        trees = {}
        for n in names:
            if n.endswith((".xml", ".hpf")):
                try:
                    trees[n] = etree.fromstring(z.read(n), etree.XMLParser(resolve_entities=False, no_network=True))
                except etree.XMLSyntaxError as e:
                    errors.append(f"xml: {n} is not well-formed ({e})")
        sections = sorted((int(m.group(1)), n) for n in names for m in [SECTION.match(n)] if m)
        if not sections:
            errors.append("manifest: no Contents/section*.xml")
        elif [k for k, _ in sections] != list(range(len(sections))):
            errors.append(f"manifest: sections are numbered {[k for k, _ in sections]}, Hancom needs 0..{len(sections) - 1} without gaps")
        hpf = trees.get("Contents/content.hpf")
        binary = set()
        if hpf is not None:
            for it in hpf.iter():
                if local(it) == "item":
                    href, ident = it.get("href", ""), it.get("id", "")
                    if href and not href.startswith("http") and href not in names:
                        errors.append(f"manifest: {href} is listed in content.hpf but missing from the package")
                    if ident:
                        binary.add(ident)
        head = trees.get("Contents/header.xml")
        defined = {t: set() for t in ("charPr", "paraPr", "style", "borderFill")}
        if head is None:
            errors.append("reference: Contents/header.xml is missing or unreadable")
        else:
            for e in head.iter():
                if local(e) in defined and e.get("id") is not None:
                    defined[local(e)].add(e.get("id"))
        refs = {"charPrIDRef": "charPr", "paraPrIDRef": "paraPr", "styleIDRef": "style", "borderFillIDRef": "borderFill"}
        for n, _ in [(n, 0) for _, n in sections]:
            root = trees.get(n)
            if root is None:
                continue
            seen, missing = set(), set()
            for e in root.iter():
                if not isinstance(e.tag, str):
                    continue
                for attr, kind in refs.items():
                    v = e.get(attr)
                    if v is not None and defined[kind] and v not in defined[kind] and v != "4294967295" and not (kind == "borderFill" and v == "0"):
                        missing.add(f"{kind} {v}")
                if local(e) in ("p", "tbl", "pic") and e.get("id") not in (None, "0", "2147483648"):
                    if e.get("id") in seen:
                        warnings.append(f"duplicate: {n} id {e.get('id')} used twice ({local(e)})")
                    seen.add(e.get("id"))
                if local(e) == "chart" and e.get("chartIDRef"):
                    if e.get("chartIDRef") not in names:
                        errors.append(f"reference: {n} chart refers to part {e.get('chartIDRef')!r} that the package lacks")
                    elif e.get("chartIDRef") in trees:
                        croot = trees[e.get("chartIDRef")]
                        if local(croot) != "chartSpace" or not any(local(x) == "ser" for x in croot.iter()):
                            errors.append(f"reference: {e.get('chartIDRef')} is not chartML with a data series")
                if local(e) == "img" and e.get("binaryItemIDRef"):
                    ref = e.get("binaryItemIDRef")
                    if binary and ref not in binary:
                        errors.append(f"reference: {n} picture uses binary item {ref!r} that content.hpf does not list")
                if local(e) == "tc":
                    sub = next((c for c in e if local(c) == "subList"), None)
                    if sub is None or not any(local(c) == "p" for c in sub):
                        errors.append(f"cell: {n} has a table cell without a paragraph (Hancom crashes on it)")
                if local(e) == "tbl":
                    rc, cc = int(e.get("rowCnt", "0")), int(e.get("colCnt", "0"))
                    trs = [c for c in e if local(c) == "tr"]
                    if rc and len(trs) != rc:
                        warnings.append(f"count: {n} table rowCnt={rc} but {len(trs)} rows")
                    for tr in trs:                                  # this table's own cells (nested tables are checked on their own)
                        for tc in (c for c in tr if local(c) == "tc"):
                            a = next((c for c in tc if local(c) == "cellAddr"), None)
                            if a is None:
                                continue
                            r, c = int(a.get("rowAddr", "0")), int(a.get("colAddr", "0"))
                            if (rc and r >= rc) or (cc and c >= cc):
                                errors.append(f"cell: {n} cell address ({r},{c}) lies outside a {rc}x{cc} table")
            n_sec = sum(1 for e in root.iter() if local(e) == "secPr")
            if n_sec > 1:
                errors.append(f"section: {n_sec} section definitions (secPr) in {n}; a copied paragraph carried one and Hancom changes page setup there")
            if missing:
                errors.append(f"reference: {n} uses undefined " + ", ".join(sorted(missing)[:6]))
    return sorted(set(errors)), sorted(set(warnings))


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):                    # Korean text must not crash a cp949 console
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    errs, warns = validate(sys.argv[1])
    if "--json" in sys.argv:
        print(json.dumps({"errors": errs, "warnings": warns}, ensure_ascii=False, indent=1))
    else:
        for e in errs:
            print("ERROR", e)
        for w in warns:
            print("warn ", w)
        print("OK" if not errs else f"{len(errs)} error(s)")
    sys.exit(1 if errs else 0)
