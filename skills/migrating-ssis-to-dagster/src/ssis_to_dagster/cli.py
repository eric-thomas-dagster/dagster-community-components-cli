"""ssis-to-dagster: inventory, convert, validate, and the rewrite route (analyze, prompt, accept, equivalence)."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import click

from . import convert as C
from .parser import load


@click.group()
def main():
    """Convert SSIS packages and projects (.dtsx, .ispac, .dtproj) into a Dagster project."""


def _walk(e, out):
    for c in e.children:
        out[c.kind] += 1
        if c.kind == "DataFlow" and c.dataflow:
            for comp in c.dataflow.components.values():
                out["dataflow:" + comp.cls] += 1
        _walk(c, out)
    for h in e.handlers.values():
        out["handler:" + h.name] += 1
        _walk(h, out)


@main.command()
@click.argument("path")
def inventory(path):
    """Read-only: what the project holds (packages, tasks, data flow components, connections, parameters, environments)."""
    proj = load(path)
    counts = Counter()
    for p in proj.packages.values():
        _walk(p.root, counts)
    info = {"project": proj.name, "packages": {p.file: {"format": p.format_version, "entry_point": p.entry_point, "parameters": len(p.params),
                                                        "variables": len(p.variables), "connections": [c.name for c in p.connections], "notes": p.notes}
                                               for p in proj.packages.values()},
            "project_connections": {c.name: c.kind for c in proj.connections}, "project_parameters": [x.name for x in proj.params],
            "environments": [e.name for e in proj.environments], "counts": dict(sorted(counts.items())), "secrets_dropped": len(proj.secrets)}
    click.echo(json.dumps(info, indent=1))


@main.command()
@click.argument("path")
@click.option("--out-dir", default=None, help="Output project directory (default: ./<pkg>)")
@click.option("--pkg", default=None, help="Python package name for the generated project")
def convert(path, out_dir, pkg):
    """Convert the SSIS project at PATH (a folder, .ispac, .dtproj or .dtsx) into a Dagster project plus MIGRATION.md."""
    proj = load(path)
    pkg = pkg or C.slug(proj.name)
    out = Path(out_dir or pkg)
    results = C.convert(proj)
    manifest = C.write_project(proj, results, out, pkg)
    cov = manifest["coverage"]
    click.echo(f"wrote {out}/  ({len(results)} package(s); {cov['tasks']} tasks: {cov['component']} component, {cov['python']} Python, {cov['stub']} stub)")
    click.echo(f"see {out}/MIGRATION.md; then: cd {out} && uv sync && uv run dg check defs && uv run dg dev")


@main.command()
@click.argument("project")
@click.option("--execute", "do_exec", is_flag=True, help="Gate 4: run every asset once with SSIS_DRY_RUN=1")
def validate(project, do_exec):
    """Gates 1-3 (compile, load, assets match the manifest) and optionally gate 4 (dry run)."""
    from .validate import execute, validate as gates
    manifest = json.loads((Path(project) / "migration_manifest.json").read_text(encoding="utf-8"))
    g = gates(Path(project), manifest)
    click.echo(f"gate 1 (compile): {'ok' if g.gate1 else 'FAILED'}; gate 2 (load): {'ok' if g.gate2 else 'FAILED'}; "
               f"gate 3 (assets): {len(g.passed_units)} ok, {len(g.failed_units)} failed")
    for e in g.errors:
        click.echo("  " + e)
    for u, probs in g.failed_units.items():
        click.echo(f"  {u}: {'; '.join(probs)}")
    ok = g.ok
    if do_exec and ok:
        ex = execute(Path(project))
        click.echo(f"gate 4 (dry run): {len(ex.ran) - len(ex.stubs) - len(ex.unexpected)} ok, {len(ex.stubs)} stub, {len(ex.unexpected)} unexpected"
                   + (f", {len(ex.skipped)} skipped (no dry run: DataFrame components)" if ex.skipped else "") + (f"; {ex.problem}" if ex.problem else ""))
        for a, err in ex.unexpected.items():
            click.echo(f"  {a}: {err[:300]}")
        ok = ok and ex.ok
    raise SystemExit(0 if ok else 1)


def _build_specs(source: str, only: tuple[str, ...], manifest: dict | None) -> list[dict]:
    from .rewrite.ssis_spec import build_specs
    return build_specs(load(source), only, manifest)


def _register_rewrite() -> None:
    from adf_to_dagster.rewrite.cli import add_rewrite_commands

    from .rewrite.ssis_spec import IDIOMS
    add_rewrite_commands(main, _build_specs, IDIOMS, "an SSIS project folder, .ispac, .dtproj or .dtsx")


_register_rewrite()


if __name__ == "__main__":
    main()
