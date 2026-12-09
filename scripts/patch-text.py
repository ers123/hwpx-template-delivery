"""Byte-preserving text replacement in an existing HWPX (no template needed).

    patch-text.py IN.hwpx OUT.hwpx --replace "OLD=>NEW" [--replace ...] [--json replacements.json]

replacements.json: [{"old": "...", "new": "...", "count": 1}]   (count optional: exact number expected)

Only the bytes of the matched text inside <hp:t> change. Every other byte of every part stays as it was; the
only other change is that the layout cache (<hp:linesegarray>) of each edited paragraph is removed so that
Hancom lays the paragraph out again. A match must lie inside a single <hp:t> (text split over several runs by
formatting is reported as "not found", never half-replaced). Exit code 1 when any replacement matched nothing
or a `count` does not match.
"""
import argparse
import json
import re
import sys
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile
import copy

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hwpx_bytes as HB  # noqa: E402

SECTION = re.compile(r"^Contents/section\d+\.xml$")


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").encode("utf-8")


def patch_part(data, specs, hits):
    root = HB.scan(data)
    repl, dropped = [], set()
    for t in HB.find_all(root, b"t"):
        if t.children or t.open_end == t.close_start:
            continue
        raw = data[t.open_end:t.close_start]
        new_raw, changed = raw, False
        for i, sp in enumerate(specs):
            o, n = esc(sp["old"]), esc(sp["new"])
            c = new_raw.count(o)
            if c:
                new_raw = new_raw.replace(o, n)
                hits[i] += c
                changed = True
        if not changed:
            continue
        repl.append((t.open_end, t.close_start, new_raw))
        p = t.parent
        while p is not None and p.local != b"p":
            p = p.parent
        if p is not None:
            for c in p.children:
                if c.local == b"linesegarray" and c.start not in dropped:
                    dropped.add(c.start)
                    repl.append((c.start, c.end, b""))
    return (HB.splice(data, repl) if repl else data), len(repl) > 0


FOLD = str.maketrans({"‧": "·", "∙": "·", "・": "·", "•": "·", "‘": "'", "’": "'",
                      "“": '"', "”": '"', " ": " ", "　": " ", "–": "-", "—": "-", "−": "-"})


def diagnose(src, old):
    """Why did `old` match nothing? -> a short hint: look-alike characters (the text exists with other punctuation/spaces)
    or a phrase split over several runs by formatting. (The idea of this pre-check follows jkf87/hwpx-skill's map_preflight.)"""
    fold = lambda x: re.sub(r"\s+", "", x.translate(FOLD))
    with ZipFile(src) as z:
        for n in z.namelist():
            if not SECTION.match(n):
                continue
            data = z.read(n)
            for p in HB.find_all(HB.scan(data), b"p"):
                ts = [t for t in HB.find_all(p, b"t") if not t.children]
                raws = [re.sub(rb"<[^>]*>", b"", data[t.open_end:t.close_start]).decode("utf-8") for t in ts]
                joined = "".join(raws)
                if old in joined and not any(old in r for r in raws):
                    return "the phrase is split over several runs by formatting; replace the pieces separately (each piece inside one run)"
                if fold(old) and fold(old) in fold(joined) and old not in joined:
                    i = fold(joined).index(fold(old))
                    return f"look-alike characters: the document has similar text with different punctuation/spaces near {joined[max(0, i - 5):i + len(old) + 5]!r}; copy the text exactly from extract-content output"
    return None


def patch(src, out, specs):
    hits = [0] * len(specs)
    with ZipFile(src) as zin, ZipFile(out, "w") as zout:
        for info in zin.infolist():
            payload = zin.read(info.filename)
            if SECTION.match(info.filename):
                payload, _ = patch_part(payload, specs, hits)
            zi = copy.copy(info)
            zout.writestr(zi, payload, compress_type=ZIP_STORED if info.filename == "mimetype" else info.compress_type)
    return hits


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):                    # Korean text must not crash a cp949 console
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--replace", action="append", default=[], help="OLD=>NEW")
    ap.add_argument("--json", type=Path)
    a = ap.parse_args()
    specs = []
    for r in a.replace:
        old, _, new = r.partition("=>")
        specs.append({"old": old, "new": new})
    if a.json:
        specs += json.loads(a.json.read_text(encoding="utf-8"))
    if not specs:
        sys.exit("nothing to replace")
    hits = patch(a.src, a.out, specs)
    report = [{"old": s["old"], "new": s["new"], "replaced": h} for s, h in zip(specs, hits)]
    print(json.dumps(report, ensure_ascii=False, indent=1))
    bad = [r for r, s in zip(report, specs) if r["replaced"] == 0 or ("count" in s and s["count"] != r["replaced"])]
    for r in bad:
        if r["replaced"] == 0:
            hint = diagnose(a.src, r["old"])
            if hint:
                print(f"hint for {r['old']!r}: {hint}", file=sys.stderr)
    if bad:
        print("FAILED: " + "; ".join(repr(b["old"]) for b in bad), file=sys.stderr)
        a.out.unlink(missing_ok=True)
        sys.exit(1)
