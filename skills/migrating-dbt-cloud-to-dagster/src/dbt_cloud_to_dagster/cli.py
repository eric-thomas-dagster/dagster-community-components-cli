"""dbt-cloud-to-dagster: move a dbt Cloud account to dbt Core orchestrated by Dagster.

    dbt-cloud-to-dagster fetch --account-id 12345 --out export/            # Admin API, token from DBT_CLOUD_API_TOKEN
    dbt-cloud-to-dagster inventory export/                                  # what is there and how each job will convert
    dbt-cloud-to-dagster convert export/ --dbt-project 101=path/to/dbt --out-dir migrated/ [--local-duckdb]
    dbt-cloud-to-dagster validate migrated/ [--execute]
    dbt-cloud-to-dagster status summary migrated/migration_manifest.json
"""

import json
import shutil
import sys
from pathlib import Path
from typing import Any

import click

from . import api, convert, loader, report, validate
from .migration_status import Status, from_manifest

SKILL = "dbt-cloud"


def _pairs(values: tuple[str, ...], what: str, exp: dict[str, Any] | None = None) -> dict[int, str]:
    """PROJECT=VALUE pairs. PROJECT is the dbt Cloud id, or the project's name or Terraform address when the input has no ids."""
    named = {str(n).lower(): pid for pid, p in ((exp or {}).get("projects") or {}).items() for n in (p["name"], convert.slug(p["name"]), p.get("address")) if n}
    out: dict[int, str] = {}
    for v in values:
        if "=" not in v:
            raise click.BadParameter(f"{what} takes PROJECT=VALUE, got {v!r}")
        k, val = v.split("=", 1)
        pid = int(k) if k.isdigit() else named.get(k.strip().lower())
        if pid is None:
            raise click.BadParameter(f"{what}: no project {k!r} (known: {', '.join(sorted(named)) or 'use the id'})")
        out[pid] = val
    return out


def _names(values: tuple[str, ...], what: str) -> dict[str, str]:
    bad = [v for v in values if "=" not in v]
    if bad:
        raise click.BadParameter(f"{what} takes NAME=PATH, got {bad[0]!r}")
    return dict(v.split("=", 1) for v in values)


def _load(export: str, tf_vars: tuple[str, ...], vars_yml: tuple[str, ...]) -> dict[str, Any]:
    try:
        return loader.load(export, var_files=list(tf_vars), vars_yml=list(vars_yml))
    except loader.ExportError as exc:
        raise click.ClickException(str(exc)) from None


def _inputs(f: Any) -> Any:
    """Options shared by `inventory` and `convert`."""
    for o in (click.option("--vars-yml", multiple=True, type=click.Path(exists=True), help="dbt-jobs-as-code variables file(s), for YAML input."),
              click.option("--tf-vars", multiple=True, type=click.Path(exists=True), help="Extra .tfvars file(s), for Terraform input."),
              click.option("--upstream-manifest", multiple=True, help="NAME=PATH: manifest.json of a dbt project that is only referred to."),
              click.option("--manifest", multiple=True, help="PROJECT=PATH of a manifest.json (instead of parsing the project)."),
              click.option("--dbt-project", multiple=True, help="PROJECT=PATH of the dbt project checkout. PROJECT is its dbt Cloud id, name or Terraform address.")):
        f = o(f)
    return f


@click.group()
@click.version_option(package_name="dbt-cloud-to-dagster")
def main() -> None:
    """Move a dbt Cloud account to dbt Core orchestrated by Dagster."""


@main.command()
@click.option("--account-id", type=int, required=True)
@click.option("--base-url", default="https://cloud.getdbt.com", show_default=True, help="Your access URL (Account settings -> Access URLs).")
@click.option("--out", "out_dir", required=True, type=click.Path(file_okay=False))
@click.option("--manifest-from-job", multiple=True, help="PROJECT_ID=JOB_ID: download that job's latest manifest.json for the project.")
def fetch(account_id: int, base_url: str, out_dir: str, manifest_from_job: tuple[str, ...]) -> None:
    """Export the account through the Admin API (GET only). The token comes from DBT_CLOUD_API_TOKEN."""
    with Status(SKILL) as st:
        st.phase("inventory", done=0)
        try:
            c = api.Client(account_id, base_url)
            counts = api.fetch(c, out_dir, manifests_from_jobs={k: int(v) for k, v in _pairs(manifest_from_job, "--manifest-from-job").items()},
                               log=lambda m: click.echo(m, err=True))
        except api.ApiError as exc:
            st.failed(str(exc))
            raise click.ClickException(str(exc)) from None
        st.done(f"fetched {counts}")
    click.echo(f"wrote {out_dir}")


@main.command()
@click.argument("export", type=click.Path(exists=True))
@_inputs
@click.option("--json", "as_json", is_flag=True)
def inventory(export: str, dbt_project: tuple[str, ...], manifest: tuple[str, ...], upstream_manifest: tuple[str, ...], tf_vars: tuple[str, ...],
              vars_yml: tuple[str, ...], as_json: bool) -> None:
    """List projects, environments and jobs, and how each job would convert. Writes nothing."""
    exp = _load(export, tf_vars, vars_yml)
    pl = convert.plan(exp, dbt_projects=_pairs(dbt_project, "--dbt-project", exp), manifests=_pairs(manifest, "--manifest", exp),
                      upstream_manifests=_names(upstream_manifest, "--upstream-manifest"))
    if as_json:
        click.echo(json.dumps(report._strip(pl), indent=2))
        return
    for p in pl["projects"]:
        click.echo(f"project {p['id']} {p['name']}: primary env {p['primary_env_name']}, dbt {p['dbt_version']}, {p['status']}"
                   + (f" ({p['reason']})" if p.get("reason") else ""))
    for q in pl["questions"]:
        click.echo(f"question: {q}")
    for j in pl["jobs"]:
        click.echo(f"  job {convert.ref(j):>6} {j['kind']:<9} {j['status']:<7} {j['class']:<4} {j['name']}"
                   + (f"  -> {j['reason']}" if j["status"] != "convert" else f"  -> {len(j['assets'])} assets, {len(j['checks'])} checks"))


@main.command(name="convert")
@click.argument("export", type=click.Path(exists=True))
@click.option("--out-dir", required=True, type=click.Path(file_okay=False))
@click.option("--package", "pkg", default="dbt_cloud_migrated", show_default=True, help="Python package name of the generated project.")
@_inputs
@click.option("--environment", multiple=True, help="PROJECT=ENVIRONMENT_ID to convert for (default: the production deployment environment).")
@click.option("--project", "only", multiple=True, type=int, help="Convert only these dbt Cloud project ids.")
@click.option("--chaining", type=click.Choice(["sensor", "eager"]), default="sensor", show_default=True,
              help="Job-completion triggers as run-status sensors (exact), or as eager asset automation.")
@click.option("--local-duckdb", is_flag=True, help="Add a local_duckdb output to profiles.yml for local runs and tests.")
@click.option("--parse-target", help="profiles.yml output used to parse the project (default: the primary environment's).")
@click.option("--force", is_flag=True, help="Overwrite a non-empty --out-dir.")
def convert_cmd(export: str, out_dir: str, pkg: str, dbt_project: tuple[str, ...], manifest: tuple[str, ...], environment: tuple[str, ...],
                upstream_manifest: tuple[str, ...], tf_vars: tuple[str, ...], vars_yml: tuple[str, ...], only: tuple[int, ...], chaining: str,
                local_duckdb: bool, parse_target: str | None, force: bool) -> None:
    """Write the Dagster project, profiles.yml, MIGRATION.md and the unit manifest."""
    out = Path(out_dir)
    if out.exists() and any(out.iterdir()):
        if not force:
            raise click.ClickException(f"{out} is not empty (pass --force to overwrite)")
        shutil.rmtree(out)
    with Status(SKILL) as st:
        st.phase("inventory", done=0)
        exp = _load(export, tf_vars, vars_yml)
        st.phase("convert", total=len(exp["jobs"]), done=0)
        pl = convert.plan(exp, dbt_projects=_pairs(dbt_project, "--dbt-project", exp), manifests=_pairs(manifest, "--manifest", exp),
                          upstream_manifests=_names(upstream_manifest, "--upstream-manifest"),
                          environments={k: int(v) for k, v in _pairs(environment, "--environment", exp).items()},
                          projects=list(only) or None, chaining=chaining, local_duckdb=local_duckdb, parse_target=parse_target)
        convert.write_project(pl, out, pkg)
        written = report.write_reports(pl, out, pkg)
        conv = sum(j["status"] == "convert" for j in pl["jobs"])
        st.update(units_done=len(pl["jobs"]), units_total=len(pl["jobs"]), deferred=sum(j["status"] != "convert" for j in pl["jobs"]))
        st.done(f"convert: {conv}/{len(pl['jobs'])} jobs converted, {len(pl['jobs']) - conv} deferred or skipped")
    click.echo(f"wrote {out} ({', '.join(written)})")
    for j in pl["jobs"]:
        click.echo(f"  job {convert.ref(j)}: {j['status']}" + (f" -> {j['dagster_job']}" if j["status"] == "convert" else f" ({j['reason']})"))


@main.command(name="validate")
@click.argument("project_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--execute", is_flag=True, help="Also launch every converted job (DuckDB targets only unless --allow-target).")
@click.option("--allow-target", help="profiles.yml output that --execute may run against even though it is not DuckDB (owner approval needed).")
@click.option("--skip-defs", is_flag=True, help="Skip `dg check defs` (gate 2).")
def validate_cmd(project_dir: str, execute: bool, allow_target: str | None, skip_defs: bool) -> None:
    """Gates: files, dg check defs, selection drift, and (with --execute) run the jobs."""
    with Status(SKILL) as st:
        st.phase("validate", done=0)
        try:
            res = validate.run(project_dir, execute=execute, allow_target=allow_target, skip_defs=skip_defs)
        except PermissionError as exc:
            st.failed(str(exc))
            raise click.ClickException(str(exc)) from None
        for e in res["files"]:
            click.echo(f"gate 1 (files): {e}", err=True)
        if "defs" in res:
            click.echo(f"gate 2 (dg check defs): {'ok' if res['defs']['ok'] else 'FAILED'}")
            if not res["defs"]["ok"]:
                click.echo(res["defs"]["tail"], err=True)
        click.echo(f"gate 3 (selection drift): {'ok' if not res['drift'] else 'FAILED'}")
        for d in res["drift"]:
            click.echo(f"  {d}", err=True)
        for r in res.get("execute", []):
            click.echo(f"gate 4 (run) {r['job']}: {'ok' if r['ok'] else 'FAILED'}")
            if not r["ok"]:
                click.echo(r["tail"], err=True)
        (st.done if res["ok"] else st.failed)("validate: " + ("all gates passed" if res["ok"] else "a gate failed"))
    sys.exit(0 if res["ok"] else 1)


@main.group()
def status() -> None:
    """Migration units: every project and job ends complete or deferred (with a reason)."""


@status.command("summary")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
def status_summary(manifest_file: str) -> None:
    counts, open_units = report.summary(manifest_file)
    from_manifest(SKILL, report.load_manifest(manifest_file)["units"])
    click.echo(" ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    for u in open_units:
        click.echo(f"  open: {u['id']} {u['name']} ({u['status']})")
    sys.exit(1 if open_units else 0)


@status.command("advance")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
@click.argument("unit_id")
@click.option("--evidence", required=True, help="What shows the unit works (a run id, a row-count comparison, ...).")
def status_advance(manifest_file: str, unit_id: str, evidence: str) -> None:
    report.set_status(manifest_file, unit_id, "complete", evidence)
    from_manifest(SKILL, report.load_manifest(manifest_file)["units"])


@status.command("defer")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
@click.argument("unit_id")
@click.option("--reason", required=True)
def status_defer(manifest_file: str, unit_id: str, reason: str) -> None:
    report.set_status(manifest_file, unit_id, "deferred", reason)
    from_manifest(SKILL, report.load_manifest(manifest_file)["units"])


if __name__ == "__main__":
    main()
