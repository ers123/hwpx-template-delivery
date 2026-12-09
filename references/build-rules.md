# 빌드 규칙

`scripts/legacy/build.py`와 `scripts/legacy/selfcheck.py`가 따르는 규칙이다. 빌더를 고치거나 다른 구조의 양식용으로 새로 짤 때도 이 규칙을 지킨다.

## 양식의 짜임새: roles.json `structure`

빌더는 양식이 어떻게 짜여 있는지를 roles.json의 `structure`에서 읽는다. `structure`가 없는 roles.json은 사례 3 양식(한 구역, 표로 된 장 표지, 2칸 띠, 머리말·꼬리말 ctrl)으로 취급한다. 새 양식은 반드시 `structure`를 적는다.

```json
"structure": {
  "body_section": 0, "other_sections": "drop",
  "cover": {"kind": "native_shapes",
            "slots": [{"value": "title"}, {"value": "number", "fmt": "{n:02d}"}],
            "toc": {"kind": "textbox", "clone_shape": 0, "x": 26185, "y": 37400, "w": 29500, "h": 9000,
                    "line_exemplar_path": "section0.xml /hs:sec/hp:p[13]/hp:run/hp:tbl/hp:tr[2]/hp:tc[3]/hp:subList/hp:p[2]",
                    "line_fmt": "{number} {text}"}},
  "band": {"kind": "paragraph", "text_fmt": "{text}"},
  "running_title": {"where": "masterpage", "old_title": "양식의 옛 보고서 제목"},
  "chart_block": {"caption": "above", "picture_row": 1, "note_row": 0, "note_fmt": "(단위 : {unit})"},
  "captions": {"table": {"mode": "auto_number"}, "figure": {"mode": "auto_number"}},
  "metrics": "auto"
}
```

| 키 | 값 | 뜻 |
|---|---|---|
| `body_section` | 숫자 | 본보기를 가져오고 새 본문을 넣을 구역(spine 순서, 0부터) |
| `other_sections` | `drop` / `keep` | 나머지 구역을 뺄지 그대로 둘지. `drop`이면 그 구역만 쓰던 바탕쪽도 함께 빠지고 manifest·spine·`secCnt`·`container.rdf`를 맞춘다 |
| `cover.kind` | `table` / `native_shapes` / `none` | 장 표지 본보기의 생김새. 어느 쪽이든 본보기 안의 글 든 문단을 문서 순서대로 `slots`에 대응시킨다 |
| `cover.slots[]` | `value`: `number`/`title`/`text`, `fmt` | 그 문단에 넣을 값과 표기. `fmt`에는 `{n}`(정수), `{num}`, `{title}`, `{text}`를 쓴다 |
| `cover.toc.kind` | `cell` / `textbox` / `none` | 원본에 목차가 있을 때 표지 어디에 넣는지. `cell`: 표지 표의 제목 아래 칸. `textbox`: 표지의 글상자 하나를 복제해 `x,y,w,h`(HWPUNIT, 용지 기준)에 두고 `line_exemplar_path` 문단을 줄마다 복제. `none`: 넣지 않는다(selfcheck가 누락으로 잡는다) |
| `band.kind` | `table2` / `paragraph` / `none` | 본문 첫머리의 장 제목. `table2`: 번호 칸 + 제목 칸(`number_fmt`, `title_fmt`). `paragraph`: 문단 하나(`text_fmt`) |
| `running_title.where` | `ctrl` / `masterpage` / `none` | 쪽마다 반복되는 보고서 제목이 있는 곳. `ctrl`: 표지·띠 문단에 달린 머리말·꼬리말. `masterpage`: 본문 구역의 바탕쪽. `old_title`을 `--report-title`로 바꾼다 |
| `chart_block` | `caption`: `row`/`above`/`below`, `caption_row`, `picture_row`, `note_row`(없으면 null), `note_fmt` | 차트 블록 표의 행 배치. 캡션이 표 밖 문단이면 `figure_caption` 역할을 쓴다 |
| `captions.<table\|figure>.mode` | `literal` / `source` / `auto_number` | `literal`: `caption_fmt`로 번호와 제목을 글자로 넣는다. `source`: 원문 그대로. `auto_number`: 양식의 자동 번호 문단을 쓰고 제목만 넣는다. 번호 시작값을 원본의 첫 번호로 맞춘다(`header.xml` numbering의 `start`) |
| `metrics` | `profile` / `auto` | 쪽 맞춤용 높이 어림. `profile`은 사례 3에서 맞춘 상수, `auto`는 문단의 paraPr·charPr에서 계산한다 |

`exemplar_path`는 `hp:p[N]`(본문 구역의 0부터 세는 최상위 문단) 뒤에 XPath를 이어 표 안 문단 같은 중첩 요소를 가리킬 수 있다. 이 해석은 `structure`가 있는 roles.json에서만 한다.

## 빌더가 값을 가져오는 곳

| 값 | 출처 |
|---|---|
| 역할별 본보기 (표지, 띠, 제목 1·2, 불릿, 간격, 차트 블록, 표·그림 캡션, 목차 줄) | `roles.json`의 `roles.<역할>.exemplar_path` |
| 데이터 표 본보기와 표 폭 | `roles.json`의 `tables[0]` (`tbl_attrs.width`가 본보기 폭과 다르면 이 값으로 짠다) |
| 차트 그림 폭(px, HWPUNIT), 색 | `roles.json`의 `charts[0]`, `meta.chart_palette` |
| 본문 폭, 쪽 본문 높이 | 본문 구역 `secPr`의 용지·여백 |
| 옛 보고서 제목 | `structure.running_title.old_title`. 없으면 꼬리말 첫 글줄(ctrl) 또는 바탕쪽의 유일한 글줄(masterpage) |
| 표 테두리 선 종류 | 표 본보기가 쓰는 borderFill이 먼저, 없는 선 종류는 header.xml 전체에서 찾는다. 어디에도 없으면 선 종류를 적은 오류로 멈춘다 |
| 차트 글꼴 | `--font` → `build_profile.chart.font_files` → 양식 본문 글꼴이 이 컴퓨터에 설치돼 있으면 그 글꼴 → Pretendard·나눔고딕·AppleGothic. 양식 글꼴을 못 쓰면 경고가 남는다 |
| 그 밖의 양식별 값 | `build.py`의 `PROFILE`(사례 3 양식 값) ← `roles.json`의 `build_profile`이 덮어씀 |

`build_report.json`의 `profile`에 어떤 값이 어디서 왔는지 남는다. `exemplars_from_profile_fallback`에 이름이 있으면 roles.json에 그 역할이 없어 사례 3의 문단 번호를 쓴 것이다. 새 양식에서는 이 목록이 비어야 한다.

### `build_profile` (양식별 표기와 표 셀 본보기)

```json
"build_profile": {
  "exemplars": {"band": ["running_title", null], "table_spacer": [null, null], "figure_caption": ["figure_caption", null]},
  "bullet_prefix": "", "h1_fmt": "{number} {text}", "h2_number": "", "caption_fmt": "[{kind} {num}] {title}",
  "cover_number_fmt": "제 {n}장. ", "band_number_cell_width": 5700, "caption_condense": null,
  "table_unit_fmt": "(단위 : {unit})",
  "table_protos": {"header_label": [0, 0], "header_stub": [0, 1], "header_value": [0, 2],
                   "total_label": [1, 0], "total_stub": [1, 1], "total_value": [1, 2],
                   "group_label": [2, 0], "body_label": [3, 0], "body_stub": [3, 1], "body_value": [3, 2]},
  "total_labels": ["합계", "전체", "계", "소계"],
  "chart": {"palette_2series": ["#5B9BD5", "#9DC3E6"], "font_pt": 9.0, "decimals": {"%": 1, "점": 2}},
  "selfcheck": {"intentional_leftovers": [], "old_keywords": ["양식 본문에만 있던 낱말"], "old_preview_keywords": []}
}
```

- `exemplars`: `[roles.json 역할 이름, 없을 때 쓸 문단 번호]`. 빌더의 키는 `cover`, `band`, `h1`, `h2`, `bullet`, `spacer`, `chart`, `caption`, `table_spacer`, `figure_caption`이다. 양식에 없는 선택 역할(`spacer`, `table_spacer`, `h2`, `band`, `cover`)은 `[null, null]`로 꺼 둔다. 사례 3의 기본값이 남아 있으면 엉뚱한 문단을 복제한다.
- 불릿이나 제목 번호가 양식에서 자동(문단 모양의 글머리표·번호)이면 `bullet_prefix`, `h2_number`를 빈 문자열로 둔다. 글자로 입력돼 있으면 그 글자를 적는다.
- `caption_condense`: 캡션이 한 단어만 둘째 줄로 넘어갈 때 자간을 줄인 charPr를 새로 만드는 기능이다. "charPr를 새로 만들지 않는다"는 원칙의 유일한 예외이며 `null`로 끈다. 켜면 `build_report.json`의 `charPr_created`에 남는다.
- `table_protos`: 데이터 표 본보기에서 역할별 본보기 셀의 (행, 열).
- 쪽 맞춤 값(보통 그대로 둔다): `fit_safety`, `fit_safety_auto`, `chart_min_ratio`, `chart_hard_min_ratio`, `wrap_slack`, `caption_keep_with_next`. 뜻은 "쪽 구성" 절에 있다.
- `selfcheck.intentional_leftovers`: 출력에 남아도 되는 양식 문구(예: 다른 장의 머리말 탭). `old_keywords`: 출력 본문에 남으면 안 되는 양식의 낱말.

### 코드에 남아 있는 가정

- 장 번호는 `chapter_title`의 `number`(또는 `text`)에서 첫 숫자를 읽는다. `text`에서 제목을 떼어낼 때 "제N장" 꼴을 가정한다(`title` 필드가 있으면 쓰지 않는다).
- 캡션 번호는 `<표 n>`, `[그림 n]` 꼴에서 읽는다. 다른 꼴이면 `auto_number`를 쓸 수 없고 원문 그대로 들어간다.
- 차트 블록은 표여야 하고 그림 칸이 하나 있어야 한다. 차트는 계열별 묶음 막대(세로·가로)만 그린다. 양식에 이미 있는 네이티브 차트 개체를 본보기로 쓰지는 않는다(새 차트를 네이티브로 내는 것은 `--chart-mode native`, 아래 "네이티브 차트" 절).
- 데이터 표는 "머리행 / 합계행 / 그룹행 / 본문행 × 라벨·보조·값" 셀 본보기로 짠다. 이 짜임에 맞지 않는 표 양식은 `table_protos`로 가장 가까운 셀을 지정한다.
- 글자 폭과 줄 수는 어림값이다. `metrics: auto`의 높이도 어림이므로 쪽 맞춤은 렌더로 확인한다. 줄 수를 많게 잡으므로 실제로는 여유가 남는 쪽에서도 차트가 줄 수 있다. 키우려면 `--chart-height`를 쓴다.
- 본문 구역이 section0이 아닐 때 파일 이름을 section0으로 바꾸는 경로는 실행해 보지 않았다.
- 한 번에 장 하나(`chapter_title` 최대 2개: 표지용, 본문 첫머리용)를 만든다.

### 사람이 정해야 하는 것 (빌더가 보고만 하는 것)

- **그림 속 글자.** 표지 배경이 전면 그림이면 그 안의 글자(예: 양식의 옛 보고서 제목)는 XML로 바꿀 수 없다. 빌더는 덮거나 지우지 않고 `build_report.json`의 `human_checks`와 경고에 그림 파일을 적는다. 그림을 열어 보고 교체·가림·수용을 사용자가 정한다.
- 표지 목차 글상자의 위치(`cover.toc`의 `x,y,w,h`). 아래 "표지 맞춤"이 예측으로 걸러 주지만 최종 확인은 렌더다.
- **표지 맞춤(`cover_fit`).** 표지 글상자가 용지 기준(PAPER)으로 놓인 배경 그림 위에 있으면, 빌더는 그림을 열어 글상자 주변 바탕색과 다른 픽셀(허용 오차 40/255, 0.1em² 미만 점은 잡음)을 "그림이 있는 곳"으로 본다. 목차 줄마다 잉크 범위(글자 폭 어림, 정렬, 줄 간격)에 가로 0.6em·세로 0.5em 여유를 더해 겹침을 본다. 겹치면 ① 줄 간격을 5%씩 100%까지, ② 그래도 겹치면 글자 크기를 5%씩 양식의 80%까지 줄인다. 이때만 paraPr/charPr을 복제해 값 하나를 바꾸며 `trace.cover.fit_created`와 `header_changes`에 적고 selfcheck가 "본보기 + 줄 간격/크기만 다름"을 검사한다. 끝까지 겹치면 양식 값 그대로 두고 `human_checks`(`cover_overlap`)에 줄을 적는다 → 글상자 위치·크기, 문구 줄임, 수용을 사용자에게 묻는다. 제목 칸은 서식을 바꾸지 않고 겹칠 때 보고만 한다. 시도와 줄별 예측 여유(mm)는 `build_report.json`의 `cover_fit`에 있다. 그림이 회전했거나 용지 기준이 아니거나 열 수 없는 형식이면 `not_checked`로 남으니 렌더에서 직접 본다.
- 캡션 방식. `auto_number`는 양식의 번호 모양(예: "그림3-46❘")을 따르고 `literal`은 원본 표기를 따른다.
- 차트 글꼴이 양식 글꼴이 아닐 때 그대로 둘지.

## 복제와 수정

- 본보기 문단을 `deepcopy`하고 `hp:t`의 글자만 바꾼다. `paraPrIDRef`, `styleIDRef`, `charPrIDRef`는 건드리지 않는다.
- 복제한 문단의 `hp:linesegarray`(줄 배치 캐시)는 지운다. 남겨 두면 옛 줄 나눔으로 그려진다.
- 문단 안에 서식이 다른 run이 여러 개면 run 구조를 유지하고 글자를 나눠 넣는다. 모든 run의 charPr를 하나로 덮어쓰지 않는다.
- `secPr`(용지·여백·바탕쪽)과 머리말·꼬리말 `ctrl`은 양식의 것을 본문 첫 문단으로 옮겨 유지한다. 양식 본문을 걷어낼 때 이 요소가 든 문단을 함께 지우지 않는다.
- header.xml에는 손대지 않는 것이 기본이다(예외: 캡션의 keepWithNext paraPr 변형, `caption_condense`의 charPr 변형, 자동 번호 시작값). 새 borderFill이 필요하면 같은 테두리 조합이 이미 있는지 먼저 찾고, 없을 때만 추가해 `itemCnt`를 맞춘다.

## 표

- 양식 표 원형의 셀을 역할별 본보기(머리, 합계, 그룹, 본문 × 라벨, 보조, 값)로 삼아 행과 열을 새로 짠다.
- 행·열 수가 바뀌면 `rowCnt`, `colCnt`, 각 셀의 `cellAddr`, `cellSpan`, `cellSz`, 표 `sz`를 함께 고친다. 열 너비의 합은 양식 표 폭과 같게 한다.
- 병합은 `cellSpan`으로 표현하고 가려지는 칸의 `hp:tc`는 만들지 않는다.
- 머리행 반복은 표의 `repeatHeader="1"`과 머리행 셀의 `header="1"`로 한다.

## 차트

- 양식의 차트가 그림이면 새 차트도 그림으로 넣는다. 원본의 종류와 방향을 유지하고, 색·글꼴·폭은 양식 차트 그림에서 잰 값을 쓴다.
- 그림 파일은 `BinData/`에 넣고 `content.hpf` manifest에 `opf:item`을 추가한다. `hp:pic`의 `binaryItemIDRef`, `sz`, `orgSz`, `curSz`, `imgRect`, `imgClip`, `imgDim`을 새 크기에 맞춘다.
- 쓰지 않게 된 양식 그림은 파일과 manifest 항목을 함께 지운다. 머리말·꼬리말·바탕쪽이 쓰는 그림은 남긴다.
- 네이티브 차트 개체(`Chart/*.xml`)가 있는 양식은 이 절차로 검증되지 않았다. 다루기 전에 사용자에게 알린다.

### 네이티브 차트 (`--chart-mode native`)

기본값은 `image`(PNG 그림)다. `native`를 주면 같은 차트 블록의 그림 자리에 한글에서 편집할 수 있는 차트 개체를 넣는다. 캡션 행·단위 행·블록 높이·쪽 맞춤은 `image`와 똑같다(크기를 정하려고 PNG를 그대로 그리며, PNG는 `--charts-dir`에 미리보기로만 남고 패키지에는 들어가지 않는다). 그래서 `--chart-height`, `--drop-spacer`, `fit-from-render.py`를 그대로 쓴다.

저장 형식과 근거:

| 항목 | 빌더가 쓰는 것 | 근거 |
|---|---|---|
| 앵커 | 그림(`hp:pic`)을 `<hp:chart id zOrder numberingType textWrap textFlow lock dropcapstyle chartIDRef="Chart/chartN.xml">` + `hp:sz`, `hp:pos`, `hp:outMargin`으로 바꾼다. 속성과 `hp:pos`(treatAsChar 포함)·`hp:outMargin`은 본보기 그림의 값을 그대로 옮기고 `hp:sz`만 새 크기 | 한컴이 저장한 HWPX(한글 12, 차트 3개)의 `hp:chart`와 속성·자식이 같다 |
| 파트 | `Chart/chartN.xml`, 루트 `c:chartSpace`(OOXML 차트). `c:barChart` 하나(`barDir` col/bar, `grouping` clustered), 계열마다 `c:tx`·`c:cat`·`c:val`의 strCache/numCache, `c:catAx` + `c:valAx`. `c:ser`·`c:dLbls`·축 안의 요소 순서는 한컴이 쓰는 순서를 따른다 | 같은 한컴 파일의 `Chart/chart1~3.xml` |
| 대체 개체 | 없음. 한컴은 `hp:switch` 안에 `hp:case`(차트)와 `hp:default`(OLE 바이너리 `hp:ole`)를 함께 쓰지만 빌더는 `hp:chart`만 직접 넣는다 | python-hwpx `add_chart`, jkf87/hwpx-skill `insert-chart`가 같은 방식이며 한컴이 chartSpace만으로 그린다고 기록한다. **이 Mac의 Viewer에서 그려지는지는 렌더로 확인한다** |
| manifest | `content.hpf`에 `<opf:item id="chartN" href="Chart/chartN.xml" media-type="application/xml"/>`. 한컴 자신은 차트 파트를 manifest에 적지 않는다(python-hwpx도 적지 않음, jkf87은 적음). 빼려면 `build_profile.chart.native_manifest: false` | 위 세 출처 |
| 모양 | 계열 색 = 양식 팔레트(`meta.chart_palette`/`palette_2series`, 그림 방식과 같은 색), 값 레이블 켬(바깥 끝), 범례 위, 제목 없음(캡션은 문단), 값 축·눈금선 없음(양식 그림과 같게), 글꼴 = 양식 본문 글꼴 이름(`build_profile.chart.native_font`로 바꿈)·`font_pt`, 숫자 서식 = `chart.decimals`의 단위별 자릿수(`0.0`, `0.00`) | 양식 차트 그림 |
| 방향 | 원본 `chart_type`이 `horizontal_bar`면 `barDir=bar`이고 범주 축을 `maxMin`으로 뒤집어 첫 범주가 위에 온다 | OOXML 규칙 |

- 양식의 차트 PNG는 쓰는 곳이 없어지므로 파일과 manifest 항목이 함께 빠진다(`bindata.removed`). 새 PNG는 추가되지 않는다(`bindata.added`가 빈다).
- 기록: `build_report.json`의 `chart_mode`, `charts[].mode`/`part`/`font_face`/`number_format`, `trace.chart`(`mode`, `parts`, `manifest`), 블록마다 `chart_id`·`chart_part`·`hwp_size`·`orientation`, `trace.allowed_changes.parts_added`.
- selfcheck(네이티브일 때 추가되는 7개): 모든 `hp:chart`의 `chartIDRef`가 파트로 풀리고 남는 `Chart/` 파트가 없는지, 파트 목록이 선언과 같은지, manifest 항목, 파트가 올바른 XML이고 `c:chartSpace`·막대 차트 하나·두 축인지, 앵커 크기가 계획한 블록 크기와 같고 그림이 칸에서 빠졌는지, 계열 수·순서·이름·범주·**모든 값**이 content.json과 같은지, 방향·묶음·계열 색·값 레이블·범례. python-hwpx의 열기 안전 검사도 그대로 통과해야 한다.
- 확인되지 않은 것: 한컴 Viewer/한글에서 실제로 그려지는 모양(레이블 줄바꿈, 범례 위치, 막대 굵기는 한컴 차트 엔진이 정한다), 긴 범주 이름이 겹치지 않는지, 한글에서 "차트 데이터 편집"이 열리는지, 저장 후 한컴이 OLE 대체 개체를 붙이는지. 렌더에서 차트가 비어 보이면 `image`로 되돌린다.
- 시험(2026-11-20, 렌더 전): 사례 3과 양식 2 모두 차트 9개, selfcheck 59/59. `image` 방식 출력은 이 변경 전과 바이트가 같다.

## 쪽 구성 (원본 따르기)

- `page_break_hint`마다 그 쪽의 첫 블록에 `pageBreak="1"`을 준다. 양식 본보기에 있던 `pageBreak`는 복제 후 0으로 되돌리고 원본 기준으로 다시 정한다.
- **캡션은 표·차트와 떨어지지 않는다.** 캡션 문단(위 캡션이면 캡션과 그 사이 간격 문단, 아래 캡션이면 차트 블록 문단)에 `keepWithNext="1"`을 준다. 양식의 paraPr를 복제해 `breakSetting`의 그 값만 바꾼 변형을 header.xml에 추가하고(`paraPr_created`, `trace.keep_with_next`) 문단의 `paraPrIDRef`만 바꾼다. "paraPr를 새로 만들지 않는다"의 예외이며 `build_profile.caption_keep_with_next: false`로 끈다. selfcheck가 모든 캡션에 걸렸는지, 변형이 원본과 그 값만 다른지 본다.
- **원본 한 쪽은 이 양식의 한 쪽에 들어가야 한다.** 쪽 예산은 본문 구역 `secPr`의 용지·여백에서 계산한 본문 높이다(양식마다 다르다). 원본 쪽마다 블록 높이를 어림해 `예산 − 안전 여유`를 넘으면 순서대로 줄인다: ① 그 쪽 차트를 다시 그려 높이를 줄임(자연 높이의 `chart_min_ratio` 60%까지, 눌러 찌그러뜨리지 않고 다시 배치) ② 표 캡션 앞 간격 문단 빼기(초과분이 차트 높이의 30%를 넘을 때) ③ 차트 앞 간격 문단 빼기 ④ `chart_hard_min_ratio` 45%까지 더 줄이고 경고. 그래도 넘치면 `OVERFLOW` 경고를 남기니 멈추고 사용자에게 묻는다. `--chart-height`로 정한 차트는 건드리지 않는다.
- 결정은 `build_report.json`의 `page_fit[]`(쪽별 `est_height`, `budget`, `slack`, `chart_natural_hwp` → `chart_hwp`, `chart_scale`, 뺀 간격), `page_fit_method`, `decisions`에 남는다.
- `metrics: auto`의 높이 어림(한컴 Viewer 렌더로 맞춘 것): 글 문단은 줄 수 × 글자 높이 × 줄간격 + 문단 위·아래 여백이고, 글자 폭을 모르므로 줄 폭의 `wrap_slack` 6%를 남기고 어절 단위로 줄을 나눈다(줄 수를 많게 잡는 쪽). 표가 든 문단은 문단 여백 + 표 바깥 여백 + 표 높이 + 줄간격 여분. 차트 블록 표는 행마다 max(`cellSz` 높이, 셀 여백 + 내용)로 계산한다(`cellSz` 높이가 0인 단위 행, 그림 뒤의 빈 문단이 실제로는 자리를 차지한다). 안전 여유는 `fit_safety_auto`(2000), `metrics: profile`은 `fit_safety`(4500).
- 쪽번호 시작값은 원본을 따른다(`secPr`의 `startNum page`). 표지처럼 원본에 쪽번호가 없는 쪽은 양식의 숨김 방식(`pageHiding`)을 쓴다.
- 목차는 원본에 있으면 넣고 없으면 넣지 않는다. 양식 목차가 정적 표라면 쪽번호를 렌더 후 다시 맞춘다.

## 패키지

- `mimetype`을 첫 항목으로 압축 없이 쓴다. `python-hwpx`의 `to_hwpx_bytes`가 이 순서를 지킨다.
- `Preview/PrvText.txt`를 새 본문 글자로 다시 쓴다.
- 문단 `id`와 표·그림의 `id`, `zOrder`가 겹치지 않게 다시 매긴다.
- 같은 입력으로 두 번 빌드하면 바이트가 같아야 한다.

## 자체 검사 (selfcheck)와 빌드 추적

`build.py`는 `build_report.json`의 `trace`에 다음을 남긴다.

- `blocks[]`: content.json의 블록마다 번호(`i`), 원본 쪽, 넣은 최상위 문단 번호(`paras`), 실제로 넣은 글자(`texts`), 표 id·그림 id·BinData id, 캡션 방식과 번호
- `skipped[]`: 넣지 않은 블록
- `allowed_changes`: 뺀 파트, 바꾼 파트와 이유. 여기 없는 파트는 양식과 바이트가 같아야 한다
- `running_title`, `secpr_changes`, `header_changes`, `numbering_changes`, `bindata`
- `kept_template_text`, `forbidden_keywords`, `human_checks`

`selfcheck.py OUTPUT TEMPLATE CONTENT [--report build_report.json]`는 양식의 생김새를 짐작하지 않고 이 추적과 content.json만으로 검사한다. 하나라도 실패하면 렌더로 넘어가지 않는다.

- ZIP 무결성, `mimetype` 위치, 파트 목록 == 양식 − 선언된 삭제, 선언되지 않은 파트의 바이트 동일, BinData 증감이 선언과 일치
- `hwpx.tools.package_validator`, `validate_editor_open_safety`, `id_integrity` 통과, 모든 구역·바탕쪽·header의 IDRef 해석
- header의 charPr/paraPr/style 정의가 양식 그대로이고 추가분(`charPr +n`, `paraPr +n`)이 선언돼 있는지
- 캡션 문단이 표·차트와 함께 있도록 keepWithNext가 걸렸는지
- 본문 구역 `secPr`이 양식과 같은지(선언된 시작 쪽번호 제외), 반복 제목이 선언된 곳에서 새 제목으로 바뀌었는지, 쪽번호 필드와 바탕쪽 그림이 남아 있는지
- 모든 블록이 빠짐없이 들어갔는지, 블록의 원문이 추적이 가리키는 문단에 그대로 있는지, 본문 글자 흐름이 기대 순서와 정확히 같은지
- 캡션 번호가 원본을 따르는지(글자로 들어갔거나 자동 번호 시작값이 원본 첫 번호)
- 명시적 쪽 나눔이 원본 쪽마다 첫 문단에만 있는지
- 추적의 표 id로 찾은 표의 행·열·병합·모든 셀·폭·머리행, 모든 표의 격자
- 추적의 그림 id로 찾은 차트의 PNG 폭·비율·`curSz`·`renderingInfo`·`imgClip`, 계열 값이 대응 표에 있는지
- 양식 본문 글자가 선언 없이 남지 않았는지

검사 도중 예외가 나도 그때까지의 결과와 traceback을 JSON에 쓰고 종료 코드 2로 끝난다. `human_checks`는 통과/실패에 넣지 않고 따로 출력한다.

쪽 맞춤 개정 뒤(`output-v2.hwpx`): 사례 3은 차트 높이가 이전과 같고 53/53, 다른 양식은 52/52에 사람 확인 1건. 그 전 양식 2 렌더에서는 원본 4·8·11쪽이 두 쪽으로 갈렸다(차트 블록 높이를 3,500 HWPUNIT쯤 작게 어림했고, 줄이 한두 글자 넘어간 문단을 한 줄 적게 셌다).

이전 결과: 1구역 보고서 양식은 기존 결과와 바이트가 같고 52/52, 다른 구조의 양식(3구역·바탕쪽 제목·그림 표지)은 같은 스크립트로 51/51에 사람 확인 1건(표지 그림 속 옛 제목).

## 렌더 실측 보정 (fit-from-render.py)
- 추정치는 보수적(줄바꿈 6% 여유, 차트 블록 여백 포함)이라 실측보다 쪽당 5~25mm 여유가 남는다. 렌더 후 `fit-from-render.py`가 쪽별 실제 여백(본문 아래 경계 = 용지 높이 − 아래 여백 − 꼬리말)을 재고, 여백이 안전값(5mm)이 되도록 차트 높이를 제안한다. 자연 높이보다 키우지 않는다.
- `--chart-height`로 고정한 쪽은 빌더가 빈 줄을 빼지 않는다. 앞 빌드에서 뺐던 빈 줄은 `--drop-spacer PAGE=caption|chart|both`로 유지하거나, 되살려도 차트가 자연 높이에 닿는 쪽만 되살린다.
- 시험 결과(2026-11-20): 양식 2는 추정만으로 차트 47~89%, 실측 보정 1회 후 모든 쪽 여백 5.4~13.6mm, 12/12쪽. 양식 1은 보정 후 차트 대부분 자연 높이, 여백 5.2mm 이상.
