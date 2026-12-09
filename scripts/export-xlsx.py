"""Hand over a report's tables and charts as an Excel workbook (editable data + native Excel charts).

    export-xlsx.py CONTENT.json OUT.xlsx [--formats formats.json]

CONTENT.json is the pour.py output. For every figure that has data (block "data": CSV/XLSX) one sheet holds the data
and an Excel chart drawn the way data_chart.py draws it (bar / grouped / 100% stacked, panels side by side, the
summary rows highlighted, the data's own decimal places, colours of the template's chart look from formats.json).
For every table one sheet holds the table as it stands in the report (numbers stored as numbers with the decimals
shown in the report, text such as "-" kept as text). The first sheet lists what is where.
"""
import argparse
import json
import re
import sys
from pathlib import Path

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.marker import DataPoint
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.chart.text import RichText
from openpyxl.drawing.text import CharacterProperties, Paragraph, ParagraphProperties, RichTextProperties
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

sys.path.insert(0, str(Path(__file__).resolve().parent))
import data_chart as DC  # noqa: E402

NUM = re.compile(r"^[-−+]?[\d,]*\.?\d+$")
THIN = Side(style="thin", color="BFBFBF")


def number(cell_text):
    """'1,234.5' -> (1234.5, '#,##0.0'); '-0.4' -> (-0.4, '0.0'); anything else -> (text, None)."""
    t = cell_text.strip().replace("−", "-")
    if not NUM.match(t):
        return cell_text, None
    dec = len(t.split(".")[1]) if "." in t else 0
    v = float(t.replace(",", "").replace("+", ""))
    fmt = ("#,##0" if "," in t else "0") + ("." + "0" * dec if dec else "")
    if t.startswith("+"):
        fmt = "+" + fmt + ";-" + fmt + ";" + fmt
    return (int(v) if dec == 0 and v.is_integer() else v), fmt


def sheet_name(text, used):
    m = re.match(r"^(그림|표)\s*([\d\-]+)", text or "")
    base = (m.group(1) + m.group(2)) if m else (text or "시트")[:20]
    base = re.sub(r"[\[\]:*?/\\]", "", base)[:28]
    name, k = base, 2
    while name in used:
        name, k = f"{base}_{k}", k + 1
    used.add(name)
    return name


def write_table(ws, rows, top=3, left=1, font="맑은 고딕"):
    head_fill = PatternFill("solid", fgColor="7F7F7F")
    for r, row in enumerate(rows):
        for c, val in enumerate(row):
            v, fmt = number(val) if r else (val, None)
            cell = ws.cell(row=top + r, column=left + c, value=v)
            cell.border = Border(top=THIN, bottom=THIN, left=THIN, right=THIN)
            cell.font = Font(name=font, size=9, bold=(r == 0), color="FFFFFF" if r == 0 else "000000")
            if r == 0:
                cell.fill = head_fill
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            elif fmt:
                cell.number_format = fmt
                cell.alignment = Alignment(horizontal="right")
            else:
                cell.alignment = Alignment(horizontal="left" if c else "center", vertical="center", wrap_text=True)
    for c in range(len(rows[0])):
        width = max(len(str(r[c])) for r in rows if c < len(r))
        ws.column_dimensions[get_column_letter(left + c)].width = min(max(8, width * 1.6), 40)
    return top + len(rows)


def label_font(size=8, color="404040"):
    cp = CharacterProperties(sz=int(size * 100), solidFill=color)
    return RichText(bodyPr=RichTextProperties(), p=[Paragraph(pPr=ParagraphProperties(defRPr=cp), endParaRPr=cp)])


def chart_for(ws, rows, style, anchor, title=None):
    """Native Excel chart(s) for a data table at A3 of ws; returns the number of charts."""
    ps = DC.panels(rows)
    places = min(max([len(c.split(".")[1]) for r in rows[1:] for c in r if DC.num(c) is not None and "." in c.strip()] or [0]), 3)
    signed = any(re.search(r"증감|변화|%p|대비", h) for h in rows[0]) or any(
        v is not None and v < 0 for _, _, ss in ps for _, vs in ss for v in vs)
    zeros = "0" + ("." + "0" * places if places else "")
    fmt = f"+{zeros};-{zeros};{zeros}" if signed else zeros
    head = rows[0]
    label_cols = [c for c in range(len(head)) if all(DC.num(r[c]) is None for r in rows[1:] if c < len(r) and r[c].strip())] or [0]
    n = 0
    for k, c0 in enumerate(label_cols):
        c1 = label_cols[k + 1] if k + 1 < len(label_cols) else len(head)
        ptitle, labels, series = ps[k] if k < len(ps) else ("", [], [])
        nrows = len(labels)
        nser = c1 - c0 - 1
        sums = [sum(v or 0 for _, vs in series for v in [vs[i]]) for i in range(nrows)]
        kind = "stacked100" if nser >= 3 and all(95 <= x <= 105 for x in sums if x) else ("grouped" if nser >= 2 else "bar")
        ch = BarChart()
        ch.type = "bar" if kind == "stacked100" else "col"
        ch.grouping = "percentStacked" if kind == "stacked100" else "clustered"
        if kind == "stacked100":
            ch.overlap = 100
        ch.gapWidth = 60
        data = Reference(ws, min_col=c0 + 2, max_col=c1, min_row=3, max_row=3 + nrows)
        cats = Reference(ws, min_col=c0 + 1, min_row=4, max_row=3 + nrows)
        ch.add_data(data, titles_from_data=True)
        ch.set_categories(cats)
        cols = (DC.stack_colours(style, nser, [nm for nm, _ in series]) if kind == "stacked100" else DC.group_colours(style, nser) if kind == "grouped" else [style["main"]])
        for s, col in zip(ch.series, cols):
            s.graphicalProperties = GraphicalProperties(solidFill=col.lstrip("#"))
            s.graphicalProperties.line.noFill = True
            s.invertIfNegative = False
            s.dLbls = DataLabelList()
            s.dLbls.showVal = True
            s.dLbls.showSerName = s.dLbls.showCatName = s.dLbls.showLegendKey = s.dLbls.showPercent = False
            s.dLbls.numFmt = zeros if kind == "stacked100" else fmt
            s.dLbls.position = "ctr" if kind == "stacked100" else "outEnd"
            s.dLbls.txPr = label_font(7 if kind == "stacked100" else 8, "FFFFFF" if kind == "stacked100" else "404040")
        if kind == "bar":                                   # summary rows: the first in the accent colour, the rest grey
            cut = DC.summary_start(labels)
            if cut is not None:
                for i in range(cut, nrows):
                    pt = DataPoint(idx=i)
                    pt.graphicalProperties = GraphicalProperties(solidFill=(style["accent"] if i == cut else style["neutral"]).lstrip("#"))
                    pt.graphicalProperties.line.noFill = True
                    ch.series[0].dPt.append(pt)
            ch.legend = None
        else:
            ch.legend.position = "t"
        ch.y_axis.delete = True
        ch.y_axis.majorGridlines = None
        ch.x_axis.delete = False
        ch.x_axis.tickLblPos = "low"
        ch.x_axis.txPr = label_font(8)
        if kind == "stacked100":
            ch.x_axis.scaling.orientation = "maxMin"      # first row on top, as in the report
        ch.title = ptitle if len(label_cols) > 1 else title
        ch.width = 24
        ch.height = 9 if kind != "stacked100" else max(9, 0.75 * nrows)
        col_letter = get_column_letter(len(head) + 2)
        ws.add_chart(ch, f"{col_letter}{3 + n * 22}")
        n += 1
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("content")
    ap.add_argument("out")
    ap.add_argument("--formats", help="formats.json of the same pour.py run (chart colours); default: next to CONTENT.json")
    a = ap.parse_args()
    content = json.load(open(a.content, encoding="utf-8"))
    fpath = Path(a.formats) if a.formats else Path(a.content).with_name("formats.json")
    style = (json.load(open(fpath, encoding="utf-8")).get("chart_style") if fpath.exists() else None) or dict(DC.DEFAULT)
    font = style.get("font_face") or "맑은 고딕"
    wb = Workbook()
    idx = wb.active
    idx.title = "목차"
    idx.append(["시트", "내용", "원자료"])
    used = {"목차"}
    blocks = content["blocks"]
    caption = sub = None
    report = {"tables": 0, "figures": 0, "charts": 0}
    for b in blocks:
        if "source" in b or "old" in b:                  # the template's own blocks: not part of the new content
            continue
        t = (b.get("text") or "").strip()
        if re.match(r"^(그림|표)\s*[\d\-]+", t):
            caption, sub = t, None
            continue
        if re.match(r"^[가-하]\)\s", t):
            sub = t
            continue
        if b.get("rows") and caption and caption.startswith("표"):
            ws = wb.create_sheet(sheet_name(caption, used))
            ws["A1"] = caption + (f"  {sub}" if sub else "")
            ws["A1"].font = Font(name=font, size=11, bold=True)
            if b.get("unit"):
                ws["A2"] = b["unit"]
                ws["A2"].font = Font(name=font, size=9, color="595959")
            write_table(ws, b["rows"], font=font)
            idx.append([ws.title, ws["A1"].value, "보고서 표"])
            report["tables"] += 1
            caption = None if not b.get("rows") else caption
        elif b.get("data") and caption and caption.startswith("그림"):
            rows = DC.read_table(b["data"])
            ws = wb.create_sheet(sheet_name(caption, used))
            ws["A1"] = caption
            ws["A1"].font = Font(name=font, size=11, bold=True)
            if b.get("unit"):
                ws["A2"] = b["unit"]
                ws["A2"].font = Font(name=font, size=9, color="595959")
            write_table(ws, rows, font=font)
            report["charts"] += chart_for(ws, rows, style, None, caption.split("|", 1)[-1].strip())
            idx.append([ws.title, caption, Path(b["data"]).name])
            report["figures"] += 1
            caption = None
        elif b.get("type") in ("heading", "paragraph", "bullet") and not b.get("rows"):
            pass
    for c, w in zip("ABC", (12, 60, 40)):
        idx.column_dimensions[c].width = w
    for cell in idx[1]:
        cell.font = Font(bold=True)
    wb.save(a.out)
    print(json.dumps(dict(report, out=a.out), ensure_ascii=False))


if __name__ == "__main__":
    for _s in (sys.stdout, sys.stderr):
        if hasattr(_s, "reconfigure"):
            _s.reconfigure(encoding="utf-8")
    main()
