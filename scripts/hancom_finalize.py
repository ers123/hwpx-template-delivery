"""Drive Hancom Office (Hangul 2022+, Windows) through COM: render, convert, final .hwp with reopen proof.

Usage:
  hancom_finalize.py render IN.hwpx OUT.pdf LOG.json                     PDF render, page count checked
  hancom_finalize.py tohwp  IN.hwpx OUT.hwp OUT_AFTER_REOPEN.pdf LOG.json save .hwp, reopen it, compare text/pages
  hancom_finalize.py tohwpx IN.hwp OUT.hwpx LOG.json                      legacy .hwp -> HWPX template
  hancom_finalize.py info   IN.hwpx LOG.json                              first displayed page number, page count
  hancom_finalize.py edit   IN.hwpx EDITED.hwpx PDF_AFTER.pdf LOG.json FIND_IN_BODY [FIND_IN_CELL]
                            round-trip probe: appends a marker after each found text, saves, reopens

Every step is logged (timestamp, ok/error) so COM success and real save/reopen success can be told apart.
All paths are made absolute before they reach Hangul (Hangul resolves relative paths against its own folder).
Exit code: 0 when every step succeeded, 1 when a step failed (see LOG.json "error"/"ok": false), 2 on bad usage.

File-access prompt: unless Hancom's security module (FilePathCheckerModule) is registered, Hangul asks the
user to allow each file the script opens or saves. This script registers the module when it is installed
(HKCU\\Software\\HNC\\HwpAutomation\\Modules, see scripts/win/setup-windows.ps1); otherwise someone has to
answer the prompt. With HWPX_ALLOW_PROMPT=1 (and only then) the script answers it itself: it starts
scripts/win/allow-prompt.ps1, which presses "접근 허용" (this one file, never "모두 허용") only for the exact paths this
run opens or saves, ignores every other prompt, logs each action to LOG.json's folder (<LOG>.allow.log), and stops
with this script. Use it only when the user has agreed to that, and say so in the report.
"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback

import pythoncom
import win32com.client as wc

PARA_MARK = "[Windows 본문 검증]"
CELL_MARK = "[Windows 셀 검증]"

LOG = []
LOGPATH = None
FAILED = False


def log(step, **kw):
    global FAILED
    if step == "error" or kw.get("ok") is False and step not in ("visible", "clear", "quit", "security_module"):
        FAILED = True
    rec = {"t": datetime.datetime.now().isoformat(timespec="seconds"), "step": step}
    rec.update(kw)
    LOG.append(rec)
    if LOGPATH:
        with open(LOGPATH, "w", encoding="utf-8") as f:
            json.dump(LOG, f, ensure_ascii=False, indent=1)
    print(json.dumps(rec, ensure_ascii=False), flush=True)


def new_hwp():
    hwp = wc.Dispatch("HWPFrame.HwpObject")
    try:                                       # no file-access prompt when the security module is installed
        log("security_module", ok=bool(hwp.RegisterModule("FilePathCheckDLL", "FilePathCheckerModule")))
    except Exception as e:
        log("security_module", ok=False, err=str(e))
    try:
        hwp.XHwpWindows.Item(0).Visible = True
    except Exception as e:
        log("visible", ok=False, err=str(e))
    return hwp


ALLOW_LIST = None          # file the prompt watcher reads: the exact paths this run may open or save
WATCHER = None


def permit(path):
    """Add PATH to the paths whose access prompt the watcher may answer (no-op without HWPX_ALLOW_PROMPT=1)."""
    if ALLOW_LIST:
        with open(ALLOW_LIST, "a", encoding="utf-8") as f:
            f.write(os.path.abspath(path) + "\n")
    return path


def start_watcher(logpath):
    """Start scripts/win/allow-prompt.ps1 for this run when HWPX_ALLOW_PROMPT=1."""
    global ALLOW_LIST, WATCHER
    if os.environ.get("HWPX_ALLOW_PROMPT") != "1":
        return
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "win", "allow-prompt.ps1")
    fd, ALLOW_LIST = tempfile.mkstemp(prefix="hwpx-allow-", suffix=".txt")
    os.close(fd)
    log_file = os.path.splitext(os.path.abspath(logpath))[0] + ".allow.log"
    WATCHER = subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script,
                                "-AllowList", ALLOW_LIST, "-ParentPid", str(os.getpid()), "-LogPath", log_file],
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    log("prompt_watcher", ok=True, log=log_file, note="answers the file-access prompt for this run's own files only")
    time.sleep(2)                                   # let it load before Hangul asks


def stop_watcher():
    if WATCHER is not None and WATCHER.poll() is None:
        WATCHER.terminate()
    if ALLOW_LIST and os.path.exists(ALLOW_LIST):
        try:
            os.remove(ALLOW_LIST)
        except OSError:
            pass


def page_count(hwp):
    try:
        return int(hwp.PageCount)
    except Exception as e:
        log("pagecount_prop_failed", err=str(e))
    try:
        return int(hwp.XHwpDocuments.Item(0).XHwpSummaryInfo and 0)
    except Exception:
        return None



RENDER_NEUTRAL = False


def neutral_copy(path):
    """A copy of the HWPX whose saved print setting "PrintMethod" (e.g. 2 pages per sheet = 4) is 0.
    Hancom's PDF export obeys that stored setting, so a template saved with 2-up printing would render two
    pages per PDF sheet (wrong page count, clipped tables). Returns the path to render (the original when no change is needed)."""
    import re as _re, tempfile, zipfile
    try:
        with zipfile.ZipFile(path) as zi:
            if "settings.xml" not in zi.namelist():
                return path
            data = zi.read("settings.xml")
            new = _re.sub(rb'(name="PrintMethod" type="short">)(?!0<)\d+<', rb"\g<1>0<", data)
            if new == data:
                return path
            out = os.path.join(tempfile.mkdtemp(), os.path.basename(path))
            with zipfile.ZipFile(out, "w") as zo:
                for i in zi.infolist():
                    zo.writestr(i, new if i.filename == "settings.xml" else zi.read(i.filename), compress_type=i.compress_type)
        log("print_method_neutralised", src=path)
        return out
    except Exception as e:
        log("print_method_check_skipped", err=str(e))
        return path


def open_doc(hwp, path):
    r = False
    for attempt in range(1, 4):        # Open can return False while the file-access prompt is still pending
        r = hwp.Open(permit(neutral_copy(path) if RENDER_NEUTRAL else path), "HWPX", "")
        if r:
            break
        log("open_retry", attempt=attempt, path=path)
        time.sleep(3)
    log("open", path=path, result=bool(r), ok=bool(r), pages=page_count(hwp),
        docs=hwp.XHwpDocuments.Count)
    return bool(r)


def save_pdf(hwp, out):
    if os.path.exists(out):
        os.remove(out)
    r = hwp.SaveAs(permit(out), "PDF", "")
    ok = os.path.exists(out) and os.path.getsize(out) > 0
    log("save_pdf", out=out, result=bool(r), file_exists=ok, ok=ok,
        bytes=os.path.getsize(out) if ok else 0)
    return ok


def replace_all(hwp, find, repl):
    pset = hwp.HParameterSet.HFindReplace
    hwp.HAction.GetDefault("AllReplace", pset.HSet)
    pset.FindString = find
    pset.ReplaceString = repl
    for name, val in (("IgnoreMessage", 1), ("Direction", 0), ("MatchCase", 1),
                      ("FindType", 1), ("ReplaceMode", 1), ("WholeWordOnly", 0)):
        try:
            setattr(pset, name, val)
        except Exception as e:
            log("pset_prop_skipped", prop=name, err=str(e))
    r = hwp.HAction.Execute("AllReplace", pset.HSet)
    log("replace_all", find=find, repl=repl, result=bool(r))
    return bool(r)


def scan_text(hwp):
    """Whole-document text via GetTextFile (verified working on this install)."""
    t = hwp.GetTextFile("UNICODE", "") or ""
    return [t]


def close_doc(hwp):
    try:
        hwp.Clear(1)  # discard without prompt
        log("clear", ok=True)
    except Exception as e:
        log("clear", ok=False, err=str(e))


NARGS = {"render": 3, "tohwp": 4, "tohwpx": 3, "info": 2, "edit": (5, 6)}


def main():
    global LOGPATH
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    n = NARGS.get(mode)
    if n is None or len(sys.argv) - 2 not in (n if isinstance(n, tuple) else (n,)):
        print(__doc__, file=sys.stderr)
        return 2
    # paths -> absolute (the edit mode's FIND strings are not paths)
    npaths = 4 if mode == "edit" else len(sys.argv) - 2
    sys.argv[2:2 + npaths] = [os.path.abspath(x) for x in sys.argv[2:2 + npaths]]
    global RENDER_NEUTRAL
    RENDER_NEUTRAL = mode == "render"          # only a PDF render ignores the stored 2-up print setting
    pythoncom.CoInitialize()
    hwp = None
    try:
        start_watcher(sys.argv[{"render": 4, "tohwp": 5, "tohwpx": 4, "info": 3, "edit": 5}[mode]])
        import quiet_sounds                                  # Hancom's access prompt beeps: mute the system sounds meanwhile
        log("system_sounds_muted", ok=quiet_sounds.silence())
        hwp = new_hwp()
        log("com_created", version=str(hwp.Version))
        if mode == "render":
            src, out_pdf, LOGPATH = sys.argv[2], sys.argv[3], sys.argv[4]
            if open_doc(hwp, src):
                want = page_count(hwp)
                for attempt in range(1, 4):      # Hancom's PDF export sometimes inserts a blank first page
                    save_pdf(hwp, out_pdf)
                    try:
                        import pymupdf
                        got = len(pymupdf.open(out_pdf))
                    except Exception as e:
                        log("pdf_verify_skipped", err=str(e)); break
                    match = (got == want)
                    log("pdf_pages_check", attempt=attempt, document_pages=want, pdf_pages=got, match=match)
                    if match:
                        break
                else:
                    log("render", ok=False, err="PDF page count differs from the document after 3 attempts")
            close_doc(hwp)
        elif mode == "tohwpx":
            # tohwpx IN.hwp OUT.hwpx LOG.json : convert a legacy .hwp into a HWPX template
            src, out_hwpx, LOGPATH = sys.argv[2], sys.argv[3], sys.argv[4]
            if not hwp.Open(permit(src), "HWP", ""):
                raise RuntimeError("open failed: " + src)
            if os.path.exists(out_hwpx):
                os.remove(out_hwpx)
            r = hwp.SaveAs(permit(out_hwpx), "HWPX", "")
            log("save_hwpx", out=out_hwpx, result=bool(r), file_exists=os.path.exists(out_hwpx), ok=os.path.exists(out_hwpx))
            close_doc(hwp)
        elif mode == "info":
            # info IN.hwpx LOG.json : displayed page number of the first page, page count (for update-toc.py)
            src, LOGPATH = sys.argv[2], sys.argv[3]
            if not open_doc(hwp, src):
                raise RuntimeError("open failed")
            hwp.MovePos(2, 0, 0)
            first = list(hwp.KeyIndicator())
            hwp.MovePos(3, 0, 0)
            last = list(hwp.KeyIndicator())
            log("page_info", first_page=int(first[3]) if len(first) > 3 else None, last_page=int(last[3]) if len(last) > 3 else None,
                pages=page_count(hwp), raw_first=first[:6], raw_last=last[:6])
            close_doc(hwp)
        elif mode == "tohwp":
            # tohwp IN.hwpx OUT.hwp OUT_AFTER_REOPEN.pdf LOG.json : final HWP + reopen proof
            src, out_hwp, out_pdf, LOGPATH = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
            if not open_doc(hwp, src):
                raise RuntimeError("open failed")
            pages_in = page_count(hwp)
            text_in = hwp.GetTextFile("UNICODE", "") or ""
            if os.path.exists(out_hwp):
                os.remove(out_hwp)
            r = hwp.SaveAs(permit(out_hwp), "HWP", "")
            ok = os.path.exists(out_hwp) and os.path.getsize(out_hwp) > 0
            log("save_hwp", out=out_hwp, result=bool(r), file_exists=ok, ok=ok, bytes=os.path.getsize(out_hwp) if ok else 0)
            close_doc(hwp)
            if ok and hwp.Open(out_hwp, "HWP", ""):
                text_out = hwp.GetTextFile("UNICODE", "") or ""
                pages_out = page_count(hwp)
                norm = lambda t: "".join(t.split())
                same = norm(text_in) == norm(text_out) and pages_in == pages_out
                log("hwp_reopen", ok=same, pages_in=pages_in, pages_out=pages_out, text_equal=norm(text_in) == norm(text_out),
                    len_in=len(norm(text_in)), len_out=len(norm(text_out)))
                save_pdf(hwp, out_pdf)
            else:
                log("hwp_reopen", ok=False)
            close_doc(hwp)
        elif mode == "edit":
            src, edited, pdf_after, LOGPATH = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5]
            PARA_FIND = sys.argv[6]
            CELL_FIND = sys.argv[7] if len(sys.argv) > 7 else None
            if not open_doc(hwp, src):
                raise RuntimeError("open failed")
            hwp.MovePos(2, 0, 0)  # doc start
            before = scan_text(hwp)[0]
            ok1 = replace_all(hwp, PARA_FIND, PARA_FIND + PARA_MARK)
            hwp.MovePos(2, 0, 0)
            ok2 = replace_all(hwp, CELL_FIND, CELL_FIND + CELL_MARK) if CELL_FIND else None
            after = scan_text(hwp)[0]
            log("in_memory_after_edit", note="AllReplace return value is unreliable; judge by text",
                para_marker=PARA_MARK in after, cell_marker=CELL_MARK in after,
                para_in_context=(PARA_FIND + PARA_MARK) in after,
                cell_in_context=CELL_FIND is not None and (CELL_FIND + CELL_MARK) in after,
                para_marker_count=after.count(PARA_MARK), cell_marker_count=after.count(CELL_MARK),
                len_before=len(before), len_after=len(after),
                len_delta_expected=len(PARA_MARK) + len(CELL_MARK))
            if os.path.exists(edited):
                os.remove(edited)
            r = hwp.SaveAs(permit(edited), "HWPX", "")
            ok = os.path.exists(edited) and os.path.getsize(edited) > 0
            log("save_hwpx", out=edited, result=bool(r), file_exists=ok,
                bytes=os.path.getsize(edited) if ok else 0)
            close_doc(hwp)
            # reopen from disk
            if open_doc(hwp, edited):
                chunks = scan_text(hwp)
                full = "\n".join(chunks)
                log("reopen_scan", para_marker=PARA_MARK in full,
                    cell_marker=CELL_MARK in full,
                    para_marker_count=full.count(PARA_MARK), cell_marker_count=full.count(CELL_MARK),
                    len_text=len(full),
                    para_in_context=(PARA_FIND + PARA_MARK) in full,
                    cell_in_context=CELL_FIND is not None and (CELL_FIND + CELL_MARK) in full,
                    chunks=len(chunks))
                save_pdf(hwp, pdf_after)
            close_doc(hwp)
    except Exception as e:
        log("error", err=str(e), tb=traceback.format_exc())
    finally:
        try:
            if hwp is not None:
                hwp.Quit()
                log("quit", ok=True)
        except Exception as e:
            log("quit", ok=False, err=str(e))
        pythoncom.CoUninitialize()
        stop_watcher()
    return 1 if FAILED else 0


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):                    # Korean text must not crash a cp949 console
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    sys.exit(main())
