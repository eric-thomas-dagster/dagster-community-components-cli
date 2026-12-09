"""Static check of a BashOperator / SSHOperator command: environment variables it reads but never sets, and programs it calls that the Dagster runtime may not have.

The command ran on an Airflow worker (or an SSH host). Converted, it runs in the Dagster code location's process (BashOperator) or still on the
remote host (SSHOperator), so a `$VAR` the command does not set and the task's `env` does not carry comes from a different environment, and a
program the worker had installed (`sqlcmd`, `aws`, `jq`, a `./load.sh`) may not be on the code location's image. Both are silent until the run fails, so
the converter says so as a `degraded` caveat that names them.

The idea (and the two checks: variables read but never set, command words the target does not provide) comes from Databricks' flowx
(https://github.com/databricks/flowx, Apache-2.0: `shell_environment.py`, `shell_tools.py`, and the tokenizer in `teradata.py`), read as reference only.
This module is our own implementation: its tokenizer, lists and rules were written here against our own runtime, and no flowx code was copied.
NOTICE: ideas credited to Databricks flowx, Copyright Databricks, Inc., Apache License 2.0.

The check reads the command as text. It does not follow scope or control flow (an assignment anywhere before a read counts), it does not expand
functions or aliases, and a command it cannot tokenize yields nothing (the caller says nothing rather than guess). It is a prompt to look, not a proof.

The list of programs the runtime provides is configurable: `AIRFLOW_MIGRATION_PROVIDED_TOOLS` (comma separated, added to the defaults) or `--provided-tools`
of convert_ir.py; `set_provided_tools()` for code.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

# --- what the code location's process provides -------------------------------------------------------------------------------------------------
# Shell builtins and reserved words: every `bash -c` has them.
BUILTINS = frozenset("""
. : [ [[ ]] { } ! alias bg bind break builtin caller cd command compgen complete continue declare dirs disown echo enable eval exec exit export false fc fg getopts hash
help history jobs kill let local logout mapfile popd printf pushd pwd read readarray readonly return set shift shopt source suspend test times trap true type typeset
ulimit umask unalias unset wait
""".split())
RESERVED = frozenset("if then else elif fi for while until do done case esac in select function time coproc".split())

# Programs on the PATH of a Debian-slim Python image (the usual base of a Dagster code location) plus Python tooling. NOT provided by default: curl, wget, git, jq,
# ssh, rsync, unzip, zip, sudo, aws, gcloud, az, kubectl, psql, mysql, sqlcmd, spark-submit, java: those are the ones named in the caveat.
DEFAULT_PROVIDED_TOOLS = frozenset("""
awk base64 basename bash bunzip2 bzip2 cat chgrp chmod chown cksum cmp comm cp cut date dd df diff dirname du egrep env expr false fgrep file find getopt grep gunzip gzip
head hostname id install ln ls md5sum mkdir mktemp mv nice nohup nproc od paste patch printenv ps readlink realpath rm rmdir sed seq sh sha1sum sha256sum shuf sleep sort
split stat stty sync tac tail tar tee timeout touch tr true truncate tty uname uniq unlink uptime wc which whoami xargs yes zcat
python python3 pip pip3 dagster dg dagster-dbt uv
""".split())
# Variables a `bash -c` always has, or that the Dagster process gives the child: nothing to report.
SHELL_PROVIDED_VARS = frozenset("""
BASH BASHPID BASH_ALIASES BASH_ARGC BASH_ARGV BASH_CMDS BASH_COMMAND BASH_LINENO BASH_REMATCH BASH_SOURCE BASH_SUBSHELL BASH_VERSINFO BASH_VERSION COLUMNS DIRSTACK EUID
FUNCNAME GROUPS HISTCMD HOME HOSTNAME HOSTTYPE IFS LANG LC_ALL LINENO LOGNAME MACHTYPE OLDPWD OPTARG OPTERR OPTIND OSTYPE PATH PIPESTATUS PPID PS1 PS2 PS4 PWD RANDOM REPLY
SECONDS SHELL SHELLOPTS SHLVL TERM TMPDIR UID USER LINES _
""".split())

_extra_tools: set[str] = set(t.strip() for t in os.environ.get("AIRFLOW_MIGRATION_PROVIDED_TOOLS", "").split(",") if t.strip())


def set_provided_tools(extra: list[str] | set[str] | None) -> None:
    """Programs the code location's image is known to have, added to the defaults (replaces an earlier call)."""
    global _extra_tools
    _extra_tools = {t.strip() for t in (extra or []) if t and t.strip()}


def provided_tools() -> frozenset[str]:
    return DEFAULT_PROVIDED_TOOLS | frozenset(_extra_tools)


# --- tokenizer ---------------------------------------------------------------------------------------------------------------------------------
_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_JINJA = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", re.DOTALL)
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:(?P<q>['\"])(?P<m1>[^'\"\n]+)(?P=q)|\\?(?P<m2>[A-Za-z0-9_.-]+))")
_ASSIGN_WORD = re.compile(rf"^({_NAME})(\[[^\]]*\])?\+?=")


@dataclass
class Word:
    text: str                                  # raw text, quotes kept
    start: int = 0
    dynamic: bool = False                      # contains `$`, a backtick or a Jinja placeholder outside single quotes: its value is not known


@dataclass
class Scan:
    commands: list[str] = field(default_factory=list)          # command words (in order of first use), with `./x.sh` style paths kept as written
    assigned: dict[str, int] = field(default_factory=dict)     # variable -> first text position where the command sets it
    reads: list[tuple[str, int, bool]] = field(default_factory=list)   # (variable, position, has_default)
    functions: set[str] = field(default_factory=set)
    scripts: list[str] = field(default_factory=list)           # script files the command runs by relative path (`./x.sh`, `scripts/x.sh`, `bash x.sh`, `source x.sh`)
    ok: bool = True                                            # False: the command could not be tokenized (nothing is reported)


def _strip_jinja(cmd: str) -> str:
    return _JINJA.sub(lambda m: "J" * len(m.group(0)), cmd)           # same length so positions stay valid; a run of J is a word that is not a command name


def _heredocs(cmd: str) -> tuple[str, list[tuple[bool, str]]]:
    """Cut heredoc bodies out of the text. Returns (text without bodies, [(quoted, body)]). A body belongs to the line that opened it."""
    out, bodies, pos = [], [], 0
    lines = cmd.split("\n")
    pending: list[tuple[bool, str, bool]] = []      # (quoted, marker, strip_tabs) opened on the current line
    i = 0
    kept: list[str] = []
    while i < len(lines):
        line = lines[i]
        kept.append(line)
        pending = []
        for m in _HEREDOC.finditer(line):
            if line[: m.start()].count("'") % 2 or line[: m.start()].count('"') % 2:
                continue                                              # inside a quoted string
            pending.append((bool(m.group("q")), m.group("m1") or m.group("m2"), bool(m.group(1))))
        i += 1
        for quoted, marker, tabs in pending:
            body: list[str] = []
            while i < len(lines) and (lines[i].strip("\t") if tabs else lines[i]) != marker:
                body.append(lines[i])
                i += 1
            i += 1                                                    # the marker line
            bodies.append((quoted, "\n".join(body)))
    return "\n".join(kept), bodies


def _read_paren(s: str, i: int) -> int:
    """Index of the `)` closing the `(` at s[i-1] (s[i:] starts after it), quote-aware; -1 when unbalanced."""
    depth, q = 1, ""
    while i < len(s):
        c = s[i]
        if q:
            if c == "\\" and q == '"':
                i += 1
            elif c == q:
                q = ""
        elif c in "'\"":
            q = c
        elif c == "\\":
            i += 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _lex(s: str, base: int, scan: Scan, depth: int = 0) -> list[Word | str]:
    """Split a command into words and operator strings (`;` `&&` `||` `|` `&` `\\n` `(` `)` `{` handled as words by the caller). Command substitutions and backticks are scanned recursively."""
    toks: list[Word | str] = []
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c in " \t":
            i += 1
        elif c == "\\" and i + 1 < n and s[i + 1] == "\n":
            i += 2
        elif c == "#" and (i == 0 or s[i - 1] in " \t\n;&|("):
            while i < n and s[i] != "\n":
                i += 1
        elif c == "\n":
            toks.append("\n")
            i += 1
        elif c in ";&|":
            j = i + 1
            while j < n and s[j] in ";&|" and j - i < 2:
                j += 1
            op = s[i:j]
            if op == "&" and i > 0 and s[i - 1] in "<>":                # `2>&1`: part of a redirection, handled in the word
                i += 1
                continue
            toks.append(op)
            i = j
        elif c in "()":
            toks.append(c)
            i += 1
        else:
            j, text, dyn = i, [], False
            while j < n and s[j] not in " \t\n;&|()":
                d = s[j]
                if d == "\\" and j + 1 < n:
                    text.append(s[j : j + 2])
                    j += 2
                elif d == "'":
                    k = s.find("'", j + 1)
                    k = n if k < 0 else k
                    text.append(s[j : k + 1])
                    j = k + 1
                elif d == '"':
                    k = j + 1
                    while k < n and s[k] != '"':
                        if s[k] == "\\":
                            k += 1
                        elif s[k] == "$" and k + 1 < n and s[k + 1] == "(":
                            e = _read_paren(s, k + 2)
                            if e < 0:
                                scan.ok = False
                                return toks
                            _scan_subshell(s[k + 2 : e], base + k + 2, scan, depth)
                            k = e
                        elif s[k] == "`":
                            e = s.find("`", k + 1)
                            if e < 0:
                                scan.ok = False
                                return toks
                            _scan_subshell(s[k + 1 : e], base + k + 1, scan, depth)
                            k = e
                        k += 1
                    if k >= n:
                        scan.ok = False                                 # unterminated quote
                        return toks
                    text.append(s[j : k + 1])
                    dyn = dyn or "$" in s[j : k + 1] or "`" in s[j : k + 1]
                    j = k + 1
                elif d == "$" and j + 1 < n and s[j + 1] == "(":
                    e = _read_paren(s, j + 2)
                    if e < 0:
                        scan.ok = False
                        return toks
                    _scan_subshell(s[j + 2 : e], base + j + 2, scan, depth)
                    text.append(s[j : e + 1])
                    dyn = True
                    j = e + 1
                elif d == "`":
                    e = s.find("`", j + 1)
                    if e < 0:
                        scan.ok = False
                        return toks
                    _scan_subshell(s[j + 1 : e], base + j + 1, scan, depth)
                    text.append(s[j : e + 1])
                    dyn = True
                    j = e + 1
                else:
                    if d == "$" or (d == "J" and s[j : j + 2] == "JJ"):
                        dyn = True
                    text.append(d)
                    j += 1
            toks.append(Word("".join(text), base + i, dyn))
            i = max(j, i + 1)
    return toks


def _scan_subshell(sub: str, base: int, scan: Scan, depth: int) -> None:
    if depth > 6:
        return
    _walk(_lex(sub, base, scan, depth + 1), scan, depth + 1)


def _unquote(w: str) -> str:
    out, i = [], 0
    while i < len(w):
        c = w[i]
        if c == "\\" and i + 1 < len(w):
            out.append(w[i + 1])
            i += 2
        elif c in "'\"":
            k = w.find(c, i + 1)
            k = len(w) if k < 0 else k
            out.append(w[i + 1 : k])
            i = k + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


_WRAPPERS = {                                     # wrapper -> options that take a value (the rest are flags); the wrapped command follows
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-r", "-t", "-U"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "xargs": {"-I", "-n", "-P", "-d", "-L", "-s", "-a", "-E", "-l", "-i", "--max-args", "--max-procs", "--delimiter", "--arg-file"},
    "nohup": set(), "time": set(), "exec": {"-a"}, "command": set(), "builtin": set(), "stdbuf": {"-i", "-o", "-e"}, "nice": {"-n", "--adjustment"},
    "env": {"-u", "-C", "-S", "--unset", "--chdir"}, "setsid": set(), "ionice": {"-c", "-n", "-p"}, "chronic": set(), "flock": set(),
}
_SHELLS = {"bash", "sh", "dash", "zsh", "ksh"}


def _walk(toks: list[Word | str], scan: Scan, depth: int = 0) -> None:
    """Command words, assignments and defined functions of one token list."""
    i, n = 0, len(toks)
    expect_cmd = True
    case_state = 0                                # 1: reading the subject up to `in`; 2: reading patterns up to `)`
    for_state = 0                                 # 1: for NAME seen, skip up to `do`
    while i < n:
        t = toks[i]
        if isinstance(t, str):                    # an operator
            if t in (";", "&&", "||", "|", "&", "\n", ";;", "&;", "(", ")"):
                if case_state == 2 and t == ")":
                    case_state, expect_cmd = 3, True
                elif t == ";;":
                    case_state = 2 if case_state in (3, 2) else case_state
                    expect_cmd = False
                elif for_state and t in (";", "\n"):
                    expect_cmd = False
                else:
                    expect_cmd = True
            i += 1
            continue
        w = t.text
        bare = _unquote(w)
        if case_state == 1:
            if bare == "in":
                case_state = 2
            i += 1
            continue
        if case_state == 2:                       # a pattern; `esac` ends the construct
            if bare == "esac":
                case_state, expect_cmd = 0, False
            i += 1
            continue
        if for_state:
            if bare == "do":
                for_state, expect_cmd = 0, True
            i += 1
            continue
        if not expect_cmd:
            if bare in ("then", "else", "do", "elif") and w == bare:
                expect_cmd = True
            elif bare == "esac" and w == bare:
                case_state = 0
            i += 1
            continue
        # command position
        if w == bare and bare in RESERVED:
            if bare == "case":
                case_state = 1
            elif bare in ("for", "select"):
                for_state = 1
                nxt = toks[i + 1] if i + 1 < n else None
                if isinstance(nxt, Word) and re.fullmatch(_NAME, nxt.text):
                    scan.assigned.setdefault(nxt.text, nxt.start)
            elif bare == "function":
                nxt = toks[i + 1] if i + 1 < n else None
                if isinstance(nxt, Word):
                    scan.functions.add(_unquote(nxt.text))
                    i += 1
            elif bare == "time":
                pass
            i += 1
            continue
        if w in ("!", "{", "}"):
            i += 1
            expect_cmd = w != "}"
            continue
        m = _ASSIGN_WORD.match(w)
        if m and w == bare or (m and not w.startswith(("'", '"'))):
            scan.assigned.setdefault(m.group(1), t.start)
            i += 1
            continue                                # `A=b cmd`: still the command position
        if re.fullmatch(_NAME, bare) and i + 2 < n and toks[i + 1] == "(" and toks[i + 2] == ")":
            scan.functions.add(bare)               # `name() { ... }`
            i += 3
            expect_cmd = True
            continue
        # a simple command: skip wrapper prefixes, then record the command word and look at what follows
        j = i
        while True:
            tw = toks[j] if j < n else None
            if not isinstance(tw, Word):
                break
            name = _unquote(tw.text)
            base = name.rsplit("/", 1)[-1]
            if base in _WRAPPERS and tw.text == name:
                _add_command(scan, tw)
                j += 1
                takes = _WRAPPERS[base]
                dur_pending = base == "timeout"
                while j < n and isinstance(toks[j], Word):
                    o = _unquote(toks[j].text)                          # type: ignore[union-attr]
                    if base == "env" and _ASSIGN_WORD.match(o):
                        scan.assigned.setdefault(_ASSIGN_WORD.match(o).group(1), toks[j].start)   # type: ignore[union-attr,arg-type]
                        j += 1
                    elif o.startswith("-") and len(o) > 1:
                        j += 2 if o in takes else 1
                    elif dur_pending and re.fullmatch(r"[0-9.]+[smhd]?", o):
                        dur_pending = False
                        j += 1
                    else:
                        break
                continue
            break
        if j >= n or not isinstance(toks[j], Word):
            i = max(j, i + 1)
            continue
        cmdw = toks[j]
        name = _unquote(cmdw.text)
        _add_command(scan, cmdw)
        args: list[Word] = []
        k = j + 1
        while k < n and isinstance(toks[k], Word):
            args.append(toks[k])                                          # type: ignore[arg-type]
            k += 1
        base = name.rsplit("/", 1)[-1]
        if base in ("source", ".") and args and not args[0].dynamic:
            scan.scripts.append(_unquote(args[0].text))
        if "/" in name and not name.startswith("/") and not cmdw.dynamic:
            scan.scripts.append(name)
        if base in ("export", "declare", "local", "readonly", "typeset", "set") or name in ("export",):
            for a in args:
                am = _ASSIGN_WORD.match(a.text)
                if am:
                    scan.assigned.setdefault(am.group(1), a.start)
        elif base == "read":
            for a in args:
                if re.fullmatch(_NAME, a.text):
                    scan.assigned.setdefault(a.text, a.start)
        elif base == "getopts" and len(args) >= 2 and re.fullmatch(_NAME, args[1].text):
            scan.assigned.setdefault(args[1].text, args[1].start)
        elif base in _SHELLS:
            first = next((a for a in args if not a.text.startswith("-")), None)
            if first is not None and not any(a.text in ("-c", "-lc", "-ec", "-xc", "-ce") for a in args) and not first.dynamic:
                scan.scripts.append(_unquote(first.text))
            for q, a in enumerate(args):
                if a.text in ("-c", "-lc", "-ec", "-xc", "-ce") and q + 1 < len(args):
                    _scan_subshell(_unquote(args[q + 1].text), args[q + 1].start + 1, scan, depth)
                    break
        i = k
        expect_cmd = False
    return


def _add_command(scan: Scan, w: Word) -> None:
    name = _unquote(w.text)
    if w.dynamic or not name or "\x00" in name or set(name) <= {"J"}:
        return
    scan.commands.append(name)


def _strip_squotes(s: str) -> str:
    """Blank out text the shell does not expand (single quotes, backslash-escaped `$`), keeping length."""
    out, i, dq = [], 0, False
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            out.append("  ")
            i += 2
            continue
        if c == '"':
            dq = not dq
        elif c == "'" and not dq:
            k = s.find("'", i + 1)
            k = len(s) if k < 0 else k
            out.append(" " * (k + 1 - i))
            i = k + 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


_REF = re.compile(rf"\$(?:\{{(?P<pre>[#!]?)(?P<b>{_NAME})(?P<mod>[^}}]*)\}}|(?P<p>{_NAME}))")
_ASSIGNED_RX = (re.compile(rf"(?:^|[\s;&|(`]|\$\()(?P<n>{_NAME})(?:\[[^\]]*\])?\+?="),)
_READ_RX = re.compile(rf"\bread\s+(?:-[A-Za-z]+\s+(?:\S+\s+)?)*(?P<names>{_NAME}(?:[ \t]+{_NAME})*)")


def analyse(command: str) -> Scan:
    """Tokenize `command` (Jinja already rendered, or left as `{{ }}`, which is ignored)."""
    text = _strip_jinja(command)
    body_text, heredocs = _heredocs(text)
    scan = Scan()
    try:
        _walk(_lex(body_text, 0, scan), scan)
    except (IndexError, ValueError):
        scan.ok = False
    # variable assignments found by pattern too (covers `A=1` inside `[ ]`, `export A=1`, `for`, `read`), first position wins
    vis = _strip_squotes(body_text)
    for rx in _ASSIGNED_RX:
        for m in rx.finditer(vis):
            scan.assigned.setdefault(m.group("n"), m.start("n"))
    for m in _READ_RX.finditer(vis):
        for nm in m.group("names").split():
            scan.assigned.setdefault(nm, m.start("names"))
    for m in _REF.finditer(vis):
        name = m.group("b") or m.group("p")
        mod = m.group("mod") or ""
        scan.reads.append((name, m.start(), bool(m.group("b")) and mod[:1] in (":", "-", "=", "+", "?") and mod[:2] != ":?" and mod[:1] != "?"))
    for quoted, hbody in heredocs:                                      # an unquoted heredoc body is expanded; a quoted one is literal
        if not quoted:
            for m in _REF.finditer(_JINJA.sub(" ", hbody)):
                name = m.group("b") or m.group("p")
                mod = m.group("mod") or ""
                scan.reads.append((name, len(body_text) + 1 + m.start(), bool(m.group("b")) and mod[:1] in (":", "-", "=", "+")))
    return scan


def environment_reads(command: str, env: dict | None = None) -> list[str]:
    """Variables the command reads but never sets itself (nor with a `${X:-default}`), that the task's `env` does not carry and every shell does not provide."""
    sc = analyse(command)
    if not sc.ok:
        return []
    carried = set((env or {}).keys()) if isinstance(env, dict) else set()
    out: list[str] = []
    for name, pos, has_default in sc.reads:
        if has_default or name in SHELL_PROVIDED_VARS or name in carried or name in out:
            continue
        if name in sc.assigned and sc.assigned[name] < pos:
            continue
        out.append(name)
    return out


def script_refs(command: str) -> list[str]:
    """Relative script files the command runs: `./x.sh`, `dir/x.sh`, `bash x.sh`, `source x.sh` (an absolute path is a file on the worker and is not returned)."""
    sc = analyse(command)
    if not sc.ok:
        return []
    out: list[str] = []
    for r in sc.scripts:
        if r and not r.startswith(("/", "~", "$")) and r not in out and "J" * 4 not in r:
            out.append(r)
    return out


_STD_DIRS = ("/bin/", "/usr/bin/", "/usr/local/bin/", "/sbin/", "/usr/sbin/")


def missing_tools(command: str) -> list[str]:
    """Command words the Dagster runtime does not provide, in order of first use: programs not in the provided list and scripts named by path (`./load.sh`)."""
    sc = analyse(command)
    if not sc.ok:
        return []
    have, out = provided_tools(), []
    for name in sc.commands:
        if name in BUILTINS or name in RESERVED or name in sc.functions or name.startswith("$"):
            continue
        if "/" in name:
            if name.startswith(_STD_DIRS) and name.rsplit("/", 1)[-1] in have:
                continue
            shown = name
        elif name in have:
            continue
        else:
            shown = name
        if shown not in out:
            out.append(shown)
    return out


def shell_caveats(command: object, env: dict | None, *, operator: str, remote: bool = False) -> list[str]:
    """Zero to two `degraded` caveat sentences for one command. `remote`: the command runs on an SSH host, so only the unset variables matter (the host's tools are the host's)."""
    if not isinstance(command, str) or not command.strip():
        return []
    out: list[str] = []
    try:
        reads = environment_reads(command, env)
        tools = [] if remote else missing_tools(command)
    except RecursionError:
        return []
    if reads:
        where = "the SSH host's login environment" if remote else "the Airflow worker's environment"
        out.append(f"the {operator} command reads {', '.join('$' + r for r in reads)}, which the command does not set and the task's `env` does not carry: Airflow took it from {where}"
                   + ("; the SSH host still supplies its own, so check each is set there" if remote else ", and the converted step takes it from the Dagster code location's environment (set it there, or pass it in `env`). `AIRFLOW_CTX_*` are not set by the converted step"
                      if any(r.startswith("AIRFLOW_CTX_") for r in reads) else ", and the converted step takes it from the Dagster code location's environment (set it there, or pass it in `env`)"))
    if tools:
        out.append(f"the {operator} command calls {', '.join('`' + t + '`' for t in tools)}, which the Dagster runtime is not known to provide (a script named by path is a file on the Airflow worker): "
                   "install the tool in the code location's image or copy the script into the project; the list of provided programs is `AIRFLOW_MIGRATION_PROVIDED_TOOLS` / `--provided-tools`")
    return out
