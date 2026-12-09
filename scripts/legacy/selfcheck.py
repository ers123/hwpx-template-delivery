#!/usr/bin/env python3
"""Structural self-check of a built HWPX against the template, the content and the build trace.

    selfcheck.py OUTPUT.hwpx TEMPLATE.hwpx CONTENT.json [--report build_report.json] [--json selfcheck.json]

The build trace (build_report.json "trace", written by build.py) says which content block was
emitted where (top-level paragraph index, table id, picture id, typed text) and which package
changes the build intended. This checker verifies the OUTPUT against that trace and against
CONTENT.json; it does not guess from the template's shape (no fixed strings, no "every picture
is a chart"). --report defaults to build_report.json next to OUTPUT.

No renderer is involved: this proves package/ID/grid/content/page-break structure only.
Exit 0: every check passed. Exit 1: a check failed. Exit 2: the checker itself crashed
(the JSON is still written, with "status": "crashed" and the traceback).
--roles, --layout, --first-page-number and --report-title are accepted for compatibility; when
given they must agree with the trace.
"""
from __future__ import annotations

import argparse
import copy
import io
import json
import re
import sys
import traceback
import zipfile
from collections import Counter
from pathlib import Path

from lxml import etree as ET

NS = {
    "hp": "http://www.hancom.co.kr/hwpml/2011/paragraph",
    "hc": "http://www.hancom.co.kr/hwpml/2011/core",
    "hh": "http://www.hancom.co.kr/hwpml/2011/head",
    "opf": "http://www.idpf.org/2007/opf/",
}
HP, HC, HH, OPF = ("{%s}" % NS[k] for k in ("hp", "hc", "hh", "opf"))
UNSET = "4294967295"                                # 0xFFFFFFFF = "no id" sentinel
TOK = re.compile(r"\d+(?:\.\d+)?")
SHAPE_TAGS = ("tbl", "pic", "rect", "container", "line", "ellipse", "arc", "polygon", "curve", "connectLine",
              "textart", "ole", "equation")

results = []


def check(name, ok, detail=""):
    results.append(dict(check=name, ok=bool(ok), detail=detail if isinstance(detail, (str, int, float, list, dict)) else str(detail)))
    return ok


def ptext(p):
    return "".join("".join(t.itertext()) for t in p.findall("hp:run/hp:t", NS))


def in_ctrl(el):
    """True if element sits inside a header/footer ctrl."""
    for a in el.iterancestors():
        if a.tag in (HP + "header", HP + "footer"):
            return True
    return False


def page_fields(root):
    return sum(1 for e in root.iter(HP + "autoNum") if e.get("numType") == "PAGE") + len(list(root.iter(HP + "pageNum")))


def table_grid(tbl, check_height_sum=True):
    """Returns (nr, nc, cells[list of dict], problems[list]).

    check_height_sum=False for tables inherited untouched from the template whose
    hp:sz height is Hancom's cached rendered height (footer table: 2161 vs row 1565).
    """
    nr, nc = int(tbl.get("rowCnt")), int(tbl.get("colCnt"))
    occ = {}
    cells, problems = [], []
    trs = tbl.findall("hp:tr", NS)
    if len(trs) != nr:
        problems.append("tr count %d != rowCnt %d" % (len(trs), nr))
    for ri, tr in enumerate(trs):
        for tc in tr.findall("hp:tc", NS):
            a, s, z = tc.find("hp:cellAddr", NS), tc.find("hp:cellSpan", NS), tc.find("hp:cellSz", NS)
            r, c = int(a.get("rowAddr")), int(a.get("colAddr"))
            rs, cs = int(s.get("rowSpan")), int(s.get("colSpan"))
            if r != ri:
                problems.append("cell rowAddr %d inside tr %d" % (r, ri))
            for dr in range(rs):
                for dc in range(cs):
                    k = (r + dr, c + dc)
                    if k in occ:
                        problems.append("overlap at %s" % (k,))
                    if not (0 <= k[0] < nr and 0 <= k[1] < nc):
                        problems.append("cell outside grid %s" % (k,))
                    occ[k] = (r, c)
            cells.append(dict(r=r, c=c, rs=rs, cs=cs, w=int(z.get("width")), h=int(z.get("height")),
                              text="\n".join(ptext(p) for p in tc.find("hp:subList", NS).findall("hp:p", NS)),
                              header=tc.get("header"), bf=tc.get("borderFillIDRef")))
    gaps = [(r, c) for r in range(nr) for c in range(nc) if (r, c) not in occ]
    if gaps:
        problems.append("gaps %s" % gaps[:5])
    # column widths: derive from single-span cells, then every row must sum to table width
    colw = {}
    for cl in cells:
        if cl["cs"] == 1:
            if colw.setdefault(cl["c"], cl["w"]) != cl["w"]:
                problems.append("inconsistent width in col %d" % cl["c"])
    tw = int(tbl.find("hp:sz", NS).get("width"))
    if len(colw) == nc:
        if sum(colw.values()) != tw:
            problems.append("col widths sum %d != table width %d" % (sum(colw.values()), tw))
        for cl in cells:
            if cl["w"] != sum(colw[c] for c in range(cl["c"], cl["c"] + cl["cs"])):
                problems.append("cell (%d,%d) width != spanned columns" % (cl["r"], cl["c"]))
    for r in range(nr):                               # per-row sum of anchored + covered widths
        seen, tot = set(), 0
        for c in range(nc):
            anc = occ.get((r, c))
            if anc and anc not in seen:
                seen.add(anc)
                tot += next(x["w"] for x in cells if (x["r"], x["c"]) == anc)
        if tot != tw:
            problems.append("row %d widths sum %d != %d" % (r, tot, tw))
    rowh = {}
    for cl in cells:
        if cl["rs"] == 1:
            if rowh.setdefault(cl["r"], cl["h"]) != cl["h"]:
                problems.append("inconsistent height in row %d" % cl["r"])
    if len(rowh) == nr:
        for cl in cells:
            if cl["h"] != sum(rowh[r] for r in range(cl["r"], cl["r"] + cl["rs"])):
                problems.append("cell (%d,%d) height != spanned rows" % (cl["r"], cl["c"]))
        if check_height_sum and sum(rowh.values()) != int(tbl.find("hp:sz", NS).get("height")):
            problems.append("row heights sum != table height")
    return nr, nc, cells, problems



C_NS = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"


def _cache(el):
    """c:strCache / c:numCache under el -> (declared ptCount, values ordered by idx)."""
    cache = next((e for e in el.iter(C_NS + "strCache", C_NS + "numCache")), None)
    if cache is None:
        return None, []
    cnt = cache.find(C_NS + "ptCount")
    pts = sorted(cache.findall(C_NS + "pt"), key=lambda p: int(p.get("idx")))
    return (int(cnt.get("val")) if cnt is not None else None), [p.findtext(C_NS + "v") for p in pts]


def native_chart_checks(z, names, roots, sec, items, trace, content, nb, anchors):
    """Native charts: hp:chart anchor -> Chart/chartN.xml (c:chartSpace) -> the numbers of content.json."""
    tc = trace["chart"]
    declared = list(tc.get("parts") or [])
    in_zip = sorted(n for n in names if n.startswith("Chart/"))
    refs = {i_: e.get("chartIDRef") for i_, e in anchors.items()}
    ref_bad = ["hp:chart %s -> %r is not a part of the package" % (i_, r_) for i_, r_ in refs.items() if r_ not in names]
    check("native charts: every hp:chart chartIDRef resolves to a part; no Chart/ part is unreferenced; one anchor per part",
          not ref_bad and set(refs.values()) >= set(in_zip) and len(set(refs.values())) == len(refs),
          dict(unresolved=ref_bad, unreferenced_parts=sorted(set(in_zip) - set(refs.values())), anchors=len(refs), parts=len(in_zip)))
    check("native charts: Chart/ parts == the parts the build declared (trace.chart.parts) == the parts the blocks name",
          sorted(declared) == sorted(b["chart_part"] for b in nb.values())
          and set(declared) <= set(in_zip) and set(declared) <= set(trace["allowed_changes"]["parts_added"]),
          dict(declared=declared, in_package=in_zip))
    m_href = {it.get("href"): it for it in items.values()}
    if tc.get("manifest"):
        m_bad = [p for p in declared if p not in m_href or m_href[p].get("media-type") != "application/xml"]
        check("native charts: every chart part has a content.hpf manifest item (media-type application/xml)", not m_bad, m_bad)
    else:
        check("native charts: chart parts are not in the manifest (declared: chart.native_manifest=false, as Hancom saves them)",
              not [p for p in declared if p in m_href], [p for p in declared if p in m_href])
    xml_bad, data_bad, look_bad, anchor_bad, n_vals = [], [], [], [], 0
    for cid, b in nb.items():
        part, c = b["chart_part"], content[b["i"]]
        tag = "%s (%s)" % (part, (c.get("caption") or "")[:8])
        an = anchors.get(cid)
        if an is None:
            anchor_bad.append("%s: no hp:chart with id %s" % (tag, cid))
            continue
        if an.get("chartIDRef") != part:
            anchor_bad.append("%s: anchor %s points at %r" % (tag, cid, an.get("chartIDRef")))
        sz, pos = an.find("hp:sz", NS), an.find("hp:pos", NS)
        if sz is None or pos is None or an.find("hp:outMargin", NS) is None:
            anchor_bad.append("%s: anchor lacks hp:sz/hp:pos/hp:outMargin" % tag)
        else:
            if [int(sz.get("width")), int(sz.get("height"))] != b["hwp_size"] or int(sz.get("width")) != tc["hwp_width"]:
                anchor_bad.append("%s: hp:sz %sx%s, trace says %s" % (tag, sz.get("width"), sz.get("height"), b["hwp_size"]))
            pw, ph = b["px"]
            if abs(int(sz.get("height")) / int(sz.get("width")) - ph / pw) > 0.002:
                anchor_bad.append("%s: size does not follow the planned %dx%d block" % (tag, pw, ph))
            cell = next((x for x in an.iterancestors() if x.tag == HP + "tc"), None)
            if cell is None:
                anchor_bad.append("%s: anchor is not inside the chart block table" % tag)
            else:
                if int(cell.find("hp:cellSz", NS).get("height")) < int(sz.get("height")):
                    anchor_bad.append("%s: taller than its cell" % tag)
                if cell.find(".//hp:pic", NS) is not None:
                    anchor_bad.append("%s: the exemplar picture is still in the chart cell" % tag)
        root = roots.get(part)
        if root is None:
            xml_bad.append("%s: missing or not well-formed" % tag)
            continue
        if root.tag != C_NS + "chartSpace":
            xml_bad.append("%s: root is %s, not c:chartSpace" % (tag, root.tag))
            continue
        bars = list(root.iter(C_NS + "barChart"))
        plots = [e for e in root.iter() if isinstance(e.tag, str) and e.tag.startswith(C_NS) and e.tag.endswith("Chart")]
        if len(bars) != 1 or len(plots) != 1:
            xml_bad.append("%s: expected exactly one c:barChart, found %s" % (tag, [ET.QName(e).localname for e in plots]))
            continue
        bar = bars[0]
        ax_defs = {a_.find(C_NS + "axId").get("val") for a_ in root.iter(C_NS + "catAx", C_NS + "valAx")}
        ax_refs = [a_.get("val") for a_ in bar.findall(C_NS + "axId")]
        if len(ax_refs) != 2 or set(ax_refs) != ax_defs or len(list(root.iter(C_NS + "catAx"))) != 1 or len(list(root.iter(C_NS + "valAx"))) != 1:
            xml_bad.append("%s: the bar chart needs one category and one value axis, both referenced (axIds %s, axes %s)"
                           % (tag, ax_refs, sorted(ax_defs)))
        cross_ok = all(a_.find(C_NS + "crossAx") is not None and a_.find(C_NS + "crossAx").get("val") in ax_defs - {a_.find(C_NS + "axId").get("val")}
                       for a_ in root.iter(C_NS + "catAx", C_NS + "valAx"))
        if not cross_ok:
            xml_bad.append("%s: c:crossAx does not point at the other axis" % tag)
        want_dir = "bar" if b["orientation"] == "horizontal" else "col"
        if bar.find(C_NS + "barDir").get("val") != want_dir or bar.find(C_NS + "grouping").get("val") != "clustered":
            look_bad.append("%s: barDir/grouping %s/%s, expected %s/clustered" % (
                tag, bar.find(C_NS + "barDir").get("val"), bar.find(C_NS + "grouping").get("val"), want_dir))
        if b["orientation"] == "horizontal" and root.find(".//" + C_NS + "catAx/" + C_NS + "scaling/" + C_NS + "orientation").get("val") != "maxMin":
            look_bad.append("%s: horizontal bars must list the first category on top (catAx orientation maxMin)" % tag)
        sers = bar.findall(C_NS + "ser")
        if len(sers) != len(c["series"]):
            data_bad.append("%s: %d series, content has %d" % (tag, len(sers), len(c["series"])))
            continue
        if [s_.find(C_NS + "order").get("val") for s_ in sers] != [str(k) for k in range(len(sers))]:
            data_bad.append("%s: series order is not 0..n-1" % tag)
        for k, (se, cs) in enumerate(zip(sers, c["series"])):
            name = _cache(se.find(C_NS + "tx"))[1]
            if name != [cs["name"]]:
                data_bad.append("%s: series %d name %r != %r" % (tag, k, name, cs["name"]))
            n_cat, cats = _cache(se.find(C_NS + "cat"))
            if cats != list(c["categories"]) or n_cat != len(c["categories"]):
                data_bad.append("%s: series %d categories (%s declared) %r != %r" % (tag, k, n_cat, cats[:3], c["categories"][:3]))
            n_val, vals = _cache(se.find(C_NS + "val"))
            try:
                got = [float(v) for v in vals]
            except (TypeError, ValueError):
                got = None
            if got != [float(v) for v in cs["values"]] or n_val != len(cs["values"]):
                data_bad.append("%s: series %d values %r != %r" % (tag, k, vals, cs["values"]))
            n_vals += len(cs["values"])
            fill = se.find(C_NS + "spPr/{http://schemas.openxmlformats.org/drawingml/2006/main}solidFill/"
                           "{http://schemas.openxmlformats.org/drawingml/2006/main}srgbClr")
            if fill is None:
                look_bad.append("%s: series %d has no explicit fill colour" % (tag, k))
            sv = se.find(C_NS + "dLbls/" + C_NS + "showVal")
            if sv is None or sv.get("val") != "1":
                look_bad.append("%s: series %d has no value labels" % (tag, k))
        if root.find(".//" + C_NS + "legend") is None:
            look_bad.append("%s: no legend" % tag)
    check("native charts: every part is well-formed c:chartSpace with one bar chart and its two axes", not xml_bad, xml_bad)
    check("native charts: anchor id/chartIDRef, size == planned block size, inside the chart cell, picture gone", not anchor_bad, anchor_bad)
    check("native charts: series count/order/names, categories and every value == content.json (%d values)" % n_vals,
          not data_bad, data_bad[:12])
    check("native charts: bar direction follows the source, clustered, explicit series colours, value labels, legend",
          not look_bad, look_bad[:12])


def run_checks(a):
    content = json.loads(a.content.read_text(encoding="utf-8"))
    if isinstance(content, dict):
        content = content.get("blocks", [])
    report_path = a.report or a.output.resolve().parent / "build_report.json"
    trace = None
    if report_path.exists():
        trace = json.loads(report_path.read_text(encoding="utf-8")).get("trace")
    if not check("build trace: %s has a trace" % report_path.name, bool(trace),
                 "run build.py first; selfcheck verifies the output against its build_report.json"):
        return None
    for flag, key in (("layout", "layout"), ("first_page_number", "first_page_number"), ("report_title", "report_title")):
        v = getattr(a, flag)
        if v is not None:
            check("arguments: --%s agrees with the build trace" % flag.replace("_", "-"), v == trace.get(key),
                  dict(given=v, trace=trace.get(key)))
    body_name = trace["body_section"]
    allowed = trace["allowed_changes"]
    blocks = trace["blocks"]

    # ---------------- 1. package ------------------------------------------
    z = zipfile.ZipFile(a.output)
    names = z.namelist()
    check("zip: testzip clean", z.testzip() is None)
    check("zip: mimetype first, stored, exact", names[0] == "mimetype" and z.getinfo("mimetype").compress_type == 0
          and z.read("mimetype") == b"application/hwp+zip", names[0])
    check("zip: no duplicate entries", len(names) == len(set(names)))
    xml_bad, roots = [], {}
    for n in names:
        if n.endswith((".xml", ".hpf", ".rdf")):
            try:
                roots[n] = ET.fromstring(z.read(n))
            except Exception as e:                    # noqa: BLE001
                xml_bad.append("%s: %s" % (n, e))
    check("xml: every XML part parses", not xml_bad, xml_bad or "%d parts" % len(roots))
    tz = zipfile.ZipFile(a.template)
    t_names = set(tz.namelist())
    non_bin = lambda s: {n for n in s if not n.startswith("BinData/")}
    want_parts = (non_bin(t_names) - set(allowed["parts_removed"])) | non_bin(set(allowed["parts_added"]))
    if body_name not in t_names:
        want_parts.add(body_name)
    check("package: parts == template parts minus the parts the build declared removed",
          non_bin(set(names)) == want_parts,
          dict(unexpected=sorted(non_bin(set(names)) - want_parts), missing=sorted(want_parts - non_bin(set(names))),
               declared_removed=allowed["parts_removed"]))
    changed = [n for n in sorted(non_bin(set(names)) & t_names) if z.read(n) != tz.read(n)]
    undeclared = [n for n in changed if n not in allowed["parts_changed"]]
    check("package: every part the build did not declare changed is byte-identical to the template", not undeclared,
          dict(undeclared_changes=undeclared, declared=allowed["parts_changed"]))
    bin_t = {n for n in t_names if n.startswith("BinData/")}
    bin_o = {n for n in names if n.startswith("BinData/")}
    bd = trace["bindata"]
    check("package: BinData == template BinData - declared removed + declared added, kept files unchanged",
          bin_o == (bin_t - set(bd["removed"])) | set(bd["added"])
          and all(z.read(n) == tz.read(n) for n in bin_o & bin_t - set(bd["added"])),
          dict(unexpected=sorted(bin_o - ((bin_t - set(bd["removed"])) | set(bd["added"]))),
               missing=sorted(((bin_t - set(bd["removed"])) | set(bd["added"])) - bin_o)))

    try:
        from hwpx import HwpxDocument
        doc = HwpxDocument.open(str(a.output))
        n_par = sum(len(s.paragraphs) for s in doc.sections)
        check("python-hwpx: HwpxDocument.open", True, "sections=%d top-level paragraphs=%d" % (len(doc.sections), n_par))
    except Exception as e:                            # noqa: BLE001
        check("python-hwpx: HwpxDocument.open", False, repr(e))
    try:
        from hwpx.tools.package_validator import validate_editor_open_safety, validate_package
        rep = validate_package(str(a.output))
        errs = [str(i) for i in rep.issues if i.level == "error"]
        check("python-hwpx: package_validator has no errors", not errs,
              dict(errors=errs, warnings=[i.message for i in rep.issues if i.level != "error"]))
        es = validate_editor_open_safety(str(a.output))
        check("python-hwpx: editor-open safety (no blocking errors, schema validation, reopen)",
              not es.blocking_package_errors and es.reopen_ok and not es.document_validation_error
              and not es.validate_document.issues,
              dict(blocking=[str(x) for x in es.blocking_package_errors], reopen_ok=es.reopen_ok,
                   schema_issues=[str(x) for x in es.validate_document.issues][:10]))
    except Exception as e:                            # noqa: BLE001
        check("python-hwpx: package_validator ran", False, repr(e))

    sec = roots[body_name]
    head = roots["Contents/header.xml"]
    hpf = roots["Contents/content.hpf"]
    t_hpf = ET.fromstring(tz.read("Contents/content.hpf"))
    t_body = body_name if body_name in t_names else next(
        (n for n in allowed["parts_removed"] if re.match(r"Contents/section\d+\.xml$", n) and "renamed" in " ".join(allowed["notes"])), body_name)
    t_sec = ET.fromstring(tz.read(t_body))

    # ---------------- 2. manifest <-> BinData <-> references -----------------
    items = {it.get("id"): it for it in hpf.iter(OPF + "item")}
    t_types = {it.get("href"): it.get("media-type") for it in t_hpf.iter(OPF + "item")}
    hrefs = {it.get("href") for it in items.values()}
    bin_items = {h for h in hrefs if h.startswith("BinData/")}
    check("manifest: BinData items == BinData files", bin_items == bin_o, sorted(bin_items ^ bin_o))
    check("manifest: every href exists in zip", all(h in names for h in hrefs), sorted(h for h in hrefs if h not in names))
    check("manifest: ids unique", len(items) == len(list(hpf.iter(OPF + "item"))))
    mt_bad = []
    for it in items.values():
        h = it.get("href")
        if h.startswith("BinData/"):
            data = z.read(h)[:8]
            real = "image/png" if data.startswith(b"\x89PNG") else "image/jpeg" if data[:2] == b"\xff\xd8" else None
            decl = (it.get("media-type") or "").replace("image/jpg", "image/jpeg")
            if real and decl != real and t_types.get(h) != it.get("media-type"):   # inherited labels are the template's business
                mt_bad.append((h, it.get("media-type"), real))
    check("manifest: media-type of new images matches the file signature", not mt_bad, mt_bad)
    bin_refs = set()
    for n, r in roots.items():
        bin_refs |= {e.get("binaryItemIDRef") for e in r.iter(HC + "img")}
    bin_refs.discard(None); bin_refs.discard("")
    check("binaryItemIDRef: all resolve to manifest items", bin_refs <= set(items), sorted(bin_refs - set(items)))
    unused = sorted(i for i, it in items.items() if it.get("href").startswith("BinData/") and i not in bin_refs)
    check("BinData: no unreferenced images left in package", not unused, unused)
    spine = [e.get("idref") for e in hpf.iter(OPF + "itemref")]
    check("spine: idrefs resolve", all(s in items for s in spine), spine)
    sec_parts = sorted(n for n in names if re.match(r"Contents/section\d+\.xml$", n))
    check("sections: header secCnt == section parts == spine sections",
          int(head.get("secCnt", "1")) == len(sec_parts) == sum(1 for s in spine if (items[s].get("href") if s in items else "") in sec_parts),
          dict(secCnt=head.get("secCnt"), parts=sec_parts))

    # ---------------- 3. IDRefs ----------------------------------------------
    def ids(tag):
        return {e.get("id") for e in head.iter(HH + tag)}
    defs = dict(charPrIDRef=ids("charPr"), paraPrIDRef=ids("paraPr"), styleIDRef=ids("style"),
                borderFillIDRef=ids("borderFill"), tabPrIDRef=ids("tabPr"))
    dangling, n_refs = Counter(), 0
    for part in [n for n in roots if n.startswith(("Contents/section", "Contents/masterpage", "Contents/header"))]:
        for e in roots[part].iter():
            if not isinstance(e.tag, str):
                continue
            for attr, pool in defs.items():
                v = e.get(attr)
                if v is not None:
                    n_refs += 1
                    if v not in pool and v != UNSET:
                        dangling[(part, attr, v)] += 1
    check("IDRef: charPr/paraPr/style/borderFill/tabPr all resolve (sections, master pages, header)", not dangling,
          dict(refs_checked=n_refs, dangling=[list(k) + [v] for k, v in dangling.items()]))
    cnt_bad = []
    for cont, child in (("charProperties", "charPr"), ("paraProperties", "paraPr"), ("borderFills", "borderFill"),
                        ("styles", "style"), ("tabProperties", "tabPr")):
        c = head.find(".//hh:" + cont, NS)
        if c is not None:
            kids = c.findall("hh:" + child, NS)
            idl = [k.get("id") for k in kids]
            if int(c.get("itemCnt")) != len(kids) or len(set(idl)) != len(idl):
                cnt_bad.append((cont, c.get("itemCnt"), len(kids)))
    check("header.xml: itemCnt == children, ids unique", not cnt_bad, cnt_bad)
    t_head = ET.fromstring(tz.read("Contents/header.xml"))
    style_same = all(
        [ET.tostring(x, method="c14n") for x in t_head.iter(HH + tag)] ==
        [ET.tostring(x, method="c14n") for x in head.iter(HH + tag)][:len(list(t_head.iter(HH + tag)))]
        for tag in ("charPr", "paraPr", "style"))
    n_new = {tag: len(list(head.iter(HH + tag))) - len(list(t_head.iter(HH + tag))) for tag in ("charPr", "paraPr", "style", "borderFill")}
    check("header.xml: the template's charPr/paraPr/style definitions are untouched; additions are declared",
          style_same and n_new["style"] == 0
          and (n_new["paraPr"] == 0 or any(h.startswith("paraPr +%d" % n_new["paraPr"]) for h in trace["header_changes"]))
          and (n_new["charPr"] == 0 or any(h.startswith("charPr +%d" % n_new["charPr"]) for h in trace["header_changes"]))
          and (n_new["borderFill"] == 0 or any(h.startswith("borderFill +%d" % n_new["borderFill"]) for h in trace["header_changes"])),
          dict(added=n_new, declared=trace["header_changes"]))
    fit_made = trace["cover"].get("fit_created", [])
    if fit_made:                                      # cover-fit variants: base + line spacing / font height only
        def _bare(e, kind):
            c = copy.deepcopy(e); c.attrib.pop("id", None)
            if kind == "charPr":
                c.attrib.pop("height", None)
            else:
                for ls in c.iter(HH + "lineSpacing"):
                    ls.attrib.pop("value", None)
            return ET.tostring(c, method="c14n")
        fit_bad = []
        for v in fit_made:
            pool = {e.get("id"): e for e in head.iter(HH + v["kind"])}
            new_, base_ = pool.get(v["id"]), pool.get(v["base"])
            if new_ is None or base_ is None or _bare(new_, v["kind"]) != _bare(base_, v["kind"]):
                fit_bad.append(v)
            elif v["kind"] == "charPr" and not 0.8 * int(base_.get("height")) <= int(new_.get("height")) < int(base_.get("height")):
                fit_bad.append(v)
            elif v["kind"] == "paraPr" and not all(
                    100 <= int(a.get("value")) < int(b.get("value"))
                    for a, b in zip(new_.iter(HH + "lineSpacing"), base_.iter(HH + "lineSpacing"))):
                fit_bad.append(v)
        used = {(k, e.get(k + "IDRef")) for e in sec.findall("hp:p", NS)[0].iter() for k in ("charPr", "paraPr") if e.get(k + "IDRef")}
        fit_bad += [v for v in fit_made if (v["kind"], v["id"]) not in used and v not in fit_bad]
        check("cover fit: new charPr/paraPr = base with a smaller font (>=80%) / line spacing (>=100%) only, used on the cover",
              not fit_bad, dict(created=fit_made, bad=fit_bad))
    mp = [e.get("idRef") for e in sec.iter(HP + "masterPage")]
    check("masterPage idRef resolves to manifest", all(m in items for m in mp), mp)
    obj_ids = [e.get("id") for e in sec.iter(*[HP + t for t in SHAPE_TAGS + ("chart",)])]
    check("object ids (tables, pictures, shapes) unique", len(obj_ids) == len(set(obj_ids)), len(obj_ids))
    try:
        from hwpx.tools.id_integrity import check_id_integrity
        from hwpx import HwpxDocument as _Doc
        rep = check_id_integrity(_Doc.open(str(a.output)))
        d, o = list(rep.dangling or []), list(rep.orphan_bin_data or [])
        check("python-hwpx: id_integrity reports no dangling refs / orphan BinData", not d and not o,
              dict(dangling=[str(x) for x in d][:10], orphans=[str(x) for x in o][:10]))
    except Exception as e:                            # noqa: BLE001
        check("python-hwpx: id_integrity ran", False, repr(e))

    # ---------------- 4. section skeleton -------------------------------------
    tops = sec.findall("hp:p", NS)
    check("secPr: exactly one, in first paragraph", len(list(sec.iter(HP + "secPr"))) == 1 and tops[0].find("hp:run/hp:secPr", NS) is not None)
    t_secpr = t_sec.find("hp:p/hp:run/hp:secPr", NS)
    o_secpr = ET.fromstring(ET.tostring(tops[0].find("hp:run/hp:secPr", NS)))
    start_page = o_secpr.find("hp:startNum", NS).get("page")
    if "startNum@page" in trace["secpr_changes"]:    # only the declared start page number may differ
        o_secpr.find("hp:startNum", NS).set("page", t_secpr.find("hp:startNum", NS).get("page"))
    check("secPr: identical to the template's body section (page setup, masterPage) except %s" % (trace["secpr_changes"] or "nothing"),
          ET.tostring(o_secpr, method="c14n") == ET.tostring(ET.fromstring(ET.tostring(t_secpr)), method="c14n"))
    fp = trace.get("first_page_number")
    if fp is not None:
        bn = head.find("hh:beginNum", NS).get("page")
        check("page numbering: starts at %d (secPr startNum and header beginNum)" % fp,
              start_page == str(fp) and bn == str(fp), dict(startNum=start_page, beginNum=bn))
    rt = trace["running_title"]
    hf = list(sec.iter(HP + "header")) + list(sec.iter(HP + "footer"))
    hf_txt = [ptext(p) for h in hf for p in h.iter(HP + "p") if ptext(p).strip()]
    mp_parts = [items[m].get("href") for m in mp if m in items]
    mp_txt = [ptext(p) for n in mp_parts if n in roots for p in roots[n].iter(HP + "p") if ptext(p).strip()]
    where_txt = hf_txt if rt["where"] == "ctrl" else mp_txt if rt["where"] == "masterpage" else []
    if rt["where"] != "none":
        check("running title (%s): new title present, old title gone" % rt["where"],
              rt["new"] in where_txt and (rt["old"] == rt["new"] or rt["old"] not in hf_txt + mp_txt),
              dict(new=rt["new"], old=rt["old"], found=sorted(set(where_txt))[:12]))
        if rt["where"] == "ctrl":
            check("header/footer ctrl present once each", len(list(sec.iter(HP + "header"))) == 1 and len(list(sec.iter(HP + "footer"))) == 1)
    t_mp = [ {i.get("id"): i.get("href") for i in t_hpf.iter(OPF + "item")}.get(e.get("idRef")) for e in t_sec.iter(HP + "masterPage")]
    t_fields = sum(page_fields(h) for h in list(t_sec.iter(HP + "header")) + list(t_sec.iter(HP + "footer"))) + \
        sum(page_fields(ET.fromstring(tz.read(n))) for n in t_mp if n in t_names)
    o_fields = sum(page_fields(h) for h in hf) + sum(page_fields(roots[n]) for n in mp_parts if n in roots)
    check("page-number field survives where the template has one (header/footer ctrl or master page)",
          (o_fields >= 1) if t_fields else True, dict(template=t_fields, output=o_fields))
    t_pics = sum(len(list(ET.fromstring(tz.read(n)).iter(HP + "pic"))) for n in t_mp if n in t_names)
    o_pics = sum(len(list(roots[n].iter(HP + "pic"))) for n in mp_parts if n in roots)
    check("master pages keep their pictures", t_pics == o_pics, dict(template=t_pics, output=o_pics))
    if trace["cover"].get("page_hiding"):
        check("cover keeps pageHiding ctrl", len(list(tops[0].iter(HP + "pageHiding"))) >= 1)
    cover_paras = {p for b in blocks if b.get("role") == "cover" for p in b["paras"]}
    stale = [i for i, p in enumerate(tops) if i not in cover_paras and p.find("hp:linesegarray", NS) is not None]
    check("no stale linesegarray on rebuilt top-level paragraphs", not stale, stale[:10])

    # ---------------- 5. completeness: trace <-> content <-> XML ----------------
    by_i = {}
    for b in blocks:
        by_i.setdefault(b["i"], b)
    want_i = [i for i, c in enumerate(content) if c["type"] != "page_break_hint"]
    check("completeness: every content block was emitted (none skipped)", not trace["skipped"] and all(i in by_i for i in want_i),
          dict(skipped=[dict(i=s["i"], type=s["type"], text=(content[s["i"]].get("text") or content[s["i"]].get("caption") or "")[:40])
                        for s in trace["skipped"]], not_in_trace=[i for i in want_i if i not in by_i][:10]))
    bad = []
    for b in blocks:
        c = content[b["i"]]
        if c["type"] != b["type"]:
            bad.append("block %d: type %s in trace, %s in content" % (b["i"], b["type"], c["type"]))
        src = c.get("title") or c.get("text") if c["type"] == "chapter_title" else c.get("text")
        if c["type"] in ("table", "chart"):
            m = re.match(r"^[<\[]\s*(표|그림)\s*(\d+)\s*[>\]]\s*(.*)$", c.get("caption") or "")
            src = m.group(3) if m else c.get("caption")
        if src and not any(src in t for t in b["texts"]):
            bad.append("block %d (%s): source text %r not inside the emitted text %r" % (b["i"], b["type"], src[:30], [t[:40] for t in b["texts"]]))
        here = [ptext(p) for i in b["paras"] if i is not None and i < len(tops) for p in tops[i].iter(HP + "p") if not in_ctrl(p)]
        miss = [t for t in b["texts"] if t and t not in here]
        if miss or not b["paras"]:
            bad.append("block %d (%s): emitted text not found in paragraphs %s: %r" % (b["i"], b["type"], b["paras"], miss[:2]))
    check("completeness: every block's source text sits verbatim in the paragraphs the trace names", not bad,
          bad[:15] or "%d blocks" % len(blocks))

    def cells_of(c):
        cov = {(mm["r"] + dr, mm["c"] + dc) for mm in c.get("merges", []) for dr in range(mm["rowspan"])
               for dc in range(mm["colspan"]) if (dr, dc) != (0, 0)}
        return [v for r, row in enumerate(c["rows"]) for cc, v in enumerate(row) if (r, cc) not in cov and v != ""]

    expected, once = [], []
    for b in sorted(blocks, key=lambda b: (b["paras"][0] if b["paras"] else -1, b["i"])):
        expected += [t for t in b["texts"] if t.strip()]
        if b["type"] in ("heading", "bullet", "paragraph", "note", "table", "chart") and b["texts"]:
            once.append(b["texts"][0])
        if b["type"] == "table":
            expected += cells_of(content[b["i"]])
    stream = [ptext(p) for p in sec.iter(HP + "p") if not in_ctrl(p)]
    stream = [s for s in stream if s.strip()]
    check("completeness: body text stream == expected stream (exact order, nothing extra/missing)", stream == expected,
          dict(expected=len(expected), got=len(stream),
               first_diff=next(([i, e, g] for i, (e, g) in enumerate(zip(expected, stream)) if e != g), None)))
    cnts, want_cnt = Counter(stream), Counter(expected)
    check("completeness: each heading/bullet/caption appears exactly as often as the build emitted it",
          all(cnts[s] == want_cnt[s] for s in once),
          dict(checked=len(once), wrong_count=[s[:40] for s in once if cnts[s] != want_cnt[s]][:10],
               emitted_more_than_once=sorted({s[:40] for s in once if want_cnt[s] > 1})[:12]))
    num_bad, generated = [], Counter()
    for b in blocks:
        c = content[b["i"]]
        src_s = " ".join(x for x in [c.get("text") or "", (c.get("title") or "") if c["type"] == "chapter_title" else ""]
                         + ([re.sub(r"^[<\[]\s*(표|그림)\s*\d+\s*[>\]]", "", c.get("caption") or "")] if c["type"] in ("table", "chart") else []))
        if c["type"] == "chapter_title":
            src_s = c.get("title") or c.get("text") or ""
        s_tok, e_tok = Counter(TOK.findall(src_s)), Counter(TOK.findall(" ".join(b["texts"])))
        if s_tok - e_tok:
            num_bad.append("block %d: numbers %s lost" % (b["i"], dict(s_tok - e_tok)))
        generated += e_tok - s_tok
    check("numeric tokens: no block loses a number of its source text (generated numbering listed)", not num_bad,
          dict(lost=num_bad[:10], generated_by_template_format=dict(generated)))
    cap_bad = []
    for b in blocks:
        cp = b.get("caption")
        if not cp or cp.get("num") is None:
            continue
        if cp["mode"] != "auto_number" and str(cp["num"]) not in TOK.findall(b["texts"][0]):
            cap_bad.append("block %d: caption number %s not in %r" % (b["i"], cp["num"], b["texts"][0][:30]))
    for nc_ in trace.get("numbering_changes", []):
        nb = next((n for n in head.iter(HH + "numbering") if n.get("id") == nc_["numbering_id"]), None)
        ok = nb is not None and nb.get("start") == str(nc_["start"]) and nb.find("hh:paraHead", NS).get("start") == str(nc_["start"])
        if not ok or nc_["numbers"] != list(range(nc_["start"], nc_["start"] + len(nc_["numbers"]))):
            cap_bad.append("%s captions: numbering %s start %s vs source numbers %s" % (nc_["kind"], nc_["numbering_id"], nc_["start"], nc_["numbers"]))
    check("captions: table/figure numbers follow the source (typed, or automatic numbering started at the source number)",
          not cap_bad, cap_bad or [dict(kind=n["kind"], start=n["start"], format=n["format"]) for n in trace.get("numbering_changes", [])])

    # ---------------- 6. pagination --------------------------------------------
    kw = trace.get("keep_with_next")
    if kw and kw.get("enabled"):                      # captions must not be orphaned from their table/chart
        pp_all = {e.get("id"): e for e in head.iter(HH + "paraPr")}

        def keeps(i):
            bs = next(iter(pp_all[tops[i].get("paraPrIDRef")].iter(HH + "breakSetting")), None)
            return bs is not None and bs.get("keepWithNext") == "1"

        def strip_keep(e):
            c = copy.deepcopy(e); c.attrib.pop("id", None)
            for bs in c.iter(HH + "breakSetting"):
                bs.attrib.pop("keepWithNext", None)
            return ET.tostring(c, method="c14n")
        kw_bad = [i for i in kw["paras"] if not keeps(i)]
        # every table/chart caption paragraph, and whatever sits between it and its object, is in the list
        for b in blocks:
            cp_ = (b.get("caption") or {}).get("para")
            if b.get("role") in ("table", "chart") and cp_ is not None and b["caption"].get("mode") != "row" and cp_ in b["paras"]:
                chain = range(cp_, max(b["paras"])) if max(b["paras"]) > cp_ else [cp_ - 1]   # caption above / below
                kw_bad += [i for i in chain if not keeps(i) and i not in kw_bad]
        var_bad = [v["id"] for v in kw.get("paraPr_created", [])
                   if v["id"] not in pp_all or v["base"] not in pp_all or strip_keep(pp_all[v["id"]]) != strip_keep(pp_all[v["base"]])]
        check("captions: caption paragraphs keep with their table/chart (keepWithNext; new paraPr = base + that flag only)",
              not kw_bad and not var_bad, dict(paras=len(kw["paras"]), not_kept=kw_bad, bad_variants=var_bad))
    breaks = [i for i, p in enumerate(tops) if p.get("pageBreak") == "1"]
    nested_breaks = sum(1 for p in sec.iter(HP + "p") if p.get("pageBreak") == "1") - len(breaks)
    if trace["layout"] == "source":
        first = {}
        for b in blocks:
            if b["source_page"] is not None and b["paras"]:
                first[b["source_page"]] = min(first.get(b["source_page"], 10 ** 9), b["paras"][0])
        pages = sorted(first)
        want_breaks = sorted(first[p] for p in pages[1:])
        check("pagination: explicit page breaks == first paragraph of every source page after the first (%d)" % len(want_breaks),
              breaks == want_breaks and nested_breaks == 0, dict(breaks=breaks, expected=want_breaks, nested=nested_breaks))
        order_bad = []
        bounds = [first[p] for p in pages] + [len(tops)]
        for k, p in enumerate(pages):
            for b in blocks:
                if b["source_page"] == p and any(not (bounds[k] <= i < bounds[k + 1]) for i in b["paras"]):
                    order_bad.append("block %d (source page %s) at paragraphs %s, page spans %s-%s" % (b["i"], p, b["paras"], bounds[k], bounds[k + 1] - 1))
        hint_pages = [c["page"] for c in content if c["type"] == "page_break_hint" and "page" in c]
        check("pagination: every source page's blocks sit between the same page breaks", not order_bad and len(pages) == len(set(hint_pages)),
              dict(misplaced=order_bad[:10], source_pages=len(set(hint_pages)), output_page_groups=len(pages)))
        empties = [i for i in breaks if not any(ptext(p).strip() or p.find(".//hp:tbl", NS) is not None or p.find(".//hp:pic", NS) is not None
                                                 for p in [tops[i]] + list(tops[i].iter(HP + "p")))]
        check("pagination: no page break sits on an empty spacer paragraph", not empties, empties)
    else:
        check("pagination: template layout (page breaks follow the template's rules; not compared with the source)", True,
              dict(breaks=len(breaks)))

    # ---------------- 7. tables ---------------------------------------------------
    by_id = {e.get("id"): e for e in sec.iter(HP + "tbl")}
    built = {b["table_id"]: b for b in blocks if b.get("table_id")}
    grid_bad = []
    for tid, tbl in by_id.items():
        if in_ctrl(tbl):
            continue
        nr, nc, cells, probs = table_grid(tbl, check_height_sum=tid in built)
        if tid in built:
            grid_bad += ["table %s: %s" % (tid, p) for p in probs]
        else:
            grid_bad += ["table %s: %s" % (tid, p) for p in probs if "overlap" in p or "outside" in p or "gaps" in p or "tr count" in p]
    check("table grid integrity: cellAddr/span cover every grid exactly; built tables also widths/heights", not grid_bad, grid_bad[:20])
    tables_c = {i: c for i, c in enumerate(content) if c["type"] == "table"}
    check("tables: %d data tables, each found by the id in the trace" % len(tables_c),
          set(b["i"] for b in built.values()) == set(tables_c) and all(t in by_id for t in built),
          dict(trace=len(built), content=len(tables_c), missing_ids=[t for t in built if t not in by_id]))
    tbl_bad, n_cells = [], 0
    for tid, b in built.items():
        if tid not in by_id:
            continue
        c, tbl = content[b["i"]], by_id[tid]
        nr, nc, cells, _ = table_grid(tbl)
        rows = c["rows"]
        tag = (c.get("caption") or "")[:8]
        if nr != len(rows) or nc != max(len(r) for r in rows):
            tbl_bad.append("%s: %dx%d != %dx%d" % (tag, nr, nc, len(rows), max(len(r) for r in rows)))
            continue
        spans = {(cl["r"], cl["c"]): (cl["rs"], cl["cs"]) for cl in cells if (cl["rs"], cl["cs"]) != (1, 1)}
        exp_spans = {(m["r"], m["c"]): (m["rowspan"], m["colspan"]) for m in c.get("merges", [])
                     if (m["rowspan"], m["colspan"]) != (1, 1)}
        if spans != exp_spans:
            tbl_bad.append("%s: merges differ" % tag)
        got = {(cl["r"], cl["c"]): cl["text"] for cl in cells}
        cov = {(m["r"] + dr, m["c"] + dc) for m in c.get("merges", []) for dr in range(m["rowspan"])
               for dc in range(m["colspan"]) if (dr, dc) != (0, 0)}
        for r, row in enumerate(rows):
            for cc, v in enumerate(row):
                n_cells += 1
                if (r, cc) in cov:
                    if (r, cc) in got or v != "":
                        tbl_bad.append("%s: covered cell (%d,%d) problem" % (tag, r, cc))
                elif got.get((r, cc)) != v:
                    tbl_bad.append("%s: cell (%d,%d) %r != %r" % (tag, r, cc, got.get((r, cc)), v))
        if int(tbl.find("hp:sz", NS).get("width")) != b["width"]:
            tbl_bad.append("%s: width != %d" % (tag, b["width"]))
        hdr = {cl["r"] for cl in cells if cl["header"] == "1"}
        if hdr != set(range(c.get("header_rows", 1))):
            tbl_bad.append("%s: header rows %s" % (tag, sorted(hdr)))
    check("tables: row/col counts, merges, every cell string, width, header rows match content.json",
          not tbl_bad, tbl_bad[:20] or "cells compared: %d" % n_cells)

    # ---------------- 8. charts ---------------------------------------------------
    charts_c = {i: c for i, c in enumerate(content) if c["type"] == "chart"}
    pics = {e.get("id"): e for e in sec.iter(HP + "pic")}
    cb = {b["pic_id"]: b for b in blocks if b.get("pic_id")}
    nb = {b["chart_id"]: b for b in blocks if b.get("chart_id")}          # native charts (build.py --chart-mode native)
    anchors = {e.get("id"): e for e in sec.iter(HP + "chart")}
    chart_mode = (trace.get("chart") or {}).get("mode", "image")
    if not nb and chart_mode == "image":
        check("charts: %d chart pictures, each found by the id in the trace" % len(charts_c),
              set(b["i"] for b in cb.values()) == set(charts_c) and all(p in pics for p in cb),
              dict(trace=len(cb), content=len(charts_c), body_pictures_total=len(pics)))
    else:
        check("charts: %d charts, each found by the id in the trace (%d native hp:chart, %d pictures; mode %s)"
              % (len(charts_c), len(nb), len(cb), chart_mode),
              set(b["i"] for b in cb.values()) | set(b["i"] for b in nb.values()) == set(charts_c)
              and not set(b["i"] for b in cb.values()) & set(b["i"] for b in nb.values())
              and all(p in pics for p in cb) and all(c_ in anchors for c_ in nb)
              and (chart_mode != "native" or not cb),
              dict(native=len(nb), pictures=len(cb), content=len(charts_c), body_hp_chart_total=len(anchors)))
        native_chart_checks(z, names, roots, sec, items, trace, content, nb, anchors)
    pic_bad, seen = [], set()
    from PIL import Image
    for pid, b in cb.items():
        if pid not in pics:
            continue
        pic = pics[pid]
        rid = pic.find("hc:img", NS).get("binaryItemIDRef")
        if rid != b["bin_id"]:
            pic_bad.append("%s: binary %s, trace says %s" % (pid, rid, b["bin_id"]))
        if rid in seen:
            pic_bad.append("%s reused" % rid)
        seen.add(rid)
        if rid not in items:
            pic_bad.append("%s not in manifest" % rid)
            continue
        w, h = Image.open(io.BytesIO(z.read(items[rid].get("href")))).size
        sz = pic.find("hp:sz", NS)
        if w != trace["chart"]["px_width"]:
            pic_bad.append("%s width %d" % (rid, w))
        if abs(int(sz.get("height")) / int(sz.get("width")) - h / w) > 0.002:
            pic_bad.append("%s aspect mismatch" % rid)
        if int(sz.get("width")) != trace["chart"]["hwp_width"]:
            pic_bad.append("%s hwp width" % rid)
        cur = pic.find("hp:curSz", NS)
        if cur is not None and (cur.get("width"), cur.get("height")) not in (("0", "0"), (sz.get("width"), sz.get("height"))):
            pic_bad.append("%s curSz %sx%s differs from sz" % (rid, cur.get("width"), cur.get("height")))
        if any(float(m.get(k)) != float(v) for m in pic.findall("hp:renderingInfo/*", NS)
               for k, v in zip(("e1", "e2", "e3", "e4", "e5", "e6"), "100010") if m.get(k) is not None):
            pic_bad.append("%s renderingInfo is not identity" % rid)
        clip = pic.find("hp:imgClip", NS)
        if (int(clip.get("right")), int(clip.get("bottom"))) != (w * 75, h * 75):
            pic_bad.append("%s imgClip" % rid)
        cell = next((x for x in pic.iterancestors() if x.tag == HP + "tc"), None)
        if cell is not None and int(cell.find("hp:cellSz", NS).get("height")) < int(sz.get("height")):
            pic_bad.append("%s taller than its cell" % rid)
    if cb or not nb:
        check("charts: PNG width, aspect == hp:sz, curSz/renderingInfo/imgClip consistent, distinct binaries", not pic_bad, pic_bad)
    tb = {(c.get("caption") or "").split(">")[0] + ">": c for c in tables_c.values()}
    cd_bad, n_dup = [], 0
    for c in charts_c.values():
        t = tb.get(c.get("duplicates_table"))
        if t is None:                                 # chart without a table twin: nothing to compare
            continue
        n_dup += 1
        nums = {float(n) for row in t["rows"] for cell in row for n in TOK.findall((cell or "").replace("..", "."))}
        if any(float(v) not in nums for s_ in c["series"] for v in s_["values"]):
            cd_bad.append((c.get("caption") or "")[:8])
    check("charts: series values fed to renderer are all in the adjacent table (%d/%d)" % (n_dup - len(cd_bad), n_dup),
          not cd_bad, cd_bad)

    # ---------------- 9. template leftovers ---------------------------------------
    t_strings = {s.strip() for s in ("".join(t.itertext()) for t in t_sec.iter(HP + "t")) if len(s.strip()) >= 2}
    legit = {s.strip() for s in expected} | {rt.get("new") or ""} | {c[1] for c in rt.get("changes", []) if len(c) > 1}
    out_strings = {s.strip() for s in ("".join(t.itertext()) for t in sec.iter(HP + "t")) if len(s.strip()) >= 2}
    left = sorted((out_strings & t_strings) - legit)
    kept = set(trace["kept_template_text"])
    check("leftovers: no old template text in the body section except what the build declared kept",
          set(left) <= kept, dict(found=left, declared_kept=sorted(kept)))
    raw = z.read(body_name).decode("utf-8")
    kw = [k for k in trace["forbidden_keywords"] if k in raw]
    check("leftovers: old-report keywords absent from the body section", not kw, kw or "keywords checked: %d" % len(trace["forbidden_keywords"]))
    prv = z.read("Preview/PrvText.txt").decode("utf-8") if "Preview/PrvText.txt" in names else ""
    check("leftovers: Preview/PrvText.txt regenerated from the new body",
          (not prv and "Preview/PrvText.txt" not in names) or (stream and prv.startswith(stream[0].strip()[:20])
                                                               and not any(k in prv for k in trace["forbidden_preview_keywords"])), prv[:60])
    return trace


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("output", type=Path)
    ap.add_argument("template", type=Path)
    ap.add_argument("content", type=Path)
    ap.add_argument("--report", type=Path, default=None, help="build_report.json of this output (default: next to OUTPUT)")
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--roles", type=Path, default=None, help="accepted for compatibility; the trace carries the profile")
    ap.add_argument("--report-title", default=None)
    ap.add_argument("--layout", choices=["template", "source"], default=None)
    ap.add_argument("--first-page-number", type=int, default=None)
    a = ap.parse_args(argv)
    status, tb_text, trace = "completed", None, None
    try:
        trace = run_checks(a)
    except Exception:                                 # noqa: BLE001 - reported, and the partial results are kept
        status, tb_text = "crashed", traceback.format_exc()
    finally:
        n_fail = sum(1 for r in results if not r["ok"])
        human = (trace or {}).get("human_checks", [])
        summary = dict(output=str(a.output), status=status, passed=len(results) - n_fail, failed=n_fail, total=len(results),
                       human_checks=human, results=results)
        if tb_text:
            summary["traceback"] = tb_text
        if a.json:
            a.json.write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    for r in results:
        print("%s  %s%s" % ("PASS" if r["ok"] else "FAIL", r["check"], "" if r["ok"] else "  -> %s" % json.dumps(r["detail"], ensure_ascii=False)[:600]))
    for h in human:
        print("HUMAN  %s: %s %s" % (h["where"], h["message"], h.get("href", "")))
    if tb_text:
        print("\nCRASHED after %d checks:\n%s" % (len(results), tb_text))
        return 2
    print("\n%d/%d passed, %d failed%s" % (len(results) - n_fail, len(results), n_fail,
                                          "; %d item(s) need a human decision" % len(human) if human else ""))
    return 1 if n_fail else 0


if __name__ == "__main__":
    sys.exit(main())
