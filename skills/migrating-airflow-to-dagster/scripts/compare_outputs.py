#!/usr/bin/env python3
"""Compare what the Airflow DAG and its Dagster conversion wrote, table by table, READ-ONLY and on non-production data only.

Both sides ran the same logical date against non-prod targets (Airflow on its dev/staging deployment, Dagster through `safe_validate.py --level staging`), each writing to its own
schema or database. This tool reads both and reports, per table pair: row count, per-column non-null count, distinct count, and min / max / sum for numeric columns (computed in the
database), then an order-independent comparison of up to --sample rows ordered by --key. It never writes: only SELECT statements are issued, inside a transaction that is rolled back,
and the connection is opened read-only where the dialect supports it.

    python3 compare_outputs.py --env-file .env.compare --left AIRFLOW_OUT_URL --right DAGSTER_OUT_URL \\
        --table analytics.orders_daily=analytics_dagster.orders_daily --where "ds = '2024-06-01'" --key id [--sample 1000] [--tolerance 1e-9] [--out compare.json]

--left / --right are the NAMES of variables (SQLAlchemy URLs) in --env-file; values are never printed. Both URLs are checked by prod_guard.py first: a production or unknown host is
refused (`--confirm-production HOST` only after the user approved it in chat; even then this tool only reads). --where is one filter applied to both sides (a partition or a sample:
`ds = '2024-06-01'`, `region IN ('us','eu')`); statements, comments, write keywords and sub-selects are refused in it (a value inside a string literal is fine).

Exit codes: 0 every table pair matches; 1 a difference; 3 refused by the production guard; 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import prod_guard as PG  # noqa: E402

FORBIDDEN = re.compile(r";|--|/\*|\b(insert|update|delete|merge|drop|alter|create|truncate|grant|revoke|copy|call|exec|execute|vacuum|optimize|set)\b", re.I)
NO_SUBQUERY = re.compile(r"\b(select|union|with|into|intersect|except|pragma|attach|pg_\w+|lo_\w+|dblink\w*|load_extension|xp_\w+)\b", re.I)
LITERAL = re.compile(r"'(?:[^']|'')*'")
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*(\.[A-Za-z_][A-Za-z0-9_$]*){0,2}$")


def where_problem(where: str | None) -> str | None:
    """Why `where` is not a plain filter expression, or None. String literals are set aside first (`region = 'a;b'` is fine); what is left must have balanced quotes and parentheses,
    no statement separator or comment, no write keyword and no sub-select (`--where` is one filter, it cannot read another table). The text is still SQL: it is the tool's one free-form input,
    and the read-only connection and rolled-back transaction are what keep a filter that slips through from changing anything."""
    if not where:
        return None
    rest = LITERAL.sub("''", where)
    if "'" in rest.replace("''", ""):
        return "an unbalanced string literal"
    if rest.count("(") != rest.count(")"):
        return "unbalanced parentheses"
    m = FORBIDDEN.search(rest) or NO_SUBQUERY.search(rest)
    return f"`{m.group(0)}` is not allowed (no statements, comments, write keywords or sub-selects)" if m else None


def _where_clause(where: str | None) -> str:
    bad = where_problem(where)
    if bad:
        raise ValueError(f"--where refused: {bad}")
    return f" WHERE {where}" if where else ""


def q(engine, ident: str) -> str:
    prep = engine.dialect.identifier_preparer
    return ".".join(prep.quote(p) for p in ident.split("."))


def read_only_conn(engine):
    conn = engine.connect()
    if engine.dialect.name == "postgresql":
        conn = conn.execution_options(postgresql_readonly=True)
    elif engine.dialect.name == "sqlite":
        conn.exec_driver_sql("PRAGMA query_only = ON")         # connection-level; end the transaction the PRAGMA autobegan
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


def profile(engine, conn, table: str, where: str | None, cols: list[tuple[str, bool]]) -> dict[str, Any]:
    import sqlalchemy as sa
    parts = ["COUNT(*)"]
    for c, num in cols:
        qc = engine.dialect.identifier_preparer.quote(c)
        parts += [f"COUNT({qc})", f"COUNT(DISTINCT {qc})"]
        if num:
            parts += [f"MIN({qc})", f"MAX({qc})", f"SUM({qc})"]
    sql = f"SELECT {', '.join(parts)} FROM {q(engine, table)}" + _where_clause(where)
    row = list(conn.execute(sa.text(sql)).one())
    out: dict[str, Any] = {"rows": row.pop(0), "columns": {}}
    for c, num in cols:
        d = {"non_null": row.pop(0), "distinct": row.pop(0)}
        if num:
            d.update({"min": _num(row.pop(0)), "max": _num(row.pop(0)), "sum": _num(row.pop(0))})
        out["columns"][c] = d
    return out


def sample(engine, conn, table: str, where: str | None, key: list[str], cols: list[str], n: int) -> list[tuple]:
    import sqlalchemy as sa
    prep = engine.dialect.identifier_preparer
    sel = ", ".join(prep.quote(c) for c in cols)
    order = ", ".join(prep.quote(k) for k in key)
    sql = f"SELECT {sel} FROM {q(engine, table)}" + _where_clause(where) + f" ORDER BY {order} LIMIT {int(n)}"
    return [tuple(_num(v) for v in r) for r in conn.execute(sa.text(sql))]


def _num(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    return v


def same(a: Any, b: Any, tol: float) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return math.isclose(float(a), float(b), rel_tol=tol, abs_tol=tol)
    return a == b


def compare_pair(le, re_, lt: str, rt: str, where: str | None, key: list[str], n: int, tol: float) -> dict[str, Any]:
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
    ap.add_argument("--where", help="one filter for both sides (the logical date's partition, or a sample)")
    ap.add_argument("--key", default="", help="comma-separated key columns for the row sample")
    ap.add_argument("--sample", type=int, default=1000, help="rows compared one by one, ordered by --key (0: aggregates only)")
    ap.add_argument("--tolerance", type=float, default=1e-9, help="relative and absolute tolerance for numbers")
    ap.add_argument("--policy")
    ap.add_argument("--confirm-production", action="append", default=[], metavar="HOST")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    bad = where_problem(a.where)
    if bad:
        print(f"compare_outputs: --where may only be a filter expression: {bad}.", file=sys.stderr)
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
    vs = PG.classify_env({a.left + "_URL" if not a.left.upper().endswith(("URL", "URI")) else a.left: env[a.left],
                          a.right + "_URL" if not a.right.upper().endswith(("URL", "URI")) else a.right: env[a.right]}, pol)
    PG.apply_confirmations(vs, a.confirm_production)
    PG.print_verdicts(vs)
    rc = PG.decide(vs, "output comparison")
    if rc:
        return rc
    import sqlalchemy as sa
    le, re_ = sa.create_engine(env[a.left]), sa.create_engine(env[a.right])
    key = [k.strip() for k in a.key.split(",") if k.strip()]
    results = [compare_pair(le, re_, lt, rt, a.where, key, a.sample, a.tolerance) for lt, rt in pairs]
    for r in results:
        print(f"{'MATCH' if r['match'] else 'DIFF '} {r['left']} vs {r['right']}: rows {r['rows']['left']} / {r['rows']['right']}" + (f", {r.get('sampled', 0)} rows sampled" if key else ""))
        for d in r["diffs"]:
            print(f"    {d}")
    if a.out:
        Path(a.out).write_text(json.dumps({"where": a.where, "results": results}, indent=2, default=str))
    return 0 if all(r["match"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
