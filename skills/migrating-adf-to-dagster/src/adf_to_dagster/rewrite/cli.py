"""The rewrite route's four commands, registered on a platform's click group: `analyze`, `prompt`, `accept`, `equivalence`.

`build(path, only, manifest) -> list[spec]` is the platform's spec builder; `idioms` its lines for the prompt."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Callable

import click

from . import equivalence as eq
from .gates import annotate_manifest, format_results, record, run_gates
from .prompt import render_unit
from .spec import dump, render_md


def _load_json(p: str | None) -> dict | None:
    return json.loads(Path(p).read_text(encoding="utf-8-sig")) if p else None


def add_rewrite_commands(group: click.Group, build: Callable[..., list[dict]], idioms: list[str], source_help: str) -> None:

    @group.command("analyze")
    @click.argument("source", type=click.Path(exists=True))
    @click.option("--out-dir", default="rewrite", type=click.Path(), help="Where to write <unit>.spec.md and <unit>.spec.json")
    @click.option("--unit", "units", multiple=True, help="Only this unit (repeatable; default: every unit)")
    @click.option("--manifest", "manifest_file", default=None, type=click.Path(exists=True, dir_okay=False),
                  help="The converter's manifest: its units are stamped with the rewrite unit that covers them and route: converter")
    def analyze_cmd(source: str, out_dir: str, units: tuple[str, ...], manifest_file: str | None) -> None:
        """Write a facts-only rewrite spec per unit (deterministic; no secret value)."""
        manifest = _load_json(manifest_file)
        specs = build(source, units, manifest)
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for s in specs:
            (out / f"{s['unit_id']}.spec.json").write_text(dump(s), encoding="utf-8")
            (out / f"{s['unit_id']}.spec.md").write_text(render_md(s), encoding="utf-8")
            click.echo(f"{s['unit_id']}: {len(s['steps'])} step(s), {len(s['accounting'])} object(s) to account for, {len(s['texts'])} text(s), converter: {s['converter']['disposition']}")
        if manifest is not None:
            annotate_manifest(manifest, specs)
            Path(manifest_file).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        click.echo(f"{len(specs)} spec(s) in {out}")

    analyze_cmd.__doc__ = f"Write a facts-only rewrite spec per unit of SOURCE ({source_help})."

    @group.command("prompt")
    @click.argument("rewrite_dir", type=click.Path(exists=True, file_okay=False))
    @click.option("--package", default="my_rewrite", help="The Python package of the project the rewrite goes into")
    @click.option("--converter-dir", default=None, help="The converter's output project, named in the prompt as the reference draft")
    def prompt_cmd(rewrite_dir: str, package: str, converter_dir: str | None) -> None:
        """Write <unit>.prompt.md next to each spec: what Claude follows to write the unit from scratch."""
        d = Path(rewrite_dir)
        for f in sorted(d.glob("*.spec.json")):
            spec = json.loads(f.read_text(encoding="utf-8"))
            md = (d / f"{spec['unit_id']}.spec.md").read_text(encoding="utf-8")
            (d / f"{spec['unit_id']}.prompt.md").write_text(render_unit(spec, md, package, converter_dir, idioms), encoding="utf-8")
            click.echo(f"{spec['unit_id']}.prompt.md")

    @group.command("accept")
    @click.argument("spec_file", type=click.Path(exists=True, dir_okay=False))
    @click.option("--project", required=True, type=click.Path(exists=True, file_okay=False), help="The Dagster project the rewrite was written into")
    @click.option("--pkg", default=None, help="Its package (default: the one with a defs folder under src/)")
    @click.option("--manifest", "manifest_file", default=None, type=click.Path(exists=True, dir_okay=False), help="Record the result in this manifest")
    @click.option("--python", default=None, help="The interpreter with Dagster and the project's dependencies (default: this one)")
    @click.option("--unit-dir", default=None, type=click.Path(exists=True, file_okay=False), help="The unit's files, when they are not under src/<pkg>/defs/<unit_id>")
    @click.option("--sql-seed", default=None, type=click.Path(exists=True, dir_okay=False), help="SQL run on the gate's SQLite database before materializing (creates the tables)")
    @click.option("--sql-engine", type=click.Choice(["sqlite", "duckdb"]), default="sqlite", help="The local database SQL connections point at (duckdb has schemas, such as dbo)")
    @click.option("--no-sql", is_flag=True, help="Do not materialize assets that use a SQL connection")
    def accept_cmd(spec_file: str, project: str, pkg: str | None, manifest_file: str | None, python: str | None, unit_dir: str | None, sql_seed: str | None, sql_engine: str,
                   no_sql: bool) -> None:
        """Run the gates on a rewritten unit; exit 0 only when every gate passes."""
        spec = json.loads(Path(spec_file).read_text(encoding="utf-8"))
        results = run_gates(spec, Path(project), python or sys.executable, pkg, Path(unit_dir) if unit_dir else None, Path(sql_seed) if sql_seed else None, not no_sql, sql_engine)
        ok = all(r["passed"] for r in results)
        out = Path(spec_file).with_name(f"{spec['unit_id']}.gates.json")
        out.write_text(json.dumps({"unit": spec["unit"], "route": "rewrite", "passed": ok, "gates": results}, indent=1) + "\n", encoding="utf-8")
        if manifest_file:
            m = json.loads(Path(manifest_file).read_text(encoding="utf-8-sig"))
            stats = record(m, spec, results)
            Path(manifest_file).write_text(json.dumps(m, indent=2) + "\n", encoding="utf-8")
            click.echo(f"manifest: {stats}")
        click.echo(format_results(spec, results))
        sys.exit(0 if ok else 1)

    @group.command("equivalence")
    @click.argument("spec_files", nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False))
    @click.option("--converter-project", required=True, type=click.Path(exists=True, file_okay=False))
    @click.option("--rewrite-project", required=True, type=click.Path(exists=True, file_okay=False))
    @click.option("--python", default=None)
    @click.option("--out", "out_file", default="equivalence.md")
    def equivalence_cmd(spec_files: tuple[str, ...], converter_project: str, rewrite_project: str, python: str | None, out_file: str) -> None:
        """Compare the converter's output and the rewrite on each unit, each against the source facts."""
        res = [eq.compare(json.loads(Path(s).read_text(encoding="utf-8")), Path(converter_project), Path(rewrite_project), python or sys.executable) for s in spec_files]
        Path(out_file).write_text(eq.render_md(res), encoding="utf-8")
        Path(out_file).with_suffix(".json").write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
        click.echo(eq.render_md(res))
