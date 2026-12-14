"""alteryx-to-dagster command line: show, inventory, convert."""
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


if __name__ == "__main__":
    main()
