"""Regression tests for scripts/compose.py + extract-content.py (no Hancom needed).

Self-reproduction idempotence: extract(compose(template, extract(template))) == extract(template), i.e. the
recomposed document carries the same blocks, merges, caption titles and stored row heights. Pixel-level
reproduction is checked separately with Hancom (see the report: 18/18 pages identical on A and B).

Fixtures: HWPX_FIXTURE_DIR holding A.hwpx and B.hwpx, HWPX_CORPUS_DIR holding the form corpus
(corpus/*.hwpx, bench4/templates/*.hwpx). Tests whose files are missing are skipped.
"""
import importlib.util
import json
import os
import zipfile
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


EX = _load("extract_content", "extract-content.py")
CO = _load("compose", "compose.py")
FIX = os.environ.get("HWPX_FIXTURE_DIR")


CORPUS = os.environ.get("HWPX_CORPUS_DIR")


def _corpus(rel):
    """A corpus document under HWPX_CORPUS_DIR (not shipped); skip the test when it is missing."""
    if not CORPUS or not (Path(CORPUS) / rel).exists():
        pytest.skip(f"corpus file {rel} not available (set HWPX_CORPUS_DIR)")
    return Path(CORPUS) / rel


def _path(name):
    if not FIX or not (Path(FIX) / name).exists():
        pytest.skip(f"fixture {name} not available (set HWPX_FIXTURE_DIR)")
    return Path(FIX) / name


@pytest.mark.parametrize("name", ["A.hwpx", "B.hwpx"])
def test_extract_compose_extract_is_identity(name, tmp_path):
    src = _path(name)
    content = EX.extract(src)
    out = tmp_path / "re.hwpx"
    rep = CO.Composer(src).compose(content, out)
    assert rep["warnings"] == []
    again = EX.extract(out)
    assert again == content


@pytest.mark.parametrize("name", ["A.hwpx", "B.hwpx"])
def test_only_body_part_changes(name, tmp_path):
    src = _path(name)
    out = tmp_path / "re.hwpx"
    CO.Composer(src).compose(EX.extract(src), out)
    a, b = zipfile.ZipFile(src), zipfile.ZipFile(out)
    assert a.namelist() == b.namelist()
    changed = [n for n in a.namelist() if a.read(n) != b.read(n)]
    assert [n for n in changed if n != "Preview/PrvText.txt"] == []      # untouched content is copied: not one document part changes


def test_cross_template_keeps_target_styles(tmp_path):
    """Content of A composed into B must use B's own paraPr/charPr, never A's or new ones."""
    a_path, b_path = _path("A.hwpx"), _path("B.hwpx")
    content = EX.extract(a_path)
    for blk in content["blocks"]:
        blk.pop("row_heights", None)
    out = tmp_path / "a2b.hwpx"
    CO.Composer(b_path).compose(content, out)
    from lxml import etree
    HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
    ids = lambda p: {(e.get("paraPrIDRef"), e.get("charPrIDRef"), e.get("styleIDRef")) for e in etree.fromstring(zipfile.ZipFile(p).read("Contents/section0.xml")).iter() if e.get("paraPrIDRef")} | \
        {(None, e.get("charPrIDRef"), None) for e in etree.fromstring(zipfile.ZipFile(p).read("Contents/section0.xml")).iter() if e.tag == HP + "run"}
    template_refs = {x for t in ids(b_path) for x in t if x}
    produced = {x for t in ids(out) for x in t if x}
    assert produced <= template_refs, produced - template_refs


def _long_content(rows=45, cols=3):
    body = [[str(i), "긴 응답 내용 " * (1 + i % 7), "-"][:cols] for i in range(rows)]
    return {"keep_first": 4, "blocks": [{"type": "heading", "text": "긴 표"},
            {"type": "table", "caption": "긴 표", "rows": [["구분", "내용", "비고"][:cols]] + body, "merges": [], "header_rows": 1}]}


@pytest.mark.parametrize("name", ["A.hwpx", "B.hwpx"])
def test_long_table_can_flow_and_stays_in_margins(name, tmp_path):
    """A table taller than a page must split between rows, repeat its header and not be inline;
    a different column count must keep the exemplar's total width; ids stay in signed 32-bit range."""
    from lxml import etree
    src = _path(name)
    out = tmp_path / "long.hwpx"
    cp = CO.Composer(src)
    rep = cp.compose(_long_content(), out)
    root = etree.fromstring(zipfile.ZipFile(out).read("Contents/section0.xml"))
    HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
    tbl = list(root.iter(HP + "tbl"))[-1]
    assert tbl.get("pageBreak") == "CELL" and tbl.get("repeatHeader") == "1"
    assert tbl.find(HP + "pos").get("treatAsChar") == "0"
    assert int(tbl.get("id")) < 2 ** 31
    first_row = tbl.find(HP + "tr")
    assert sum(int(tc.find(HP + "cellSz").get("width")) for tc in first_row.findall(HP + "tc")) == int(tbl.find(HP + "sz").get("width"))
    ids = [e.get("id") for e in root.iter() if e.tag in (HP + "tbl", HP + "p") and e.get("id") and int(e.get("id")) < 2 ** 31]
    assert any("flow" in w for w in rep["warnings"])


def test_short_table_stays_inline(tmp_path):
    src = _path("A.hwpx")
    out = tmp_path / "short.hwpx"
    c = _long_content(rows=3, cols=2)
    c["blocks"][1]["rows"] = [r[:2] for r in c["blocks"][1]["rows"]]
    CO.Composer(src).compose(c, out)
    from lxml import etree
    HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
    tbl = list(etree.fromstring(zipfile.ZipFile(out).read("Contents/section0.xml")).iter(HP + "tbl"))[-1]
    assert tbl.get("pageBreak") == "TABLE"


def test_cover_slots_replace_text_in_front_matter(tmp_path):
    from lxml import etree
    src = _path("A.hwpx")
    c = EX.extract(src)
    assert c["slots"] and all("id" in s and "text" in s for s in c["slots"])
    title = next(s for s in c["slots"] if "방문객" in s["text"])
    c["slots"] = {title["id"]: "주민 설문 분석"}
    out = tmp_path / "cover.hwpx"
    rep = CO.Composer(src).compose(c, out)
    xml = zipfile.ZipFile(out).read("Contents/section0.xml").decode()
    assert "주민 설문 분석" in xml and rep["warnings"] == []
    # unknown slot id is reported, never silently ignored
    c["slots"] = {"s999": "x"}
    rep = CO.Composer(src).compose(c, tmp_path / "c2.hwpx")
    assert any("not found" in w for w in rep["warnings"])


def test_line_break_slot_round_trips(tmp_path):
    src = _path("B.hwpx")
    c = EX.extract(src)
    s0 = next(s for s in c["slots"] if "\n" in s["text"])
    c["slots"] = {s0["id"]: "새 제목\n새 부제"}
    out = tmp_path / "b.hwpx"
    CO.Composer(src).compose(c, out)
    again = EX.extract(out)
    assert next(s for s in again["slots"] if s["id"] == s0["id"])["text"] == "새 제목\n새 부제"


def test_drop_sections_renumbers_package(tmp_path):
    src = Path(os.environ.get("HWPX_FIXTURE_DIR", ".")) / ".." / "heldout" / "research-school-plan.hwpx"
    if not src.exists():
        pytest.skip("multi-section fixture not available")
    c = EX.extract(src)
    c["sections"] = {"keep": [0, 26]}
    c["blocks"] = [{"type": "heading", "text": "제목"}, {"type": "bullet", "text": "내용"}]
    out = tmp_path / "ms.hwpx"
    CO.Composer(src).compose(c, out)
    z = zipfile.ZipFile(out)
    assert sorted(n for n in z.namelist() if n.startswith("Contents/section")) == ["Contents/section0.xml", "Contents/section1.xml"]
    hpf = z.read("Contents/content.hpf").decode()
    assert 'idref="section0"' in hpf and 'idref="section1"' in hpf and "section26" not in hpf
    assert 'secCnt="2"' in z.read("Contents/header.xml").decode()


def _png(tmp_path, w=400, h=200, name="img.png"):
    from PIL import Image
    p = tmp_path / name
    Image.new("RGB", (w, h), (10, 100, 200)).save(p)
    return str(p)


@pytest.mark.parametrize("name", ["A.hwpx", "B.hwpx"])
def test_picture_and_chart_blocks(name, tmp_path):
    from lxml import etree
    src = _path(name)
    blocks = [{"type": "heading", "text": "그림"},
              {"type": "picture", "src": _png(tmp_path), "caption": "그림 1"},
              {"type": "chart", "kind": "bar", "title": "t", "labels": ["a", "b"], "series": [{"name": "s", "values": [1, 2]}], "as_picture": True},
              {"type": "picture", "src": _png(tmp_path, 300, 3000, "tall.png")}]
    out = tmp_path / "p.hwpx"
    rep = CO.Composer(src).compose({"keep_first": 4, "blocks": blocks}, out)
    assert rep["warnings"] == []
    z = zipfile.ZipFile(out)
    new = [n for n in z.namelist() if n.startswith("BinData/") and n not in zipfile.ZipFile(src).namelist()]
    assert len(new) == 3
    hpf = z.read("Contents/content.hpf").decode()
    root = etree.fromstring(z.read("Contents/section0.xml"))
    HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
    HC = "{http://www.hancom.co.kr/hwpml/2011/core}"
    refs = {e.get("binaryItemIDRef") for e in root.iter(HC + "img")}
    for n in new:
        ident = Path(n).stem
        assert f'id="{ident}"' in hpf and ident in refs
    pw = int(next(root.iter(HP + "pagePr")).get("width"))
    for sz in root.iter(HP + "sz"):
        if sz.getparent().tag == HP + "pic":
            assert int(sz.get("width")) <= pw
    ids = [e.get("id") for e in root.iter() if e.get("id") and e.tag in (HP + "pic", HP + "p", HP + "tbl")]
    real = [i for i in ids if i not in ("0", "2147483648")]          # 0 / 2^31 are the template's own placeholder ids
    assert len(set(real)) == len(real), [i for i in set(real) if real.count(i) > 1]


def test_picture_slot_replaces_front_matter_image(tmp_path):
    src = _path("B.hwpx")
    c = EX.extract(src)
    c["pictures"] = {"p0": _png(tmp_path, 800, 300)}
    out = tmp_path / "s.hwpx"
    rep = CO.Composer(src).compose(c, out)
    assert rep["warnings"] == []
    c["pictures"] = {"p99": _png(tmp_path)}
    assert any("not found" in w for w in CO.Composer(src).compose(c, tmp_path / "s2.hwpx")["warnings"])


def _spans(data):
    import hwpx_bytes as HB
    root = HB.scan(data)
    return root, [c for c in root.children if c.local == b"p"]


@pytest.mark.parametrize("name", ["A.hwpx", "B.hwpx"])
def test_untouched_front_matter_is_byte_identical(name, tmp_path):
    """Everything before the first body paragraph and the closing tag must be the original bytes."""
    import sys
    sys.path.insert(0, str(SCRIPTS))
    src = _path(name)
    out = tmp_path / "r.hwpx"
    c = EX.extract(src)
    CO.Composer(src).compose(c, out)
    a = zipfile.ZipFile(src).read("Contents/section0.xml")
    b = zipfile.ZipFile(out).read("Contents/section0.xml")
    ra, sa = _spans(a)
    rb, sb = _spans(b)
    k = c["keep_first"]
    assert a[:sa[k].start] == b[:sb[k].start]
    assert a[sa[-1].end:] == b[sb[-1].end:]


def test_slot_edit_rewrites_only_the_changed_paragraph(tmp_path):
    import sys
    sys.path.insert(0, str(SCRIPTS))
    src = _path("A.hwpx")
    c = EX.extract(src)
    title = next(s for s in c["slots"] if "방문객" in s["text"])
    c["slots"] = {title["id"]: "주민 설문 분석"}
    out = tmp_path / "r.hwpx"
    CO.Composer(src).compose(c, out)
    a = zipfile.ZipFile(src).read("Contents/section0.xml")
    b = zipfile.ZipFile(out).read("Contents/section0.xml")
    _, sa = _spans(a)
    _, sb = _spans(b)
    k = c["keep_first"]
    changed = [i for i in range(k) if a[sa[i].start:sa[i].end] != b[sb[i].start:sb[i].end]]
    assert len(changed) == 1                       # the other front-matter paragraphs are byte-identical
    assert a[:sa[changed[0]].start] == b[:sb[changed[0]].start]


def test_namespace_declarations_are_not_repeated_on_new_paragraphs(tmp_path):
    src = _path("A.hwpx")
    out = tmp_path / "r.hwpx"
    CO.Composer(src).compose(_long_content(5, 2) | {"blocks": [{"type": "heading", "text": "x"}, {"type": "bullet", "text": "y"}]}, out)
    b = zipfile.ZipFile(out).read("Contents/section0.xml")
    assert b.count(b"xmlns:hp=") == 1


def test_patch_text_changes_only_matched_bytes(tmp_path):
    import subprocess, sys
    src = _path("A.hwpx")
    out = tmp_path / "p.hwpx"
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "patch-text.py"), str(src), str(out),
                        "--replace", "개선이 필요한 부분도 있음.=>개선 필요 사항 있음."], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    a, b = zipfile.ZipFile(src), zipfile.ZipFile(out)
    assert a.namelist() == b.namelist()
    assert [n for n in a.namelist() if a.read(n) != b.read(n)] == ["Contents/section0.xml"]
    x, y = a.read("Contents/section0.xml"), b.read("Contents/section0.xml")
    assert "개선 필요 사항 있음.".encode() in y and "개선이 필요한 부분도 있음.".encode() not in y
    # undoing the text change and ignoring layout caches must give back the original bytes exactly
    import re as _re
    cache = _re.compile(rb"<hp:linesegarray>.*?</hp:linesegarray>", _re.S)
    back = y.replace("개선 필요 사항 있음.".encode(), "개선이 필요한 부분도 있음.".encode())
    assert cache.sub(b"", back) == cache.sub(b"", x)
    assert len(cache.findall(y)) <= len(cache.findall(x))


def test_patch_text_reports_missing_text(tmp_path):
    import subprocess, sys
    src = _path("A.hwpx")
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "patch-text.py"), str(src), str(tmp_path / "x.hwpx"),
                        "--replace", "존재하지않는문장=>x"], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 1 and not (tmp_path / "x.hwpx").exists()


def test_caption_is_not_lost_when_template_tables_have_none(tmp_path):
    src = _path("gyehoek.hwpx")
    out = tmp_path / "g.hwpx"
    c = {"keep_first": EX.extract(src)["keep_first"],
         "blocks": [{"type": "heading", "text": "장"},
                    {"type": "table", "caption": "고유한캡션문구", "rows": [["가", "나"], ["1", "2"]], "merges": [], "header_rows": 1}]}
    rep = CO.Composer(src).compose(c, out)
    assert "고유한캡션문구" in zipfile.ZipFile(out).read("Contents/section0.xml").decode()
    assert any("caption" in w for w in rep["warnings"])


def test_template_without_roles_degrades_instead_of_crashing(tmp_path):
    src = Path(os.environ.get("HWPX_FIXTURE_DIR", ".")) / ".." / "heldout" / "problem-answer.hwpx"
    if not src.exists():
        pytest.skip("fixture not available")
    out = tmp_path / "p.hwpx"
    c = {"keep_first": 1, "blocks": [{"type": "heading", "text": "제목문구"}, {"type": "table", "rows": [["a", "b"], ["c", "d"]], "merges": []}]}
    rep = CO.Composer(src).compose(c, out)
    xml = zipfile.ZipFile(out).read("Contents/section0.xml").decode()
    assert "제목문구" in xml and "<hp:tbl" in xml and ">a<" in xml and ">d<" in xml and rep["warnings"]


def _toc_pairs(path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("update_toc", SCRIPTS / "update-toc.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    z = zipfile.ZipFile(path)
    return m, [(t, z.read("Contents/section0.xml")[s:e].decode().strip()) for t, s, e, _ in m.entries(z.read("Contents/section0.xml"))]


def test_toc_spacer_never_clones_a_page_number_restart():
    import inspect
    assert '"ctrl", "secPr"' in inspect.getsource(CO.Composer.rebuild_toc)


def test_toc_is_rebuilt_from_new_headings_with_level_styles(tmp_path):
    src = _path("T-transport.hwpx")
    c = {"keep_first": 21, "blocks": [{"type": "heading", "text": "첫 장", "level": 1}, {"type": "bullet", "text": "내용"},
                                      {"type": "heading", "text": "하위 절", "level": 2}, {"type": "heading", "text": "둘째 장", "level": 1}]}
    out = tmp_path / "t.hwpx"
    rep = CO.Composer(src).compose(c, out)
    assert any("table of contents rebuilt" in w for w in rep["warnings"])
    m, pairs = _toc_pairs(out)
    assert [t for t, _ in pairs] == ["첫 장", "하위 절", "둘째 장"] and all(p == "0" for _, p in pairs)
    from lxml import etree
    root = etree.fromstring(zipfile.ZipFile(out).read("Contents/section0.xml"))
    HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
    styles = {}
    for t in root.iter(HP + "t"):
        if any(ch.tag == HP + "tab" for ch in t) and (t.text or "").strip() in ("첫 장", "하위 절", "둘째 장"):
            styles[t.text.strip()] = t.getparent().getparent().get("paraPrIDRef")
    assert styles["첫 장"] == styles["둘째 장"] != styles["하위 절"]
    assert not any(tc.find(HP + "subList") is None or tc.find(HP + "subList").find(HP + "p") is None for tc in root.iter(HP + "tc"))


def test_update_toc_changes_only_the_digits(tmp_path):
    src = _path("T-transport.hwpx")
    out, out2 = tmp_path / "t.hwpx", tmp_path / "t2.hwpx"
    CO.Composer(src).compose({"keep_first": 21, "blocks": [{"type": "heading", "text": "첫 장"}, {"type": "heading", "text": "둘째 장"}]}, out)
    m, pairs = _toc_pairs(out)
    m.apply(out, out2, {"첫 장": 5, "둘째 장": 12})
    _, pairs2 = _toc_pairs(out2)
    assert pairs2 == [("첫 장", "5"), ("둘째 장", "12")]
    a, b = zipfile.ZipFile(out), zipfile.ZipFile(out2)
    assert [n for n in a.namelist() if a.read(n) != b.read(n)] == ["Contents/section0.xml"]


def test_toc_page_lookup_ignores_body_pages_with_several_headings(tmp_path):
    """Two bare headings on one body page must not be mistaken for a TOC page (only 'title ..... n' lines count)."""
    import importlib.util
    import pymupdf
    font = next((f for f in ("C:/Windows/Fonts/malgun.ttf", "/usr/share/fonts/truetype/nanum/NanumGothic.ttf") if os.path.exists(f)), None)
    if not font:
        pytest.skip("no Korean font for the synthetic PDF")
    spec = importlib.util.spec_from_file_location("update_toc", SCRIPTS / "update-toc.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    doc = pymupdf.open()
    pages = [["목차", "가나다 ........ 3", "라마바 ........ 3", "사아자 ........ 5"], ["표지 아님"], ["가나다", "라마바"], ["내용"], ["사아자"]]
    for lines in pages:
        pg = doc.new_page()
        pg.insert_font(fontname="kr", fontfile=font)
        for i, l in enumerate(lines):
            pg.insert_text((72, 100 + 30 * i), l, fontname="kr", fontsize=14)
    pdf = tmp_path / "t.pdf"
    doc.save(pdf)
    res, toc = m.page_of_titles(str(pdf), ["가나다", "라마바", "사아자"])
    assert toc == [0] and res == {"가나다": 2, "라마바": 2, "사아자": 4}       # PDF page indexes


def test_picture_is_normalised_into_the_text_flow(tmp_path):
    """A cloned picture must be inline and in flow even when the template's picture is a floating decoration."""
    from lxml import etree
    src = _path("A.hwpx")
    out = tmp_path / "p.hwpx"
    CO.Composer(src).compose({"keep_first": 4, "blocks": [{"type": "picture", "src": _png(tmp_path)}]}, out)
    root = etree.fromstring(zipfile.ZipFile(out).read("Contents/section0.xml"))
    HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
    pic = list(root.iter(HP + "pic"))[-1]
    pos = pic.find(HP + "pos")
    assert pic.get("textWrap") == "TOP_AND_BOTTOM" and pos.get("treatAsChar") == "1" and pos.get("vertOffset") == "0"


def test_styles_only_template_gets_styled_paragraphs_and_a_table(tmp_path):
    """A blank document with only Hancom's default style set: headings use the 개요 styles, body uses 본문, tables are plain grids."""
    src = Path(os.environ.get("HWPX_FIXTURE_DIR", ".")) / ".." / ".." / "corpus" / "amg-report.hwpx"
    if not src.exists():
        pytest.skip("styles-only fixture not available")
    from lxml import etree
    out = tmp_path / "s.hwpx"
    c = {"keep_first": 0, "blocks": [{"type": "heading", "text": "제목문구"}, {"type": "bullet", "text": "본문문구"},
                                     {"type": "table", "rows": [["a", "b"], ["c", "d"]], "merges": []}]}
    rep = CO.Composer(src).compose(c, out)
    root = etree.fromstring(zipfile.ZipFile(out).read("Contents/section0.xml"))
    HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
    ps = {"".join(p.itertext()): p for p in root.iter(HP + "p")}
    assert ps["제목문구"].get("styleIDRef") != ps["본문문구"].get("styleIDRef")
    assert any(True for _ in root.iter(HP + "tbl")) and any("keep_first raised" in w for w in rep["warnings"])
    assert next(root.iter(HP + "secPr"), None) is not None                  # the section definition survived


# ---- form fields, structure validator
def test_validator_flags_broken_package(tmp_path):
    import zipfile
    from validate_hwpx import validate
    bad = tmp_path / "bad.hwpx"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("Contents/section1.xml", "<a/>")
    errs, _ = validate(bad)
    assert any("mimetype" in e for e in errs) and any("0..0" in e or "numbered" in e for e in errs)


def test_form_fields_filled(tmp_path):
    import json, subprocess, sys
    from pathlib import Path
    import os
    src = _corpus("corpus/project-plan.hwpx")
    c = tmp_path / "c.json"
    c.write_text(json.dumps({"keep_first": 80, "fields": [{"label": "프로젝트 이름", "text": "시험 프로젝트"}, {"label": "없는칸", "text": "x"}], "blocks": []}, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "o.hwpx"
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    r = subprocess.run([sys.executable, "-X", "utf8", str(scripts / "compose.py"), str(src), str(c), str(out)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    rep = json.loads(r.stdout)
    assert rep["errors"] == [] and any("없는칸" in w for w in rep["warnings"])
    import zipfile
    assert "시험 프로젝트" in zipfile.ZipFile(out).read("Contents/section0.xml").decode("utf-8")


def test_inline_blanks_filled(tmp_path):
    import json, subprocess, sys, zipfile
    from pathlib import Path
    import pytest
    src = _corpus("corpus/labor_template.hwpx")
    c = tmp_path / "c.json"
    c.write_text(json.dumps({"keep_first": 2, "fields": [{"label": "1. 근로계약기간", "blanks": ["12"]}], "blocks": []}, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "o.hwpx"
    scripts = Path(__file__).resolve().parent.parent / "scripts"
    r = subprocess.run([sys.executable, "-X", "utf8", str(scripts / "compose.py"), str(src), str(c), str(out)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    assert "신규 또는 재입국자: 12 개월" in zipfile.ZipFile(out).read("Contents/section0.xml").decode("utf-8").replace("<hp:lineBreak/>", "")


def test_edit_doc_inserts_and_adds_rows(tmp_path):
    import json, subprocess, sys
    src = _path("A.hwpx")
    ops = tmp_path / "ops.json"
    ops.write_text(json.dumps([{"op": "insert_after", "match": "○ 특히 어린이와", "text": "○ 추가 문단"},
                               {"op": "add_rows", "table": "시설 및 접근성에 관한", "rows": [["신규1", "신규2"]]}], ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "e.hwpx"
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "edit-doc.py"), str(src), str(out), "--ops", str(ops)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    a, b = zipfile.ZipFile(src), zipfile.ZipFile(out)
    assert [n for n in a.namelist() if a.read(n) != b.read(n)] == ["Contents/section0.xml"]
    body = b.read("Contents/section0.xml").decode("utf-8")
    assert "추가 문단" in body and "신규1" in body


def test_edit_doc_refuses_missing_anchor(tmp_path):
    import json, subprocess, sys
    ops = tmp_path / "ops.json"
    ops.write_text(json.dumps([{"op": "delete", "match": "존재하지 않는 문구 xyz"}], ensure_ascii=False), encoding="utf-8")
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "edit-doc.py"), str(_path("A.hwpx")), str(tmp_path / "o.hwpx"), "--ops", str(ops)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 1 and not (tmp_path / "o.hwpx").exists()


def test_paragraph_blanks_filled(tmp_path):
    import json, subprocess, sys
    from pathlib import Path
    import pytest
    src = _corpus("corpus/bokhak-form.hwpx")
    c = tmp_path / "c.json"
    c.write_text(json.dumps({"keep_first": 17, "fields": [{"id": "p9", "blanks": ["2026", "11", "25"]}], "blocks": []}), encoding="utf-8")
    out = tmp_path / "o.hwpx"
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "compose.py"), str(src), str(c), str(out)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    body = zipfile.ZipFile(out).read("Contents/section0.xml").decode("utf-8")
    assert "2026" in body and "25" in body


def test_render_neutralises_two_up_print_setting(tmp_path):
    import importlib.util, re
    pytest = __import__("pytest")
    spec = importlib.util.spec_from_file_location("hf", SCRIPTS / "hancom_finalize.py")
    try:
        hf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hf)          # needs pywin32 (Windows); skip elsewhere
    except Exception:
        pytest.skip("hancom_finalize needs Windows/pywin32")
    src = tmp_path / "t.hwpx"
    with zipfile.ZipFile(src, "w") as z:
        z.writestr("mimetype", "application/hwp+zip")
        z.writestr("settings.xml", '<x><c name="PrintMethod" type="short">4</c></x>')
    out = hf.neutral_copy(str(src))
    assert out != str(src) and b'type="short">0<' in zipfile.ZipFile(out).read("settings.xml")


def test_table_rows_grow_and_total(tmp_path):
    import json, subprocess, sys
    from pathlib import Path
    import pytest
    src = _corpus("bench4/templates/quote-1.hwpx")
    rows = [["품목%d" % i, "규격", "1", "1,000", "1,000", "100", ""] for i in range(20)]       # more rows than the blank rows
    c = tmp_path / "c.json"
    c.write_text(json.dumps({"keep_first": 5, "tables": [{"match": "품명", "rows": rows, "total": {"row_match": "계", "cols": [4, 5]}}], "blocks": []}, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "o.hwpx"
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "compose.py"), str(src), str(c), str(out)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    body = zipfile.ZipFile(out).read("Contents/section0.xml").decode("utf-8")
    assert "품목19" in body and "20,000" in body and "2,000" in body


CM = _load("chart_ml", "chart_ml.py")
VAL = _load("validate_hwpx", "validate_hwpx.py")
LABELS = ["2021", "2022", "2023"]


@pytest.mark.parametrize("kind", ["bar", "hbar", "stacked", "stacked100", "line", "area", "pie", "doughnut", "combo"])
def test_chart_kinds_build_and_read_back(kind):
    series = [{"name": "가", "values": [1, 2, 3]}, {"name": "나", "values": [3, 2, 1]}]
    if kind == "combo":
        series[1].update(type="line", axis="secondary")
    xml = CM.build_chart({"kind": kind, "title": "제목", "labels": LABELS, "series": series, "unit": "%"})
    info = CM.read_chart(xml)
    assert info["title"] == "제목" and info["categories"] == LABELS
    want = 1 if kind in ("pie", "doughnut") else 2          # a pie keeps one series
    assert [s["values"] for s in info["series"]] == [[1.0, 2.0, 3.0], [3.0, 2.0, 1.0]][:want]


def test_chart_rejects_mismatched_series():
    with pytest.raises(CM.ChartError):
        CM.build_chart({"kind": "bar", "labels": LABELS, "series": [{"name": "x", "values": [1, 2]}]})
    with pytest.raises(CM.ChartError):
        CM.build_chart({"kind": "radar3d", "labels": LABELS, "series": [{"name": "x", "values": [1, 2, 3]}]})


def test_retarget_keeps_style_and_resets_axis_limits():
    base = CM.build_chart({"kind": "bar", "title": "t", "labels": LABELS, "series": [{"name": "a", "values": [1, 2, 3]}], "min": 30})
    assert b'c:min val="30"' in base
    out = CM.retarget_chart(base, {"labels": ["x", "y"], "series": [{"name": "p", "values": [5, 6]}, {"name": "q", "values": [7, 8]}], "title": "새 제목"})
    info = CM.read_chart(out)
    assert info["title"] == "새 제목" and info["categories"] == ["x", "y"]
    assert [s["name"] for s in info["series"]] == ["p", "q"]          # a second series was cloned from the first
    assert b'c:min val="30"' not in out                               # the old data's axis limit does not survive
    kept = CM.retarget_chart(base, {"labels": ["x"], "series": [{"name": "p", "values": [5]}], "min": 2})
    assert b'c:min val="2"' in kept


def test_compose_native_chart_block_and_edit(tmp_path):
    src = _path("A.hwpx")
    content = EX.extract(src)
    content["blocks"].append({"type": "chart", "kind": "bar", "title": "매출", "labels": LABELS, "series": [{"name": "a", "values": [1, 2, 3]}]})
    content["blocks"].append({"type": "chart", "kind": "pie", "labels": LABELS, "series": [{"name": "a", "values": [1, 2, 3]}], "as_picture": True})
    out = tmp_path / "c.hwpx"
    rep = CO.Composer(src).compose(content, out)
    assert rep["errors"] == []
    with zipfile.ZipFile(out) as z:
        parts = [n for n in z.namelist() if n.startswith("Chart/")]
        assert len(parts) == 1                                         # the as_picture chart is a picture, not a part
        sec = z.read("Contents/section0.xml").decode("utf-8")
        assert f'chartIDRef="{parts[0]}"' in sec
        assert not [n for n in z.namelist() if n == "Contents/content.hpf" and b"Chart/" in z.read(n)]   # Hancom lists none in the manifest
    assert VAL.validate(out) == ([], [])


def test_validator_flags_missing_chart_part(tmp_path):
    src = _path("A.hwpx")
    content = EX.extract(src)
    content["blocks"].append({"type": "chart", "kind": "bar", "labels": LABELS, "series": [{"name": "a", "values": [1, 2, 3]}]})
    out = tmp_path / "c.hwpx"
    CO.Composer(src).compose(content, out)
    broken = tmp_path / "b.hwpx"
    with zipfile.ZipFile(out) as zin, zipfile.ZipFile(broken, "w") as zout:
        for i in zin.infolist():
            if not i.filename.startswith("Chart/"):
                zout.writestr(i, zin.read(i.filename), compress_type=zipfile.ZIP_STORED if i.filename == "mimetype" else i.compress_type)
    errs, _ = VAL.validate(broken)
    assert any("chart refers to part" in e for e in errs)


HPX = _load("hwpx_parts", "hwpx_parts.py")
_NS = 'xmlns:hp="http://www.hancom.co.kr/hwpml/2011/paragraph"'


def _p(text):
    from lxml import etree
    return etree.fromstring(f'<hp:p {_NS}><hp:run charPrIDRef="0"><hp:t>{text}</hp:t></hp:run></hp:p>')


def _tbl(grid):
    """grid: {(r, c): (text, rowSpan, colSpan)} -> a table element."""
    from lxml import etree
    rows = {}
    for (r, c), (t, rs, cs) in sorted(grid.items()):
        rows.setdefault(r, []).append(
            f'<hp:tc><hp:subList><hp:p><hp:run charPrIDRef="0"><hp:t>{t}</hp:t></hp:run></hp:p></hp:subList>'
            f'<hp:cellAddr colAddr="{c}" rowAddr="{r}"/><hp:cellSpan colSpan="{cs}" rowSpan="{rs}"/></hp:tc>')
    xml = "".join(f"<hp:tr>{''.join(v)}</hp:tr>" for _, v in sorted(rows.items()))
    return etree.fromstring(f'<hp:p {_NS}><hp:run><hp:tbl>{xml}</hp:tbl></hp:run></hp:p>')


def test_choice_options_parsed_and_running_text_is_not_a_choice():
    pre, opts = HPX.choice_options("성별: □ 남  □ 여")
    assert pre == "성별" and [o for _, o in opts] == ["남", "여"]
    assert HPX.is_choice("(□ 동의 □ 미동의)") and HPX.choice_options("(□ 동의 □ 미동의)")[1][1][1] == "미동의"
    assert not HPX.is_choice("○ " + "가" * 40 + " ○ 다른 문장")                 # bullets of running text
    assert not HPX.is_choice("( ○ )  ( ○ )")                                     # marks without text


def test_choose_ticks_exact_option_and_clears_the_others():
    p = _p("□ 남  ☑ 여  □ 기타")
    q, n = HPX.choose_options(p, "남")
    assert n == 1 and HPX.own_text(p) == "☑ 남  □ 여  □ 기타"
    HPX.choose_options(p, ["여", "기타"])                                       # several answers
    assert HPX.own_text(p) == "□ 남  ☑ 여  ☑ 기타"
    r = _p("○ 예 ○ 아니오")
    HPX.choose_options(r, "아니")                                               # no exact option: a contained word still matches
    assert HPX.own_text(r) == "○ 예 ● 아니오"
    assert HPX.choose_options(_p("□ 남 □ 여"), "없음")[1] == 0


def test_labels_follow_merged_cells_and_skip_row_numbers_and_choices():
    t = _tbl({(0, 0): ("연락처", 2, 1), (0, 1): ("휴대전화", 1, 1), (0, 2): ("", 1, 1),
              (1, 1): ("이메일", 1, 1), (1, 2): ("", 1, 1),
              (2, 0): ("1", 1, 1), (2, 1): ("□ 남 □ 여", 1, 1), (2, 2): ("", 1, 1)})
    f = {x["id"]: x for x in HPX.table_fields([t])}
    assert f["f0.0.0.2"]["label"] == "휴대전화" and f["f0.0.1.2"]["label"] == "이메일"
    assert f["f0.0.2.1"]["choices"] == ["남", "여"]
    assert f["f0.0.2.2"]["label"] == ""             # neither the row number "1" nor the option cell is taken for a label


def test_chart_formulas_sort_top_share_growth():
    base = {"kind": "bar", "labels": ["가", "나", "다", "라", "마"], "series": [{"name": "s", "values": [50, 30, 10, 6, 4]}]}
    top = CM.prepare_data(dict(base, top=3, transform="share"))
    assert top["labels"] == ["가", "나", "다", "기타"] and top["series"][0]["values"] == [50.0, 30.0, 10.0, 10.0]
    g = CM.prepare_data({"labels": ["a", "b", "c"], "series": [{"name": "s", "values": [100, 120, 90]}], "transform": "growth"})
    assert g["series"][0]["values"] == [0.0, 20.0, -25.0]
    c = CM.prepare_data({"labels": ["a", "b"], "series": [{"name": "s", "values": [2, 3]}], "transform": "cumulative"})
    assert c["series"][0]["values"] == [2.0, 5.0]
    d = CM.prepare_data({"labels": ["a", "b", "c"], "series": [{"name": "s", "values": [3, 9, 5]}], "sort": "desc"})
    assert d["labels"] == ["b", "c", "a"]
    with pytest.raises(CM.ChartError):
        CM.prepare_data(dict(base, transform="magic"))


def test_chart_replicated_from_an_office_file(tmp_path):
    zf = tmp_path / "book.xlsx"
    inner = CM.build_chart({"kind": "line", "title": "원본", "labels": LABELS, "series": [{"name": "a", "values": [1, 2, 3]}]})
    inner = inner.replace(b"</c:chartSpace>", b'<c:externalData r:id="rId1"><c:autoUpdate val="0"/></c:externalData></c:chartSpace>')
    with zipfile.ZipFile(zf, "w") as z:
        z.writestr("xl/charts/chart1.xml", inner)
    assert CM.list_office_charts(zf) == [(0, "xl/charts/chart1.xml")]
    xml = CM.load_office_chart(zf, 0)
    assert b"externalData" not in xml and CM.read_chart(xml)["title"] == "원본"
    with pytest.raises(CM.ChartError):
        CM.load_office_chart(zf, 3)
    src = _path("A.hwpx")
    content = EX.extract(src)
    content["blocks"].append({"type": "chart", "from_file": str(zf), "chart": 0, "title": "복제", "labels": ["x", "y"], "series": [{"name": "n", "values": [4, 5]}]})
    out = tmp_path / "r.hwpx"
    rep = CO.Composer(src).compose(content, out)
    assert rep["errors"] == []
    with zipfile.ZipFile(out) as z:
        part = [n for n in z.namelist() if n.startswith("Chart/")][0]
        info = CM.read_chart(z.read(part))
    assert info["title"] == "복제" and info["categories"] == ["x", "y"] and info["kind"].startswith("lineChart")


def test_office_chart_without_cache_reads_the_workbook_cells(tmp_path):
    """A library-written xlsx chart holds only cell references; the values must come from the sheet."""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    chart = ('<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart><c:plotArea><c:barChart>'
             '<c:barDir val="col"/><c:grouping val="clustered"/><c:ser><c:idx val="0"/><c:order val="0"/>'
             '<c:tx><c:strRef><c:f>Sheet1!$B$1</c:f></c:strRef></c:tx>'
             '<c:cat><c:strRef><c:f>Sheet1!$A$2:$A$3</c:f></c:strRef></c:cat>'
             '<c:val><c:numRef><c:f>Sheet1!$B$2:$B$3</c:f></c:numRef></c:val></c:ser></c:barChart></c:plotArea></c:chart></c:chartSpace>')
    sheet = (f'<worksheet {ns}><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
             '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>10</v></c></row>'
             '<row r="3"><c r="A3" t="s"><v>3</v></c><c r="B3"><v>25.5</v></c></row></sheetData></worksheet>')
    strings = f'<sst {ns}>' + "".join(f"<si><t>{t}</t></si>" for t in ("구분", "매출", "상반기", "하반기")) + "</sst>"
    book = (f'<workbook {ns} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
            '<sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>')
    rels = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/></Relationships>')
    path = tmp_path / "plain.xlsx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/charts/chart1.xml", chart)
        z.writestr("xl/workbook.xml", book)
        z.writestr("xl/_rels/workbook.xml.rels", rels)
        z.writestr("xl/worksheets/sheet1.xml", sheet)
        z.writestr("xl/sharedStrings.xml", strings)
    info = CM.read_chart(CM.load_office_chart(path, 0))
    assert info["categories"] == ["상반기", "하반기"]
    assert info["series"][0]["name"] == "매출" and info["series"][0]["values"] == [10.0, 25.5]


def test_chart_replicated_from_a_hancom_file_keeps_size_and_takes_new_data(tmp_path):
    src = _path("A.hwpx")
    content = EX.extract(src)
    content["blocks"].append({"type": "chart", "kind": "bar", "labels": LABELS, "series": [{"name": "a", "values": [1, 2, 3]}], "width_mm": 100, "height_mm": 50})
    first = tmp_path / "first.hwpx"
    CO.Composer(src).compose(content, first)
    assert CM.list_office_charts(first) == [(0, "Chart/chart1.xml")]
    assert CM.source_size_mm(first, 0) == (100.0, 50.0)
    content = EX.extract(src)
    content["blocks"].append({"type": "chart", "from_file": str(first), "chart": 0})                    # exact copy, same size
    content["blocks"].append({"type": "chart", "from_file": str(first), "chart": 0, "labels": ["x"], "series": [{"name": "n", "values": [9]}]})
    out = tmp_path / "second.hwpx"
    rep = CO.Composer(src).compose(content, out)
    assert rep["errors"] == []
    assert [i for i, _ in CM.list_office_charts(out)] == [0, 1]
    assert CM.source_size_mm(out, 0) == (100.0, 50.0)
    assert CM.read_chart(zipfile.ZipFile(out).read("Chart/chart2.xml"))["series"][0]["values"] == [9.0]


def test_scatter_values_are_read():
    xml = ('<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"><c:chart><c:plotArea><c:scatterChart><c:ser>'
           '<c:xVal><c:numRef><c:numCache><c:pt idx="0"><c:v>1</c:v></c:pt><c:pt idx="1"><c:v>2</c:v></c:pt></c:numCache></c:numRef></c:xVal>'
           '<c:yVal><c:numRef><c:numCache><c:pt idx="0"><c:v>5</c:v></c:pt><c:pt idx="1"><c:v>7</c:v></c:pt></c:numCache></c:numRef></c:yVal>'
           '</c:ser></c:scatterChart></c:plotArea></c:chart></c:chartSpace>')
    info = CM.read_chart(xml.encode())
    assert info["series"][0]["values"] == [5.0, 7.0] and info["categories"] == ["1", "2"]


def test_heading_above_an_object_is_kept_with_it(tmp_path):
    import re
    src = _path("A.hwpx")
    content = EX.extract(src)
    content["blocks"] += [{"type": "heading", "text": "차트 소제목"},
                          {"type": "chart", "kind": "bar", "labels": LABELS, "series": [{"name": "a", "values": [1, 2, 3]}]},
                          {"type": "heading", "text": "글만 있는 소제목"}, {"type": "bullet", "text": "본문"}]
    out = tmp_path / "k.hwpx"
    rep = CO.Composer(src).compose(content, out)
    assert rep["errors"] == []
    z = zipfile.ZipFile(out)
    head, sec = z.read("Contents/header.xml").decode("utf-8"), z.read("Contents/section0.xml").decode("utf-8")
    before = zipfile.ZipFile(src).read("Contents/header.xml").decode("utf-8")
    assert head.count("<hh:paraPr ") == before.count("<hh:paraPr ") + 1                      # one twin, added once
    new_id = re.findall(r'<hh:paraPr id="(\d+)"', head)[-1]
    twin = re.search(r'<hh:paraPr id="%s".*?</hh:paraPr>' % new_id, head, re.S).group(0)
    assert 'keepWithNext="1"' in twin
    pars = re.findall(r'<hp:p [^>]*paraPrIDRef="(\d+)"[^>]*>(?:(?!</hp:p>).)*?(차트 소제목|글만 있는 소제목)', sec)
    assert dict((t, i) for i, t in pars)["차트 소제목"] == new_id and dict((t, i) for i, t in pars)["글만 있는 소제목"] != new_id
    content["keep_heading_with_next"] = False
    out2 = tmp_path / "k2.hwpx"
    CO.Composer(src).compose(content, out2)
    assert zipfile.ZipFile(out2).read("Contents/header.xml").decode("utf-8") == before
    assert VAL.validate(out) == ([], [])


def test_printed_page_numbers_win_over_the_pdf_index(tmp_path):
    """Numbering that restarts after the front matter: the list must show what is printed on the page."""
    import importlib.util
    import pymupdf
    spec = importlib.util.spec_from_file_location("update_toc", SCRIPTS / "update-toc.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    doc = pymupdf.open()
    for folio in (None, None, None, "- 1 -", "- 2 -", None, "- 4 -", "- 5 -"):
        pg = doc.new_page()
        pg.insert_text((72, 300), "body")
        if folio:
            pg.insert_text((290, pg.rect.height - 40), folio)
    pdf = tmp_path / "n.pdf"
    doc.save(pdf)
    printed = m.printed_numbers(str(pdf))
    assert printed == {3: 1, 4: 2, 6: 4, 7: 5}
    assert [m.number_of_page(i, printed, 1) for i in (3, 5, 7)] == [1, 3, 5]
    assert m.number_of_page(2, {}, 7) == 9                       # no printed numbers at all: first_page + index


def test_list_of_tables_is_rebuilt_trimmed_and_numbered(tmp_path):
    """Table-shaped list of tables: refilled in old-number order, blank rows and the emptied continuation table removed,
    the host paragraph's line cache dropped (a stale one makes Hancom refuse the file)."""
    from lxml import etree
    import hwpx_parts as P
    src = _path("T-transport.hwpx")
    seed = tmp_path / "seed.hwpx"
    table = lambda first, n: {"type": "table", "header_rows": 1, "rows": [["표목차", "", ""]] + [[f"표 {i}", f"옛 제목 {i}", f"{i}."] for i in range(first, first + n)]}
    CO.Composer(src).compose({"keep_first": 21, "toc": False, "caption_lists": False, "blocks": [table(1, 4), table(5, 4)]}, seed)
    comp = CO.Composer(seed)
    found = comp.caption_list_tables(len(comp.tops))
    assert [sum(map(len, r.values())) for _, _, r in found] == [4, 4]
    keep = len(comp.tops)
    out = tmp_path / "out.hwpx"
    rep = comp.compose({"keep_first": keep, "toc": False, "blocks": [
        {"type": "table", "caption": "<표 1> 새 표 하나", "rows": [["a", "b"], ["1", "2"]]},
        {"type": "table", "caption": "새 표 둘", "rows": [["a", "b"], ["1", "2"]]}]}, out)
    assert any("list of 표 rebuilt: 2 entries" in w for w in rep["warnings"])
    comp2 = CO.Composer(out)
    left = comp2.caption_list_tables(len(comp2.tops))
    assert len(left) == 1                                         # the emptied continuation table is gone
    _, tbl, rows = left[0]
    trs = P.kids(tbl, "tr")
    texts = [[P.cell_own_text(c).strip() for c in P.kids(tr, "tc")] for tr in trs]
    assert texts[1:] == [["표 1", "새 표 하나", "0."], ["표 2", "새 표 둘", "0."]] and tbl.get("rowCnt") == "3"
    assert [int(P.kid(P.kids(tr, "tc")[0], "cellAddr").get("rowAddr")) for tr in trs] == [0, 1, 2]
    host = tbl
    while P.ln(host) != "p":
        host = host.getparent()
    assert P.kid(host, "linesegarray") is None


def _divider_paragraph(items=("1. 옛 절", "2. 옛 절 둘")):
    from lxml import etree
    HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
    para = lambda t: f"<hp:p id='1'><hp:run charPrIDRef='0'><hp:t>{t}</hp:t></hp:run></hp:p>"
    cell = lambda r, paras: (f"<hp:tc><hp:subList>{''.join(map(para, paras))}</hp:subList><hp:cellAddr colAddr='0' rowAddr='{r}'/>"
                             "<hp:cellSpan colSpan='1' rowSpan='1'/></hp:tc>")
    xml = (f"<hp:p xmlns:hp='{HP}' id='9' pageBreak='1'><hp:run charPrIDRef='0'><hp:tbl id='5'>"
           f"<hp:tr>{cell(0, ['제1장'])}</hp:tr><hp:tr>{cell(1, ['옛 장 이름', ''])}</hp:tr><hp:tr>{cell(2, ['', *items])}</hp:tr>"
           "</hp:tbl></hp:run><hp:linesegarray/></hp:p>")
    return etree.fromstring(xml)


def test_chapter_divider_is_recognised_and_rewritten():
    import chapters as CH
    m = CH.Chapters.__new__(CH.Chapters)
    top = _divider_paragraph()
    assert m.read_divider(top)["items"] == 2
    m.item_sample = None
    m.plan = [{"name": "첫 장", "sections": []}, {"name": "새 장", "sections": ["가", "나", "다"]}]
    m.fill_divider(top, 2)
    lines = [CH.line_of(p) for p in top.iter("{http://www.hancom.co.kr/hwpml/2011/paragraph}p")][1:]
    assert lines == ["제2장", "새 장", "", "", "1. 가", "2. 나", "3. 다"]


def test_heading_text_ignores_the_header_carried_by_the_first_paragraph():
    from lxml import etree
    import chapters as CH
    HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
    p = etree.fromstring(f"<hp:p xmlns:hp='{HP}'><hp:run><hp:ctrl><hp:header><hp:subList><hp:p><hp:run><hp:t>머리말</hp:t></hp:run></hp:p>"
                         "</hp:subList></hp:header></hp:ctrl><hp:t>옛 제목</hp:t></hp:run></hp:p>")
    CH.put_line(p, "새 제목")
    assert CH.line_of(p) == "새 제목" and "머리말" in CH.text_of(p)


def test_typed_numbers_are_removed_but_years_stay():
    import chapters as CH
    m = CH.Chapters.__new__(CH.Chapters)
    m.formats = {0: "제^1장", 1: "^2.", 2: "^3)"}
    strip = lambda level, t: m.number_pattern(level).sub("", t, count=1)
    assert strip(0, "제1장 조사 설계") == "조사 설계" and strip(0, "제 2 장  분석") == "분석"
    assert strip(1, "3. 방문 동기") == "방문 동기" and strip(2, "1) 세부") == "세부"
    assert strip(1, "2024. 계획") == "2024. 계획" and strip(2, "2024년 결과") == "2024년 결과"


def test_outline_headings_replace_the_templates_opening_heading(tmp_path):
    from lxml import etree
    import chapters as CH
    src = _path("test-doc.hwpx")
    comp = CO.Composer(src)
    found = CH.Chapters(comp)
    assert found.active
    out = tmp_path / "o.hwpx"
    comp.compose({"keep_heading_with_next": False,
                  "blocks": [{"type": "heading", "level": 1, "text": "새 첫 제목"}, {"type": "heading", "level": 2, "text": "새 둘째"}]}, out)
    HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
    root = etree.fromstring(zipfile.ZipFile(out).read("Contents/section0.xml"))
    heads = [(found.props.get(p.get("paraPrIDRef")), CH.line_of(p)) for p in root if p.tag == HP + "p" and CH.line_of(p).strip()]
    assert heads == [(0, "새 첫 제목"), (1, "새 둘째")]
    assert len(list(root.iter(HP + "secPr"))) == 1


_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"


def _runs_para(*runs):
    from lxml import etree
    inner = "".join(f"<hp:run charPrIDRef='{c}'>{x if x.startswith('<') else '<hp:t>' + x + '</hp:t>'}</hp:run>" for c, x in runs)
    return etree.fromstring(f"<hp:p xmlns:hp='{_HP}' id='1' paraPrIDRef='0'>{inner}<hp:linesegarray/></hp:p>")


def _run_texts(p):
    return [(r.get("charPrIDRef"), "".join(t.text or "" for t in r if t.tag.endswith("}t"))) for r in p if r.tag.endswith("}run")]


def test_front_rewrite_keeps_each_word_in_its_run():
    """A phrase split over differently styled runs is replaced; untouched words keep their own run."""
    import front_matter as F
    p = _runs_para(("21", "  이 보고서를 2024 박물관 조사 최종보고서로 "), ("22", "제출합니다."))
    F.rewrite(p, F.line_text(p).replace("2024 박물관 조사", "2026 도서관 이용자 조사"), [], "x")
    assert _run_texts(p) == [("21", "  이 보고서를 2026 도서관 이용자 조사 최종보고서로 "), ("22", "제출합니다.")]
    p = _runs_para(("1", "2024년 "), ("2", "지역문화"), ("3", " 보고서"))
    F.rewrite(p, "2026년 시립도서관 보고서", [], "x")
    assert _run_texts(p) == [("1", "2026년 "), ("2", "시립도서관"), ("3", " 보고서")]


def test_front_rewrite_keeps_inline_objects():
    import front_matter as F
    p = _runs_para(("7", "<hp:t>공식 : </hp:t><hp:equation/><hp:t> 끝</hp:t>"))
    assert F.line_text(p) == "공식 : {{개체1}} 끝"
    F.rewrite(p, "산식 = {{개체1}} 임", [], "x")
    assert F.line_text(p) == "산식 = {{개체1}} 임"
    warnings = []
    F.rewrite(p, "개체 표시를 뺀 글", warnings, "x")
    assert warnings and any(e.tag.endswith("}equation") for e in p.iter())


def test_front_tight_line_uses_the_cells_one_line_option():
    from lxml import etree
    import front_matter as F
    xml = (f"<hp:tc xmlns:hp='{_HP}'><hp:subList lineWrap='BREAK'><hp:p id='1'><hp:run charPrIDRef='30'><hp:t>○○진흥원</hp:t></hp:run>"
           "<hp:linesegarray><hp:lineseg vertpos='0' vertsize='1500' horzsize='9200'/></hp:linesegarray></hp:p></hp:subList></hp:tc>")
    for new, expected in (("가람시립도서관", "SQUEEZE"), ("짧은 이름", "BREAK"), ("칸에 도저히 들어갈 수 없을 만큼 아주 긴 기관 이름", "BREAK")):
        tc, warnings = etree.fromstring(xml), []
        F.rewrite(tc[0][0], new, warnings, "x", {"30": (1500, 0.95, -0.05)})
        assert tc[0].get("lineWrap") == expected, new
        assert bool(warnings) == (new != "짧은 이름")


def test_front_lines_and_section_level_list_round_trip(tmp_path):
    """Lines written straight into a section: a list that changes length must still be saved byte-safely and validate."""
    import front_matter as F
    src = _path("T-transport.hwpx")
    seed = tmp_path / "seed.hwpx"
    CO.Composer(src).compose({"keep_first": 21, "toc": False, "blocks": [{"type": "bullet", "text": f"옛 항목 {i}"} for i in range(1, 4)]
                              + [{"type": "bullet", "text": "남는 문장"}]}, seed)
    comp = CO.Composer(seed)
    keep = len(comp.tops)
    lines = F.for_template(comp.doc, comp.sec_name, keep)
    ids = {F.line_text(p).strip().split(" ", 1)[-1]: i for i, _, p in lines}
    first = next(i for i, _, p in lines if "옛 항목 1" in F.line_text(p))
    last = next(i for i, _, p in lines if "옛 항목 3" in F.line_text(p))
    out = tmp_path / "out.hwpx"
    rep = comp.compose({"keep_first": keep, "toc": False, "blocks": [],
                        "front": {"lists": [{"from": first, "to": last, "items": [f"새 항목 {i}" for i in range(1, 6)]}],
                                  "replace": {"남는 문장": "바뀐 문장"}}}, out)
    assert ids and not rep["errors"], rep
    comp2 = CO.Composer(out)
    texts = [F.line_text(p) for _, _, p in F.for_template(comp2.doc, comp2.sec_name, len(comp2.tops))]
    assert sum("새 항목" in t for t in texts) == 5 and not any("옛 항목" in t for t in texts) and any("바뀐 문장" in t for t in texts)


def test_front_report_lists_wording_that_was_left(tmp_path):
    import front_matter as F
    lines = [("F0.0", "s", _runs_para(("1", "옛 사업명"))), ("F0.1", "s", _runs_para(("1", "옛 기관"))),
             ("F0.2", "s", _runs_para(("1", "제출문"))), ("F0.3", "s", _runs_para(("1", "그대로 둘 줄")))]
    warnings = []
    _, _, left = F.apply(lines, {"lines": {"F0.0": "새 사업명"}, "keep": ["F0.3"]}, warnings)
    assert left == [{"id": "F0.1", "text": "옛 기관"}] and not warnings


def test_untouched_content_is_copied_and_new_values_change_only_their_places(tmp_path):
    """The learned form: an unchanged round trip is the same document; a new bullet and cell value change only those paragraphs."""
    import importlib.util
    from lxml import etree
    spec = importlib.util.spec_from_file_location("extract_content", SCRIPTS / "extract-content.py")
    ex = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ex)
    src = _path("T-transport.hwpx")
    c = ex.extract(src)
    out = tmp_path / "same.hwpx"
    CO.Composer(src).compose(c, out)
    HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"

    def load(f):
        root = etree.fromstring(zipfile.ZipFile(f).read("Contents/section0.xml"))
        for x in list(root.iter(HP + "linesegarray")):
            x.getparent().remove(x)
        return [etree.tostring(p, method="c14n", exclusive=True) for p in root], root

    assert load(out)[0] == load(src)[0]
    c = ex.extract(src)
    bi = next(i for i, b in enumerate(c["blocks"]) if b["type"] == "bullet" and len(b["text"]) > 20)
    ti = next(i for i, b in enumerate(c["blocks"]) if b["type"] == "table" and len(b["rows"]) > 2)
    c["blocks"][bi]["text"] = "새 문장으로 바꾼 글머리"
    row, col = next((r, k) for r, line in enumerate(c["blocks"][ti]["rows"]) for k, v in enumerate(line) if r and v.strip() and chr(10) not in v)
    c["blocks"][ti]["rows"][row][col] = "98.7"
    out2 = tmp_path / "new.hwpx"
    CO.Composer(src).compose(c, out2)
    (a, ra), (b, rb) = load(src), load(out2)
    assert len(a) == len(b)
    assert [i for i, (x, y) in enumerate(zip(a, b)) if x != y] == sorted([c["blocks"][bi]["source"], c["blocks"][ti]["source"]])
    shape = lambda r: [(e.tag, sorted(e.attrib.items())) for e in r.iter() if e.tag != HP + "t"]
    assert shape(ra) == shape(rb)


def test_pour_learns_formats_and_builds_like_blocks(tmp_path):
    """pour.py on a real report: every content kind gets a template format, compose has no errors, nothing new in header.xml."""
    import json, subprocess, sys
    src = _path("A.hwpx")
    md = tmp_path / "c.md"
    md.write_text("## Ⅰ. 새 절\n\n### 1. 새 제목\n\n- **머리말**: 첫 글머리[^1]\n  - 둘째 단계\n\n"
                  "**표 1 | 시험 표**\n\n(단위 : %)\n\n| 구분 | 2025 | 2026 |\n|---|---:|---:|\n| 가 | 1.0 | 2.0 |\n| 합계 | 3.0 | 4.0 |\n\n"
                  "주: 시험 주석\n\n[^1]: 각주 글\n", encoding="utf-8")
    out = tmp_path / "o.hwpx"
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "pour.py"), str(src), str(md), str(tmp_path / "w"),
                        "--replace-body", "--compose", str(out)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    rep = json.loads(r.stdout)
    assert rep["compose"]["errors"] == [] and rep["not_placed"] == 0
    a, b = zipfile.ZipFile(src), zipfile.ZipFile(out)
    body = b.read("Contents/section0.xml").decode("utf-8")
    assert "새 제목" in body and "시험 표" in body and "3.0" in body
    import re
    count = lambda z, tag: len(re.findall(r"<hh:%s " % tag, z.read("Contents/header.xml").decode("utf-8")))
    for tag in ("charPr", "paraPr", "style", "borderFill"):
        assert count(b, tag) <= count(a, tag) + (1 if tag == "paraPr" else 0)      # keep-with-next twin at most


def test_data_chart_palette_and_panels(tmp_path):
    """data_chart.py: one value column -> bar, rows adding to 100 -> stacked100, a repeated label column -> two panels."""
    DC = _load("data_chart", "data_chart.py")
    style = dict(DC.DEFAULT, font_file=None)
    one = [["구분", "증감률(%)"], ["가", "3.4"], ["나", "-0.4"], ["53개 지역 합계", "2.4"], ["전국", "2.0"]]
    assert DC.draw(one, str(tmp_path / "a.png"), style) == "bar"
    assert DC.summary_start([r[0] for r in one[1:]]) == 2
    share = [["구분", "무박", "1박", "2박"], ["가", "90", "6", "4"], ["나", "80", "15", "5"]]
    assert DC.draw(share, str(tmp_path / "b.png"), style) == "stacked100"
    pair = [["구분", "내국인", "구분", "외국인"], ["가", "1", "다", "3"], ["나", "2", "라", "4"]]
    ps = DC.panels(pair)
    assert len(ps) == 2 and ps[1][1] == ["다", "라"]


def test_legend_line_parts():
    """The document legend: a borderless filled square per series and a centred paraPr the header already has."""
    from lxml import etree
    LB = _load("like_blocks", "like_blocks.py")
    r = etree.fromstring(LB.legend_rect("123", "9cc4e4", 560))
    assert r.find(".//{%s}winBrush" % LB.HC).get("faceColor") == "#9CC4E4"
    assert r.find("{%s}pos" % LB.HP).get("treatAsChar") == "1" and r.find("{%s}lineShape" % LB.HP).get("style") == "NONE"
    head = ('<hh:head xmlns:hh="%s" xmlns:hc="%s"><hh:refList><hh:paraProperties>'
            '<hh:paraPr id="1"><hh:align horizontal="CENTER"/><hh:heading type="OUTLINE" idRef="0" level="0"/></hh:paraPr>'
            '<hh:paraPr id="2"><hh:align horizontal="CENTER"/><hh:heading type="NONE"/><hh:margin><hc:left value="400"/></hh:margin></hh:paraPr>'
            '<hh:paraPr id="3"><hh:align horizontal="CENTER"/><hh:heading type="NONE"/><hh:lineSpacing type="PERCENT" value="160"/></hh:paraPr>'
            '<hh:paraPr id="4"><hh:align horizontal="CENTER"/><hh:heading type="NONE"/><hh:lineSpacing type="PERCENT" value="130"/></hh:paraPr>'
            '</hh:paraProperties></hh:refList></hh:head>') % (LB.HH, LB.HC)
    h = LB.Header(head.encode("utf-8"))
    assert h.centered_para() == "4" and h.centered_para({"3"}) == "3"


def test_native_chart_spec_and_excel_export(tmp_path):
    """data_chart.native_spec keeps the data's decimals and highlights the total; export-xlsx.py writes data + Excel charts."""
    import json, subprocess, sys
    DC = _load("data_chart", "data_chart.py")
    CM = _load("chart_ml", "chart_ml.py")
    rows = [["구분", "증감률(%)"], ["가", "0.38"], ["나", "-0.04"], ["53개 지역 합계", "0.10"], ["전국", "0.05"]]
    spec, kind = DC.native_spec(rows, dict(DC.DEFAULT))
    assert kind == "bar" and spec["format"].startswith("+0.00") and spec["point_colors"][2] == DC.DEFAULT["accent"]
    xml = CM.build_chart(spec).decode("utf-8")
    assert xml.count("<c:dPt>") == 4 and 'c:delete val="1"' in xml
    # names: axis labels off, a helper line series shows them (Hangul never tilts data labels); fixed axis limits make room
    assert 'tickLblPos val="none"' in xml and CM.NAMES_SERIES in xml and '<c:showCatName val="1"/>' in xml and "<c:min val=" in xml
    assert "<c:legend>" not in xml
    # two series: no chart legend (Hangul paints keys in theme colours); names wrapped and padded to look centred
    rows2 = [["구분", "지역 주민", "외지인"], ["53개 지역 합계(중복 제외)", "2.7", "1.6"], ["소릿길", "1.5", "-0.9"]]
    spec2, kind2 = DC.native_spec(rows2, dict(DC.DEFAULT, font_file=None))
    assert kind2 == "grouped" and spec2["legend"] == "outside" and spec2["labels"][0] == DC.wrap("53개 지역 합계(중복 제외)")
    assert "<c:legend>" not in CM.build_chart(spec2).decode("utf-8")
    font = next((p for p in __import__("glob").glob("C:/Windows/Fonts/malgun.ttf")), None)
    if font:
        lines = DC.centre_lines("가야" + chr(10) + "문명의 길", font).split(chr(10))
        assert lines[0].startswith(" ") and lines[0].strip() == "가야" and lines[1] == "문명의 길"
    csvf = tmp_path / "f.csv"
    csvf.write_text("\n".join(",".join(r) for r in rows), encoding="utf-8")
    content = {"blocks": [{"type": "paragraph", "like": 1, "text": "그림 1 | 시험"}, {"type": "picture", "like": 2, "src": "x.png", "data": str(csvf)},
                          {"type": "paragraph", "like": 3, "text": "표 1 | 시험 표"}, {"type": "table", "like": 4, "rows": [["구분", "값"], ["가", "1,234.5"]]}]}
    cj = tmp_path / "content.json"
    cj.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "o.xlsx"
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "export-xlsx.py"), str(cj), str(out)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr
    rep = json.loads(r.stdout)
    assert rep["figures"] == 1 and rep["charts"] == 1 and rep["tables"] == 1
    import openpyxl
    wb = openpyxl.load_workbook(out)
    assert wb["표1"]["B4"].value == 1234.5 and wb["표1"]["B4"].number_format == "#,##0.0"


# ---------------------------------------------------------------- found on an unseen survey report (2026-12-09)
def test_contents_ignore_running_header_and_repeated_titles(tmp_path):
    """A page header that repeats the chapter names on every page is not a heading; a divider that holds one of those
    names alone still counts."""
    m = _load("update_toc", "update-toc.py")
    head = ["제1장.조사개요", "제2장.결과요약", "첨부.설문지"]
    lines = [["목차"], head + ["가"], head + ["나"], head + ["다"], ["첨부.설문지"], head + ["끝"]]
    out = m.drop_running(lines)
    assert out[1] == ["가"] and out[4] == ["첨부.설문지"] and out[5] == ["끝"]


def test_palette_keeps_template_series_colours():
    from PIL import Image, ImageDraw
    DC = _load("data_chart", "data_chart.py")
    im = Image.new("RGB", (300, 100), "white")
    d = ImageDraw.Draw(im)
    for k, c in enumerate([(44, 76, 156), (108, 148, 212), (172, 188, 228), (44, 124, 124)]):
        d.rectangle([k * 70, 10, k * 70 + 60, 90], fill=c)
    st = DC.palette_from_images([im])
    assert st["series"][:4] == ["#2C4C9C", "#6C94D4", "#ACBCE4", "#2C7C7C"]
    one = Image.new("RGB", (300, 100), "white")
    ImageDraw.Draw(one).rectangle([10, 10, 200, 90], fill=(44, 76, 156))
    assert "series" not in DC.palette_from_images([one])          # one hue: shades as before
    cols = DC.stack_colours(st, 3, ["철도", "버스", "기타"])
    assert cols[:2] == ["#2C4C9C", "#6C94D4"] and cols[2] == st["neutral"]


def test_chart_text_size_learned_and_kept_on_the_page(tmp_path):
    """The template's chart text size is measured from its chart pictures at their size on the page; a chart drawn
    with it at that width measures the same. Long legends wrap inside the picture. A family name finds the regular
    face, not a bold or light one."""
    import glob
    from PIL import Image
    DC = _load("data_chart", "data_chart.py")
    font = next(iter(glob.glob("C:/Windows/Fonts/malgun.ttf")), None)
    if not font:
        pytest.skip("needs Malgun Gothic")
    assert DC.font_file("맑은 고딕").lower().endswith("malgun.ttf")
    names = ["철도", "광역버스(M버스 포함)", "일반 시내·좌석버스", "승용차", "회사·학교 통근버스", "기타"]
    rows = [["구분"] + names] + [[f"항목{i}", "50", "10", "10", "15", "10", "5"] for i in range(8)]
    for pt in (8.0, 10.0):
        style = dict(DC.DEFAULT, font_file=font, text_pt=pt)
        png = tmp_path / f"c{pt}.png"
        assert DC.draw(rows, str(png), style, width_in=6.0, max_h_in=4.5) == "stacked100"
        im = Image.open(png)
        assert abs(DC.text_size([(im, 6.0 * 7200)], font) - pt) <= 0.5
        g = im.convert("L")
        w, h = g.size
        edge = [g.getpixel((x, y)) for x in (0, 1, w - 2, w - 1) for y in range(h)]
        assert min(edge) > 200                     # nothing (legend text) cut at the picture's sides


def test_series_follow_the_template_legend():
    """Series the template's chart legend names (even in longer words) take that legend's order and key colours;
    stacked shares with other names take the keys of a legend with as many entries; else the data's order."""
    DC = _load("data_chart", "data_chart.py")
    legend = [{"label": t, "colour": c} for t, c in [("철도", "#284E9E"), ("승용차", "#5F86C9"), ("시내•좌석버스", "#9DB6E0"),
                                                       ("광역버스", "#2C7F7D"), ("통근버스", "#79B8B3"), ("기타", "#C4C8CD")]]
    seq = [{"label": t, "colour": c} for t, c in [("30분 미만", "#D5DFF1"), ("30분~1시간 미만", "#A9BEE3"),
                                                   ("1시간~1시간 30분 미만", "#6F92D0"), ("1시간 30분~2시간 미만", "#3C64B1"),
                                                   ("2시간 이상", "#1E3F7E")]]
    style = dict(DC.DEFAULT, legends=[legend, seq])
    names = ["철도", "광역버스(M버스 포함)", "일반 시내·좌석버스", "승용차", "회사·학교 통근버스", "기타"]
    order, cols = DC.like_legend(style, names)
    assert [names[i] for i in order] == ["철도", "승용차", "일반 시내·좌석버스", "광역버스(M버스 포함)", "회사·학교 통근버스", "기타"]
    assert cols == [e["colour"] for e in legend]
    times = ["2시간 이상", "1시간 30분~2시간 미만", "30분 미만", "1시간~1시간 30분 미만", "30분~1시간 미만"]
    order, cols = DC.like_legend(style, times)
    assert [times[i] for i in order] == [e["label"] for e in seq] and cols == [e["colour"] for e in seq]
    other = ["매우 그렇다", "그렇다", "보통", "아니다", "전혀 아니다"]
    assert DC.like_legend(style, other) is None
    assert DC.like_legend(style, other, by_position=True) == ([0, 1, 2, 3, 4], [e["colour"] for e in seq])
    series = [(n, [1.0]) for n in other[:2]]
    assert DC.series_look(style, "grouped", series) == (series, DC.group_colours(style, 2))
    assert DC.on_dark("#5F86C9") and DC.on_dark("#2C7F7D") and not DC.on_dark("#9DB6E0")   # white on mid blue


def test_template_chart_legend_read_back(tmp_path):
    """A chart's legend is read back from its picture (Windows OCR): labels in reading order with their key colours."""
    from PIL import Image
    DC = _load("data_chart", "data_chart.py")
    font = "C:/Windows/Fonts/malgun.ttf"
    if not Path(font).exists():
        pytest.skip("needs Malgun Gothic")
    names = ["철도", "승용차", "시내·좌석버스", "광역버스", "기타"]
    cols = ["#284E9E", "#5F86C9", "#9DB6E0", "#2C7F7D", "#C4C8CD"]
    style = dict(DC.DEFAULT, font_file=font, text_pt=9.5, legends=[[{"label": n, "colour": c} for n, c in zip(names, cols)]])
    rows = [["구분"] + names] + [[f"항목{i}", "50", "20", "15", "10", "5"] for i in range(5)]
    png = tmp_path / "c.png"
    DC.draw(rows, str(png), style, width_in=6.0)
    if not DC.ocr_words([str(png)]).get(str(png)):
        pytest.skip("Windows OCR with a Korean recognizer is not available")
    legs = DC.chart_legends([Image.open(png)])
    assert len(legs) == 1 and len(legs[0]) == len(names)
    for e, c in zip(legs[0], cols):
        assert max(abs(int(e["colour"][i:i + 2], 16) - int(c[i:i + 2], 16)) for i in (1, 3, 5)) <= 8
    shuffled = [names[i] for i in (3, 0, 4, 2, 1)]            # OCR slips (승용자) still name the same series
    order, got = DC.like_legend({"legends": legs}, shuffled)
    assert [shuffled[i] for i in order] == names and got == [e["colour"] for e in legs[0]]


def _fmt(i, kind, like, sample="", after=("start",)):
    return {"id": f"F{i}", "kind": kind, "level": 1 if kind in ("heading", "bullet") else None, "paragraphs": [like],
            "after": {a: 1 for a in after}, "page_break": False, "look": ["0", str(i)], "prefix": "", "sample": sample,
            "like": like, "region_rank": 0}


def test_plan_question_band_caption_and_unit_under_figure():
    """A figure box with a question band takes the line written above the figure; a unit line written under the figure
    belongs to that figure, not to the table further down."""
    P = _load("pour", "pour.py")
    L = {"formats": [_fmt(0, "body", 1, "본문", ("start", "figure", "body", "label")),
                     _fmt(1, "figure", 2, "Q1. 질문입니다?", ("body", "start")),
                     _fmt(2, "label", 3, "[특성표]", ("figure",)),
                     _fmt(3, "table", 4, "표", ("label",))],
         "spacing": {}, "spacing_before": {}}
    blocks = [{"k": "body", "text": "Q2. 새 질문?", "line": 1}, {"k": "figure", "src": "x.png", "line": 3},
              {"k": "unit", "text": "(단위: %, base = 696명)", "line": 5}, {"k": "label", "text": "[특성표]", "line": 7},
              {"k": "unit", "text": "(단위: %)", "line": 9}, {"k": "table", "rows": [["a", "b"], ["c", "1"]], "line": 11}]
    out, report = P.plan(L, blocks, {}, charts={"mode": "keep"})
    fig = next(b for b in out if b["type"] == "picture")
    tbl = next(b for b in out if b["type"] == "table")
    assert fig["caption"] == "Q2. 새 질문?" and fig["unit"] == "(단위: %, base = 696명)" and tbl["unit"] == "(단위: %)"
    assert not any(b.get("text") == "Q2. 새 질문?" for b in out)


def test_boxed_section_number_goes_to_its_own_cell():
    from lxml import etree
    LB = _load("like_blocks", "like_blocks.py")
    HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"
    xml = (f'<hp:p xmlns:hp="{HP}"><hp:run charPrIDRef="1"><hp:tbl><hp:tr>'
           f'<hp:tc><hp:subList><hp:p><hp:run charPrIDRef="2"><hp:t>Ⅰ. </hp:t></hp:run></hp:p></hp:subList></hp:tc>'
           f'<hp:tc><hp:subList><hp:p><hp:run charPrIDRef="3"><hp:t> 출퇴근 실태</hp:t></hp:run></hp:p></hp:subList></hp:tc>'
           f'</hp:tr></hp:tbl></hp:run></hp:p>')
    p = etree.fromstring(xml)
    lb = LB.Builder.__new__(LB.Builder)
    lb.box_text(p, "Ⅲ. 새 절 제목", 0)
    assert ["".join(x.itertext()) for x in p.iter(f"{{{HP}}}t")] == ["Ⅲ. ", " 새 절 제목"]


def test_prompt_allow_list_names_only_this_runs_files(tmp_path, monkeypatch):
    pytest.importorskip("win32com")
    H = _load("hancom_finalize_t", "hancom_finalize.py")
    H.ALLOW_LIST = str(tmp_path / "allow.txt")
    assert H.permit(str(tmp_path / "out.hwpx")) == str(tmp_path / "out.hwpx")
    assert (tmp_path / "allow.txt").read_text(encoding="utf-8").splitlines() == [str(tmp_path / "out.hwpx")]


HPNS = "http://www.hancom.co.kr/hwpml/2011/paragraph"


def _toc_para(title, page, char="1"):
    return (f'<hp:p xmlns:hp="{HPNS}" paraPrIDRef="7"><hp:run charPrIDRef="{char}"><hp:t>{title}<hp:tab width="100" leader="3" type="2"/>'
            f' {page}</hp:t></hp:run></hp:p>')


class _Comp:
    def __init__(self):
        self.n, self.dirty = 100, []

    def fresh(self):
        self.n += 1
        return str(self.n)

    def mark_dirty(self, el):
        self.dirty.append(el)


def test_contents_entries_inserted_after_anchor_with_level_look():
    from lxml import etree
    LB = _load("like_blocks", "like_blocks.py")
    sub = etree.fromstring(f'<hp:subList xmlns:hp="{HPNS}">' + _toc_para(" Ⅰ. 가", 3, "9") + _toc_para("   1. 나", 4)
                           + _toc_para(" Ⅱ. 다", 8, "9") + '</hp:subList>')
    e = sub.findall(f"{{{HPNS}}}p")
    w = []
    LB.insert_toc_entries(_Comp(), e[1], [(e[0], "Ⅲ. 새 절"), (e[1], "1. 새 항목")], w)
    got = [(LB.toc_entry_title(p), p.find(f"{{{HPNS}}}run").get("charPrIDRef")) for p in sub.findall(f"{{{HPNS}}}p")]
    assert got == [("Ⅰ. 가", "9"), ("1. 나", "1"), ("Ⅲ. 새 절", "9"), ("1. 새 항목", "1"), ("Ⅱ. 다", "9")]
    texts = ["".join(p.itertext()) for p in sub.findall(f"{{{HPNS}}}p")]
    assert texts[2].startswith(" Ⅲ.") and texts[3].startswith("   1.") and texts[2].endswith(" 0")


def test_anchor_text_found_twice_must_be_picked(tmp_path):
    P = _load("pour", "pour.py")
    blocks = [{"type": "heading", "text": "Ⅱ. 정책"}, {"type": "bullet", "text": "가"}, {"type": "heading", "text": "Ⅱ. 정책"}]
    with pytest.raises(SystemExit) as ex:
        P.anchor(blocks, "before", "Ⅱ. 정책", [])
    assert "@1..@2" in str(ex.value)
    assert P.anchor(blocks, "before", "Ⅱ. 정책@2", []) == 2
    assert P.anchor(blocks, "after", "Ⅱ. 정책@1", []) == 1


def test_contents_additions_follow_the_body_order():
    from lxml import etree
    P = _load("pour", "pour.py")
    front = etree.fromstring(f'<hp:p xmlns:hp="{HPNS}"><hp:run><hp:tbl><hp:tr><hp:tc><hp:subList>'
                             + "".join(_toc_para(t, n) for t, n in ((" Ⅰ. 가", 3), ("   1. 나", 3), (" Ⅱ. 다", 8)))
                             + '</hp:subList></hp:tc></hp:tr></hp:tbl></hp:run></hp:p>')
    body = [etree.fromstring(f'<hp:p xmlns:hp="{HPNS}"><hp:run><hp:t>{t}</hp:t></hp:run></hp:p>') for t in ("Ⅰ. 가", "1. 나", "Ⅱ. 다")]
    tops = [front] + body
    L = {"keep_first": 1, "formats": [_fmt(0, "section", 1), _fmt(1, "heading", 2)]}
    L["formats"][0]["paragraphs"] = [1, 3]
    blocks = [{"type": "heading", "text": t, "source": i + 1} for i, t in enumerate(("Ⅰ. 가", "1. 나", "Ⅱ. 다"))]
    new = [{"format": "F0", "text": "Ⅲ. 새", "new_section": True}, {"format": "F1", "text": "1. 새"}, {"format": "F9", "text": "깊은 제목"}]
    spec, why = P.contents_additions(L, blocks, 2, new, tops)
    assert why is None and spec["after"] == 1
    assert [(e["title"], e["like"]) for e in spec["entries"]] == [("Ⅲ. 새", 0), ("1. 새", 1)]


def test_square_blanks_keep_brackets_and_empty_values_skip():
    """'[  ]' boxes are ticked or counted inside their brackets; an empty value leaves a box untouched."""
    p = _runs_para(("1", "[  ]전체 포함  [  ]최근 5년 포함  [  ]미포함"))
    HPX.fill_blanks(p, ["", "√", ""])
    assert _run_texts(p) == [("1", "[  ]전체 포함  [√]최근 5년 포함  [  ]미포함")]
    p = _runs_para(("1", "등본 교부 [  ]통, 기간 (      )개월"))
    HPX.fill_blanks(p, ["2", "12"])
    assert _run_texts(p) == [("1", "등본 교부 [2]통, 기간 12개월")]


def test_fill_without_blocks_keeps_the_whole_document(tmp_path):
    """Content with only slots/fields (no blocks) fills the form and keeps every paragraph."""
    import subprocess, sys
    src = _corpus("corpus/bokhak-form.hwpx")
    c = tmp_path / "c.json"
    c.write_text(json.dumps({"fields": [{"id": "p9", "blanks": ["2026", "11", "25"]}]}), encoding="utf-8")
    out = tmp_path / "o.hwpx"
    r = subprocess.run([sys.executable, "-X", "utf8", str(SCRIPTS / "compose.py"), str(src), str(c), str(out)], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    rep = json.loads(r.stdout)
    assert rep["errors"] == [] and rep["blocks_in"] == 0
    a, b = zipfile.ZipFile(src), zipfile.ZipFile(out)
    assert {n for n in a.namelist() if a.read(n) != b.read(n)} <= {"Contents/section0.xml", "Preview/PrvText.txt"}
    assert "2026" in b.read("Contents/section0.xml").decode("utf-8")
