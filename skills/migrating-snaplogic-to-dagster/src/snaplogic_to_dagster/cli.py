"""snaplogic-to-dagster command line: show, inventory, convert."""
from __future__ import annotations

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
    """Convert .slp files (or folders of them) to a Dagster project and print each pipeline's component coverage."""
    from .convert import convert_files
    paths: list[Path] = []
    for s in sources:
        p = Path(s)
        paths += sorted(p.rglob("*.slp")) if p.is_dir() else [p]
    with Status(SKILL) as st:                 # MIGRATION_STATUS lines on stderr; status.json when MIGRATION_STATUS_FILE is set
        proj = convert_files(paths, Path(out), pkg, status=st)
    for r in proj.pipelines:
        c = r.coverage()
        click.echo(f"{r.slug}: {c['snaps']} snaps: {c['native']} native, {c['native-with-todo']} native-with-todo, {c['stub']} stub, {c['unsupported']} unsupported "
                   f"({c['native_pct']}% native, {c['converted_pct']}% converted)")
    for s in proj.skipped:
        click.echo(f"skipped {s['source']}: {s['reason']}")
    t = proj.coverage()
    click.echo(f"TOTAL {t['pipelines']} pipelines, {t['snaps']} snaps: {t['native_pct']}% native, {t['converted_pct']}% converted incl. TODO. "
               f"Converted and tested against documented behavior only; equivalence to SnapLogic is not claimed.")
