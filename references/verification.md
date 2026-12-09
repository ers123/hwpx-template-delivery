# 검증 절차

검증은 네 층이다. 앞 층이 통과해야 다음 층으로 간다. 각 층이 무엇을 증명하고 무엇을 증명하지 못하는지 구분해서 보고한다.

| 층 | 도구 | 증명하는 것 | 증명하지 못하는 것 |
|---|---|---|---|
| 1. 패키지 | selfcheck, `inspect-hwpx.py`, `compare-hwpx.py` | ZIP·manifest·ID 참조·표 격자·내용 글자가 맞다 | 화면 모양, 줄바꿈, 쪽 나눔 |
| 2. 렌더 | `render-viewer-pdf.sh` (사용자 허락 필요) | 한컴 Viewer가 열고 그린다 | 한글 편집기에서의 열기·저장 |
| 3. 렌더 대조 | `check-render.py`, `measure-pdf.py`, 쪽 이미지 | 내용 완전성, 원본 쪽 구성, 양식 서식 일치 | 차트 그림 안의 글자(눈으로 확인) |
| 4. 편집 왕복 | BatiOffice 또는 한글 편집기 + `compare-hwpx.py --edits` | 편집·저장 후에도 구조가 유지된다 | 편집기 종류가 다르면 서로 대신하지 못한다 |

## 2. 한컴 Viewer 렌더 (GUI 조작)

```bash
osascript -e 'quit app "Hancom Office HWP Viewer"'        # 같은 이름의 창이 남아 있으면 창을 잘못 잡는다
HWPX_RENDER_GUI=1 scripts/legacy/render-viewer-pdf.sh INPUT.hwpx OUTPUT.pdf
```

**안전 규칙.** 이 스크립트는 사람 손 없이 돌지만 화면의 Viewer에 키 입력을 보낸다. 키는 맨 앞 창으로 간다. 개발 중에 Viewer가 맨 앞이 아닌 상태에서 실행되어 파일 이름 숫자와 Return이 사용자의 터미널에 입력된 일이 있었다.

- 아무도 Mac을 쓰고 있지 않을 때만 실행한다. 에이전트는 사용자가 그 실행에 대해 허락했을 때만 `HWPX_RENDER_GUI=1`을 붙인다. 허락이 없으면 명령을 사용자에게 넘기고 렌더 대조는 PDF를 받은 뒤에 한다.
- 한 번에 하나만 실행한다. 여러 에이전트가 동시에 Viewer를 쓰지 않는다.
- 에이전트가 `open -a`로 Viewer에 문서를 직접 열지 않는다. 창이 쌓여 다음 렌더가 창을 잘못 잡는다.
- 스크립트의 보호 장치: 환경 변수가 없으면 종료 6, 다른 렌더가 실행 중이면 종료 5, 키를 보내기 직전마다 Viewer가 맨 앞이고 기대한 시트가 열려 있는지 확인해 아니면 키를 보내지 않고 종료 4. 문서 창은 닫기 버튼으로 닫는다.

- 필요한 것: macOS, "Hancom Office HWP Viewer" 앱, 실행하는 터미널의 손쉬운 사용 권한(System Events GUI 조작).
- 동작: 파일을 열고 파일 > 인쇄 > PDF 버튼 > 저장 시트에 숫자 이름 입력 > 저장된 PDF를 찾아 OUTPUT으로 옮긴다.
- 이렇게 만든 이유: 인쇄 패널의 PDF 버튼은 접근성 "click"을 무시해서 버튼 가운데 좌표를 누른다. 한글 입력기가 라틴 글자 입력을 바꾸고 붙여넣기도 먹지 않아 파일 이름은 숫자로만 입력한다.
- 실행 중에는 화면과 키보드를 건드리지 않는다. 다른 창이 앞으로 오면 종료 4로 멈춘다.
- 종료 코드 2: 문서 창이 안 뜸(파일을 못 열었거나 대화상자가 가로막음). 3: 저장된 PDF를 못 찾음. 4: 안전 중단. 5: 잠금. 6: 허락 변수 없음. 2~4는 Viewer를 끄고 사용자 허락을 다시 확인한 뒤 실행한다.
- 확인된 결과: 64쪽 보고서 양식을 약 15초에 렌더했고, 같은 파일의 이전 렌더와 `compare-pdf-pixels.swift`로 64쪽 모두 픽셀 차이 0. 출력물을 다시 렌더해도 글자가 같았다.
- Viewer가 없는 환경에서는 렌더 검증을 "미검증"으로 보고한다. LibreOffice는 HWPX를 열지 못한다(`soffice --convert-to pdf` → "source file could not be loaded").

## 3. 렌더 대조

### 내용과 쪽 구성

```bash
scripts/legacy/check-render.py content.json output.pdf --source 원본.pdf [--sub '^<표(\d+)>=>[표\1]'] [--skip-types toc_item]
```

- content.json의 제목·불릿·캡션·표 셀을 문서 순서대로 렌더 글자에서 찾는다(공백 무시). `problems`가 비어야 한다.
- `page_structure.source_page_to_render_pages`가 원본 쪽 → 출력 쪽 대응이다. 기본(`--layout source`)에서는 원본 한 쪽이 출력 한 쪽에만 대응하고 차이가 일정해야 통과한다. 원본에 쪽 개념이 없으면 `--layout template`으로 대응표만 본다.
- `--sub`: 양식 표기에 맞춰 문구를 바꿔 넣은 경우(4단계 결정)에 기대 문자열을 같은 규칙으로 바꾼다. `--skip-types`: 일부러 넣지 않은 블록 종류.
- `--strip`은 머리말 문구가 본문 문자열과 같아 잘못 맞는 경우에만 쓴다. 표지처럼 머리말이 없는 쪽에서는 본문 글자를 지우게 되므로 기본으로 쓰지 않는다.
- `source_diff`의 차이는 모두 설명할 수 있어야 한다: 쪽번호, 머리말·꼬리말, 양식이 붙이는 번호·기호, 단위 줄.
- 확인된 결과(사례 3 v2 렌더): 제목 11, 불릿 23, 캡션 21, 목차 6, 표 셀 595 모두 찾음, 원본 12쪽 ↔ 출력 12쪽 1:1, 원본에만 있는 숫자 0. v1 렌더(17쪽)는 원본 5, 7, 8, 9, 10쪽이 두 쪽으로 갈라져 종료 코드 1.

### 서식 측정

```bash
scripts/tools/measure-pdf.py template.pdf --pages 15,16 --json tpl.json
scripts/tools/measure-pdf.py output.pdf --pages 4,13 --png pages --json out.json
```

같은 역할이 있는 쪽끼리 비교한다. 볼 값: `text`의 글꼴·크기(본문, 제목, 표 글자), `line_pitch_pt`(줄 간격), `rule_x_extents`(표·띠의 좌우 끝), `images`(차트 폭과 위치), `text_bottom_pt`(쪽 아래 여유). 사례 3에서는 본문 12pt·줄 간격 19.2pt, 표 9pt, 표 폭 65.0~530.2pt, 차트 폭 65~500pt가 양식과 같았다.

### 쪽 이미지 확인

`--png`로 만든 쪽 이미지를 모두 연다. 볼 것: 글자 잘림, 겹침, 빈 쪽, 쪽을 넘는 표, 캡션과 표의 분리, 한 단어만 남은 줄, 눌린 자간, 머리말 활성 탭과 꼬리말 문구, 쪽번호 연속, 표지의 머리말·꼬리말 숨김. 차트는 값 라벨을 content.json과 눈으로 대조하고 원본 그림(`crop`)과 종류·방향을 비교한다. 쪽 아래 여유가 20pt 미만이면 다른 한컴 버전에서 넘칠 수 있다고 보고한다.

### 같은 내용의 재현일 때

내용을 바꾸지 않은 변환·재저장은 `swift scripts/legacy/compare-pdf-pixels.swift baseline.pdf actual.pdf`로 144dpi 픽셀 대조를 한다. 종료 코드 0은 차이 0, 1은 차이 있음, 2는 쪽수·크기 불일치나 입력 오류다.

## 1과 4. 패키지 대조 (`compare-hwpx.py`)

```bash
scripts/tools/compare-hwpx.py BEFORE.hwpx AFTER.hwpx [--edits edits.json] [--ignore 'Preview/*']
```

ZIP의 모든 파트를 비교한다. XML(header, section, masterpage, content.hpf, settings, META-INF)은 줄 배치 캐시를 뺀 구조로, 나머지(BinData, Chart, Preview)는 SHA-256으로 본다. 출력의 `changed_xml`, `changed_binary`, `removed_parts`, `added_parts`가 차이 목록이다. 종료 코드 0은 선언한 수정 외 차이 없음, 1은 차이 있음, 2는 입력·선언 오류.

- 양식 대 출력: 바뀐 파트 목록을 보고서에 적는다. 바탕쪽, settings, META-INF가 바뀌었으면 빌더 결함이다.
- 편집 왕복: `edits.json`에 `[{"before": "기존 문장", "after": "기존 문장 [편집 검증]"}]`처럼 의도한 수정을 적는다. 각 문자열은 문서에 한 번만, 한 텍스트 노드 안에 있어야 한다. 목차나 머리말에도 나오는 문구는 고르지 않는다.
- 편집기는 저장하면서 문단 ID, 탭, 그림 이름 같은 속성을 다시 쓴다. `changed_xml`이 나와도 `content_matches`, `table_geometry_matches`, `asset_bytes_match`가 true이고 렌더가 같으면 내용 변화는 없는 것이다. 어떤 속성이 바뀌었는지 적는다.

## 4. BatiOffice 편집·저장·재열기 (선택)

한글 편집기가 없을 때 쓸 수 있는 대체 편집기 확인이다. 한컴 엔진이 아니므로 "한글에서 편집된다"는 근거로는 약하다.

1. 납품본의 시험용 사본을 만든다. BatiOffice 1.0.3에서 새 탭 → AI HWP → 전용 편집기의 파일 → 열기로 연다(앱의 일반 파일 열기는 이 버전에서 문서 탭이 열리지 않았다).
2. 본문 문단 하나와 표 셀 하나에 서로 다른 짧은 표시를 붙인다.
3. 파일 → HWPX 형식으로 저장으로 별도 파일을 만들고 탭을 닫은 뒤 다시 연다.
4. `compare-hwpx.py 사본.hwpx 저장본.hwpx --edits edits.json`을 실행하고, 저장본을 Viewer로 렌더해 표시 영역 밖 차이가 없는지 본다.
5. 표시가 든 파일은 검증 자료로만 보관하고 납품하지 않는다.

편집 화면이 뜨지 않으면 이 층은 "미검증"으로 보고한다.

## 보고서에 꼭 적을 것

- 각 층의 통과 여부와 수치(쪽수, 찾은 블록 수, 측정값).
- 눈으로만 확인한 것(차트 값, 색, 테두리)과 자동으로 확인한 것의 구분.
- 확인하지 못한 것: 한글 편집기에서의 열기·저장·재열기, 다른 한컴 버전·글꼴 환경에서의 쪽 넘침.

### 양식이 캡션 번호를 다시 매기는 경우
roles.json이 `caption: auto_number`이면(양식이 `표3-52❘` 같은 번호를 직접 찍음) content.json의 원본 번호는 렌더에 나오지 않는다. 번호를 바꿔 넣지 말고 떼어낸 뒤 캡션 글만 비교한다:
`--sub '^[<\[](?:표|그림) ?\d+[>\]] ?=>'`
다른 종류는 모두 맞는데 캡션만 0개면 캡션이 빠진 것이 아니라 이 규칙을 안 넣은 것이다.

## 빌드 전·후 보조 검사 (residue-check, preflight, quality-gate)

### `residue-check.py` — 양식 본문이 출력에 남았는지

```bash
scripts/legacy/residue-check.py TEMPLATE.hwpx OUTPUT.hwpx [--content content.json] [--roles roles.json] [--allow 문구 ...] [--old-title 문구 ...] [--json residue.json]
```

양식 본문(모든 구역의 문단과 표 셀, 머리말·꼬리말 제외)의 문단과 문장이 출력 본문에 남아 있으면 찾는다. 10자 이상(공백 제외)은 출력 본문 어디에든 있으면, 그보다 짧은 라벨은 출력의 한 문단과 정확히 같을 때만 잔재로 센다. `--content`에 있는 글, 구분·합계·단위 같은 구조 라벨, `(단위: %)`·`제3장.`·캡션 번호·쪽번호 모양, `--allow`와 roles.json `build_profile.selfcheck.intentional_leftovers`는 제외한다. 양식의 머리말·꼬리말·바탕쪽 글(그리고 `--old-title`, roles.json `structure.running_title.old_title`)이 출력의 머리말·꼬리말·바탕쪽·`Preview/PrvText.txt`에 남아도 잔재다. 종료 코드 1이 잔재, `findings`가 목록. 사례 3(`a`)은 장 탭 라벨 3개(`제1장. 조사 개요`, `제2장. 결과 요약`, `첨부. 설문지`)를 일부러 남기므로 `--allow`로 준다. 그림 속 글자는 못 본다(selfcheck `human_checks`).

### `preflight.py` — 빌드 전 점검

```bash
scripts/legacy/preflight.py TEMPLATE.hwpx ROLES.json CONTENT.json [--json preflight.json]
```

(1) roles.json의 본보기 경로가 양식에서 풀리는가(문단 번호 범위, 뒤따르는 XPath). 내용이 쓰는 역할이나 `build_profile.exemplars`의 역할이 풀리지 않으면 오류, 나머지는 경고. (2) 내용 블록 종류마다 역할이 있는가(제목 단계, 불릿, 표와 표 캡션, 차트와 캡션, 표지, 목차). 역할이 `not present`면 오류. (3) 표 셀 용량: 빌더와 같은 열 너비 배분과 글자 폭 추정으로, 본보기 셀 글자 크기에서 양식 행이 담는 줄 수보다 많이 줄바꿈될 칸을 열마다 가장 나쁜 것 하나씩 경고한다. 빌더가 행을 늘리므로 오류가 아니라 쪽 맞춤 압박의 예고다. 글자 폭은 거친 추정이니 힌트로 읽는다. 종료 코드 1은 오류.

### `quality-gate.py` — 한 장짜리 품질 판정

```bash
scripts/legacy/quality-gate.py --workdir DIR [--hwpx F --pdf F --content-check F --preflight F --selfcheck F --residue F --render-check F --fit F --reviewer-note F --roundtrip F]
```

각 검사의 결과 JSON을 읽어 `DIR/quality.json`에 모은다(아무것도 실행하지 않는다). 상태는 검사마다 따로 `ok | fail | not_run | needs_human`이다: `content_extraction`(check-content), `preflight`, `selfcheck`, `residue`, `render`, `render_check`(check-render, 쪽수가 영수증과 같아야 함), `page_fit`(fit-from-render `--json`의 모든 `real_slack_mm` >= `safety_mm`), `visual_review`(`visual-review.md`가 없으면 `needs_human`), `editor_roundtrip`(없으면 `not_run`, 선택 항목). `render`는 `render-receipt.json`을 쓴다: 입력 .hwpx와 PDF의 sha256, 렌더러 이름, 앱 버전(Viewer의 Info.plist), 시각, 쪽수. 렌더러는 설치된 앱의 값을 적을 뿐 그 PDF를 그 앱이 만들었다는 증명은 아니다(`renderer_asserted`). PDF가 .hwpx보다 오래되면 실패. 전체(`overall`)는 하나라도 `fail`이면 `fail`, 필수 항목이 `not_run`이면 `not_run`, 사람 확인이 남았으면 `needs_human`, 아니면 `ok`. 작업 폴더의 기본 파일 이름은 `output.hwpx`, `render.pdf`, `check-content.json`, `preflight.json`, `selfcheck.json`, `residue.json`, `render-check.json`, `fit.json`, `visual-review.md`, `roundtrip.json`이고 플래그가 우선한다. 종료 코드 0은 `overall`이 `ok`일 때만.
