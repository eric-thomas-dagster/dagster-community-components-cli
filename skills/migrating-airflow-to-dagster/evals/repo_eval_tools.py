#!/usr/bin/env python3
"""Helpers for .github/workflows/airflow-repo-eval.yml: the migration skill measured on WHOLE public repos (helper modules, plugins and include/ files present).

    python3 repo_eval_tools.py fetch  <manifest> <repos_dir>              download each repo at its pinned commit (codeload tarball) and unpack it, safely
    python3 repo_eval_tools.py list   <manifest> <repos_dir>              print "<dir> <dag_folder>" per fetched repo (for shell loops)
    python3 repo_eval_tools.py merge  <manifest> <per_repo_ir_dir> <out>  one IR from the per-repo IRs: every file path prefixed with the repo's directory;
                                                                          a dag_id another repo already used is renamed <dir>__<dag_id> (counted in `renamed`)
    python3 repo_eval_tools.py counts <ir> <report> <out>                 the measures the results doc uses, from an IR and convert_ir.py's report

Nothing here imports or runs repo code: the tarballs are unpacked with tarfile's "data" filter (no links out, no device files, no absolute paths).
"""

import io
import json
import sys
import tarfile
import time
import urllib.request
from pathlib import Path


def repo_dir(repo: str) -> str:
    return repo.replace("/", "__")


def fetch(manifest: Path, out: Path) -> int:
    m = json.loads(manifest.read_text(encoding="utf-8"))
    out.mkdir(parents=True, exist_ok=True)
    ok = 0
    for r in m["repos"]:
        dst = out / repo_dir(r["repo"])
        if dst.exists():
            ok += 1
            continue
        url = f"https://codeload.github.com/{r['repo']}/tar.gz/{r['sha']}"
        for attempt in range(3):
            try:
                data = urllib.request.urlopen(url, timeout=120).read()
                with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
                    members = []
                    for mem in tf.getmembers():
                        parts = mem.name.split("/", 1)
                        if len(parts) < 2 or not parts[1]:
                            continue
                        mem.name = parts[1]                                   # strip the "<repo>-<sha>/" top folder
                        members.append(mem)
                    tf.extractall(dst, members=members, filter="data")
                ok += 1
                break
            except Exception as e:  # noqa: BLE001
                print(f"{r['repo']}: attempt {attempt + 1}: {type(e).__name__}: {e}"[:200], file=sys.stderr)
                time.sleep(3)
    print(ok, "of", len(m["repos"]), "repos fetched")
    return 0


def listing(manifest: Path, repos: Path) -> int:
    for r in json.loads(manifest.read_text(encoding="utf-8"))["repos"]:
        d = repos / repo_dir(r["repo"])
        if (d / r["dag_folder"]).is_dir():
            print(repo_dir(r["repo"]), r["dag_folder"])
    return 0


def merge(manifest: Path, per_repo: Path, out: Path) -> int:
    merged: dict = {"dags": [], "needs_execution": [], "import_errors": {}, "source_files": {}, "renamed": [], "repos_read": 0}
    seen: set[str] = set()
    for r in json.loads(manifest.read_text(encoding="utf-8"))["repos"]:
        d = repo_dir(r["repo"])
        p = per_repo / f"{d}.json"
        if not p.exists():
            continue
        ir = json.loads(p.read_text(encoding="utf-8"))
        merged["repos_read"] += 1
        for k in ("airflow_version", "package_versions", "dataset_keys"):
            if ir.get(k) and not merged.get(k):
                merged[k] = ir[k]
        if ir.get("package_versions"):
            merged.setdefault("package_versions", {}).update(ir["package_versions"])
        for dag in ir.get("dags", []):
            dag = dict(dag)
            dag["file"] = f"{d}/{dag.get('file')}"
            if dag["dag_id"] in seen:
                merged["renamed"].append(dag["dag_id"])
                dag["dag_id"] = f"{d}__{dag['dag_id']}"
            seen.add(dag["dag_id"])
            merged["dags"].append(dag)
        for n in ir.get("needs_execution", []):
            merged["needs_execution"].append({**n, "file": f"{d}/{n.get('file')}"})
        merged["import_errors"].update({f"{d}/{k}": v for k, v in (ir.get("import_errors") or {}).items()})
        merged["source_files"].update(ir.get("source_files") or {})
    out.write_text(json.dumps(merged, indent=1, default=str) + "\n", encoding="utf-8")
    print(f"{merged['repos_read']} repos, {len(merged['dags'])} DAGs ({len(merged['renamed'])} renamed for a dag_id another repo used), "
          f"{len(merged['needs_execution'])} left to execution, {len(merged['import_errors'])} import errors")
    return 0


def counts(ir_p: Path, report_p: Path, out: Path) -> int:
    ir = {d["dag_id"]: d for d in json.loads(ir_p.read_text(encoding="utf-8"))["dags"]}
    rep = json.loads(report_p.read_text(encoding="utf-8"))["dags"]
    conv = [k for k, v in rep.items() if v.get("status") == "converted" and k in ir]
    stubs = {k: sum(1 for c in rep[k].get("caveats", []) if c.get("kind") == "stub") for k in conv}
    tasks = {k: len(ir[k]["tasks"]) for k in conv}
    raw = json.loads(ir_p.read_text(encoding="utf-8"))
    total = {"dags_read": len(ir), "left_to_execution": len(raw.get("needs_execution", [])), "files_not_importable": len(raw.get("import_errors", {})),
             "converted": len(conv), "converted_no_stub": sum(1 for k in conv if not stubs[k]), "tasks_in_converted": sum(tasks.values()),
             "stub_tasks_in_converted": sum(stubs.values()), "runnable_tasks_in_converted": sum(tasks.values()) - sum(stubs.values()),
             "as_components": sum(1 for k in conv if rep[k].get("output") == "components")}
    out.write_text(json.dumps({"total": total}, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(total))
    return 0


def by_repo(ir_p: Path, report_p: Path, out: Path, runs_p: Path | None = None) -> int:
    """Per-repo view of a merged whole-repo eval (DAG files are `<repo dir>/<path>`): how many repos convert at all, convert with no stub, and, with
    run_converted.py's runs.json, have at least one converted DAG whose fake run succeeded. One large repo cannot carry the totals here."""
    raw = json.loads(ir_p.read_text(encoding="utf-8"))
    rep = json.loads(report_p.read_text(encoding="utf-8"))["dags"]
    runs = json.loads(runs_p.read_text(encoding="utf-8"))["dags"] if runs_p and runs_p.exists() else None
    repo_of = {d["dag_id"]: str(d.get("file") or "").replace("\\", "/").split("/")[0] for d in raw["dags"]}
    rows: dict[str, dict] = {}
    for dag_id, rp in repo_of.items():
        r = rows.setdefault(rp, {"dags": 0, "converted": 0, "converted_no_stub": 0, "ran_clean": 0, "ran": 0})
        r["dags"] += 1
        v = rep.get(dag_id) or {}
        if v.get("status") == "converted":
            r["converted"] += 1
            r["converted_no_stub"] += not any(c.get("kind") == "stub" for c in v.get("caveats", []))
        if runs is not None and dag_id in runs:
            r["ran"] += 1
            r["ran_clean"] += runs[dag_id].get("run_state") == "success" and not any(t.get("verdict") == "failed" for t in runs[dag_id].get("tasks", []))
    for n in raw.get("needs_execution", []):
        rows.setdefault(str(n.get("file") or "").replace("\\", "/").split("/")[0], {"dags": 0, "converted": 0, "converted_no_stub": 0, "ran_clean": 0, "ran": 0})
    vals = list(rows.values())
    summary = {"repos": len(vals), "repos_with_a_dag_read": sum(1 for r in vals if r["dags"]), "repos_with_a_converted_dag": sum(1 for r in vals if r["converted"]),
               "repos_all_read_dags_converted": sum(1 for r in vals if r["dags"] and r["converted"] == r["dags"]),
               "repos_with_a_dag_converted_no_stub": sum(1 for r in vals if r["converted_no_stub"]),
               "median_share_converted": _median([r["converted"] / r["dags"] for r in vals if r["dags"]]),
               "largest_repo_share_of_dags": round(max((r["dags"] for r in vals), default=0) / max(1, sum(r["dags"] for r in vals)), 3)}
    if runs is not None:
        summary |= {"repos_with_a_dag_run_clean": sum(1 for r in vals if r["ran_clean"]), "repos_run": sum(1 for r in vals if r["ran"])}
    out.write_text(json.dumps({"summary": summary, "repos": dict(sorted(rows.items()))}, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(summary))
    return 0


def _median(xs: list[float]) -> float | None:
    xs = sorted(xs)
    return round((xs[len(xs) // 2] + xs[(len(xs) - 1) // 2]) / 2, 3) if xs else None


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    raise SystemExit({"fetch": fetch, "list": listing, "merge": merge, "counts": counts, "by-repo": by_repo}[cmd](*map(Path, args)))
