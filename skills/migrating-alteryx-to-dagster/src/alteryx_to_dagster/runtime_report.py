"""Alteryx reporting tools (Table, Text, Layout, Render, Report Header, Image, charts, Email) and the profiling tools
(Basic Data Profile, Field Info). Concatenated after runtime.py into the generated alteryx_rt.py.

A report snippet is modelled as an HTML string in a column named as Alteryx names the snippet field (Table, Text,
Layout, Chart, Image, Header). Alteryx's own snippets are PCXML, rendered by its engine; the HTML here reproduces the
content (values, order, grouping, alignment, the configured fonts and colours) but not the exact look. Render writes
an HTML document. Optional libraries (plotly, matplotlib) are imported inside the functions that use them.

Do not add `from __future__ import annotations` (Dagster reads annotations at run time).
"""
import base64 as _b64
import html as _html
import io as _io
import os as _os
import re as _re
import datetime as _rdt

import pandas as pd


# ====================================================================== shared

def _rs(v):
    """A value as report text: Null is empty, numbers and dates as Alteryx writes them as text."""
    if v is None:
        return ""
    try:
        if pd.isna(v):
            return ""
    except (TypeError, ValueError):
        pass
    return _s(v)  # noqa: F821  (runtime.py)


def _esc(v, places=None):
    if places is not None and _num(v) and _rs(v) != "":  # noqa: F821  (runtime.py)
        return f"{float(v):.{places}f}"
    return _html.escape(_rs(v), quote=True)


def _as_html(v):
    """A layout/render cell: a snippet (HTML) is kept, any other value is shown as escaped text."""
    t = _rs(v)
    return t if t.lstrip().startswith("<") else _html.escape(t)


def _groups(df, group_by):
    """(key tuple, sub-frame) per group, in order of first appearance (Alteryx keeps input order)."""
    if not group_by:
        return [((), df)]
    missing = [g for g in group_by if g not in df.columns]
    if missing:
        raise KeyError(f"group field(s) {missing} not in the input (fields: {list(df.columns)})")
    return [(k if isinstance(k, tuple) else (k,), g) for k, g in df.groupby(list(group_by), sort=False, dropna=False)]


def _snippet_frame(rows, group_by, out_field):
    return pd.DataFrame(rows, columns=list(group_by) + [out_field])


# ====================================================================== Table

def report_table(df, fields, group_by=(), show_header=True, styles=None, width="100%", out_field="Table"):
    """Table: one HTML table per group (or one for all rows), as the field `out_field`; grouped output keeps the group
    fields. `fields` lists {"name", "align", "width", "places"} in display order (places: decimals of a number); the entry "*Unknown" stands for every input
    field not listed (`exclude` names listed-but-deselected fields)."""
    styles = styles or {}
    cols = []
    listed = {f["name"] for f in fields}
    for f in fields:
        if f["name"] == "*Unknown":
            for c in df.columns:
                if c not in listed and c not in f.get("exclude", ()):
                    cols.append({"name": c, "align": f.get("align", "Left"), "width": ""})
        elif f["name"] in df.columns:
            cols.append(f)
    d, h = styles.get("Data", {}), styles.get("Header", {})
    b = styles.get("Borders", {})
    border = f'{b.get("Width", "1")}px solid {b.get("DataColor", "#000000")}'

    def font(st):
        f = st.get("Font", "Arial")
        bold = f.startswith("B-")
        return (f"font-family:{f[2:] if bold else f};font-size:{st.get('Size', '8')}pt;color:{st.get('TextColor', '#000000')};"
                + ("font-weight:bold;" if bold else ""))

    rows = []
    for key, g in _groups(df, group_by):
        out = [f'<table style="width:{width};border-collapse:collapse;border:{border}">']
        if show_header:
            out.append("<tr>" + "".join(
                f'<th style="{font(h)}background:{h.get("BackColor", "#dbdbdb")};text-align:{c.get("align", "Left").lower()};border:{border}'
                + (f';width:{c["width"]}' if c.get("width") else "") + f'">{_html.escape(c["name"])}</th>' for c in cols) + "</tr>")
        alt = d.get("AltColor")
        every = int(d.get("RowGroup", "1") or 1)
        for i, (_, r) in enumerate(g.iterrows()):
            bg = alt if alt and (i // every) % 2 == 1 else d.get("BackColor", "#ffffff")
            out.append("<tr>" + "".join(
                f'<td style="{font(d)}background:{bg};text-align:{c.get("align", "Left").lower()};border:{border}">{_esc(r[c["name"]], c.get("places"))}</td>'
                for c in cols) + "</tr>")
        out.append("</table>")
        rows.append(list(key) + ["".join(out)])
    return _snippet_frame(rows, group_by, out_field)


# ====================================================================== Text

_FIELD_REF = _re.compile(r"\[([^\[\]]+?)(?::([^\[\]:]*))?\]")
_LINK = _re.compile(r"(?:<|&lt;)Link\s+([^|<>]*?)\|([^<>]*?)(?:>|&gt;)")


def _fmt_field(v, fmt):
    """[Field:fmt]: A (or none) inserts the value as text; a number N inserts a number with N decimals
    (no thousands separator: UNCONFIRMED)."""
    if fmt and fmt.isdigit():
        try:
            return f"{float(v):.{int(fmt)}f}" if _rs(v) != "" else ""
        except (TypeError, ValueError):
            return _rs(v)
    return _rs(v)


def fill_fields(template, row, escape=True):
    """Replace every [Field] / [Field:fmt] naming an input field with the row's value; other brackets stay."""
    def sub(m):
        name, fmt = m.group(1), m.group(2)
        if name not in row:
            return m.group(0)
        t = _fmt_field(row[name], fmt)
        return _html.escape(t) if escape else t
    out = _FIELD_REF.sub(sub, template)
    return _LINK.sub(lambda m: f'<a href="{m.group(2).strip()}">{m.group(1).strip()}</a>', out)


def report_text(df, template, escape=True, out_field="Text", header_field=None, position="Above"):
    """Text: an HTML snippet per row built from `template` (fields substituted). With header_field, the text is placed
    above or below that existing snippet field instead (Alteryx's 'add to an existing report snippet'). With no input
    (df None) the result is one row holding the text."""
    if df is None:
        df = pd.DataFrame(index=[0])
    out = df.copy()
    vals = []
    for _, r in df.iterrows():
        rd = r.to_dict()
        t = f"<div>{fill_fields(template, rd, escape)}</div>"
        if header_field:
            if header_field not in rd:
                raise KeyError(f"Report Text: snippet field {header_field!r} not in the input")
            cur = _as_html(rd[header_field])
            t = t + cur if position != "Below" else cur + t
        vals.append(t)
    out[header_field or out_field] = pd.Series(vals, index=df.index, dtype=object)
    return out


# ====================================================================== Layout

def _combine(cells, orientation, padding=0, separator=None, sep_style=None, border=None):
    """Cells [(html, align, width, color)] side by side (H) or stacked (V)."""
    pad = f"padding:{padding}px;" if padding else ""
    sep = ""
    if sep_style and sep_style.get("Enabled"):
        sep = f'{sep_style.get("Width", 1)}px solid {sep_style.get("Color", "#000000")}'
    brd = f'border:{border.get("Width", 2)}px solid {border.get("Color", "#000000")};' if border and border.get("Enabled") else ""
    if orientation == "H":
        tds = []
        for i, (h, align, width, color) in enumerate(cells):
            st = pad + (f"width:{width};" if width else "") + (f"background:{color};" if color else "")
            st += (f"vertical-align:{align.lower()};" if align.lower() in ("top", "middle", "bottom") else f"text-align:{align.lower()};")
            if sep and i:
                st += f"border-left:{sep};"
            tds.append(f'<td style="{st}">{h}</td>')
        return f'<table style="width:100%;border-collapse:collapse;{brd}"><tr>{"".join(tds)}</tr></table>'
    divs = []
    for i, (h, align, width, color) in enumerate(cells):
        st = pad + (f"text-align:{align.lower()};" if align else "") + (f"background:{color};" if color else "")
        if sep and i:
            st += f"border-top:{sep};"
        if separator == "Breaking" and i < len(cells) - 1:
            st += "page-break-after:always;"
        divs.append(f'<div style="{st}">{h}</div>')
    return f'<div style="{brd}">{"".join(divs)}</div>'


def report_layout(df, fields, orientation="V", mode="PerRecord", group_by=(), preserve_fields=False, padding=0,
                  separator="Continuous", sep_style=None, border=None, out_field="Layout"):
    """Layout: combines the snippet fields `fields` ({"name", "align", "width", "color"}) horizontally (H) or
    vertically (V). PerRecord: one layout per row (with the input fields when preserve_fields). PerRun: all rows in
    one layout. Grouped: one layout per group, with the group fields. In PerRun/grouped mode each row's fields are
    combined first, then the rows are combined in the same orientation (assumed)."""
    for f in fields:
        if f["name"] not in df.columns:
            raise KeyError(f"Layout: field {f['name']!r} not in the input (fields: {list(df.columns)})")

    def one(r):
        return _combine([(_as_html(r[f["name"]]), f.get("align", ""), f.get("width", ""), f.get("color", "")) for f in fields],
                        orientation, padding, separator, sep_style, border)

    if mode == "PerRecord":
        vals = [one(r) for _, r in df.iterrows()]
        out = df.copy() if preserve_fields else pd.DataFrame(index=df.index)
        out[out_field] = pd.Series(vals, index=df.index, dtype=object)
        return out.reset_index(drop=True)
    rows = []
    for key, g in _groups(df, group_by if mode != "PerRun" else ()):
        cells = [(one(r), "", "", "") for _, r in g.iterrows()]
        rows.append(list(key) + [_combine(cells, orientation, padding, separator, sep_style, None)])
    return _snippet_frame(rows, group_by if mode != "PerRun" else (), out_field)


# ====================================================================== Render

def _out_path(path):
    p = _os.path.expandvars(path)
    if "$" in p:
        raise RuntimeError(f"output path {path!r}: set the environment variable it names (got {p!r})")
    return p


def report_render(df, data_field, path, separator="Continuous", page=None, style=None, title="Alteryx report"):
    """Render: writes every row's snippet in `data_field` to one HTML document at `path` (environment variables
    expanded) and returns one row with the path. Breaking separators become CSS page breaks; page size and margins go
    into an @page rule (they apply when the HTML is printed)."""
    if data_field not in df.columns:
        raise KeyError(f"Render: field {data_field!r} not in the input (fields: {list(df.columns)})")
    page, style = page or {}, style or {}
    sep = {"Breaking": '<div style="page-break-after:always"></div>', "Whitespace": '<div style="height:1em"></div>'}.get(separator, "")
    body = sep.join(_as_html(v) for v in df[data_field].tolist())
    w, h = page.get("width"), page.get("height")
    size = f"size:{w}pt {h}pt;" if w and h else ""
    margins = "".join(f"margin-{k}:{page[k]}pt;" for k in ("left", "right", "top", "bottom") if page.get(k) not in (None, ""))
    css = (f"@page {{{size}{margins}}}\n"
           f"body {{font-family:{style.get('FontName', 'Arial')};font-size:{style.get('FontSize', '14')}px;"
           f"color:{style.get('ForeColor', '#000000')};text-align:{style.get('Justify', 'Left').lower()};}}\n"
           "table {border-collapse:collapse;}")
    doc = (f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>{_html.escape(title)}</title>'
           f"<style>{css}</style></head><body>\n{body}\n</body></html>\n")
    out = _out_path(path)
    _os.makedirs(_os.path.dirname(_os.path.abspath(out)) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(doc)
    return pd.DataFrame({"path": [out], "snippets": [len(df)]})


# ====================================================================== Report Header / Image

_NET_DT = [("yyyy", "%Y"), ("yy", "%y"), ("MMMM", "%B"), ("MMM", "%b"), ("MM", "%m"), ("dddd", "%A"), ("ddd", "%a"),
           ("dd", "%d"), ("HH", "%H"), ("hh", "%I"), ("mm", "%M"), ("ss", "%S"), ("tt", "%p")]


def net_datetime_format(fmt, when=None):
    """A .NET custom date format (yyyy-MM-dd hh:mm:ss, as the Report Header saves it) applied to `when` (now)."""
    when = when or _rdt.datetime.now()
    out, i = [], 0
    while i < len(fmt):
        for k, v in _NET_DT:
            if fmt.startswith(k, i):
                out.append(when.strftime(v))
                i += len(k)
                break
        else:
            out.append(fmt[i])
            i += 1
    return "".join(out)


def image_html(data=None, path=None, mime="image/png", width=None):
    """An <img> snippet from base64 data or from a file (read now)."""
    if path:
        p = _out_path(path)
        with open(p, "rb") as fh:
            data = _b64.b64encode(fh.read()).decode("ascii")
        ext = _os.path.splitext(p)[1].lower().lstrip(".")
        mime = {"jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "bmp": "image/bmp", "svg": "image/svg+xml"}.get(ext, "image/png")
    if not data:
        raise RuntimeError("Image: no image data")
    data = "".join(data.split())
    return f'<img src="data:{mime};base64,{data}"' + (f' style="width:{width}px"' if width else "") + " />"


def report_header(df, text, include_date=False, date_format="yyyy-MM-dd hh:mm:ss", logo_path=None, out_field="Header"):
    """Report Header: the input with a Header snippet (title, optional run date, optional logo from a file)."""
    parts = []
    if logo_path:
        parts.append(f'<td style="width:1%">{image_html(path=logo_path)}</td>')
    date = f'<div style="font-size:10pt">{_html.escape(net_datetime_format(date_format))}</div>' if include_date else ""
    parts.append(f'<td><div style="font-size:18pt;font-weight:bold">{_html.escape(text)}</div>{date}</td>')
    snippet = f'<table style="width:100%"><tr>{"".join(parts)}</tr></table>'
    out = df.copy()
    out[out_field] = snippet
    return out


def report_image(df, data=None, path=None, mime="image/png", width=None, out_field="Image"):
    """Image: one snippet per input row (or one row with no input)."""
    snip = image_html(data=data, path=path, mime=mime, width=width)
    if df is None:
        return pd.DataFrame({out_field: [snip]})
    out = df.copy()
    out[out_field] = snip
    return out


# ====================================================================== charts

def _chart_engine():
    want = _os.environ.get("ALTERYX_CHART_ENGINE", "").lower()
    mods = {"plotly": "plotly.graph_objects", "matplotlib": "matplotlib"}
    for eng in ([want] if want else ["plotly", "matplotlib"]):
        try:
            __import__(mods[eng])
            return eng
        except (ImportError, KeyError):
            continue
    raise RuntimeError("chart tools need plotly (pip install plotly) or matplotlib (pip install matplotlib)"
                       + (f"; ALTERYX_CHART_ENGINE={want!r} is not importable" if want else ""))


def _col(df, name):
    if name not in df.columns:
        raise KeyError(f"chart field {name!r} not in the input (fields: {list(df.columns)})")
    return [None if _rs(v) == "" and not isinstance(v, str) else (v.isoformat() if hasattr(v, "isoformat") else v)
            for v in df[name].tolist()]


def _plotly_traces(df, traces):
    """plotly.js traces whose *src keys name input fields; a groupby transform becomes one trace per group value."""
    out = []
    for t in traces:
        t = dict(t)
        tr = [x for x in (t.pop("transforms", None) or []) if isinstance(x, dict)]
        for k in [k for k in t if k.endswith("src")]:
            src = t.pop(k)
            if isinstance(src, str) and src:
                t[k[:-3]] = _col(df, src)
        gb = next((x for x in tr if x.get("type") == "groupby" and x.get("enabled", True) and x.get("groupssrc")), None)
        if gb is None:
            out.append(t)
            continue
        keys = _col(df, gb["groupssrc"])
        order = list(dict.fromkeys(keys))
        for g in order:
            sub = dict(t)
            for k, v in t.items():
                if isinstance(v, list) and len(v) == len(keys):
                    sub[k] = [x for x, kk in zip(v, keys) if kk == g]
            sub["name"] = _rs(g)
            out.append(sub)
    return out


def _mpl_png(traces, layout):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    w, h = layout.get("width", 700), layout.get("height", 450)
    fig, ax = plt.subplots(figsize=(w / 100, h / 100), dpi=100)
    stack = {}
    for t in traces:
        x, y, name = t.get("x") or [], t.get("y") or [], t.get("name")
        typ = t.get("type", "scatter")
        if typ == "pie":
            ax.pie(t.get("values") or y, labels=t.get("labels") or x)
        elif typ == "bar":
            if t.get("orientation") == "h":
                ax.barh([_rs(v) for v in y], x, label=name)
            else:
                ax.bar([_rs(v) for v in x], y, label=name)
        elif t.get("stackgroup") or t.get("fill"):
            base = stack.get(t.get("stackgroup"), [0] * len(y)) if t.get("stackgroup") else [0] * len(y)
            top = [b + (v or 0) for b, v in zip(base, y)]
            ax.fill_between(range(len(x)), base, top, label=name, alpha=0.8)
            ax.set_xticks(range(len(x)), [_rs(v) for v in x], rotation=45, ha="right")
            if t.get("stackgroup"):
                stack[t["stackgroup"]] = top
        elif "lines" in (t.get("mode") or "lines"):
            ax.plot([_rs(v) for v in x], y, label=name, marker="o" if "markers" in (t.get("mode") or "") else None)
        else:
            ax.scatter(x, y, label=name)
    title = layout.get("title")
    title = title.get("text") if isinstance(title, dict) else title
    if title:
        ax.set_title(_re.sub(r"<[^>]+>", "", _rs(title)))
    for axis, fn in (("xaxis", ax.set_xlabel), ("yaxis", ax.set_ylabel)):
        tt = (layout.get(axis) or {}).get("title")
        tt = tt.get("text") if isinstance(tt, dict) else tt
        if tt:
            fn(_re.sub(r"<[^>]+>", "", _rs(tt)))
    if layout.get("showlegend", True) and any(t.get("name") for t in traces) and len(traces) > 1:
        ax.legend()
    fig.tight_layout()
    buf = _io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return f'<img src="data:image/png;base64,{_b64.b64encode(buf.getvalue()).decode("ascii")}" />'


def chart_html(traces, layout):
    """A chart snippet from plotly-style traces (with data) and layout: interactive plotly HTML when plotly is
    installed (plotly.js from its CDN), else a PNG <img> drawn with matplotlib. Styling is approximated."""
    eng = _chart_engine()
    if eng == "plotly":
        import plotly.graph_objects as go
        fig = go.Figure(data=traces, layout=layout, skip_invalid=True)
        return fig.to_html(full_html=False, include_plotlyjs="cdn")
    return _mpl_png(traces, layout)


def _batch_title(template, key, cols):
    """Batch title template: @[field](label) is replaced by the batch value of that field."""
    vals = dict(zip(cols, key))
    return _re.sub(r"@\[([^\]]+)\]\([^)]*\)", lambda m: _rs(vals.get(m.group(1), m.group(0))), template)


def plotly_chart(df, traces, layout, batch_by=(), title_template=None, out_field="Chart"):
    """Interactive Charting (plotly): one chart for all rows, or one per batch (the batch fields are kept)."""
    rows = []
    for key, g in _groups(df, batch_by):
        lay = dict(layout)
        if batch_by and title_template:
            lay["title"] = {**(lay.get("title") if isinstance(lay.get("title"), dict) else {}), "text": _batch_title(title_template, key, batch_by)}
        rows.append(list(key) + [chart_html(_plotly_traces(g, traces), lay)])
    return _snippet_frame(rows, batch_by, out_field)


_REPORT_CHART = {"Area": ("scatter", {"fill": "tozeroy", "mode": "lines"}), "StackedArea": ("scatter", {"stackgroup": "s", "mode": "lines"}),
                 "Line": ("scatter", {"mode": "lines"}), "Bar": ("bar", {}), "StackedBar": ("bar", {}),
                 "Column": ("bar", {}), "StackedColumn": ("bar", {}), "Scatter": ("scatter", {"mode": "markers"}), "Pie": ("pie", {})}


def report_chart(df, chart_type, label_field, series, group_by=(), title="", subtitle="", width=432, height=252,
                 colors=None, show_legend=True, out_field="Chart"):
    """Report Chart (the classic charting tool): one chart per group (or for all rows) with the label field on the
    x axis and one trace per series field. Colours, size and title come from the saved styles; fonts, gridlines,
    watermarks and axis overrides are not reproduced."""
    typ, extra = _REPORT_CHART[chart_type]
    rows = []
    for key, g in _groups(df, group_by):
        x = _col(g, label_field) if label_field else list(range(1, len(g) + 1))
        traces = []
        for i, s in enumerate(series):
            if typ == "pie":
                traces.append({"type": "pie", "labels": x, "values": _col(g, s), "name": s})
                continue
            t = {"type": typ, "x": x, "y": _col(g, s), "name": s, **extra}
            if colors and i < len(colors) and colors[i]:
                t["marker" if typ == "bar" else "line"] = {"color": colors[i]}
            traces.append(t)
        tt = title + (f"<br><sup>{subtitle}</sup>" if subtitle else "")
        lay = {"title": {"text": tt}, "width": width, "height": height, "showlegend": bool(show_legend)}
        if chart_type.startswith("Stacked") and typ == "bar":
            lay["barmode"] = "stack"
        rows.append(list(key) + [chart_html(traces, lay)])
    return _snippet_frame(rows, group_by, out_field)


# ====================================================================== Email

def send_email(df, to=None, to_field=None, cc=None, cc_field=None, bcc=None, bcc_field=None, sender=None, sender_field=None,
               subject="", subject_field=None, body="", body_field=None, attachment_fields=(), port=25, encryption="None",
               use_auth=False, dry_run_env="ALTERYX_EMAIL_ENABLED"):
    """Email: one message per row. Nothing is sent unless ALTERYX_EMAIL_ENABLED=1; the SMTP server comes from
    ALTERYX_SMTP_HOST (ALTERYX_SMTP_PORT overrides the saved port) and, with SMTP auth, ALTERYX_SMTP_USER /
    ALTERYX_SMTP_PASSWORD. Literal addresses are read from ALTERYX_EMAIL_TO / _CC / _BCC / _FROM (never copied from the
    workflow). A body that is a report snippet (HTML) is sent as HTML. Returns one row per message."""
    import smtplib
    from email.message import EmailMessage

    def pick(lit_env, field, r):
        if field:
            return _rs(r[field])
        return _os.environ.get(lit_env, "") if lit_env else ""

    msgs = []
    for _, r in df.iterrows():
        m = EmailMessage()
        m["To"] = pick(to, to_field, r)
        if cc or cc_field:
            m["Cc"] = pick(cc, cc_field, r)
        m["From"] = pick(sender, sender_field, r)
        m["Subject"] = _rs(r[subject_field]) if subject_field else subject
        text = _rs(r[body_field]) if body_field else body
        if text.lstrip().startswith("<"):
            m.set_content(_re.sub(r"<[^>]+>", " ", text))
            m.add_alternative(text, subtype="html")
        else:
            m.set_content(text)
        for f in attachment_fields:
            p = _rs(r[f])
            if p:
                with open(p, "rb") as fh:
                    m.add_attachment(fh.read(), maintype="application", subtype="octet-stream", filename=_os.path.basename(p))
        rcpt = [a for a in (m["To"] or "").replace(";", ",").split(",") + (m["Cc"] or "").replace(";", ",").split(",") if a.strip()]
        if bcc or bcc_field:
            rcpt += [a for a in pick(bcc, bcc_field, r).replace(";", ",").split(",") if a.strip()]
        msgs.append((m, rcpt))
    if _os.environ.get(dry_run_env) != "1":
        raise AlteryxCaveat(  # noqa: F821  (runtime.py)
            f"ALTERYX-CAVEAT: Email would send {len(msgs)} message(s); set {dry_run_env}=1 and ALTERYX_SMTP_HOST "
            "(and ALTERYX_EMAIL_TO/_FROM for literal addresses, ALTERYX_SMTP_USER/_PASSWORD for SMTP auth) to send them")
    host = _os.environ.get("ALTERYX_SMTP_HOST")
    if not host:
        raise RuntimeError("Email: set ALTERYX_SMTP_HOST")
    port = int(_os.environ.get("ALTERYX_SMTP_PORT", port))
    cls = smtplib.SMTP_SSL if encryption.upper() == "SSL" else smtplib.SMTP
    sent = []
    with cls(host, port) as s:
        if encryption.upper() in ("TLS", "STARTTLS"):
            s.starttls()
        if use_auth:
            s.login(_os.environ["ALTERYX_SMTP_USER"], _os.environ["ALTERYX_SMTP_PASSWORD"])
        for m, rcpt in msgs:
            s.send_message(m, to_addrs=rcpt)
            sent.append({"To": m["To"], "Subject": m["Subject"]})
    return pd.DataFrame(sent, columns=["To", "Subject"])


# ====================================================================== Field Info / Basic Data Profile

def field_info(df, types=None):
    """Field Info: one row per field with Name, Type, Size, Scale, Source, Description. Type/Size/Scale come from the
    field types Alteryx saved (types) when known, else Type is inferred from the pandas dtype and Size/Scale are Null;
    Source and Description are Null (pandas keeps no lineage)."""
    return field_meta(df, types)[["Name", "Type", "Size", "Scale", "Source", "Description"]]  # noqa: F821


_NUM_T = {"Byte", "Int16", "Int32", "Int64", "Float", "Double", "FixedDecimal"}


def basic_data_profile(df, types=None, limit_unique=10000, limit_unique_values=1000):
    """Basic Data Profile: long output FieldName / Name / Value (all text), one block of properties per field, using
    the property names Alteryx emits. Percentiles are exact (Alteryx estimates them and adds '... Margin Of Error'
    rows, which are not produced), and Histogram / OKs / spatial properties are not produced."""
    meta = field_meta(df, types)  # noqa: F821
    rows = []

    def add(f, n, v):
        rows.append({"FieldName": f, "Name": n, "Value": None if v is None else _rs(v)})

    for _, m in meta.iterrows():
        c = m["Name"]
        s = df[c]
        t = m["Type"]
        add(c, "Name", c)
        add(c, "Data Type", t)
        add(c, "Size", m["Size"])
        if m["Scale"] not in (None, ""):
            add(c, "Scale", m["Scale"])
        add(c, "Source", m["Source"])
        add(c, "Description", m["Description"])
        nn = s.dropna()
        add(c, "Nulls", int(s.isna().sum()))
        add(c, "Non-Nulls", int(len(nn)))
        nunique = int(nn.nunique())
        add(c, "Unique Values", nunique if nunique <= limit_unique else f">{limit_unique}")
        add(c, "Uniques", int((nn.value_counts() == 1).sum()))
        numeric = t in _NUM_T or (pd.api.types.is_numeric_dtype(s) and not pd.api.types.is_bool_dtype(s))
        if numeric and len(nn):
            x = pd.to_numeric(nn, errors="coerce").dropna()
            add(c, "Minimum", x.min())
            add(c, "Maximum", x.max())
            add(c, "Sum", x.sum())
            add(c, "Average", x.mean())
            add(c, "Standard Deviation", x.std())
            add(c, "Variance", x.var())
            for q, nm in ((0.25, "25th Percentile"), (0.5, "50th Percentile"), (0.75, "75th Percentile")):
                add(c, nm, x.quantile(q))
        elif len(nn):
            txt = nn.map(_rs)
            add(c, "Minimum", min(txt))
            add(c, "Maximum", max(txt))
            if t in ("String", "WString", "V_String", "V_WString") or s.dtype == object:
                lens = txt.str.len()
                add(c, "Blanks", int((txt.str.strip() == "").sum()))
                add(c, "Shortest Value", txt.loc[lens.idxmin()])
                add(c, "Longest Value", txt.loc[lens.idxmax()])
                add(c, "Average Length", lens.mean())
                add(c, "Longest Length", int(lens.max()))
                nb = lens[txt.str.strip() != ""]
                add(c, "Shortest (Non Blank) Length", int(nb.min()) if len(nb) else None)
                lead = txt.str.match(r"^\s") & ~txt.str.contains(r"\s$")
                trail = txt.str.contains(r"\s$") & ~txt.str.match(r"^\s")
                both = txt.str.match(r"^\s") & txt.str.contains(r"\s$") & (txt.str.strip() != "")
                add(c, "Values with Leading Whitespace", int(lead.sum()))
                add(c, "Values with Trailing Whitespace", int(trail.sum()))
                add(c, "Values with Both Whitespace", int(both.sum()))
    return pd.DataFrame(rows, columns=["FieldName", "Name", "Value"])
