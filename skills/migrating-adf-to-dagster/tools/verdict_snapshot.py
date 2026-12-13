"""Regression guard for the converter: a snapshot of each pipeline's result over a folder of factories, and a check that a new run is not worse.

    uv run python tools/verdict_snapshot.py save  DIR [--out reference/verdict-snapshot.json]
    uv run python tools/verdict_snapshot.py check DIR [--snapshot reference/verdict-snapshot.json]

DIR is a folder of factories as `tools/corpus.py` reads them (default for both: tests/fixtures). Each pipeline gets one entry keyed `<factory path>::<pipeline>`:
its class (MECH, JUDG, NONE), its stub and note counts, and its dry-run outcome.

Outcomes (what a result does and does NOT show; no ADF run is available, so nothing here is "equivalent to ADF"):
    ok              the generated code compiled, loaded and ran once with ADF_DRY_RUN=1. NOT observed: any behavior against ADF or a live service.
    fail-activity   an unconditional Fail activity ran and failed, as it does in ADF (the converter and the source agree by construction).
    split           the pipeline became component assets; the gates load them but this check does not run them. NOT observed: execution.
    stub            a stub failed with ADF-CAVEAT: honest and loud, but the work is not done.
    UNEXPECTED      anything else (a converter bug).
Order, best to worst: ok = fail-activity > split > stub > UNEXPECTED. Exit status is 1 on any regression: a worse outcome or class, more stubs or more notes
(a new stated difference), or a snapshot pipeline that is missing from the run. Improvements and new pipelines are listed, never failing; re-save to accept them.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULT_SNAPSHOT = ROOT / "reference" / "verdict-snapshot.json"
DEFAULT_DIR = ROOT / "tests" / "fixtures"
OUTCOME_RANK = {"ok": 3, "fail-activity": 3, "split": 2, "stub": 1, "UNEXPECTED": 0}
CLASS_RANK = {"MECH": 2, "JUDG": 1, "NONE": 0}


def measure(root: Path) -> dict[str, dict]:
    import os
    os.environ["ADF_DRY_RUN"] = "1"
    sys.path.insert(0, str(HERE))
    import corpus                                              # noqa: PLC0415  (tools/corpus.py; it imports the package from src/)
    out: dict[str, dict] = {}
    for n, u in enumerate(corpus.units(root), 1):
        r = corpus.measure(u, 9000 + n)
        for name, rec in r["records"].items():
            out[f"{u.relative_to(root).as_posix()}::{name}"] = {k: rec[k] for k in ("class", "stubs", "notes", "outcome")}
    return out


def compare(snap: dict[str, dict], now: dict[str, dict]) -> dict[str, list[str]]:
    res: dict[str, list[str]] = {"regressions": [], "improvements": [], "new": [], "not measured": []}
    for k, old in snap.items():
        cur = now.get(k)
        if cur is None:
            res["not measured"].append(k)
            continue
        for what, rk, key in (("outcome", OUTCOME_RANK, "outcome"), ("class", CLASS_RANK, "class")):
            a, b = rk.get(old[key], -1), rk.get(cur[key], -1)
            if b < a:
                res["regressions"].append(f"{k}: {what} {old[key]} -> {cur[key]}")
            elif b > a:
                res["improvements"].append(f"{k}: {what} {old[key]} -> {cur[key]}")
        for what in ("stubs", "notes"):
            if cur[what] > old[what]:
                res["regressions"].append(f"{k}: {what} {old[what]} -> {cur[what]}")
            elif cur[what] < old[what]:
                res["improvements"].append(f"{k}: {what} {old[what]} -> {cur[what]}")
    res["new"] = sorted(set(now) - set(snap))
    # a pipeline missing from the run is a failure here: the fixtures are fixed, so a missing one means a crash or a deleted fixture
    res["regressions"] += [f"{k}: missing from this run" for k in res["not measured"]]
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["save", "check"])
    ap.add_argument("dir", nargs="?", default=str(DEFAULT_DIR))
    ap.add_argument("--out", "--snapshot", dest="snapshot", default=str(DEFAULT_SNAPSHOT))
    a = ap.parse_args(argv)
    now = measure(Path(a.dir))
    if a.cmd == "save":
        Path(a.snapshot).write_text(json.dumps(dict(sorted(now.items())), indent=1) + "\n", encoding="utf-8")
        print(f"wrote {a.snapshot}: {len(now)} pipelines")
        return 0
    res = compare(json.loads(Path(a.snapshot).read_text(encoding="utf-8-sig")), now)
    for k in ("regressions", "improvements", "new"):
        for line in res[k]:
            print(f"{k[:-1] if k != 'new' else 'new'}: {line}")
    print(f"{len(now)} measured; {len(res['regressions'])} regression(s), {len(res['improvements'])} improvement(s), {len(res['new'])} new")
    return 1 if res["regressions"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
