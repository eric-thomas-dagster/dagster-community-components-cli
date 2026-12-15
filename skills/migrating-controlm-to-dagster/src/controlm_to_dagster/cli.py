"""controlm-to-dagster: extract / convert / status / validate, and the rewrite route: analyze / prompt rewrite / accept."""

import json
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import click

from . import report
from .convert import convert as do_convert
from .extract import load


@click.group()
def main():
    """Convert BMC Control-M job definitions (Automation API JSON, DEFTABLE XML) to a Dagster project."""


@main.command()
@click.argument("inputs", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
def extract(inputs):
    """Print the inventory of the export: folders, jobs by type, conditions, resources, warnings."""
    m = load(inputs)
    types = Counter(j.raw_type for j in m.jobs)
    print(json.dumps({"folders": {n: {"kind": f.kind, "order_method": f.order_method, "sub_folders": ["/".join(p) for p in f.sub_folders]}
                                  for n, f in m.folders.items()},
                      "jobs": len(m.jobs), "job_types": dict(types.most_common()),
                      "conditions_waited": sorted({c.name for j in m.jobs for c in j.wait_for}),
                      "conditions_added": sorted({c.name for j in m.jobs for c in j.add_events}),
                      "resources": sorted({n for j in m.jobs for n, _ in j.pools + j.locks}),
                      "connection_profiles": {n: p.type for n, p in m.profiles.items()},
                      "calendars": {n: c.type for n, c in m.calendars.items()},
                      "warnings": m.warnings}, indent=2))


@main.command()
@click.argument("inputs", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("-o", "--out", required=True, type=click.Path(file_okay=False), help="Directory of the generated project.")
@click.option("--package", default="ctm_migrated", show_default=True, help="Python package name of the project.")
@click.option("--timezone", default="UTC", show_default=True, help="IANA time zone of the Control-M server (schedules).")
@click.option("--new-day", default="0000", show_default=True, help="Control-M New Day time HHMM (jobs without FromTime fire then).")
@click.option("--partition-start", default="2026-01-01", show_default=True, help="First partition (bridge assets, and --partitions daily).")
@click.option("--force", is_flag=True, help="Replace an existing output directory.")
@click.option("--run-as", "run_as", type=click.Choice(["none", "sudo"]), default="none", show_default=True,
              help="sudo: shell jobs run as their Control-M Run-As user (shell_command_asset run_as_user; needs sudoers NOPASSWD, POSIX).")
@click.option("--remote", type=click.Choice(["none", "ssh"]), default="none", show_default=True,
              help="ssh: shell jobs with a Control-M agent host run on that host as their Run-As login through ssh_asset "
                   "(host / login / key path from env vars). Default: every step runs on the code location.")
@click.option("--partitions", type=click.Choice(["none", "daily"]), default="none", show_default=True,
              help="daily: the assets of each scheduled run get daily partitions and the schedule (restricted-day crons too) "
                   "runs the partition of its own day, so the partition key is the ODATE. Default: unpartitioned.")
@click.option("--resource-gate/--no-resource-gate", default=True, show_default=True,
              help="Converted jobs (every type, SAP included; not bridged ones) whose Control-M resources a pool cannot express (Quantity > 1, shared locks, several "
                   "resources) hold them through one ResourceGateResourceComponent. --no-resource-gate keeps pools only.")
def convert(inputs, out, package, timezone, new_day, partition_start, force, run_as, remote, partitions, resource_gate):
    """Write a Dagster project made of registry components, plus MIGRATION.md and migration_manifest.json."""
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        if not force:
            raise click.ClickException(f"{out} is not empty (use --force to replace it)")
        shutil.rmtree(out)
    m = load(inputs)
    r = do_convert(m, pkg=package, timezone=timezone, new_day=new_day, partition_start=partition_start, run_as=run_as,
                   remote=remote, partitions=partitions, resource_gate=resource_gate)
    report.write(r, m.sources, package)
    for rel, text in r.files.items():
        p = out / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    jobs = [i for i in r.items if i.kind == "job"]
    c = Counter(i.status for i in jobs)
    click.echo(f"wrote {out} ({len(r.files)} files): {len(jobs)} jobs -> " + ", ".join(f"{n} {s}" for s, n in c.most_common()))
    click.echo(f"report: {out / 'MIGRATION.md'}")


@main.group()
def status():
    """Work tracking over migration_manifest.json."""


@status.command("summary")
@click.argument("project", type=click.Path(exists=True, file_okay=False))
def status_summary(project):
    data = json.loads((Path(project) / "migration_manifest.json").read_text(encoding="utf-8"))
    units = data["units"]
    by = Counter((u["kind"], u["status"]) for u in units)
    for (k, s), n in sorted(by.items()):
        click.echo(f"{k:10} {s:24} {n}")
    pend = [u for u in units if u["state"] == "pending"]
    click.echo(f"\n{len(pend)} pending of {len(units)} units")
    for u in pend:
        click.echo(f"  [{u['classification']}] {u['id']}: {u['status']}")


def _set_state(project, unit_id, state, note):
    path = Path(project) / "migration_manifest.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    hit = [u for u in data["units"] if u["id"] == unit_id]
    if not hit:
        raise click.ClickException(f"no unit {unit_id!r}")
    hit[0]["state"] = state
    if note:
        hit[0].setdefault("review", []).append(note)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    click.echo(f"{unit_id}: {state}")


@status.command("advance")
@click.argument("project", type=click.Path(exists=True, file_okay=False))
@click.argument("unit_id")
@click.option("--note", default="")
def status_advance(project, unit_id, note):
    """Mark a unit reviewed/complete."""
    _set_state(project, unit_id, "complete", note)


@status.command("defer")
@click.argument("project", type=click.Path(exists=True, file_okay=False))
@click.argument("unit_id")
@click.option("--note", default="")
def status_defer(project, unit_id, note):
    """Mark a unit deferred (stays in Control-M for now)."""
    _set_state(project, unit_id, "deferred", note)


@main.command()
@click.argument("project", type=click.Path(exists=True, file_okay=False))
def validate(project):
    """Run `dg check defs` in the generated project (uses the dg on PATH)."""
    dg = shutil.which("dg")
    if not dg:
        raise click.ClickException("dg is not on PATH (pip install dagster-dg-cli)")
    rc = subprocess.call([dg, "check", "defs"], cwd=project)
    sys.exit(rc)


@main.command()
@click.argument("inputs", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
@click.option("-o", "--out-dir", default="rewrite", show_default=True, type=click.Path(file_okay=False), help="Where the specs go.")
@click.option("--package", default="ctm_migrated", show_default=True)
@click.option("--timezone", default="UTC", show_default=True, help="IANA time zone of the Control-M server.")
@click.option("--new-day", default="0000", show_default=True)
@click.option("--manifest", type=click.Path(exists=True, dir_okay=False), help="The converter's migration_manifest.json: stamp each unit with its rewrite folder.")
def analyze(inputs, out_dir, package, timezone, new_day, manifest):
    """Rewrite route, step 1: a facts-only spec per top-level folder (<unit>.spec.md / .spec.json) and ESTATE.md."""
    from .rewrite.spec import build_specs, render_estate_md, render_spec_md
    m = load(inputs)
    specs, estate = build_specs(m, pkg=package, timezone=timezone, new_day=new_day)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for uid, s in specs.items():
        (out / f"{uid}.spec.json").write_text(json.dumps(s, indent=2, default=str) + "\n", encoding="utf-8")
        (out / f"{uid}.spec.md").write_text(render_spec_md(s), encoding="utf-8")
    (out / "ESTATE.json").write_text(json.dumps(estate, indent=2, default=str) + "\n", encoding="utf-8")
    (out / "ESTATE.md").write_text(render_estate_md(estate, specs), encoding="utf-8")
    if manifest:
        data = json.loads(Path(manifest).read_text(encoding="utf-8"))
        for u in data["units"]:
            u.setdefault("route", "converter")
            owner = [s["unit_id"] for s in specs.values() if u["id"] in s["manifest_units"]]
            if owner:
                u["rewrite_unit"] = owner[0]
        Path(manifest).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    for uid, s in specs.items():
        click.echo(f"{out / (uid + '.spec.md')}: {len(s['jobs'])} jobs, {len(s['expected']['order_pairs'])} order pairs, {len(s['accounting'])} objects to account for")


@main.group()
def prompt():
    """Rewrite route, step 2: prompts."""


@prompt.command("rewrite")
@click.option("--spec-dir", default="rewrite", show_default=True, type=click.Path(exists=True, file_okay=False))
@click.option("--project", required=True, help="The rewrite project's directory (created by the worker if missing).")
@click.option("--package", required=True, help="Its Python package.")
@click.option("--converter-dir", default="", help="The converter's project, given to the worker as a read-only reference draft.")
def prompt_rewrite(spec_dir, project, package, converter_dir):
    """Write <unit>.prompt.md for every spec, and ESTATE.prompt.md."""
    from .rewrite.prompt import render_estate_prompt, render_prompt
    d = Path(spec_dir)
    for f in sorted(d.glob("*.spec.json")):
        s = json.loads(f.read_text(encoding="utf-8"))
        p = d / f"{s['unit_id']}.prompt.md"
        p.write_text(render_prompt(s, project, package, converter_dir), encoding="utf-8")
        click.echo(str(p))
    if (d / "ESTATE.json").exists():
        (d / "ESTATE.prompt.md").write_text(render_estate_prompt(json.loads((d / "ESTATE.json").read_text(encoding="utf-8")), project, package), encoding="utf-8")


@main.command()
@click.argument("spec_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--project", required=True, type=click.Path(exists=True, file_okay=False))
@click.option("--package", default=None, help="Default: the package under src/ that has defs/.")
@click.option("--python", default=sys.executable, show_default=True, help="Interpreter of the rewrite project's environment.")
@click.option("--manifest", type=click.Path(exists=True, dir_okay=False), help="The converter's migration_manifest.json: record the result per unit.")
@click.option("--run-commands", is_flag=True, help="Also materialize assets whose commands need the real agent.")
def accept(spec_file, project, package, python, manifest, run_commands):
    """Rewrite route, step 3: the gates. Exit 0 only when every gate passes."""
    from .rewrite.accept import record, run_gates
    s = json.loads(Path(spec_file).read_text(encoding="utf-8"))
    results = run_gates(s, Path(project), python=python, pkg=package, run_commands=run_commands)
    out = Path(spec_file).with_name(f"{s['unit_id']}.gates.json")
    out.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    for r in results:
        mark = "pass" if r["passed"] and r["ran"] else "not run" if r["passed"] else "FAIL"
        click.echo(f"{mark:8} {r['gate']}: {r['detail']}")
    if manifest:
        data = json.loads(Path(manifest).read_text(encoding="utf-8"))
        stats = record(data, s, results)
        Path(manifest).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        click.echo(f"manifest: {stats}")
    sys.exit(0 if all(r["passed"] for r in results) else 1)


if __name__ == "__main__":
    main()
