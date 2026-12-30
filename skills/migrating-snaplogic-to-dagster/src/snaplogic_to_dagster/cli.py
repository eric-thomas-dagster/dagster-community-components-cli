"""snaplogic-to-dagster command line: show, inventory, convert, and the rewrite route (analyze, prompt, accept, equivalence)."""

from pathlib import Path

import click

from .inventory import render, scan
from .loader import SlpError, load
from .migration_status import Status

SKILL = "snaplogic"


@click.group()
def main():
    """Assess and convert SnapLogic .slp exports to a Dagster project (tested against documented behavior only)."""


@main.command("show")
@click.argument("slp", type=click.Path(exists=True, dir_okay=False))
def show(slp):
    """Print a pipeline's snaps, links and parameters."""
    try:
        p = load(slp)
    except SlpError as e:
        raise click.ClickException(str(e))
    click.echo(f"{p.name or '(unnamed)'}  [{p.class_id} v{p.class_version}]  snaps={len(p.snaps)} links={len(p.links)} params={len(p.parameters)}")
    for s in p.snaps:
        acct = f"  account={s.account.ref_class_id}" if s.account else ""
        click.echo(f"  {s.instance_id[-8:]}  {s.class_id}  {s.label or ''}{acct}")
    for l in p.links:
        click.echo(f"  link {l.src_id[-8:]}.{l.src_view} -> {l.dst_id[-8:]}.{l.dst_view}{' (goto)' if l.is_goto else ''}")
    for w in p.warnings:
        click.echo(f"  warning: {w}")


@main.command("inventory")
@click.argument("corpus", type=click.Path(exists=True, file_okay=False))
@click.option("--out", type=click.Path(dir_okay=False), default=None, help="Write the markdown here instead of stdout.")
@click.option("--top", type=int, default=60, show_default=True, help="Rows in the class table; 0 = all.")
def inventory(corpus, out, top):
    """Count snap classes across every .slp under CORPUS."""
    inv = scan(Path(corpus))
    text = render(inv, top or len(inv.occurrences) or 1)
    if out:
        Path(out).write_text(text, encoding="utf-8")
        click.echo(f"wrote {out}: {inv.files} pipelines, {inv.snaps} snaps, {len(inv.occurrences)} classes")
    else:
        click.echo(text)


@main.command("convert")
@click.argument("sources", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("--out", required=True, type=click.Path(file_okay=False), help="Output project directory.")
@click.option("--pkg", default="snaplogic_project", show_default=True, help="Python package name of the generated project.")
def convert(sources, out, pkg):
    """Convert .slp files (or folders of them) to a Dagster project and print each pipeline's component coverage. Task files (.slt) beside them give the schedules."""
    from .convert import convert_files
    paths: list[Path] = []
    for s in sources:
        p = Path(s)
        paths += sorted([*p.rglob("*.slp"), *p.rglob("*.slt")]) if p.is_dir() else [p]
    with Status(SKILL) as st:                 # MIGRATION_STATUS lines on stderr; status.json when MIGRATION_STATUS_FILE is set
        proj = convert_files(paths, Path(out), pkg, status=st)
    for r in proj.pipelines:
        c = r.coverage()
        click.echo(f"{r.slug}: {c['snaps']} snaps: {c['native']} native, {c['native-with-todo']} native-with-todo, {c['stub']} stub, {c['unsupported']} unsupported "
                   f"({c['native_pct']}% native, {c['converted_pct']}% converted)" + (f"; {len(r.dropped)} not run by SnapLogic (disabled)" if r.dropped else ""))
    for s in proj.skipped:
        click.echo(f"skipped {s['source']}: {s['reason']}")
    t = proj.coverage()
    click.echo(f"TOTAL {t['pipelines']} pipelines, {t['snaps']} snaps: {t['native_pct']}% native, {t['converted_pct']}% converted incl. TODO. "
               f"Converted and tested against documented behavior only; equivalence to SnapLogic is not claimed.")


# ---- the rewrite route (SKILL.md, "Two routes"): analyze -> prompt -> (Claude writes the pipeline) -> accept -----------------------------------------
@main.command("analyze")
@click.argument("sources", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("--out-dir", default="rewrite", show_default=True, type=click.Path(file_okay=False), help="Where the specs go.")
@click.option("--manifest", type=click.Path(dir_okay=False), default=None, help="The converter's coverage.json: stamped with route: converter and each unit's spec file.")
def analyze(sources, out_dir, manifest):
    """Write a facts-only <pipeline>.spec.md/.json per pipeline and ESTATE.md, from .slp files (or folders of them)."""
    import json
    from .rewrite.spec import annotate_manifest, build_specs, expand, write_all
    paths = expand(list(sources))
    with Status(SKILL) as st:
        st.phase("inventory", total=len(paths), done=0)
        specs, estate = build_specs(paths)
        write_all(specs, estate, Path(out_dir))
        st.update(done=len(paths), message=f"analyze: {len(specs)} spec(s) written")
    for uid, s in sorted(specs.items()):
        c = s["converter"]["counts"]
        click.echo(f"{uid}: {len(s['snaps'])} snaps, converter {s['converter']['disposition']} ({c['stub']} stub, {c['unsupported']} unsupported, {c['native-with-todo']} with TODO)"
                   + (f"; rewrite reasons: {'; '.join(s['rewrite_reasons'])}" if s["rewrite_reasons"] else ""))
    for x in estate["skipped"]:
        click.echo(f"skipped {x['source']}: {x['reason']}")
    if manifest:
        mp = Path(manifest)
        m = json.loads(mp.read_text(encoding="utf-8-sig"))
        n = annotate_manifest(m, specs)
        mp.write_text(json.dumps(m, indent=1, default=str) + "\n", encoding="utf-8")
        click.echo(f"manifest {mp}: {n} pipeline(s) stamped with their spec (route: converter until a rewrite passes its gates)")
    click.echo(f"wrote {len(specs)} spec(s) and ESTATE.md to {out_dir}")


@main.command("prompt")
@click.argument("spec_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--project", default="my_project", show_default=True, help="Name of the Dagster project the worker writes.")
@click.option("--package", default="my_pkg", show_default=True, help="Its Python package.")
@click.option("--converter-dir", default=None, help="The converter's output project (a read-only reference for the worker).")
def prompt(spec_dir, project, package, converter_dir):
    """Write <pipeline>.prompt.md and ESTATE.prompt.md next to the specs in SPEC_DIR."""
    import json
    from .rewrite.prompt import render_estate, render_unit
    d = Path(spec_dir)
    specs = {}
    for f in sorted(d.glob("*.spec.json")):
        s = json.loads(f.read_text(encoding="utf-8-sig"))
        specs[s["unit_id"]] = s
        md = (d / f"{s['unit_id']}.spec.md").read_text(encoding="utf-8-sig")
        (d / f"{s['unit_id']}.prompt.md").write_text(render_unit(s, md, project, package, converter_dir), encoding="utf-8")
    if not specs:
        raise click.ClickException(f"no *.spec.json in {d}: run `snaplogic-to-dagster analyze` first")
    est = d / "estate.json"
    if est.exists():
        e = json.loads(est.read_text(encoding="utf-8-sig"))
        (d / "ESTATE.prompt.md").write_text(render_estate(e, (d / "ESTATE.md").read_text(encoding="utf-8-sig"), specs, project, package, converter_dir), encoding="utf-8")
    click.echo(f"wrote {len(specs)} prompt(s){' and ESTATE.prompt.md' if est.exists() else ''} to {d}")


@main.command("accept")
@click.argument("spec", type=click.Path(exists=True, dir_okay=False))
@click.option("--project", required=True, type=click.Path(exists=True, file_okay=False), help="Root of the rewritten Dagster project.")
@click.option("--pkg", default=None, help="Its package (default: the one folder under src/ with a defs/).")
@click.option("--python", "python", default=None, help="Interpreter with dagster (and the registry) to load the project with; default: this one.")
@click.option("--manifest", type=click.Path(dir_okay=False), default=None, help="The converter's coverage.json: gets route and the gate result.")
@click.option("--unit-dir", type=click.Path(exists=True, file_okay=False), default=None, help="The unit's source folder, if not src/<pkg>/defs/<unit_id>/.")
def accept(spec, project, pkg, python, manifest, unit_dir):
    """Run the acceptance gates on a rewritten pipeline; exit 0 only when every gate passes."""
    import json
    import sys
    from .rewrite.accept import record, run_gates, summary
    sp = Path(spec)
    s = json.loads(sp.read_text(encoding="utf-8-sig"))
    with Status(SKILL) as st:
        st.phase("validate", total=1, done=0, current=s["unit_id"])
        results = run_gates(s, Path(project), python or sys.executable, pkg, Path(unit_dir) if unit_dir else None)
        ok = summary(results)["passed"]
        (sp.parent / f"{s['unit_id']}.gates.json").write_text(json.dumps({"unit_id": s["unit_id"], **summary(results), "results": results}, indent=1) + "\n", encoding="utf-8")
        for r in results:
            click.echo(f"{'PASS' if r['passed'] and r['ran'] else 'n/a ' if r['passed'] else 'FAIL'}  {r['gate']}: {r['detail']}")
        if manifest:
            mp = Path(manifest)
            m = json.loads(mp.read_text(encoding="utf-8-sig")) if mp.exists() else {"pipelines": {}}
            what = record(m, s["unit_id"], results)
            mp.write_text(json.dumps(m, indent=1, default=str) + "\n", encoding="utf-8")
            click.echo(f"manifest {mp}: {s['unit_id']} -> route {what}")
        if ok:
            st.advance(current=s["unit_id"])
        else:
            st.failed(f"{s['unit_id']}: rewrite failed its gates")
    click.echo(f"{s['unit_id']}: {'ACCEPTED' if ok else 'NOT ACCEPTED'}")
    if not ok:
        raise SystemExit(1)


@main.command("equivalence")
@click.argument("spec", type=click.Path(exists=True, dir_okay=False))
@click.option("--converter-project", required=True, type=click.Path(exists=True, file_okay=False), help="The converter's output project.")
@click.option("--rewrite-project", required=True, type=click.Path(exists=True, file_okay=False), help="The rewritten project.")
@click.option("--python", "python", default=None, help="Interpreter with dagster and the registry; default: this one.")
@click.option("--inputs", type=click.Path(exists=True, file_okay=False), default=None, help="Input files, copied as SNAPLOGIC_FILE_ROOT for each side.")
@click.option("--force", is_flag=True, help="Run even when the pipeline uses an account or an external child (both sides then need the same live systems).")
def equivalence(spec, converter_project, rewrite_project, python, inputs, force):
    """Run both routes' assets for one pipeline on the same inputs and compare the files they write."""
    import json
    import sys
    from .rewrite.equivalence import compare
    sp = Path(spec)
    s = json.loads(sp.read_text(encoding="utf-8-sig"))
    rep = compare(s, Path(converter_project), Path(rewrite_project), python or sys.executable, Path(inputs) if inputs else None, force=force)
    (sp.parent / f"{s['unit_id']}.equivalence.json").write_text(json.dumps(rep, indent=1) + "\n", encoding="utf-8")
    click.echo(f"{s['unit_id']}: {rep['verdict']}: {rep['detail']}")
    click.echo("Both routes ran in Dagster only; nothing here ran SnapLogic, so equivalence to SnapLogic is not claimed.")
