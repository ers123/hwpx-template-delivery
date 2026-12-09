"""Every script still loads after files move between scripts/, scripts/legacy/ and scripts/tools/.

Loads each module under a non-__main__ name, so only its top-level imports and definitions run.
A missing sibling (a moved helper, a stale sys.path) fails here instead of in the middle of a delivery.
"""
import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
RUNS_ON_IMPORT = {"fit-from-render.py"}          # legacy script with no main guard: checked as a subprocess
ALL = sorted(p for d in ("", "legacy", "tools", "win") for p in (SCRIPTS / d).glob("*.py"))


@pytest.mark.parametrize("path", ALL, ids=lambda p: str(p.relative_to(SCRIPTS)))
def test_script_loads(path):
    if path.name in RUNS_ON_IMPORT:
        r = subprocess.run([sys.executable, "-X", "utf8", str(path), "--help"], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-2000:]
        return
    name = "smoke_" + path.stem.replace("-", "_")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    saved = list(sys.path)
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = saved


def test_core_flow_names_exist():
    """The tools SKILL.md tells the agent to run are where it says."""
    text = (SCRIPTS.parent / "SKILL.md").read_text(encoding="utf-8")
    import re
    for ref in set(re.findall(r"`(?:\$SKILL/)?(?:scripts/)?([\w/-]+\.(?:py|ps1|sh))", text)):
        hits = list(SCRIPTS.rglob(Path(ref).name))
        assert hits, f"SKILL.md names {ref}, which is not in scripts/"
