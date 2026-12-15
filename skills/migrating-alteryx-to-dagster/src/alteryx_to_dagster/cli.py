"""alteryx-to-dagster command line: show, inventory, convert; rewrite route: analyze, prompt, accept, equivalence."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

import click

from .loader import WorkflowError, discover, load, load_bundle
from .migration_status import Status

SKILL = "alteryx"


@click.group()
def main():
    """Assess and convert Alteryx Designer workflows (.yxmd, .yxwz, .yxmc, .yxzp) to a Dagster project (tested against documented behaviour only)."""


def _open(path: Path):
    if path.suffix.lower() in (".yxzp",):
        wfs, d = load_bundle(path)
        return wfs, d
    return [load(path)], None


@main.command("show")
@click.argument("workflow", type=click.Path(exists=True, dir_okay=False))
def show(workflow):
    """Print a workflow's tools, connections and constants."""
    try:
        wfs, d = _open(Path(workflow))
    except WorkflowError as e:
        raise click.ClickException(str(e))
    for wf in wfs:
        click.echo(f"{wf.name}  [{wf.kind} v{wf.version}]  tools={len(wf.tools)} connections={len(wf.connections)} constants={len(wf.constants)}")
        for t in wf.tools:
            flags = " (disabled container)" if t.disabled else ""
            click.echo(f"  {t.tool_id:>6}  {t.plugin or 'macro ' + t.macro}{flags}  {' '.join((t.annotation or '').split())[:60]}")
        for c in wf.connections:
            click.echo(f"  {c.origin}.{c.origin_anchor} -> {c.dest}.{c.dest_anchor}{' ' + c.name if c.name else ''}{' (wireless)' if c.wireless else ''}")
        for w in wf.warnings:
            click.echo(f"  warning: {w}")
    if d:
        from .loader import cleanup
        cleanup([d])


@main.command("inventory")
@click.argument("corpus", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("--out", type=click.Path(dir_okay=False), default=None, help="Write the markdown here instead of stdout.")
def inventory(corpus, out):
    """Count tool types (and macro calls) across workflows, with what each converts to."""
    from .tools import DROPPED_TOOLS, HANDLERS, PASSTHROUGH_TOOLS
    counts, files, failed = Counter(), 0, []
    for f in discover([Path(c) for c in corpus]):
        try:
            wfs, d = _open(f)
        except WorkflowError as e:
            failed.append(f"{f.name}: {e}")
            continue
        files += 1
        for wf in wfs:
            for t in wf.tools:
                counts[t.short if t.plugin else "Macro:" + Path(t.macro.replace('\\', '/')).name] += 1
        if d:
            from .loader import cleanup
            cleanup([d])

    def kind(name):
        if name in HANDLERS:
            return "converter"
        if name.startswith("LockIn"):
            return "in-db"
        if name in DROPPED_TOOLS or name in PASSTHROUGH_TOOLS:
            return "no asset"
        if name.startswith("Macro:"):
            return "macro"
        return "unsupported"
    lines = [f"# Alteryx tool inventory: {files} files", "", "| Tool | Count | Converter |", "|---|---|---|"]
    for name, n in counts.most_common():
        lines.append(f"| {name} | {n} | {kind(name)} |")
    lines += [""] + [f"- not read: {x}" for x in failed]
    text = "\n".join(lines) + "\n"
    if out:
        Path(out).write_text(text, encoding="utf-8")
        click.echo(f"wrote {out}: {files} files, {sum(counts.values())} tools, {len(counts)} tool types")
    else:
        click.echo(text)


@main.command("convert")
@click.argument("sources", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("--out", required=True, type=click.Path(file_okay=False), help="Output project directory.")
@click.option("--pkg", default="alteryx_migrated", show_default=True, help="Python package name of the generated project.")
@click.option("--macro-dir", multiple=True, type=click.Path(exists=True, file_okay=False), help="Extra folder to look for macros (.yxmc) in.")
def convert(sources, out, pkg, macro_dir):
    """Convert workflows (or folders of them) to a Dagster project and print each workflow's coverage."""
    from .convert import convert_paths
    from .report import coverage
    with Status(SKILL) as st:
        results = convert_paths([Path(s) for s in sources], Path(out), pkg, [Path(m) for m in macro_dir], status=st)
    cov = coverage(results)
    for w in cov["per_workflow"]:
        c = w["counts"]
        if not w["slug"]:
            click.echo(f"FAILED {w['source']}: {'; '.join(w['warnings'])}")
            continue
        click.echo(f"{w['slug']}: {w['compute_tools']} tools: {c.get('component', 0)} component, {c.get('component-with-todo', 0)} component-with-todo, "
                   f"{c.get('python', 0)} python, {c.get('python-with-todo', 0)} python-with-todo, {c.get('stub', 0)} stub, {c.get('unsupported', 0)} unsupported "
                   f"({w['component_pct']}% components, {w['converted_pct']}% converted)")
    click.echo(f"TOTAL {cov['workflows']} workflows, {cov['compute_tools']} tools: {cov['component_pct']}% registry components, {cov['converted_pct']}% converted. "
               f"See {Path(out) / 'MIGRATION.md'}. Tested against documented Alteryx behaviour only; equivalence to Alteryx is not claimed.")


# ---------------------------------------------------------------- rewrite route (SKILL.md, "Two routes")

@main.command("analyze")
@click.argument("sources", nargs=-1, required=True, type=click.Path(exists=True))
@click.option("--out-dir", required=True, type=click.Path(file_okay=False), help="Where to write <unit>.spec.md/.json and ESTATE.md.")
@click.option("--macro-dir", multiple=True, type=click.Path(exists=True, file_okay=False))
def analyze(sources, out_dir, macro_dir):
    """Rewrite route: a facts-only spec per workflow (and the estate view). Runs the converter in memory; writes no project."""
    import tempfile
    from .convert import convert_paths
    from .rewrite.spec import write_specs
    with tempfile.TemporaryDirectory() as tmp:
        results = convert_paths([Path(s) for s in sources], Path(tmp) / "p", "alteryx_migrated", [Path(m) for m in macro_dir])
        specs = write_specs(results, Path(out_dir))
    for s in specs:
        c = s["converter"]
        click.echo(f"{s['unit_id']}: {len(s['accounting'])} tools, {len(s['outputs'])} outputs, stubbed {len(c['stubbed'])}, with TODOs {len(c['with_todos'])}")
    click.echo(f"wrote {len(specs)} specs and ESTATE.md to {out_dir}")


@main.command("prompt")
@click.argument("spec_dir", type=click.Path(exists=True, file_okay=False))
@click.option("--package", default="my_pkg", show_default=True, help="Python package of the project the rewrite goes into.")
@click.option("--converter-dir", default=None, help="The converter's project, named in the prompt as the reference draft.")
def prompt(spec_dir, package, converter_dir):
    """Rewrite route: <unit>.prompt.md for every spec in SPEC_DIR, and ESTATE.prompt.md."""
    import json
    from .rewrite.prompt import render_estate, render_unit
    d = Path(spec_dir)
    specs = {}
    for f in sorted(d.glob("*.spec.json")):
        s = json.loads(f.read_text(encoding="utf-8"))
        specs[s["unit_id"]] = s
        md = f.with_name(f.name.replace(".spec.json", ".spec.md")).read_text(encoding="utf-8")
        (d / f"{s['unit_id']}.prompt.md").write_text(render_unit(s, md, package, converter_dir), encoding="utf-8")
    est = d / "ESTATE.json"
    if est.exists():
        (d / "ESTATE.prompt.md").write_text(render_estate(json.loads(est.read_text(encoding="utf-8")), (d / "ESTATE.md").read_text(encoding="utf-8"), specs, package), encoding="utf-8")
    click.echo(f"wrote {len(specs)} prompts to {d}")


@main.command("accept")
@click.argument("spec", type=click.Path(exists=True, dir_okay=False))
@click.option("--project", required=True, type=click.Path(exists=True, file_okay=False), help="Root of the project holding the rewrite.")
@click.option("--pkg", required=True, help="Its Python package.")
@click.option("--data-dir", type=click.Path(exists=True, file_okay=False), default=None, help="Sample inputs (copied; ALTERYX_DATA_DIR points at the copy).")
@click.option("--expected", type=click.Path(exists=True, file_okay=False), default=None, help="Files Alteryx wrote from the same inputs.")
@click.option("--python", default=None, help="The project's Python (default: this one).")
def accept_cmd(spec, project, pkg, data_dir, expected, python):
    """Rewrite route: run the acceptance gates; exit 0 only when every gate that ran passed."""
    from .rewrite.accept import accept
    with Status(SKILL) as st:
        st.phase("validate", total=1)
        r = accept(Path(spec).resolve(), Path(project).resolve(), pkg, Path(data_dir).resolve() if data_dir else None,
                   Path(expected).resolve() if expected else None, python)
        st.advance(current=r["unit_id"], deferred=0 if r["accepted"] else 1)
    for k, g in r["gates"].items():
        click.echo(f"{g['result']:>8}  {k}: {g['detail']}")
    g = r["gates"]
    note = ""
    if g["outputs_match_alteryx"]["result"] == "not run":
        note = (" (output files not compared with Alteryx: no --expected; checked against the answer saved in the workflow)"
                if g.get("matches_saved_answer", {}).get("result") == "pass" else " (behaviour not compared with Alteryx: no --expected)")
    click.echo(("ACCEPTED " if r["accepted"] else "NOT ACCEPTED ") + r["unit_id"] + note)
    raise SystemExit(0 if r["accepted"] else 1)


@main.command("equivalence")
@click.argument("spec", type=click.Path(exists=True, dir_okay=False))
@click.option("--converter-project", required=True, type=click.Path(exists=True, file_okay=False))
@click.option("--converter-pkg", required=True)
@click.option("--rewrite-project", required=True, type=click.Path(exists=True, file_okay=False))
@click.option("--rewrite-pkg", required=True)
@click.option("--data-dir", required=True, type=click.Path(exists=True, file_okay=False))
@click.option("--python", default=None, help="Python for the converter's project (default: this one).")
@click.option("--rewrite-python", default=None, help="Python for the rewrite's project (default: --python).")
def equivalence_cmd(spec, converter_project, converter_pkg, rewrite_project, rewrite_pkg, data_dir, python, rewrite_python):
    """Run both routes on the same inputs and compare outputs and matching assets."""
    from .rewrite.equivalence import equivalence
    r = equivalence(Path(spec).resolve(), Path(converter_project).resolve(), converter_pkg, Path(rewrite_project).resolve(), rewrite_pkg,
                    Path(data_dir).resolve(), python, rewrite_python)
    click.echo(f"converter run: {r['converter_run']}; rewrite run: {r['rewrite_run']}")
    for c in r["comparisons"]:
        click.echo(f"{c['verdict']:>16}  {c['what']}: {c['detail']}")
    click.echo(", ".join(f"{k} {v}" for k, v in r["summary"].items()))


if __name__ == "__main__":
    main()
