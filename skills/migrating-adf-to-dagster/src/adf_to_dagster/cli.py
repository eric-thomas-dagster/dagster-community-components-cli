from __future__ import annotations

from pathlib import Path

import click

from . import manifest as mf
from .convert import convert, render_report, write_project
from .loader import load
from .validate import execute as run_execute
from .validate import validate as run_validate



import functools

from .migration_status import Status, from_manifest

SKILL = "adf"
_ST: list[Status] = []          # the status of the command running now (MIGRATION_STATUS lines on stderr; status.json when MIGRATION_STATUS_FILE is set)


def _reported(phase: str, fresh: bool = True):
    """Report the command as a phase: started, then done (or failed on an error or a nonzero exit). `fresh` starts the counts at zero;
    otherwise they carry on from the previous command that wrote the same status file (validate keeps convert's stub count)."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            with Status(SKILL) as st:
                _ST.append(st)
                st.phase(phase, **({"done": 0, "units_total": None, "stubbed": 0, "deferred": 0} if fresh else {"done": 0}))
                try:
                    return fn(*args, **kwargs)
                finally:
                    _ST.pop()
        return wrapper
    return deco


def _report_units(path, all_done: bool = False, **fields) -> None:
    """Report a manifest's unit counts on the running command's status."""
    if not _ST:
        return
    units = mf.load(Path(path))["units"]
    _ST[-1].update(total=len(units), done=len(units) if all_done else sum(u.get("status") in ("complete", "deferred") for u in units),
                   stubbed=sum(1 for u in units if u.get("caveat") == "stub" or u.get("classification") == "NONE"),
                   deferred=sum(1 for u in units if u.get("status") == "deferred"), **fields)


@click.group()
def main() -> None:
    """Convert Azure Data Factory definitions into a Dagster project."""


def _load(path: str):
    f = load(path)
    for w in f.warnings:
        click.echo(f"warning: {w}", err=True)
    if not f.pipelines:
        raise click.ClickException(f"no pipelines found under {path} (expected git-integration JSON files or an ARM template)")
    return f


@main.command("convert")
@click.argument("factory_dir", type=click.Path(exists=True))
@click.option("--out-dir", default=None, help="Output project directory (default: ./<pkg>)")
@click.option("--pkg", default="adf_migrated", help="Python package name for the generated project")
@_reported("convert")
def convert_cmd(factory_dir: str, out_dir: str | None, pkg: str) -> None:
    """Convert the ADF JSON under FACTORY_DIR (git-integration files or an ARM export) into a Dagster project plus MIGRATION.md."""
    f = _load(factory_dir)
    result = convert(f, pkg=pkg)
    out = Path(out_dir or pkg)
    write_project(result, out, pkg)
    mf.save(mf.build_manifest(result), out / "migration_manifest.json")
    _report_units(out / "migration_manifest.json", all_done=True)
    counts: dict[str, int] = {}
    for i in result.items:
        counts[i.status] = counts.get(i.status, 0) + 1
    click.echo(f"wrote {out}/  ({', '.join(f'{v} {k}' for k, v in counts.items())})")
    from . import cutover
    cutover.write_all(mf.load(out / "migration_manifest.json"), out)
    click.echo(f"see {out}/MIGRATION.md, CONNECTIONS.md, CUTOVER.md, DEFERRED.md and .env.example (names only); then: cd {out} && uv sync && uv run dg check defs")


@main.command("inventory")
@click.argument("factory_dir", type=click.Path(exists=True))
@click.option("--out", "out_file", default="migration_manifest.json", help="Manifest path to write")
@_reported("inventory")
def inventory_cmd(factory_dir: str, out_file: str) -> None:
    """Read-only: enumerate every pipeline, trigger, linked service and data flow into a manifest (nothing is generated)."""
    result = convert(_load(factory_dir))
    manifest = mf.build_manifest(result)
    mf.save(manifest, Path(out_file))
    _report_units(out_file, all_done=True)
    by: dict[str, int] = {}
    for u in manifest["units"]:
        by[u["classification"]] = by.get(u["classification"], 0) + 1
    click.echo(f"wrote {out_file}: {len(manifest['units'])} units ({', '.join(f'{v} {k}' for k, v in sorted(by.items()))})")


@main.command("validate")
@click.argument("project", type=click.Path(exists=True, file_okay=False))
@click.option("--manifest", "manifest_file", default=None, help="Manifest (default: <project>/migration_manifest.json)")
@click.option("--advance", is_flag=True, help="Mark passing MECH units complete")
@click.option("--execute", "do_execute", is_flag=True, help="Gate 4: run every asset once in dry-run mode (web calls and SQL logged, not sent)")
@_reported("validate", fresh=False)
def validate_cmd(project: str, manifest_file: str | None, advance: bool, do_execute: bool) -> None:
    """Run gates 1-3 (and with --execute gate 4) on a generated project and compare against the manifest."""
    mpath = Path(manifest_file or Path(project) / "migration_manifest.json")
    manifest = mf.load(mpath)
    res = run_validate(Path(project), manifest)
    if _ST:
        _ST[-1].update(total=len(manifest["units"]), done=len(res.passed_units), current="gates 1-3")
    for e in res.errors:
        click.echo(e)
    for uid, problems in res.failed_units.items():
        click.echo(f"FAIL {uid}: " + "; ".join(problems))
    click.echo(f"gate1={'pass' if res.gate1 else 'FAIL'} gate2={'pass' if res.gate2 else 'FAIL'} "
               f"gate3: {len(res.passed_units)} units match, {len(res.failed_units)} mismatch")
    ex = None
    if do_execute and res.ok:
        if _ST:
            _ST[-1].update(current="gate 4: a dry run of every asset")
        ex = run_execute(Path(project))
        if ex.problem:
            click.echo(ex.problem)
        else:
            click.echo(f"gate4: {len(ex.ran)} asset(s) ran in dry-run mode: {sum(r['ok'] and not r.get('skipped') for r in ex.ran.values())} ok, {len(ex.skipped)} skipped ({', '.join(ex.skipped) or 'none'}), "
                       f"{len(ex.stubs)} stub(s) failed with ADF-CAVEAT as designed, {len(ex.by_design)} failed on an unconditional Fail activity (as in ADF), "
                       f"{len(ex.unexpected)} unexpected failure(s)")
            for a, err in ex.unexpected.items():
                click.echo(f"FAIL gate 4 {a}: {err[:300]}")
    gate4_ok = ex is None or ex.ok
    if advance and res.ok and gate4_ok:
        by_id = {u["id"]: u for u in manifest["units"]}
        n = 0
        for uid in res.passed_units:
            unit = by_id[uid]
            if ex is not None and unit["expected"].get("asset") and (not ex.ran.get(unit["expected"]["asset"], {}).get("ok") or ex.ran[unit["expected"]["asset"]].get("skipped")):
                continue
            if unit["classification"] == "MECH" and unit["status"] == "pending":
                mf.advance(manifest, uid, "gates 1-3 passed (structure matches manifest)" + ("; gate 4 dry run passed" if ex is not None else ""))
                n += 1
        mf.save(manifest, mpath)
        _report_units(mpath)
        click.echo(f"advanced {n} MECH unit(s) to complete")
    raise SystemExit(0 if res.ok and gate4_ok else 1)


@main.group("status")
def status_grp() -> None:
    """Track per-unit state in a manifest."""


@status_grp.command("summary")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
def status_summary(manifest_file: str) -> None:
    """Print the unit counts; exit nonzero while any unit is pending."""
    text, ok = mf.summary(mf.load(Path(manifest_file)))
    from_manifest(SKILL, mf.load(Path(manifest_file))["units"])
    click.echo(text)
    raise SystemExit(0 if ok else 1)


@status_grp.command("advance")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
@click.argument("unit_id")
@click.option("--evidence", required=True)
def status_advance(manifest_file: str, unit_id: str, evidence: str) -> None:
    m = mf.load(Path(manifest_file))
    mf.advance(m, unit_id, evidence)
    mf.save(m, Path(manifest_file))
    from_manifest(SKILL, m["units"])


@status_grp.command("defer")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
@click.argument("unit_id")
@click.option("--reason", required=True)
def status_defer(manifest_file: str, unit_id: str, reason: str) -> None:
    m = mf.load(Path(manifest_file))
    mf.defer(m, unit_id, reason)
    mf.save(m, Path(manifest_file))
    from_manifest(SKILL, m["units"])


@status_grp.command("reopen")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
@click.argument("unit_id")
@click.option("--reason", default="")
def status_reopen(manifest_file: str, unit_id: str, reason: str) -> None:
    m = mf.load(Path(manifest_file))
    mf.reopen(m, unit_id, reason)
    mf.save(m, Path(manifest_file))
    from_manifest(SKILL, m["units"])


@main.command("report")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--out", "out_file", default="MIGRATION.md")
def report_cmd(manifest_file: str, out_file: str) -> None:
    """Regenerate MIGRATION.md (dispositions and the Needs-your-input list) from the manifest."""
    Path(out_file).write_text(mf.render_report(mf.load(Path(manifest_file))), encoding="utf-8")
    click.echo(f"wrote {out_file}")


@main.command("cutover")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--out-dir", default=None, help="Where to write .env.example, CONNECTIONS.md, CUTOVER.md and DEFERRED.md (default: next to the manifest)")
def cutover_cmd(manifest_file: str, out_dir: str | None) -> None:
    """Regenerate the connections table, names-only .env.example, per-pipeline cutover checklist and deferred list from the manifest."""
    from . import cutover
    m = mf.load(Path(manifest_file))
    if not m.get("cutover"):
        raise click.ClickException("this manifest has no cutover record (made by an older version); re-run convert or inventory")
    click.echo("wrote " + ", ".join(cutover.write_all(m, Path(out_dir) if out_dir else Path(manifest_file).parent)))



# ---------------------------------------------------------------- the rewrite route: analyze -> prompt -> (Claude writes the unit) -> accept -> equivalence


def _build_specs(source: str, only: tuple[str, ...], manifest: dict | None) -> list[dict]:
    from .rewrite.adf_spec import build_specs
    return build_specs(load(source), only, manifest)


def _register_rewrite() -> None:
    from .rewrite.cli import add_rewrite_commands
    from .rewrite.prompt import IDIOMS
    add_rewrite_commands(main, _build_specs, IDIOMS, "a factory, Synapse workspace or Fabric workspace folder, or an ARM template")


_register_rewrite()


if __name__ == "__main__":
    main()
