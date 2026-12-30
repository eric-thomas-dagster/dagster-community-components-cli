"""MIGRATION.md, migration_report.json, migration_manifest.json, .env.example and the CI template."""

import datetime as _dt
import json
from pathlib import Path
from typing import Any

from .convert import ref

SEV = {"same": "equivalent", "changed": "behaves differently", "lost": "no Dagster equivalent"}


def _strip(pl: dict[str, Any]) -> dict[str, Any]:
    """JSON-safe copy of the plan (no resolver objects, no profiles text duplication)."""
    out = json.loads(json.dumps({k: v for k, v in pl.items()}, default=str))
    for p in out["projects"]:
        p.pop("profiles_yaml", None)
    return out


def units(pl: dict[str, Any]) -> list[dict[str, Any]]:
    """Migration units: every project and every job ends `complete` or `deferred (reason)`."""
    out = []
    for p in pl["projects"]:
        st = "deferred" if p["status"] == "defer" else "pending"
        out.append({"id": f"project:{p['id']}", "kind": "project", "name": p["name"], "class": "MECH" if p.get("dbt_dir") or p.get("manifest") else "JUDG",
                    "status": st, "reason": p.get("reason"), "evidence": None})
    for j in pl["jobs"]:
        st = {"convert": "pending", "skip": "deferred", "defer": "deferred"}[j["status"]]
        if j["kind"] in ("ci", "merge"):
            st = "pending"          # a person confirms the CI / deploy replacement before it is closed
        out.append({"id": f"job:{j['id']}", "kind": "job", "name": j["name"], "class": j["class"], "status": st, "reason": j.get("reason"),
                    "dagster_job": j["dagster_job"] if j["status"] == "convert" else None, "evidence": None})
    return out


def env_example(pl: dict[str, Any]) -> str:
    lines = ["# Environment for the migrated project. NAMES only for secrets: set values in your deployment's secret store, never in git.",
             "# Non-secret dbt Cloud environment variables carry their value in the primary environment.", "",
             "# Which profiles.yml output dbt uses (one per dbt Cloud deployment environment)", "# DBT_TARGET=", ""]
    lines.append("# dbt connection credentials (read by profiles.yml)")
    for n, desc in sorted(pl["credentials"].items()):
        lines.append(f"# {desc}\n{n}=")
    for proj in pl["projects"]:
        evs = pl["env_vars"].get(proj["id"]) or pl["env_vars"].get(str(proj["id"])) or {}
        if evs:
            lines += ["", f"# dbt Cloud environment variables of project {proj['name']} ({proj.get('primary_env_name')})"]
            for n, v in sorted(evs.items()):
                if v["secret"]:
                    lines.append(f"{n}=    # secret: value not exported" + (" (stored in clear text in dbt Cloud; treated as secret)" if v["clear_text_secret"] else ""))
                else:
                    lines.append(f"{n}={'' if v['value'] is None else v['value']}")
    return "\n".join(lines) + "\n"


def ci_template(pl: dict[str, Any], pkg: str) -> str | None:
    ci = [j for j in pl["jobs"] if j["kind"] == "ci" and j["status"] != "skip"]
    if not ci:
        return None
    steps = sorted({s for j in ci for s in j["steps"]})
    warn = ("# CHECK FIRST: this project's generate_schema_name gives some models a schema without the target's schema in it. In the production\n"
            "# database, a pull request run would write to production tables.\n"
            if any(d["code"] == "CI_WRITES_PRODUCTION" for p in pl["projects"] for d in p["differences"]) else "")
    return f"""# Replacement for dbt Cloud CI jobs ({', '.join(ref(j) + ' ' + j['name'] for j in ci)}). UNVERIFIED template: adapt and test it.
# dbt Cloud ran: {steps}
{warn}# This runs dbt Core on each pull request into its own schema, deferring unselected parents to production. It needs the production
# manifest.json: publish it from the production run (for example upload src/{pkg}/dbt_projects/<project>/target/manifest.json to object storage
# after each successful production job) and download it here. Secrets come from the CI secret store, by the names in .env.example.
name: dbt slim CI
on:
  pull_request:
jobs:
  dbt-ci:
    runs-on: ubuntu-latest
    env:
      DBT_TARGET: ci                       # add a `ci` output to profiles.yml (a copy of production with schema: "dbt_pr_${{{{ github.event.number }}}}")
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v5
      - run: uv sync
      - run: mkdir -p prod-artifacts && echo "download the production manifest.json into prod-artifacts/ here"
      - name: dbt build (changed models and children)
        working-directory: src/{pkg}/dbt_projects/<project>
        run: uv run dbt build --profiles-dir ../../dbt_profiles/<project> --select state:modified+ --defer --state ../../../../prod-artifacts
      # dbt Cloud dropped the PR schema afterwards; add a cleanup step (a run-operation macro that drops dbt_pr_<n>) on PR close.
"""


def migration_md(pl: dict[str, Any], pkg: str) -> str:
    L: list[str] = []
    a = pl["account"]
    conv = [j for j in pl["jobs"] if j["status"] == "convert"]
    L += [f"# dbt Cloud to Dagster migration: {a.get('name') or 'account'}" + (f" ({a['id']})" if a.get("id") else ""), "",
          "**dbt Core does the work; Dagster orchestrates it.** Each dbt Cloud project runs as dbt Core through `dagster_dbt.DbtProjectComponent` "
          "(here the `DbtCloudProjectComponent` subclass): models, seeds and snapshots are assets, tests are asset checks. Each dbt Cloud job is a "
          "Dagster job over the nodes it selected; schedules, job-completion triggers and source freshness are Dagster schedules, sensors and checks. "
          "Nothing in the dbt project is rewritten.", "",
          f"- Source: `{pl.get('source')}`", f"- Generated: {_dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat()}",
          f"- Jobs: {len(pl['jobs'])} in the export, {len(conv)} converted, {sum(j['status'] == 'defer' for j in pl['jobs'])} deferred, "
          f"{sum(j['status'] == 'skip' for j in pl['jobs'])} skipped", "- Every schedule and sensor is created **STOPPED**: turn each on at cutover.", ""]
    L += ["## How to run", "", "```", "uv sync", "cp .env.example .env    # then fill the values (secrets from your secret store)",
          "dg check defs", "dg dev                  # UI at http://localhost:3000", "```", "",
          "In CI and before deploying, `dg utils refresh-defs-state` compiles each dbt project's manifest (it runs `dbt parse`).", ""]
    risky = [p["name"] for p in pl["projects"] if any(d["code"] == "CI_WRITES_PRODUCTION" for d in p["differences"])]
    if risky:
        L += [f"> **Check before the first CI run:** in {', '.join(risky)}, a pull request run may write to production tables (CI_WRITES_PRODUCTION below).", ""]
    if pl.get("questions"):
        L += ["## Questions", "", "The files do not answer these. Ask, then convert again or edit the generated YAML.", ""] + [f"- {q}" for q in pl["questions"]] + [""]
    L += ["## Projects", ""]
    for p in pl["projects"]:
        L += [f"### {p['name']} (dbt Cloud project {ref(p)})", ""]
        if p["status"] == "defer":
            L += [f"Not converted: {p['reason']}", ""]
            continue
        if p.get("upstream"):
            L.append(f"- Reads models of: {', '.join(p['upstream'])}")
        L += [f"- Primary environment: {p['primary_env_name']} (`{p.get('default_target')}` output; dbt {p.get('dbt_version')})",
              f"- dbt Core requirements: {', '.join(p.get('requirements') or [])}",
              f"- dbt project: `src/{pkg}/dbt_projects/{p['slug']}` " + ("(copied)" if p.get("dbt_dir") else
                                                                         f"(clone it: scripts/clone_dbt_projects.sh, repository {p['repository'].get('remote_url')}"
                                                                         + (f", subdirectory {p['subdirectory']}" if p['subdirectory'] else "") + ")"),
              f"- profiles.yml: `src/{pkg}/dbt_profiles/{p['slug']}/profiles.yml`, profile `{p.get('profile')}`"]
        if p.get("asset_count") is not None:
            L.append(f"- dbt assets in the project: {p['asset_count']}")
        L += [f"- Note: {n}" for n in p["notes"]]
        if p["differences"]:
            L += ["", "| Difference | Kind | Detail |", "|---|---|---|"] + [f"| {d['code']} | {SEV[d['severity']]} | {d['text']} |" for d in p["differences"]]
        L.append("")
    L += ["## Jobs", ""]
    for j in pl["jobs"]:
        L += [f"### {j['name']} (job {ref(j)}, {j['kind']}, environment {j['environment']})", ""]
        if j["steps"]:
            L += ["dbt Cloud steps: " + "; ".join(f"`{s}`" for s in j["steps"]), ""]
        if j["status"] != "convert":
            L += [f"**Not converted** ({j['class']}): {j['reason']}", ""]
        else:
            L += [f"**Dagster job `{j['dagster_job']}`** ({j['class']}): {len(j['assets'])} assets, {len(j['checks'])} asset checks"
                  + (f", {len(j['freshness'])} freshness checks" if j["freshness"] else "")
                  + (f", {len(j['run_operations'])} run-operation assets" if j["run_operations"] else ""),
                  f"- Trigger: " + (f"schedule `{j['schedule']['cron']}` UTC" if j["schedule"] else "") +
                  ("; " if j["schedule"] and j["triggers"] else "") +
                  "; ".join(f"after `{t.get('upstream_job') or t['ref']}` ({'/'.join(t['statuses'])}, {t['mode']})" for t in j["triggers"]) +
                  ("on demand" if not j["schedule"] and not j["triggers"] else ""),
                  f"- Run tags: `{json.dumps(j['tags'])}`", ""]
        if j["differences"]:
            L += ["| Difference | Kind | Detail |", "|---|---|---|"] + [f"| {d['code']} | {SEV[d['severity']]} | {d['text']} |" for d in j["differences"]] + [""]
    L += ["## Account-level differences", "", "| Difference | Kind | Detail |", "|---|---|---|"]
    L += [f"| {d['code']} | {SEV[d['severity']]} | {d['text']} |" for d in pl["account_differences"]]
    L += ["", "## Cutover, per job", "",
          "1. Run the Dagster job once against a non-production target (`dbt-cloud-to-dagster validate --execute`) and compare row counts with dbt Cloud's last run.",
          "2. In a change window: turn off the dbt Cloud job's schedule / trigger (a person, in dbt Cloud), then start the Dagster schedule or sensor.",
          "3. Watch the first scheduled run. Rollback is the reverse: stop the Dagster schedule, re-enable the dbt Cloud job.",
          "4. When every job is cut over, keep the dbt Cloud account read-only until its run history is no longer needed.", "",
          "Merge jobs: Dagster deploys on merge; to rebuild changed models after a deploy, add to a `dagster_community_components.AutomationConditionApplicatorComponent`:",
          "", "```yaml", "rules:", "  - name: changed_dbt_models_after_deploy", "    selection: \"kind:dbt\"", "    preset: on_deploy_if_code_changed", "```",
          "and load definitions with `defs_with_automation_rules(__file__)`.", ""]
    return "\n".join(L)


def write_reports(pl: dict[str, Any], out_dir: str | Path, pkg: str) -> list[str]:
    root = Path(out_dir)
    written = []
    def w(rel: str, text: str) -> None:
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text, encoding="utf-8", newline="\n")
        written.append(rel)
    data = _strip(pl)
    w("migration_report.json", json.dumps(data, indent=2) + "\n")
    w("migration_manifest.json", json.dumps({"skill": "dbt-cloud", "units": units(pl)}, indent=2) + "\n")
    w("MIGRATION.md", migration_md(pl, pkg))
    w(".env.example", env_example(pl))
    ci = ci_template(pl, pkg)
    if ci:
        w("ci/dbt-slim-ci.yml", ci)
    return written


# ---------------------------------------------------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------------------------------------------------
def load_manifest(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save_manifest(path: str | Path, m: dict[str, Any]) -> None:
    Path(path).write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8", newline="\n")


def set_status(path: str | Path, unit: str, status: str, text: str) -> dict[str, Any]:
    m = load_manifest(path)
    for u in m["units"]:
        if u["id"] == unit:
            u["status"] = status
            u["evidence" if status == "complete" else "reason"] = text
            save_manifest(path, m)
            return u
    raise KeyError(f"no unit {unit!r} in {path}")


def summary(path: str | Path) -> tuple[dict[str, int], list[dict[str, Any]]]:
    m = load_manifest(path)
    counts: dict[str, int] = {}
    for u in m["units"]:
        counts[u["status"]] = counts.get(u["status"], 0) + 1
    return counts, [u for u in m["units"] if u["status"] not in ("complete", "deferred")]
