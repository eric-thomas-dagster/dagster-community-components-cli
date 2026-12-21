#!/usr/bin/env python3
"""Compare what the Airflow DAG and its Dagster conversion wrote, table by table, READ-ONLY and on non-production data only.

Both sides ran the same logical date against non-prod targets (Airflow on its dev/staging deployment, Dagster through `safe_validate.py --level staging`), each writing to its own
schema or database. This tool reads both and reports, per table pair: row count, per-column non-null count, distinct count, and min / max / sum for numeric columns (computed in the
database), then an order-independent comparison of up to --sample rows ordered by --key. It never writes: only SELECT statements are issued, inside a transaction that is rolled back,
and the connection is opened read-only where the dialect supports it.

    python3 compare_outputs.py --env-file .env.compare --left AIRFLOW_OUT_URL --right DAGSTER_OUT_URL \\
        --table analytics.orders_daily=analytics_dagster.orders_daily --where "ds = '2024-06-01'" --key id [--sample 1000] [--tolerance 1e-9] [--out compare.json]

--left / --right are the NAMES of variables (SQLAlchemy URLs) in --env-file; values are never printed. Both URLs are checked by prod_guard.py first: a production or unknown host is
refused (`--confirm-production HOST` only after the user approved it in chat; even then this tool only reads). A filter applied to both sides (a partition or a sample) is given as
`--where-col ds --where-value 2024-06-01` (BOUND PARAMETERS: preferred, the value is never SQL text) and/or free text `--where "ds = '2024-06-01'"`. The free text is held to an ALLOWLIST grammar:
identifiers, numbers, standard '...' strings (`''` is the only escape), `= <> != < > <= >=`, AND OR NOT IN LIKE IS NULL BETWEEN, parentheses and commas. A backslash, `#`, `$`, `"`, backticks,
`E'..'`/`N'..'` prefixes, comments, `;`, function calls, statements and sub-selects are refused, even inside a string, because databases disagree about where such a string ends. Read-only sessions are
enforced on PostgreSQL, SQLite, MySQL and MariaDB; on other databases use a read-only database user.

Exit codes: 0 every table pair matches; 1 a difference; 3 refused by the production guard; 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import prod_guard as PG  # noqa: E402

ALLOWED_WORDS = {"and", "or", "not", "in", "like", "is", "null", "between", "true", "false"}
RESERVED_WORDS = {"select", "insert", "update", "delete", "merge", "drop", "alter", "create", "truncate", "grant", "revoke", "copy", "call", "exec", "execute", "vacuum", "optimize", "set", "union",
                  "with", "into", "intersect", "except", "from", "where", "join", "values", "pragma", "attach", "declare", "load", "outfile", "dumpfile", "case", "when", "then", "else", "end",
                  "all", "any", "some", "exists", "limit", "offset", "order", "group", "having", "using", "returning", "do", "begin", "commit", "rollback", "use", "show", "describe", "explain"}
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*){0,2}$")
_TOK_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,2}")
_TOK_NUM = re.compile(r"-?\d+(?:\.\d+)?")
_TOK_STR = re.compile(r"'(?:[^'\\\x00-\x1f\u2018\u2019\u201a\u201b\u02bc\u02b9\u2032\uff07\u0060\u00b4]|'')*'")        # standard SQL only: `''` is the sole escape; no backslash, no control characters, no look-alike quotes
_TOK_OP = re.compile(r"<>|!=|<=|>=|=|<|>")


def where_problem(where: str | None) -> str | None:
    """Why `where` is not an allowed filter, or None. It is checked against a small ALLOWLIST grammar, not a list of bad words: plain identifiers (`col`, `schema.col`), numbers, standard `'...'` strings
    (the only escape is `''`; a backslash, a control character or a look-alike quote is refused even inside one), the operators `= <> != < > <= >=`, and the words AND OR NOT IN LIKE IS NULL BETWEEN
    TRUE FALSE with parentheses and commas. Everything else is refused: `\\`, `#`, `$`, `"`, backticks, brackets, `--`, `/*`, `;`, `E'...'` / `N'...'` / `X'...'` prefixed strings, function calls, `@`, `:`, `?`, arithmetic,
    statements and sub-selects. The databases disagree about where a string ends once a backslash or a prefix is involved (MySQL `'\\''`, Postgres `E'\\''`), so the tool will not guess; an unusual value belongs in
    `--where-col` / `--where-value`, which are bound parameters and never part of the SQL text."""
    if not where:
        return None
    i, n, depth, prev = 0, len(where), 0, "start"        # prev: start | value | op | word | open | close | comma
    while i < n:
        c = where[i]
        if c.isspace() and c.isascii():
            i += 1
            continue
        if c == "'":
            m = _TOK_STR.match(where, i)
            if not m:
                return "an unterminated string literal, or one with a backslash, a control character or a look-alike quote (standard '...' strings only; use --where-value for others)"
            if prev in ("value", "close"):
                return "two values in a row"
            i, prev = m.end(), "value"
            continue
        if c in "(),":
            if c == "(":
                depth += 1
                if prev in ("value", "close"):
                    return "a value followed by `(` (function calls are not allowed)"
                prev = "open"
            elif c == ")":
                depth -= 1
                if depth < 0:
                    return "unbalanced parentheses"
                prev = "close"
            else:
                prev = "comma"
            i += 1
            continue
        m = _TOK_OP.match(where, i)
        if m:
            i, prev = m.end(), "op"
            continue
        m = _TOK_NUM.match(where, i)
        if m and (c != "-" or prev in ("start", "op", "word", "open", "comma")):
            if m.end() < n and (where[m.end()].isalnum() or where[m.end()] in "_.$"):
                return f"`{where[i:m.end() + 1]}` (numbers must stand alone: no hex, exponent or suffix)"
            i, prev = m.end(), "value"
            continue
        m = _TOK_IDENT.match(where, i)
        if m:
            w = m.group(0)
            lw = w.lower()
            j = m.end()
            while j < n and where[j] in " \t\r\n":
                j += 1
            if m.end() < n and where[m.end()] == "'":
                return f"`{w}'...'`: prefixed string literals are not allowed (their escape rules differ by database)"
            if lw in RESERVED_WORDS:
                return f"`{w}` is not allowed (no statements, write keywords or sub-selects)"
            if lw in ALLOWED_WORDS:
                prev = "value" if lw in ("null", "true", "false") else "word"
            else:
                if "." in w and lw.split(".")[0] in ("pg_catalog", "information_schema", "mysql", "sys", "performance_schema"):
                    return f"`{w}` is not allowed (system schemas)"
                if lw.startswith(("pg_", "lo_", "dblink", "xp_", "sp_", "load_extension")):
                    return f"`{w}` is not allowed (server functions)"
                if j < n and where[j] == "(":
                    return f"`{w}(` is not allowed (function calls)"
                if prev in ("value", "close"):
                    return "two values in a row"
                prev = "value"
            i = m.end()
            continue
        shown = c if c.isprintable() else repr(c)
        return f"`{shown}` is not allowed (only identifiers, numbers, '...' strings, = <> != < > <= >=, AND OR NOT IN LIKE IS NULL BETWEEN, parentheses and commas)"
    if depth:
        return "unbalanced parentheses"
    if prev in ("op", "word", "comma", "open"):
        return "the filter ends in an operator"
    return None


@dataclass
class Filter:
    """A free-text `--where` (allowlisted grammar) and/or `--where-col` / `--where-value` pairs, which are bound parameters (`col = :w0`): the preferred form, since the value never becomes SQL text."""
    text: str | None = None
    cols: tuple[str, ...] = ()
    values: tuple[str, ...] = ()

    def problem(self) -> str | None:
        if len(self.cols) != len(self.values):
            return "--where-col and --where-value must be given the same number of times"
        for c in self.cols:
            if not IDENT.match(c) or c.lower() in RESERVED_WORDS | ALLOWED_WORDS:
                return f"--where-col {c!r} is not a column name"
        return where_problem(self.text)

    def sql(self) -> tuple[str, dict[str, str]]:
        parts = [f"({self.text})"] if self.text else []
        parts += [f"{c} = :w{i}" for i, c in enumerate(self.cols)]
        return (" WHERE " + " AND ".join(parts)) if parts else "", {f"w{i}": v for i, v in enumerate(self.values)}


def _where_clause(where: "str | Filter | None") -> tuple[str, dict[str, str]]:
    f = where if isinstance(where, Filter) else Filter(text=where)
    bad = f.problem()
    if bad:
        raise ValueError(f"--where refused: {bad}")
    return f.sql()


def q(engine, ident: str) -> str:
    prep = engine.dialect.identifier_preparer
    return ".".join(prep.quote(p) for p in ident.split("."))


READ_ONLY_DIALECTS = ("postgresql", "sqlite", "mysql", "mariadb")


def read_only_conn(engine):
    """A connection the database itself refuses to write through: PostgreSQL read-only transactions, SQLite `query_only`, MySQL / MariaDB `SET SESSION TRANSACTION READ ONLY`. Other dialects
    (Snowflake, SQL Server, Oracle, ...) have no session switch here: for those the allowlisted filter and a read-only database user are the only defences."""
    conn = engine.connect()
    d = engine.dialect.name
    if d == "postgresql":
        conn = conn.execution_options(postgresql_readonly=True)
    elif d == "sqlite":
        conn.exec_driver_sql("PRAGMA query_only = ON")         # connection-level; end the transaction the PRAGMA autobegan
        conn.commit()
    elif d in ("mysql", "mariadb"):
        conn.exec_driver_sql("SET SESSION TRANSACTION READ ONLY")      # applies to the transactions that follow; end the one the statement autobegan
        conn.commit()
    return conn


def columns(engine, table: str) -> list[tuple[str, bool]]:
    import sqlalchemy as sa
    schema, _, name = table.rpartition(".")
    insp = sa.inspect(engine)
    cols = insp.get_columns(name, schema=schema or None)
    out = []
    for c in cols:
        try:
            numeric = c["type"].python_type in (int, float, Decimal)
        except NotImplementedError:
            numeric = False
        out.append((c["name"], numeric))
    return out


def profile(engine, conn, table: str, where: "str | Filter | None", cols: list[tuple[str, bool]]) -> dict[str, Any]:
    import sqlalchemy as sa
    parts = ["COUNT(*)"]
    for c, num in cols:
        qc = engine.dialect.identifier_preparer.quote(c)
        parts += [f"COUNT({qc})", f"COUNT(DISTINCT {qc})"]
        if num:
            parts += [f"MIN({qc})", f"MAX({qc})", f"SUM({qc})"]
    clause, binds = _where_clause(where)
    sql = f"SELECT {', '.join(parts)} FROM {q(engine, table)}" + clause
    row = list(conn.execute(sa.text(sql), binds).one())
    out: dict[str, Any] = {"rows": row.pop(0), "columns": {}}
    for c, num in cols:
        d = {"non_null": row.pop(0), "distinct": row.pop(0)}
        if num:
            d.update({"min": _num(row.pop(0)), "max": _num(row.pop(0)), "sum": _num(row.pop(0))})
        out["columns"][c] = d
    return out


def sample(engine, conn, table: str, where: "str | Filter | None", key: list[str], cols: list[str], n: int) -> list[tuple]:
    import sqlalchemy as sa
    prep = engine.dialect.identifier_preparer
    sel = ", ".join(prep.quote(c) for c in cols)
    order = ", ".join(prep.quote(k) for k in key)
    clause, binds = _where_clause(where)
    sql = f"SELECT {sel} FROM {q(engine, table)}" + clause + f" ORDER BY {order} LIMIT {int(n)}"
    return [tuple(_num(v) for v in r) for r in conn.execute(sa.text(sql), binds)]


def _num(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    return v


def same(a: Any, b: Any, tol: float) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return math.isclose(float(a), float(b), rel_tol=tol, abs_tol=tol)
    return a == b


def compare_pair(le, re_, lt: str, rt: str, where: "str | Filter | None", key: list[str], n: int, tol: float) -> dict[str, Any]:
    lcols, rcols = columns(le, lt), columns(re_, rt)
    lnames, rnames = [c for c, _ in lcols], [c for c, _ in rcols]
    shared = [c for c in lnames if c in rnames]
    res: dict[str, Any] = {"left": lt, "right": rt, "only_left_columns": [c for c in lnames if c not in rnames], "only_right_columns": [c for c in rnames if c not in lnames], "diffs": []}
    with read_only_conn(le) as lc, read_only_conn(re_) as rc:
        lt_ = lc.begin()
        rt_ = rc.begin()
        try:
            num = {c for c, n_ in lcols if n_} & {c for c, n_ in rcols if n_}
            lp = profile(le, lc, lt, where, [(c, c in num) for c in shared])
            rp = profile(re_, rc, rt, where, [(c, c in num) for c in shared])
            res["rows"] = {"left": lp["rows"], "right": rp["rows"]}
            if lp["rows"] != rp["rows"]:
                res["diffs"].append(f"row count {lp['rows']} vs {rp['rows']}")
            for c in shared:
                for m, lv in lp["columns"][c].items():
                    rv = rp["columns"][c].get(m)
                    if not same(lv, rv, tol):
                        res["diffs"].append(f"{c}.{m}: {lv!r} vs {rv!r}")
            if key and n:
                miss = [k for k in key if k not in shared]
                if miss:
                    res["diffs"].append(f"key column(s) {miss} missing on one side: no row sample compared")
                else:
                    ls, rs = sample(le, lc, lt, where, key, shared, n), sample(re_, rc, rt, where, key, shared, n)
                    res["sampled"] = min(len(ls), len(rs))
                    bad = [(i, a, b) for i, (a, b) in enumerate(zip(ls, rs)) if not all(same(x, y, tol) for x, y in zip(a, b))]
                    if len(ls) != len(rs):
                        res["diffs"].append(f"sample sizes differ ({len(ls)} vs {len(rs)})")
                    for i, a, b in bad[:5]:
                        res["diffs"].append(f"sample row {i} (ordered by {', '.join(key)}): {a!r} vs {b!r}")
                    if len(bad) > 5:
                        res["diffs"].append(f"... {len(bad) - 5} more differing sampled rows")
        finally:
            lt_.rollback()
            rt_.rollback()
    if res["only_left_columns"] or res["only_right_columns"]:
        res["diffs"].append(f"columns only on one side: left {res['only_left_columns']}, right {res['only_right_columns']}")
    res["match"] = not res["diffs"]
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env-file", required=True, help="KEY=VALUE lines holding the two SQLAlchemy URLs (non-prod)")
    ap.add_argument("--left", required=True, help="variable NAME of the Airflow side's URL")
    ap.add_argument("--right", required=True, help="variable NAME of the Dagster side's URL")
    ap.add_argument("--table", action="append", required=True, metavar="LEFT=RIGHT", help="table pair, schema-qualified as needed (repeatable); `name` alone means the same on both sides")
    ap.add_argument("--where-col", action="append", default=[], metavar="COLUMN", help="PREFERRED filter: a column compared with the next --where-value as a BOUND PARAMETER (`--where-col ds --where-value 2024-06-01`); "
                    "repeatable, pairs are ANDed, and the value never becomes SQL text")
    ap.add_argument("--where-value", action="append", default=[], metavar="VALUE", help="the value for the matching --where-col")
    ap.add_argument("--where", help="one free-text filter for both sides, allowlisted grammar only: identifiers, numbers, standard '...' strings, = <> != < > <= >=, AND OR NOT IN LIKE IS NULL BETWEEN, "
                    "parentheses and commas (no backslash, #, $, E'...', function calls or sub-selects); ANDed with any --where-col pairs")
    ap.add_argument("--key", default="", help="comma-separated key columns for the row sample")
    ap.add_argument("--sample", type=int, default=1000, help="rows compared one by one, ordered by --key (0: aggregates only)")
    ap.add_argument("--tolerance", type=float, default=1e-9, help="relative and absolute tolerance for numbers")
    ap.add_argument("--policy")
    ap.add_argument("--confirm-production", action="append", default=[], metavar="HOST")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    flt = Filter(text=a.where, cols=tuple(a.where_col), values=tuple(a.where_value))
    bad = flt.problem()
    if bad:
        print(f"compare_outputs: the filter is refused: {bad}.", file=sys.stderr)
        return 2
    env = PG.parse_env_file(Path(a.env_file))
    for n_ in (a.left, a.right):
        if n_ not in env:
            print(f"compare_outputs: {n_} is not in {a.env_file}", file=sys.stderr)
            return 2
    pairs = []
    for t in a.table:
        lt, _, rt = t.partition("=")
        rt = rt or lt
        if not (IDENT.match(lt) and IDENT.match(rt)):
            print(f"compare_outputs: {t!r} is not a table name (schema.table)", file=sys.stderr)
            return 2
        pairs.append((lt, rt))
    pol = PG.Policy.load(a.policy)
    vs = []
    for n_ in (a.left, a.right):
        v_ = PG.classify_value(env[n_], pol, bare_ok=False) or PG.Verdict(n_, "unknown", "the value is not a database URL")      # classified whatever the variable is called
        vs.append(PG.Verdict(f"{n_} -> {v_.target}", v_.klass, v_.why))
    PG.apply_confirmations(vs, a.confirm_production)
    PG.print_verdicts(vs)
    rc = PG.decide(vs, "output comparison")
    if rc:
        return rc
    import sqlalchemy as sa
    le, re_ = sa.create_engine(env[a.left]), sa.create_engine(env[a.right])
    for n_, e_ in (("left", le), ("right", re_)):
        if e_.dialect.name not in READ_ONLY_DIALECTS:
            print(f"compare_outputs: note: the {n_} database ({e_.dialect.name}) has no read-only session here; only SELECTs on the allowlisted filter are issued. Use a read-only database user.", file=sys.stderr)
    key = [k.strip() for k in a.key.split(",") if k.strip()]
    results = [compare_pair(le, re_, lt, rt, flt, key, a.sample, a.tolerance) for lt, rt in pairs]
    for r in results:
        print(f"{'MATCH' if r['match'] else 'DIFF '} {r['left']} vs {r['right']}: rows {r['rows']['left']} / {r['rows']['right']}" + (f", {r.get('sampled', 0)} rows sampled" if key else ""))
        for d in r["diffs"]:
            print(f"    {d}")
    if a.out:
        Path(a.out).write_text(json.dumps({"where": a.where, "where_bound": dict(zip(a.where_col, a.where_value)), "results": results}, indent=2, default=str))
    return 0 if all(r["match"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
