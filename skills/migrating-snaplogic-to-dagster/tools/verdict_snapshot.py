"""Regression guard for the converter: a snapshot of each pipeline's snap statuses over a folder of .slp files, and a check that a new run is not worse.

    .venv/bin/python tools/verdict_snapshot.py save  DIR [--out reference/verdict-snapshot.json] [--load PYTHON]
    .venv/bin/python tools/verdict_snapshot.py check DIR [--snapshot reference/verdict-snapshot.json]

DIR defaults to ~/snaplogic-corpus/files (local only, not redistributable); use tests/fixtures for the committed Apache-2.0 files. Entries are keyed by the first 12 hex
characters of the file's sha256, never by file name (names carry repository names the corpus license does not let this repo republish).

Each entry: snap count and the counts of native, native-with-todo, stub and unsupported snaps. `save --load PYTHON` also records whether the whole generated project loads
(`dg list defs`) in that interpreter, which must have dagster, dagster-community-components, dagster-aws, psycopg2 and pymssql.

What a snapshot does NOT show: that any converted snap behaves like SnapLogic (no engine was available). It guards against the converter getting worse, nothing more.
And since the corpus is what the mapper was built from, its numbers are training-set numbers, not held-out ones.

`check` exits 1 on a regression: fewer native snaps, fewer converted (native + native-with-todo) snaps, a changed snap count, or a snapshot pipeline missing from the run.
Improvements and new pipelines are listed, never failing; re-save to accept them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "src"))
DEFAULT_SNAPSHOT = ROOT / "reference" / "verdict-snapshot.json"
DEFAULT_DIR = Path.home() / "snaplogic-corpus" / "files"


def measure(root: Path, load_py: str | None = None) -> dict:
    from snaplogic_to_dagster.convert import convert_files
    files = sorted(root.rglob("*.slp"))
    keys = {f: hashlib.sha256(f.read_bytes()).hexdigest()[:12] for f in files}
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "proj"
        proj = convert_files(files, out)
        by_src = {r.source: r for r in proj.pipelines}
        entries: dict[str, dict] = {}
        for f in files:
            r = by_src.get(str(f))
            entries[keys[f]] = ({"snaps": r.coverage()["snaps"], **r.counts()} if r else {"skipped": True})
        loads = None
        if load_py:
            dg = Path(load_py).parent / "dg"
            p = subprocess.run([str(dg), "list", "defs", "--json"], cwd=out, capture_output=True, text=True,
                               env={"PYTHONPATH": str(out / "src"), "DAGSTER_HOME": td, "PATH": "/usr/bin:/bin"}, timeout=900)
            loads = {"ok": p.returncode == 0, "assets": len(json.loads(p.stdout)["assets"]) if p.returncode == 0 else 0}
        return {"entries": dict(sorted(entries.items())), "total": proj.coverage(), "project_loads": loads,
                "label": "converted and tested against documented behavior only; training-set numbers (the mapper was built from this corpus)"}


def compare(snap: dict, now: dict) -> dict[str, list[str]]:
    res: dict[str, list[str]] = {"regressions": [], "improvements": [], "new": []}
    for k, old in snap["entries"].items():
        cur = now["entries"].get(k)
        if cur is None:
            res["regressions"].append(f"{k}: missing from this run")
            continue
        if old.get("skipped") != cur.get("skipped"):
            res["regressions"].append(f"{k}: skipped {old.get('skipped')} -> {cur.get('skipped')}")
            continue
        if old.get("skipped"):
            continue
        if old["snaps"] != cur["snaps"]:
            res["regressions"].append(f"{k}: snap count {old['snaps']} -> {cur['snaps']}")
        for what, f in (("native", lambda e: e["native"]), ("converted", lambda e: e["native"] + e["native-with-todo"])):
            a, b = f(old), f(cur)
            (res["regressions"] if b < a else res["improvements"] if b > a else []).append(f"{k}: {what} {a} -> {b}") if a != b else None
    res["new"] = sorted(set(now["entries"]) - set(snap["entries"]))
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["save", "check"])
    ap.add_argument("dir", nargs="?", default=str(DEFAULT_DIR))
    ap.add_argument("--out", "--snapshot", dest="snapshot", default=str(DEFAULT_SNAPSHOT))
    ap.add_argument("--load", default=None, help="save only: Python with dagster + registry; also records whether the whole project loads")
    a = ap.parse_args(argv)
    now = measure(Path(a.dir), a.load if a.cmd == "save" else None)
    if a.cmd == "save":
        Path(a.snapshot).write_text(json.dumps(now, indent=1) + "\n", encoding="utf-8")
        t = now["total"]
        print(f"wrote {a.snapshot}: {t['pipelines']} pipelines, {t['snaps']} snaps, {t['native_pct']}% native, {t['converted_pct']}% converted incl. TODO; project loads: {now['project_loads']}")
        return 0
    res = compare(json.loads(Path(a.snapshot).read_text(encoding="utf-8-sig")), now)
    for k in ("regressions", "improvements", "new"):
        for line in res[k]:
            print(f"{k[:-1] if k != 'new' else 'new'}: {line}")
    print(f"{len(now['entries'])} measured; {len(res['regressions'])} regression(s), {len(res['improvements'])} improvement(s), {len(res['new'])} new")
    return 1 if res["regressions"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
