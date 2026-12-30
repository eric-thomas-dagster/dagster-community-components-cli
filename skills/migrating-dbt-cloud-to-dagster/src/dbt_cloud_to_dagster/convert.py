"""Plan and write the Dagster project that orchestrates dbt Core in place of a dbt Cloud account.

dbt Core does the work; Dagster orchestrates it. Per dbt Cloud project: one `DbtCloudProjectComponent` (a thin subclass of
`dagster_dbt.DbtProjectComponent`: models, seeds and snapshots are assets, tests are asset checks). Per dbt Cloud job: a registry
`asset_job` over the nodes its steps select (resolved by dbt's own selector against the project's manifest), a registry
`cron_schedule` when it ran on a schedule, a registry `event_automation` run-status sensor when it ran after another job
(or, with `--chaining eager`, an `automation_condition_applicator` rule), a registry `dbt_command_asset` per `run-operation` step,
and registry `freshness_check`s for the sources it checked with `dbt source freshness`. Everything is created STOPPED.
Every behavior that differs from dbt Cloud is recorded per job (report.py writes MIGRATION.md from it).
"""

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

from . import profiles as prof
from .loader import RUN_STATUS
from .selection import ASSET_TYPES, KEY_RULE, Resolver
from .steps import Step, parse_steps

REGISTRY_MIN = "0.10.328"
DAGSTER_STATUS = {10: "SUCCESS", 20: "FAILURE", 30: "CANCELED"}
DBT_CLOUD_AUTO_ENV = ("DBT_CLOUD_PROJECT_ID", "DBT_CLOUD_JOB_ID", "DBT_CLOUD_ENVIRONMENT_ID", "DBT_CLOUD_ACCOUNT_ID")
DBT_CLOUD_RUNTIME_ENV = ("DBT_CLOUD_RUN_ID", "DBT_CLOUD_RUN_REASON", "DBT_CLOUD_RUN_REASON_CATEGORY", "DBT_CLOUD_PR_ID", "DBT_CLOUD_GIT_SHA",
                         "DBT_CLOUD_GIT_BRANCH", "DBT_CLOUD_ENVIRONMENT_TYPE", "DBT_CLOUD_INVOCATION_CONTEXT")
COPY_IGNORE = shutil.ignore_patterns("target", "dbt_packages", "dbt_modules", "logs", ".git", ".user.yml", "*.duckdb", "*.duckdb.wal",
                                     "__pycache__", ".venv")

slug = prof.slug


def diff(code: str, severity: str, text: str) -> dict[str, str]:
    """severity: `same` (equivalent, stated for the record), `changed` (works, behaves differently), `lost` (no Dagster equivalent)."""
    return {"code": code, "severity": severity, "text": text}


# ---------------------------------------------------------------------------------------------------------------------
# environments and projects
# ---------------------------------------------------------------------------------------------------------------------
def deployment_envs(export: dict[str, Any], project_id: int) -> list[dict[str, Any]]:
    return [e for e in export["environments"].values() if e["project_id"] == project_id and e["type"] == "deployment"]


def primary_env(export: dict[str, Any], project_id: int, chosen: int | None = None) -> dict[str, Any] | None:
    envs = deployment_envs(export, project_id)
    if chosen is not None:
        return next((e for e in envs if e["id"] == chosen), None)
    return (next((e for e in envs if e.get("deployment_type") == "production"), None) or (envs[0] if len(envs) == 1 else None)
            or next((e for e in envs if str((e.get("credentials") or {}).get("target_name") or "").lower().startswith("prod")), None)
            or (sorted(envs, key=lambda e: e["id"])[0] if envs else None))


def read_profile_name(dbt_dir: Path | None, fallback: str) -> str:
    if dbt_dir and (dbt_dir / "dbt_project.yml").is_file():
        try:
            d = yaml.safe_load((dbt_dir / "dbt_project.yml").read_text(encoding="utf-8")) or {}
            return str(d.get("profile") or fallback)
        except yaml.YAMLError:
            pass
    return fallback


def mesh_projects(dbt_dir: Path | None) -> list[str]:
    """Cross-project refs (dbt Mesh): `projects:` in dependencies.yml."""
    f = dbt_dir / "dependencies.yml" if dbt_dir else None
    if not f or not f.is_file():
        return []
    d = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    return [p.get("name") for p in d.get("projects") or [] if isinstance(p, dict)]


def dbt_project_name(dbt_dir: Path | None) -> str | None:
    f = dbt_dir / "dbt_project.yml" if dbt_dir else None
    if not f or not f.is_file():
        return None
    return (yaml.safe_load(f.read_text(encoding="utf-8")) or {}).get("name")


def linked_projects(dirs: dict[int, Path], manifests: dict[int, str]) -> tuple[dict[int, list[str]], dict[int, list[str]], dict[str, int]]:
    """({project id: dbt projects its refs reach, each after the ones it reads itself}, {project id: the ones that are missing},
    {dbt project name: project id})."""
    by_name = {n: pid for pid, d in dirs.items() if (n := dbt_project_name(d))}
    for pid, m in manifests.items():
        n = (json.loads(Path(m).read_text(encoding="utf-8")).get("metadata") or {}).get("project_name")
        if n:
            by_name.setdefault(n, pid)
    order: dict[int, list[str]] = {}
    missing: dict[int, list[str]] = {}
    for pid, d in dirs.items():
        seen: list[str] = []
        lost: list[str] = []

        def visit(folder: Path | None, above: tuple[str, ...]) -> None:
            for n in mesh_projects(folder):
                if n in above or n in seen:
                    continue
                if n not in by_name:
                    lost.append(n) if n not in lost else None
                    continue
                visit(dirs.get(by_name[n]), (*above, n))
                seen.append(n)

        visit(d, (dbt_project_name(d) or "",))
        order[pid], missing[pid] = seen, lost
    return order, missing, by_name


def loom_config(names: list[str], manifest_of: dict[str, str], work: Path) -> Path | None:
    """A dbt-loom config that lets dbt resolve refs to other projects. The other projects' tests are left out, as the enriched
    component does; so is the `group`, which dbt-loom names without defining."""
    if not names:
        return None
    work.mkdir(parents=True, exist_ok=True)
    entries = []
    for n in names:
        m = json.loads(Path(manifest_of[n]).read_text(encoding="utf-8"))
        nodes = {}
        for uid, node in m["nodes"].items():
            if node.get("package_name") == n and node.get("resource_type") in ASSET_TYPES:
                nodes[uid] = {**node, "group": None, "config": {k: v for k, v in (node.get("config") or {}).items() if k != "group"}}
        f = work / f"{n}.json"
        f.write_text(json.dumps({**m, "nodes": nodes}), encoding="utf-8")
        entries.append({"name": n, "type": "file", "config": {"path": str(f.absolute())}})
    out = work / "dbt_loom.config.yml"
    out.write_text(json.dumps({"manifests": entries}), encoding="utf-8")     # JSON is valid YAML
    return out


def restore_upstream(manifest: Path, names: list[str], work: Path) -> None:
    """dbt-loom adds another project's models without their settings; give them back, so their keys are their own project's."""
    d = json.loads(manifest.read_text(encoding="utf-8"))
    for n in names:
        for uid, node in json.loads((work / f"{n}.json").read_text(encoding="utf-8"))["nodes"].items():
            if uid in d["nodes"]:
                d["nodes"][uid] = {**node, "depends_on": {"macros": [], "nodes": []}}
    manifest.write_text(json.dumps(d), encoding="utf-8")


def parse_manifest(dbt_dir: Path, profiles_dir: Path, profile: str, target: str, cred_names: list[str], work: Path, loom: Path | None = None) -> Path:
    """`dbt parse` (no warehouse connection) with placeholder values for the credential env vars the profile reads."""
    env = {**os.environ, **{n: os.environ.get(n, "parse-placeholder") for n in cred_names}, "DBT_TARGET": target,
           "DBT_DUCKDB_PATH": str(work / "parse.duckdb"), "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"}
    if loom:
        if importlib.util.find_spec("dbt_loom") is None:
            raise RuntimeError(f"{dbt_dir} refers to models of another dbt project; install dbt-loom next to dbt-core to read it")
        env["DBT_LOOM_CONFIG"] = str(loom)
    target_path = work / "target"
    cmd = [sys.executable, "-c", "from dbt.cli.main import cli; cli()", "parse", "--project-dir", str(dbt_dir), "--profiles-dir", str(profiles_dir),
           "--profile", profile, "--target", target, "--target-path", str(target_path), "--no-partial-parse", "--quiet"]
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, cwd=str(dbt_dir), encoding="utf-8", errors="replace")
    mf = target_path / "manifest.json"
    if res.returncode != 0 or not mf.is_file():
        raise RuntimeError(f"dbt parse failed for {dbt_dir} (target {target}):\n{(res.stdout or '')[-3000:]}\n{(res.stderr or '')[-3000:]}")
    return mf


def _parse_with_duckdb(dbt_dir: Path, profile: str, work: Path, cause: Exception, loom: Path | None = None, schema: str = "main") -> Path:
    try:
        import dbt.adapters.duckdb  # noqa: F401
    except ImportError:
        raise RuntimeError(f"{cause}\nInstall the adapter package of that output (or dbt-duckdb, for a parse-only fallback), or pass "
                           "--manifest PROJECT_ID=path/to/manifest.json") from None
    work.mkdir(parents=True, exist_ok=True)
    (work / "profiles.yml").write_text(yaml.safe_dump({profile: {"target": "parse", "outputs": {"parse": {
        "type": "duckdb", "path": str(work / "parse.duckdb"), "schema": schema, "threads": 1}}}}), encoding="utf-8")
    return parse_manifest(dbt_dir, work, profile, "parse", [], work, loom)


def enrichments(manifest: dict[str, Any]) -> dict[str, bool]:
    """EnrichedDbtProjectComponent options for content the official DbtProjectComponent cannot show. Empty means the official
    component (the default). Source freshness is not a reason: freshness_check already covers it."""
    out: dict[str, bool] = {}
    if manifest.get("exposures"):
        out.update(include_exposures=True, emit_exposures_as_assets=True)       # dashboards / ML downstream, as Explorer showed them
    if manifest.get("metrics"):
        out["include_metrics"] = True
    if manifest.get("semantic_models"):
        out["include_semantic_models"] = True
    return out


def code_references(manifest: dict[str, Any], needle: str) -> list[str]:
    root = manifest.get("metadata", {}).get("project_name")
    hits = []
    for coll in ("nodes", "macros"):
        for uid, n in manifest.get(coll, {}).items():
            if n.get("package_name") != root:
                continue
            if needle in (n.get("raw_code") or n.get("macro_sql") or ""):
                hits.append(uid)
    return sorted(hits)


def ignores_target_schema(manifest: dict[str, Any]) -> bool:
    """Whether the project's own generate_schema_name writes some models to a schema that does not contain the target's."""
    root = manifest.get("metadata", {}).get("project_name")
    for m in manifest.get("macros", {}).values():
        if m.get("package_name") == root and re.fullmatch(r"(\w+__)?generate_schema_name", m.get("name") or ""):
            for line in (m.get("macro_sql") or "").splitlines():
                if re.search(r"\{\{-?\s*custom_schema_name\b[^}]*\}\}", line) and not re.search(r"default_schema|target\.schema", line):
                    return True
    return False


# ---------------------------------------------------------------------------------------------------------------------
# jobs
# ---------------------------------------------------------------------------------------------------------------------
def job_kind(j: dict[str, Any]) -> str:
    t = j.get("triggers") or {}
    jt = (j.get("job_type") or "").lower()
    if j.get("state", 1) != 1:
        return "deleted"
    if jt == "ci" or t.get("github_webhook") or t.get("git_provider_webhook"):
        return "ci"
    if jt == "merge" or t.get("on_merge"):
        return "merge"
    if t.get("schedule"):
        return "scheduled"
    if (j.get("job_completion_trigger_condition") or {}).get("condition"):
        return "triggered"
    return "manual"


def ref(x: dict[str, Any]) -> str:
    """How a job is named to people: its dbt Cloud id, or its address in the Terraform / YAML files (which have no ids)."""
    return str(x.get("address") or x["id"])


def _uniform_flags(node_steps: list[Step]) -> tuple[list[str], list[str]]:
    """Flags every node step shares (carried), and flags only some steps had (dropped, reported)."""
    if not node_steps:
        return [], []
    def pairs(s: Step) -> list[tuple[str, ...]]:
        out, i = [], 0
        while i < len(s.carried):
            t = s.carried[i]
            if i + 1 < len(s.carried) and not s.carried[i + 1].startswith("--"):
                out.append((t, s.carried[i + 1]))
                i += 2
            else:
                out.append((t,))
                i += 1
        return out
    sets = [pairs(s) for s in node_steps]
    common = [p for p in sets[0] if all(p in s for s in sets[1:])]
    dropped = sorted({" ".join(p) for s in sets for p in s if p not in common})
    return [x for p in common for x in p], dropped


def plan_job(j: dict[str, Any], export: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Everything about one dbt Cloud job: route, Dagster objects, and differences."""
    pid, eid = j.get("project_id"), j.get("environment_id")
    env = export["environments"].get(eid) or {}
    kind = job_kind(j)
    name = j.get("name") or f"job {j['id']}"
    p: dict[str, Any] = {"id": j["id"], "address": j.get("address"), "name": name, "project_id": pid, "environment_id": eid, "environment": env.get("name"), "kind": kind,
                         "dagster_job": f"dbt_cloud_{slug(name)}", "steps": [s for s in j.get("execute_steps") or []], "assets": [], "checks": [],
                         "freshness": [], "run_operations": [], "tags": {}, "schedule": None, "triggers": [], "differences": [], "status": "convert",
                         "class": "MECH", "reason": None}
    D = p["differences"].append
    pctx = ctx["projects"].get(pid) or {}
    if kind == "deleted":
        p.update(status="skip", reason="deleted or switched off in dbt Cloud: not migrated", **{"class": "NONE"})
        return p
    for q in j.get("questions") or []:
        D(diff("NOT_IN_FILES", "lost", f"{q}. Ask for the value, or use an Admin API export"))
    if j.get("questions"):
        p["class"] = "JUDG"
    if not pctx:
        p.update(status="defer", reason=f"project {pid} is not part of this conversion", **{"class": "NONE"})
        return p
    steps = parse_steps(p["steps"])
    p["parsed_steps"] = [s.as_dict() for s in steps]
    for s in steps:
        if s.error:
            D(diff("STEP_UNPARSED", "lost", f"step {s.raw!r} could not be read ({s.error}); it is not converted"))
            p["class"] = "JUDG"
        if s.unknown:
            D(diff("FLAG_UNKNOWN", "lost", f"step {s.raw!r}: flags {s.unknown} are not carried to dbt"))
            p["class"] = "JUDG"
    if kind == "ci":
        p.update(status="defer", **{"class": "NONE"},
                 reason="dbt Cloud CI job (runs on pull requests): no Dagster equivalent; use the generated ci/dbt-slim-ci.yml in your git provider's CI")
        D(diff("CI_JOB", "lost", "dbt Cloud CI jobs build changed models into a temporary PR schema (dbt_cloud_pr_<job>_<pr>), defer to production "
               "artifacts, post status checks and drop the schema afterwards. Dagster has no such job. Equivalent: run dbt Core in your CI "
               "(ci/dbt-slim-ci.yml: `dbt build --select state:modified+ --defer --state <production manifest>` into a PR schema), and Dagster+ "
               "branch deployments to see the Dagster side of the PR"))
        if j.get("run_compare_changes"):
            D(diff("ADVANCED_CI", "lost", "Advanced CI 'compare changes' (row/column diffs of the PR against production) is a dbt Cloud feature; no equivalent"))
        return p
    if kind == "merge":
        p.update(status="defer", **{"class": "NONE"},
                 reason="dbt Cloud merge job (runs when a PR merges): replaced by your deploy pipeline; see the merge-job note in MIGRATION.md")
        D(diff("MERGE_JOB", "changed", "dbt Cloud ran this when a PR merged. In Dagster the merge deploys new code; to rebuild exactly the models "
               "whose SQL changed, add an automation_condition_applicator rule with `preset: on_deploy_if_code_changed` over the dbt assets "
               "(dagster-dbt sets each model's code_version from its SQL). That rebuilds changed models only, not their children (`state:modified+`)"))
        return p
    if pctx.get("primary_env_id") != eid:
        p.update(status="defer", **{"class": "NONE"},
                 reason=(f"runs in environment {env.get('name')!r}, not the primary environment {pctx.get('primary_env_name')!r} this project was converted "
                         f"for. Run the same Dagster code as a second deployment with DBT_TARGET set to that environment's target, and convert its jobs "
                         f"with `--environment {pid}={eid}`"))
        return p
    if pctx.get("unreadable"):
        p.update(status="defer", reason=pctx["unreadable"], **{"class": "NONE"})
        return p
    if not steps:
        p.update(status="defer", reason="the files do not give this job's steps" if j.get("questions") else "the job has no steps", **{"class": "NONE"})
        return p
    if any(s.uses_state for s in steps):
        p.update(status="defer", **{"class": "NONE"},
                 reason="selection depends on run state (state:/result:/source_status: or --defer/--state), which needs a previous run's artifacts")
        D(diff("STATE_SELECTION", "lost", "dbt Cloud kept the deferred environment's artifacts and resolved state selectors against them. dbt Core needs "
               "that manifest on disk; Dagster does not keep dbt artifacts between runs (and Serverless runs are ephemeral). dbt Core and the "
               "dagster-dbt both support it once the manifest is there (DbtProject state_path, or the enriched fallback "
               "DbtCloudEnrichedProjectComponent's `defer_config: {state_path: ...}`, which adds --state/--defer). Publish the production manifest to object storage from the production job and download it before this job, "
               "or select statically"))
        return p
    if j.get("deferring_environment_id") or j.get("deferring_job_definition_id"):
        D(diff("DEFERRAL", "changed", "the job deferred to another environment (dbt Cloud added --defer --state automatically): unselected parents "
               "resolved to that environment's relations. The converted job builds against its own target only. To defer again, publish the "
               "deferred-to environment's manifest.json, switch the project's component to DbtCloudEnrichedProjectComponent and set "
               "`defer_config: {state_path: ...}` (adds --state --defer; it applies to every job of that component)"))
        p["class"] = "JUDG"

    # --- selection -----------------------------------------------------------------------------------------------
    res: Resolver | None = pctx.get("resolver")
    node_steps = [s for s in steps if s.selects_nodes]
    if res is None:
        p.update(status="defer", **{"class": "NONE"},
                 reason="no dbt project or manifest for this project: pass --dbt-project or --manifest so the job's selection can be resolved")
        return p
    assets: list[str] = []
    checks: list[str] = []
    unmapped: list[str] = []
    for s in node_steps:
        try:
            r = res.resolve_step(s)
        except Exception as exc:                  # noqa: BLE001 - dbt selector errors are reported, not raised
            D(diff("SELECTION_ERROR", "lost", f"step {s.raw!r}: dbt could not evaluate the selection ({exc})"))
            p["class"] = "JUDG"
            continue
        assets += [a for a in r["assets"] if a not in assets]
        checks += [c for c in r["checks"] if c not in checks]
        unmapped += r["unmapped_tests"]
        if not r["assets"] and not r["checks"]:
            D(diff("EMPTY_SELECTION", "changed", f"step {s.raw!r} selects nothing in the current project"))
    p["assets"], p["checks"] = assets, checks
    # the job keeps dbt's selection (asset_job dbt_selection, evaluated when definitions load) when the steps can be written as one
    # dbt selection that selects exactly what they did; otherwise it lists the keys resolved now
    dbt_sel = None
    if node_steps and not any(d["code"] == "SELECTION_ERROR" for d in p["differences"]):
        if pctx.get("project_name_shared"):
            why = f"another converted project has the same dbt project name ({pctx.get('project_name')!r}), so a dbt_selection could not tell them apart"
        else:
            dbt_sel, why = res.dbt_selection_for(node_steps, assets, checks)
        if dbt_sel is not None:
            if pctx.get("project_name"):
                dbt_sel["project"] = pctx["project_name"]
            p["dbt_selection"] = dbt_sel
    # asset_job selects assets with ALL their checks (AssetSelection.assets): tests dbt left out would still run
    added = sorted(c for c in res.check_key.values() if c.split(":", 1)[0] in assets and c not in checks)
    if added:
        p["checks_added"] = added
        D(diff("CHECKS_ADDED", "same", f"{len(added)} tests dbt Cloud did not run in this job (their other parent was excluded) are left out "
               "in Dagster too: " + ("the job's `dbt_selection` applies dbt's indirect exclusion (registry 0.10.234)" if dbt_sel else
                                     "the job is written with `asset_checks: listed`, so it runs the selected assets without their own checks plus "
                                     "exactly the tests dbt selected") + ": " + ", ".join(added[:5])))
    cmds = [s.command for s in node_steps]
    if any(c in ("run", "seed", "snapshot") for c in cmds):
        D(diff("RUN_AS_BUILD", "changed", f"dbt Cloud ran `{' / '.join(sorted(set(cmds)))}`; dagster-dbt runs `dbt build` on the selected nodes, so the "
               "tests of the selected models also run (as asset checks) and a failing test skips that model's children in the same run"))
    if len(node_steps) > 1:
        D(diff("STEPS_MERGED", "changed", f"{len(node_steps)} dbt steps run as ONE `dbt build` over the union of their selections, in dependency order, "
               "instead of one after another (all seeds, then all models, then all tests)"))
    if node_steps and all(c == "test" for c in cmds):
        D(diff("TEST_ONLY", "same", "a test-only job: the Dagster job runs the selected asset checks without materializing their models"))
    if unmapped:
        D(diff("TESTS_NOT_CHECKS", "changed", f"{len(unmapped)} selected tests have no asset check (source tests, singular tests on "
               "several models, and unit tests); dagster-dbt runs them inside `dbt build` but reports them as observations, not checks: " + ", ".join(unmapped[:5])))
    if dbt_sel is not None:
        D(diff("DBT_SELECTION", "same", f"the job keeps its dbt selection ({', '.join(f'{k}: {v!r}' for k, v in dbt_sel.items() if k != 'project')}) "
               "as `asset_job` `dbt_selection`: dbt's selector evaluates it against the project's manifest whenever definitions load, so a model "
               "added later that matches joins the job without converting again (dbt Cloud evaluated it at the start of every run; here at "
               "every deploy / code location reload)"
               + ("; its `path:` / `file:` terms are evaluated against the dbt project directory, as dbt Cloud did (registry 0.10.235)"
                  if any(m in v for v in dbt_sel.values() for m in ("path:", "file:")) else "")))
    elif node_steps and not any(d["code"] == "SELECTION_ERROR" for d in p["differences"]):
        D(diff("SELECTION_RESOLVED", "changed", f"the job's dbt selection was resolved against the project's manifest at conversion time into a fixed "
               f"list of assets, because {why}. dbt Cloud re-evaluated it on every run. A model added later that matches the selection is NOT in "
               "the job until you convert again; `dbt-cloud-to-dagster validate` (gate 3) fails when the list drifts from the selection"))
    carried, dropped = _uniform_flags(node_steps)
    if dropped:
        D(diff("STEP_FLAGS_DROPPED", "lost", f"flags only some steps used were dropped (they would apply to the whole merged build): {dropped}"))
        p["class"] = "JUDG"
    # --- job settings -> run tags --------------------------------------------------------------------------------
    cr = env.get("credentials") or {}
    threads = (j.get("settings") or {}).get("threads")
    if threads and int(threads) != int(cr.get("threads") or 4) and "--threads" not in carried:
        carried += ["--threads", str(threads)]
    if "--target" in carried:
        i = carried.index("--target")
        D(diff("TARGET_FLAG_DROPPED", "changed", f"`--target {carried[i + 1]}` in a step is not carried: the Dagster deployment picks the output with DBT_TARGET"))
        del carried[i:i + 2]
    job_target = (j.get("settings") or {}).get("target_name")
    env_target = cr.get("target_name") or "default"
    if job_target and job_target != env_target:
        refs = pctx.get("target_name_refs") or []
        D(diff("TARGET_NAME", "changed" if refs else "same",
               f"the job set target name {job_target!r} (environment: {env_target!r}); in dbt Core `target.name` is the profiles.yml output, so it now "
               f"renders {env_target!r}. " + (f"Project code reads target.name in {len(refs)} places ({', '.join(refs[:4])}): review them" if refs
                                               else "The project never reads target.name, so nothing changes")))
        if refs:
            p["class"] = "JUDG"
    if carried:
        p["tags"]["dbt_cloud/cli_args"] = " ".join(shlex.quote(x) for x in carried)
        if "--full-refresh" in carried:
            D(diff("FULL_REFRESH", "same", "--full-refresh is applied to this job's runs (dbt_cloud/cli_args tag read by DbtCloudProjectComponent)"))
    env_over: dict[str, str] = {}
    for n, v in (export["job_env_vars"].get(j["id"]) or {}).items():
        if "job" not in v["values"]:
            continue
        if v["secret"] or v["values"]["job"] is None:
            D(diff("JOB_SECRET_OVERRIDE", "lost", f"job-level override of secret {n}: dbt Cloud gave this job its own value; Dagster runs share the "
                   "deployment's value. If it must differ, run this job from a separate deployment or code location"))
            p["class"] = "JUDG"
        else:
            env_over[n] = str(v["values"]["job"])
    if j.get("address") and pctx.get("auto_env_refs"):
        D(diff("DBT_CLOUD_RUNTIME_ENV", "lost", f"project code reads {pctx['auto_env_refs']}, and the files do not have the real ids: ask for them and add them to the "
               "job's `dbt_cloud/env` tag"))
    for n in (pctx.get("auto_env_refs") or []) if not j.get("address") else []:
        val = {"DBT_CLOUD_PROJECT_ID": pid, "DBT_CLOUD_JOB_ID": j["id"], "DBT_CLOUD_ENVIRONMENT_ID": eid,
               "DBT_CLOUD_ACCOUNT_ID": export["account"].get("id")}.get(n)
        if val is not None:
            env_over[n] = str(val)
    if env_over:
        p["tags"]["dbt_cloud/env"] = " ".join(shlex.quote(f"{k}={v}") for k, v in sorted(env_over.items()))
        D(diff("JOB_ENV", "same", f"job-level environment values {sorted(env_over)} are set for this job's runs (dbt_cloud/env tag)"))
    p["tags"]["dbt_cloud/job_id"] = ref(j)
    timeout = ((j.get("execution") or {}).get("timeout_seconds") or 0)
    if timeout:
        p["tags"]["dagster/max_runtime"] = str(int(timeout))
        D(diff("TIMEOUT", "same", f"timeout {timeout}s -> run tag dagster/max_runtime (needs run monitoring enabled on the Dagster instance)"))
    D(diff("NO_OVERLAP", "changed", "dbt Cloud never ran two runs of one job at once (a new run waited). The schedule and completion trigger "
           "launch with `if_running: queue`, which tags each run `if_running/job: <job>`; add the instance run-queue limit once "
           "(run_queue.tag_concurrency_limits: [{key: if_running/job, value: {applyLimitPerUniqueValue: true}, limit: 1}]) and a "
           "new run waits for the running one, as in dbt Cloud. Without that instance setting, runs can overlap"))
    D(diff("RERUN", "same", "'Rerun from failure' (dbt retry) -> Dagster's 'Re-execute from failure', which rebuilds the failed and skipped assets"))
    if j.get("dbt_version") and j.get("dbt_version") != env.get("dbt_version"):
        D(diff("JOB_DBT_VERSION", "changed", f"the job overrode the dbt version ({j['dbt_version']}; environment {env.get('dbt_version')}); the "
               "Dagster project runs one dbt Core version for every job"))
    feats = [str(f) for f in j.get("cost_optimization_features") or []]
    if (j.get("job_type") or "").lower() == "adaptive" or (feats and j.get("force_node_selection") is not True):
        D(diff("STATE_AWARE", "changed", ("if the environment has state-aware orchestration on, " if feats == ["inherit_environment"] else "") +
               "dbt Cloud skipped models whose code and data had not changed; the converted job builds every selected model each time. The result is "
               "the same, but warehouse cost and run time go up. To keep it: dbt State with dbt v2 (a separate dbt product) plus the library's "
               "`dbt_state_reuse_patch`, or Dagster declarative automation, which runs an asset when its inputs changed"))

    # --- other steps ---------------------------------------------------------------------------------------------
    fresh_steps = [s for s in steps if s.command == "source freshness"]
    if j.get("run_generate_sources") or fresh_steps:
        sel = [x for s in fresh_steps for x in s.select] or None
        exc = [x for s in fresh_steps for x in s.exclude] or None
        p["freshness"] = res.freshness_sources(sel, exc)
        if not p["freshness"]:
            D(diff("FRESHNESS_NONE", "same", "source freshness was on, but no selected source has a freshness rule, so dbt checked nothing: no check is written"))
        else:
            D(diff("SOURCE_FRESHNESS", "changed" if fresh_steps else "same",
                   f"`dbt source freshness` -> {len(p['freshness'])} freshness_check asset checks on the source assets (`evaluation: dbt`: each runs "
                   "`dbt source freshness --select source:<source>` with the project's profiles.yml, so dbt applies loaded_at_field / loaded_at_query, "
                   "the filter and warn_after (WARN) / error_after (ERROR) as in dbt Cloud), run with this job. " +
                   ("The explicit step stopped the dbt Cloud job on an error; the checks do not block the models" if fresh_steps
                    else "Like the dbt Cloud checkbox, a stale source does not stop the job")))
        metadata_only = [f["name"] for f in p["freshness"] if not (f.get("loaded_at_field") or f.get("loaded_at_query"))]
        if metadata_only:
            D(diff("FRESHNESS_METADATA", "same", f"sources with no loaded_at_field / loaded_at_query use dbt's warehouse-metadata freshness, as in "
                   f"dbt Cloud (adapters without it give no result, and the check fails): {metadata_only}"))
    if j.get("generate_docs") or any(s.command == "docs generate" for s in steps):
        D(diff("DOCS", "lost", "dbt Cloud generated docs and fed dbt Explorer. Dagster's catalog shows each model's description, columns, SQL, "
               "lineage and test results, but there is no hosted dbt docs site or Explorer: run `dbt docs generate` in CI and host target/ yourself if needed; "
               "then the enriched fallback (DbtCloudEnrichedProjectComponent) takes `dbt_docs_url` so every asset links to its docs page"))
    for idx, s in enumerate(steps):
        if s.command == "run-operation":
            after = any(t.selects_nodes for t in steps[:idx])
            p["run_operations"].append({"macro": s.macro, "args": s.macro_args, "after_nodes": after, "carried": s.carried})
            D(diff("RUN_OPERATION", "same" if after or not node_steps else "changed",
                   f"`run-operation {s.macro}` -> a dbt_command_asset in the same job" +
                   (", after the job's models (deps on them)" if after else
                    "; it ran BEFORE the models in dbt Cloud but has no ordering in Dagster (add deps if the models need it first)" if node_steps else "")))
        elif s.command in ("compile", "ls", "list", "parse", "debug", "deps", "clean", "show", "clone", "retry"):
            D(diff("STEP_NOT_RUN", "changed", f"step `{s.raw}` is not a node build; it is not run by the Dagster job "
                   + ("(the component runs dbt deps/parse when it prepares the project)" if s.command in ("deps", "parse") else "")))
        elif not (s.selects_nodes or s.command in ("source freshness", "docs generate")) and not s.error:
            D(diff("STEP_UNSUPPORTED", "lost", f"step `{s.raw}` is not converted"))
            p["class"] = "JUDG"
    if not (assets or checks or p["freshness"] or p["run_operations"]):
        p.update(status="defer", reason="the job builds nothing that maps to a Dagster asset or check", **{"class": "NONE"})
        return p

    # --- triggers ------------------------------------------------------------------------------------------------
    if kind == "scheduled" or (j.get("triggers") or {}).get("schedule"):
        cron = (j.get("schedule") or {}).get("cron")
        if cron and (j.get("schedule") or {}).get("minute_unknown"):
            D(diff("SCHEDULE_MINUTE", "changed", "the files give the hours but no minute (dbt Cloud chose one): the cron uses minute 0. Ask for the exact time, "
                   "or read it from the job's run history"))
        if cron and _valid_cron(cron):
            p["schedule"] = {"cron": cron, "timezone": "UTC"}
            D(diff("SCHEDULE", "same", f"cron `{cron}` in UTC (dbt Cloud schedules are UTC) -> cron_schedule, created STOPPED"))
        else:
            D(diff("SCHEDULE_INVALID", "lost", (f"schedule cron {cron!r} is not a cron Dagster accepts" if cron else "the schedule's hours or cron are not given") + "; no schedule is created"))
            p["class"] = "JUDG"
    cond = ((j.get("job_completion_trigger_condition") or {}).get("condition") or {})
    if cond.get("job_id"):
        statuses = [DAGSTER_STATUS[s] for s in cond.get("statuses") or [10] if s in DAGSTER_STATUS]
        up_ref = ref(export["jobs"].get(cond["job_id"]) or {"id": cond["job_id"]})
        p["triggers"].append({"job_id": cond["job_id"], "ref": up_ref, "project_id": cond.get("project_id"), "statuses": statuses})
        D(diff("COMPLETION_TRIGGER", "same", f"runs when job {up_ref} ends with {', '.join(RUN_STATUS.get(s, str(s)) for s in cond.get('statuses') or [10])}"
               " -> event_automation run-status sensor launching this job (created STOPPED)"))
    if p["schedule"] and p["triggers"]:
        D(diff("DOUBLE_TRIGGER", "same", "the job has a schedule and a completion trigger, so it ran on both; the Dagster job has both. This is often "
               "left over from an earlier setup: ask whether both are wanted"))
    unused = (j.get("schedule") or {}).get("cron")
    if kind in ("manual", "triggered") and unused and not (j.get("triggers") or {}).get("schedule"):
        D(diff("SCHEDULE_OFF", "same", f"the job has a cron (`{unused}`) but its schedule is off, so dbt Cloud did not run it on that cron: no schedule is created"))
    if kind == "manual" and not p["triggers"]:
        D(diff("MANUAL", "changed", "no schedule and no trigger in dbt Cloud: it ran from the UI or the dbt Cloud API (an external orchestrator?). "
               "The Dagster job runs on demand; find the caller and point it at Dagster (launch the job via the GraphQL API or `dg launch`)"))
    if p["differences"] and p["class"] == "MECH" and any(d["severity"] == "lost" for d in p["differences"]):
        p["class"] = "JUDG"
    return p


def _valid_cron(cron: str) -> bool:
    try:
        from dagster._utils.schedules import is_valid_cron_string
        return bool(is_valid_cron_string(cron))
    except Exception:                         # noqa: BLE001
        return len(cron.split()) == 5


# ---------------------------------------------------------------------------------------------------------------------
# whole account
# ---------------------------------------------------------------------------------------------------------------------
def plan(export: dict[str, Any], *, dbt_projects: dict[int, str] | None = None, manifests: dict[int, str] | None = None,
         environments: dict[int, int] | None = None, projects: list[int] | None = None, chaining: str = "sensor",
         local_duckdb: bool = False, parse_target: str | None = None, work_dir: Path | None = None,
         upstream_manifests: dict[str, str] | None = None) -> dict[str, Any]:
    dbt_projects = {int(k): v for k, v in (dbt_projects or {}).items()}
    manifests = {**export.get("manifests", {}), **{int(k): v for k, v in (manifests or {}).items()}}
    environments = environments or {}
    work = Path(work_dir or tempfile.mkdtemp(prefix="dbtc2d_"))
    ctx: dict[str, Any] = {"projects": {}}
    out: dict[str, Any] = {"account": export["account"], "source": export.get("source"), "chaining": chaining, "projects": [], "jobs": [],
                           "account_differences": [], "env_vars": {}, "credentials": {}, "questions": export.get("questions") or [],
                           "notifications": export.get("notifications") or [], "key_rule": False}
    pids = [p for p in export["projects"] if projects is None or p in projects]
    used_profile_names: set[str] = set()
    used_slugs: set[str] = set()
    # refs to other dbt projects: read a project after the ones it refers to
    dirs = {pid: d for pid in pids if pid in dbt_projects and ((d := Path(dbt_projects[pid]).resolve()) / "dbt_project.yml").is_file()}
    links, unlinked, by_name = linked_projects(dirs, {p: m for p, m in manifests.items() if p in pids})
    given = {n: str(Path(m).resolve()) for n, m in (upstream_manifests or {}).items()}
    for pid in dirs:
        links[pid] = [n for n in unlinked[pid] if n in given] + links[pid]
        unlinked[pid] = [n for n in unlinked[pid] if n not in given]
    manifest_of: dict[str, str] = dict(given)
    order = {pid: i for i, pid in enumerate(pids)}
    pids.sort(key=lambda p: len(links.get(p, [])))       # an upstream project always reaches fewer projects than one that reads it
    for pid in pids:
        pr = export["projects"][pid]
        env = primary_env(export, pid, environments.get(pid))
        dbt_dir = Path(dbt_projects[pid]).resolve() if pid in dbt_projects else None
        pslug = slug(pr["name"])
        if pslug in used_slugs:
            pslug = f"{pslug}_{pid}"
        used_slugs.add(pslug)
        pp: dict[str, Any] = {"id": pid, "address": pr.get("address"), "name": pr["name"], "slug": pslug, "subdirectory": pr["subdirectory"], "repository": pr["repository"],
                              "dbt_dir": str(dbt_dir) if dbt_dir else None, "primary_env_id": env["id"] if env else None,
                              "primary_env_name": env["name"] if env else None, "dbt_version": env.get("dbt_version") if env else None,
                              "branch": env.get("custom_branch") if env else None,
                              "notes": [], "differences": [], "status": "convert", "reason": None}
        out["projects"].append(pp)
        if env is None:
            pp.update(status="defer", reason="no deployment environment: nothing in dbt Cloud runs this project on a schedule")
            continue
        extra_targets: dict[int, set[str]] = {}
        envs = deployment_envs(export, pid)
        profile_name = read_profile_name(dbt_dir, pslug)
        if profile_name in used_profile_names:
            profile_name = f"{profile_name}_{pslug}"
        used_profile_names.add(profile_name)
        # linked projects share one local database file, so each needs its own schema there, as it has in the warehouse
        linked = bool(links.get(pid)) or any(by_name.get(n) == pid for names in links.values() for n in names)
        schema = pslug if linked else "main"
        pf = prof.build_profiles(pr, envs, extra_targets, env["id"], profile_name, local_duckdb, schema)
        if linked and local_duckdb:
            pp["notes"].append("for a local run, set DBT_DUCKDB_PATH to one absolute file for every linked project, and run the upstream project's job first")
        pp.update(profile=profile_name, profiles_yaml=pf["yaml"], default_target=pf["default_target"], adapter_packages=pf["packages"])
        pp["notes"] += pf["notes"]
        out["credentials"].update(pf["env_names"])
        pins, pin_note = prof.dbt_pins(env.get("dbt_version"), pf["packages"])
        pp.update(requirements=pins)
        pp["notes"].append(pin_note)
        if prof.is_fusion(env.get("dbt_version")):
            pp["differences"].append(diff("FUSION_ENGINE", "changed", f"jobs ran on the Fusion engine ({env['dbt_version']}); dbt Core runs them now. Parsing is "
                                          "slower, and anything only Fusion reads is left out. dagster-dbt can run the Fusion executable instead (it uses `dbtf` "
                                          "when that is on PATH), but not for a project that refers to other dbt projects"))
        elif not re.match(r"^\d+\.\d+", env.get("dbt_version") or ""):
            pp["differences"].append(diff("DBT_VERSION", "changed", f"{pin_note}. Ask which version a recent run used (its log says it), and pin that one"))
        if len(envs) > 1 and not any(e.get("deployment_type") == "production" for e in envs) and pid not in environments:
            out["questions"].append(f"project {pr['name']}: no environment is marked as production; {env['name']} is used (choose with --environment {pid}=<id>)")
        # environment variables: effective values in the primary environment
        evs = {}
        for n, v in (export["env_vars"].get(pid) or {}).items():
            val = v["values"].get(env["name"], v["values"].get("project"))
            evs[n] = {"secret": v["secret"], "value": None if v["secret"] else val, "scopes": sorted(v["values"]),
                      "clear_text_secret": v["secret"] and not n.upper().startswith("DBT_ENV_SECRET")}
        out["env_vars"][pid] = evs
        for n, v in evs.items():
            if v["clear_text_secret"]:
                pp["differences"].append(diff("CLEAR_TEXT_SECRET", "changed", f"{n} looks like a credential but dbt Cloud stored it in clear text; "
                                              "it is treated as a secret (name only). Put its value in your secret store"))
        # manifest
        mpath = manifests.get(pid)
        resolver = None
        if dbt_dir and not (dbt_dir / "dbt_project.yml").is_file():
            pp["notes"].append(f"{dbt_dir} has no dbt_project.yml")
            dbt_dir = None
            pp["dbt_dir"] = None
        up = links.get(pid) or []
        if unlinked.get(pid):
            why = (f"it refers to models of {', '.join(unlinked[pid])}, which is not available, so dbt Core cannot read it: pass that project's "
                   "--dbt-project, or its manifest.json with --upstream-manifest NAME=PATH")
            pp["differences"].append(diff("MESH_UNRESOLVED", "lost", why))
            pp.update(status="defer", reason=why, upstream=[])
            ctx["projects"][pid] = {"primary_env_id": env["id"], "primary_env_name": env["name"], "unreadable": f"its dbt project cannot be read: {why}"}
            continue
        pp["upstream"] = up
        loom = loom_config(up, manifest_of, work / f"{pslug}_upstream") if dbt_dir is not None else None
        parsed_here = mpath is None and dbt_dir is not None
        if parsed_here:
            pdir = work / pslug
            pdir.mkdir(parents=True, exist_ok=True)
            (pdir / "profiles.yml").write_text(pf["yaml"], encoding="utf-8")
            tgt = parse_target or pf["default_target"]
            try:
                mpath = str(parse_manifest(dbt_dir, pdir, profile_name, tgt, list(pf["env_names"]), pdir, loom))
                pp["parse_target"] = tgt
            except RuntimeError as exc:
                if "Could not find adapter type" not in str(exc) and prof.connection_type(env) in prof.ADAPTERS:
                    raise
                mpath = str(_parse_with_duckdb(dbt_dir, profile_name, work / f"{pslug}_duckdb", exc, loom, schema))
                pp["parse_target"] = "duckdb (fallback)"
                pp["notes"].append(f"the {tgt!r} output cannot be used here (its adapter is not installed, or its connection is unknown), so the project was parsed with a throwaway DuckDB "
                                   "profile; selections do not depend on the adapter")
        if mpath:
            if parsed_here and up:
                restore_upstream(Path(mpath), up, work / f"{pslug}_upstream")
            resolver = Resolver(mpath, dbt_dir, upstream=up)
            if resolver.project_name():
                manifest_of.setdefault(resolver.project_name(), mpath)
            pp["manifest"] = mpath
            pp["dbt_name"] = resolver.project_name()
            if resolver.has_semantic_layer() or pr["semantic_layer"]:
                pp["differences"].append(diff("SEMANTIC_LAYER", "lost", "the dbt Semantic Layer (MetricFlow query APIs: JDBC, GraphQL, the BI "
                                              "integrations) is a dbt Cloud service. Semantic models and metrics stay in the project, `mf` works locally, "
                                              "and the enriched fallback attaches their definitions to the model assets as metadata, but tools that queried the Semantic Layer APIs lose their source. No Dagster equivalent"))
            pp["enrichments"] = enrichments(resolver.manifest)
            ctx_refs = sorted({*code_references(resolver.manifest, "target.name"), *code_references(resolver.manifest, "generate_schema_name_for_env")})
            ci_envs = [export["environments"].get(j.get("environment_id")) or {} for j in export["jobs"].values() if j.get("project_id") == pid and job_kind(j) == "ci"]
            if ci_envs and ignores_target_schema(resolver.manifest):
                pp["differences"].append(diff("CI_WRITES_PRODUCTION", "changed", "the project's generate_schema_name gives some models a schema without the target's "
                                              "schema in it. If CI uses the production database, a pull request run writes to production tables. Check this before the "
                                              "first CI run"))
            auto = [n for n in DBT_CLOUD_AUTO_ENV if code_references(resolver.manifest, n)]
            rt = [n for n in DBT_CLOUD_RUNTIME_ENV if code_references(resolver.manifest, n)]
            if rt:
                pp["differences"].append(diff("DBT_CLOUD_RUNTIME_ENV", "lost", f"project code reads {rt}, which dbt Cloud set per run; they are unset "
                                              "under Dagster (env_var() falls back to its default or fails)"))
            pp["asset_count"] = len(resolver.all_asset_keys())
        else:
            ctx_refs, auto = [], []
            pp["notes"].append("no dbt project and no manifest supplied: jobs are inventoried but not converted")
            if pr["semantic_layer"]:
                pp["differences"].append(diff("SEMANTIC_LAYER", "lost", "the project has a dbt Semantic Layer configuration; the Semantic Layer "
                                              "APIs are a dbt Cloud service with no Dagster equivalent"))
        if up:
            pp["differences"].append(diff("MESH", "changed", f"refs to models of {', '.join(up)}: dbt Cloud resolved them from the other project's last production "
                                          "run. Here `upstream_projects` resolves them with dbt-loom from that project's files, as of the deploy, and the models "
                                          "depend on the other project's assets. dbt Cloud also allowed refs only to `access: public` models: dbt-loom checks that too"))
        if not dbt_dir:
            pp["status"] = "partial"
        ctx["projects"][pid] = {"primary_env_id": env["id"], "primary_env_name": env["name"], "resolver": resolver,
                                "target_name_refs": ctx_refs, "auto_env_refs": auto}
    out["upstream_manifests"] = manifest_of
    out["projects"].sort(key=lambda p: order[p["id"]])
    # the same model name in two projects, or a project that reads another: one key rule for all of them
    ready = {pid: c for pid, c in ctx["projects"].items() if c.get("resolver")}
    keys = [k for c in ready.values() for k in c["resolver"].asset_key.values()]
    if len(keys) != len(set(keys)) or any(c["resolver"].upstream for c in ready.values()):
        out["key_rule"] = True
        for pid, c in ready.items():
            pp = next(p for p in out["projects"] if p["id"] == pid)
            c["resolver"] = Resolver(pp["manifest"], pp["dbt_dir"], upstream=pp.get("upstream"), key_rule=True)
            pp["notes"].append("asset keys are `<dbt project>/<model>` in every project, because " +
                               ("one project reads another's models" if any(x["resolver"].upstream for x in ready.values()) else "two projects have a model of the same name"))
    # asset_job dbt_selection names its dbt project by the manifest's project_name: only usable when that name is unique here
    names = [c["resolver"].project_name() for c in ctx["projects"].values() if c.get("resolver")]
    for c in ctx["projects"].values():
        if c.get("resolver"):
            c["project_name"] = c["resolver"].project_name()
            c["project_name_shared"] = names.count(c["project_name"]) > 1
    out["requirements"] = merge_requirements(out["projects"])
    if any(p.get("upstream") for p in out["projects"]):
        out["requirements"].append("dbt-loom>=0.9,<1")
    for j in sorted(export["jobs"].values(), key=lambda x: x["id"]):
        if projects is not None and j.get("project_id") not in projects:
            continue
        out["jobs"].append(plan_job(j, export, ctx))
    # unique Dagster job names: two projects with a job of the same name put the project in both
    slugs = {p["id"]: p["slug"] for p in out["projects"]}
    names = [p["dagster_job"] for p in out["jobs"] if p["status"] == "convert"]
    for p in out["jobs"]:
        if names.count(p["dagster_job"]) > 1 and p["project_id"] in slugs:
            p["dagster_job"] = f"dbt_cloud_{slugs[p['project_id']]}_{slug(p['name'])}"
    seen: set[str] = set()
    for p in out["jobs"]:
        if p["dagster_job"] in seen:
            p["dagster_job"] = f"{p['dagster_job']}_{p['id']}"
        seen.add(p["dagster_job"])
    # resolve chaining against converted jobs
    by_id = {p["id"]: p for p in out["jobs"]}
    for p in out["jobs"]:
        for t in p["triggers"]:
            up = by_id.get(t["job_id"])
            t["upstream_job"] = up["dagster_job"] if up and up["status"] == "convert" else None
            t["mode"] = "sensor"
            if t["upstream_job"] is None and p["status"] == "convert":
                p["differences"].append(diff("UPSTREAM_NOT_CONVERTED", "lost", f"the upstream job {t['ref']} is not converted "
                                             f"({(up or {}).get('reason') or 'not in the export'}), so nothing triggers this job"))
                p["class"] = "JUDG"
            elif chaining == "eager" and t["statuses"] == ["SUCCESS"] and up and up["assets"] and p["assets"]:
                t["mode"] = "eager"
                p["differences"].append(diff("EAGER_CHAIN", "changed", "chained as asset automation (eager, allowed only on the upstream job's "
                                             "assets): it runs when those assets update, not once per upstream run, and automation runs do not "
                                             "carry this job's tags (flags / env)"))
    out["questions"] = list(dict.fromkeys(out["questions"]))
    out["account_differences"] = account_differences(export)
    return out


def merge_requirements(projects: list[dict[str, Any]]) -> list[str]:
    """One Python environment runs every project: one pin per package. When projects ran different dbt minor versions the newest
    wins, and each project pinned lower gets a DBT_VERSION_UNIFIED difference."""
    import re as _re
    best: dict[str, str] = {}
    order: list[str] = []
    def ver(spec: str) -> tuple[int, ...]:
        m = _re.search(r"(\d+)\.(\d+)", spec)
        return (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    for pp in projects:
        for r in pp.get("requirements") or []:
            name = _re.split(r"[<>=~! ]", r, maxsplit=1)[0]
            if name not in best:
                order.append(name)
                best[name] = r
            elif ver(r) > ver(best[name]):
                best[name] = r
    for pp in projects:
        lower = [r for r in pp.get("requirements") or [] if best[_re.split(r"[<>=~! ]", r, maxsplit=1)[0]] != r]
        if lower:
            pp["differences"].append(diff("DBT_VERSION_UNIFIED", "changed", f"this project ran {lower} in dbt Cloud; the Dagster project runs one "
                                          f"dbt Core version for every project, so it now runs {[best[_re.split(r'[<>=~! ]', r, maxsplit=1)[0]] for r in lower]}. "
                                          "Test it on that version (dbt-core changelogs list the breaking changes)"))
    return [best[n] for n in order]


def account_differences(export: dict[str, Any]) -> list[dict[str, str]]:
    return [
        diff("EXPLORER", "lost", "dbt Explorer (hosted lineage, model performance, project recommendations) has no Dagster equivalent; Dagster's "
             "asset catalog, lineage and Insights cover part of it; projects with exposures fall back to DbtCloudEnrichedProjectComponent, which shows "
             "them as assets downstream of their models and can link each asset to a hosted docs site (`dbt_docs_url`)"),
        diff("IDE", "lost", "the dbt Cloud IDE / Studio and development environments: developers run dbt Core locally (profiles.yml, a dev "
             "target or the local_duckdb output) or in a cloud IDE of your choice"),
        diff("NOTIFICATIONS", "changed", "job notifications (email, Slack, webhooks) are not in the Admin API job export: recreate them as Dagster+ "
             "alert policies, or as event_automation sensors with slack / email / webhook / pagerduty actions on the job's run status"),
        *([diff("NOTIFICATIONS", "changed", "the files name these notifications: " + "; ".join(
            f"{n['address']} ({n['kind']}, {', '.join(map(str, n['when'])) or 'no event'}{', to ' + str(n['to']) if n.get('to') else ''})" for n in export["notifications"]))]
          if export.get("notifications") else []),
        diff("RUN_HISTORY", "lost", "dbt Cloud run history and artifacts stay in dbt Cloud; Dagster's history starts at cutover"),
        diff("RUN_SLOTS", "changed", "dbt Cloud run slots capped concurrent runs per account; use Dagster run queue limits"),
    ]


# ---------------------------------------------------------------------------------------------------------------------
# emission
# ---------------------------------------------------------------------------------------------------------------------
def _dump(docs: list[dict[str, Any]], header: str = "") -> str:
    return header + "\n---\n".join(yaml.safe_dump(d, sort_keys=False, width=200, allow_unicode=True) for d in docs)


def _key_selection(keys: list[str]) -> str:
    return " or ".join(f'key:"{k}"' for k in keys)


def job_docs(p: dict[str, Any], proj: dict[str, Any], pkg: str) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    asset_keys = list(p["assets"])
    check_keys = list(p["checks"]) + [f"{f['asset_key']}:{c['name']}" for f in p["freshness"] for c in freshness_checks(f)]
    dbt_dir = f"{{{{ project_root }}}}/src/{pkg}/dbt_projects/{proj['slug']}"
    for i, ro in enumerate(p["run_operations"]):
        name = f"{p['dagster_job']}_{slug(ro['macro'] or 'run_operation')}" + (f"_{i}" if i else "")
        attrs: dict[str, Any] = {"asset_name": name, "command": "run-operation", "macro": ro["macro"], "project_dir": dbt_dir,
                                 "profiles_dir": f"{{{{ project_root }}}}/src/{pkg}/dbt_profiles/{proj['slug']}",
                                 "profile": proj["profile"], "group_name": proj["slug"],
                                 "description": f"`dbt run-operation {ro['macro']}` from dbt Cloud job {ref(p)} ({p['name']})"}
        if ro["args"]:
            try:
                args = yaml.safe_load(ro["args"])
            except yaml.YAMLError:
                args = None
            if isinstance(args, dict):
                attrs["macro_args"] = args
            else:
                attrs["extra_args"] = ["--args", ro["args"]]
        if ro["after_nodes"] and p["assets"]:
            attrs["deps"] = list(p["assets"])
        docs.append({"type": "dagster_community_components.DbtCommandAssetComponent", "attributes": attrs})
        asset_keys.append(name)
    job: dict[str, Any] = {"job_name": p["dagster_job"], "description": f"dbt Cloud job {ref(p)}: {p['name']} ({p['environment']})"}
    if p.get("dbt_selection"):
        # dbt's selection, evaluated when definitions load; asset_keys / asset_check_keys only add the run-operations and freshness checks
        job["dbt_selection"] = dict(p["dbt_selection"])
        asset_keys = [k for k in asset_keys if k not in p["assets"]]
        check_keys = [k for k in check_keys if k not in p["checks"]]
    if asset_keys:
        job["asset_keys"] = asset_keys
    if check_keys:
        job["asset_check_keys"] = check_keys
    if p.get("checks_added") and not p.get("dbt_selection"):
        job["asset_checks"] = "listed"   # only the tests dbt selected, not every check of a selected asset
    job["tags"] = dict(p["tags"])
    docs.insert(0, {"type": "dagster_community_components.AssetJobComponent", "attributes": job})
    if p["schedule"]:
        docs.append({"type": "dagster_community_components.CronScheduleComponent",
                     "attributes": {"schedule_name": f"{p['dagster_job']}_schedule", "existing_job_name": p["dagster_job"],
                                    "cron_expression": p["schedule"]["cron"], "execution_timezone": p["schedule"]["timezone"],
                                    "if_running": "queue", "default_status": "STOPPED", "description": f"Schedule of dbt Cloud job {ref(p)} ({p['name']}), UTC"}})
    for t in p["triggers"]:
        if t.get("upstream_job") and t["mode"] == "sensor":
            docs.append({"type": "dagster_community_components.EventAutomationComponent",
                         "attributes": {"name": f"{p['dagster_job']}_after_{t['upstream_job']}", "default_status": "STOPPED",
                                        "description": f"dbt Cloud job {ref(p)} ran when job {t.get('ref') or t['job_id']} finished with {', '.join(t['statuses'])}",
                                        "when": [{"type": "run_status", "status": s, "job_name": t["upstream_job"]} for s in t["statuses"]],
                                        "then": [{"type": "launch_job", "job_name": p["dagster_job"], "if_running": "queue"}]}})
    return docs


def freshness_checks(f: dict[str, Any]) -> list[dict[str, Any]]:
    """One check per source: dbt itself returns pass / warn (warn_after, WARN severity) / error (error_after, ERROR)."""
    return [{"name": f"{f['asset_key'].replace('/', '_')}_freshness"}]


def freshness_docs(proj: dict[str, Any], sources: list[dict[str, Any]], pkg: str) -> list[dict[str, Any]]:
    """freshness_check `evaluation: dbt` (registry 0.10.234): `dbt source freshness` with the project's own profiles.yml, so there is no
    second warehouse credential and loaded_at_query, filters and thresholds are dbt's own."""
    docs: list[dict[str, Any]] = []
    for f in sources:
        for c in freshness_checks(f):
            docs.append({"type": "dagster_community_components.FreshnessCheckComponent", "attributes": {
                "asset_key": f["asset_key"], "check_name": c["name"], "evaluation": "dbt", "dbt_source": f["name"],
                "dbt_project_dir": f"{{{{ project_root }}}}/src/{pkg}/dbt_projects/{proj['slug']}",
                "dbt_profiles_dir": f"{{{{ project_root }}}}/src/{pkg}/dbt_profiles/{proj['slug']}",
                "dbt_profile": proj["profile"], "severity": "ERROR", "blocking": False}})
    return docs


def write_project(pl: dict[str, Any], out_dir: str | Path, pkg: str, *, copy_projects: bool = True) -> dict[str, str]:
    """Write the Dagster project. Returns {relative path: text} of what was written (dbt project copies excluded)."""
    root = Path(out_dir)
    src = root / "src" / pkg
    files: dict[str, str] = {}
    converted = [p for p in pl["jobs"] if p["status"] == "convert"]
    eager_rules = []
    by_job = {p["dagster_job"]: p for p in pl["jobs"]}
    for proj in pl["projects"]:
        if proj["status"] == "defer":
            continue
        base = f"src/{pkg}/defs/{proj['slug']}"
        files[f"src/{pkg}/dbt_profiles/{proj['slug']}/profiles.yml"] = proj["profiles_yaml"]
        dbt_rel = f"../../../dbt_projects/{proj['slug']}"
        # without a local checkout the component YAML waits in scripts/pending_defs/ (clone_dbt_projects.sh moves it into defs/),
        # so `dg check defs` passes before the clone
        dbt_defs = f"{base}/dbt/defs.yaml" if proj.get("dbt_dir") else f"scripts/pending_defs/{proj['slug']}/defs.yaml"
        enriched = _is_enriched(proj)
        extra = dict(proj.get("enrichments") or {})
        if proj.get("upstream"):
            extra["upstream_projects"] = [_upstream_entry(n, pl, pkg, root) for n in proj["upstream"]]
        files[dbt_defs] = _dump([{
            "type": (f"{pkg}.components.dbt_cloud_enriched_project.DbtCloudEnrichedProjectComponent" if enriched
                     else f"{pkg}.components.dbt_cloud_project.DbtCloudProjectComponent"),
            "attributes": {"project": {"project_dir": dbt_rel, "profiles_dir": f"{{{{ project_root }}}}/src/{pkg}/dbt_profiles/{proj['slug']}",
                                       "profile": proj["profile"]},
                           "translation": {**({"key": KEY_RULE} if pl.get("key_rule") else {}), "group_name": proj["slug"]},
                           "op": {"name": f"{proj['slug']}_dbt"}, **extra}}],
            f"# dbt Cloud project {ref(proj)} ({proj['name']}), run by dbt Core. Models, seeds and snapshots are assets; tests are asset checks.\n"
            f"# The dbt project lives in src/{pkg}/dbt_projects/{proj['slug']} (copied, or cloned by scripts/clone_dbt_projects.sh).\n"
            + ("# Base: the registry's EnrichedDbtProjectComponent (fallback; the default is dagster_dbt.DbtProjectComponent), because this "
               "project has exposures, metrics, semantic models or refs to other dbt projects: components/dbt_cloud_enriched_project.py.\n" if enriched else ""))
        fresh: dict[str, dict[str, Any]] = {}
        for p in converted:
            if p["project_id"] != proj["id"]:
                continue
            for f in p["freshness"]:
                fresh.setdefault(f["unique_id"], f)
            folder = f"{base}/jobs/{slug(p['name'])}" + ("" if p.get("address") else f"_{p['id']}")
            if f"{folder}/defs.yaml" in files:
                folder += f"_{p['id']}"
            files[f"{folder}/defs.yaml"] = _dump(
                job_docs(p, proj, pkg), f"# dbt Cloud job {ref(p)}: {p['name']} ({p['kind']}). Differences from dbt Cloud: MIGRATION.md.\n")
            for t in p["triggers"]:
                if t.get("upstream_job") and t["mode"] == "eager":
                    eager_rules.append({"name": f"{p['dagster_job']}_after_{t['upstream_job']}", "selection": _key_selection(p["assets"]),
                                        "preset": "eager", "allow_selection": _key_selection(by_job[t["upstream_job"]]["assets"])})
        if fresh:
            files[f"{base}/freshness/defs.yaml"] = _dump(freshness_docs(proj, list(fresh.values()), pkg),
                                                         "# dbt source freshness as asset checks on the source assets (run by the jobs that ran `dbt source freshness`).\n")
    if eager_rules:
        files[f"src/{pkg}/defs/dbt_cloud_automation/defs.yaml"] = _dump(
            [{"type": "dagster_community_components.AutomationConditionApplicatorComponent", "attributes": {"preserve_existing": True, "rules": eager_rules}}],
            "# dbt Cloud job-completion triggers as asset automation (--chaining eager). Applied by defs_with_automation_rules in definitions.py.\n")
    files.update(_scaffold(pl, pkg, bool(eager_rules)))
    for rel, text in files.items():
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8", newline="\n")
    for proj in pl["projects"]:
        dest = src / "dbt_projects" / proj["slug"]
        if proj["status"] != "defer" and copy_projects and proj.get("dbt_dir") and not dest.exists():
            shutil.copytree(proj["dbt_dir"], dest, ignore=COPY_IGNORE)
    (src / "components").mkdir(parents=True, exist_ok=True)
    names = ["dbt_cloud_project.py"] + (["dbt_cloud_enriched_project.py"] if _any_enriched(pl) else [])
    for name in names:
        tmpl = Path(__file__).parent / "templates" / name
        (src / "components" / name).write_text(tmpl.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    return files


def _is_enriched(proj: dict[str, Any]) -> bool:
    return bool(proj.get("enrichments") or proj.get("upstream"))


def _any_enriched(pl: dict[str, Any]) -> bool:
    return any(_is_enriched(p) and p["status"] != "defer" for p in pl["projects"])


def _upstream_entry(name: str, pl: dict[str, Any], pkg: str, root: Path) -> dict[str, Any]:
    """One `upstream_projects` entry: the other project's folder when it is part of this conversion, else a copy of its manifest."""
    src = f"{{{{ project_root }}}}/src/{pkg}"
    up = next((p for p in pl["projects"] if p.get("dbt_name") == name and p.get("dbt_dir") and p["status"] != "defer"), None)
    if up:
        return {"name": name, "project_dir": f"{src}/dbt_projects/{up['slug']}", "profiles_dir": f"{src}/dbt_profiles/{up['slug']}", "profile": up["profile"]}
    dest = root / "src" / pkg / "dbt_manifests" / f"{name}.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(pl["upstream_manifests"][name], dest)
    return {"name": name, "manifest_path": f"{src}/dbt_manifests/{name}.json"}


def _scaffold(pl: dict[str, Any], pkg: str, eager: bool) -> dict[str, str]:
    reqs: list[str] = list(pl.get("requirements") or merge_requirements(pl["projects"]))
    deps = ["dagster", "dagster-webserver", "dagster-dg-cli", "dagster-dbt", f"dagster-community-components>={REGISTRY_MIN}", "pyyaml"] + reqs
    pyproject = (
        "[project]\n"
        f'name = "{pkg}"\n'
        'version = "0.1.0"\n'
        'description = "dbt Core orchestrated by Dagster, migrated from dbt Cloud by dbt-cloud-to-dagster"\n'
        'requires-python = ">=3.10,<3.14"\n'
        "dependencies = [\n" + "".join(f'    "{d}",\n' for d in deps) + "]\n\n"
        "[build-system]\n"
        'requires = ["hatchling"]\n'
        'build-backend = "hatchling.build"\n\n'
        "[tool.hatch.build.targets.wheel]\n"
        f'packages = ["src/{pkg}"]\n\n'
        "[tool.dg]\n"
        'directory_type = "project"\n\n'
        "[tool.dg.project]\n"
        f'root_module = "{pkg}"\n'
        f'registry_modules = ["{pkg}.components.*"]\n'
    )
    defs_py = ('from dagster import definitions\n'
               'from dagster_community_components import defs_with_automation_rules\n\n\n'
               '@definitions\n'
               'def defs():\n'
               '    # loads defs/ and applies the AutomationConditionApplicatorComponent rules (dbt Cloud job-completion triggers, --chaining eager)\n'
               '    return defs_with_automation_rules(__file__)\n') if eager else (
               'from pathlib import Path\n\n'
               'from dagster import definitions, load_from_defs_folder\n\n\n'
               '@definitions\n'
               'def defs():\n'
               '    return load_from_defs_folder(path_within_project=Path(__file__).parent)\n')
    files = {
        "pyproject.toml": pyproject,
        f"src/{pkg}/__init__.py": "",
        f"src/{pkg}/definitions.py": defs_py,
        f"src/{pkg}/defs/__init__.py": "",
        f"src/{pkg}/components/__init__.py": (
            "from .dbt_cloud_project import DbtCloudProjectComponent\n"
            + ("from .dbt_cloud_enriched_project import DbtCloudEnrichedProjectComponent\n\n"
               "__all__ = [\"DbtCloudProjectComponent\", \"DbtCloudEnrichedProjectComponent\"]\n" if _any_enriched(pl)
               else "\n__all__ = [\"DbtCloudProjectComponent\"]\n")),
        ".gitignore": "__pycache__/\n.venv/\n*.duckdb\n*.duckdb.wal\n.env\nsrc/*/dbt_projects/*/target/\nsrc/*/dbt_projects/*/dbt_packages/\n"
                      "src/*/dbt_projects/*/logs/\nsrc/*/defs/**/.local_defs_state/\n",
    }
    clones = [p for p in pl["projects"] if p["status"] != "defer" and not p.get("dbt_dir") and p["repository"].get("remote_url")]
    if clones:
        lines = ["#!/usr/bin/env bash", "# Clone each dbt Cloud project's repository into the package (run from the project root).", "set -euo pipefail"]
        for p in clones:
            br = p.get("branch")
            lines.append(f"git clone --depth 1 {'--branch ' + br + ' ' if br else ''}{p['repository']['remote_url']} /tmp/{p['slug']}_repo")
            sub = f"/{p['subdirectory'].strip('/')}" if p["subdirectory"] else ""
            lines.append(f"mkdir -p src/{pkg}/dbt_projects && cp -r /tmp/{p['slug']}_repo{sub} src/{pkg}/dbt_projects/{p['slug']} && rm -rf /tmp/{p['slug']}_repo")
            lines.append(f"mkdir -p src/{pkg}/defs/{p['slug']}/dbt && mv scripts/pending_defs/{p['slug']}/defs.yaml src/{pkg}/defs/{p['slug']}/dbt/defs.yaml")
        lines.append("echo 'Now convert again with --dbt-project <id>=src/" + pkg + "/dbt_projects/<slug> so the jobs of these projects are converted.'")
        files["scripts/clone_dbt_projects.sh"] = "\n".join(lines) + "\n"
    return files
