"""Compare two tables the way the corpus comparison does: same field names, same rows as a multiset (order reported
separately), values normalised (Null and "" equal, numbers compared to 9 significant digits, dates as text)."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import pandas as pd


def read_table(path: Path) -> pd.DataFrame:
    s = path.suffix.lower()
    if s == ".parquet":
        return pd.read_parquet(path)
    if s in (".csv", ".txt"):
        return pd.read_csv(path, dtype=str, keep_default_na=False)
    if s in (".xlsx", ".xls", ".xlsm"):
        return pd.read_excel(path, dtype=str)
    if s == ".json":
        return pd.read_json(path)
    if s == ".yxdb":
        from yxdb.yxdb_reader import YxdbReader  # optional: the import-yxdb package
        r = YxdbReader(path=str(path))
        names = [f.name for f in r.list_fields()]
        rows = []
        while r.next():
            rows.append([r.read_index(i) for i in range(len(names))])
        r.close()
        return pd.DataFrame(rows, columns=names)
    raise ValueError(f"cannot read {path.name}: unknown format")


def _norm(v) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    s = str(v).strip()
    if s.lower() in ("nan", "none", "nat", "<na>"):
        return ""
    try:
        f = float(s)
        return f"{f:.9g}"
    except ValueError:
        pass
    if len(s) >= 19 and s[10] in "T " and s[:4].isdigit():  # 2024-01-02 00:00:00 -> 2024-01-02 when the time is midnight
        return s[:10] if s[11:19] == "00:00:00" else s[:19].replace("T", " ")
    return s


def compare(a: pd.DataFrame, b: pd.DataFrame) -> dict:
    """{'verdict': equal | equal-unordered | differs, 'detail': ...} for a (reference) against b (candidate)."""
    ca, cb = [str(c) for c in a.columns], [str(c) for c in b.columns]
    if set(ca) != set(cb):
        return {"verdict": "differs", "detail": f"fields differ: only in reference {sorted(set(ca) - set(cb))}, only in candidate {sorted(set(cb) - set(ca))}"}
    ra = [tuple(_norm(v) for v in row) for row in a[ca].itertuples(index=False, name=None)]
    rb = [tuple(_norm(v) for v in row) for row in b[ca].itertuples(index=False, name=None)]
    if ra == rb:
        return {"verdict": "equal", "detail": f"{len(ra)} rows, {len(ca)} fields" + ("" if ca == cb else " (field order differs)")}
    if Counter(ra) == Counter(rb):
        return {"verdict": "equal-unordered", "detail": f"{len(ra)} rows, row order differs"}
    only_a = list((Counter(ra) - Counter(rb)).elements())[:3]
    only_b = list((Counter(rb) - Counter(ra)).elements())[:3]
    return {"verdict": "differs", "detail": f"{len(ra)} rows against {len(rb)}; first rows only in reference {only_a}; only in candidate {only_b}"}
