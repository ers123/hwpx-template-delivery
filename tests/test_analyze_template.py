"""Regression tests for scripts/analyze-template.py.

Fixtures are real documents we do not ship. Point HWPX_FIXTURE_DIR at a folder holding:
  T-transport.hwpx   (64-page template, 452 top-level paragraphs)     -- train
  A.hwpx, B.hwpx     (9-page chapters in two house styles)            -- train
  bodojaryo.hwpx, gyehoek.hwpx (press release, plan; other authors)   -- held-out
Missing files => the case is skipped. Train cases must all pass; held-out may miss at most HELDOUT_MISS
(the one known miss is a document whose heading marker changes by chapter - see report).

Run:  HWPX_FIXTURE_DIR=<dir> python -m pytest tests -q
"""
import importlib.util
import os
import re
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
spec = importlib.util.spec_from_file_location("analyze_template", SCRIPTS / "analyze-template.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

FIX = os.environ.get("HWPX_FIXTURE_DIR")
HELDOUT_MISS = 1

# index truth (train): pass when the pick is in the set or shares paraPr+style+char with a truth paragraph
TRAIN = {
    "T-transport.hwpx": {"chapter_title_page": [19, 30, 89, 293], "band": [90, 214], "heading_level1": [91],
                         "heading_level2": [133], "bullet_body": [92], "spacer_paragraph": [95],
                         "chart_host_paragraph": [96], "table_caption": [97], "table_spacer": [98],
                         "data_table": [99], "toc": [17]},
    "A.hwpx": {"chapter_title_page": [0], "band": [1], "callout_box": [2], "chart_host_paragraph": [3],
               "heading_level1": [4], "bullet_body": [5], "data_table": [9]},
    "B.hwpx": {"heading_level1": [4], "bullet_body": [5], "data_table": [9], "chart_host_paragraph": [3]},
}
starts = lambda *chars: (lambda t: t.lstrip()[:1] in chars)
HELDOUT = {
    "bodojaryo.hwpx": {"bullet_body": starts("ㅇ"), "data_table": lambda t: t.startswith("담당")},
    "gyehoek.hwpx": {"heading_level1": starts("□"), "bullet_body": starts("ㅇ"), "sub_bullet": starts("-"),
                     "note_line": starts("*"), "band": lambda t: bool(re.match(r"^[ⅠⅡⅢⅣⅤ][.\s]", t)),
                     "callout_box": starts("⇒", "￭")},
}


def _path(name):
    if not FIX or not (Path(FIX) / name).exists():
        pytest.skip(f"fixture {name} not available (set HWPX_FIXTURE_DIR)")
    return Path(FIX) / name


@pytest.mark.parametrize("name", list(TRAIN))
def test_train_roles(name):
    res, feats = mod.analyze(_path(name))
    byi = {f["i"]: f for f in feats if f["sec"] == 0}
    bad = []
    for role, idxs in TRAIN[name].items():
        pick = res["roles"].get(role)
        if pick is None:
            bad.append((role, "missing")); continue
        gp = mod.group_key(byi[pick["paragraph"]])
        if not (pick["paragraph"] in idxs or any(mod.group_key(byi[i]) == gp for i in idxs)):
            bad.append((role, pick["paragraph"], idxs))
    assert not bad, bad


def test_heldout_roles():
    miss, total = [], 0
    for name, truth in HELDOUT.items():
        res, feats = mod.analyze(_path(name))
        byi = {(f["sec"], f["i"]): f for f in feats}
        for role, pred in truth.items():
            total += 1
            pick = res["roles"].get(role)
            if pick is None:
                miss.append((name, role, "missing")); continue
            f = byi[(pick["section"], pick["paragraph"])]
            t = f["text"] or (f.get("table") or {}).get("first_text", "") or ""
            if not pred(t):
                miss.append((name, role, t[:30]))
    assert len(miss) <= HELDOUT_MISS, miss


def test_low_confidence_is_reported():
    """Every role under CONFIDENT must be listed for a human; nothing may be silently confident."""
    for name in list(TRAIN) + list(HELDOUT):
        res, _ = mod.analyze(_path(name))
        listed = {x["role"] for x in res["needs_human"]["low_confidence"]}
        weak = {r for r, v in res["roles"].items() if not r.startswith("_") and v["confidence"] < mod.CONFIDENT}
        assert weak == listed
