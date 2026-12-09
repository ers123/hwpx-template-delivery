"""Native Hancom charts (ECMA-376 chartML in `Chart/chartN.xml`, drawn by Hancom from the XML alone).

Three jobs, all platform independent (no Hancom needed to write them):

  build_chart(spec)           a new chart part from data:   bar | hbar | stacked | stacked100 | line | area | pie | doughnut | combo
  read_chart(xml)             what an existing chart holds:  kind, title, categories, series (names + values), number format
  retarget_chart(xml, spec)   the SAME chart (colors, fonts, labels, axes, legend of the template) with new data/title

`spec` (all keys optional except series/values):
  kind        "bar" (columns) | "hbar" | "stacked" | "stacked100" | "line" | "area" | "pie" | "doughnut" | "combo"
  title       chart title;  labels: categories;  series: [{"name": "2024", "values": [..], "type": "bar|line", "axis": "secondary"}]
              (a pie/doughnut takes the first series; `values` instead of `series` is a one-series shorthand)
  unit        text appended to value labels / axis ("%", "원");  format: Excel number format ("#,##0", "0.0%")
  colors      ["#1f4e79", ...] one per series (pie: per slice);  data_labels: true|false;  legend: "b"|"r"|"t"|"l"|false
  point_colors one colour per bar of a one-series bar chart (e.g. a highlighted total);  value_axis: false hides the value axis
  horizontal  bars run left to right (also for stacked / stacked100);  reverse_categories: first category on top
  label_min   no value label on points smaller than this;  series[].label_color: label colour of one series
  cat_low     category labels below the plot (clear of negative bars);  cat_flat: ask for horizontal labels (Hangul 2022 ignores it and tilts long names)
  min / max   value-axis limits;  gridlines: true|false;  font_size: points for text (default 9);  smooth: true (line)
  axis_title  value-axis title;  cat_title: category-axis title
  names_as_labels {"size": pt} vertical charts: category names (line breaks kept) drawn as data labels of a helper series
              "(항목 이름 표시)" under the plot, never tilted; the value axis gets fixed limits to make room
  font        typeface for all chart text (default: Hangul's chart font)
  legend "outside"  no chart legend: Hangul paints legend keys in its theme colours, not the series colours, so the
              document draws the legend (like_blocks.native_figure)

The structure written here follows the chartML Hancom 2022 itself saves (checked on real Hancom files with bar and radar
charts) and the render-verified bar/line/pie grammar of airmang/python-hwpx-automation (idea only; this code is separate).
Part registration: Hancom lists chart parts in no manifest; the `<hp:chart chartIDRef="Chart/chartN.xml">` anchor is enough.
"""
import copy
import re
from xml.sax.saxutils import escape

from lxml import etree

C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS = {"c": C, "a": A}
PALETTE = ["#1f4e79", "#c0504d", "#4f9a62", "#e0a030", "#7f6fb0", "#3aa7b9", "#8c8c8c", "#b5651d"]
KINDS = ("bar", "hbar", "stacked", "stacked100", "line", "area", "pie", "doughnut", "combo")


class ChartError(ValueError):
    pass


def q(tag):
    p, n = tag.split(":")
    return "{%s}%s" % (NS[p], n)


def _num(v):
    f = float(v)
    return repr(int(f)) if f == int(f) and abs(f) < 1e15 else repr(f)


def _col(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def normalize(spec):
    """Validate a block/spec and return (kind, title, labels, series[list of dict], opts)."""
    kind = spec.get("kind", "bar")
    if kind == "column":
        kind = "bar"
    if kind not in KINDS:
        raise ChartError(f"unknown chart kind {kind!r}; use one of {', '.join(KINDS)}")
    if spec.get("series"):
        series = [{"name": str(s.get("name", "")), "values": [float(x) for x in s["values"]], "type": s.get("type"), "axis": s.get("axis"),
                   "label_color": s.get("label_color")} for s in spec["series"]]
    elif spec.get("values") is not None:
        series = [{"name": str(spec.get("name", "")), "values": [float(x) for x in spec["values"]], "type": None, "axis": None}]
    else:
        raise ChartError("a chart needs `series` (or `values`)")
    labels = [str(x) for x in spec.get("labels", [])]
    n = max(len(s["values"]) for s in series)
    if not labels:
        labels = [str(i + 1) for i in range(n)]
    for s in series:
        if len(s["values"]) != len(labels):
            raise ChartError(f"series {s['name']!r} has {len(s['values'])} values for {len(labels)} labels")
    if kind in ("pie", "doughnut"):
        series = series[:1]
    return kind, spec.get("title") or "", labels, series, spec


def _rpr(size, bold=False, color="404040"):
    return (f'<a:defRPr sz="{int(size * 100)}" b="{1 if bold else 0}"><a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
            '<a:latin typeface="+mn-lt"/><a:ea typeface="+mn-ea"/><a:cs typeface="+mn-ea"/></a:defRPr>')


def _txpr(size, bold=False, color="404040"):
    return ('<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr>' + _rpr(size, bold, color) + '<a:endParaRPr lang="ko-KR"/></a:pPr></a:p></c:txPr>')


def _rich(text, size, bold=False, color="404040"):
    return ('<c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:pPr>' + _rpr(size, bold, color) + '</a:pPr><a:r><a:rPr lang="ko-KR" sz="%d" b="%d">'
            '<a:solidFill><a:srgbClr val="%s"/></a:solidFill></a:rPr><a:t>%s</a:t></a:r></a:p></c:rich></c:tx>' % (int(size * 100), 1 if bold else 0, color, escape(text)))


def _fill(color):
    return f'<a:solidFill><a:srgbClr val="{color.lstrip("#")}"/></a:solidFill>'


def _fmt(opts):
    f = opts.get("format")
    if f:
        return f
    return "General"


def _dlbls(show, size, fmt, pos=None, pct=False, color="404040"):
    if not show:
        return ""
    return ('<c:dLbls><c:numFmt formatCode="%s" sourceLinked="0"/><c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>%s%s'
            '<c:showLegendKey val="0"/><c:showVal val="%d"/><c:showCatName val="0"/><c:showSerName val="0"/><c:showPercent val="%d"/>'
            '<c:showBubbleSize val="0"/></c:dLbls>' % (escape(fmt, {'"': "&quot;"}), _txpr(size, False, color), f'<c:dLblPos val="{pos}"/>' if pos else "", 0 if pct else 1, 1 if pct else 0))


def _ser(i, s, labels, kind_tag, color, opts, fmt, size, show_lbl, point_colors=None):
    col = _col(i + 1)
    cats = "".join(f'<c:pt idx="{k}"><c:v>{escape(l)}</c:v></c:pt>' for k, l in enumerate(labels))
    vals = "".join(f'<c:pt idx="{k}"><c:v>{_num(v)}</c:v></c:pt>' for k, v in enumerate(s["values"]))
    if kind_tag == "line":
        sp = f'<c:spPr><a:ln w="28575" cap="rnd">{_fill(color)}<a:round/></a:ln></c:spPr><c:marker><c:symbol val="circle"/><c:size val="6"/><c:spPr>{_fill(color)}<a:ln w="9525">{_fill("#ffffff")}</a:ln></c:spPr></c:marker>'
    elif kind_tag == "area":
        sp = f'<c:spPr>{_fill(color)}<a:ln><a:noFill/></a:ln></c:spPr>'
    else:
        sp = f'<c:spPr>{_fill(color)}<a:ln><a:noFill/></a:ln></c:spPr>'
        if kind_tag == "bar":
            sp += '<c:invertIfNegative val="0"/>'
    dpts = ""
    if point_colors:
        edge = f'<a:ln w="19050">{_fill("#ffffff")}</a:ln>' if kind_tag in ("pie", "doughnut") else "<a:ln><a:noFill/></a:ln>"
        inv = '<c:invertIfNegative val="0"/>' if kind_tag == "bar" else ""
        dpts = "".join(f'<c:dPt><c:idx val="{k}"/>{inv}<c:bubble3D val="0"/><c:spPr>{_fill(c)}{edge}</c:spPr></c:dPt>' for k, c in enumerate(point_colors))
    pos = {"bar": "outEnd", "line": "t", "area": None, "pie": "ctr", "doughnut": None, "stackedbar": "ctr"}.get(kind_tag)
    inside = kind_tag in ("pie", "doughnut", "stackedbar")          # labels sit on the colored shape: white text
    lcol = (s.get("label_color") or ("ffffff" if inside else "404040")).lstrip("#")
    lbl = _dlbls(show_lbl, size, fmt, pos, pct=kind_tag in ("pie", "doughnut") and opts.get("percent", True) and not opts.get("format"),
                 color=lcol)
    if lbl and opts.get("label_min") is not None:                   # no label on a segment too small to hold it
        hide = "".join(f'<c:dLbl><c:idx val="{k}"/><c:delete val="1"/></c:dLbl>' for k, v in enumerate(s["values"]) if abs(v) < float(opts["label_min"]))
        lbl = lbl.replace("<c:dLbls>", "<c:dLbls>" + hide, 1)
    smooth = f'<c:smooth val="{1 if opts.get("smooth") else 0}"/>' if kind_tag == "line" else ""
    return (f'<c:ser><c:idx val="{i}"/><c:order val="{i}"/><c:tx><c:strRef><c:f>Sheet1!${col}$1</c:f><c:strCache><c:ptCount val="1"/>'
            f'<c:pt idx="0"><c:v>{escape(s["name"])}</c:v></c:pt></c:strCache></c:strRef></c:tx>{sp}{dpts}{lbl}'
            f'<c:cat><c:strRef><c:f>Sheet1!$A$2:$A${len(labels) + 1}</c:f><c:strCache><c:ptCount val="{len(labels)}"/>{cats}</c:strCache></c:strRef></c:cat>'
            f'<c:val><c:numRef><c:f>Sheet1!${col}$2:${col}${len(labels) + 1}</c:f><c:numCache><c:formatCode>{escape(fmt)}</c:formatCode>'
            f'<c:ptCount val="{len(labels)}"/>{vals}</c:numCache></c:numRef></c:val>{smooth}</c:ser>')


NAMES_SERIES = "(항목 이름 표시)"


def _names_series(i, labels, at, size, ax):
    """An invisible line series at value `at` whose data labels show the category names, centred and unrotated.
    Hangul tilts axis labels that do not fit a category's width, even with line breaks; data labels it draws as written."""
    col = _col(i + 1)
    n = len(labels)
    cats = "".join(f'<c:pt idx="{k}"><c:v>{escape(l)}</c:v></c:pt>' for k, l in enumerate(labels))
    vals = "".join(f'<c:pt idx="{k}"><c:v>{_num(at)}</c:v></c:pt>' for k in range(n))
    lbl = ('<c:dLbls><c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr>' + _txpr(size).replace("<a:bodyPr/>", '<a:bodyPr rot="0" vert="horz"/>').replace("<a:pPr>", '<a:pPr algn="ctr">') +
           '<c:dLblPos val="ctr"/><c:showLegendKey val="0"/><c:showVal val="0"/><c:showCatName val="1"/><c:showSerName val="0"/>'
           '<c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>')
    ser = (f'<c:ser><c:idx val="{i}"/><c:order val="{i}"/><c:tx><c:strRef><c:f>Sheet1!${col}$1</c:f><c:strCache><c:ptCount val="1"/>'
           f'<c:pt idx="0"><c:v>{NAMES_SERIES}</c:v></c:pt></c:strCache></c:strRef></c:tx>'
           f'<c:spPr><a:ln w="9525"><a:noFill/></a:ln></c:spPr><c:marker><c:symbol val="none"/></c:marker>{lbl}'
           f'<c:cat><c:strRef><c:f>Sheet1!$A$2:$A${n + 1}</c:f><c:strCache><c:ptCount val="{n}"/>{cats}</c:strCache></c:strRef></c:cat>'
           f'<c:val><c:numRef><c:f>Sheet1!${col}$2:${col}${n + 1}</c:f><c:numCache><c:formatCode>General</c:formatCode><c:ptCount val="{n}"/>{vals}'
           '</c:numCache></c:numRef></c:val><c:smooth val="0"/></c:ser>')
    return (f'<c:lineChart><c:grouping val="standard"/><c:varyColors val="0"/>{ser}<c:marker val="1"/>'
            f'<c:axId val="{ax[0]}"/><c:axId val="{ax[1]}"/></c:lineChart>')


def _axis_title(text, size, rot=None):
    if not text:
        return ""
    body = _rich(text, size, True).replace("<a:bodyPr/>", f'<a:bodyPr rot="{rot}" vert="horz"/>' if rot is not None else "<a:bodyPr/>")
    return f"<c:title>{body}<c:overlay val=\"0\"/></c:title>"


def _cat_txpr(size, opts):
    t = _txpr(size)
    return t.replace("<a:bodyPr/>", '<a:bodyPr rot="0" vert="horz"/>') if opts.get("cat_flat") else t


def _cat_ax(ax_id, cross, pos, opts, size, delete=False):
    orient = "maxMin" if opts.get("reverse_categories") else "minMax"
    return (f'<c:catAx><c:axId val="{ax_id}"/><c:scaling><c:orientation val="{orient}"/></c:scaling><c:delete val="{1 if delete else 0}"/>'
            f'<c:axPos val="{pos}"/>{_axis_title(opts.get("cat_title"), size)}<c:numFmt formatCode="General" sourceLinked="0"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/>'
            f'<c:tickLblPos val="{"none" if opts.get("names_as_labels") and not opts.get("horizontal") else "low" if opts.get("cat_low") else "nextTo"}"/><c:spPr><a:ln w="9525">{_fill("#bfbfbf")}</a:ln></c:spPr>'
            f'{_cat_txpr(size, opts)}<c:crossAx val="{cross}"/><c:crosses val="autoZero"/>'
            '<c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/><c:noMultiLvlLbl val="0"/></c:catAx>')


def _val_ax(ax_id, cross, pos, opts, size, fmt, secondary=False, crosses="autoZero"):
    sc = '<c:orientation val="minMax"/>'
    if opts.get("max") is not None and not secondary:
        sc += f'<c:max val="{_num(opts["max"])}"/>'
    if opts.get("min") is not None and not secondary:
        sc += f'<c:min val="{_num(opts["min"])}"/>'
    grid = '' if secondary or opts.get("gridlines") is False else f'<c:majorGridlines><c:spPr><a:ln w="9525">{_fill("#d9d9d9")}</a:ln></c:spPr></c:majorGridlines>'
    title = _axis_title(opts.get("axis_title") if not secondary else opts.get("axis2_title"), size, -5400000)
    hide = 1 if opts.get("value_axis") is False and not secondary else 0
    return (f'<c:valAx><c:axId val="{ax_id}"/><c:scaling>{sc}</c:scaling><c:delete val="{hide}"/><c:axPos val="{pos}"/>{grid}{title}'
            f'<c:numFmt formatCode="{escape(fmt, {chr(34): "&quot;"})}" sourceLinked="0"/><c:majorTickMark val="none"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
            f'<c:spPr><a:ln><a:noFill/></a:ln></c:spPr>{_txpr(size)}<c:crossAx val="{cross}"/><c:crosses val="{crosses}"/><c:crossBetween val="between"/></c:valAx>')


def build_chart(spec):
    """Return chartML bytes for a new chart."""
    kind, title, labels, series, o = normalize(prepare_data(spec))
    size = float(o.get("font_size") or 9)
    colors = [c.lstrip("#") for c in (o.get("colors") or PALETTE)]
    colors = ["#" + c for c in colors]
    unit = o.get("unit", "")
    fmt = _fmt(o)
    if unit and not o.get("format"):
        fmt = f'#,##0.##"{unit}"' if unit not in ("%",) else '0.#"%"'
    show = o.get("data_labels")
    if show is None:
        show = len(labels) * len(series) <= 24
    legend = o.get("legend")
    if legend is None:
        legend = "b" if (len(series) > 1 or kind in ("pie", "doughnut")) else False
    if legend == "outside":                          # the document draws the legend (Hangul paints legend keys in its theme colours)
        legend = False
    names = o.get("names_as_labels") if kind in ("bar", "line", "area", "combo") and not o.get("horizontal") else None
    if names:                                        # category names drawn by a helper series' data labels: Hangul never tilts those
        vals = [v for s in series for v in s["values"] if v is not None]
        lo, hi = min(vals + [0]), max(vals + [0])
        span = (hi - lo) or 1
        o = dict(o, min=round(lo - span * names.get("below", 0.40), 4), max=round(hi + span * 0.1, 4), _names_at=round(lo - span * names.get("at", 0.23), 4))
    cat, val, cat2, val2 = "111111111", "222222222", "333333333", "444444444"
    plot = ""
    if kind in ("pie", "doughnut"):
        pcs = colors * (len(labels) // len(colors) + 1)
        s = _ser(0, series[0], labels, "pie" if kind == "pie" else "doughnut", colors[0], o, fmt, size, show, pcs[:len(labels)])
        if kind == "pie":
            plot = f'<c:pieChart><c:varyColors val="1"/>{s}<c:firstSliceAng val="0"/></c:pieChart>'
        else:
            plot = f'<c:doughnutChart><c:varyColors val="1"/>{s}<c:firstSliceAng val="0"/><c:holeSize val="55"/></c:doughnutChart>'
        axes = ""
    else:
        groups = {"bar": [], "line": []}
        for i, s in enumerate(series):
            t = s.get("type") or ("line" if kind == "line" else "area" if kind == "area" else "bar")
            groups.setdefault(t, []).append((i, s))
        parts = []
        sec = any(s.get("axis") == "secondary" for s in series)
        need_sec = kind == "combo" and sec
        def make(t, items, ax):
            if not items:
                return ""
            tag = {"bar": "bar", "line": "line", "area": "area"}[t]
            pc = o.get("point_colors") if t == "bar" and len(series) == 1 else None      # one colour per bar (a highlighted total)
            sers = "".join(_ser(i, s, labels, tag if not (t == "bar" and kind in ("stacked", "stacked100")) else "stackedbar", colors[i % len(colors)], o, fmt, size, show,
                                pc if i == 0 else None) for i, s in items)
            ids = f'<c:axId val="{ax[0]}"/><c:axId val="{ax[1]}"/>'
            if t == "bar":
                grouping = {"stacked": "stacked", "stacked100": "percentStacked"}.get(kind, "clustered")
                ovl = '<c:overlap val="100"/>' if grouping != "clustered" else '<c:overlap val="-10"/>'
                return (f'<c:barChart><c:barDir val="{"bar" if kind == "hbar" or o.get("horizontal") else "col"}"/><c:grouping val="{grouping}"/><c:varyColors val="0"/>{sers}'
                        f'<c:gapWidth val="{o.get("gap", 80)}"/>{ovl}{ids}</c:barChart>')
            if t == "area":
                return f'<c:areaChart><c:grouping val="standard"/><c:varyColors val="0"/>{sers}{ids}</c:areaChart>'
            return f'<c:lineChart><c:grouping val="standard"/><c:varyColors val="0"/>{sers}<c:marker val="1"/>{ids}</c:lineChart>'
        for t in ("bar", "area", "line"):
            prim = [(i, s) for i, s in groups.get(t, []) if not (need_sec and s.get("axis") == "secondary")]
            secs = [(i, s) for i, s in groups.get(t, []) if need_sec and s.get("axis") == "secondary"]
            parts.append(make(t, prim, (cat, val)))
            parts.append(make(t, secs, (cat2, val2)))
        plot = "".join(parts)
        if names:
            plot += _names_series(len(series), labels, o["_names_at"], float(names.get("size", size)), (cat, val))
        horizontal = kind == "hbar" or bool(o.get("horizontal"))
        axes = _cat_ax(cat, val, "l" if horizontal else "b", o, size) + _val_ax(val, cat, "b" if horizontal else "l", o, size, fmt if kind != "stacked100" else "0%")
        if need_sec:
            axes += _cat_ax(cat2, val2, "b", o, size, delete=True) + _val_ax(val2, cat2, "r", o, size, o.get("format2", "General"), secondary=True, crosses="max")
    t_xml = ""
    if title:
        t_xml = f'<c:title>{_rich(title, size + 3, True, "262626")}<c:overlay val="0"/></c:title><c:autoTitleDeleted val="0"/>'
    else:
        t_xml = '<c:autoTitleDeleted val="1"/>'
    leg = (f'<c:legend><c:legendPos val="{legend}"/><c:overlay val="0"/>{_txpr(size)}</c:legend>' if legend else "")
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>'
           f'<c:chartSpace xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" xmlns:a="{A}" xmlns:c="{C}">'
           '<c:date1904 val="0"/><c:roundedCorners val="0"/>'
           f'<c:chart>{t_xml}<c:plotArea><c:layout/>{plot}{axes}<c:spPr><a:noFill/><a:ln><a:noFill/></a:ln></c:spPr></c:plotArea>{leg}'
           '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart>'
           f'<c:spPr>{_fill("#ffffff")}<a:ln><a:noFill/></a:ln></c:spPr>{_txpr(size)}</c:chartSpace>')
    if o.get("font"):                                 # the template's chart font instead of Hangul's default chart font
        face = escape(o["font"], {'"': "&quot;"})
        xml = xml.replace('typeface="+mn-lt"', f'typeface="{face}"').replace('typeface="+mn-ea"', f'typeface="{face}"')
    etree.fromstring(xml.encode("utf-8"))             # must be well-formed before it is written anywhere
    return xml.encode("utf-8")


# ---------------------------------------------------------------------------------------------- read / retarget
PLOTS = ("barChart", "bar3DChart", "lineChart", "line3DChart", "areaChart", "area3DChart", "pieChart", "pie3DChart", "doughnutChart",
         "radarChart", "scatterChart", "bubbleChart", "stockChart", "ofPieChart", "surfaceChart", "surface3DChart")


def _local(el):
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def _cache_vals(node):
    out = []
    if node is None:
        return out
    for pt in node.iter(q("c:pt")):
        v = pt.find(q("c:v"))
        out.append((int(pt.get("idx")), v.text if v is not None else ""))
    return [v for _, v in sorted(out)]


def read_chart(xml):
    """What the chart holds: {"kind", "title", "categories", "series":[{"name","values"}], "plots": [...]}."""
    root = etree.fromstring(xml)
    plot_area = root.find(".//" + q("c:plotArea"))
    plots = [p for p in (plot_area if plot_area is not None else []) if _local(p) in PLOTS]
    title = "".join(root.find(q("c:chart")).find(q("c:title")).itertext()).strip() if root.find(q("c:chart")) is not None and root.find(q("c:chart")).find(q("c:title")) is not None else ""
    series, cats = [], []
    kinds = []
    for p in plots:
        k = _local(p)
        d = p.find(q("c:barDir"))
        g = p.find(q("c:grouping"))
        kinds.append(k + (":" + d.get("val") if d is not None else "") + (":" + g.get("val") if g is not None else ""))
        for s in p.findall(q("c:ser")):
            name = "".join(_cache_vals(s.find(q("c:tx")))).strip()
            vnode = s.find(q("c:val")) if s.find(q("c:val")) is not None else s.find(q("c:yVal"))        # scatter/bubble: yVal against xVal
            cnode = s.find(q("c:cat")) if s.find(q("c:cat")) is not None else s.find(q("c:xVal"))
            vals = [float(x) if re.fullmatch(r"-?\d+(\.\d+)?([eE][-+]?\d+)?", x or "") else None for x in _cache_vals(vnode)]
            c = _cache_vals(cnode)
            if len(c) > len(cats):
                cats = c
            series.append({"name": name, "values": vals, "plot": k})
    return {"kinds": kinds, "kind": kinds[0] if kinds else "", "title": title, "categories": cats, "series": series}


def _set_cache(parent, tag, values, fmt_code=None, ref=None, string=True):
    """Replace the cache of <c:tx|c:cat|c:val> (strRef/numRef) with `values`."""
    node = parent.find(q(tag))
    if node is None:
        return
    ref_el = node.find(q("c:strRef")) if string else node.find(q("c:numRef"))
    if ref_el is None:                                      # a literal (strLit/numLit): rebuild as a cache without formula
        for ch in list(node):
            node.remove(ch)
        ref_el = etree.SubElement(node, q("c:strRef") if string else q("c:numRef"))
        etree.SubElement(ref_el, q("c:f")).text = ref or "Sheet1!$A$1"
    if ref is not None:
        f = ref_el.find(q("c:f"))
        if f is None:
            f = etree.Element(q("c:f"))
            ref_el.insert(0, f)
        f.text = ref
    cache = ref_el.find(q("c:strCache" if string else "c:numCache"))
    if cache is None:
        cache = etree.SubElement(ref_el, q("c:strCache" if string else "c:numCache"))
    fc = cache.find(q("c:formatCode"))
    for ch in list(cache):
        if ch is not fc:
            cache.remove(ch)
    if not string and fc is None:
        fc = etree.Element(q("c:formatCode"))
        fc.text = fmt_code or "General"
        cache.insert(0, fc)
    if fmt_code and fc is not None and not string:
        fc.text = fmt_code
    etree.SubElement(cache, q("c:ptCount")).set("val", str(len(values)))
    for i, v in enumerate(values):
        if v is None:
            continue
        pt = etree.SubElement(cache, q("c:pt"))
        pt.set("idx", str(i))
        etree.SubElement(pt, q("c:v")).text = v if string else _num(v)


def _set_title(root, text):
    ch = root.find(q("c:chart"))
    title = ch.find(q("c:title"))
    if not text:
        return
    if title is None:
        title = etree.Element(q("c:title"))
        ch.insert(0, title)
        etree.SubElement(title, q("c:overlay")).set("val", "0")
    rich = title.find(".//" + q("c:rich"))
    if rich is None:
        tx = title.find(q("c:tx"))
        if tx is None:
            tx = etree.Element(q("c:tx"))
            title.insert(0, tx)
        rich = etree.SubElement(tx, q("c:rich"))
        etree.SubElement(rich, q("a:bodyPr"))
        etree.SubElement(rich, q("a:lstStyle"))
        etree.SubElement(rich, q("a:p"))
    p = rich.find(q("a:p"))
    runs = p.findall(q("a:r"))
    if runs:
        runs[0].find(q("a:t")).text = text
        for r in runs[1:]:
            p.remove(r)
    else:
        r = etree.Element(q("a:r"))
        etree.SubElement(r, q("a:t")).text = text
        end = p.find(q("a:endParaRPr"))
        (p.insert(p.index(end), r) if end is not None else p.append(r))
    atd = ch.find(q("c:autoTitleDeleted"))
    if atd is not None:
        atd.set("val", "0")


def retarget_chart(xml, spec):
    """Same chart, new data. Series styles come from the template's series (in order; extra series copy the last one with a
    color from the palette), categories/values/names are replaced, the plot kind and everything else stay. Returns bytes."""
    spec = prepare_data(spec)
    root = etree.fromstring(xml)
    plot_area = root.find(".//" + q("c:plotArea"))
    plots = [p for p in plot_area if _local(p) in PLOTS]
    if not plots:
        raise ChartError("the chart has no plot element to carry data")
    sers = [(p, s) for p in plots for s in p.findall(q("c:ser"))]
    if not sers:
        raise ChartError("the chart has no series to copy the style from")
    labels = [str(x) for x in spec.get("labels", [])]
    if spec.get("series"):
        new = [{"name": str(s.get("name", "")), "values": [float(x) for x in s["values"]]} for s in spec["series"]]
    elif spec.get("values") is not None:
        new = [{"name": str(spec.get("name", "")), "values": [float(x) for x in spec["values"]]}]
    else:
        new = None
    keep_title = spec.get("title")
    if new is not None:
        if not labels:
            labels = [str(i + 1) for i in range(max(len(s["values"]) for s in new))]
        for s in new:
            if len(s["values"]) != len(labels):
                raise ChartError(f"series {s['name']!r} has {len(s['values'])} values for {len(labels)} labels")
        # a template that stores one point per series (series = categories) is rebuilt as one series per data series
        single = all(len(_cache_vals(s.find(q("c:val")))) <= 1 for _, s in sers) and len(sers) > 1 and len(labels) > 1 and len(new) == 1
        template_n = len(sers)
        while len(sers) < len(new):                           # more series than the template: clone the last (color cycles)
            p, last = sers[-1]
            c = copy.deepcopy(last)
            last.addnext(c)
            sers.append((p, c))
        for extra in sers[len(new):]:                         # fewer: drop the surplus series
            extra[0].remove(extra[1])
        sers = sers[:len(new)]
        pie_like = _local(sers[0][0]) in ("pieChart", "doughnutChart", "pie3DChart")
        for i, ((p, ser), s) in enumerate(zip(sers, new)):
            ser.find(q("c:idx")).set("val", str(i))
            ser.find(q("c:order")).set("val", str(i))
            col = _col(i + 1)
            if i >= template_n:                               # a cloned series needs its own color unless it inherits automatically
                for clr in ser.findall(q("c:spPr") + "//" + q("a:srgbClr")) + ser.findall(q("c:spPr") + "//" + q("a:schemeClr")):
                    if clr.getparent().getparent().tag in (q("a:ln"), q("c:spPr")) and clr.getparent().tag == q("a:solidFill"):
                        pal = PALETTE[i % len(PALETTE)].lstrip("#")
                        sf = clr.getparent()
                        for ch in list(sf):
                            sf.remove(ch)
                        etree.SubElement(sf, q("a:srgbClr")).set("val", pal)
                        break
            if ser.find(q("c:tx")) is None:
                tx = etree.Element(q("c:tx"))
                etree.SubElement(tx, q("c:strRef"))
                ser.find(q("c:order")).addnext(tx)
            _set_cache(ser, "c:tx", [s["name"]], ref=f"Sheet1!${col}$1")
            cat = ser.find(q("c:cat"))
            if cat is None:
                cat = etree.Element(q("c:cat"))
                etree.SubElement(cat, q("c:strRef"))
                v = ser.find(q("c:val"))
                v.addprevious(cat)
            _set_cache(ser, "c:cat", labels, ref=f"Sheet1!$A$2:$A${len(labels) + 1}")
            _set_cache(ser, "c:val", s["values"], string=False, fmt_code=spec.get("format"), ref=f"Sheet1!${col}$2:${col}${len(labels) + 1}")
            for dpts in ser.findall(q("c:dPt")):              # per-point overrides refer to old points
                if int(dpts.find(q("c:idx")).get("val")) >= len(labels):
                    ser.remove(dpts)
            if pie_like and not ser.findall(q("c:dPt")) and spec.get("colors"):
                pass
        for dl in plot_area.iter(q("c:dLbl")):                # individual label overrides point to old indexes
            idx = dl.find(q("c:idx"))
            if idx is not None and int(idx.get("val")) >= len(labels):
                dl.getparent().remove(dl)
        for extra in plot_area.iter(q("c:trendline")):
            pass
    if new is not None and spec.get("labels"):               # categories were given: a category axis the template had hidden is shown again
        for ax in plot_area.iter(q("c:catAx")):
            d = ax.find(q("c:delete"))
            if d is not None and d.get("val") == "1":
                d.set("val", "0")
    if keep_title:
        _set_title(root, keep_title)
    if new is not None:                                       # the template's axis limits belong to its old data
        for sc in plot_area.iter(q("c:valAx")):
            scaling = sc.find(q("c:scaling"))
            for tag, key in (("c:max", "max"), ("c:min", "min")):
                el = scaling.find(q(tag))
                if el is not None and spec.get(key) is None:
                    scaling.remove(el)
    if spec.get("min") is not None or spec.get("max") is not None:
        for sc in plot_area.iter(q("c:valAx")):
            scaling = sc.find(q("c:scaling"))
            for tag, key in (("c:max", "max"), ("c:min", "min")):
                el = scaling.find(q(tag))
                if spec.get(key) is not None:
                    if el is None:
                        el = etree.SubElement(scaling, q(tag))
                    el.set("val", _num(spec[key]))
            # schema order inside scaling: logBase, orientation, max, min
            order = {q("c:logBase"): 0, q("c:orientation"): 1, q("c:max"): 2, q("c:min"): 3}
            kids_ = sorted(list(scaling), key=lambda e: order.get(e.tag, 9))
            for e in kids_:
                scaling.remove(e)
            for e in kids_:
                scaling.append(e)
        break_ = None
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def describe(xml):
    r = read_chart(xml)
    return {"kind": r["kind"], "title": r["title"], "labels": r["categories"],
            "series": [{"name": s["name"], "values": s["values"]} for s in r["series"]]}


# ---------------------------------------------------------------------------------------------- formulate
TRANSFORMS = ("share", "growth", "cumulative", "index")


def prepare_data(spec):
    """Derive the plotted numbers from the given ones (`formulate`). Keys of `spec`:
      sort      "desc" | "asc"          order the categories by the first series
      top       n                       keep the n largest categories (by the first series); the rest become one `other` (default "기타") sum
      transform "share"                 each value as % of its series total      "growth"      change from the previous category in %
                "cumulative"            running total                            "index"       first category = 100
    Returns a new spec (labels/series replaced); the input is untouched."""
    if not any(spec.get(k) for k in ("sort", "top", "transform")) or not spec.get("series"):
        return spec
    labels = [str(x) for x in spec.get("labels", [])]
    series = [dict(s, values=[float(x) for x in s["values"]]) for s in spec["series"]]
    n = len(series[0]["values"])
    labels = labels or [str(i + 1) for i in range(n)]
    if spec.get("top") or spec.get("sort"):
        order = list(range(n))
        if spec.get("top") or spec.get("sort") == "desc":
            order.sort(key=lambda i: -series[0]["values"][i])
        elif spec.get("sort") == "asc":
            order.sort(key=lambda i: series[0]["values"][i])
        if spec.get("top") and int(spec["top"]) < n:
            k = int(spec["top"])
            keep, rest = order[:k], order[k:]
            if spec.get("sort") == "asc":
                keep = sorted(keep, key=lambda i: series[0]["values"][i])
            labels = [labels[i] for i in keep] + [spec.get("other", "기타")]
            for s in series:
                s["values"] = [s["values"][i] for i in keep] + [sum(s["values"][i] for i in rest)]
        else:
            labels = [labels[i] for i in order]
            for s in series:
                s["values"] = [s["values"][i] for i in order]
    t = spec.get("transform")
    if t:
        if t not in TRANSFORMS:
            raise ChartError(f"unknown transform {t!r}; use one of {', '.join(TRANSFORMS)}")
        for s in series:
            v = s["values"]
            if t == "share":
                tot = sum(v) or 1.0
                s["values"] = [round(x / tot * 100, 4) for x in v]
            elif t == "growth":
                s["values"] = [0.0] + [round((v[i] - v[i - 1]) / v[i - 1] * 100, 4) if v[i - 1] else 0.0 for i in range(1, len(v))]
            elif t == "cumulative":
                acc, out = 0.0, []
                for x in v:
                    acc += x
                    out.append(round(acc, 6))
                s["values"] = out
            else:
                s["values"] = [round(x / v[0] * 100, 4) if v[0] else 0.0 for x in v]
        if t in ("share", "growth", "index") and not spec.get("unit") and not spec.get("format"):
            spec = dict(spec, unit="%" if t != "index" else "")
    return dict(spec, labels=labels, series=series)


# ---------------------------------------------------------------------------------------------- replicate
_HWP_CACHE = {}


def _package(path):
    """The package to read charts from. A binary .hwp (HWP 5.0) is converted to HWPX first with python-hwpx (no Hancom needed)."""
    import tempfile
    import zipfile
    path = str(path)
    if zipfile.is_zipfile(path):
        return path
    key = (path, __import__("os").path.getmtime(path))
    if key not in _HWP_CACHE:
        try:
            from hwpx.hwp5.package import convert, to_hwpx_bytes
        except ImportError as e:
            raise ChartError("reading a binary .hwp needs python-hwpx (pip install python-hwpx==7.0.0)") from e
        try:
            data = to_hwpx_bytes(convert(open(path, "rb").read()).files)
        except Exception as e:
            raise ChartError(f"cannot convert {path}: {e}") from e
        tmp = tempfile.NamedTemporaryFile(suffix=".hwpx", delete=False)
        tmp.write(data)
        tmp.close()
        _HWP_CACHE[key] = tmp.name
    return _HWP_CACHE[key]


CHART_PART = r"(?:xl|word|ppt)/charts/chart\d+\.xml|Chart/chart\d+\.xml"


def list_office_charts(path):
    """Chart parts inside an Excel / Word / PowerPoint / Hancom (.hwpx, .hwp) file (all hold the chartML Hancom draws): [(index, part name)]."""
    import zipfile
    with zipfile.ZipFile(_package(path)) as z:
        names = sorted((n for n in z.namelist() if re.fullmatch(CHART_PART, n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
    return list(enumerate(names))


def source_size_mm(path, index=0):
    """(width, height) in mm of the anchor of the index-th chart in a Hancom file (None for other formats): the size it had there."""
    import zipfile
    parts = list_office_charts(path)
    if not parts or not parts[int(index)][1].startswith("Chart/"):
        return None
    name = parts[int(index)][1]
    with zipfile.ZipFile(_package(path)) as z:
        for sec in (n for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)):
            m = re.search(rb'<hp:chart[^>]*chartIDRef="' + re.escape(name.encode()) + rb'"[^>]*>\s*<hp:sz width="(\d+)"[^>]*height="(\d+)"', z.read(sec))
            if m:
                return round(int(m.group(1)) / 283.465, 1), round(int(m.group(2)) / 283.465, 1)
    return None


def load_office_chart(path, index=0):
    """chartML of the `index`-th chart (0-based) of an .xlsx/.docx/.pptx, made standalone: the link to the embedded workbook and
    user shapes (drawn over the chart) are dropped; theme colors fall back to Hancom's default theme."""
    import zipfile
    parts = list_office_charts(path)
    if not parts:
        raise ChartError(f"{path} contains no chart")
    if not 0 <= int(index) < len(parts):
        raise ChartError(f"{path} has {len(parts)} chart(s); index {index} is out of range")
    with zipfile.ZipFile(_package(path)) as z:
        root = etree.fromstring(z.read(parts[int(index)][1]))
    if root.tag != q("c:chartSpace"):
        raise ChartError("not a chartSpace part")
    for tag in ("c:externalData", "c:userShapes"):
        for el in root.findall(q(tag)):
            root.remove(el)
    if str(path).lower().endswith((".xlsx", ".xlsm")):
        _fill_caches_from_workbook(root, path)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _col_no(letters):
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


class _Workbook:
    """Just enough of an .xlsx to read the cells a chart refers to (no openpyxl needed)."""

    def __init__(self, path):
        import zipfile
        self.z = zipfile.ZipFile(path)
        ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships"}
        self.ns = ns
        self.strings = []
        if "xl/sharedStrings.xml" in self.z.namelist():
            for si in etree.fromstring(self.z.read("xl/sharedStrings.xml")).findall("m:si", ns):
                self.strings.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
        wb = etree.fromstring(self.z.read("xl/workbook.xml"))
        rels = {r.get("Id"): r.get("Target") for r in etree.fromstring(self.z.read("xl/_rels/workbook.xml.rels"))}
        self.sheets = {}
        for sh in wb.find("m:sheets", ns):
            target = rels.get(sh.get("{%s}id" % ns["r"]), "")
            self.sheets[sh.get("name")] = "xl/" + target.lstrip("/").removeprefix("xl/")
        self.cache = {}

    def cells(self, sheet):
        if sheet not in self.cache:
            out = {}
            root = etree.fromstring(self.z.read(self.sheets[sheet]))
            for c in root.iter("{%s}c" % self.ns["m"]):
                v = c.find("m:v", self.ns)
                t = c.get("t")
                if t == "inlineStr":
                    val = "".join(x.text or "" for x in c.iter("{%s}t" % self.ns["m"]))
                elif v is None or v.text is None:
                    continue
                elif t == "s":
                    val = self.strings[int(v.text)]
                elif t in ("str", "b", "e"):
                    val = v.text
                else:
                    val = float(v.text)
                out[c.get("r")] = val
            self.cache[sheet] = out
        return self.cache[sheet]

    def values(self, ref):
        """Values of a range like Sheet1!$B$2:$B$5 (row-major)."""
        m = re.fullmatch(r"'?([^'!]+)'?!\$?([A-Z]+)\$?(\d+)(?::\$?([A-Z]+)\$?(\d+))?", ref.strip())
        if not m or m.group(1) not in self.sheets:
            return None
        sheet, c1, r1, c2, r2 = m.groups()
        c2, r2 = c2 or c1, r2 or r1
        cells = self.cells(sheet)
        out = []
        for r in range(int(r1), int(r2) + 1):
            for c in range(_col_no(c1), _col_no(c2) + 1):
                letters = ""
                n = c
                while n:
                    n, rem = divmod(n - 1, 26)
                    letters = chr(65 + rem) + letters
                out.append(cells.get(f"{letters}{r}"))
        return out


def _fill_caches_from_workbook(root, path):
    """Charts written by libraries (openpyxl ...) keep only cell references; Hancom has no workbook, so the values are copied
    into the caches (Excel itself writes them, then nothing changes)."""
    try:
        wb = _Workbook(path)
    except Exception:
        return
    for ser in root.iter(q("c:ser")):
        for tag, string in (("c:tx", True), ("c:cat", None), ("c:val", False)):
            node = ser.find(q(tag))
            if node is None:
                continue
            ref = node[0] if len(node) else None
            if ref is None or ref.find(q("c:f")) is None:
                continue
            cache = ref.find(q("c:strCache")) if ref.tag == q("c:strRef") else ref.find(q("c:numCache"))
            if cache is not None and cache.findall(q("c:pt")):
                continue
            vals = wb.values(ref.find(q("c:f")).text)
            if not vals:
                continue
            numeric = string is False or (string is None and all(isinstance(v, float) or v is None for v in vals) and ref.tag == q("c:numRef"))
            if cache is not None:
                ref.remove(cache)
            ref_tag = q("c:numRef") if numeric else q("c:strRef")
            if ref.tag != ref_tag:                                     # a category range that holds text but was declared numeric (or vice versa)
                ref.tag = ref_tag
            cache = etree.SubElement(ref, q("c:numCache") if numeric else q("c:strCache"))
            if numeric:
                etree.SubElement(cache, q("c:formatCode")).text = "General"
            etree.SubElement(cache, q("c:ptCount")).set("val", str(len(vals)))
            for i, v in enumerate(vals):
                if v is None:
                    continue
                pt = etree.SubElement(cache, q("c:pt"))
                pt.set("idx", str(i))
                etree.SubElement(pt, q("c:v")).text = _num(v) if numeric and isinstance(v, float) else str(v)
