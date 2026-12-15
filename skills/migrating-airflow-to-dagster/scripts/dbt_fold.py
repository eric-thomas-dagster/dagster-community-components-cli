"""Fold a chain of `dbt <command>` BashOperator tasks of one DAG into ONE `dagster_dbt.DbtProjectComponent` (components output).

    `cd /opt/dbt/acme && dbt deps` >> `... dbt run --select tag:nightly` >> `... dbt test --select tag:nightly`
        -> one DbtProjectComponent over the project, `select: tag:nightly`, `cli_args: ["build"]`: every selected model, seed and snapshot is an
           asset, and every dbt test is an asset check on the model it tests. `dbt deps` is not a step (run it when the image is built).

Without the folding each dbt task is one `dbt_command_asset` (one opaque asset per command line). The folding needs the project's parsed manifest
(`target/manifest.json`), because the assets after the dbt tasks must depend on real dbt asset keys: the converter reads the manifest from the
project directory the command names, or from the local copy given with `--dbt-project OLD=NEW`. With no manifest the tasks stay `dbt_command_asset`
and the report says how to get the folded form.

What folds: tasks of one DAG whose command lines all parse (dbt_shell.py), name the same project, profiles directory and target, have no `--vars`,
`--full-refresh`, other flags or templates, use only deps / seed / run / test / build / snapshot, select the same nodes (or nothing), and form one chain
with no other task between them. `--select` values understood: node names, `tag:<t>`, `path:<p>` / a path, joined by spaces (a union), and nothing
(the whole project). Anything else keeps the per-task components.
"""
import json
import posixpath
from pathlib import Path
from typing import Any

import cosmos_ops as K
import dbt_shell as DBT

FOLD_COMMANDS = {"deps", "seed", "run", "test", "build", "snapshot"}
PROJECTS: dict[str, str] = {}          # project dir as the DAG names it -> local copy (`--dbt-project OLD=NEW`)


def _local(project_dir: str) -> Path | None:
    for old, new in sorted(PROJECTS.items(), key=lambda kv: -len(kv[0])):
        if project_dir == old or project_dir.startswith(old.rstrip("/") + "/"):
            return Path(new) / posixpath.relpath(project_dir, old)
    p = Path(project_dir)
    return p if p.exists() else None


def _select(manifest: dict[str, Any], select: str | None) -> list[str] | None:
    """unique ids of the selected models, seeds and snapshots, or None when the selector is one this module does not evaluate."""
    nodes = {u: n for u, n in manifest.get("nodes", {}).items() if n.get("resource_type") in ("model", "seed", "snapshot")}
    if not select:
        return sorted(nodes)
    out: set[str] = set()
    for term in select.split():
        if any(c in term for c in "+@*,") or term.startswith(("config:", "source:", "exposure:", "state:", "result:", "test_type:", "package:", "fqn:", "resource_type:")):
            return None
        if term.startswith("tag:"):
            out |= {u for u, n in nodes.items() if term[4:] in (n.get("tags") or [])}
        elif term.startswith("path:") or "/" in term:
            p = term[5:] if term.startswith("path:") else term
            out |= {u for u, n in nodes.items() if str(n.get("original_file_path") or "").startswith(p.rstrip("/"))}
        else:
            out |= {u for u, n in nodes.items() if n.get("name") == term}
    return sorted(out)


def plan(dag: dict[str, Any], tasks: dict[str, dict[str, Any]], eff_up, eff_down) -> tuple[dict[str, Any] | None, str]:
    """(fold, '') or (None, why not). `eff_up(tid)` / `eff_down(tid)`: the task's upstream / downstream task ids (empty tasks already elided)."""
    calls: dict[str, DBT.DbtCall] = {}
    for tid, t in tasks.items():
        if (t.get("orig_type") or t["type"]) != "BashOperator":
            continue
        tf, a = t.get("template_fields") or {}, t.get("args") or {}
        cmd = (t.get("template_files") or {}).get("bash_command") or tf.get("bash_command") or a.get("bash_command")
        if not isinstance(cmd, str) or not DBT.DBT_LINE.search(cmd):
            continue
        try:
            call = DBT.parse(cmd, a.get("cwd") if isinstance(a.get("cwd"), str) else None)
        except DBT.Unparsed as e:
            return None, f"{tid}: {e}"
        if call is not None:
            calls[tid] = call
    if not calls:
        return None, ""
    if len(calls) < 2 and not any(c.command in ("build",) for c in calls.values()):
        return None, "a single dbt command (one dbt_command_asset is the same thing)"
    first = next(iter(calls.values()))
    for tid, c in calls.items():
        if c.command not in FOLD_COMMANDS:
            return None, f"{tid}: `dbt {c.command}` is not folded"
        if (c.project_dir, c.profiles_dir) != (first.project_dir, first.profiles_dir):
            return None, f"{tid}: another project or profiles directory"
        if c.vars or c.full_refresh or c.extra_args or c.cwd or any(DBT.has_jinja(v) for v in (c.select, c.exclude, c.project_dir, c.profiles_dir, c.target)):
            return None, f"{tid}: --vars, --full-refresh, another flag or a template"
        if tasks[tid].get("depends_on_past") or tasks[tid].get("wait_for_downstream"):
            return None, f"{tid}: depends_on_past (a DbtProjectComponent has no depends_on_past; each dbt task stays one dbt_command_asset, which has it on a partitioned DAG)"
        if (tasks[tid].get("retries") or 0) != (tasks[next(iter(calls))].get("retries") or 0) or tasks[tid].get("trigger_rule", "all_success") != "all_success":
            return None, f"{tid}: its retries or trigger rule differ from the other dbt tasks"
    targets = {c.target for c in calls.values() if c.command != "deps" and c.target}
    if len(targets) > 1:
        return None, f"the dbt tasks run on different targets {sorted(targets)}"
    target = next(iter(targets)) if targets else None
    default_target = [t for t, c in calls.items() if c.command != "deps" and not c.target] if target else []
    sels = {(c.select, c.exclude) for c in calls.values() if c.command != "deps"}
    if len(sels) > 1:
        return None, "the dbt tasks select different nodes: " + "; ".join(sorted(str(s) for s in sels))
    select, exclude = next(iter(sels)) if sels else (None, None)
    members = set(calls)
    for tid in members:                                              # one chain: no outside task between two dbt tasks
        ups_in = [u for u in eff_up(tid) if u in members]
        downs_in = [d for d in eff_down(tid) if d in members]
        if len(ups_in) > 1 or len(downs_in) > 1:
            return None, "the dbt tasks are not one chain"
    stack, seen = [d for m in members for d in eff_down(m) if d not in members], set()
    while stack:
        x = stack.pop()
        if x in seen:
            continue
        seen.add(x)
        if x in members:
            return None, f"a task that is not dbt ({x!r} is reached through one) runs between two dbt tasks"
        stack += list(eff_down(x))
    local = _local(first.project_dir)
    if local is None or not (local / "dbt_project.yml").exists():
        return None, (f"the dbt project {first.project_dir} is not on this machine: copy it here and pass `--dbt-project {first.project_dir}=<local copy>` "
                      "(with `target/manifest.json` from `dbt parse`) to get one DbtProjectComponent with per-model assets and tests as asset checks")
    mf = local / "target" / "manifest.json"
    if not mf.exists():
        return None, f"{local} has no target/manifest.json: run `dbt parse` there, then convert again, to get one DbtProjectComponent"
    manifest = json.loads(mf.read_text(encoding="utf-8"))
    selected = _select(manifest, select)
    if selected is None:
        return None, f"the selector {select!r} is not one the converter evaluates (node names, tag:, path:)"
    if exclude:
        ex = set(_select(manifest, exclude) or [])
        selected = [u for u in selected if u not in ex]
    if not selected:
        return None, f"the selector {select!r} selects no model, seed or snapshot in the manifest"
    nodes = manifest["nodes"]
    child = {u: [c for c in selected if u in (nodes[c].get("depends_on") or {}).get("nodes", [])] for u in selected}
    leaves = [u for u in selected if not child[u]]
    roots = [u for u in selected if not any(p in selected for p in (nodes[u].get("depends_on") or {}).get("nodes", []))]
    commands = [calls[t].command for t in calls]
    cli = ["build"] if ("test" in commands or "build" in commands) else ["run"] if commands and set(commands) <= {"deps", "run"} else ["build"]
    pname = K.project_name(first.project_dir)
    order = [t for t in tasks if t in members]
    return {"members": order, "first": order[0], "last": order[-1], "project_dir": first.project_dir, "local": str(local), "project": pname,
            "select": select or "", "exclude": exclude or "", "target": target, "default_target": default_target, "cli": cli, "commands": commands,
            "keys": [K.node_key(u)[0] for u in selected if K.node_key(u)], "leaf_keys": [K.node_key(u)[0] for u in leaves if K.node_key(u)],
            "roots": roots, "nodes": [{"unique_id": u, "depends_on": (nodes[u].get("depends_on") or {}).get("nodes", [])} for u in selected]}, ""


def component_doc(f: dict[str, Any], dag_id: str, ext_keys: list[str], dbt_dir: str = "dbt") -> str:
    """The `defs.yaml` document of the folded dbt tasks (cosmos_ops.component_yaml, which the Cosmos conversion writes)."""
    c = {"dbt_dir": dbt_dir, "project": f["project"], "profile": {"profile": None, "target": f["target"], "profiles_dir": None},
         "select": f["select"], "exclude": f["exclude"], "selector": None, "cli_args": f["cli"], "dag_id": dag_id, "prefix": None,
         "dir": f"{K.safe(dag_id)}_dbt", "pool": None, "nodes": f["nodes"], "roots": f["roots"]}
    text = K.component_yaml(c, [k.split("/") for k in ext_keys])
    return text.replace("# Converted from Cosmos by convert_ir.py (cosmos_ops.py).", f"# Converted by convert_ir.py (dbt_fold.py) from the dbt tasks {', '.join(f['members'])} of DAG {dag_id}.")


def caveat(f: dict[str, Any], dbt_dir: str = "dbt") -> str:
    folded = ", ".join(f"`{t}` (dbt {c})" for t, c in zip(f["members"], f["commands"]))
    return (f"the dbt tasks {folded} are ONE dagster_dbt.DbtProjectComponent (`dbt {' '.join(f['cli'])}`"
            + (f" --select {f['select']}" if f["select"] else "") + (f" --exclude {f['exclude']}" if f["exclude"] else "")
            + f"): {len(f['keys'])} dbt models, seeds and snapshots are assets and each dbt test is an asset check on its model. "
            + ("`dbt build` runs each model's tests right after it (Airflow ran every model, then every test), so a failing test stops the models downstream of it. " if "test" in f["commands"] else "")
            + ("`dbt deps` is not a step: run it when the code location's image is built (install_deps: false). " if "deps" in f["commands"] else "")
            + f"Copy the dbt project {f['project_dir']} to `{dbt_dir}/{f['project']}` beside the package (the converter read it at {f['local']}); "
            + (f"{', '.join(f['default_target'])} ran on the profile's default target in Airflow and now run on `{f['target']}` with the rest. " if f.get("default_target") else "")
            + "the run states of the Airflow dbt tasks map to this one component's assets")
