"""Converters for the Reporting tools (Portfolio Composer Table / Text / Layout / Render / Image, Report Header,
Interactive Chart, Report Chart, Report Map, Email) and the profiling tools (Basic Data Profile, Field Info).

A report snippet becomes an HTML string column named as Alteryx names the snippet field; runtime_report.py builds and
renders it. No registry component takes Alteryx-style snippet columns (pdf_report / html_dashboard render a
DataFrame with their own design), so these tools are Python assets with that reason; reference/registry-audit
evidence for each choice is in the notes.
"""
import html as _html
import re
from pathlib import PureWindowsPath

from . import plan as P
from .model import Tool
from .plan import PyAsset, ToolPlan
from .tools import Stub, _local_path, _one_input, _py_asset, upstream_fields

SNIPPET_REASON = ("no registry component builds or combines Alteryx report snippets (pdf_report and html_dashboard render a "
                  "whole DataFrame with their own design); the snippet is an HTML string column built by alteryx_rt")


def _sel(el) -> bool:
    return (el.get("selected", "True") or "True").lower() == "true"


def _emit(ctx, tool: Tool, p: ToolPlan, body: str, reason: str, ins: list | None = None, anchor: str = "Output", notes=()) -> None:
    ins = [_one_input(ctx, tool)] if ins is None else ins
    name = ctx.asset_name(tool, anchor)
    p.outputs[anchor] = name
    p.python.append(PyAsset(name, _py_asset(ctx, tool, name, ins, [], body, anchor=anchor)))
    p.status = P.PYTHON_TODO if p.todos else P.PYTHON
    p.python_reason = reason
    p.notes.extend(notes)


def _saved_types(ctx, tool: Tool) -> dict:
    return {f.name: (f.type, f.size or None, f.scale or None) for f in upstream_fields(ctx, tool)}


def _style_attrs(tool: Tool, path: str) -> dict:
    return {s.get("Name"): dict(s.attrib) for s in tool.config.findall(path) if s.get("Name")}


# ---------------------------------------------------------------- RTF (the Text tool's rich text) -> HTML

_RTF_TOKEN = re.compile(r"\\([a-zA-Z]+)(-?\d+)? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|([^\\{}]+)", re.S)
_RTF_SKIP = {"fonttbl", "colortbl", "stylesheet", "info", "pict", "header", "footer", "generator", "listtable", "listoverridetable"}


def rtf_to_html(rtf: str) -> str:
    """The subset of RTF that Alteryx's Report Text editor writes: paragraphs and alignment, bold / italic / underline,
    font size, font and colour tables. Anything else is dropped (the text is kept)."""
    fonts, colors = {}, [""]
    stack = []
    st = {"b": False, "i": False, "ul": False, "fs": 24, "cf": 0, "f": 0, "skip": None}
    align = "left"
    paras, runs, buf = [], [], []
    color_parts = {}

    def flush_text():
        t = "".join(buf)
        buf.clear()
        if t:
            runs.append((dict(st), t))

    def flush_para(force=False):
        flush_text()
        if runs or force:
            html = []
            for s, t in runs:
                css = f"font-size:{s['fs'] / 2:g}pt;"
                if s["f"] in fonts:
                    css += f"font-family:{fonts[s['f']]};"
                if s["cf"] and s["cf"] < len(colors) and colors[s["cf"]]:
                    css += f"color:{colors[s['cf']]};"
                if s["b"]:
                    css += "font-weight:bold;"
                if s["i"]:
                    css += "font-style:italic;"
                if s["ul"]:
                    css += "text-decoration:underline;"
                html.append(f'<span style="{css}">{_html.escape(t)}</span>')
            paras.append(f'<p style="margin:0;text-align:{align}">{"".join(html) or "&nbsp;"}</p>')
            runs.clear()

    for m in _RTF_TOKEN.finditer(rtf):
        word, num, hexch, sym, brace, text = m.groups()
        if brace == "{":
            flush_text()
            stack.append(dict(st))
            continue
        if brace == "}":
            flush_text()
            st = stack.pop() if stack else st
            continue
        skip = st.get("skip")
        if word:
            if word in _RTF_SKIP:
                st["skip"] = word
                if word == "colortbl":
                    colors[:] = []
                continue
            if skip == "colortbl":
                if word in ("red", "green", "blue"):
                    color_parts[word] = int(num or 0)
                continue
            if skip == "fonttbl":
                if word == "f":
                    st["fontidx"] = int(num or 0)
                continue
            if skip:
                continue
            n = int(num) if num is not None else None
            if word == "par" or word == "line":
                flush_para(force=True)
            elif word == "pard":
                align = "left"
            elif word in ("qc", "qr", "ql", "qj"):
                align = {"qc": "center", "qr": "right", "ql": "left", "qj": "justify"}[word]
            elif word in ("b", "i"):
                flush_text()
                st[word] = n != 0
            elif word == "ul":
                flush_text()
                st["ul"] = n != 0
            elif word == "ulnone":
                flush_text()
                st["ul"] = False
            elif word == "fs" and n:
                flush_text()
                st["fs"] = n
            elif word in ("cf", "f") and n is not None:
                flush_text()
                st[word] = n
            elif word == "plain":
                flush_text()
                st.update(b=False, i=False, ul=False, fs=24, cf=0)
            elif word == "tab":
                buf.append("\t")
            elif word == "u" and n is not None:
                buf.append(chr(n % 65536))
                st["_skipnext"] = True
            continue
        if sym is not None:
            if sym == "*":
                st["skip"] = "*"
            elif skip:
                continue
            elif sym in "\\{}":
                buf.append(sym)
            elif sym == "~":
                buf.append("\u00a0")
            elif sym in "\r\n":
                flush_para(force=True)
            continue
        if hexch is not None:
            if st.pop("_skipnext", False):
                continue
            if not skip:
                buf.append(bytes([int(hexch, 16)]).decode("cp1252", errors="replace"))
            continue
        if text is not None:
            if skip == "fonttbl":
                for part in text.split(";")[:-1] if ";" in text else []:
                    fonts[st.get("fontidx", 0)] = (part.strip() or "Arial")
                continue
            if skip == "colortbl":
                for _ in range(text.count(";")):
                    if color_parts:
                        colors.append("#%02x%02x%02x" % (color_parts.get("red", 0), color_parts.get("green", 0), color_parts.get("blue", 0)))
                        color_parts.clear()
                    else:
                        colors.append("")
                continue
            if skip:
                continue
            t = text.replace("\r", "").replace("\n", "")
            if st.pop("_skipnext", False) and t:
                t = t[1:]
            buf.append(t)
    flush_para()
    while paras and paras[-1].endswith(">&nbsp;</p>"):  # the editor's trailing \par
        paras.pop()
    return "".join(paras)


# ---------------------------------------------------------------- Table

def h_table(ctx, tool: Tool, p: ToolPlan) -> None:
    mode = tool.text("TableMode") or "Basic"
    if mode != "Basic":
        raise Stub(f"Report Table mode {mode!r} is not converted (only Basic)")
    groups = [f.get("name") for f in tool.config.findall("GroupingFields/Field") if f.get("name")]
    fields, deselected = [], []
    for f in tool.config.findall("TableFields/Field"):
        if not _sel(f):
            deselected.append(f.get("name"))
            continue
        d = {"name": f.get("name"), "align": f.get("Alignment") or "Left"}
        if f.get("Width"):
            d["width"] = f.get("Width")
        if (f.get("Places") or "").strip().isdigit():
            d["places"] = int(f.get("Places"))
        fields.append(d)
    for d in fields:
        if d["name"] == "*Unknown":
            d["exclude"] = [n for n in deselected if n != "*Unknown"]
    styles = _style_attrs(tool, "TableStyles/Style")
    out = "Table"
    if tool.config.find("StyleRules") is not None and len(tool.config.find("StyleRules")):
        p.todos.append("conditional style rules (StyleRules) are not applied")
    if tool.flag("ShowBarGraph"):
        p.todos.append("the in-cell bar graph (ShowBarGraph) is not drawn")
    body = (f"return rt.report_table(in0, {fields!r}, group_by={groups!r}, show_header={tool.flag('ShowHeader', True)!r}, "
            f"styles={styles!r}, width={(tool.text('Width') or '100%')!r}, out_field={out!r})")
    _emit(ctx, tool, p, body, SNIPPET_REASON, notes=[
        f"Report Table -> rt.report_table: an HTML table per {'group of ' + ', '.join(groups) if groups else 'run (all rows)'} in field {out!r}"
        + ("; the group fields are kept, one row per group" if groups else "; one row, the input fields are dropped (as Alteryx's MetaInfo shows)")
        + ". Values as Alteryx writes them as text; fonts, colours and alternating rows from the saved styles; Alteryx's PCXML look is approximated"])


# ---------------------------------------------------------------- Text

def h_text(ctx, tool: Tool, p: ToolPlan) -> None:
    raw = tool.flag("RawMode")
    rich = tool.flag("RichTextMode") and not raw
    if rich:
        template, escape = rtf_to_html(tool.text("RichTextString")), True
        how = "rich text (RTF converted to HTML: paragraphs, alignment, bold/italic/underline, size, colour)"
    elif raw:
        template, escape = tool.text("Message"), False
        how = "raw HTML/PCXML message, inserted as written (field values are inserted unescaped, as written)"
        if re.search(r"<\s*(PCXML|PCXMLTable|ReportObject)\b", template, re.I):
            p.todos.append("the raw message contains PCXML tags, which HTML viewers ignore")
    else:
        template, escape = _html.escape(tool.text("Message")).replace("\n", "<br>"), True
        how = "plain text"
    if tool.config.find("Images") is not None and len(tool.config.find("Images")):
        p.todos.append("images embedded in the text are not converted")
    header = tool.flag("HeaderMode")
    hf = tool.text("HeaderField") if header else None
    if header and not hf:
        raise Stub("Report Text adds to an existing snippet but names no field")
    out = tool.text("Output") or "Text"
    pos = tool.text("Position") or "Above"
    if tool.config.find("Message") is not None and not template.strip() and not rich:
        p.notes.append("the text is empty")
    data_in = [a for c, a in ctx.inputs(tool) if c.dest_anchor != "Action"]
    if any(a is None for a in data_in):
        raise Stub("its input comes from a tool that produces no asset (dropped or unconverted upstream)")
    if not data_in and hf:
        raise Stub(f"Report Text adds to the snippet field {hf!r} but has no input")
    body = (f"return rt.report_text({'in0' if data_in else 'None'}, {template!r}, escape={escape!r}, out_field={out!r}"
            + (f", header_field={hf!r}, position={pos!r}" if hf else "") + ")")
    fmts = sorted({m for m in re.findall(r"\[[^\[\]:]+:([^\[\]:]*)\]", template) if m and m != "A" and not m.isdigit()})
    if fmts:
        p.todos.append(f"field formats {', '.join(fmts)} are inserted as plain text")
    if not data_in:
        p.notes.append("no input connected: one row holding the text, as Alteryx's Text tool does without an input")
    _emit(ctx, tool, p, body, SNIPPET_REASON, ins=data_in[:1], notes=[
        f"Report Text -> rt.report_text from {how}: one snippet per row"
        + (f", placed {pos.lower()} the existing snippet field {hf!r}" if hf else f" in field {out!r}")
        + "; [Field] / [Field:N] insert the row's value (N decimals, no thousands separator: UNCONFIRMED); <Link text|url> becomes a hyperlink"])


# ---------------------------------------------------------------- Layout

def h_layout(ctx, tool: Tool, p: ToolPlan) -> None:
    mode = tool.text("GroupingMode") or "PerRecord"
    groups = [f.get("name") for f in tool.config.findall("GroupingFields/Field") if f.get("name")]
    if mode not in ("PerRecord", "PerRun") and not groups:
        raise Stub(f"Layout mode {mode!r} with no grouping fields is not converted")
    fields = []
    for f in tool.config.findall("LayoutFields/Field"):
        if not _sel(f) or f.get("name") == "*Unknown":
            continue
        d = {"name": f.get("name"), "align": f.get("Alignment") or ""}
        if f.get("Width"):
            d["width"] = f.get("Width")
        if f.get("Color"):
            d["color"] = f.get("Color")
        fields.append(d)
    if not fields:
        raise Stub("Layout selects no fields")
    sep_el, brd_el = tool.config.find("SeparatorStyle"), tool.config.find("BorderStyle")

    def style(el):
        if el is None:
            return None
        return {"Enabled": (el.get("Enabled", "false").lower() == "true"), "Color": el.get("Color", "#000000"), "Width": el.get("Width", "1")}

    if tool.flag("MergeIntoTable"):
        p.todos.append("'Merge into a table' is not reproduced: each record's layout is combined as a separate block")
    if (tool.text("SectionNameForGroup") or tool.text("SectionNameForAllRecords")).strip():
        p.todos.append("section names (document bookmarks) are not produced")
    try:
        padding = int(float(tool.text("Padding") or 0))
    except ValueError:
        padding = 0
    orient = tool.text("Orientation") or "V"
    body = (f"return rt.report_layout(in0, {fields!r}, orientation={orient!r}, mode={mode!r}, group_by={groups!r}, "
            f"preserve_fields={tool.flag('PreserveSourceFields')!r}, padding={padding!r}, separator={(tool.text('Separator') or 'Continuous')!r}, "
            f"sep_style={style(sep_el)!r}, border={style(brd_el)!r}, out_field='Layout')")
    _emit(ctx, tool, p, body, SNIPPET_REASON, notes=[
        f"Layout -> rt.report_layout: {', '.join(d['name'] for d in fields)} combined {'horizontally' if orient == 'H' else 'vertically'} "
        + {"PerRecord": "per record", "PerRun": "for all records together"}.get(mode, f"per group of {', '.join(groups)}")
        + " into field 'Layout'" + ("" if mode == "PerRecord" else "; each record's fields are combined first, then the records (assumed)")])


# ---------------------------------------------------------------- Render

def h_render(ctx, tool: Tool, p: ToolPlan) -> None:
    if tool.flag("BatchMode"):
        raise Stub("Render in batch mode (one file per group) is not converted")
    field = tool.text("DataField")
    if not field:
        raise Stub("Render names no data field")
    raw = (tool.text("OutputFile") or "").strip()
    name = ctx.asset_name(tool, "Output")
    if raw:
        ext = PureWindowsPath(raw).suffix.lower().lstrip(".")
        path = _local_path(raw)
        p.connections.append(raw)
        if ext not in ("html", "htm"):
            path = re.sub(r"\.[A-Za-z0-9]+$", "", path) + ".html"
            p.todos.append(f"Alteryx renders {ext.upper() or 'this format'} ({PureWindowsPath(raw).name}); the HTML document is written next to it "
                           f"({PureWindowsPath(path).name}): convert it (e.g. print to PDF) or change readers of the {ext.upper()} file")
    else:
        ext = (tool.text("TempFileType") or "html").lower()
        path = "${ALTERYX_DATA_DIR}/" + name + ".html"
        p.notes.append(f"Render with no output file (Alteryx only showed a temporary {ext.upper()} preview): written to {path}")
    p.env.append("ALTERYX_DATA_DIR")
    pt = tool.config.find("PaperType")
    page = {}
    if pt is not None:
        w, h = pt.get("Width"), pt.get("Height")
        if not tool.flag("PortraitMode", True):
            w, h = h, w
        page = {"width": w, "height": h, "left": pt.get("Left"), "right": pt.get("Right"), "top": pt.get("Top"), "bottom": pt.get("Bottom")}
    style = _style_attrs(tool, "DefaultStyles/Style").get("TextStyle", {})
    style = {k: v for k, v in style.items() if k in ("FontName", "FontSize", "ForeColor", "Justify")}
    if tool.flag("ShowHeader") or tool.flag("ShowFooter"):
        p.todos.append("the page header/footer is not produced")
    title = (tool.annotation or "").strip() or "Alteryx report"
    body = (f"return rt.report_render(in0, {field!r}, {path!r}, separator={(tool.text('Separator') or 'Continuous')!r}, "
            f"page={page!r}, style={style!r}, title={title!r})")
    _emit(ctx, tool, p, body, SNIPPET_REASON + "; pdf_report would render HTML to PDF (template_html) but does not expand ${VAR} in file_path",
          notes=[f"Render -> rt.report_render: every row's {field!r} snippet written to one HTML document ({path}); "
                 "the asset's value is one row with the path. Page size/margins become a CSS @page rule"])


# ---------------------------------------------------------------- Report Header

def h_report_header(ctx, tool: Tool, p: ToolPlan) -> None:
    v = {e.get("name"): (e.text or "").strip() for e in tool.config.findall("Value")}
    up = _one_input(ctx, tool)
    logo = None
    if (v.get("IncludeImage", "").lower() == "true"):
        if v.get("OwnLogo", "").lower() == "true" and v.get("ImageFile"):
            logo = _local_path(v["ImageFile"])
            p.env.append("ALTERYX_DATA_DIR")
            p.connections.append(v["ImageFile"])
        else:
            p.todos.append("the stock Alteryx logo is not included in the header")
    if v.get("Language", "English") not in ("", "English"):
        p.todos.append(f"header language {v['Language']!r}: the date is formatted in the system locale")
    anchors = [c.origin_anchor for c in ctx.wf.outputs_of(tool.tool_id)] or ["Output13"]
    anchor = anchors[0]
    body = (f"return rt.report_header(in0, {v.get('HeaderText', '')!r}, include_date={v.get('IncludeDate', '').lower() == 'true'!r}, "
            f"date_format={(v.get('OutputFormat') or 'yyyy-MM-dd hh:mm:ss')!r}, logo_path={logo!r}, out_field='Header')")
    _emit(ctx, tool, p, body, SNIPPET_REASON, ins=[up], anchor=anchor, notes=[
        "Report Header (stock macro) -> rt.report_header: the input plus a 'Header' snippet with the title"
        + (" and the run date (.NET format converted)" if v.get("IncludeDate", "").lower() == "true" else "")])


# ---------------------------------------------------------------- Image

def h_image(ctx, tool: Tool, p: ToolPlan) -> None:
    mode = tool.text("ImageMode") or "File"
    ins = [a for a in ctx.input_assets(tool) if a]
    width = None
    st = tool.config.find("ImageStyle")
    if st is not None and st.get("FixedWidth", "false").lower() == "true":
        width = st.get("ImageWidth")
    if mode == "Static":
        data = "".join((tool.text("EncodedImage") or "").split())
        if not data:
            raise Stub("Image (static) with no saved image")
        args = f"data={data!r}"
        how = "the image saved in the workflow (embedded as base64)"
    elif mode == "File":
        fn = (tool.text("Filename") or "").strip()
        if not fn:
            raise Stub("Image from a file with no file name saved")
        if tool.flag("ModifyFilename"):
            raise Stub("Image with a file name modified from a field is not converted")
        args = f"path={_local_path(fn)!r}"
        p.env.append("ALTERYX_DATA_DIR")
        p.connections.append(fn)
        how = f"the file {PureWindowsPath(fn).name} (read at run time from ALTERYX_DATA_DIR)"
    else:
        raise Stub(f"Image mode {mode!r} (image from a field) is not converted")
    body = f"return rt.report_image({'in0' if ins else 'None'}, {args}, width={width!r}, out_field='Image')"
    _emit(ctx, tool, p, body, SNIPPET_REASON, ins=ins[:1], notes=[f"Report Image -> rt.report_image: an <img> snippet 'Image' from {how}"])
    if ins:
        p.notes.append("one image per input row")


# ---------------------------------------------------------------- charts

def _xml_json(el):
    """A Newtonsoft XML-serialized JSON object back to Python: repeated tags and json:Array="true" are lists, leaf
    text is a bool/number/string."""
    kids = list(el)
    if not kids:
        t = (el.text or "").strip()
        if t in ("true", "false"):
            return t == "true"
        if re.fullmatch(r"-?\d+", t):
            return int(t)
        if re.fullmatch(r"-?\d*\.\d+(e-?\d+)?|-?\d+e-?\d+", t, re.I):
            return float(t)
        return t
    out, arrays = {}, set()
    for k in kids:
        tag = k.tag.split("}")[-1]
        val = _xml_json(k)
        if tag in out:
            if tag not in arrays:
                out[tag] = [out[tag]]
                arrays.add(tag)
            out[tag].append(val)
        elif any(a.endswith("}Array") and v.lower() == "true" for a, v in k.attrib.items()):
            out[tag] = [val]
            arrays.add(tag)
        else:
            out[tag] = val
    return out


def _strip_data(obj):
    """Drop data snapshots the editor saved next to the *src column names (x, y, groups, ...)."""
    if isinstance(obj, list):
        return [_strip_data(x) for x in obj]
    if not isinstance(obj, dict):
        return obj
    srcs = {k[:-3] for k in obj if k.endswith("src")}
    return {k: _strip_data(v) for k, v in obj.items() if k not in srcs}


def _chart_deps(ctx, p):
    ctx.deps.add("plotly")
    p.notes.append("charts are drawn with plotly when installed (interactive HTML loading plotly.js from its CDN), else as a PNG with "
                   "matplotlib (ALTERYX_CHART_ENGINE picks one); chart styling is approximated")


def h_plotly(ctx, tool: Tool, p: ToolPlan) -> None:
    cf = tool.config.find("ChartingFields")
    if cf is None:
        raise Stub("Interactive Chart with no saved chart configuration")
    data = _xml_json(cf)
    traces = data.get("Traces") or []
    traces = traces if isinstance(traces, list) else [traces]
    traces = _strip_data(traces)
    if not traces:
        raise Stub("Interactive Chart with no traces")
    for t in traces:
        if not isinstance(t, dict) or not any(k.endswith("src") for k in t):
            raise Stub("Interactive Chart trace with no data fields (xsrc/ysrc)")
    layout = data.get("Layout") or {}
    batch = data.get("Batch") or {}
    by = batch.get("ColumnsToBatchBy") or []
    by = by if isinstance(by, list) else [by]
    by = [b for b in by if b]
    tmpl = batch.get("TemplateString") if by else None
    _chart_deps(ctx, p)
    body = f"return rt.plotly_chart(in0, {traces!r}, {layout!r}, batch_by={by!r}, title_template={tmpl!r}, out_field='Chart')"
    _emit(ctx, tool, p, body, SNIPPET_REASON, notes=[
        f"Interactive Chart -> rt.plotly_chart: the saved plotly.js traces/layout with data from the *src fields; "
        + (f"one chart per batch of {', '.join(by)} (batch fields kept, title from the template)" if by else "one chart for all rows")
        + " in field 'Chart'; a groupby transform becomes one trace per group value (plotly removed transforms)"])


def h_report_chart(ctx, tool: Tool, p: ToolPlan) -> None:
    from .runtime_report import _REPORT_CHART
    ctype = tool.text("ChartType")
    if ctype not in _REPORT_CHART:
        raise Stub(f"Report Chart type {ctype or '(not saved)'} is not converted")
    if tool.flag("CombinationChart"):
        raise Stub("Report Chart combination chart is not converted")
    series, colors = [], []
    sl = tool.config.find("SeriesList")
    for i, s in enumerate(list(sl) if sl is not None else [], start=1):
        ys = [(y.text or "").strip() for y in s.findall("Y_ValueField")]
        if len(ys) != 1:
            raise Stub(f"Report Chart series with {len(ys)} value fields is not converted")
        if ys[0] and ys[0] != "[None]":
            series.append(ys[0])
            st = tool.config.find(f"StylesSeries{i}")
            colors.append(st.get("SeriesColor") if st is not None else None)
    if not series:
        raise Stub("Report Chart with no series")
    groups = [f.get("name") or f.get("field") for f in tool.config.findall("GroupingFields/Field")]
    gs = tool.config.find("GeneralStyles")
    g = gs.attrib if gs is not None else {}
    leg = tool.config.find("ChartTypeStyles")
    show_legend = (leg.get("ShowChartLegend", "true").lower() == "true") if leg is not None else True
    if leg is not None and leg.get("TransposeData", "Record") != "Record":
        raise Stub(f"Report Chart with transposed data ({leg.get('TransposeData')}) is not converted")
    try:
        w, h = int(float(g.get("ChartSizeW", 432))), int(float(g.get("ChartSizeH", 252)))
    except ValueError:
        w, h = 432, 252
    _chart_deps(ctx, p)
    p.notes.append("Report Chart fonts, gridlines, axis overrides, data labels and watermark are not reproduced"
                   + ("; the Bar type is drawn as vertical bars (UNCONFIRMED)" if ctype in ("Bar", "StackedBar") else ""))
    body = (f"return rt.report_chart(in0, {ctype!r}, {tool.text('LabelField')!r}, {series!r}, group_by={groups!r}, "
            f"title={g.get('ChartTitle', '')!r}, subtitle={g.get('ChartSubTitle', '')!r}, width={w!r}, height={h!r}, "
            f"colors={colors!r}, show_legend={show_legend!r}, out_field='Chart')")
    _emit(ctx, tool, p, body, SNIPPET_REASON, notes=[
        f"Report Chart ({ctype}) -> rt.report_chart: x = {tool.text('LabelField') or 'record number'}, series {', '.join(series)}"
        + (f", one chart per group of {', '.join(groups)}" if groups else ", one chart for all rows") + ", in field 'Chart'"])


def h_report_map(ctx, tool: Tool, p: ToolPlan) -> None:
    ref = tool.text("ReferenceMap")
    raise Stub("Report Map draws spatial layers over a reference base map" + (f" ({ref})" if ref else "")
               + "; no converter (a folium/geopandas map snippet would be needed)")


# ---------------------------------------------------------------- Email

def h_email(ctx, tool: Tool, p: ToolPlan) -> None:
    up = _one_input(ctx, tool)
    kw, envs = [], ["ALTERYX_EMAIL_ENABLED", "ALTERYX_SMTP_HOST"]
    for part, env in (("To", "ALTERYX_EMAIL_TO"), ("Cc", "ALTERYX_EMAIL_CC"), ("Bcc", "ALTERYX_EMAIL_BCC"), ("From", "ALTERYX_EMAIL_FROM")):
        key = "sender" if part == "From" else part.lower()
        val = tool.text(part).strip()
        if tool.flag(f"{part}IsField"):
            if val:
                kw.append(f"{key}_field={val!r}")
        elif val:
            kw.append(f"{key}={env!r}")
            envs.append(env)
            p.todos.append(f"set {env} (the workflow's literal {part} address is not copied)")
        elif part in ("To", "From"):
            kw.append(f"{key}={env!r}")
            envs.append(env)
            p.todos.append(f"set {env}: the workflow saved no {part} address")
    subj = tool.text("Subject")
    kw.append(f"subject_field={subj!r}" if tool.flag("SubjectIsField") else f"subject={subj!r}")
    bodyv = tool.text("Body")
    kw.append(f"body_field={bodyv!r}" if tool.flag("BodyIsField") else f"body={bodyv!r}")
    att = [f.get("name") or (f.text or "").strip() for f in tool.config.findall("Attachments/Field") if _sel(f)]
    if att:
        kw.append(f"attachment_fields={att!r}")
    if tool.text("SMTPServerName").strip():
        p.todos.append("set ALTERYX_SMTP_HOST (the workflow's SMTP server name is not copied)")
    auth = tool.flag("SMTPAuth")
    if auth:
        envs += ["ALTERYX_SMTP_USER", "ALTERYX_SMTP_PASSWORD"]
        p.todos.append("SMTP authentication: set ALTERYX_SMTP_USER / ALTERYX_SMTP_PASSWORD (credentials are not copied)")
    if (tool.text("Enabled") or "True").strip().lower() == "false":
        p.todos.append("the Email tool was disabled in Alteryx")
    kw += [f"port={int(tool.text('Port') or 25)!r}", f"encryption={(tool.text('Encryption') or 'None')!r}", f"use_auth={auth!r}"]
    p.env.extend(envs)
    p.todos.append("sends nothing until ALTERYX_EMAIL_ENABLED=1 (the asset fails with ALTERYX-CAVEAT listing what it would send)")
    _emit(ctx, tool, p, f"return rt.send_email(in0, {', '.join(kw)})",
          "smtp_send_asset fits per-row sending but needs host and sender as literal YAML strings (no env-var fallback), and it "
          "sends as soon as it is materialized; the Python asset is gated by ALTERYX_EMAIL_ENABLED", ins=[up],
          notes=["Email -> rt.send_email: one message per row; a report-snippet body is sent as HTML"])


# ---------------------------------------------------------------- profiling

def h_field_info(ctx, tool: Tool, p: ToolPlan) -> None:
    types = _saved_types(ctx, tool)
    if not types:
        p.todos.append("upstream field types were not saved: Type is inferred from pandas dtypes (Int64 / Double / Bool / DateTime / V_WString) and Size/Scale are Null")
    _emit(ctx, tool, p, f"return rt.field_info(in0, types={types!r})",
          "no registry component lists field metadata as rows (dataframe_describe / profile_asset compute statistics)",
          notes=["Field Info -> rt.field_info: one row per field (Name, Type, Size, Scale, Source, Description); Type/Size/Scale from the "
                 "field types Alteryx saved upstream at conversion time; Source and Description are Null"])


def h_basic_profile(ctx, tool: Tool, p: ToolPlan) -> None:
    types = _saved_types(ctx, tool)
    try:
        lim = int(tool.text("Limit_UniqueCount") or 10000)
    except ValueError:
        lim = 10000
    p.todos.append("Histogram, OKs, the percentile 'Margin Of Error' rows and spatial properties are not produced; percentiles are exact "
                   "(Alteryx estimates them)")
    if not types:
        p.todos.append("upstream field types were not saved: Data Type is inferred from pandas dtypes and Size is Null")
    _emit(ctx, tool, p, f"return rt.basic_data_profile(in0, types={types!r}, limit_unique={lim!r})",
          "dataframe_describe returns pandas describe() wide (one row per column, count/mean/std/...) and profile_asset writes metadata; "
          "Alteryx's Basic Data Profile is long FieldName / Name / Value text rows with its own property names",
          notes=["Basic Data Profile -> rt.basic_data_profile: FieldName / Name / Value rows with Alteryx's property names (Name, Data Type, "
                 "Size, Source, Description, Nulls, Non-Nulls, Unique Values, Uniques, Minimum, Maximum, numeric Sum/Average/Standard "
                 "Deviation/Variance/percentiles, text length and whitespace counts), names read from saved Cross Tab MetaInfo in the corpus"])


HANDLERS_REPORT = {
    "PortfolioComposerTable": h_table,
    "PortfolioComposerText": h_text,
    "PortfolioComposerLayout": h_layout,
    "PortfolioComposerRender": h_render,
    "PortfolioComposerImage": h_image,
    "ReportHeader": h_report_header,
    "PlotlyCharting": h_plotly,
    "AlteryxReportChartGui": h_report_chart,
    "ReportMap": h_report_map,
    "Email": h_email,
    "FieldInfo": h_field_info,
    "BasicDataProfile": h_basic_profile,
}
