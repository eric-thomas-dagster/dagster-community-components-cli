"""BTEQ and TPT scripts read as text: what in them is plain SQL the registry SQL resource can run, and exactly which constructs keep the script attached instead.

Own implementation (the idea that a Teradata gap should carry the script comes from Databricks flowx, Apache-2.0, read as reference only; no flowx code was copied).

BTEQ (the Teradata batch query tool) mixes SQL with dot-commands. `parse_bteq` splits a script into dot-commands and SQL statements (a statement ends at `;`, quotes and comments respected) and
classifies each dot-command:

  carried      `.LOGON` / `.LOGOFF` (the connection is the Airflow connection id, by name only: a password written in `.LOGON host/user,password` is never copied), `.QUIT` / `.EXIT` (end of script),
               `.IF ERRORCODE <> 0 THEN .QUIT [n]` straight after a statement (the SQL resource raises on an error, which fails the step the same way), `.REMARK`, comments
  ignored      output formatting `.SET` options (WIDTH, TITLEDASHES, SEPARATOR, FOLDLINE, FORMAT, NULL, PAGEBREAK, RTITLE, HEADING, ...): they only shape the printed report, which the step does not capture
  blocking     `.GOTO` / `.LABEL`, `.IF` with any other condition (ERRORCODE = n, ACTIVITYCOUNT, ERRORLEVEL), `.EXPORT`, `.IMPORT`, `.OS`, `.RUN`, `.REPEAT`, `.PACK`, an unknown `.SET`, a `USING` clause
               or `?` parameter (needs `.IMPORT`), Jinja or shell variables in the text, any other dot-command

A script converts only when nothing is blocking. Otherwise `bteq_plan` names every blocking construct (line and text) and the caller keeps the script attached to the stub.

BTEQ differs from the SQL resource in one way that is always reported: without an error check BTEQ continues with the next statement after a failed one and only returns the highest severity at the end,
while the resource stops at the first failure.

`parse_tpt` classifies a Teradata Parallel Transporter script (DEFINE JOB, operators, APPLY): TPT is a bulk loader/exporter and there is no registry resource for it, so it is never converted; the constructs are named so
the work is visible. `redact` removes a password written in `.LOGON` / `USING ... PASSWORD` from script text that is carried into a report.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_FORMAT_SETS = {"WIDTH", "TITLEDASHES", "SEPARATOR", "FOLDLINE", "FORMAT", "NULL", "PAGEBREAK", "RTITLE", "HEADING", "FOOTING", "SIDETITLES", "SKIPDOUBLE", "SKIPLINE", "UNDERLINE", "RECORDMODE",
                "ECHOREQ", "MAXERROR", "RETLIMIT", "LINESPERPAGE", "PAGELENGTH", "TIMEMSG", "RETCANCEL"}
_IGNORED_BUT_BEHAVIOURAL = {"MAXERROR", "RETLIMIT", "RETCANCEL", "RECORDMODE"}          # kept out of "formatting only": they change what runs or what returns
PASSWORD = re.compile(r"(\.LOGON\s+[^\s/,;]+/[^\s,;]+\s*,\s*)([^\s;]+)", re.I)
_USING_PW = re.compile(r"(\bPASSWORD\s*=?\s*)('(?:[^']|'')*'|\"[^\"]*\"|[^\s;,)]+)", re.I)


@dataclass
class Bteq:
    statements: list[str] = field(default_factory=list)                # the SQL, in order, without the terminating `;`
    blocking: list[tuple[int, str, str]] = field(default_factory=list)  # (line, construct, text)
    ignored: list[str] = field(default_factory=list)                   # dot-commands carried as no-ops (formatting)
    logon: dict[str, Any] = field(default_factory=dict)                # {"host": ..., "user": ..., "password_present": bool}; the password itself is never kept
    error_checks: int = 0                                              # `.IF ERRORCODE <> 0 THEN .QUIT` seen after a statement
    unchecked: int = 0                                                 # statements with no error check after them
    quit_codes: list[int] = field(default_factory=list)


def redact(text: str) -> str:
    """The script with any `.LOGON host/user,password` and `PASSWORD '...'` value replaced by `<redacted>`."""
    return _USING_PW.sub(r"\1<redacted>", PASSWORD.sub(r"\1<redacted>", text))


def _split(text: str) -> list[tuple[int, str]]:
    """(line number, chunk): a dot-command is one line; SQL runs to the next `;` outside quotes and comments."""
    out: list[tuple[int, str]] = []
    lines = text.splitlines()
    i, n = 0, len(lines)
    cur: list[str] = []
    start = 0
    in_block = False
    in_str = False
    while i < n:
        raw = lines[i]
        s = raw.strip()
        if not cur and not in_block and not in_str:
            if not s or s.startswith("--"):
                i += 1
                continue
            if s.startswith("."):
                out.append((i + 1, s))
                i += 1
                continue
            start = i + 1
        j, buf = 0, []
        while j < len(raw):
            c = raw[j]
            if in_block:
                if raw.startswith("*/", j):
                    in_block = False
                    buf.append("*/")
                    j += 2
                    continue
                buf.append(c)
            elif in_str:
                buf.append(c)
                if c == "'":
                    if raw.startswith("''", j):
                        buf.append("'")
                        j += 1
                    else:
                        in_str = False
            elif raw.startswith("/*", j):
                in_block = True
                buf.append("/*")
                j += 2
                continue
            elif raw.startswith("--", j):
                break
            elif c == "'":
                in_str = True
                buf.append(c)
            elif c == ";":
                cur.append("".join(buf))
                stmt = "\n".join(cur).strip()
                if re.sub(r"/\*.*?\*/", "", stmt, flags=re.S).strip():
                    out.append((start, stmt))
                cur, buf = [], []
                start = i + 1
            else:
                buf.append(c)
            j += 1
        if buf or cur:
            cur.append("".join(buf))
        i += 1
    tail = "\n".join(cur).strip()
    if re.sub(r"/\*.*?\*/", "", tail, flags=re.S).strip():
        out.append((start, tail))
    return out


def parse_bteq(text: str) -> Bteq:
    b = Bteq()
    prev_sql = False
    checked = True
    for line, chunk in _split(text):
        if not chunk.startswith("."):
            if prev_sql and not checked:
                b.unchecked += 1
            if re.search(r"\{\{|\{%|\$\{?\w", chunk):
                b.blocking.append((line, "Jinja or shell variable in the SQL", chunk[:80]))
            if re.match(r"\s*USING\b", chunk, re.I):
                b.blocking.append((line, "USING clause (values come from .IMPORT)", chunk[:80]))
            elif re.search(r"(?<![\w'])\?(?![\w'])", re.sub(r"'(?:[^']|'')*'", "''", chunk)):
                b.blocking.append((line, "`?` parameter marker (values come from .IMPORT)", chunk[:80]))
            b.statements.append(chunk)
            prev_sql, checked = True, False
            continue
        cmd = chunk.rstrip(";").strip()
        up = cmd.upper()
        m = re.match(r"\.LOGON\s+(?P<host>[^/\s,;]+)(?:/(?P<user>[^\s,;]+))?(?:\s*,\s*(?P<pw>\S+))?", cmd, re.I)
        if m and up.startswith(".LOGON"):
            b.logon = {"host": m.group("host"), "user": m.group("user"), "password_present": bool(m.group("pw"))}
            continue
        if up.startswith(".LOGOFF"):
            continue
        q = re.match(r"\.(?:QUIT|EXIT)\b\s*(\d+)?", cmd, re.I)
        if q:
            if q.group(1):
                b.quit_codes.append(int(q.group(1)))
            continue
        if up.startswith(".REMARK"):
            continue
        ifm = re.match(r"\.IF\s+ERRORCODE\s*(<>|!=|\^=|>)\s*0\s+THEN\s+\.(?:QUIT|EXIT)\b\s*(\d+)?\s*$", cmd, re.I)
        if ifm:
            if prev_sql:
                b.error_checks += 1
                checked = True
            else:
                b.blocking.append((line, ".IF ERRORCODE check with no statement before it", cmd[:80]))
            if ifm.group(2):
                b.quit_codes.append(int(ifm.group(2)))
            continue
        sm = re.match(r"\.SET\s+(\w+)", cmd, re.I)
        if sm and sm.group(1).upper() in _FORMAT_SETS and sm.group(1).upper() not in _IGNORED_BUT_BEHAVIOURAL:
            b.ignored.append(cmd[:60])
            continue
        word = (re.match(r"\.(\w+)", cmd) or [None, "?"])[1].upper()
        what = {"GOTO": "`.GOTO` / `.LABEL` control flow", "LABEL": "`.GOTO` / `.LABEL` control flow", "IF": "`.IF` with a condition other than `ERRORCODE <> 0 THEN .QUIT`",
                "EXPORT": "`.EXPORT` (writes a file)", "IMPORT": "`.IMPORT` (reads a file)", "OS": "`.OS` (a shell command)", "RUN": "`.RUN FILE`", "REPEAT": "`.REPEAT`", "PACK": "`.PACK`",
                "SET": f"`.SET {sm.group(1).upper() if sm else '?'}` (changes what runs or what returns)"}.get(word, f"`.{word}`")
        b.blocking.append((line, what, cmd[:80]))
    if prev_sql and not checked:
        b.unchecked += 1
    return b


def bteq_plan(text: str) -> tuple[Bteq | None, str | None]:
    """(parsed script, None) when it is plain SQL the SQL resource can run, else (None, why) naming each blocking construct with its line."""
    b = parse_bteq(text)
    if b.blocking:
        seen: list[str] = []
        for line, what, snippet in b.blocking:
            seen.append(f"line {line}: {what} (`{snippet}`)")
        return None, "BTEQ constructs with no conversion: " + "; ".join(seen[:8]) + (f"; and {len(seen) - 8} more" if len(seen) > 8 else "")
    if not b.statements:
        return None, "the BTEQ script has no SQL statement"
    return b, None


# ---- TPT --------------------------------------------------------------------------------------------------------------------------------
_TPT_OPS = {"LOAD": "Load operator (FastLoad-style bulk load)", "UPDATE": "Update operator (MultiLoad-style)", "STREAM": "Stream operator (TPump-style)", "EXPORT": "Export operator (bulk export)",
            "DATACONNECTOR PRODUCER": "DataConnector producer (reads files)", "DATACONNECTOR CONSUMER": "DataConnector consumer (writes files)", "DDL": "DDL operator", "SQL SELECTOR": "SQL Selector (reads rows)",
            "ODBC": "ODBC operator", "SQL INSERTER": "SQL Inserter"}


def parse_tpt(text: str) -> dict[str, Any]:
    """The constructs of a TPT script: job, operators by type, APPLY / SELECT blocks. Always `convertible: False` (no registry resource), with the reason."""
    up = re.sub(r"/\*.*?\*/|--[^\n]*", " ", text, flags=re.S)
    ops = []
    for m in re.finditer(r"DEFINE\s+OPERATOR\s+(\w+)(?:.|\n)*?TYPE\s+([A-Z ]+?)\s*(?:\n|ATTRIBUTES|\()", up, re.I):
        t = re.sub(r"\s+", " ", m.group(2).upper()).strip()
        ops.append({"name": m.group(1), "type": t, "means": _TPT_OPS.get(t, t)})
    jobs = re.findall(r"DEFINE\s+JOB\s+(\w+)", up, re.I)
    applies = len(re.findall(r"\bAPPLY\b", up, re.I))
    out = {"job": jobs[0] if jobs else None, "operators": ops, "apply_blocks": applies, "convertible": False,
           "blocked_by": "a TPT job is a bulk load/export between files or systems and Teradata; the registry has no TPT resource, so the script stays attached"
                         + (f" (operators: {', '.join(o['means'] for o in ops)})" if ops else "")}
    return out
