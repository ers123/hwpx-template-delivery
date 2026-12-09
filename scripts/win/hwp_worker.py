"""Hangul (Windows) render/round-trip worker. Runs INSIDE the Windows VM, in the logged-in
desktop session (Hangul COM automation does not work from a service or an SSH session).

    pythonw C:\\hwpx\\hwp_worker.py            (started at logon by setup-windows.ps1)

Protocol (files under C:\\hwpx):
  inbox\\<id>.hwpx + inbox\\<id>.job.json   {"ops": ["pdf", "roundtrip"]}   (job file written LAST)
  outbox\\<id>.pdf, outbox\\<id>.resaved.hwpx, outbox\\<id>.result.json
  result: {"id", "ok", "hangul_version", "pages", "pdf", "roundtrip": {"saved", "reopened", "pages_after"}, "error", "seconds"}
The Mac side (render-windows.sh) copies files in with scp and polls for the result.
"""
import json, os, sys, time, traceback

ROOT = r"C:\hwpx"
INBOX, OUTBOX, DONE, LOG = (os.path.join(ROOT, d) for d in ("inbox", "outbox", "done", "worker.log"))
for d in (INBOX, OUTBOX, DONE):
    os.makedirs(d, exist_ok=True)


def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def hangul():
    import win32com.client as win32
    hwp = win32.gencache.EnsureDispatch("HWPFrame.HwpObject")
    # Security module: without it Hangul asks for approval on every file access (see setup-windows.ps1).
    if not hwp.RegisterModule("FilePathCheckDLL", "FilePathCheckerModule"):
        log("WARNING: FilePathCheckerModule not registered; Hangul may show an approval dialog")
    try:
        hwp.XHwpWindows.Item(0).Visible = False
    except Exception:
        pass
    hwp.SetMessageBoxMode(0x00020000 | 0x00000010 | 0x00000100 | 0x00001000)  # auto-answer: OK / Yes / Yes / Yes
    return hwp


def open_doc(hwp, path):
    fmt = "HWPX" if path.lower().endswith(".hwpx") else "HWP"
    if not hwp.Open(path, fmt, "forceopen:true;suspendpassword:true;versionwarning:false"):
        raise RuntimeError("Hangul refused to open " + path)


def run_job(hwp, jid, job):
    t0 = time.time()
    src = os.path.join(INBOX, jid + ".hwpx")
    if not os.path.exists(src):
        src = os.path.join(INBOX, jid + ".hwp")
    res = dict(id=jid, ok=False, hangul_version=None, pages=None, pdf=None, roundtrip=None, error=None)
    try:
        res["hangul_version"] = str(hwp.Version)
        open_doc(hwp, src)
        res["pages"] = int(hwp.PageCount)
        if "pdf" in job.get("ops", ["pdf"]):
            pdf = os.path.join(OUTBOX, jid + ".pdf")
            if not hwp.SaveAs(pdf, "PDF", ""):
                raise RuntimeError("SaveAs PDF failed")
            res["pdf"] = os.path.basename(pdf)
        if "roundtrip" in job.get("ops", []):
            resaved = os.path.join(OUTBOX, jid + ".resaved.hwpx")
            rt = dict(saved=bool(hwp.SaveAs(resaved, "HWPX", "")), reopened=False, pages_after=None)
            hwp.Clear(1)
            open_doc(hwp, resaved)
            rt["reopened"] = True
            rt["pages_after"] = int(hwp.PageCount)
            res["roundtrip"] = rt
        res["ok"] = True
    except Exception as e:  # noqa: BLE001 - report everything back to the Mac
        res["error"] = "%s: %s" % (type(e).__name__, e)
        log(traceback.format_exc())
    finally:
        try:
            hwp.Clear(1)  # close without saving
        except Exception:
            pass
    res["seconds"] = round(time.time() - t0, 1)
    return res


def main():
    log("worker start, python %s" % sys.version.split()[0])
    hwp = None
    while True:
        jobs = sorted(f for f in os.listdir(INBOX) if f.endswith(".job.json"))
        for jf in jobs:
            jid = jf[: -len(".job.json")]
            try:
                job = json.load(open(os.path.join(INBOX, jf), encoding="utf-8"))
            except Exception:
                continue                                   # still being written
            if hwp is None:
                hwp = hangul()
            res = run_job(hwp, jid, job)
            if res["error"] and "RPC" in res["error"]:      # Hangul died: restart it next time
                hwp = None
            tmp = os.path.join(OUTBOX, jid + ".result.json.tmp")
            json.dump(res, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            os.replace(tmp, os.path.join(OUTBOX, jid + ".result.json"))
            for f in os.listdir(INBOX):
                if f.startswith(jid + "."):
                    os.replace(os.path.join(INBOX, f), os.path.join(DONE, f))
            log("%s ok=%s pages=%s %.1fs %s" % (jid, res["ok"], res["pages"], res["seconds"], res["error"] or ""))
        time.sleep(1)


if __name__ == "__main__":
    main()
