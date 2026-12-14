"""controlm-to-dagster: extract / convert / status / validate."""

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
@click.option("--partition-start", default="2026-01-01", show_default=True, help="First partition of the bridge assets.")
@click.option("--force", is_flag=True, help="Replace an existing output directory.")
def convert(inputs, out, package, timezone, new_day, partition_start, force):
    """Write a Dagster project made of registry components, plus MIGRATION.md and migration_manifest.json."""
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        if not force:
            raise click.ClickException(f"{out} is not empty (use --force to replace it)")
        shutil.rmtree(out)
    m = load(inputs)
    r = do_convert(m, pkg=package, timezone=timezone, new_day=new_day, partition_start=partition_start)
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


if __name__ == "__main__":
    main()
