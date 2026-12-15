from __future__ import annotations

from pathlib import Path

import click

from . import manifest as mf
from .convert import convert, write_project
from .loader import load
from .validate import execute as run_execute
from .validate import validate as run_validate



import functools

from .migration_status import Status, from_manifest

SKILL = "streamsets"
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
    """Convert StreamSets Data Collector pipelines into a Dagster project."""


def _load(path: str):
    est = load(path)
    for w in est.warnings:
        click.echo(f"warning: {w}", err=True)
    if not est.pipelines:
        raise click.ClickException(f"no pipelines found under {path} (expected Data Collector or Control Hub pipeline JSON, or a .zip of them)")
    return est


@main.command("convert")
@click.argument("export_dir", type=click.Path(exists=True))
@click.option("--out-dir", default=None, help="Output project directory (default: ./<pkg>)")
@click.option("--pkg", default="streamsets_migrated", help="Python package name for the generated project")
@click.option("--override", "overrides", multiple=True, metavar="'PIPELINE/STAGE=file.py'",
              help="Replace a stage with hand-written Python (`process(records, sdc)`; an origin: `produce(sdc)`). Repeatable.")
@click.option("--engine-tier1", "engine_action", type=click.Choice(["noop", "start"]), default=None,
              help="Also emit a StreamSetsEngineComponent that keeps every Data Collector pipeline on its engine: noop = observe only, start = materializing starts the pipeline.")
@click.option("--dataframe-route", is_flag=True, help="Emit a polars_pipeline instead of the record graph for linear pipelines whose stages it can express (not compared with a real Data Collector).")
@_reported("convert")
def convert_cmd(export_dir: str, out_dir: str | None, pkg: str, overrides: tuple[str, ...], engine_action: str | None, dataframe_route: bool) -> None:
    """Convert the pipeline JSON under EXPORT_DIR into a Dagster project plus MIGRATION.md."""
    ov = {}
    for spec in overrides:
        target, _, path = spec.rpartition("=")
        title, _, inst = target.rpartition("/")
        if not (title and inst and path):
            raise click.ClickException(f"--override expects 'PIPELINE/STAGE=file.py', got {spec!r}")
        ov[(title, inst)] = Path(path).read_text(encoding="utf-8-sig")
    try:
        result = convert(_load(export_dir), pkg=pkg, overrides=ov, engine_action=engine_action, dataframe_route=dataframe_route)
    except ValueError as e:
        raise click.ClickException(str(e))
    out = Path(out_dir or pkg)
    write_project(result, out, pkg)
    manifest = mf.build_manifest(result)
    mf.save(manifest, out / "migration_manifest.json")
    _report_units(out / "migration_manifest.json", all_done=True)
    counts: dict[str, int] = {}
    for i in result.items:
        counts[i.status] = counts.get(i.status, 0) + 1
    click.echo(f"wrote {out}/  ({', '.join(f'{v} {k}' for k, v in counts.items())})")
    from . import cutover
    cutover.write_all(manifest, out / "cutover", out / ".env.example")
    click.echo(f"wrote {out}/.env.example (names only) and {out}/cutover/ (one checklist per pipeline)")
    click.echo(f"see {out}/MIGRATION.md; then: cd {out} && uv sync && uv run dg check defs")


@main.command("inventory")
@click.argument("export_dir", type=click.Path(exists=True))
@click.option("--out", "out_file", default="migration_manifest.json")
@_reported("inventory")
def inventory_cmd(export_dir: str, out_file: str) -> None:
    """Read-only: enumerate every pipeline and every stage that needs attention into a manifest (nothing is generated)."""
    manifest = mf.build_manifest(convert(_load(export_dir)))
    mf.save(manifest, Path(out_file))
    _report_units(out_file, all_done=True)
    by: dict[str, int] = {}
    for u in manifest["units"]:
        by[u["classification"]] = by.get(u["classification"], 0) + 1
    click.echo(f"wrote {out_file}: {len(manifest['units'])} units ({', '.join(f'{v} {k}' for k, v in sorted(by.items()))})")


@main.command("validate")
@click.argument("project", type=click.Path(exists=True, file_okay=False))
@click.option("--manifest", "manifest_file", default=None)
@click.option("--advance", is_flag=True, help="Mark passing MECH units complete")
@click.option("--execute", "do_execute", is_flag=True, help="Gate 4: run every asset once in dry-run mode (reads and writes logged, not performed)")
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
            click.echo(f"gate4: {len(ex.ran)} asset(s) ran in dry-run mode: {sum(r['ok'] for r in ex.ran.values())} ok, "
                       f"{len(ex.stubs)} failed on a stub (SDC-CAVEAT) as designed, {len(ex.unexpected)} unexpected failure(s)")
            for a, err in ex.unexpected.items():
                click.echo(f"FAIL gate 4 {a}: {err[:300]}")
    gate4_ok = ex is None or ex.ok
    if advance and res.ok and gate4_ok:
        by_id = {u["id"]: u for u in manifest["units"]}
        n = 0
        for uid in res.passed_units:
            unit = by_id[uid]
            if ex is not None and unit["expected"].get("asset") and not ex.ran.get(unit["expected"]["asset"], {}).get("ok"):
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


@main.command("cutover")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--out-dir", default="cutover")
@click.option("--env-file", default=".env.example", help="Names-only environment file to write")
def cutover_cmd(manifest_file: str, out_dir: str, env_file: str) -> None:
    """Regenerate the per-pipeline cutover checklists, the connection table and .env.example (names only) from the manifest. Changes nothing else."""
    from . import cutover
    paths = cutover.write_all(mf.load(Path(manifest_file)), Path(out_dir), Path(env_file))
    click.echo(f"wrote {len(paths)} file(s) under {out_dir}/ and {env_file}")


@main.group("snapshot")
def snapshot_grp() -> None:
    """Regression guard over converter results (not a parity verdict)."""


@snapshot_grp.command("save")
@click.argument("export_dir", type=click.Path(exists=True))
@click.option("--out", "out_file", default="reference/regression-snapshot.json")
def snapshot_save(export_dir: str, out_file: str) -> None:
    from . import snapshot
    snap = snapshot.save(export_dir, Path(out_file))
    click.echo(f"wrote {out_file}: {len(snap['units'])} units")


@snapshot_grp.command("check")
@click.argument("export_dir", type=click.Path(exists=True))
@click.option("--snapshot", "snap_file", default="reference/regression-snapshot.json")
def snapshot_check(export_dir: str, snap_file: str) -> None:
    """Exit 1 when any unit is worse than in the snapshot."""
    from . import snapshot
    text, ok = snapshot.check(export_dir, Path(snap_file))
    click.echo(text)
    raise SystemExit(0 if ok else 1)


@main.command("report")
@click.argument("manifest_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--out", "out_file", default="MIGRATION.md")
def report_cmd(manifest_file: str, out_file: str) -> None:
    """Regenerate MIGRATION.md (dispositions and the Needs-your-input list) from the manifest."""
    Path(out_file).write_text(mf.render_report(mf.load(Path(manifest_file))), encoding="utf-8")
    click.echo(f"wrote {out_file}")


# ---------------------------------------------------------------- the rewrite route: analyze -> prompt -> (Claude writes the project) -> accept


@main.command("analyze")
@click.argument("export_dir", type=click.Path(exists=True))
@click.option("--out-dir", default="rewrite", type=click.Path(), help="Where to write <unit>.spec.md/.json, ESTATE.md and estate.json")
@click.option("--pipeline", "pipelines", multiple=True, help="Only these pipeline titles (repeatable; default: all)")
@click.option("--manifest", "manifest_file", default=None, type=click.Path(dir_okay=False),
              help="A converter manifest (from convert): its units are stamped with route: converter and the rewrite unit they belong to")
def analyze_cmd(export_dir: str, out_dir: str, pipelines: tuple[str, ...], manifest_file: str | None) -> None:
    """Rewrite route, step 1: write a facts-only spec per pipeline (what StreamSets holds and what the converter does with it)."""
    import json

    from .rewrite.spec import build_specs, render_estate_md, render_spec_md
    est = _load(export_dir)
    if pipelines:
        unknown = [p for p in pipelines if p not in est.pipelines]
        if unknown:
            raise click.ClickException(f"no pipeline titled {', '.join(map(repr, unknown))}; titles: {', '.join(sorted(est.pipelines))}")
    specs, estate, _ = build_specs(est)
    if pipelines:
        specs = {t: s for t, s in specs.items() if t in pipelines}
        estate = {**estate, "units": [u for u in estate["units"] if u in specs]}
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    for s in specs.values():
        (d / f"{s['unit_id']}.spec.json").write_text(json.dumps(s, indent=1, default=str) + "\n", encoding="utf-8")
        (d / f"{s['unit_id']}.spec.md").write_text(render_spec_md(s), encoding="utf-8")
    (d / "estate.json").write_text(json.dumps(estate, indent=1) + "\n", encoding="utf-8")
    (d / "ESTATE.md").write_text(render_estate_md(estate, specs), encoding="utf-8")
    if manifest_file:
        m = mf.load(Path(manifest_file))
        for u in m["units"]:
            u.setdefault("route", "converter")
            owner = next((s["unit"] for s in specs.values() if u["id"] in s["manifest_units"]), None)
            if owner:
                u["rewrite_unit"] = owner
        mf.save(m, Path(manifest_file))
    click.echo(f"wrote {len(specs)} spec(s) and ESTATE.md under {d}/")


@main.command("prompt")
@click.argument("rewrite_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--package", default="my_pkg", help="The Dagster package the rewrite goes into")
@click.option("--converter-project", "converter_dir", default=None, help="The converter's project, given to the writer as a read-only reference draft")
def prompt_cmd(rewrite_dir: str, package: str, converter_dir: str | None) -> None:
    """Rewrite route, step 2: write <unit>.prompt.md for every spec in REWRITE_DIR, and ESTATE.prompt.md."""
    import json

    from .rewrite.prompt import render_estate, render_unit
    d = Path(rewrite_dir)
    specs = {}
    for f in sorted(d.glob("*.spec.json")):
        s = json.loads(f.read_text(encoding="utf-8"))
        specs[s["unit"]] = s
        md = (d / f"{s['unit_id']}.spec.md").read_text(encoding="utf-8")
        (d / f"{s['unit_id']}.prompt.md").write_text(render_unit(s, md, package, converter_dir, str(d / f"{s['unit_id']}.spec.json")), encoding="utf-8")
    if not specs:
        raise click.ClickException(f"no *.spec.json in {d}: run `analyze` first")
    est = json.loads((d / "estate.json").read_text(encoding="utf-8")) if (d / "estate.json").exists() else {"units": sorted(specs)}
    est["units"] = [u for u in est["units"] if u in specs]
    md = (d / "ESTATE.md").read_text(encoding="utf-8") if (d / "ESTATE.md").exists() else ""
    (d / "ESTATE.prompt.md").write_text(render_estate(est, md, specs, package), encoding="utf-8")
    click.echo(f"wrote {len(specs)} prompt(s) and ESTATE.prompt.md under {d}/")


@main.command("accept")
@click.argument("spec_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--project", required=True, type=click.Path(exists=True, file_okay=False), help="The Dagster project root the rewrite was written into")
@click.option("--pkg", default=None, help="Package under src/ (default: the one that has a defs/ folder)")
@click.option("--manifest", "manifest_file", default=None, type=click.Path(exists=True, dir_okay=False), help="Record the result in this manifest")
@click.option("--python", default=None, help="Python of the project (default: <project>/.venv, else this interpreter)")
@click.option("--unit-dir", default=None, type=click.Path(exists=True, file_okay=False), help="Where the unit's code is, if not src/<pkg>/defs/<unit_id>")
@click.option("--out-dir", default=None, type=click.Path(file_okay=False), help="Where to write <unit_id>.gates.json (default: next to the spec)")
def accept_cmd(spec_file: str, project: str, pkg: str | None, manifest_file: str | None, python: str | None, unit_dir: str | None, out_dir: str | None) -> None:
    """Rewrite route, step 3: run the acceptance gates on a rewritten pipeline. Exit 0 only when every gate passes."""
    import json

    from .rewrite.accept import record, run_gates
    spec = json.loads(Path(spec_file).read_text(encoding="utf-8"))
    results = run_gates(spec, Path(project).resolve(), python, pkg, Path(unit_dir).resolve() if unit_dir else None)
    ok = all(r["passed"] for r in results)
    out = (Path(out_dir) if out_dir else Path(spec_file).parent) / f"{spec['unit_id']}.gates.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"unit": spec["unit"], "route": "rewrite", "passed": ok, "gates": results}, indent=1) + "\n", encoding="utf-8")
    for r in results:
        click.echo(f"{'pass' if r['passed'] and r['ran'] else 'n/a ' if r['passed'] else 'FAIL'}  {r['gate']}: {r['detail']}")
    if manifest_file:
        m = mf.load(Path(manifest_file))
        stats = record(m, spec, results)
        mf.save(m, Path(manifest_file))
        click.echo(f"manifest: {stats['advanced']} advanced, {stats['deferred']} deferred, {stats['kept_converter']} kept on the converter route")
    click.echo(f"pipeline {spec['unit']}: " + ("ACCEPTED (route: rewrite)" if ok else "NOT accepted: the converter's output remains the fallback") + f"; wrote {out}")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
