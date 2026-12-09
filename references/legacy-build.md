# 과거 방식: roles.json + build.py (macOS 한컴 Viewer 렌더 포함)

새 작업은 구성기(compose.py)를 쓴다. 이 문서는 roles.json을 손으로 확인하는 옛 흐름이 필요할 때만 읽는다.

## 준비

```bash
SKILL=<이 스킬 폴더>;  PY=<python-hwpx가 설치된 python>   # 없으면: python -m venv .venv && .venv/bin/pip install -r $SKILL/scripts/requirements.txt
W=<작업 폴더>;  mkdir -p $W/{00-template,02-template-map,03-content,04-build,05-verify}
```

렌더에는 macOS의 "Hancom Office HWP Viewer"와 터미널의 손쉬운 사용(Accessibility) 권한이 필요하다. 양식 파일은 읽기만 하고, 산출물은 모두 `$W` 아래에 쓴다.

**GUI 렌더 규칙.** `render-viewer-pdf.sh`는 화면의 한컴 Viewer에 키 입력을 보낸다. 키는 맨 앞 창으로 가므로 사용자가 Mac을 쓰는 중이면 엉뚱한 창에 입력된다. 사용자가 **이번 실행에 대해** "Mac을 안 쓰고 있다, 렌더해도 된다"고 말했을 때만 `HWPX_RENDER_GUI=1`을 붙여 실행한다. 스스로 켜지 않는다. 허락이 없으면 여기서 멈추고 아래 명령을 사용자에게 넘긴다. 실행 전에 Viewer를 끈다(`osascript -e 'quit app "Hancom Office HWP Viewer"'`). 같은 이름의 창이 열려 있으면 창을 잘못 잡는다.

## 절차

각 단계는 적힌 산출물을 남긴다. 다음 단계는 그 산출물만 읽으면 된다. "멈춤"이라고 적힌 조건에서는 진행하지 말고 사용자에게 보고한다.

**0. 변환** → `00-template/template.hwpx`, `conversion.json`
```bash
$PY $SKILL/scripts/convert-hwp.py 양식.hwp $W/00-template/template.hwpx --report $W/00-template/conversion.json
```
HWPX 입력은 그대로 복사된다. 멈춤: 종료 코드 1(미변환·누락 항목 있음), 2(암호·배포용·손상).

**1. 조사** → `00-template/inventory.json`, `00-template/template.pdf`, `00-template/pages/`
```bash
$PY $SKILL/scripts/tools/inspect-hwpx.py $W/00-template/template.hwpx --out $W/00-template/inventory.json
HWPX_RENDER_GUI=1 $SKILL/scripts/legacy/render-viewer-pdf.sh $W/00-template/template.hwpx $W/00-template/template.pdf   # GUI 렌더 규칙 참조
$PY $SKILL/scripts/tools/measure-pdf.py $W/00-template/template.pdf --png $W/00-template/pages --json $W/00-template/measure.json
```
inventory.json(약 100KB)을 읽는다. 용지·여백, 머리말·꼬리말·쪽번호 위치, 역할 후보(서식 조합별 문단 묶음과 해석된 글꼴·크기·정렬), 표, 그림, 차트 저장 방식이 들어 있다. 멈춤: 종료 코드 1(끊어진 참조).

**2. 역할 지도** → `02-template-map/roles.json`, `roles.md` ([형식](references/role-map.md))
먼저 자동 분석으로 초안을 만든다. 서식 묶음을 표식(○ □ ㅇ - * Ⅰ. 1. 1) 등)과 글자 크기·굵기·정렬로 군집하고 역할별 본보기 문단, 근거, 신뢰도를 낸다. 모든 구역을 보며, 신뢰도 0.6 미만과 못 찾은 역할은 `roles.auto.md`의 "사람이 확인할 것"에 모은다.
```bash
$PY $SKILL/scripts/analyze-template.py $W/00-template/template.hwpx --out $W/02-template-map
```
`roles.auto.json`은 초안이다. 쪽 이미지와 대조해 확인·수정한 뒤 `roles.json`으로 확정한다. 우리가 정답을 아는 양식 3종에서 22/22, 처음 보는 양식 2종에서 7/8이었다(`tests/test_analyze_template.py`). 자동 번호만으로 정한 제목, 장마다 제목 표식이 다른 문서는 틀리기 쉬우니 반드시 눈으로 본다. 역할 후보와 쪽 이미지를 대조해 역할마다 본보기 문단을 하나씩 정한다. 자세히 볼 때는
```bash
$PY $SKILL/scripts/tools/dump-block.py $W/00-template/template.hwpx list --from 80 --to 140   # 최상위 문단 목록
$PY $SKILL/scripts/tools/dump-block.py $W/00-template/template.hwpx table 96                  # 표·그림 구조
$PY $SKILL/scripts/tools/dump-block.py $W/00-template/template.hwpx style c48 p44 b67         # 서식 ID 해석
```
roles.json에는 역할별 본보기와 함께 양식의 짜임새(`structure`: 본문 구역, 표지·띠의 종류, 반복 제목이 머리말·꼬리말에 있는지 바탕쪽에 있는지, 차트 블록의 행 배치, 캡션이 자동 번호인지)를 적는다. 빌더는 이 선언대로 움직인다.
roles.md에는 양식에 **없는** 역할(예: 3단계 제목, 하위 불릿, 자료 출처 줄)과 불확실한 점을 따로 적는다. 표지 배경이 전면 그림이면 그림을 열어 글자가 들어 있는지 적는다.

**3. 내용 추출** → `03-content/content.json`, `review.md`, `content.md`, `charts/` ([형식](references/content-schema.md), [스키마](references/content.schema.json))
원본을 블록 목록으로 옮긴다. 원본 쪽마다 `page_break_hint`를 넣고, 캡션 번호·괄호는 원본 표기 그대로 둔다. PDF는 추출기로 **초안**을 만든다. 추출기는 출발점이지 완성품이 아니다. 스캔 쪽, 벡터 차트, 다단, 선·원 차트는 못 읽고, 표 병합·제목 단계·차트 종류는 추정이다.
```bash
$PY $SKILL/scripts/legacy/extract-pdf-content.py 원본.pdf $W/03-content        # content.json + review.md + charts/*.png
$PY $SKILL/scripts/legacy/check-content.py 원본.pdf $W/03-content/content.json --json $W/03-content/check.json
```
`review.md`의 항목을 쪽 이미지와 하나씩 대조해 content.json을 고친다. 특히 `warn`(빈 차트 계열, 캡션 없는 표·그림, 스캔·벡터 쪽)은 사람이 채워야 한다. DOCX/XLSX/Markdown 원본은 추출기가 없다. 해당 스킬로 텍스트·표를 읽어 같은 형식으로 옮기고, 텍스트로 내보낸 파일을 check-content.py의 SOURCE로 준다.
check-content.py는 스키마, 숫자 양방향, 원문 일치, 원본 줄의 역방향 누락, 블록 순서, 쪽 마커, 차트와 표의 범주·계열 순서를 본다. 멈춤: 종료 코드 1(고칠 목록은 check.json), 2(입력 오류). 다단 쪽이라 순서 검사를 `--skip-order-check`로 껐으면 7단계 보고에 적는다.

**4. 대응과 결정** → `04-build/mapping.md`
내용 블록 종류마다 양식 역할을 적는다. 아래는 스스로 정하지 말고 **사용자에게 묻는다**.
- 대응할 역할이 양식에 없거나 후보가 둘 이상인 블록
- 원본의 번호·기호 체계와 양식의 체계가 다를 때 어느 쪽 표기를 쓸지 (예: "□" 대 "1)", "<표 n>" 대 "[표 n]")
- 머리말·꼬리말의 문구(보고서 제목, 다른 장 이름)처럼 원본에 없는 정보
- 원본 쪽 구성이 양식 서식으로는 한 쪽에 들어가지 않을 때 줄일 대상(차트 높이, 간격 문단)
- **그림 속에 박힌 옛 문구.** 표지 배경 그림 안에 양식의 보고서 제목 같은 글자가 있으면 XML로 바꿀 수 없다. 빌더는 덮지 않고 보고만 한다(`human_checks`). 그림 교체, 가림, 그대로 두기 중 무엇을 할지 묻는다
- 캡션 번호를 양식의 자동 번호 모양으로 낼지(`auto_number`, 예: "그림3-46❘") 원본 표기 글자로 넣을지(`literal`)
- 양식 표지에 목차 자리가 없을 때 목차를 둘 위치
원칙으로 이미 정해진 것(쪽 나눔, 차트 방향, 목차 유무, 쪽번호 시작)은 묻지 않고 원본대로 한다.

**5-a. 구성기 경로 (제목·불릿·표 중심 양식, `build.py`의 차트 블록·표 캡션 문단 구조가 아닌 양식)** → `04-build/output.hwpx`
`build.py`는 "차트 블록 표 + 표 앞 캡션 문단"인 양식에 맞춰져 있다. 캡션이 표 안(`hp:caption`)에 있고 차트가 그림 문단인 양식은 구성기를 쓴다. 분석기의 역할 지도를 그대로 쓰므로 `roles.json`을 손으로 쓰지 않는다.
```bash
$PY $SKILL/scripts/extract-content.py $W/00-template/template.hwpx --out $W/03-content/draft.json   # 양식 자신의 본문을 블록으로 (자기재현 시험용)
$PY $SKILL/scripts/compose.py $W/00-template/template.hwpx $W/03-content/content.json $W/04-build/output.hwpx
```
앞부분(표지·띠·상자·그림)은 그대로 두고 본문 블록만 예시 문단·표를 복제해 채운다. 양식에서 서식 ID를 새로 만들지 않고, 표는 머리행과 열별 본문 셀로 행·병합을 새로 짓고 캡션은 자동 번호를 보존한 채 제목만 바꾼다. 아직 지원하지 않는 것(그림·차트 블록, 한 문단 안 여러 서식 run, 셀 안 중첩 표, 다구역 본문)은 경고로 남긴다. 표 행 높이는 내용 블록의 `row_heights`가 있으면 그것을, 없으면 양식 본문 행의 중앙값을 쓴다(검증 결과는 아래 보고서 참조). 본문 첫 블록의 쪽 나눔은 내용이 아니라 양식이 그 자리에 가진 값을 따른다. 표가 한 쪽을 넘길 것으로 추정되면(셀 글자 수·크기로 높이 추정) 쪽 나눔을 `CELL`로, 머리행 반복을 켜고, 글자처럼 취급을 끈다(양식의 본문 표는 보통 '나누지 않음'+글자처럼 취급이라 그대로 두면 한 쪽 밖의 행이 잘려 사라진다 — 45행 시험에서 확인). 열 수가 양식 표와 다르면 양식 표의 전체 너비를 다시 나눈다. 새 ID는 부호 있는 32비트 안에서 미사용 값만 쓴다.

**5. 빌드와 자체 검사** → `04-build/output.hwpx`, `build_report.json`, `selfcheck.json`
```bash
$PY $SKILL/scripts/legacy/build.py $W/00-template/template.hwpx $W/02-template-map/roles.json $W/03-content/content.json $W/04-build/output.hwpx \
    --report-title "쪽마다 반복되는 보고서 제목" --first-page-number <첫 쪽의 쪽번호> --charts-dir $W/04-build/charts --report $W/04-build/build_report.json
$PY $SKILL/scripts/legacy/selfcheck.py $W/04-build/output.hwpx $W/00-template/template.hwpx $W/03-content/content.json \
    --report $W/04-build/build_report.json --json $W/04-build/selfcheck.json
```
`--first-page-number`는 출력 첫 쪽(표지 포함)의 번호다. 표지에 번호가 찍히지 않고 다음 쪽이 62라면 61을 준다.
차트를 한글에서 편집되는 네이티브 차트 개체로 내려면 `--chart-mode native`를 붙인다(기본 `image`는 PNG 그림. 크기·쪽 맞춤은 같고, Viewer에서 그려지는지 6단계 렌더로 확인한다. [빌드 규칙](references/build-rules.md)의 "네이티브 차트").
특정 차트의 높이를 정하려면 `--chart-height 50=680`(캡션의 번호=PNG 높이 px, 반복 가능)을 붙인다. 쪽 맞춤 계획보다 우선하므로 빌드 후 `warnings`의 tight/overflow를 확인한다.
기본값이 원칙대로다: `--layout source`(원본 쪽 경계에서만 쪽 나눔, 원본에 목차가 있으면 표지에 넣음, 양식의 쪽 크기에 맞게 차트 높이 자동 조정, 캡션은 표·차트와 한 쪽에 묶음), `--chart-orientation source`. `--layout template`은 사용자가 양식의 쪽 규칙을 원한다고 했을 때만 쓴다.
빌더는 "장 표지(표 또는 그림+글상자, 없어도 됨) + 장 제목(2칸 띠 또는 문단) + 제목·불릿·차트 블록·캡션·데이터 표"를 한 장 분량으로 넣는다. 여러 구역 양식은 본문 구역 하나를 골라 쓰고, 반복 제목은 머리말·꼬리말이든 바탕쪽이든 선언된 곳에서 바꾼다. 양식별 값은 모두 roles.json의 `structure`와 `build_profile`로 준다([빌드 규칙](references/build-rules.md)). 스크립트를 고치거나 따로 어댑터를 짜지 않는다. 선언으로 표현할 수 없는 양식(네이티브 차트, 차트 블록이 표가 아닌 양식, 한 번에 여러 장)이면 먼저 사용자에게 알린다.
빌더는 넣은 블록마다 위치와 글자, 의도한 패키지 변경을 `build_report.json`의 `trace`에 남기고 selfcheck는 그 추적으로 검사한다.
`build_report.json`의 `warnings`, `human_checks`, `decisions`, `profile.exemplars_from_profile_fallback`, `page_fit`을 읽는다. 멈춤: selfcheck 실패가 하나라도 있을 때(종료 코드 1), selfcheck가 중간에 죽었을 때(종료 코드 2, JSON에 traceback), 새 양식인데 fallback 목록이 비어 있지 않을 때. `human_checks`가 있으면 4단계로 돌아가 사용자에게 묻는다.

**6. 렌더와 검증** → `05-verify/output.pdf`, `render-check.json`, `pages/`, `report.md` ([검증 절차](references/verification.md))
```bash
HWPX_RENDER_GUI=1 $SKILL/scripts/legacy/render-viewer-pdf.sh $W/04-build/output.hwpx $W/05-verify/output.pdf             # GUI 렌더 규칙 참조
$PY $SKILL/scripts/legacy/check-render.py $W/03-content/content.json $W/05-verify/output.pdf --source 원본.pdf --json $W/05-verify/render-check.json
$PY $SKILL/scripts/tools/measure-pdf.py $W/05-verify/output.pdf --png $W/05-verify/pages --json $W/05-verify/measure.json
$PY $SKILL/scripts/tools/compare-hwpx.py $W/00-template/template.hwpx $W/04-build/output.hwpx > $W/05-verify/package-diff.json
```
- check-render 종료 코드 0: 내용 누락·순서 어긋남이 없고, 원본 쪽 하나가 출력 쪽 하나에 대응한다.
- measure 결과를 양식의 같은 역할 쪽과 비교한다(글꼴 크기, 줄 간격, 표·차트 폭).
- 쪽 이미지를 모두 열어 잘림, 겹침, 빈 쪽, 쪽을 넘는 표, 한 단어만 남은 줄을 확인한다. 차트 이미지 안의 값은 눈으로 content.json과 대조한다.
- package-diff는 양식에서 바뀐 파트 목록이다. `build_report.json`의 `trace.allowed_changes`에 선언된 것(본문, header, content.hpf, 미리보기, 뺀 구역, 제목을 바꾼 바탕쪽)과 같아야 한다. 선언에 없는 변경은 빌더 결함이다.
- `human_checks`에 그림 속 글자가 있었다면 그 쪽 이미지에서 옛 문구가 보이는지 확인한다.
**쪽 맞춤 보정(필수, 1~2회).** 빌더의 쪽 높이 추정은 일부러 보수적이라 차트가 필요 이상 작아지거나, 드물게 쪽이 넘친다. 렌더 실측으로 고친다:
```bash
ARGS=$($PY $SKILL/scripts/legacy/fit-from-render.py $W/04-build/output.hwpx $W/04-build/build_report.json $W/05-verify/output.pdf --json $W/05-verify/fit.json)
# 같은 build.py 명령에 $ARGS(--chart-height / --drop-spacer)를 붙여 다시 빌드 → selfcheck → 렌더 → check-render
```
쪽 수가 원본과 다르면 이 스크립트는 거부한다(먼저 넘친 쪽을 찾아 고친다). 다시 렌더한 뒤 fit-from-render의 모든 쪽 실제 여백이 `--safety-mm`(기본 5mm) 이상이고 제안 값이 현재 값과 같으면 끝이다. 차트를 키워도 빈 줄을 되살리면 자연 높이에 못 미치는 쪽은 빈 줄을 뺀 채로 둔다(차트 가독성이 우선).
결함이 있으면 4단계 결정이나 빌드 인자를 고쳐 5단계부터 다시 한다. 같은 방향으로 두 번 실패하면 역할 지도(2단계)가 맞는지부터 다시 본다.

**7. 보고** → 사용자에게 전달
출력 파일 경로, 통과한 검사와 수치, 4단계에서 정한 것, 남은 결함, **확인하지 못한 것**을 적는다. 한글 편집기에서의 열기·저장·재열기는 이 절차로 확인되지 않는다. 필요한 경우는 [VM이 필요한 때](references/windows-utm.md)를 본다.

## 스크립트

| 파일 | 하는 일 |
|---|---|
| `scripts/convert-hwp.py` | HWP→HWPX 변환과 변환 보고서 |
| `scripts/tools/inspect-hwpx.py` | 양식 인벤토리(요약). `--full`은 모든 문단·셀 |
| `scripts/tools/dump-block.py` | 문단 목록, 문단 XML, 표 구조, 서식 ID 해석 |
| `scripts/compose.py`, `scripts/extract-content.py` | 구성기: 분석기 역할 지도로 양식의 예시 문단·표를 복제해 본문을 채움 / 양식 본문을 블록으로 추출(자기재현 시험) |
| `scripts/patch-text.py` | 이미 있는 HWPX의 글자만 바이트 단위로 바꿈(맞은 `<hp:t>` 안의 바이트와 그 문단의 줄 배치 캐시 제거 외에는 한 바이트도 안 바뀜). 못 찾으면 실패 |
| `scripts/hwpx_bytes.py` | 구역 XML의 요소별 바이트 범위 찾기·이어 붙이기(구성기·패치가 공유) |
| `scripts/render_chart.py` | 차트 PNG 그리기(Pillow). 그림 크기·형식 판별은 `hwpx_parts.py`의 `sniff` |
| `scripts/hancom_finalize.py` | 한글 2022 구동: `.hwp` 저장·재열기 증명, PDF 렌더(쪽수 대조) |
| `scripts/analyze-template.py` | 양식 자동 분석: 역할 지도 초안(`roles.auto.json`)과 확인 목록(`roles.auto.md`). 다구역, 자동 글머리표·번호, 서식 ID가 문단마다 다른 문서 지원 |
| `scripts/legacy/extract-pdf-content.py` | 원본 PDF에서 content.json 초안 추출 (쪽 경계, 제목·불릿, 표와 병합, 차트 그림 자르기) |
| `scripts/legacy/check-content.py` | content.json과 원본의 숫자·문자열 대조 |
| `scripts/legacy/build.py` | 양식 + roles.json + content.json → 출력 HWPX, 빌드 보고서 |
| `scripts/legacy/selfcheck.py` | 빌드 추적과 content.json으로 출력의 패키지·ID·표·차트·내용·쪽 나눔 검사 (렌더 없음) |
| `scripts/legacy/render-viewer-pdf.sh` | 한컴 Viewer GUI를 조작해 PDF 출력 (macOS, `HWPX_RENDER_GUI=1`과 사용자 허락 필요) |
| `scripts/legacy/check-render.py` | 렌더 PDF와 content.json·원본 PDF의 내용·쪽 구성 대조 |
| `scripts/legacy/fit-from-render.py` | 렌더 PDF의 쪽별 실제 여백으로 차트 높이(`--chart-height`)와 빈 줄 제거(`--drop-spacer`) 인자를 계산 |
| `scripts/tools/measure-pdf.py` | 쪽별 글꼴 크기·줄 간격·선 폭·그림 위치 측정, 쪽 이미지 |
| `scripts/tools/compare-hwpx.py` | 두 HWPX의 모든 파트 대조 (양식 대 출력, 편집기 저장 전후) |
| `scripts/legacy/compare-pdf-pixels.swift` | 같은 내용의 두 PDF 픽셀 대조 |


