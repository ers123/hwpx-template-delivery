"""Take the starting form of any report (HWP or HWPX): the first step before pouring new content into it.

    learn-template.py REPORT.hwp|hwpx OUT_DIR

OUT_DIR gets   template.hwpx    the form, kept unchanged
               content.json     the report's own content as blocks (the starting point for new content)
               rebuilt.hwpx     content.json poured back into template.hwpx
               learn.json       the acceptance test: is rebuilt.hwpx the same document as template.hwpx?
Exit code 0 only when every paragraph of the rebuilt document equals the original (line-layout caches aside) and every
other part of the package is byte-identical (the text preview, which is regenerated, aside).
What a block does not understand is kept as a "keep" block and copied; learn.json counts those, because new content
cannot be generated in a pattern the skill does not understand yet.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

from lxml import etree

HERE = Path(__file__).resolve().parent
HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"


def run(script, *args):
    return subprocess.run([sys.executable, "-X", "utf8", str(HERE / script), *map(str, args)], capture_output=True, text=True, encoding="utf-8")


def body(path):
    """{section name: [canonical XML of every top-level paragraph, layout caches removed]}"""
    out = {}
    with ZipFile(path) as z:
        for name in sorted(n for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)):
            root = etree.fromstring(z.read(name))
            for cache in list(root.iter(HP + "linesegarray")):
                cache.getparent().remove(cache)
            out[name] = [etree.tostring(p, method="c14n", exclusive=True, with_tail=False) for p in root]
    return out


def count(path):
    with ZipFile(path) as z:
        xml = "".join(z.read(n).decode("utf-8") for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n))
    return {label: len(re.findall(r"<hp:%s[ >]" % tag, xml)) for label, tag in
            (("paragraphs", "p"), ("tables", "tbl"), ("pictures", "pic"), ("charts", "chart"), ("equations", "equation"))}


def compare(a, b):
    first, second = body(a), body(b)
    spots = []
    for name in sorted(set(first) | set(second)):
        x, y = first.get(name, []), second.get(name, [])
        if len(x) != len(y):
            spots.append({"section": name, "problem": f"{len(x)} paragraphs became {len(y)}"})
        spots += [{"section": name, "paragraph": i, "problem": "differs"} for i, (p, q) in enumerate(zip(x, y)) if p != q]
    with ZipFile(a) as x, ZipFile(b) as y:
        names = set(x.namelist()) | set(y.namelist())
        for name in sorted(names):
            if re.fullmatch(r"Contents/section\d+\.xml", name) or name == "Preview/PrvText.txt":      # compared above / regenerated text preview
                continue
            if name not in x.namelist() or name not in y.namelist() or x.read(name) != y.read(name):
                spots.append({"section": name, "problem": "part differs"})
    return spots


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", type=Path)
    ap.add_argument("out", type=Path)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    template = a.out / "template.hwpx"
    if a.report.suffix.lower() == ".hwp":
        r = run("convert-hwp.py", a.report, template, "--report", a.out / "convert.json", "--force")
        if r.returncode:
            sys.exit("conversion of the .hwp failed: " + r.stderr[-800:])
    else:
        shutil.copyfile(a.report, template)
    content = a.out / "content.json"
    r = run("extract-content.py", template, "--out", content)
    if r.returncode:
        sys.exit("extraction failed: " + r.stderr[-800:])
    rebuilt = a.out / "rebuilt.hwpx"
    r = run("compose.py", template, content, rebuilt)
    if not rebuilt.exists():
        sys.exit("rebuilding failed: " + r.stderr[-800:])
    rep = json.loads(r.stdout)
    data = json.loads(content.read_text(encoding="utf-8"))
    kinds = Counter(b["type"] for b in data["blocks"])
    spots = compare(template, rebuilt)
    result = {
        "source": a.report.name,
        "lossless": not spots and not rep["errors"],
        "original": count(template), "rebuilt": count(rebuilt),
        "differences": spots[:50], "difference_count": len(spots),
        "blocks": dict(kinds),
        "kept_only": dict(Counter(b["kind"] for b in data["blocks"] if b["type"] == "keep")),
        "front_lines": len(data.get("front_lines", [])),
        "kept_front_paragraphs": data.get("keep_first"),
        "mode": data.get("suggest_mode"),
        "errors": rep["errors"],
    }
    (a.out / "learn.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in result.items() if k != "differences"}, ensure_ascii=False, indent=1))
    sys.exit(0 if result["lossless"] else 1)


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    main()
