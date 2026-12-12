#!/usr/bin/env python3
"""Helpers for .github/workflows/airflow-repo-eval.yml: the migration skill measured on WHOLE public repos (helper modules, plugins and include/ files present).

    python3 repo_eval_tools.py fetch  <manifest> <repos_dir>              download each repo at its pinned commit (codeload tarball) and unpack it, safely
    python3 repo_eval_tools.py list   <manifest> <repos_dir>              print "<dir> <dag_folder>" per fetched repo (for shell loops)
    python3 repo_eval_tools.py merge  <manifest> <per_repo_ir_dir> <out>  one IR from the per-repo IRs: every file path prefixed with the repo's directory;
                                                                          a dag_id another repo already used is renamed <dir>__<dag_id> (counted in `renamed`)
    python3 repo_eval_tools.py counts <ir> <report> <out>                 the measures the results doc uses, from an IR and convert_ir.py's report

Nothing here imports or runs repo code: the tarballs are unpacked with tarfile's "data" filter (no links out, no device files, no absolute paths).
"""
from __future__ import annotations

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
    m = json.loads(manifest.read_text())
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
    for r in json.loads(manifest.read_text())["repos"]:
        d = repos / repo_dir(r["repo"])
        if (d / r["dag_folder"]).is_dir():
            print(repo_dir(r["repo"]), r["dag_folder"])
    return 0


def merge(manifest: Path, per_repo: Path, out: Path) -> int:
    merged: dict = {"dags": [], "needs_execution": [], "import_errors": {}, "source_files": {}, "renamed": [], "repos_read": 0}
    seen: set[str] = set()
    for r in json.loads(manifest.read_text())["repos"]:
        d = repo_dir(r["repo"])
        p = per_repo / f"{d}.json"
        if not p.exists():
            continue
        ir = json.loads(p.read_text())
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
    out.write_text(json.dumps(merged, indent=1, default=str) + "\n")
    print(f"{merged['repos_read']} repos, {len(merged['dags'])} DAGs ({len(merged['renamed'])} renamed for a dag_id another repo used), "
          f"{len(merged['needs_execution'])} left to execution, {len(merged['import_errors'])} import errors")
    return 0


def counts(ir_p: Path, report_p: Path, out: Path) -> int:
    ir = {d["dag_id"]: d for d in json.loads(ir_p.read_text())["dags"]}
    rep = json.loads(report_p.read_text())["dags"]
    conv = [k for k, v in rep.items() if v.get("status") == "converted" and k in ir]
    stubs = {k: sum(1 for c in rep[k].get("caveats", []) if c.get("kind") == "stub") for k in conv}
    tasks = {k: len(ir[k]["tasks"]) for k in conv}
    raw = json.loads(ir_p.read_text())
    total = {"dags_read": len(ir), "left_to_execution": len(raw.get("needs_execution", [])), "files_not_importable": len(raw.get("import_errors", {})),
             "converted": len(conv), "converted_no_stub": sum(1 for k in conv if not stubs[k]), "tasks_in_converted": sum(tasks.values()),
             "stub_tasks_in_converted": sum(stubs.values()), "runnable_tasks_in_converted": sum(tasks.values()) - sum(stubs.values()),
             "as_components": sum(1 for k in conv if rep[k].get("output") == "components")}
    out.write_text(json.dumps({"total": total}, indent=1) + "\n")
    print(json.dumps(total))
    return 0


if __name__ == "__main__":
    cmd, *args = sys.argv[1:]
    raise SystemExit({"fetch": fetch, "list": listing, "merge": merge, "counts": counts}[cmd](*map(Path, args)))
