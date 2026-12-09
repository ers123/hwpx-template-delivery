# 역할 지도 (roles.json, roles.md)

양식의 어느 문단·표가 어떤 역할의 본보기인지 적은 파일이다. 빌더는 여기 적힌 본보기를 복제한다.

## 만드는 법

1. `inventory.json`의 `sections[].role_candidates`를 본다. 한 항목이 같은 `paraPrIDRef / styleIDRef / charPrIDRef / 종류`를 쓰는 최상위 문단 묶음이다. `count`, `paragraphs`(0부터 세는 최상위 문단 번호), `pageBreak`(새 쪽에서 시작한 횟수), `examples`, 해석된 `para`·`char`가 있다.
2. 쪽 이미지(`00-template/pages/`)에서 그 문단이 실제로 어떻게 보이는지 확인하고 역할 이름을 붙인다. 글자 크기와 굵기만으로 제목 단계를 정하지 말고 화면의 위치와 예시 문구를 같이 본다.
3. 표나 그림을 품은 문단은 `dump-block.py ... table N`으로 셀별 서식을 본다. 제목 띠, 차트 블록처럼 표로 만든 장식이 많다.
4. `headers_footers`, `page_hiding_paragraphs`, `master_pages`, `page`로 머리말·꼬리말·쪽번호·표지의 숨김 방식을 적는다.
5. `charts`와 `pictures`로 차트가 네이티브 개체인지 그림인지 적는다.

## roles.json

```json
{
  "meta": {"template": "template.hwpx", "charts_native": 0, "charts_images": 23, "chart_palette": ["#284E9E"]},
  "roles": {
    "heading_level1": {
      "exemplar_path": "section0.xml /hs:sec/hp:p[91]",
      "paraPrIDRef": "44", "styleIDRef": "0", "charPrIDRef": "48",
      "props": {"para": {"align": "LEFT"}, "char": {"pt": 14.0, "bold": true}},
      "notes": "번호는 글자로 직접 입력되어 있다. 둘째 절부터 pageBreak=1"
    },
    "heading_level3": {"status": "not present", "notes": "양식에 없음"}
  },
  "tables": [{"name": "data_crosstab_table", "exemplar_path": "section0.xml /hs:sec/hp:p[99]/hp:run/hp:tbl",
              "col_widths": [8787, 3685], "header_row": {}, "body_row": {}}],
  "charts": [{"top_paragraph_index": 96, "binaryItemIDRef": "image3", "hwp_size": [43560, 35579]}]
}
```

- `exemplar_path`의 `hp:p[N]`은 `dump-block.py list`와 같은 0부터 세는 최상위 문단 번호다.
- 역할 이름은 사례 3에서 쓴 것을 기본으로 한다: `page_setup`, `header`, `footer`, `page_number`, `chapter_title_page`, `toc`, `group_heading_*`, `heading_level1..3`, `bullet_body`, `sub_bullet`, `spacer_paragraph`, `chart_host_paragraph`, `chart_image_cell`, `figure_caption_*`, `table_caption`, `source_note_line`, `footnote`.
- 양식에 없는 역할은 지우지 말고 `"status": "not present"`로 남긴다. 4단계에서 사용자에게 물을 목록이 된다.
- `structure`: 양식의 짜임새(본문 구역, 표지·띠의 종류, 반복 제목이 있는 곳, 차트 블록 행 배치, 캡션 방식). 새 양식에서는 필수다. 키와 값은 [빌드 규칙](build-rules.md)에 있다.
- `exemplar_path`는 `hp:p[N]` 뒤에 XPath를 이어 표 안의 문단을 가리킬 수 있다(예: `.../hp:p[13]/hp:run/hp:tbl/hp:tr[2]/hp:tc[3]/hp:subList/hp:p[2]`).
- 빌더가 직접 읽는 것은 `roles.<역할>.exemplar_path`, `tables[0].exemplar_path`와 `tbl_attrs.width`, `charts[0].px`와 `hwp_size`, `meta.chart_palette`, 그리고 선택 항목 `build_profile`이다. `build_profile`에 넣을 값은 [빌드 규칙](build-rules.md)에 있다. 나머지 필드는 사람과 4단계 결정을 위한 기록이다.
- `tables[]`에는 표 원형마다 열 너비, 머리행·합계행·그룹행·본문행의 셀 borderFill과 paraPr/charPr, 반복 머리행 여부를 적는다.

## 짜임새를 정할 때 볼 것

| 물음 | 어디서 보나 | `structure`에 적는 것 |
|---|---|---|
| 구역이 몇 개이고 어느 구역이 본문인가 | `inventory.json`의 `sections[]`, 각 구역의 문단 목록 | `body_section`, `other_sections` |
| 머리말·쪽번호가 어디 있나 | `headers_footers`가 비어 있고 `master_pages`에 글자가 있으면 바탕쪽 | `running_title.where`, `old_title` |
| 장 표지가 표인가, 그림+글상자인가 | `dump-block.py xml N`에서 `hp:tbl` 또는 `hp:pic`·`hp:rect` | `cover.kind`, `slots`(글 든 문단 순서) |
| 표지 배경이 전면 그림인가 | 표지 문단의 `hp:pic` 크기가 용지 크기 | 그림을 열어 글자가 있는지 보고 roles.md에 적는다 |
| 본문 첫머리 장 제목이 표인가 문단인가 | `dump-block.py list` | `band.kind` |
| 불릿·제목 번호·캡션 번호가 자동인가 글자인가 | 역할 후보의 `para.heading`(BULLET/NUMBER)과 예시 글 | `bullet_prefix`, `h2_number`, `captions.*.mode` |
| 차트 블록 표의 행 순서, 캡션이 표 안인가 밖인가 | `dump-block.py table N` | `chart_block` |

## roles.md

사람이 읽는 판이다. 다음을 꼭 넣는다.

- 핵심 결론: 차트 저장 방식, 제목 번호와 불릿이 자동 번호인지 글자인지, 캡션 표기, 목차가 필드인지 정적 표인지, 쪽번호 방식.
- 역할별 증거 표: 역할, 문단 번호, paraPr/style/charPr, 해석된 서식, 그 역할이 보이는 양식 PDF 쪽.
- 한 단위(예: 문항 하나)를 이루는 문단의 복제 순서.
- 불확실 사항. 추정한 것은 추정이라고 적는다.
