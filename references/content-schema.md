# content.json 형식

내용 원본을 양식과 무관하게 옮긴 블록 목록이다. JSON 배열이고, 블록은 원본에 나온 순서대로 적는다. 기계가 읽는 정의는 [`content.schema.json`](content.schema.json)(JSON Schema)이고, 이 문서는 그 설명이다. `check-content.py`는 시작할 때 이 스키마로 파일을 검증하고, `check-render.py`·`build.py`·`selfcheck.py`가 같은 형식을 읽는다. 스키마에 없는 필드는 허용되며(무시된다) 알려진 필드는 형식이 맞아야 한다.

**PDF 원본이면** `scripts/legacy/extract-pdf-content.py 원본.pdf $W/03-content`로 초안을 만든다. 초안일 뿐이다. 확신하지 못한 결정은 `review.md`에 모두 적히고, 그 목록과 쪽 이미지를 대조해 content.json을 고친 뒤 `check-content.py`를 통과시킨다. DOCX/XLSX/Markdown 원본은 추출기가 없으므로 손으로 옮기거나 텍스트로 내보낸 파일에서 같은 형식으로 만든다.

## 공통

- `type`은 필수이고 아래 아홉 가지 중 하나다.
- 모든 블록에 `source_page`(정수)와 `source_bbox`([x0,y0,x1,y1], 원본 pt)를 덧붙일 수 있다. 추출기가 넣으며 검사에서 차트 안 글자를 걸러 내는 데 쓴다.
- 문자열은 원문 그대로다. 숫자, 문장, 띄어쓰기, 오타, **캡션 번호와 괄호(`<표 49>`, `<그림 46>`, `표 3.`)**를 바꾸지 않는다. 양식이 `[표 n]`을 쓰더라도 content.json에서는 원본 표기를 둔다. 표기를 바꿀지는 4단계 결정이고 빌드가 처리한다.

## 블록

| type | 필수 | 선택 | 설명 |
|---|---|---|---|
| `page_break_hint` | `page` (정수, 1부터) | `printed_page` | 원본의 이 쪽이 여기서 시작한다. 원본 쪽마다 하나, 그 쪽의 첫 블록 앞에 둔다. 쪽 번호는 1, 2, 3… 순서다. `printed_page`는 지운 쪽번호("62")다. 쪽 구성 검사와 `build.py --layout source`의 기준이다 |
| `chapter_title` | `text` | `number`, `title`, `role` | 장 제목. `text`는 원문 전체(`number` + 공백 + `title`), `role`은 `cover`(표지, 기본) 또는 `running_title_on_body_start`(본문 첫머리에 다시 나온 장 제목). 다른 값은 빌더가 표지로 취급한다 |
| `toc_item` | `text` | `number`, `target_page` | 원본에 목차가 있을 때 한 줄씩. `text`에 번호와 쪽 번호를 넣지 않는다. 원본이 쪽 번호를 적었으면(`제목 ..... 12`) `target_page`에 "12". 목차가 표지 쪽에 있으면 빌더는 표지에 넣는다 |
| `heading` | `level`(1–6), `text` | `number`, `marker` | 제목. `number`는 원문 표기("1.", "2.1", "가.") 그대로이고 번호 없는 제목은 `null`. "□"처럼 번호가 아니라 기호로 시작하는 제목은 `marker`에 적는다. `text`에는 번호·기호를 넣지 않는다 |
| `bullet` | `level`(1–6), `text` | `marker` | 불릿 문단. `text`에 기호를 넣지 않는다. `marker`가 "1)"처럼 숫자를 담으면 검사가 그 숫자도 원본 숫자와 센다 |
| `paragraph` | `text` | | 기호 없는 본문 문단 |
| `note` | `text` | | 자료·주·※·N= 같은 줄 |
| `table` | `rows` | `caption`, `caption_position`, `header_rows`, `repeated_header_rows`, `merges`, `unit`, `note` | 아래 |
| `chart` | `caption`, `chart_type`, `categories`, `series` | `orientation`, `unit`, `base`, `duplicates_table`, `legend_order`, `value_source`, `crop`, `page`, `storage`, `note`, `caption_position` | 아래 |

### table

- `rows`: 문자열의 **직사각형** 2차원 배열. 셀 안 줄바꿈은 공백 하나로 합친다. 병합 때문에 가려진 칸은 `""`다(검사가 확인한다).
- `merges`: **객체** 목록 `{"r": 행, "c": 열, "rowspan": n, "colspan": m}` (0부터 셈, 병합의 왼쪽 위 칸 기준, 병합이 아닌 칸은 적지 않는다). `[행, 열, rowspan, colspan]` 배열이 아니다. 빌더(`build.py`)와 `selfcheck.py`가 `r`/`c`/`rowspan`/`colspan` 키를 읽는다. 격자 밖으로 나가거나 서로 겹치는 병합은 검사 오류다.
- 한 칸에 두 줄이 쌓여 있는 원본 표("235" 위, "(84.5%)" 아래)는 두 행으로 나누고 첫 열을 세로 병합(rowspan 2)한다. 양식의 표로 다시 그릴 수 있는 격자로 옮기는 것이 목적이다.
- `header_rows`: 머리글 행 수(기본 1). `repeated_header_rows`: 표 중간에 머리글이 한 번 더 나올 때 그 행 번호(0부터).
- `caption`: 원문 캡션 전체(번호 포함), 캡션이 없으면 `null`. `caption_position`: `above`/`below`/`none`.
- `unit`: "단위: %"의 값만("%"). `note`: 표 바로 아래 `자료:`/`주)` 줄.

### chart

- `caption`: 원문 캡션 전체(번호 포함). `caption_position`: `above`/`below`/`none`.
- `chart_type`: `bar`(세로 막대), `horizontal_bar`(가로 막대), `stacked_bar`, `horizontal_stacked_bar`, `line`, `area`, `pie`, `doughnut`, `radar`, `scatter`, `combo`, `unknown`. **방향은 `chart_type`에 담는다**(빌더가 `horizontal_bar`를 보고 가로로 그린다). `orientation`(`vertical`/`horizontal`)은 선택 사항이고, 있으면 `chart_type`과 모순이 없어야 한다(검사 오류).
- `categories`: 범주 이름. 표와 같은 순서(원본 그림의 눈금 순서)다. `series`: `[{"name": 계열 이름, "values": [범주마다 값]}]`. 모든 계열의 값 개수는 범주 개수와 같다(값이 없으면 `null`). `unit`: "%", "점" 등. 값이 이미지 안에만 있으면 눈으로 읽어 적고 `value_source`에 "image"라고 적는다.
- `duplicates_table`: 같은 값이 아래·위 표에 있을 때 그 표 캡션의 번호 부분("<표 52>"). 있으면 `check-content.py`가 값, 범주 순서, 계열 순서를 그 표와 대조한다. 같은 제목의 표가 있으면 반드시 적는다.
- `legend_order`: 범례 순서(선택). `crop`: 원본 그림을 잘라 낸 PNG 경로. `page`: 원본 쪽. `storage`: `embedded_raster_image` 또는 `vector`. `base`: "(단위: %, base = …)"의 base. `note`: 판독 메모.
- `series`가 비어 있는 차트는 `check-content.py`가 오류로 보고한다. 추출기가 대응하는 표를 찾지 못한 차트가 이 상태로 나온다.

## 옮길 때 지킬 것

- 숫자, 문장, 띄어쓰기, 오타를 원문 그대로 둔다. 고칠 만한 곳은 `content.md`의 "불확실/주의"에 적는다.
- 쪽 나눔 위치, 블록 순서, 차트 종류와 방향, 목차 유무는 원본 그대로다.
- 차트 값이 그림 안 글자뿐이면 눈으로 읽어 적는다. 이 값은 PDF 텍스트에 없으므로 숫자 토큰 검사에 잡히지 않는다. `duplicates_table`이 있으면 표 값과 대조한다.
- 원본이 DOCX/XLSX/Markdown이면 텍스트로 내보낸 파일을 `check-content.py`의 SOURCE로 준다(쪽 위치가 없어 순서 검사는 건너뛴다). 원본에 쪽 개념이 없으면 `page_break_hint`를 넣지 않고, 6단계에서 `check-render.py --layout template`을 쓴다.
- 스키마에 없는 정보가 필요하면 필드를 추가하고 `content.md`에 적는다. 블록 종류를 새로 만들면 스키마 검사가 거부하므로 먼저 사용자에게 알린다.

## extract-pdf-content.py (추출기)

```bash
$PY $SKILL/scripts/legacy/extract-pdf-content.py 원본.pdf $W/03-content     # content.json, review.md, content.md, charts/*.png
```

PyMuPDF만 쓴다(OCR, GUI 없음). 하는 일: 글자 크기·굵기·번호 패턴·기호로 장 제목·제목·불릿·노트·문단을 가르고 줄바꿈된 줄을 잇는다. `find_tables`로 표를 읽고 셀 상자로 병합을 찾는다. 굵은 행으로 머리글과 반복 머리글을 정한다. `<표 n>`·`[그림 n]`·`표 n.`·`Table n:` 캡션을 가까운 표·그림에 붙인다. 래스터 그림을 PNG로 잘라 차트 블록으로 만들고, 같은 제목의 표에서 범주·계열을 만든다(두 가지 배치만 인식). 쪽번호와 반복 머리말은 지우고 `printed_page`에 남긴다. 번호 줄만 있는 쪽은 목차로 본다.

**마법이 아니다.** 하지 못하는 것: 스캔 쪽(OCR), 벡터 차트(발견만 보고), 다단 읽기 순서, 표 위에 떠 있는 글상자, 각주, 수식. 차트 종류는 막대 모양으로 짐작한 것이고 선·원·누적 차트는 알아보지 못한다. 줄바꿈이 낱말 중간이면 공백이 하나 끼어든다(`check-content.py`는 공백을 무시하므로 통과하지만 원문 표기와 다르다). `review.md`의 모든 항목을 쪽 이미지와 대조하고, 경고(`warn`)는 사람이 채워야 한다.

## 검사: check-content.py

`check-content.py 원본.pdf content.json [--page-number-regex R] [--ignore-line R ...] [--skip-order-check] [--json report.json]`

| 검사 | 내용 |
|---|---|
| schema | `content.schema.json` 검증, 표 직사각형, 병합이 격자 안·비중복·가려진 칸 빈 문자열 |
| numbers | 원본 숫자 토큰 멀티셋 = content 숫자 멀티셋 (양방향) |
| verbatim | 제목·불릿·문단·노트·장 제목·목차·캡션·표 셀이 원본에 그대로 있다 (공백 무시, `unit` 제외) |
| coverage | 역방향: 글자가 있는 원본 줄(쪽번호 제외)이 모두 어떤 블록 안에 있다. 없으면 `unmapped`로 나열 |
| order | 원본 줄을 위에서 아래로 읽을 때 대응 블록이 뒤로 가지 않는다. 다단·표 옆 글이 있으면 `--skip-order-check`를 쓰고 보고에 적는다 |
| pages | `page_break_hint` 수 = 원본 쪽 수, 1부터 순서, 첫 마커 앞에 블록 없음 |
| charts | `duplicates_table`의 범주 순서(오류), 값이 표의 해당 행에 있음(오류), 계열 순서(경고), 계열 길이 = 범주 수, 계열 있음 |

종료 코드: **0** 모두 통과(경고는 남을 수 있고 `warnings`에 나온다), **1** 실패(content.json을 고친다, 숫자를 고치지 않는다), **2** 입력 오류(파일을 못 읽음, 인자 오류). 스키마 오류면 나머지 검사는 하지 않고 1로 끝난다.

## content.md

사람이 읽는 요약이다. 추출기가 쪽별 블록 개요를 만들어 주고, 사람이 "불확실/주의"(판독이 불확실한 곳, 원문 오타, 스키마 밖 필드, 차트 저장 방식)를 덧붙인다.

## 검증 기록 (12쪽 PDF 조사 보고서)

`extract-pdf-content.py` 출력과 손으로 만든 기준 content.json 비교: 블록 종류별 개수 일치(표 12, 차트 9, 제목 11, 불릿 23, 목차 6, 장 제목 2), 표 셀 650/651 정확 일치(남은 한 칸은 낱말 중간 줄바꿈의 공백), 병합 12/12 표 일치, 제목·불릿 100%, 숫자 토큰 433/433, `check-content.py` 통과(종료 코드 0, 빠진 줄 0/379, 순서 위반 0). 같은 검사를 기준 파일에 돌리면 숫자는 433/433이지만 종료 코드 1이다. 기준 파일의 차트 캡션은 `[그림 46]`인데 원본은 `<그림 46>`이어서 캡션 9개가 원문에 없고 그 줄 9개가 빠진 줄로 나온다. 번호 표기는 원본 그대로 두는 것이 위 원칙이다.
