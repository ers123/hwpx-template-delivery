---
name: hwpx-template-delivery
description: 한글(HWP/HWPX) 문서를 양식으로 삼아 새 내용을 같은 서식의 편집 가능한 HWPX(필요하면 HWP)로 만든다. 보고서·계획서·공문·가정통신문 같은 본문 양식에 내용을 붓고, 신청서·이력서·견적서·영수증 같은 입력 칸 서식을 채우고(표 칸, 문장 안 빈칸, 반복 행, 합계), 이미 있는 문서의 문구·문단·표 행을 바꾼다. "이 한글 양식에 맞춰", "hwp 템플릿에 내용 넣어줘", "서식 그대로", "이력서/견적서 채워줘", "한컴 문서로 납품"처럼 .hwp/.hwpx 파일을 양식으로 지목할 때 사용한다. 내용 원본은 PDF, DOCX, Markdown, XLSX 무엇이든 된다. Use when a Hangul (Hancom) HWP/HWPX file is the template and content must be poured into it, form blanks filled, or an existing document edited, keeping the template's formatting. Not for plain text extraction or HWP-to-PDF conversion alone.
license: MIT
compatibility: Python 3.11+. HWPX 만들기는 Windows·macOS·Linux 어디서나 된다. 한글 렌더·.hwp 저장·목차 쪽번호·차트 범례 읽기는 Windows 10/11 + 한컴오피스 한글 2022 이상.
metadata:
  version: "0.9.0"
---

# HWP/HWPX 양식에 내용 넣기

## 0. 먼저 양식을 잡는다 (어떤 보고서든)
`$PY $SKILL/scripts/learn-template.py 보고서.hwp|hwpx 작업폴더`(`$PY`, `$SKILL`은 아래 흐름 참고) → `template.hwpx`(양식 원본), `content.json`(보고서 내용 블록), `learn.json`(되살리기 합격 시험). **`lossless: true`가 아니면 그 양식으로 작업하지 않는다.** 새 작업은 `content.json`을 고쳐서 구성한다: 손대지 않은 블록은 원본 그대로 복사되고, 바뀐 글은 글자 모양을 유지하며, 행·열이 같은 표는 바뀐 칸만 고친다. `source`·`mark`·`sig`·`original`은 지우거나 고치지 않는다. `keep` 블록은 스킬이 이해하지 못해 그대로 옮기는 부분이다(새로 만들 수는 없다).

## 원칙
- **모양은 양식, 내용은 사용자 원본.** 글꼴·크기·색·표·머리말은 양식 그대로, 숫자와 문장은 원본에서 그대로 옮긴다(원문 오타도 고치지 않고 보고한다).
- **양식 XML을 복제해 고친다.** 본보기 문단·표·셀을 복사해 글자만 바꾼다. 서식(charPr/paraPr/style)을 새로 만들지 않는다.
- **끝났다고 말하기 전에 확인한다.** 구조 검증이 통과해도 "완료"가 아니다. 아래 전달 체크리스트의 항목별로 한 일과 못 한 일을 적는다.

## 준비
```bash
SKILL=<이 스킬 폴더>
PY=<파이썬 3.11+>   # 순서: 환경 변수 HWPX_PYTHON → $SKILL/.python-path 에 적힌 경로(설치한 PC에만 있음) → requirements.txt를 설치한 python
```
설치: `python -m pip install -r $SKILL/scripts/requirements.txt`. 기본 환경은 **Windows + 한컴오피스 한글 2022 이상**이다(한글 문서를 쓰는 사람 대부분의 환경. 2024 등 상위 버전도 같은 COM 자동화를 쓴다. 시험은 2022에서 했다). 처음 쓰는 PC면 `$PY $SKILL/scripts/win/doctor.py 양식.hwpx`로 빠진 것(패키지, 한글 연결, 보안 모듈, 양식 글꼴)을 먼저 보고, 고칠 수 있는 것(패키지, 무료 글꼴 설치)은 고친 뒤 시작한다. 한글 없이도 1~4단계는 어디서나 돈다(Windows·macOS·Linux).
렌더·`.hwp` 저장·쪽번호 갱신·차트 범례 읽기만 Windows + 한글이 필요하다. macOS에서는 무료 한컴 Viewer로 렌더해 눈으로 확인하고 그 PDF로 쪽번호를 채울 수 있다(`references/verification.md`, `update-toc.py --pdf`). 한컴 보안 모듈(FilePathCheckerModule)을 등록해 두면(`scripts/win/setup-windows.ps1` 안내) 파일 접근 확인 창이 뜨지 않는다. 등록하지 않았으면 열고 저장하는 파일마다 확인 창이 뜬다. 사용자가 맡기면 `HWPX_ALLOW_PROMPT=1`을 두고 실행한다: `hancom_finalize.py`가 `scripts/win/allow-prompt.ps1`을 띄워 이번 실행이 열고 저장하는 파일의 정확한 경로에만 "접근 허용"(이 파일만, "모두 허용"은 누르지 않음)을 누르고, 다른 창은 그대로 두며, 모든 동작을 `LOG.allow.log`에 남기고 실행과 함께 끝난다. 사용자가 맡기지 않았으면 무인 실행 전에 알린다. 썼으면 보고에 적는다. 경로는 스크립트가 절대경로로 바꿔 넘긴다.
렌더 전에 양식이 실제 글자에 쓰는 글꼴이 설치돼 있는지 `doctor.py`로 확인한다(한컴오피스 폴더의 글꼴 포함). 없으면 쪽 나눔이 달라지니 설치하고 렌더한다.
양식 원본은 읽기만 한다. 산출물은 작업 폴더에 쓴다.

## 어떤 방식인가 (먼저 정한다)
| 사용자가 원하는 것 | 방식 | 도구 |
|---|---|---|
| 보고서 양식에 새 장·새 보고서를 넣는다(원고가 Markdown, 그림·표 데이터가 CSV/XLSX) | **양식 학습 붓기** (먼저 검토) | `pour.py` |
| 양식에 새 내용을 부어 문서를 만든다(보고서·공문·통신문) | **붓기** | `extract-content.py` → `compose.py` (`blocks`) |
| 입력 칸이 있는 서식을 채운다(신청서·이력서·견적서·영수증) | **채우기** | `compose.py` (`fields`, `tables`, `slots`) |
| 이미 있는 문서에서 문구 몇 곳만 바꾼다 | **문구 바꾸기** | `patch-text.py` |
| 이미 있는 문서에 문단·표 행을 더하거나 뺀다 | **구조 편집** | `edit-doc.py` |
| 입력이 `.hwp`(바이너리) | 먼저 변환 | `convert-hwp.py`(한글 없이) 또는 `hancom_finalize.py tohwpx` |
| 결과를 `.hwp`로 | 마무리 | `hancom_finalize.py tohwp` |

`extract-content.py`가 `suggest_mode`("fill"/"pour")를 알려 준다. "fill"인 양식에 본문을 부으면 서식 아래에 덧붙고 겹친다. 추천값은 참고용이다: 작성 안내 쪽이 붙은 신청서는 "pour"로 나올 수 있으니, 사용자가 칸을 채워 달라고 했으면 채우기로 한다(`blocks` 없이 `slots`·`fields`만 주면 문서 전체가 그대로 남는다). 라벨과 쓰는 자리가 한 칸인 서식, `[  ]` 상자 채우기는 `references/composer-details.md`의 입력 칸 서식.

## 흐름 (양식 학습 붓기: `pour.py`)
어떤 보고서 양식이든 그 양식이 가진 형식을 배워서 원고를 옮긴다. 형식은 양식에서 배우고, 스킬에 미리 정해 둔 것은 없다.
1. `$PY $SKILL/scripts/pour.py TEMPLATE.hwpx 원고.md 작업폴더 [--before "요약 첫 제목" | --after TEXT | --replace-body (TEXT는 간지·상자 안 글자도 된다)] [--retitle "옛 제목=>새 제목"] [--front-retitle "옛=>새
줄바꿈"] [--figure-data 데이터폴더] --compose OUT.hwpx [--render]`
2. **양식 학습** (`formats.json`): 본문 문단·표를 종류별로 묶는다. 종류는 절 제목, 제목(단계), 글머리(단계), 본문, 라벨 상자, 그림·표 캡션, 그림 블록(단위 줄 + 그림), 숫자 표, 글 표, 주석, 빈 줄이다. 종류마다 앞에 무엇이 오는지와 사이에 어떤 빈 줄이 끼는지도 배운다. 스타일 이름(예: "주)", "그림제목")도 근거로 쓴다.
3. **원고 읽기**: `##` 절, `###` 제목, `-` 글머리(들여쓰기 = 단계), `**굵은 한 줄**` 라벨, "그림/표 N |" 캡션, "(단위 …)" 단위(다음 그림·표에 들어감. 그림·표 바로 아래에 쓰고 다음이 그림·표가 아니면 그 위의 것에 들어감), 그림 바로 위 한 줄(양식의 그림 상자에 질문·제목 띠가 있으면 그 띠로), `![](그림)`, `| 표 |`, "주:/자료:" 주석, "가)" 소제목, `[^n]` 각주, `**머리말**` 굵은 글씨.
4. **배치** (`plan.md`): 원고의 각 블록에 같은 종류의 양식 형식을 붙인다. 같은 종류는 문서 전체에서 한 모양으로 쓴다. 장마다 같은 종류를 다르게 쓰는 양식(요약 장의 글자 제목과 분석 장의 상자 제목처럼)에 끼워 넣을 때는, 넣는 곳과 같은 장의 형식을 쓴다. 복제한 문단에 머리말·꼬리말 정의가 있으면 떼어 낸다(새 블록은 그 자리의 머리말을 따른다). 다만 양식이 맥락에 따라 다른 모양을 쓰면 그 규칙을 따른다(예: 라벨 상자 뒤의 글머리, 표 뒤 제목의 쪽 나눔). **`plan.md`를 읽고 이상한 배치는 `content.json`의 `like`(본보기 문단 번호)를 고친다.**
5. **차트**: 그림에 데이터(같은 이름의 CSV/XLSX: `--figure-data`, 그림 옆, `data/`)가 있으면 양식 차트 그림에서 배운 모양(색, 글꼴, 지면 기준 글자 크기, 범례의 계열 순서와 색)으로 다시 그린다(`data_chart.py`). 차트 종류(막대, 100% 누적, 묶은 막대, 패널, 합계 강조)는 데이터 모양이 정한다. `--charts native`면 한글에서 값을 고칠 수 있는 차트 개체로 넣고, `--figures-only`를 더하면 그림만 모은 편집용 파일이 된다. `--charts keep`이면 주어진 그림을 그대로 쓴다. 표·그림 데이터를 엑셀로 넘길 때는 `export-xlsx.py 작업폴더/content.json OUT.xlsx`. 규칙과 한글 차트 개체의 우회 방법은 `references/charts.md`.
6. **구성**: 새 블록은 모두 양식 문단을 복제해 만든다(`like`). 표는 양식 표의 머리·합계·본문·마지막 행 모양으로 다시 짠다. 각주는 양식의 각주 스타일로, 굵은 글씨는 양식에 이미 있는 굵은 글자 모양으로 만든다. 서식은 새로 만들지 않는다.
7. **목차**: 새 내용이 들어간 장의 목차 목록을 그 장의 절 제목으로 다시 쓴다. 목록이 길어져 목차 상자가 커지면, 같은 표에서 내용보다 높게 잡힌 행의 여백을 먼저 줄인다(경고로 보고). 목차·표지의 좁은 상자에 들어갈 긴 제목은 `--front-retitle "옛=>새
둘째 줄"`로 줄을 나누면 상자가 그만큼 커진다. `--render`면 쪽번호까지 채운다(쪽마다 반복되는 머리말·꼬리말 글자는 제목으로 보지 않는다). 양식 본문에 없는 장의 목차 항목은 양식의 쪽번호 그대로 두고 보고한다. 목차가 장마다 나뉘지 않은 한 목록(여러 쪽·여러 칸에 걸친 목차)이면, 목차 항목을 본문 제목과 차례대로 맞춰 새 내용 바로 앞 항목 뒤에 새 절·제목 항목을 넣는다. 같은 단계의 기존 항목(글자 모양, 들여쓰기, 점선)을 복제하고, 목차에 없는 깊이의 제목은 넣지 않는다. `--replace-body`면 목차를 새 제목만으로 다시 쓰고, 항목이 모두 빠진 목차 쪽은 지운다. 렌더 후 목차 상자가 쪽을 넘어 가려진 항목이 있으면 `attention`에 나온다. `--before/--after`의 글이 본문에 여러 번 나오면(요약 장과 분석 장의 같은 제목) 멈추고 후보를 보여 준다: `"제목@2"`처럼 몇 번째인지 붙인다.
8. **`--render`** (Windows + 한글): 렌더 → 쪽 끝에 홀로 남은 제목·캡션에 쪽 나눔(`fix-pages.py`) → 다시 구성. 이를 최대 4회 반복한 뒤 목차 쪽번호(`update-toc.py`)를 채우고 `OUT.pdf`를 만든다.
9. 마무리는 아래 5~6단계(검증, `.hwp`)와 같다.

## 흐름 (붓기·채우기)
1. **변환(.hwp일 때)**: `$PY $SKILL/scripts/convert-hwp.py IN.hwp OUT.hwpx` (python-hwpx로 변환, 한글 불필요; 보고서가 unconverted/dropped를 알리면 사용자에게 보여 주고 멈춘다).
2. **분석·추출**: `$PY $SKILL/scripts/extract-content.py TEMPLATE.hwpx --out content.json` — `keep_first`(그 앞은 그대로 보존), `slots`(표지·머리 글조각), `fields`(입력 칸, 라벨 포함), `suggest_mode`, 양식 본문 블록. 양식의 역할(제목·글머리·표)은 자동 추정한다.
3. **내용 작성**: `compose.py --contract`로 내용 JSON 규칙, `--example`로 예시를 본다. 붓기는 `blocks`(heading·bullet·note·table·chart·picture), 채우기는 `fields`(칸·문장 빈칸·`choose`로 체크박스)·`tables`·`slots`, 양식에 있는 차트는 `charts`로 데이터·크기를 바꾼다. 합계·세액은 `tables[].total`이 정확히 더한다.
4. **구성**: `$PY $SKILL/scripts/compose.py TEMPLATE.hwpx content.json OUT.hwpx` — 출력 JSON의 `errors`가 있으면(종료 코드 1) 전달 금지. `warnings`는 전부 읽고 처리하거나 보고한다.
5. **검증(Windows + 한글)**: `hancom_finalize.py render OUT.hwpx OUT.pdf LOG.json`(쪽수 대조) → `verify-pdf.py content.json OUT.pdf`(누락·쪽 밖 글자). 정적 차례·표 목차·그림 목차가 있으면 `update-toc.py OUT.hwpx FINAL.hwpx --hancom`(쪽번호 채우기). 한글이 없으면 구조 검증(`validate_hwpx.py`, compose가 자동 실행)까지만 했다고 적는다.
6. **.hwp가 필요하면** `hancom_finalize.py tohwp`.

## 멈춤 규칙 (이때는 만들지 않고 사용자에게 알린다)
- 암호·배포용(DRM) 문서, 손상된 파일, 변환 보고서에 손실이 있는 `.hwp`.
- `compose.py`의 `errors`가 있다. 이 상태의 파일을 "완성"이라고 하지 않는다.
- 양식에서 본문·칸·표 어느 것도 찾지 못했다(역할 없음 경고 다수) — 결과가 양식과 다를 수 있으니 확인을 받는다.
- 원본 내용이 양식 칸에 안 맞는다는 경고(길이 넘침, 값이 칸보다 많음)를 해소하지 못했다.
- 사용자가 준 양식 파일을 덮어써야 하는 상황. 산출물은 항상 새 파일이다.

## 전달 체크리스트 (답변에 그대로 적는다)
- 한 것: 어떤 방식(붓기/채우기/바꾸기/편집)으로, 어떤 입력에서 무엇을 만들었나.
- 확인한 것: 구조 검증 통과, (한글이 있으면) 렌더 쪽수·누락 0·쪽 밖 글자 0, `.hwp` 재열기.
- 확인하지 못한 것: 한글 렌더를 못 했다면 그 사실, 차트 데이터 편집 창이 비어 있을 수 있다는 점, 쪽번호 0인 차례 등.
- 경고와 가정: `warnings` 요약, 라벨이 모호해 추정한 칸, 값이 길어 넘칠 수 있는 칸.
- 파일 위치와 형식(HWPX/HWP).

## 알려진 한계
- **차트**: 한컴 차트 개체로 만든다. 데이터 편집 창은 비어 있을 수 있다.
- **차례·표/그림 목차**: 쪽번호는 구성 때 0이고 `update-toc.py`로 채운다. 여러 칸에 나뉜 차례(장 라벨 칸 + 항목 칸)는 첫 칸에 몰리므로 확인한다.
- **개요 번호 양식**: `level` 1(장)·2(절)·3(항) 제목이 그 서식을 따르고, `제N장` 표지는 장마다 만들어진다(첫 블록은 장 제목).
- **앞부분**: 표지·제출문·일러두기는 `front`로 바꾼다(서식 고정, 문구 자유). 보고서의 `front_unchanged`가 비거나 남길 이유가 있을 때까지 확인한다.
- **양식 고유 블록**: `compose.py`의 `blocks`만으로는 각주, 캡션·단위 줄이 붙은 그림 표, 라벨 상자, 로마 숫자 절 제목을 새로 만들지 못한다(`keep`으로 옮기기만 함). 이런 형식이 있는 보고서는 `pour.py`를 쓴다. pour.py는 양식에 있는 문단이면 무엇이든 `like`로 복제한다. 양식에 아예 없는 형식(예: 3단계 제목)은 가장 가까운 형식으로 대신하고 `plan.md`에 "fallback"으로 적는다.
- **장 끼워 넣기**: `pour.py --before/--after`로 넣고, 바뀐 장 제목·간지 문구는 `--retitle`로 고친다. 목차는 그 장의 목록만 다시 쓴다. 목차 목록과 장(간지로 나뉜 구간)의 개수가 다르면 목차는 손대지 않고 그대로 둔다.
- **칸 라벨**은 칸의 왼쪽·위쪽 표를 기준으로 추정한다. 한 문단 안 여러 서식 run은 하나로 합쳐진다(경고).
- **미지원**: 중첩 표 안 본문 추출, 다구역 본문 이어 추출.
- **쪽 밀림**: 쪽 끝까지 찬 서식에 긴 글을 넣으면 쪽이 밀린다. 렌더해서 쪽 끝에 홀로 남은 제목·캡션이 없는지 본다.
- **인쇄 설정**: 한글 렌더는 양식에 저장된 인쇄 설정(2쪽 모아찍기 등)을 따르므로 `hancom_finalize.py render`가 임시 사본에서 이를 끄고 렌더한다.

## 참고 (필요할 때만 읽는다)
- `references/charts.md` — 차트 크기·글자·색·범례 순서 규칙, 한글 차트 개체 우회, 엑셀로 넘기기.
- `references/composer-details.md` — 표지·슬롯, 다구역, 그림·차트, 바이트 보존, 차례, 서식만 있는 문서, 입력 칸·문장 빈칸·반복 행, 구조 편집, 감싸는 표 안 본문, 구조 검증 상세.
- `references/legacy-build.md` — 옛 `roles.json` + `build.py` 흐름(macOS 한컴 Viewer 렌더 포함, 스크립트는 `scripts/legacy/`)과 전체 스크립트 표. 양식 진단 도구(`inspect-hwpx.py`, `dump-block.py`, `compare-hwpx.py`, `measure-pdf.py`)는 `scripts/tools/`에 있다.
- `references/windows-utm.md` — macOS에서 Windows VM으로 한글을 돌릴 때만.
- `references/fixtures.md` — 시험한 양식의 종류·규모·결과와 거기서 나온 규칙.
- 외부 프로젝트(Canine89/hwpxskill, jkf87/hwpx-skill, airmang/python-hwpx·hwpx-plugins)에서 아이디어를 가져온 곳은 각 도구 파일 머리말과 `THIRD_PARTY_NOTICES.md`에 적었다. 코드는 복사하지 않았다.
