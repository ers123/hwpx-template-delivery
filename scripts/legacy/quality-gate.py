#!/usr/bin/env python3
"""Aggregate the independent checks of one delivery into quality.json.

    quality-gate.py --workdir DIR [--hwpx F] [--pdf F] [--content-check F] [--preflight F] [--selfcheck F]
                    [--residue F] [--render-check F] [--fit F] [--reviewer-note F] [--roundtrip F]
                    [--viewer-app "/Applications/Hancom Office HWP Viewer.app"] [--out DIR/quality.json]

Every state is ok | fail | not_run | needs_human, decided on its own (one passing check never
rescues another). The gate only READS results; it runs nothing. Default file names inside --workdir
(an explicit flag wins):
  output.hwpx   render.pdf   check-content.json   preflight.json   selfcheck.json   residue.json
  render-check.json   fit.json   visual-review.md   roundtrip.json

  content_extraction  check-content.py json: "ok" true.
  preflight           preflight.py json: "ok" true (warnings are listed, not failures).
  selfcheck           selfcheck.py json: status "completed" and failed == 0 (its human_checks are listed).
  residue             residue-check.py json: "ok" true.
  render              receipt, written to render-receipt.json: input .hwpx sha256, pdf sha256, renderer name,
                      renderer app version (Info.plist of the viewer app), timestamps, page count. fail when the
                      pdf is missing/unreadable or older than the .hwpx; not_run when no pdf was given. The gate
                      cannot prove which program drew the pdf: "renderer_asserted" is true and the receipt says so.
  render_check        check-render.py json: "ok" true and its render_pages equals the receipt's page count
                      (so the check was run on this pdf).
  page_fit            fit-from-render.py --json: every row's real_slack_mm >= safety_mm (rows only exist for
                      pages with charts; no rows -> ok with a note).
  visual_review       needs_human until a reviewer note file exists and is not empty (then ok).
  editor_roundtrip    not_run unless a roundtrip json exists: ok when it has "ok": true, or the compare-hwpx.py
                      flags content_matches, table_geometry_matches and asset_bytes_match are all true.
Overall: fail if any state failed; else not_run if a required state did not run; else needs_human if any is
waiting for a person; else ok. editor_roundtrip is optional (not_run does not block), the rest are required.

Exit 0: overall ok. Exit 1: otherwise (details in quality.json). Exit 2: bad arguments.
"""
import argparse
import hashlib
import json
import plistlib
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REQUIRED = ["content_extraction", "preflight", "selfcheck", "residue", "render", "render_check",
            "page_fit", "visual_review"]
OPTIONAL = ["editor_roundtrip"]
ORDER = ["content_extraction", "preflight", "selfcheck", "residue", "render", "render_check",
         "page_fit", "visual_review", "editor_roundtrip"]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")), None
    except Exception as e:
        return None, "unreadable: %s" % e


def state(s, detail, **extra):
    return dict(state=s, detail=detail, **extra)


def from_json(path, label, judge):
    if not path or not Path(path).is_file():
        return state("not_run", "%s not found (%s)" % (label, path))
    d, err = load_json(path)
    if err:
        return state("fail", "%s %s" % (label, err), source=str(path))
    s, detail, extra = judge(d)
    return state(s, detail, source=str(path), **extra)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--workdir", type=Path)
    for k in ("hwpx", "pdf", "content-check", "preflight", "selfcheck", "residue", "render-check", "fit",
              "reviewer-note", "roundtrip", "out"):
        cli.add_argument("--" + k, type=Path)
    cli.add_argument("--viewer-app", type=Path, default=None,
                     help="macOS: the Hancom viewer app that rendered the PDF (default: /Applications/Hancom Office HWP Viewer.app). "
                          "Elsewhere the renderer is read from the PDF producer (Hangul's own PDF export)")
    a = cli.parse_args()
    wd = a.workdir
    if not wd and not (a.hwpx or a.pdf):
        cli.exit(2, "give --workdir or explicit paths\n")

    def pick(flag, default):
        if flag:
            return flag
        return (wd / default) if wd else None

    P = dict(hwpx=pick(a.hwpx, "output.hwpx"), pdf=pick(a.pdf, "render.pdf"),
             content=pick(a.content_check, "check-content.json"), preflight=pick(a.preflight, "preflight.json"),
             selfcheck=pick(a.selfcheck, "selfcheck.json"), residue=pick(a.residue, "residue.json"),
             rcheck=pick(a.render_check, "render-check.json"), fit=pick(a.fit, "fit.json"),
             note=pick(a.reviewer_note, "visual-review.md"), rt=pick(a.roundtrip, "roundtrip.json"))
    out_path = a.out or ((wd / "quality.json") if wd else Path("quality.json"))
    S = {}

    S["content_extraction"] = from_json(P["content"], "check-content json", lambda d: (
        ("ok" if d.get("ok") else "fail"),
        "numbers %s%%, unmapped lines %s, schema/structure errors %s, order violations %s" % (
            (d.get("numeric_tokens") or {}).get("coverage_pct"),
            len((d.get("reverse_coverage") or {}).get("unmapped") or []),
            len(d.get("schema_errors") or []) + len(d.get("structure_errors") or []),
            (d.get("order") or {}).get("violation_count")),
        {"warnings": len(d.get("warnings") or [])}))

    S["preflight"] = from_json(P["preflight"], "preflight json", lambda d: (
        ("ok" if d.get("ok") else "fail"),
        "%d error(s), %d warning(s)" % (len(d.get("errors") or []), len(d.get("warnings") or [])),
        {"warnings": [w.get("detail") for w in d.get("warnings") or []][:20],
         "errors": [e.get("detail") for e in d.get("errors") or []][:20]}))

    def judge_self(d):
        ok = d.get("status") == "completed" and d.get("failed", 1) == 0
        return ("ok" if ok else "fail",
                "status %s, passed %s/%s" % (d.get("status"), d.get("passed"), d.get("total")),
                {"human_checks": [h.get("message", h)[:160] if isinstance(h, dict) else str(h)[:160]
                                  for h in d.get("human_checks") or []]})
    S["selfcheck"] = from_json(P["selfcheck"], "selfcheck json", judge_self)

    S["residue"] = from_json(P["residue"], "residue json", lambda d: (
        ("ok" if d.get("ok") else "fail"), "%d finding(s)" % len(d.get("findings") or []),
        {"findings": (d.get("findings") or [])[:20]}))

    # ---- render receipt --------------------------------------------------------------------------------
    receipt, pages = None, None
    if not P["pdf"] or not Path(P["pdf"]).is_file():
        S["render"] = state("not_run", "no render pdf (%s); render the .hwpx with the viewer first" % P["pdf"])
    elif not P["hwpx"] or not Path(P["hwpx"]).is_file():
        S["render"] = state("fail", "input .hwpx not found (%s): the receipt needs it" % P["hwpx"])
    else:
        try:
            import fitz
            doc = fitz.open(P["pdf"])
            pages = len(doc)
            producer = (doc.metadata or {}).get("producer")
        except Exception as e:
            pages, producer = None, None
            S["render"] = state("fail", "pdf unreadable: %s" % e)
        if pages is not None:
            ver = bundle = None
            renderer = "Hancom Office HWP Viewer"
            mac = sys.platform == "darwin" or a.viewer_app is not None
            if mac:
                app = a.viewer_app or Path("/Applications/Hancom Office HWP Viewer.app")
                try:
                    plist = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
                    ver = plist.get("CFBundleShortVersionString")
                    bundle = plist.get("CFBundleVersion")
                except Exception:
                    pass
            else:                                     # Windows/Linux: Hangul's PDF export names itself in the producer
                renderer, ver = "Hancom Office (PDF producer)", producer
            hm, pm = Path(P["hwpx"]).stat().st_mtime, Path(P["pdf"]).stat().st_mtime
            iso = lambda t: datetime.fromtimestamp(t, timezone.utc).astimezone().isoformat(timespec="seconds")
            receipt = {"input_hwpx": str(P["hwpx"]), "input_hwpx_sha256": sha256(P["hwpx"]),
                       "pdf": str(P["pdf"]), "pdf_sha256": sha256(P["pdf"]), "pdf_producer": producer,
                       "renderer": renderer, "renderer_app_version": ver,
                       "renderer_app_build": bundle,
                       "renderer_asserted": True,
                       "renderer_note": "name and version are those of the installed viewer app at gate time; "
                                        "the gate cannot prove this pdf was produced by it",
                       "pdf_mtime": iso(pm), "hwpx_mtime": iso(hm), "timestamp": iso(time.time()),
                       "page_count": pages}
            problems = []
            if pm < hm:
                problems.append("pdf is older than the .hwpx (stale render)")
            if pages < 1:
                problems.append("pdf has no pages")
            if ver is None:
                problems.append("renderer version not readable (%s)" % ("viewer app Info.plist" if mac else "PDF producer is empty"))
            S["render"] = state("fail" if problems else "ok",
                                "; ".join(problems) or "%d pages, renderer %s" % (pages, ver),
                                receipt=receipt)
            (out_path.parent / "render-receipt.json").write_text(
                json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def judge_rc(d):
        bad = []
        if not d.get("ok"):
            bad.append("%d problem(s)" % len(d.get("problems") or []))
        if pages is not None and d.get("render_pages") != pages:
            bad.append("render_pages %s != receipt page count %s (run on a different pdf?)" % (d.get("render_pages"), pages))
        ps = d.get("page_structure") or {}
        return ("fail" if bad else "ok",
                "; ".join(bad) or "found %s of %s strings, source pages -> render pages matches_source=%s" % (
                    sum((d.get("found") or {}).values()), sum((d.get("expected") or {}).values()), ps.get("matches_source")),
                {"problems": (d.get("problems") or [])[:20]})
    S["render_check"] = from_json(P["rcheck"], "render-check json", judge_rc)

    def judge_fit(d):
        safety = d.get("safety_mm", 5.0)
        rows = d.get("rows") or []
        low = [r for r in rows if r.get("real_slack_mm") is None or r["real_slack_mm"] < safety]
        if not rows:
            return "ok", "no chart pages in fit json (nothing to fit)", {}
        mn = min(r["real_slack_mm"] for r in rows if r.get("real_slack_mm") is not None) if rows else None
        return ("fail" if low else "ok",
                ("%d page(s) below %s mm: %s" % (len(low), safety, ", ".join("p%s %smm" % (r.get("source_page"), r.get("real_slack_mm")) for r in low)))
                if low else "%d chart page(s), min slack %s mm >= %s mm" % (len(rows), mn, safety),
                {"safety_mm": safety, "min_slack_mm": mn})
    S["page_fit"] = from_json(P["fit"], "fit json", judge_fit)

    note = P["note"]
    if note and Path(note).is_file() and Path(note).read_text(encoding="utf-8", errors="replace").strip():
        S["visual_review"] = state("ok", "reviewer note present", source=str(note),
                                   note_sha256=sha256(note))
    else:
        S["visual_review"] = state("needs_human", "no reviewer note (%s): open the page images, then write the note" % note)

    def judge_rt(d):
        flags = [d.get("content_matches"), d.get("table_geometry_matches"), d.get("asset_bytes_match")]
        ok = d.get("ok") is True or all(f is True for f in flags)
        return ("ok" if ok else "fail", "roundtrip ok" if ok else "roundtrip flags not all true: %s" % flags, {})
    S["editor_roundtrip"] = from_json(P["rt"], "roundtrip json", judge_rt)
    if S["editor_roundtrip"]["state"] == "not_run":
        S["editor_roundtrip"]["detail"] = "no editor roundtrip result (optional; the Hancom editor was not used)"

    states = {k: S[k]["state"] for k in ORDER}
    req = [states[k] for k in REQUIRED]
    if "fail" in states.values():
        overall = "fail"
    elif "not_run" in req:
        overall = "not_run"
    elif "needs_human" in states.values():
        overall = "needs_human"
    else:
        overall = "ok"
    result = {"overall": overall, "required": REQUIRED, "optional": OPTIONAL, "states": states,
              "checks": {k: S[k] for k in ORDER}, "generated": datetime.now().astimezone().isoformat(timespec="seconds"),
              "inputs": {k: str(v) for k, v in P.items() if v}}
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("overall: %s" % overall)
    for k in ORDER:
        print("  %-18s %-12s %s" % (k, S[k]["state"], S[k]["detail"]))
    print("wrote %s" % out_path)
    sys.exit(0 if overall == "ok" else 1)


if __name__ == "__main__":
    main()
