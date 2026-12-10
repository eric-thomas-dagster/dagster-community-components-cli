"""Static check of a BashOperator / SSHOperator command: environment variables it reads but never sets, and programs it calls that the Dagster runtime may not have.

The command ran on an Airflow worker (or an SSH host). Converted, it runs in the Dagster code location's process (BashOperator) or still on the
remote host (SSHOperator), so a `$VAR` the command does not set and the task's `env` does not carry comes from a different environment, and a
program the worker had installed (`sqlcmd`, `aws`, `jq`, a `./load.sh`) may not be on the code location's image. Both are silent until the run fails, so
the converter says so as a `degraded` caveat that names them.

The idea (and the two checks: variables read but never set, command words the target does not provide) comes from Databricks' flowx
(https://github.com/databricks/flowx, Apache-2.0: `shell_environment.py`, `shell_tools.py`, and the tokenizer in `teradata.py`), read as reference only.
This module is our own implementation: its tokenizer, lists and rules were written here against our own runtime, and no flowx code was copied.
NOTICE: ideas credited to Databricks flowx, Copyright Databricks, Inc., Apache License 2.0.

The check reads the command as text. It models: `X=v cmd` (scoped to cmd, visible to a `bash -c` child only), `export` / `declare -x` / `env X=v`, `$VAR` inside a single-quoted
`bash -c '...'` string and a quoted `bash <<'EOF'` heredoc (read by the inner shell, so an unexported outer variable is not seen), assignments inside `$( )` (they do not reach the text after it),
`set -e/-u/-o pipefail` (carried into the wording: under `set -u` an unset read fails the step), `cd` and relative file paths (Airflow ran the command in a temporary directory). It does not follow
control flow or expand functions or aliases; `source`, `eval`, `trap`, `alias`, `set -a` and `${!x}` are named as constructs it does not follow (reads after a source/eval are reported as uncertain), and a
command it cannot tokenize yields nothing (the caller says nothing rather than guess). It is a prompt to look, not a proof.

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
    assignments: list[tuple[str, int]] = field(default_factory=list)       # every (variable, position) the command assigns, in the shell's own scope
    ranges: list[tuple[int, int]] = field(default_factory=list)            # text ranges of command substitutions: an assignment inside one does not reach the text after it
    exports: list[tuple[str, int]] = field(default_factory=list)           # `export X[=v]`, `declare -x`, `env X=v` at command position: what a child `bash -c` inherits
    allexport_at: int | None = None                                         # `set -a` / `set -o allexport`: every later assignment is exported
    scoped_pos: set[int] = field(default_factory=set)                       # positions of `X=v cmd` prefix assignments (not assignments of the shell itself)
    inner_reads: list[tuple[str, int, frozenset]] = field(default_factory=list)   # (variable, position of the `bash -c '...'` string, names given to that command as `X=v cmd`): read by the inner shell, never set there
    options: dict[str, bool] = field(default_factory=dict)                  # errexit / nounset / pipefail as the text leaves them
    cds: list[tuple[str | None, int]] = field(default_factory=list)        # `cd target` (None: the target is not known statically)
    rel_paths: list[tuple[str, int]] = field(default_factory=list)         # relative file paths the command names (arguments with a `/`, redirection targets)
    unmodelled: list[tuple[str, int]] = field(default_factory=list)        # constructs that can set variables or change behaviour that the check does not follow: eval, source, trap, alias, `set -a`, `${!x}`


def _strip_jinja(cmd: str) -> str:
    return _JINJA.sub(lambda m: "J" * len(m.group(0)), cmd)           # same length so positions stay valid; a run of J is a word that is not a command name


def _heredocs(cmd: str) -> tuple[str, list[tuple[bool, str, str]]]:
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
            bodies.append((quoted, "\n".join(body), line))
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
    scan.ranges.append((base, base + len(sub)))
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


def _assign(scan: Scan, name: str, pos: int, exported: bool = False) -> None:
    scan.assigned.setdefault(name, pos)
    scan.assignments.append((name, pos))
    if exported or (scan.allexport_at is not None and scan.allexport_at < pos):
        scan.exports.append((name, pos))


_REDIR = re.compile(r"^(?:\d*|&)(?:>>|>|<)(?!&)(.*)$")
_PATHLIKE = re.compile(r"^[\w.@%+,:-]*(?:/[\w.@%+,:*?\[\]-]*)+$")


def _rel_candidate(text: str, *, redirect: bool) -> str | None:
    """`text` as a relative file path the command names, or None."""
    if not text or text.startswith(("/", "~", "$", "-", "&", "{", "(", "`")) or "J" * 4 in text or "://" in text or "=" in text or "\x00" in text:
        return None
    if redirect:
        return None if text.startswith("/dev/") else text
    if (text.startswith(("./", "../")) or "/" in text) and _PATHLIKE.match(text) and ":" not in text:
        return text
    return None


def _walk(toks: list[Word | str], scan: Scan, depth: int = 0) -> None:
    """Command words, assignments and defined functions of one token list."""
    i, n = 0, len(toks)
    expect_cmd = True
    case_state = 0                                # 1: reading the subject up to `in`; 2: reading patterns up to `)`
    pend: list[str] = []                          # names assigned as `X=v` in front of the next simple command (scoped to it)
    for_state = 0                                 # 1: for NAME seen, skip up to `do`
    while i < n:
        t = toks[i]
        if isinstance(t, str):                    # an operator
            pend.clear()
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
                    _assign(scan, nxt.text, nxt.start)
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
            j2 = i                                   # `A=b C=d cmd`: the assignments belong to cmd only; with no command after them they are ordinary assignments
            while j2 < n and isinstance(toks[j2], Word) and _ASSIGN_WORD.match(toks[j2].text):          # type: ignore[union-attr]
                j2 += 1
            if j2 < n and isinstance(toks[j2], Word):
                for q in range(i, j2):
                    pend.append(_ASSIGN_WORD.match(toks[q].text).group(1))                               # type: ignore[union-attr]
                    scan.scoped_pos.add(toks[q].start)                                                    # type: ignore[union-attr]
            else:
                for q in range(i, j2):
                    _assign(scan, _ASSIGN_WORD.match(toks[q].text).group(1), toks[q].start)              # type: ignore[union-attr]
            i = j2
            continue                                # still the command position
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
                        pend.append(_ASSIGN_WORD.match(o).group(1))                                # type: ignore[union-attr]
                        scan.scoped_pos.add(toks[j].start)                                         # type: ignore[union-attr]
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
        scoped = frozenset(pend)
        pend.clear()
        if base in ("export", "declare", "local", "readonly", "typeset", "set") or name in ("export",):
            isexp = base == "export" or (base in ("declare", "typeset") and any(re.fullmatch(r"-[A-Za-z]*x[A-Za-z]*", a.text) for a in args))
            for a in args:
                am = _ASSIGN_WORD.match(a.text)
                if am:
                    _assign(scan, am.group(1), a.start, exported=isexp)
                elif isexp and re.fullmatch(_NAME, a.text):
                    scan.exports.append((a.text, a.start))                       # `export X`: an earlier plain assignment of X is now inherited
            if base == "set":
                flags = {"e": "errexit", "u": "nounset"}
                for q, a in enumerate(args):
                    t_ = a.text
                    on = t_.startswith("-")
                    if re.fullmatch(r"[-+][A-Za-z]+", t_):
                        for ch in t_[1:]:
                            if ch in flags:
                                scan.options[flags[ch]] = on
                            elif ch == "a" and on:
                                scan.allexport_at = a.start
                                scan.unmodelled.append(("set -a", a.start))
                            elif ch == "o" and q + 1 < len(args) and args[q + 1].text in ("pipefail", "errexit", "nounset"):
                                scan.options[args[q + 1].text] = on          # `set -euo pipefail`
                    elif t_ in ("-o", "+o") and q + 1 < len(args):
                        opt = args[q + 1].text
                        if opt in ("pipefail", "errexit", "nounset"):
                            scan.options[opt] = t_ == "-o"
                        elif opt == "allexport" and t_ == "-o":
                            scan.allexport_at = a.start
                            scan.unmodelled.append(("set -o allexport", a.start))
        elif base == "read":
            for a in args:
                if re.fullmatch(_NAME, a.text):
                    _assign(scan, a.text, a.start)
        elif base == "getopts" and len(args) >= 2 and re.fullmatch(_NAME, args[1].text):
            _assign(scan, args[1].text, args[1].start)
        elif base == "cd":
            tgt = next((x for x in args if not x.text.startswith("-")), None)
            scan.cds.append((None if tgt is None or tgt.dynamic else _unquote(tgt.text), cmdw.start))
        elif base in ("eval", "trap", "alias"):
            scan.unmodelled.append((base, cmdw.start))
        elif base in ("source", "."):
            scan.unmodelled.append((f"{base} {_unquote(args[0].text) if args and not args[0].dynamic else '<dynamic>'}", cmdw.start))
        elif base in _SHELLS:
            first = next((a for a in args if not a.text.startswith("-")), None)
            if first is not None and not any(a.text in ("-c", "-lc", "-ec", "-xc", "-ce") for a in args) and not first.dynamic:
                scan.scripts.append(_unquote(first.text))
            for q, a in enumerate(args):
                if a.text in ("-c", "-lc", "-ec", "-xc", "-ce") and q + 1 < len(args):
                    arg = args[q + 1]
                    _scan_subshell(_unquote(arg.text), arg.start + 1, scan, depth)
                    if arg.text.startswith("'") and depth < 4:                # single-quoted: the outer shell does not expand it, the inner shell reads its own environment
                        inner = analyse(_unquote(arg.text), depth + 1)
                        if inner.ok:
                            for nm, ps, hd in inner.reads:
                                if not hd and not _set_before(inner, nm, ps):
                                    scan.inner_reads.append((nm, arg.start, scoped))
                        else:
                            scan.unmodelled.append(("a `bash -c` string that could not be tokenized", arg.start))
                    break
        # relative file paths the command names (not for `cd`, which is tracked on its own)
        if base != "cd":
            for q, a in enumerate(args):
                if a.dynamic:
                    continue
                txt = _unquote(a.text)
                mr = _REDIR.match(a.text)
                if mr:
                    tgt_ = mr.group(1) or (_unquote(args[q + 1].text) if q + 1 < len(args) and not args[q + 1].dynamic else "")
                    r = _rel_candidate(tgt_, redirect=True)
                else:
                    r = _rel_candidate(txt, redirect=False)
                if r:
                    scan.rel_paths.append((r, a.start))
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


_SHELL_HEREDOC = re.compile(r"(?:^|[\s;&|(])(?:bash|sh|dash|zsh|ksh)\b[^<\n]*<<")
_INDIRECT = re.compile(rf"\$\{{!{_NAME}")


def _set_before(sc: Scan, name: str, pos: int) -> bool:
    """Was `name` assigned by the shell's own scope before `pos`? An assignment inside a command substitution counts only for text inside that same substitution."""
    for n_, p_ in sc.assignments:
        if n_ != name or p_ >= pos:
            continue
        r = next((r_ for r_ in sc.ranges if r_[0] <= p_ < r_[1]), None)
        if r is None or r[0] <= pos < r[1]:
            return True
    return False


def analyse(command: str, depth: int = 0) -> Scan:
    """Tokenize `command` (Jinja already rendered, or left as `{{ }}`, which is ignored)."""
    text = _strip_jinja(command)
    body_text, heredocs = _heredocs(text)
    scan = Scan()
    try:
        _walk(_lex(body_text, 0, scan), scan)
    except (IndexError, ValueError):
        scan.ok = False
    # variable assignments found by pattern too (covers `A=1` inside `[ ]`, `for`, `read`), first position wins; `X=v cmd` prefixes are scoped to cmd and are not assignments of the shell
    vis = _strip_squotes(body_text)
    for rx in _ASSIGNED_RX:
        for m in rx.finditer(vis):
            if m.start("n") in scan.scoped_pos:
                continue
            _assign(scan, m.group("n"), m.start("n"))
    for m in _READ_RX.finditer(vis):
        for nm in m.group("names").split():
            _assign(scan, nm, m.start("names"))
    for m in _REF.finditer(vis):
        name = m.group("b") or m.group("p")
        mod = m.group("mod") or ""
        scan.reads.append((name, m.start(), bool(m.group("b")) and mod[:1] in (":", "-", "=", "+", "?") and mod[:2] != ":?" and mod[:1] != "?"))
    for m in _INDIRECT.finditer(vis):
        scan.unmodelled.append(("indirect expansion ${!name}", m.start()))
    for quoted, hbody, hline in heredocs:                               # an unquoted heredoc body is expanded by this shell; a quoted one is literal
        hb = _JINJA.sub(" ", hbody)
        if not quoted:
            for m in _REF.finditer(hb):
                name = m.group("b") or m.group("p")
                mod = m.group("mod") or ""
                scan.reads.append((name, len(body_text) + 1 + m.start(), bool(m.group("b")) and mod[:1] in (":", "-", "=", "+")))
        if _SHELL_HEREDOC.search(hline) and depth < 4:                  # `bash <<'EOF' ... EOF`: the body is a script that shell runs
            inner = analyse(hb, depth + 1)
            if inner.ok:
                scan.commands += inner.commands
                scan.scripts += inner.scripts
                if quoted:                                              # not expanded here, so the inner shell reads its own environment
                    for nm, ps, hd in inner.reads:
                        if not hd and not _set_before(inner, nm, ps):
                            scan.inner_reads.append((nm, len(body_text), frozenset()))
            else:
                scan.unmodelled.append(("a shell heredoc body that could not be tokenized", len(body_text)))
    return scan


@dataclass
class Findings:
    reads: list[str] = field(default_factory=list)            # read, never set (nor defaulted, nor carried by the task's env)
    unexported: list[str] = field(default_factory=list)       # set by this shell but not exported, read by a `bash -c '...'` child that therefore does not see it
    uncertain: list[str] = field(default_factory=list)        # read after a `source` / `eval`: the sourced text may set it (not followed)
    unmodelled: list[str] = field(default_factory=list)
    options: dict[str, bool] = field(default_factory=dict)
    rel_paths: list[str] = field(default_factory=list)


def _exported_before(sc: Scan, name: str, pos: int) -> bool:
    return any(n_ == name and p_ <= pos for n_, p_ in sc.exports)


def findings(command: str, env: dict | None = None, cwd: str | None = None) -> Findings | None:
    """Everything the text-level check can say about one command, or None when it cannot be tokenized (the caller then says nothing)."""
    sc = analyse(command)
    if not sc.ok:
        return None
    carried = set((env or {}).keys()) if isinstance(env, dict) else set()
    f = Findings(options=dict(sc.options))
    opaque = min((p for k, p in sc.unmodelled if k.split()[0] in ("source", ".", "eval")), default=None)
    for name, pos, has_default in sc.reads:
        if has_default or name in SHELL_PROVIDED_VARS or name in carried or _set_before(sc, name, pos):
            continue
        bucket = f.uncertain if opaque is not None and opaque < pos else f.reads
        if name not in bucket and name not in f.reads:
            bucket.append(name)
    for name, pos, scoped in sc.inner_reads:
        if name in SHELL_PROVIDED_VARS or name in carried or name in scoped or _exported_before(sc, name, pos) or name in f.reads or name in f.unexported:
            continue
        if _set_before(sc, name, pos):
            f.unexported.append(name)
        elif opaque is not None and opaque < pos:
            if name not in f.uncertain:
                f.uncertain.append(name)
        else:
            f.reads.append(name)
    f.unmodelled = list(dict.fromkeys(k for k, _ in sc.unmodelled))
    if not cwd:
        script_set = set(sc.scripts)
        anchored_at = min((p for tgt, p in sc.cds if tgt is None or tgt.startswith(("/", "~", "$"))), default=None)
        f.rel_paths = list(dict.fromkeys(r for r, p in sc.rel_paths if r not in script_set and not (anchored_at is not None and anchored_at < p)))
        if any(tgt is not None and not tgt.startswith(("/", "~", "$")) for tgt, _ in sc.cds) and not f.rel_paths:
            pass
    return f


def environment_reads(command: str, env: dict | None = None) -> list[str]:
    """Variables the command reads but never sets itself (nor with a `${X:-default}`), that the task's `env` does not carry and every shell does not provide. Includes names a `bash -c '...'`
    child reads that this shell set but did not export (the child does not see them)."""
    f = findings(command, env)
    return [] if f is None else [*f.reads, *f.unexported]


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


def _opts_text(opts: dict[str, bool]) -> str:
    on = [k for k, v in opts.items() if v]
    return ", ".join({"errexit": "`set -e`", "nounset": "`set -u`", "pipefail": "`set -o pipefail`"}[k] for k in ("errexit", "nounset", "pipefail") if k in on)


def shell_caveats(command: object, env: dict | None, *, operator: str, remote: bool = False, cwd: str | None = None) -> list[str]:
    """Zero or more `degraded` caveat sentences for one command. `remote`: the command runs on an SSH host, so only the variables matter (the host's tools, directory and shell are the host's).
    Beyond unset variables and missing programs: variables a `bash -c '...'` child reads that the outer shell set but did not export, variables read after a `source`/`eval` (not followed),
    relative file paths (Airflow ran the command in a fresh temporary directory; the converted step runs in the code location's working directory) and the constructs the check does not model."""
    if not isinstance(command, str) or not command.strip():
        return []
    out: list[str] = []
    try:
        f = findings(command, env, cwd=None if remote else cwd)
        tools = [] if remote else missing_tools(command)
    except RecursionError:
        return []
    if f is None:
        return []
    opts = f.options
    where = "the SSH host's login environment" if remote else "the Airflow worker's environment"
    fix = ("; the SSH host still supplies its own, so check each is set there" if remote else
           ", and the converted step takes it from the Dagster code location's environment (set it there, or pass it in `env`)")
    if f.reads:
        extra = ""
        if any(r.startswith("AIRFLOW_CTX_") for r in f.reads) and not remote:
            extra = ". `AIRFLOW_CTX_*` are not set by the converted step"
        nounset = (" The command sets `set -u`, so the step FAILS when one is unset (it would not expand to empty)." if opts.get("nounset") else "")
        out.append(f"the {operator} command reads {', '.join('$' + r for r in f.reads)}, which the command does not set and the task's `env` does not carry: Airflow took it from {where}{fix}{extra}.{nounset}".replace("..", "."))
    if f.unexported:
        out.append(f"the {operator} command reads {', '.join('$' + r for r in f.unexported)} inside a `bash -c '...'` string: the outer shell set it but did not `export` it, so the inner shell does not see it "
                   "(it is empty there; add `export`, or put the assignment in front of the `bash -c`)" + (", and `set -u` makes the inner step fail" if opts.get("nounset") else ""))
    if f.uncertain:
        out.append(f"the {operator} command reads {', '.join('$' + r for r in f.uncertain)} after a `source` / `eval`: the check does not follow what that loads, so it cannot say whether the variable is set (check it in the converted step)")
    if tools:
        stop = (" (with " + _opts_text(opts) + " a missing program stops the step at that command; without them the step only fails if it is the last command)") if opts else ""
        out.append(f"the {operator} command calls {', '.join('`' + t + '`' for t in tools)}, which the Dagster runtime is not known to provide (a script named by path is a file on the Airflow worker){stop}: "
                   "install the tool in the code location's image or copy the script into the project; the list of provided programs is `AIRFLOW_MIGRATION_PROVIDED_TOOLS` / `--provided-tools`")
    if f.rel_paths and not remote:
        shown = ", ".join("`" + r + "`" for r in f.rel_paths[:6]) + (" and more" if len(f.rel_paths) > 6 else "")
        out.append(f"the {operator} command names the relative path(s) {shown}: Airflow ran it in a fresh temporary directory that is deleted afterwards, the converted step runs in the Dagster code location's "
                   "working directory, so a read finds different files and a write stays there; `cd` to an absolute directory first, use absolute paths, or set `cwd`")
    if f.unmodelled and not remote:
        out.append(f"the {operator} command uses {', '.join(f.unmodelled)}, which the check does not follow (it can set variables or change what runs): its variable and program findings are a prompt to look, not a result")
    return out
