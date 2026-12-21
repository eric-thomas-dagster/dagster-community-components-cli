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
_LOGON_LINE = re.compile(r"^([ \t]*\.LOGON\b)(.*)$", re.I | re.M)
_USING_PW = re.compile(r"(\b\w*(?:PASSWORD|PASSWD)\w*\s*=?\s*|\bIDENTIFIED\s+BY\s+)('(?:[^']|'')*'|\"[^\"]*\"|[^\s;,)]+)", re.I)


@dataclass
class Bteq:
    statements: list[str] = field(default_factory=list)                # the SQL, in order, without the terminating `;`
    blocking: list[tuple[int, str, str]] = field(default_factory=list)  # (line, construct, text)
    ignored: list[str] = field(default_factory=list)                   # dot-commands carried as no-ops (formatting)
    logon: dict[str, Any] = field(default_factory=dict)                # {"host": ..., "user": ..., "password_present": bool}; the password itself is never kept
    error_checks: int = 0                                              # `.IF ERRORCODE <> 0 THEN .QUIT` seen after a statement
    unchecked: int = 0                                                 # statements with no error check after them
    quit_codes: list[int] = field(default_factory=list)


def _redact_logon(m: re.Match[str]) -> str:
    """`.LOGON target/user,password`: everything after the first comma that is outside quotes is the password, to the end of the line (a quoted or spaced password, one with `;` or `,` in it, a quoted user)."""
    rest = m.group(2)
    quote = ""
    for i, ch in enumerate(rest):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == ",":
            return f"{m.group(1)}{rest[:i + 1]}<redacted>"
    return m.group(0)                                                   # no comma: no password written (BTEQ prompts for it)


def redact(text: str) -> str:
    """The script with the password of any `.LOGON host/user,password` (to the end of the line) and any `PASSWORD '...'` / `USERPASSWORD = ...` / `IDENTIFIED BY ...` value replaced by `<redacted>`."""
    return _USING_PW.sub(r"\1<redacted>", _LOGON_LINE.sub(_redact_logon, text))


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


# ---- BTEQ control flow on teradata_resource (dagster-community-components 0.10.227) ------------------------------------------------------
# `teradata_resource.execute(sql)` returns (error_code, activity_count), BTEQ's ERRORCODE and ACTIVITYCOUNT, so a script whose only blocking constructs are `.IF ERRORCODE|ACTIVITYCOUNT
# <op> n THEN .GOTO label | .QUIT [n]`, `.GOTO`, `.LABEL` and `.SET ERRORLEVEL (codes) SEVERITY 0` becomes a small program the step runs statement by statement. `.IMPORT` / `.EXPORT`,
# `.OS`, `.RUN`, `.REPEAT`, USING / `?` and Jinja still keep the script attached. The program runs on one `teradata_resource.session()` (0.10.228), as BTEQ runs
# a script in one session, so volatile tables, BT / ET transactions, SET SESSION, DATABASE and a session query band carry over (`session` in the result says the script needs it).
# 0.10.234: an import block (`.IMPORT VARTEXT ... FILE=` [`.QUIET`] [`.REPEAT`] `USING (...) <request>;` [`.IMPORT RESET`]) is read by the registry's own
# `parse_bteq_import` and runs on the same session's `import_bteq`; a block it refuses (DATA / INDICDATA / REPORT, a field that is not VARCHAR, other dot-commands) keeps the script
# attached with the registry's reason. `.EXPORT` has no mapping and TPT stays attached.
_IMPORT = re.compile(r"\.IMPORT\b", re.I)
_IMPORT_RESET = re.compile(r"\.IMPORT\s+RESET\s*;?\s*$", re.I)
_IMPORT_PART = re.compile(r"\.(QUIET|REPEAT)\b", re.I)


def parse_import(block: str) -> dict[str, Any]:
    """The registry's `parse_bteq_import` (dagster-community-components 0.10.234): the import_vartext arguments of one import block, or ValueError naming what does not map."""
    try:
        from dagster_community_components.resources.teradata_resource import parse_bteq_import
    except ImportError as exc:
        raise ValueError("dagster-community-components>=0.10.234 (its parse_bteq_import reads the block) is not installed where the converter runs") from exc
    return parse_bteq_import(block)
_COND = re.compile(r"\.IF\s+(ERRORCODE|ACTIVITYCOUNT)\s*(<>|!=|\^=|>=|<=|=|>|<)\s*(\d+)\s+THEN\s+\.(GOTO|QUIT|EXIT)\b\s*(\w+)?\s*$", re.I)
_SESSION = re.compile(r"\bVOLATILE\b|^\s*(BT|ET|BEGIN\s+TRANSACTION|END\s+TRANSACTION|COMMIT|ROLLBACK|ABORT)\b|^\s*SET\s+(SESSION|QUERY_BAND)\b|^\s*DATABASE\s+\w+", re.I | re.M)


def bteq_program(text: str) -> tuple[dict[str, Any] | None, str | None]:
    """({"ops": [...], "severity0": [codes], "statements": n}, None) for a script with BTEQ control flow the step can run on teradata_resource, else (None, why). Ops:
    ["sql", text], ["if", "ERRORCODE"|"ACTIVITYCOUNT", op, n, "goto"|"quit", label|code], ["goto", label], ["label", name], ["quit", code|None]."""
    ops: list[list[Any]] = []
    sev0: list[int] = []
    bad: list[str] = []
    chunks = _split(text)
    k = 0
    while k < len(chunks):
        line, chunk = chunks[k]
        k += 1
        if chunk.startswith(".") and _IMPORT.match(chunk) and not _IMPORT_RESET.match(chunk):
            block = [chunk]
            while k < len(chunks) and chunks[k][1].startswith(".") and _IMPORT_PART.match(chunks[k][1]):
                block.append(chunks[k][1])
                k += 1
            if k < len(chunks) and not chunks[k][1].startswith("."):
                block.append(chunks[k][1] + ";")
                k += 1
            if k < len(chunks) and _IMPORT_RESET.match(chunks[k][1]):
                block.append(chunks[k][1])
                k += 1
            btext = "\n".join(block)
            if re.search(r"\{\{|\{%|\$\{?\w", btext):
                bad.append(f"line {line}: Jinja or shell variable in the `.IMPORT` block")
                continue
            try:
                parse_import(btext)
            except ValueError as exc:
                bad.append(f"line {line}: `.IMPORT` not mapped by teradata_resource's parse_bteq_import ({exc})")
            else:
                ops.append(["import", btext])
            continue
        if chunk.startswith(".") and _IMPORT_RESET.match(chunk):
            continue
        if not chunk.startswith("."):
            if re.search(r"\{\{|\{%|\$\{?\w", chunk):
                bad.append(f"line {line}: Jinja or shell variable in the SQL")
            if re.match(r"\s*USING\b", chunk, re.I) or re.search(r"(?<![\w'])\?(?![\w'])", re.sub(r"'(?:[^']|'')*'", "''", chunk)):
                bad.append(f"line {line}: USING / `?` (values come from .IMPORT)")
            ops.append(["sql", chunk])
            continue
        cmd = chunk.rstrip(";").strip()
        up = cmd.upper()
        if up.startswith((".LOGON", ".LOGOFF", ".REMARK")):
            continue
        q = re.match(r"\.(?:QUIT|EXIT)\b\s*(\d+)?\s*$", cmd, re.I)
        if q:
            ops.append(["quit", int(q.group(1)) if q.group(1) else None])
            continue
        m = _COND.match(cmd)
        if m:
            kind, op, n, act, arg = m.group(1).upper(), m.group(2), int(m.group(3)), m.group(4).upper(), m.group(5)
            op = {"!=": "<>", "^=": "<>"}.get(op, op)
            if act == "GOTO":
                if not arg:
                    bad.append(f"line {line}: `.GOTO` with no label")
                ops.append(["if", kind, op, n, "goto", (arg or "").upper()])
            else:
                if arg and not arg.isdigit():
                    bad.append(f"line {line}: `.QUIT {arg}` (not a number)")
                ops.append(["if", kind, op, n, "quit", int(arg) if arg and arg.isdigit() else None])
            continue
        g = re.match(r"\.(GOTO|LABEL)\s+(\w+)\s*$", cmd, re.I)
        if g:
            ops.append(["goto" if g.group(1).upper() == "GOTO" else "label", g.group(2).upper()])
            continue
        e = re.match(r"\.SET\s+ERRORLEVEL\s+\(?\s*([\d\s,]+?)\s*\)?\s+SEVERITY\s+0\s*$", cmd, re.I)
        if e:
            sev0 += [int(x) for x in re.split(r"[\s,]+", e.group(1).strip()) if x]
            continue
        sm = re.match(r"\.SET\s+(\w+)", cmd, re.I)
        if sm and sm.group(1).upper() in _FORMAT_SETS and sm.group(1).upper() not in _IGNORED_BUT_BEHAVIOURAL:
            continue
        bad.append(f"line {line}: `{cmd[:40]}`")
    labels = {o[1] for o in ops if o[0] == "label"}
    targets = {o[5] for o in ops if o[0] == "if" and o[4] == "goto"} | {o[1] for o in ops if o[0] == "goto"}
    if targets - labels:
        bad.append(f"`.GOTO` to a label that is not in the script: {sorted(targets - labels)}")
    for i, o in enumerate(ops):                                   # BTEQ's .GOTO only skips forward
        tgt = o[5] if o[0] == "if" and o[4] == "goto" else o[1] if o[0] == "goto" else None
        if tgt and tgt in labels and not any(p[0] == "label" and p[1] == tgt for p in ops[i + 1:]):
            bad.append(f"`.GOTO {tgt}` jumps backwards (BTEQ only skips forward)")
    if bad:
        return None, "BTEQ constructs with no conversion: " + "; ".join(dict.fromkeys(bad))[:900]
    if not any(o[0] == "sql" for o in ops):
        return None, "the BTEQ script has no SQL statement"
    return {"ops": ops, "severity0": sorted(set(sev0)), "statements": sum(1 for o in ops if o[0] == "sql"),
            "imports": sum(1 for o in ops if o[0] == "import"),
            "session": any(o[0] == "sql" and _SESSION.search(o[1]) for o in ops)}, None


def run_program(execute, ops: list[list[Any]], severity0: list[int] = (), log=None, import_bteq=None) -> int:
    """Run a bteq_program on `execute(sql) -> (error_code, activity_count)` (teradata_resource.execute) and `import_bteq(block) -> {"rows", ...}` (the session's import_bteq, 0.10.234).
    Returns the script's return code: an explicit `.QUIT n`, else 8 when a statement failed with an error code not set to SEVERITY 0 (BTEQ ends with its highest severity), else 0.
    An import sets ACTIVITYCOUNT to the records loaded; a database error during it raises (the step fails). The generated step inlines this same loop."""
    ec = ac = 0
    worst = 0
    i = 0
    while i < len(ops):
        o = ops[i]
        if o[0] == "import":
            if import_bteq is None:
                raise RuntimeError("the BTEQ script has an .IMPORT block but no import_bteq was given")
            r = import_bteq(o[1])
            ec, ac = 0, int((r or {}).get("rows") or 0)
            if log:
                log.info(f"BTEQ: {o[1].splitlines()[0][:200]} -> {ac} records imported")
        elif o[0] == "sql":
            ec, ac = execute(o[1])
            if log:
                log.info(f"BTEQ: {o[1][:200]} -> ERRORCODE {ec}, ACTIVITYCOUNT {ac}")
            if ec and ec not in severity0:
                worst = 8
        elif o[0] == "if":
            v = ec if o[1] == "ERRORCODE" else ac
            hit = {"=": v == o[3], "<>": v != o[3], ">": v > o[3], "<": v < o[3], ">=": v >= o[3], "<=": v <= o[3]}[o[2]]
            if hit and o[4] == "quit":
                return o[5] if o[5] is not None else worst
            if hit:
                i = next(j for j in range(i + 1, len(ops)) if ops[j][0] == "label" and ops[j][1] == o[5])
        elif o[0] == "goto":
            i = next(j for j in range(i + 1, len(ops)) if ops[j][0] == "label" and ops[j][1] == o[1])
        elif o[0] == "quit":
            return o[1] if o[1] is not None else worst
        i += 1
    return worst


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
