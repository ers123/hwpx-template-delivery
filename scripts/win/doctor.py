"""Check a Windows PC for this skill, before the first delivery: what works, what is missing, how to fix it.

    python scripts/win/doctor.py [TEMPLATE.hwp|hwpx] [--no-hancom]

Checks (each: ok / missing / warn, with the fix):
  python        3.11 or newer
  packages      requirements.txt installed (python-hwpx, lxml, PyMuPDF, Pillow, openpyxl, matplotlib, pywin32)
  hancom        Hangul 2022+ (2024 too) reachable through COM (HWPFrame.HwpObject): starts it, reads the version, quits it
                (--no-hancom skips this; it opens Hangul for a few seconds)
  security      Hancom's file-path security module registered (no file-access prompt at all), else the prompt
                watcher (HWPX_ALLOW_PROMPT=1, scripts/win/allow-prompt.ps1) is the way to run unattended
  powershell    Windows PowerShell present and allowed to run the watcher script (execution policy not blocked by GPO)
  ocr           Windows OCR with a Korean recognizer (reads the legends of the template's chart pictures, so redrawn
                charts take their series order and colours)
  session       an interactive desktop session (the watcher clicks in the desktop: not a service, not a locked screen)
  fonts         every font the template uses is installed (missing fonts move page breaks and change charts)
Exit code 0 when nothing is missing, 1 otherwise. Prints JSON, then a short Korean summary.
"""
import importlib
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
PACKAGES = {"hwpx": "python-hwpx", "lxml": "lxml", "pymupdf": "PyMuPDF", "PIL": "Pillow", "openpyxl": "openpyxl",
            "matplotlib": "matplotlib", "win32com": "pywin32"}


def check_python():
    ok = sys.version_info >= (3, 11)
    return {"state": "ok" if ok else "missing", "found": sys.version.split()[0],
            "fix": None if ok else "Python 3.11 이상 설치: winget install -e --id Python.Python.3.12"}


def check_packages():
    miss = []
    for mod, pkg in PACKAGES.items():
        try:
            importlib.import_module(mod)
        except Exception:
            miss.append(pkg)
    return {"state": "ok" if not miss else "missing", "missing": miss,
            "fix": None if not miss else f'"{sys.executable}" -m pip install -r "{SCRIPTS / "requirements.txt"}"'}


def check_hancom(skip):
    if skip:
        return {"state": "skipped"}
    try:
        import pythoncom
        import win32com.client as wc
        pythoncom.CoInitialize()
        hwp = wc.Dispatch("HWPFrame.HwpObject")
        version = str(hwp.Version)
        registered = None
        try:
            registered = bool(hwp.RegisterModule("FilePathCheckDLL", "FilePathCheckerModule"))
        except Exception:
            registered = False
        hwp.Quit()
        major = int(re.match(r"\d+", version.replace(",", ".")).group(0)) if re.match(r"\d+", version) else 0
        state = "ok" if major >= 12 else "warn"            # 12.x = Hangul 2022, 13.x = 2024; 11.x = 2020 (untested)
        return {"state": state, "version": version, "security_module": registered,
                "fix": None if state == "ok" else "한글 2022 이상(2024 포함)을 권장합니다. 이 버전은 시험하지 않아 렌더·차트 개체 동작이 다를 수 있습니다"}
    except Exception as e:
        return {"state": "missing", "error": str(e)[:200],
                "fix": "한컴오피스 한글 2022 이상(2024 포함) 설치 후 한 번 직접 실행해 첫 실행 창(라이선스·업데이트)을 닫아 두세요"}


def check_security(hancom):
    reg = None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\HNC\HwpAutomation\Modules") as k:
            reg = winreg.QueryValueEx(k, "FilePathCheckerModule")[0]
    except Exception:
        reg = None
    on = bool(hancom.get("security_module")) or bool(reg)
    return {"state": "ok" if on else "warn", "registry": reg,
            "fix": None if on else ("보안 모듈 미등록: 파일을 열 때마다 '접근 허용' 창이 뜹니다. 한컴 개발자 사이트의 "
                                    "FilePathCheckerModule을 등록하거나(scripts/win/setup-windows.ps1 안내), 사용자가 동의하면 "
                                    "HWPX_ALLOW_PROMPT=1 로 실행하세요(이번 실행의 파일만 허용).")}


def check_powershell():
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", "Get-ExecutionPolicy -List | ConvertTo-Json"],
                           capture_output=True, text=True, timeout=30)
        pol = json.loads(r.stdout or "[]")
        gpo = [p for p in pol if p.get("Scope") in (0, 1, "MachinePolicy", "UserPolicy")
               and str(p.get("ExecutionPolicy")) in ("1", "AllSigned", "Restricted", "2")]
        return {"state": "warn" if gpo else "ok", "policies": pol,
                "fix": None if not gpo else "그룹 정책이 스크립트 실행을 막습니다: 보안 모듈 방식을 쓰거나 관리자에게 allow-prompt.ps1 허용을 요청하세요"}
    except Exception as e:
        return {"state": "missing", "error": str(e)[:200], "fix": "Windows PowerShell 5.1이 필요합니다"}


def check_ocr():
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command",
                            "$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]; "
                            "[Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages | ForEach-Object { $_.LanguageTag }"],
                           capture_output=True, text=True, timeout=30)
        langs = r.stdout.split()
    except Exception as e:
        return {"state": "warn", "error": str(e)[:200], "fix": "Windows 10/11의 PowerShell에서 Windows OCR을 쓸 수 있어야 합니다"}
    ok = any(t.lower().startswith("ko") for t in langs)
    return {"state": "ok" if ok else "warn", "languages": langs,
            "fix": None if ok else ("한국어 OCR이 없어 양식 차트의 범례 순서·색을 읽지 못합니다(차트는 데이터 열 순서로 그림). "
                                    "관리자 PowerShell: Add-WindowsCapability -Online -Name \"Language.OCR~~~ko-KR~0.0.1.0\"")}


def check_session():
    name = os.environ.get("SESSIONNAME", "")
    ok = name.lower().startswith(("console", "rdp"))
    return {"state": "ok" if ok else "warn", "session": name or "(none)",
            "fix": None if ok else "로그인한 데스크톱 세션에서 실행하세요(서비스·비로그온 예약 작업에서는 확인 창을 누를 수 없음). 화면 잠금 중에도 누를 수 없습니다."}


def check_fonts(template):
    if not template:
        return {"state": "skipped"}
    path = Path(template)
    try:
        if path.suffix.lower() == ".hwp":
            return {"state": "skipped", "note": "HWP: learn-template.py 로 HWPX로 바꾼 뒤 그 파일로 다시 점검하세요"}
        head = zipfile.ZipFile(path).read("Contents/header.xml").decode("utf-8")
    except Exception as e:
        return {"state": "missing", "error": str(e)[:200]}
    z = zipfile.ZipFile(path)
    used_chars = set()
    for n in z.namelist():                                      # the character shapes the document really uses
        if re.fullmatch(r"Contents/(section\d+|masterpage\d+)\.xml", n):
            used_chars |= set(re.findall(r'charPrIDRef="(\d+)"[^>]*>\s*<hp:t>\s*[^<\s]', z.read(n).decode("utf-8")))   # with text
    fonts = {}                                                  # (lang, id) -> face
    for lang, body in re.findall(r'<hh:fontface lang="(\w+)"[^>]*>(.*?)</hh:fontface>', head, re.S):
        for fid, face in re.findall(r'<hh:font id="(\d+)" face="([^"]+)"', body):
            fonts[(lang, fid)] = face
    faces = set()
    for cid, body in re.findall(r'<hh:charPr id="(\d+)".*?(<hh:fontRef [^>]*/>)', head, re.S):
        if cid in used_chars:
            for lang, attr in (("HANGUL", "hangul"), ("LATIN", "latin")):
                m = re.search(attr + r'="(\d+)"', body)
                if m and (lang, m.group(1)) in fonts:
                    faces.add(fonts[(lang, m.group(1))])
    faces = sorted(faces)
    sys.path.insert(0, str(SCRIPTS))
    import data_chart as DC
    missing = [f for f in faces if not DC.font_file(f)]
    return {"state": "ok" if not missing else "missing", "faces": faces, "missing": missing,
            "fix": None if not missing else "양식 글꼴을 설치하세요(없으면 쪽 나눔이 달라짐): " + ", ".join(missing)}


def main():
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8")
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    res = {"python": check_python(), "packages": check_packages()}
    res["hancom"] = check_hancom("--no-hancom" in sys.argv or res["packages"]["state"] != "ok")
    res["security"] = check_security(res["hancom"])
    res["powershell"] = check_powershell()
    res["ocr"] = check_ocr()
    res["session"] = check_session()
    res["fonts"] = check_fonts(args[0] if args else None)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    names = {"python": "파이썬", "packages": "패키지", "hancom": "한글", "security": "확인 창", "powershell": "PowerShell",
             "ocr": "글자 인식(OCR)", "session": "데스크톱 세션", "fonts": "글꼴"}
    print()
    for k, v in res.items():
        mark = {"ok": "✓", "warn": "!", "missing": "✗", "skipped": "-"}[v["state"]]
        print(f"{mark} {names[k]}" + (f": {v['fix']}" if v.get("fix") else ""))
    return 1 if any(v["state"] == "missing" for v in res.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
