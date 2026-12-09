# hwpx-template-delivery

[한국어](#한국어) | [English](#english)

## 한국어

한글(HWP/HWPX) 문서를 **양식**으로 삼아, 새 내용을 양식과 같은 서식의 편집 가능한 HWPX(필요하면 HWP)로 만드는 Claude 스킬입니다.
양식의 문단·표·셀 XML을 복제해 글자만 바꾸므로 글꼴·크기·표 테두리·머리말이 그대로 유지됩니다. 서식(charPr/paraPr/style)을 새로 만들지 않습니다.

### 상태
- 버전 0.9.0, 시범 배포입니다.
- Windows 11 + 한컴오피스 한글 2022에서 보고서 양식 2종과 처음 보는 공개 행정 신청서 1종(영문판)으로 끝까지 시험했습니다.
- 한글 2024는 같은 COM 자동화를 쓰지만 시험하지 않았습니다.
- 시험 범위는 [references/fixtures.md](references/fixtures.md), 변경 내역은 [CHANGELOG.md](CHANGELOG.md)에 있습니다.

### 할 수 있는 일
- **붓기**: 보고서·계획서·공문 양식에 PDF·DOCX·Markdown·XLSX 내용을 붓기
- **채우기**: 신청서·이력서·견적서의 입력 칸, 문장 안 빈칸, 반복 행, 합계
- **바꾸기·편집**: 기존 문서의 문구 교체, 문단·표 행 추가·삭제(바이트 보존)
- **검증**: 구조 검증(한글 없이), 한글 렌더 PDF로 쪽수·누락 대조, `.hwp` 저장 후 다시 열어 같은지 확인

### 사용 예
Claude Code에서 한글 파일을 양식으로 지목하면 스킬이 불립니다. 예를 들어 이렇게 말합니다.

```text
이 한글 양식에 맞춰 보고서 만들어 줘: 양식.hwpx, 원고.md
```

```text
견적서.hwpx 양식에 이 엑셀 내용을 채워 줘.
```

절차는 [SKILL.md](SKILL.md)에 있습니다.

### 설치 (Windows 권장)
한글 문서는 대부분 Windows + 한컴오피스 한글에서 쓰이므로, 이 스킬도 **Windows 10/11 + 한컴오피스 한글 2022 이상**을 기본 환경으로 삼습니다. 한글 2024 등 상위 버전도 같은 COM 자동화(`HWPFrame.HwpObject`)를 쓰므로 그대로 동작할 것으로 봅니다(시험은 한글 2022에서 했습니다). 이 환경에서 결과를 한글로 렌더해 눈으로 확인하고, `.hwp`로 저장·재열기를 증명하고, 목차 쪽번호를 채우고, 양식 차트의 범례를 읽습니다. macOS·Linux는 아래를 보세요.

1. **파이썬 3.11 이상**: `winget install -e --id Python.Python.3.12`
2. **스킬 받기**: `git clone https://github.com/ers123/hwpx-template-delivery.git %USERPROFILE%\.claude\skills\hwpx-template-delivery`
3. **패키지**: `py -3.12 -m pip install -r %USERPROFILE%\.claude\skills\hwpx-template-delivery\scripts\requirements.txt` (`pywin32` 포함)
   특정 파이썬을 쓰려면 환경 변수 `HWPX_PYTHON`에 경로를 적거나, 스킬 폴더에 `.python-path` 파일(경로 한 줄, git에서 제외됨)을 둡니다.
4. **한글**: 한컴오피스 한글 2022 이상(2024 포함)을 설치하고, 한 번 직접 실행해 첫 실행 창(라이선스·업데이트 안내)을 닫아 둡니다. 자동화 중 그런 창이 뜨면 작업이 멈춥니다.
5. **점검**: `py scripts\win\doctor.py 양식.hwpx` — 파이썬, 패키지, 한글 연결(COM), 보안 모듈, PowerShell 정책, 한국어 OCR(양식 차트 범례를 읽어 계열 순서·색을 맞춤), 데스크톱 세션, 양식 글꼴을 한 번에 확인하고 고칠 방법을 알려 줍니다. 처음 쓰기 전과 PC를 바꿨을 때 돌리세요.

#### 파일 접근 확인 창 ("접근을 허용하십시오")
한글은 자동화 프로그램이 파일을 열거나 저장할 때마다 이 창을 띄웁니다. 두 가지 중 하나로 풉니다.
- **보안 모듈 등록 (권장, 회사 PC)**: 한컴 개발자 사이트의 `FilePathCheckerModule`을 등록하면 창이 아예 뜨지 않습니다. 방법은 `scripts/win/setup-windows.ps1` 머리말에 있습니다.
- **확인 창 자동 응답 (`HWPX_ALLOW_PROMPT=1`)**: 사용자가 맡긴 경우에만 켭니다. `scripts/win/allow-prompt.ps1`이 그 실행이 열고 저장하는 파일의 정확한 경로에만 "접근 허용"을 누릅니다. 이 파일만 허용하고, "모두 허용"은 누르지 않으며, 다른 창은 건드리지 않습니다. 동작은 `LOG.allow.log`에 남고, 실행과 함께 끝납니다.
  - 마우스로 누르는 방식이라 **로그인한 데스크톱 세션**에서만 됩니다. 화면 잠금, 서비스, 로그온하지 않은 예약 작업에서는 동작하지 않습니다.
  - 그룹 정책이 PowerShell 스크립트를 막는 PC에서는 보안 모듈 방식을 쓰세요.
- 확인 창의 알림음은 작업 동안 Windows "시스템 소리"만 잠시 끕니다. 마스터 볼륨은 건드리지 않고, 끝나면 되돌립니다. 끄려면 `HWP_KEEP_SOUNDS=1`.

#### 글꼴
양식이 쓰는 글꼴이 없으면 한글이 다른 글꼴로 바꿔 그려 쪽 나눔과 표 폭이 달라집니다. `doctor.py 양식.hwpx`가 실제 글자에 쓰인 글꼴 가운데 빠진 것을 알려 줍니다. 한컴오피스 폴더(`Hnc\Office <버전>\...\Shared\TTF`)의 글꼴도 찾습니다. 빠진 글꼴은 설치한 뒤 렌더하세요. 관리자 권한이 없으면 사용자 글꼴 폴더(`%LOCALAPPDATA%\Microsoft\Windows\Fonts`)에 설치해도 됩니다.

#### 작업 습관
- 원본 양식이 네트워크 드라이브나 OneDrive에 있으면 로컬 작업 폴더로 복사해서 씁니다. 원본은 읽기만 하고, 산출물은 항상 새 파일입니다.
- 작업 중에는 같은 파일을 한글로 열어 두지 마세요(저장이 막힙니다).
- 납품 형식은 HWPX가 기본이고, `.hwp`가 필요하면 `hancom_finalize.py tohwp`로 저장하면서 다시 열어 같은지 확인합니다. 한글 2014 이하를 쓰는 받는 사람에게는 `.hwp`로 보냅니다.

### macOS·Linux
한글 프로그램 없이도 핵심 작업은 됩니다. 양식을 읽어 서식을 배우고, 내용을 붓거나 칸을 채워 HWPX를 만들고, 구조를 검증하고, 차트를 양식 모양으로 그리는 일은 모두 파이썬만으로 합니다.

설치는 위와 같되, 스킬은 `git clone https://github.com/ers123/hwpx-template-delivery.git ~/.claude/skills/hwpx-template-delivery`로 받습니다.

| 기능 | Windows + 한글 | macOS (한글 없이) | macOS + 한컴 Viewer(무료) |
|---|---|---|---|
| 양식 학습, 붓기·채우기, HWPX 만들기, 구조 검증 | ✓ | ✓ | ✓ |
| 차트 다시 그리기 | ✓ | ✓ | ✓ |
| 양식 차트 범례의 계열 순서·색 따르기 | ✓ (Windows OCR) | 데이터 순서 + 양식 색 | 데이터 순서 + 양식 색 |
| 렌더해 눈으로 확인, 쪽 끝 제목 자동 정리 | ✓ | ✗ | 렌더만 (`scripts/legacy/render-viewer-pdf.sh`) |
| 목차 쪽번호 채우기 | ✓ | ✗ (0으로 남고 보고) | Viewer PDF로 (`update-toc.py --pdf`) |
| `.hwp`로 저장·재열기 확인 | ✓ | ✗ (HWPX로 전달) | ✗ |

한컴 Viewer 렌더는 화면의 앱에 키를 보내는 방식이라 Mac을 쓰지 않을 때만 돌립니다(`references/verification.md`). Windows VM에서 한글을 돌리는 방법은 `references/windows-utm.md`에 있습니다.

### 폴더
- `scripts/`: 지금 쓰는 흐름(`pour.py` 양식 학습 붓기, `compose.py` 붓기·채우기, `patch-text.py`, `edit-doc.py`, `hancom_finalize.py`, 검증)과 그 모듈
- `scripts/tools/`: 양식을 들여다보는 진단 도구(`inspect-hwpx.py`, `dump-block.py`, `compare-hwpx.py`, `measure-pdf.py`)
- `scripts/legacy/`: 옛 `roles.json` + `build.py` 흐름과 그 검사 도구(macOS 한컴 Viewer 렌더 포함, [references/legacy-build.md](references/legacy-build.md))
- `scripts/win/`: Windows 점검(`doctor.py`), 확인 창 자동 응답(`allow-prompt.ps1`), Mac→Windows VM 설정(`setup-windows.ps1`, `hwp_worker.py`)

### 테스트
```bash
python -m pytest tests -q
```
시험 문서는 배포하지 않으므로 받은 그대로 돌리면 실제 양식을 쓰는 시험(약 50개)은 건너뜁니다. 가진 문서로 돌리려면 `HWPX_FIXTURE_DIR`(A.hwpx, B.hwpx 등)과 `HWPX_CORPUS_DIR`(`corpus/`, `bench4/templates/`)을 지정하세요. 없는 문서를 쓰는 시험은 건너뜁니다.

### 한계
[SKILL.md의 "알려진 한계"](SKILL.md#알려진-한계)를 보세요. 각주, 캡션이 붙은 그림 표, 라벨 상자 같은 양식 고유 블록은 `pour.py`가 양식에서 복제해 만들고, `compose.py`의 `blocks`로는 옮기기만 합니다.

### 라이선스
MIT ([LICENSE](LICENSE)). 의존성 중 **PyMuPDF는 AGPL-3.0**입니다. 자세한 내용과 아이디어 출처는 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)에 있습니다.

---

## English

A Claude skill that uses a Hangul (Hancom) HWP/HWPX document as a **template** and produces new, editable HWPX (or HWP if needed) with the template's exact formatting.
It clones the template's paragraph, table, and cell XML and changes only the text, so fonts, sizes, table borders, and headers stay as they are. It does not create new formatting (charPr/paraPr/style).

### Status
- Version 0.9.0, pilot release.
- Tested end to end on Windows 11 + Hangul 2022 (Hancom Office) with two report templates and one unseen public government application form (English edition).
- Hangul 2024 uses the same COM automation but is untested.
- The tested scope is in [references/fixtures.md](references/fixtures.md). Changes are in [CHANGELOG.md](CHANGELOG.md).

### What it does
- **Pour**: put PDF, DOCX, Markdown, or XLSX content into a report, plan, or official-letter template
- **Fill**: input cells of an application, resume, or quotation; blanks inside sentences; repeated rows; totals
- **Replace and edit**: replace wording in an existing document; add or delete paragraphs and table rows (bytes preserved)
- **Verify**: structure check (no Hangul needed); compare page count and missing content against a PDF rendered by Hangul; save as `.hwp`, reopen, and confirm it is the same

### Usage example
In Claude Code, point to a Hangul file as the template and the skill is called. For example, say:

```text
Make a report that follows this Hangul template: template.hwpx, draft.md
```

```text
Fill the quotation template quote.hwpx with the data in this spreadsheet.
```

The procedure is in [SKILL.md](SKILL.md).

### Install (Windows recommended)
Most Hangul documents are used on Windows with Hancom Office Hangul, so this skill assumes **Windows 10/11 + Hancom Office Hangul 2022 or later**. Later versions such as Hangul 2024 use the same COM automation (`HWPFrame.HwpObject`), so they should work as is (the tests were run on Hangul 2022). In this environment the skill renders the result with Hangul for visual checks, proves `.hwp` save and reopen, fills table-of-contents page numbers, and reads the legends of template charts. See below for macOS and Linux.

1. **Python 3.11 or later**: `winget install -e --id Python.Python.3.12`
2. **Get the skill**: `git clone https://github.com/ers123/hwpx-template-delivery.git %USERPROFILE%\.claude\skills\hwpx-template-delivery`
3. **Packages**: `py -3.12 -m pip install -r %USERPROFILE%\.claude\skills\hwpx-template-delivery\scripts\requirements.txt` (includes `pywin32`)
   To use a specific Python, set its path in the environment variable `HWPX_PYTHON`, or put a `.python-path` file (one line with the path, excluded from git) in the skill folder.
4. **Hangul**: install Hancom Office Hangul 2022 or later (2024 included). Run it once by hand and close the first-run windows (license and update notices). Such a window stops automation when it appears.
5. **Check**: `py scripts\win\doctor.py template.hwpx` checks Python, packages, the Hangul connection (COM), the security module, the PowerShell policy, Korean OCR (reads template chart legends to match series order and colors), the desktop session, and the template's fonts in one run, and tells you how to fix problems. Run it before first use and when you change PCs.

#### File access prompt ("접근을 허용하십시오")
Hangul shows this prompt each time an automation program opens or saves a file. Solve it in one of two ways.
- **Register the security module (recommended, company PCs)**: if you register `FilePathCheckerModule` from the Hancom developer site, the prompt never appears. The steps are in the header of `scripts/win/setup-windows.ps1`.
- **Automatic prompt answer (`HWPX_ALLOW_PROMPT=1`)**: turn it on only when the user has handed this over. `scripts/win/allow-prompt.ps1` clicks "접근 허용" (allow access) only for the exact paths of files that run opens and saves. It allows only that file, never clicks "allow all", and does not touch other windows. Its actions are logged in `LOG.allow.log`, and it ends with the run.
  - It works by mouse clicks, so it works only in a **logged-in desktop session**. It does not work with a locked screen, a service, or a scheduled task without logon.
  - On PCs where group policy blocks PowerShell scripts, use the security module.
- For the prompt's alert sound, only the Windows "system sounds" are muted during the job. The master volume is not touched, and sounds are restored afterward. To turn this off, set `HWP_KEEP_SOUNDS=1`.

#### Fonts
If a font the template uses is missing, Hangul draws with another font, and page breaks and table widths change. `doctor.py template.hwpx` lists the fonts used by actual text that are missing. It also searches the Hancom Office folder (`Hnc\Office <version>\...\Shared\TTF`). Install missing fonts, then render. Without administrator rights, install them in the user font folder (`%LOCALAPPDATA%\Microsoft\Windows\Fonts`).

#### Work habits
- If the original template is on a network drive or OneDrive, copy it to a local working folder first. The original is only read, and the output is always a new file.
- Do not keep the same file open in Hangul while working (saving is blocked).
- HWPX is the default delivery format. If `.hwp` is needed, save with `hancom_finalize.py tohwp`, which reopens the file and confirms it is the same. For recipients using Hangul 2014 or earlier, send `.hwp`.

### macOS and Linux
The core work is possible without the Hangul program. Learning formatting from the template, pouring content or filling cells to make HWPX, checking structure, and drawing charts in the template's style are all done with Python alone.

Install as above, but get the skill with `git clone https://github.com/ers123/hwpx-template-delivery.git ~/.claude/skills/hwpx-template-delivery`.

| Feature | Windows + Hangul | macOS (no Hangul) | macOS + Hancom Viewer (free) |
|---|---|---|---|
| Learn template, pour and fill, make HWPX, check structure | ✓ | ✓ | ✓ |
| Redraw charts | ✓ | ✓ | ✓ |
| Follow series order and colors of template chart legends | ✓ (Windows OCR) | data order + template colors | data order + template colors |
| Render for visual check, auto-fix headings at page end | ✓ | ✗ | render only (`scripts/legacy/render-viewer-pdf.sh`) |
| Fill table-of-contents page numbers | ✓ | ✗ (left as 0 and reported) | from the Viewer PDF (`update-toc.py --pdf`) |
| Save as `.hwp` and confirm reopen | ✓ | ✗ (deliver as HWPX) | ✗ |

The Hancom Viewer render works by sending keys to the app on screen, so run it only when you are not using the Mac (`references/verification.md`). How to run Hangul in a Windows VM is in `references/windows-utm.md`.

### Folders
- `scripts/`: the current flow (`pour.py` template-learning pour, `compose.py` pour and fill, `patch-text.py`, `edit-doc.py`, `hancom_finalize.py`, verification) and its modules
- `scripts/tools/`: diagnostic tools for inspecting a template (`inspect-hwpx.py`, `dump-block.py`, `compare-hwpx.py`, `measure-pdf.py`)
- `scripts/legacy/`: the old `roles.json` + `build.py` flow and its check tools (including the macOS Hancom Viewer render, [references/legacy-build.md](references/legacy-build.md))
- `scripts/win/`: Windows check (`doctor.py`), automatic prompt answer (`allow-prompt.ps1`), Mac-to-Windows VM setup (`setup-windows.ps1`, `hwp_worker.py`)

### Tests
```bash
python -m pytest tests -q
```
Test documents are not distributed, so running as downloaded skips the tests that use real templates (about 50). To run with your own documents, set `HWPX_FIXTURE_DIR` (A.hwpx, B.hwpx, and so on) and `HWPX_CORPUS_DIR` (`corpus/`, `bench4/templates/`). Tests that need a missing document are skipped.

### Limits
See ["알려진 한계" (known limits) in SKILL.md](SKILL.md#알려진-한계). Template-specific blocks such as footnotes, figure tables with captions, and label boxes are made by `pour.py` by cloning them from the template. `compose.py` only moves them through `blocks`.

### License
MIT ([LICENSE](LICENSE)). Among the dependencies, **PyMuPDF is AGPL-3.0**. Details and the sources of ideas are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
