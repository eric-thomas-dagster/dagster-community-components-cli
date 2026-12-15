"""Load a Dagster project's definitions and list or materialize assets. Run as a script with the project's own Python
(it imports only dagster and pandas, never the skill), so the gates see the project as `dg` would.

    python runner.py list --src <project>/src --pkg <pkg>
    python runner.py run  --src <project>/src --pkg <pkg> --data-dir D --dump OUT [--assets a,b]

`list` prints {"assets": {key: [upstream keys]}, "sensors": [...], "jobs": [...]}. `run` executes the selected assets
(default: all) in process with ALTERYX_DATA_DIR=D and prints {key: {"status", "error", "rows", "columns", "file"}}; each
DataFrame value is written to OUT/<key>.parquet (others as .json when they serialise) for the equivalence comparison.
"""
import argparse
import importlib
import json
import os
import sys
import traceback


def _defs(src, pkg):
    sys.path.insert(0, src)
    mod = importlib.import_module(f"{pkg}.definitions")
    d = mod.defs
    return d() if callable(d) else d


def _key(k):
    return "/".join(k.path)


def cmd_list(a):
    defs = _defs(a.src, a.pkg)
    out = {"assets": {}, "sensors": [], "jobs": []}
    for s in defs.resolve_all_asset_specs():
        out["assets"][_key(s.key)] = sorted(_key(d.asset_key) for d in s.deps)
    out["sensors"] = sorted(s.name for s in (defs.sensors or []))
    out["jobs"] = sorted(getattr(j, "name", str(j)) for j in (defs.jobs or []))
    print("RUNNER_JSON " + json.dumps(out))


def cmd_run(a):
    import dagster as dg
    import pandas as pd
    os.environ["ALTERYX_DATA_DIR"] = a.data_dir
    defs = _defs(a.src, a.pkg)
    job = defs.resolve_implicit_global_asset_job_def()
    sel = [s for s in (a.assets or "").split(",") if s]
    if sel:
        job = job.get_subset(asset_selection={dg.AssetKey(k.split("/")) for k in sel})
    r = job.execute_in_process(instance=dg.DagsterInstance.ephemeral(), raise_on_error=False)
    res = {}
    os.makedirs(a.dump, exist_ok=True)
    for ev in r.all_events:
        if ev.event_type_value == "STEP_FAILURE":
            err = ev.event_specific_data.error
            msg = (err.cause or err).message if err else "?"
            res.setdefault("__failures__", []).append({"step": ev.step_key, "error": (msg or "").strip().splitlines()[-1:] or ["?"]})
    keys = sel or [_key(s.key) for s in defs.resolve_all_asset_specs()]
    for k in keys:
        rec = {"status": "not materialized"}
        try:
            v = r.asset_value(dg.AssetKey(k.split("/")))
            rec["status"] = "ok"
            safe = k.replace("/", "__")
            if isinstance(v, pd.DataFrame):
                rec.update(rows=len(v), columns=[str(c) for c in v.columns])
                path = os.path.join(a.dump, safe + ".parquet")
                v.astype(str).where(v.notna(), None).to_parquet(path, index=False)
                rec["file"] = path
            else:
                try:
                    path = os.path.join(a.dump, safe + ".json")
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(v, f, default=str)
                    rec["file"] = path
                except (TypeError, ValueError):
                    pass
        except Exception as e:  # noqa: BLE001 - no value: the step failed or was skipped
            rec["error"] = "".join(traceback.format_exception_only(e)).strip()[-300:]
        res[k] = rec
    print("RUNNER_JSON " + json.dumps(res, default=str))


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("list", "run"):
        s = sub.add_parser(name)
        s.add_argument("--src", required=True)
        s.add_argument("--pkg", required=True)
        if name == "run":
            s.add_argument("--data-dir", required=True)
            s.add_argument("--dump", required=True)
            s.add_argument("--assets", default="")
    a = p.parse_args()
    (cmd_list if a.cmd == "list" else cmd_run)(a)


if __name__ == "__main__":
    main()
