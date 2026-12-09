"""Jinja values that reach a SQL identifier or an unquoted shell word.

The converted step renders the template at run time (as Airflow did), so the text is the same; what changes is who controls the value. A `{{ params.table }}` or `{{ dag_run.conf['x'] }}` in a
table name cannot be a bound parameter, and in an unquoted shell word it is split on spaces and can carry shell syntax. Airflow behaved the same, but the converted job is often triggered by different
people and from a UI that did not exist, so the caveat names the expression and the position. Date and run-identity macros (`ds`, `ts_nodash`, `dag.dag_id`, ...) are not reported.

The classification (refusing to substitute inline Jinja in identifier, quoted and unquoted-word positions) follows the lexical rules of Databricks flowx's `templating.py` (Apache-2.0; read as reference
only, not copied; flowx rewrites the template into bound parameters, which this converter does not do, so only the detection is taken).
"""
from __future__ import annotations

import re

JINJA_EXPR = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
# sources whose value a person or an upstream task chooses per run (Variables and Connections are set by an administrator and are not reported)
UNTRUSTED = re.compile(r"\b(?:params|dag_run\.conf|conf\b|ti\.xcom_pull|task_instance\.xcom_pull|xcom_pull)")
SQL_KEYWORD_BEFORE = re.compile(r"(?:\bfrom|\bjoin|\binto|\btable|\bupdate|\bview|\bschema|\bdatabase|\btruncate|\banalyze|\bdrop\s+table|\bdescribe)\s*$", re.I)
IDENT_CHAR = re.compile(r"[A-Za-z0-9_$.\"`\]\[]")


def _short(expr: str) -> str:
    e = " ".join(expr.split())
    return "{{ " + (e[:40] + "..." if len(e) > 40 else e) + " }}"


def sql_identifier_expressions(sql: str) -> list[str]:
    """Untrusted-source expressions of a SQL template that sit where an identifier goes: after FROM / JOIN / INTO / TABLE ..., inside double quotes or backticks, or glued to identifier characters or a dot."""
    out: list[str] = []
    for m in JINJA_EXPR.finditer(sql):
        if not UNTRUSTED.search(m.group(1)):
            continue
        before, after = sql[: m.start()], sql[m.end():]
        in_ident_quote = before.count('"') % 2 == 1 or before.count("`") % 2 == 1
        glued = bool(before and IDENT_CHAR.match(before[-1])) or bool(after and IDENT_CHAR.match(after[0]))
        if in_ident_quote or glued or SQL_KEYWORD_BEFORE.search(before):
            out.append(_short(m.group(1)))
    return list(dict.fromkeys(out))


def shell_unquoted_expressions(cmd: str) -> list[str]:
    """Untrusted-source expressions of a shell template outside any quotes (single or double), where the rendered value is word-split and may carry shell syntax."""
    out: list[str] = []
    for m in JINJA_EXPR.finditer(cmd):
        if not UNTRUSTED.search(m.group(1)):
            continue
        sq = dq = False
        i, before = 0, cmd[: m.start()]
        while i < len(before):
            c = before[i]
            if c == "\\" and not sq:
                i += 2
                continue
            if c == "'" and not dq:
                sq = not sq
            elif c == '"' and not sq:
                dq = not dq
            i += 1
        if not sq and not dq:
            out.append(_short(m.group(1)))
    return list(dict.fromkeys(out))


def sql_caveat(sql: object) -> str | None:
    if not isinstance(sql, str) or "{{" not in sql:
        return None
    ex = sql_identifier_expressions(sql)
    if not ex:
        return None
    return (f"the SQL renders {', '.join(ex)} into an identifier position (table, schema or quoted name): a bound parameter cannot go there, so whoever sets that value controls the statement. "
            "Restrict it (an allow-list, or fixed in the converted code) before the job is triggered by anyone else")


def shell_caveat(cmd: object) -> str | None:
    if not isinstance(cmd, str) or "{{" not in cmd:
        return None
    ex = shell_unquoted_expressions(cmd)
    if not ex:
        return None
    return (f"the command renders {', '.join(ex)} outside quotes: the value is split on whitespace and can carry shell syntax (`;`, `$(...)`). Quote it in the command (`\"{{{{ ... }}}}\"`), or validate where the value is set")
