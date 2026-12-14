"""In-Database tools (LockIn*) -> one SQL query per Data Stream Out, read with the registry's dataframe_from_sql.

An In-DB chain never leaves the database in Alteryx. The converter keeps it there:
- each LockIn tool contributes a sub-select to the query of whatever reads it;
- a Data Stream Out (LockInStreamOut) becomes a `dataframe_from_sql` asset running the composed query;
- the intermediate tools have no asset of their own (status "inlined", with the SQL each contributed in the report).

The SQL uses ANSI double-quoted identifiers. Formula In-DB and custom Filter In-DB expressions are already written in
the database's own SQL, so they are copied as written.

The old project (eric-thomas-dagster/alteryx-to-dagster, indb_collapse.py) matched the AlteryxConnectorsGui.InDb* plugin
names. The In-DB workflows in the test corpus use LockInGui.LockIn*, which is what this module reads.
"""
from __future__ import annotations

import re

from . import plan as P
from .model import Tool, slug
from .plan import YamlDoc
from .tools import Stub, _common


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _lit(v: str) -> str:
    return v if re.fullmatch(r"-?\d+(\.\d+)?", v or "") else "'" + (v or "").replace("'", "''") + "'"


def _up(ctx, tool: Tool, anchor: str | None = None) -> tuple[str, str]:
    for c in ctx.wf.inputs_of(tool.tool_id):
        if anchor is None or c.dest_anchor == anchor:
            key = (c.origin, c.origin_anchor)
            if key not in ctx.indb:
                raise Stub(f"In-DB input from tool {c.origin} ({c.origin_anchor}) was not compiled to SQL")
            return ctx.indb[key]
    raise Stub(f"no In-DB input connected{(' on ' + anchor) if anchor else ''}")


_AGG = {"sum": "SUM({})", "avg": "AVG({})", "count": "COUNT(*)", "countnonnull": "COUNT({})", "min": "MIN({})", "max": "MAX({})",
        "countdistinct": "COUNT(DISTINCT {})", "first": None, "last": None}


def convert(ctx, tool: Tool, p) -> None:
    if not hasattr(ctx, "indb"):
        ctx.indb = {}
    s = tool.short
    p.notes.append("In-Database tool: compiled to SQL that runs in the source database (ANSI quoting; check it against the target dialect)")
    if s == "LockInInput":
        conn = tool.text("Connection")
        q = (tool.text("Query") or "").strip()
        if not q:
            t = tool.text("Table")
            if not t:
                raise Stub("Connect In-DB with no query or table")
            q = f"SELECT * FROM {t}"
        ctx.indb[(tool.tool_id, "Output")] = (q, conn)
        _inlined(p, q)
        p.connections.append(f"In-DB connection {conn!r}")
        return
    if s == "LockInFilter":
        sql, conn = _up(ctx, tool)
        if (tool.text("Mode") or "Simple") == "Simple":
            f, op, v = tool.text("Simple/Field"), tool.text("Simple/Operator"), tool.text("Simple/Operands/Operand")
            ops = {"=": "=", "!=": "<>", "<>": "<>", ">": ">", ">=": ">=", "<": "<", "<=": "<="}
            if op in ops:
                cond = f"{_q(f)} {ops[op]} {_lit(v)}"
            elif op in ("IsNull", "IsNotNull"):
                cond = f"{_q(f)} IS {'NOT ' if op == 'IsNotNull' else ''}NULL"
            elif op.lower() == "like":
                cond = f"{_q(f)} LIKE {_lit(v)}"
            else:
                raise Stub(f"Filter In-DB operator {op!r} is not converted")
        else:
            cond = tool.text("Expression") or tool.text("Custom/Expression")
            if not cond:
                raise Stub("custom Filter In-DB with no expression")
        ctx.indb[(tool.tool_id, "True")] = (f"SELECT * FROM ({sql}) t WHERE {cond}", conn)
        ctx.indb[(tool.tool_id, "False")] = (f"SELECT * FROM ({sql}) t WHERE NOT ({cond})", conn)
        p.notes.append("False output: NOT (condition); rows where the condition is NULL are in neither output (SQL three-valued logic)")
        _inlined(p, cond)
        return
    if s == "LockInFormula":
        sql, conn = _up(ctx, tool)
        known = [f.name for f in _up_fields(ctx, tool)]
        exprs = [(f.get("field"), f.get("expression")) for f in tool.config.findall("FormulaFields/FormulaField")]
        replaced = [n for n, _ in exprs if n in known]
        if replaced:
            keep = ", ".join(_q(c) if c not in replaced else f"{dict(exprs)[c]} AS {_q(c)}" for c in known)
            new = ", ".join(f"{e} AS {_q(n)}" for n, e in exprs if n not in known)
            q = f"SELECT {keep}{', ' + new if new else ''} FROM ({sql}) t"
        else:
            q = f"SELECT t.*, {', '.join(f'{e} AS {_q(n)}' for n, e in exprs)} FROM ({sql}) t"
        ctx.indb[(tool.tool_id, "Output")] = (q, conn)
        _inlined(p, q)
        return
    if s == "LockInSelect":
        sql, conn = _up(ctx, tool)
        fields = [f for f in tool.config.findall(".//SelectField")]
        unknown = next((f for f in fields if f.get("field") == "*Unknown"), None)
        known = [f.name for f in _up_fields(ctx, tool)]
        listed = {f.get("field") for f in fields}
        cols = []
        for f in fields:
            n = f.get("field")
            if n == "*Unknown":
                if f.get("selected", "True").lower() == "true":
                    if not known:
                        raise Stub("Select In-DB keeps unknown fields, and the upstream field list was not saved")
                    cols += [_q(c) for c in known if c not in listed]
                continue
            if f.get("selected", "True").lower() == "true":
                cols.append(_q(n) + (f" AS {_q(f.get('rename'))}" if f.get("rename") and f.get("rename") != n else ""))
        if unknown is None and known:
            cols += [_q(c) for c in known if c not in listed]
        ctx.indb[(tool.tool_id, "Output")] = (f"SELECT {', '.join(cols)} FROM ({sql}) t", conn)
        _inlined(p, ", ".join(cols))
        return
    if s == "LockInJoin":
        lsql, lconn = _up(ctx, tool, "Left")
        rsql, rconn = _up(ctx, tool, "Right")
        if lconn != rconn:
            raise Stub(f"Join In-DB across two connections ({lconn!r}, {rconn!r})")
        mode = (tool.text("JoinMode") or "INNER").upper()
        lk = [f.get("field") for f in tool.config.findall(".//JoinInfo[@connection='Left']/Field")]
        rk = [f.get("field") for f in tool.config.findall(".//JoinInfo[@connection='Right']/Field")]
        on = " AND ".join(f"l.{_q(a)} = r.{_q(b)}" for a, b in zip(lk, rk))
        kw = {"INNER": "INNER JOIN", "LEFT": "LEFT OUTER JOIN", "RIGHT": "RIGHT OUTER JOIN", "FULL": "FULL OUTER JOIN", "LEFTOUTER": "LEFT OUTER JOIN",
              "RIGHTOUTER": "RIGHT OUTER JOIN", "FULLOUTER": "FULL OUTER JOIN"}.get(mode.replace(" ", ""), None)
        if kw is None or not on:
            raise Stub(f"Join In-DB mode {mode!r} or join fields not converted")
        ctx.indb[(tool.tool_id, "Output")] = (f"SELECT l.*, r.* FROM ({lsql}) l {kw} ({rsql}) r ON {on}", lconn)
        p.todos.append("SELECT l.*, r.*: fields with the same name on both sides clash; Alteryx's In-DB join renames them (naming not documented). List the columns")
        _inlined(p, on)
        return
    if s == "LockInSummarize":
        sql, conn = _up(ctx, tool)
        groups, sel = [], []
        for f in tool.config.findall("SummarizeFields/SummarizeField"):
            fld, act, ren = f.get("field"), (f.get("action") or "").lower(), f.get("rename") or f.get("field")
            if act == "groupby":
                groups.append(_q(fld))
                sel.append(f"{_q(fld)} AS {_q(ren)}")
                continue
            tmpl = _AGG.get(act)
            if not tmpl:
                raise Stub(f"Summarize In-DB action {f.get('action')!r} is not converted")
            sel.append(f"{tmpl.format(_q(fld))} AS {_q(ren)}")
        q = f"SELECT {', '.join(sel)} FROM ({sql}) t" + (f" GROUP BY {', '.join(groups)}" if groups else "")
        ctx.indb[(tool.tool_id, "Output")] = (q, conn)
        _inlined(p, q)
        return
    if s == "LockInUnion":
        parts = []
        conns = set()
        for c in ctx.wf.inputs_of(tool.tool_id):
            sql, conn = ctx.indb.get((c.origin, c.origin_anchor), (None, None))
            if sql is None:
                raise Stub(f"Union In-DB input from tool {c.origin} was not compiled")
            parts.append(f"SELECT * FROM ({sql}) u{len(parts)}")
            conns.add(conn)
        if len(conns) != 1:
            raise Stub("Union In-DB across connections")
        ctx.indb[(tool.tool_id, "Output")] = (" UNION ALL ".join(parts), conns.pop())
        p.todos.append("UNION ALL matches columns by position; Alteryx's Union In-DB matches by name (check the column order)")
        _inlined(p, "UNION ALL")
        return
    if s in ("LockInStreamOut", "LockInBrowse"):
        sql, conn = _up(ctx, tool)
        if s == "LockInBrowse":
            p.notes.append("Browse In-DB: the chain's result is materialized as an asset so the logic is kept (Alteryx only shows it)")
        if tool.flag("Sort"):
            p.todos.append("'Sort records before streaming out' is set: add the ORDER BY of the Data Stream Out's sort fields")
        name = ctx.asset_name(tool, "Output")
        p.outputs["Output"] = name
        env = "ALTERYX_CONN_" + slug(conn or "indb", 30).upper()
        p.env.append(env)
        p.todos.append(f"set {env} to a SQLAlchemy URL for the In-DB connection {conn!r} (credentials are not copied)")
        p.registry = ["dataframe_from_sql"]
        p.docs.append(YamlDoc("DataframeFromSqlComponent", {**_common(ctx, tool, name, p), "query": sql, "database_url_env_var": env}))
        p.status = P.COMPONENT_TODO
        ctx.deps.add("sqlalchemy")
        p.notes.append("Data Stream Out -> dataframe_from_sql running the In-DB chain's SQL")
        return
    raise Stub(f"In-DB tool {s} is not converted (Data Stream In, Write Data In-DB, and the rest need the target database)")


def _up_fields(ctx, tool):
    from .tools import upstream_fields
    return upstream_fields(ctx, tool)


def _inlined(p, sql: str) -> None:
    p.status = P.INLINED
    p.notes.append("compiled into the SQL of the downstream Data Stream Out: " + " ".join(sql.split())[:300])
