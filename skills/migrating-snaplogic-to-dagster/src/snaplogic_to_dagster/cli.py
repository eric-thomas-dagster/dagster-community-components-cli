"""snaplogic-to-dagster command line. Foundation only: load and inventory. There is no converter yet."""
from __future__ import annotations

from pathlib import Path

import click

from .inventory import render, scan
from .loader import SlpError, load


@click.group()
def main():
    """Assess SnapLogic .slp exports for a move to Dagster (no converter yet)."""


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
