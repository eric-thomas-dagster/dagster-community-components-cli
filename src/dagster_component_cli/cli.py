"""Click-based CLI for `dagster-component`."""

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

from . import __version__
from .installer import (
    InstallError,
    fetch_component_files,
    file_url_for,
    install_command,
    install_requirements,
    package_installed,
    parse_component_ref,
    project_python,
    remove_component,
    write_files,
    write_marker,
)
from .project import (
    detect_canonical_layout,
    find_project_root,
    installed_components,
    resolve_defs_dir,
    resolve_install_dir,
)
from .registry import Registry, fetch_file
from .templates import CLAUDE_MD, COPILOT_INSTRUCTIONS, CURSORRULES


def _make_streams_unicode_safe() -> None:
    """Keep output glyphs (✓ ✗ ⚠ ·) from crashing the CLI.

    On Windows, a piped or redirected stdout/stderr defaults to the ANSI code
    page (cp1252), which cannot encode them: rich raised UnicodeEncodeError
    *after* the work was done, so commands like `add --as-package` exited
    non-zero although they had succeeded. Piped output switches to UTF-8 (what
    agents and CI read); a console that can't encode keeps its encoding and
    replaces the glyph instead of raising.
    """
    for stream in (sys.stdout, sys.stderr):
        encoding = getattr(stream, "encoding", None) or "ascii"
        try:
            "✓✗⚠·→".encode(encoding)
            continue
        except (UnicodeEncodeError, LookupError):
            pass
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            if stream.isatty():
                reconfigure(errors="replace")
            else:
                reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass


_make_streams_unicode_safe()
console = Console()
err = Console(stderr=True, style="red")


def _resolve_alias(registry: Registry, cid: str) -> str:
    """Map a renamed component id to its current id, printing a one-line notice."""
    new = registry.resolve_alias(cid)
    if new != cid:
        err.print(f"[yellow]![/yellow] '{cid}' was renamed to '{new}' - using '{new}'.", style="yellow")
    return new


# ── Top-level group ───────────────────────────────────────────────────────────


@click.group(
    help="Search, install, and manage Dagster community components.\n\n"
         "Registry: https://dagster-component-ui.vercel.app/",
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.version_option(__version__, "-V", "--version", prog_name="dagster-component")
@click.option(
    "--registry-url",
    envvar="DAGSTER_COMPONENT_REGISTRY_URL",
    help="Override the default registry URL. Also reads DAGSTER_COMPONENT_REGISTRY_URL.",
)
@click.option(
    "--refresh",
    is_flag=True,
    help="Force-refresh the cached registry manifest.",
)
@click.pass_context
def main(ctx: click.Context, registry_url: str | None, refresh: bool) -> None:
    ctx.ensure_object(dict)
    ctx.obj["registry"] = Registry(url=registry_url, force_refresh=refresh)


# ── add ────────────────────────────────────────────────────────────────────────


@main.command()
@click.argument("component_id", required=False)
@click.option(
    "--from-plan",
    "from_plan",
    type=click.Path(dir_okay=False, allow_dash=True),
    help=(
        "Install several components in one call from a JSON plan file ('-' reads "
        "stdin): {\"components\": [{\"id\": ..., \"target_dir\": ..., "
        "\"attributes\": {...}}]}. Implies --as-package. Each component's final "
        "defs.yaml is written directly (no placeholder stub) and the union of their "
        "requirements is installed in ONE package-manager call."
    ),
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="With --from-plan: print a JSON summary on stdout (progress goes to stderr).",
)
@click.option("--target-dir", help="Install to this directory instead of the default location.")
@click.option("--force", is_flag=True, help="Overwrite an existing non-empty target directory.")
@click.option(
    "--no-install",
    is_flag=True,
    help="Skip installing the component's pip requirements.",
)
@click.option(
    "--auto-install",
    is_flag=True,
    help="Install pip requirements without prompting.",
)
@click.option(
    "--yes",
    is_flag=True,
    help="Skip confirmation prompts (for non-interactive/scripted use). Unlike "
    "--auto-install, this does not change pip-install behavior.",
)
@click.option(
    "--manager",
    type=click.Choice(["auto", "uv", "pip"]),
    default="auto",
    show_default=True,
    help="Package manager to use for requirements install.",
)
@click.option(
    "--as-package",
    is_flag=True,
    help=(
        "Install via the dagster-community-components PyPI package instead of "
        "copying files into the project. Writes a stub defs.yaml that uses "
        "`type: dagster_community_components.<X>Component`."
    ),
)
@click.option(
    "--no-stub-attributes",
    is_flag=True,
    help=(
        "With --as-package, write only the bare `type:` line (no `attributes:` "
        "block at all) instead of a generated stub. Use this when you'd rather "
        "fill in every field yourself than have the CLI guess at placeholders "
        "that may not fit your config (e.g. a component where two fields are "
        "mutually exclusive)."
    ),
)
@click.pass_context
def add(
    ctx: click.Context,
    component_id: str | None,
    from_plan: str | None,
    as_json: bool,
    target_dir: str | None,
    force: bool,
    no_install: bool,
    auto_install: bool,
    yes: bool,
    manager: str,
    as_package: bool,
    no_stub_attributes: bool,
) -> None:
    """Install a component into your project.

    Two modes:

      Default (file-copy):
        Files land at <project>/components/<category>/<id>/. Self-contained,
        easy to inspect or modify in-place, no pypi dependency.

      --as-package:
        Verifies dagster-community-components is installed, then writes a stub
        defs.yaml that references the component via its dotted Python type.
        No file copy. Best when you don't want hundreds of vendored files in
        version control. The stub only includes a placeholder for attributes
        the component's schema actually marks as required (see
        --no-stub-attributes to skip even that).

    Concurrency note: running `add` for the SAME component id/target
    concurrently is safe — the second invocation now gets a clear
    "already exists" error instead of silently racing the first. Running
    `add` for DIFFERENT components concurrently in the same create-dagster
    project is also safe on platforms with `fcntl` (the shared
    `components/__init__.py` re-export file is updated under a lock); on
    platforms without `fcntl`, prefer running them serially.

    Examples:

        dagster-component add s3_parquet_io_manager                 # latest
        dagster-component add s3_parquet_io_manager@v1.2.0           # pinned to a tag
        dagster-component add one_hot_encoding@a1b2c3d               # pinned to a commit SHA
        dagster-component add postgres_resource --as-package         # use the pypi package
        dagster-component add s3_parquet_io_manager --yes            # non-interactive/scripted use
        dagster-component add --from-plan plan.json --auto-install   # several at once
    """
    if from_plan:
        if component_id:
            raise click.UsageError("Give either COMPONENT_ID or --from-plan, not both.")
        if target_dir:
            raise click.UsageError("--target-dir is per component in --from-plan (each entry's target_dir).")
        _add_from_plan(
            ctx,
            from_plan,
            force=force,
            no_install=no_install,
            auto_install=auto_install,
            yes=yes,
            manager=manager,
            as_json=as_json,
        )
        return
    if not component_id:
        raise click.UsageError("Missing argument 'COMPONENT_ID' (or use --from-plan).")
    if as_json:
        raise click.UsageError("--json only applies to --from-plan.")
    if as_package:
        _add_as_package(
            ctx,
            component_id,
            target_dir=target_dir,
            force=force,
            no_install=no_install,
            auto_install=auto_install,
            yes=yes,
            manager=manager,
            no_stub_attributes=no_stub_attributes,
        )
        return
    if no_stub_attributes:
        err.print(
            "[yellow]⚠[/yellow] --no-stub-attributes only applies to --as-package "
            "(default installs copy the component's own example.yaml verbatim, "
            "there's no generated stub to suppress)."
        )
    cid, ref = parse_component_ref(component_id)
    registry: Registry = ctx.obj["registry"]
    cid = _resolve_alias(registry, cid)
    component = registry.get(cid)
    if not component:
        err.print(f"[red]✗[/red] Component not found: [bold]{cid}[/bold]")
        suggestions = registry.search(cid)[:5]
        if suggestions:
            err.print("\nDid you mean:")
            for s in suggestions:
                err.print(f"  • {s.get('id')} — {s.get('name')}")
        sys.exit(1)

    project_root = find_project_root()
    install_dir = resolve_install_dir(project_root, component, target_dir=target_dir)
    # Canonical layout: class files land in `src/<pkg>/components/<id>/`,
    # instance YAML lands separately in `src/<pkg>/defs/<id>/defs.yaml`.
    # We detect via the project_root so we can do the post-install split
    # only when the user is in a `create-dagster` project.
    canonical_pkg: str | None = (
        detect_canonical_layout(project_root) if project_root and not target_dir else None
    )
    canonical_defs_dir: Path | None = (
        resolve_defs_dir(project_root, canonical_pkg, cid) if canonical_pkg else None
    )

    pin_label = f"[bold]{cid}[/bold]" + (f" [dim]@ {ref}[/dim]" if ref else "")
    console.print(f"[green]✓[/green] Found {pin_label} in the registry")
    if project_root:
        console.print(f"[green]✓[/green] Detected project at [dim]{project_root}[/dim]")
    console.print(f"[green]✓[/green] Will install to: [dim]{install_dir}[/dim]")
    if canonical_defs_dir:
        console.print(f"[green]✓[/green] defs.yaml: [dim]{canonical_defs_dir}/defs.yaml[/dim]")

    # Fetch files (at the pinned ref if specified)
    try:
        files = fetch_component_files(component, ref=ref)
    except InstallError as e:
        err.print(f"[red]✗[/red] {e}")
        sys.exit(1)

    console.print(f"\nFiles to add ({len(files)}):")
    for name, content in sorted(files.items()):
        console.print(f"  • {name} [dim]({len(content):,} B)[/dim]")

    # Determine and show pip requirements
    pip_packages: list[str] = []
    if "requirements.txt" in files:
        # Parse requirements bytes directly (file isn't on disk yet)
        for line in files["requirements.txt"].decode("utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                pip_packages.append(line)
    if pip_packages:
        console.print(f"\nDependencies ({len(pip_packages)}):")
        for p in pip_packages:
            console.print(f"  • {p}")

    # Confirm unless explicitly auto / forced / --yes
    if not auto_install and not yes and not click.confirm("\nContinue?", default=True):
        console.print("[yellow]Aborted.[/yellow]")
        sys.exit(1)

    # Write files + marker (records pinned ref so future tooling can compare)
    try:
        written = write_files(install_dir, files, force=force)
        write_marker(install_dir, component, ref=ref)
        # Inject yaml-language-server schema link into example.yaml so editors
        # give autocomplete + validation against the component's schema.json
        # without any plugin or local server.
        if "example.yaml" in files and "schema.json" in files:
            _inject_schema_comment(install_dir / "example.yaml", component, ref=ref)
        # In a create-dagster project, split the install into the canonical
        # two-folder layout: class files stay in `src/<pkg>/components/<id>/`
        # (where install_dir was routed) and the instance defs.yaml lands in
        # `src/<pkg>/defs/<id>/defs.yaml` so dg autoloads it.
        if canonical_pkg and canonical_defs_dir is not None:
            _canonicalize_install(install_dir, canonical_defs_dir, canonical_pkg, cid)
        # Keep `components/__init__.py` re-exports in sync so the new class
        # shows up in the Dagster UI's Components tab (entry-point-driven
        # discovery only sees top-level attributes of the entry-point target).
        if canonical_pkg and project_root is not None:
            components_dir = project_root / "src" / canonical_pkg / "components"
            if components_dir.is_dir():
                _sync_components_init(components_dir)
    except InstallError as e:
        err.print(f"[red]✗[/red] {e}")
        sys.exit(1)
    console.print(f"\n[green]✓[/green] Wrote {len(written)} files")

    # Install pip requirements
    if pip_packages and not no_install:
        console.print(f"\nInstalling {len(pip_packages)} package(s)...")
        rc = install_requirements(pip_packages, manager=manager)
        if rc != 0:
            err.print(f"[yellow]⚠[/yellow] pip install exited with code {rc}. Resolve manually:")
            err.print(f"   pip install {' '.join(pip_packages)}")
        else:
            console.print("[green]✓[/green] Dependencies installed")

    _print_next_steps(component, install_dir, canonical_pkg=canonical_pkg, defs_dir=canonical_defs_dir)


# ── search ─────────────────────────────────────────────────────────────────────


@main.command()
@click.argument("query")
@click.option("--category", help="Filter by category (e.g. resource, io_manager, sensor).")
@click.option(
    "--produces",
    help=(
        "Filter by the Dagster primitive the component emits: asset | multi_asset | "
        "asset_check | job | schedule | sensor | resource | io_manager | partitions_def."
    ),
)
@click.option("--limit", type=int, default=20, show_default=True)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help=(
        "Emit machine-readable JSON: list of "
        "{id, score, matched_fields, matched_terms, category, produces, description}. "
        "For automations that need to pick the top hit deterministically."
    ),
)
@click.pass_context
def search(
    ctx: click.Context,
    query: str,
    category: str | None,
    produces: str | None,
    limit: int,
    as_json: bool,
) -> None:
    """Search the community registry.

    Multi-term AND across id, name, description, tags, keywords, agent_hints
    (when_to_use / example_prompts / anti_uses / typical_upstream / …),
    consumes, provides, and pip deps. Ranked by field-weighted score
    (id > keywords > name > tags > agent_hints.primary > description).

    Example: dagster-component search snowflake
    Example: dagster-component search "kafka upsert"
    Example: dagster-component search "" --produces schedule
    Example: dagster-component search rest --json    # machine-readable
    """
    registry: Registry = ctx.obj["registry"]
    scored = registry.search(
        query, category=category, produces=produces, with_scores=True
    )

    if as_json:
        # Emit compact JSON — deterministic ordering, no console-formatting escape
        # codes. Cap at `--limit` even in JSON to match table behavior.
        payload = [
            {
                "id": c.get("id"),
                "score": s,
                "matched_fields": sorted(matched.keys()),
                "matched_terms": sorted({t for lst in matched.values() for t in lst}),
                "category": c.get("category"),
                "produces": c.get("produces") or [],
                "description": c.get("description") or "",
                "validation_level": (c.get("validation") or {}).get("level"),
            }
            for c, s, matched in scored[:limit]
        ]
        click.echo(json.dumps(payload, indent=2))
        return

    if not scored:
        filters = []
        if category:
            filters.append(f"category={category}")
        if produces:
            filters.append(f"produces={produces}")
        filter_str = f" ({', '.join(filters)})" if filters else ""
        console.print(f"No components match [bold]{query or '*'}[/bold]{filter_str}.")
        sys.exit(0)

    table = Table(
        title=f"{len(scored)} match(es) for '{query or '*'}'", show_lines=False
    )
    table.add_column("Score", style="yellow", justify="right", no_wrap=True)
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Category", style="magenta")
    table.add_column("Produces", style="green")
    table.add_column("Description")

    for c, score, _matched in scored[:limit]:
        table.add_row(
            str(score) if score > 0 else "—",
            c.get("id", "?"),
            c.get("category", "?"),
            ",".join(c.get("produces") or []),
            (c.get("description") or "")[:80],
        )
    console.print(table)
    if len(scored) > limit:
        console.print(
            f"[dim]+ {len(scored) - limit} more (use --limit to expand, "
            f"--json for machine-readable output)[/dim]"
        )


# ── analyze-schedules ─────────────────────────────────────────────────────────


@main.command("analyze-schedules")
@click.option("--project-dir", "-p", default=".", help="Path to the Dagster project (default: cwd).")
@click.option("--output", "-o", default="automation_conditions_proposal.yaml", help="Output YAML path.")
@click.option("--stdout", is_flag=True, help="Print YAML to stdout instead of writing a file.")
def analyze_schedules(project_dir: str, output: str, stdout: bool) -> None:
    """Analyze existing schedules + jobs and recommend AutomationConditionApplicator rules.

    Converts imperative Dagster scheduling (ScheduleDefinition + jobs) into a proposed
    declarative AutomationConditionApplicatorComponent rules block, plus a plan of
    which schedules to disable and which jobs to keep manual/sensor-only.
    """
    from .automation_analyzer import analyze, render_report, render_yaml
    try:
        result = analyze(Path(project_dir).resolve())
    except Exception as e:
        err.print(f"[red]✗[/red] {e}")
        sys.exit(1)

    yaml_text = render_yaml(result)
    if stdout:
        console.print(yaml_text)
    else:
        out_path = Path(output)
        if not out_path.is_absolute():
            out_path = Path(project_dir).resolve() / out_path
        out_path.write_text(yaml_text, encoding="utf-8")
        console.print(f"[green]✓[/green] Wrote {out_path}")

    console.print(render_report(result))


# ── info ───────────────────────────────────────────────────────────────────────


@main.command()
@click.argument("component_id")
@click.pass_context
def info(ctx: click.Context, component_id: str) -> None:
    """Show details for a registry component (description, deps, files).

    Accepts `id@ref` to display URLs at a specific commit / tag / branch.
    """
    cid, ref = parse_component_ref(component_id)
    registry: Registry = ctx.obj["registry"]
    cid = _resolve_alias(registry, cid)
    c = registry.get(cid)
    if not c:
        err.print(f"[red]✗[/red] Component not found: [bold]{cid}[/bold]")
        sys.exit(1)

    console.print(f"\n[bold cyan]{c.get('id')}[/bold cyan]  [dim]({c.get('category')})[/dim]")
    console.print(f"[bold]{c.get('name', '')}[/bold]")
    console.print(f"\n{c.get('description', '')}")

    if c.get("tags"):
        console.print(f"\n[dim]Tags:[/dim] {', '.join(c['tags'])}")

    console.print(f"\n[dim]Ref:[/dim] {ref or 'main'}")
    console.print("[dim]URLs:[/dim]")
    for key in ("readme_url", "component_url", "schema_url", "example_url", "requirements_url"):
        url = c.get(key)
        if url:
            if ref:
                url = url.replace("/main/", f"/{ref}/", 1)
            console.print(f"  {key}: [dim]{url}[/dim]")


# ── schema ─────────────────────────────────────────────────────────────────────


@main.command()
@click.argument("component_id")
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["json", "pretty"]),
    default="pretty",
    show_default=True,
    help="Output format. 'json' is jq-friendly; 'pretty' is human-readable.",
)
@click.pass_context
def schema(ctx: click.Context, component_id: str, fmt: str) -> None:
    """Print a component's attribute schema (the contents of its schema.json).

    Useful for AI coding assistants generating YAML — pipe to your favorite
    JSON tool, or just read it. Accepts `id@ref` to fetch the schema at a
    specific commit / tag / branch.

        dagster-component schema postgres_resource | jq .attributes
        dagster-component schema s3_parquet_io_manager@v1.2.0
    """
    import json as _json

    cid, ref = parse_component_ref(component_id)
    registry: Registry = ctx.obj["registry"]
    cid = _resolve_alias(registry, cid)
    c = registry.get(cid)
    if not c:
        err.print(f"[red]✗[/red] Component not found: [bold]{cid}[/bold]")
        sys.exit(1)
    try:
        url = file_url_for(c, "schema.json", ref=ref)
        raw = fetch_file(url)
        data = _json.loads(raw)
    except Exception as e:
        err.print(f"[red]✗[/red] Could not fetch schema for {cid}: {e}")
        sys.exit(1)

    if fmt == "json":
        click.echo(_json.dumps(data, indent=2))
        return

    # Pretty mode
    console.print(f"\n[bold cyan]{data.get('name', cid)}[/bold cyan]  [dim]({cid})[/dim]")
    if data.get("description"):
        console.print(data["description"])
    attrs = data.get("attributes", {}) or {}
    if attrs:
        console.print(f"\n[bold]Attributes ({len(attrs)})[/bold]")
        table = Table(show_lines=False)
        table.add_column("Field", style="cyan", no_wrap=True)
        table.add_column("Type", style="magenta")
        table.add_column("Required", style="yellow")
        table.add_column("Default", style="dim")
        table.add_column("Description")
        for name, spec in attrs.items():
            table.add_row(
                name,
                str(spec.get("type", "?")),
                "yes" if spec.get("required") else "",
                "" if spec.get("default") in (None, "null") else str(spec.get("default")),
                (spec.get("description") or "")[:80],
            )
        console.print(table)


# ── list ───────────────────────────────────────────────────────────────────────


@main.command(name="list")
@click.option(
    "--available",
    is_flag=True,
    help="List all components in the registry (instead of installed ones).",
)
@click.option("--category", help="Filter --available by category.")
@click.pass_context
def list_cmd(ctx: click.Context, available: bool, category: str | None) -> None:
    """List components installed in the current project, or `--available` to list all in the registry."""
    registry: Registry = ctx.obj["registry"]

    if available:
        items = registry.components
        if category:
            items = [c for c in items if c.get("category") == category]
        if not items:
            console.print("Registry is empty.")
            return

        table = Table(title=f"Available components ({len(items)})")
        table.add_column("ID", style="cyan")
        table.add_column("Category", style="magenta")
        table.add_column("Name")
        for c in items:
            table.add_row(c.get("id", "?"), c.get("category", "?"), c.get("name", ""))
        console.print(table)

        # category breakdown
        cats = registry.categories()
        console.print("\n[bold]By category:[/bold]")
        for cat, n in cats:
            console.print(f"  {cat}: {n}")
        return

    # Default: list installed in current project
    project_root = find_project_root() or Path.cwd()
    installed = installed_components(project_root)
    if not installed:
        console.print(f"No community components installed under [dim]{project_root}[/dim].")
        console.print("Try: [bold]dagster-component list --available[/bold]")
        return

    table = Table(title=f"Installed under {project_root}")
    table.add_column("ID", style="cyan")
    table.add_column("Category", style="magenta")
    table.add_column("Path")
    table.add_column("Installed", style="dim")
    for c in installed:
        table.add_row(
            c.get("id", "?"),
            c.get("category", "?"),
            c.get("_path", "?"),
            (c.get("installed_at") or "")[:10],
        )
    console.print(table)


# ── remove ─────────────────────────────────────────────────────────────────────


@main.command()
@click.argument("component_id")
@click.option("--target-dir", help="Path to the component directory (skips auto-locate).")
@click.option("--yes", is_flag=True, help="Skip confirmation prompt.")
@click.pass_context
def remove(ctx: click.Context, component_id: str, target_dir: str | None, yes: bool) -> None:
    """Remove a previously-installed component."""
    if target_dir:
        path = Path(target_dir).resolve()
    else:
        project_root = find_project_root() or Path.cwd()
        matches = [c for c in installed_components(project_root) if c.get("id") == component_id]
        if not matches:
            err.print(f"[red]✗[/red] No installed component named [bold]{component_id}[/bold]")
            sys.exit(1)
        if len(matches) > 1:
            err.print(
                f"[red]✗[/red] Multiple installs of '{component_id}' found. "
                f"Use --target-dir to disambiguate:"
            )
            for m in matches:
                err.print(f"  • {project_root / m['_path']}")
            sys.exit(1)
        path = project_root / matches[0]["_path"]

    # In the canonical split layout, `path` points at the components/<id>/
    # dir; the paired defs/<id>/ dir holds the instance YAML. Find and
    # offer to remove both atomically.
    paired_defs_path: Path | None = None
    if path.name == component_id and path.parent.name == "components":
        candidate = path.parent.parent / "defs" / component_id
        if candidate.is_dir():
            paired_defs_path = candidate

    console.print(f"Will remove: [dim]{path}[/dim]")
    if paired_defs_path is not None:
        console.print(f"Will remove: [dim]{paired_defs_path}[/dim]")
    if not yes and not click.confirm("Continue?", default=False):
        console.print("[yellow]Aborted.[/yellow]")
        sys.exit(1)

    try:
        remove_component(path)
    except InstallError as e:
        err.print(f"[red]✗[/red] {e}")
        sys.exit(1)
    console.print(f"[green]✓[/green] Removed {path}")
    if paired_defs_path is not None:
        import shutil
        shutil.rmtree(paired_defs_path)
        console.print(f"[green]✓[/green] Removed {paired_defs_path}")


# ── update ─────────────────────────────────────────────────────────────────────


@main.command()
@click.argument("component_id")
@click.option("--target-dir", help="Path to the component directory (skips auto-locate).")
@click.option(
    "--no-install",
    is_flag=True,
    help="Skip re-installing the component's pip requirements after update.",
)
@click.option(
    "--auto-install",
    is_flag=True,
    help="Re-install pip requirements without prompting.",
)
@click.option(
    "--manager",
    type=click.Choice(["auto", "uv", "pip"]),
    default="auto",
    show_default=True,
    help="Package manager to use for requirements install.",
)
@click.pass_context
def update(
    ctx: click.Context,
    component_id: str,
    target_dir: str | None,
    no_install: bool,
    auto_install: bool,
    manager: str,
) -> None:
    """Re-fetch a component's files from the registry, overwriting in place.

    Also re-installs the component's pip requirements (matching `add`) since a
    component update may add / bump / drop deps and the venv should stay in sync.
    Use `--no-install` to skip.

    Accepts `id@ref` to bump or change the pinned ref:

        dagster-component update postgres_resource              # → main
        dagster-component update postgres_resource@v1.3.0        # → bump pin
    """
    cid, ref = parse_component_ref(component_id)
    registry: Registry = ctx.obj["registry"]
    cid = _resolve_alias(registry, cid)
    component = registry.get(cid)
    if not component:
        err.print(f"[red]✗[/red] Component not found: [bold]{cid}[/bold]")
        sys.exit(1)

    if target_dir:
        path = Path(target_dir).resolve()
    else:
        project_root = find_project_root() or Path.cwd()
        matches = [c for c in installed_components(project_root) if c.get("id") == cid]
        if not matches:
            err.print(f"[red]✗[/red] '{cid}' is not installed in this project.")
            sys.exit(1)
        path = project_root / matches[0]["_path"]

    try:
        files = fetch_component_files(component, ref=ref)
        write_files(path, files, force=True)
        write_marker(path, component, ref=ref)
        # In split-canonical layout, `path` is `src/<pkg>/components/<id>/`.
        # The user's defs.yaml lives at `src/<pkg>/defs/<id>/defs.yaml`
        # — preserve their config, don't clobber on update. The freshly
        # written example.yaml goes away on the next add or stays as a
        # reference. In the legacy layout (everything in one dir) we
        # still inject the schema comment.
        if path.name == cid and path.parent.name == "components":
            (path / "example.yaml").unlink(missing_ok=True)
            # Re-sync `components/__init__.py` — an update to component.py
            # can rename the exported class, and this is a good time to
            # heal any drift (missing subpackages, stale re-exports).
            _sync_components_init(path.parent)
        elif "example.yaml" in files and "schema.json" in files:
            _inject_schema_comment(path / "example.yaml", component, ref=ref)
    except InstallError as e:
        err.print(f"[red]✗[/red] {e}")
        sys.exit(1)

    console.print(
        f"[green]✓[/green] Updated {cid}{('@' + ref) if ref else ''} at {path}"
    )

    # Re-install pip requirements. The freshly-fetched requirements.txt
    # may have added / bumped / dropped deps since the last `add`.
    pip_packages: list[str] = []
    if "requirements.txt" in files:
        for line in files["requirements.txt"].decode("utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                pip_packages.append(line)

    if pip_packages and not no_install:
        console.print(f"\nDependencies from updated requirements.txt ({len(pip_packages)}):")
        for p in pip_packages:
            console.print(f"  • {p}")
        if auto_install or click.confirm(
            "\nRe-install these into the current environment?", default=True
        ):
            rc = install_requirements(pip_packages, manager=manager)
            if rc != 0:
                err.print(f"[yellow]⚠[/yellow] pip install exited with code {rc}. Resolve manually:")
                err.print(f"   pip install {' '.join(pip_packages)}")
            else:
                console.print("[green]✓[/green] Dependencies installed")


# ── sync-deps ──────────────────────────────────────────────────────────────────


@main.command("sync-deps")
@click.option(
    "--project-dir",
    "-p",
    default=".",
    help="Path to the Dagster project (default: cwd).",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="List missing deps but do not install them.",
)
@click.option(
    "--auto-install",
    is_flag=True,
    help="Install missing deps without prompting.",
)
@click.option(
    "--manager",
    type=click.Choice(["auto", "uv", "pip"]),
    default="auto",
    show_default=True,
    help="Package manager to use for install.",
)
@click.pass_context
def sync_deps(
    ctx: click.Context,
    project_dir: str,
    dry_run: bool,
    auto_install: bool,
    manager: str,
) -> None:
    """Install pip deps for every component picked in a project's defs.yaml files.

    Walks `src/*/defs/**/defs.yaml` (or `defs/**/defs.yaml` in plain layout),
    parses each `type:` line to identify community components, resolves each
    to its manifest entry, reads `agent_hints.requires_pip`, and installs any
    packages not already importable in the current environment.

    Use whenever a defs.yaml was hand-written or Claude-Code-composed (i.e.
    without `dagster-component add`) — this closes the "component picked
    but pip deps not installed" gap. Also useful after any `defs.yaml` edit
    that added a new component type.
    """
    import importlib.util as _ilu
    import re as _re

    project_root = Path(project_dir).resolve()
    if not project_root.exists():
        err.print(f"[red]✗[/red] Project dir not found: {project_root}")
        sys.exit(1)

    # Find every defs.yaml under src/**/defs/ (canonical layout) OR
    # under defs/ (plain layout).
    _seen: set[Path] = set()
    defs_yamls: list[Path] = []
    for base in [project_root / "src", project_root]:
        if not base.exists():
            continue
        for p in base.rglob("defs.yaml"):
            # Skip .venv / .local_defs_state / anything under __pycache__
            parts = p.parts
            if any(part in {".venv", "__pycache__", ".local_defs_state", "node_modules"} for part in parts):
                continue
            if p in _seen:
                continue
            _seen.add(p)
            defs_yamls.append(p)

    if not defs_yamls:
        err.print(f"[yellow]![/yellow] No defs.yaml files found under {project_root}.")
        sys.exit(0)

    console.print(f"Found {len(defs_yamls)} defs.yaml file(s):")
    for p in defs_yamls:
        console.print(f"  • [dim]{p.relative_to(project_root)}[/dim]")

    # Extract `type:` values. Two shapes in the wild:
    #   dagster_community_components.FooComponent
    #   my_proj.components.foo_bar.component.FooBarComponent (split-canonical)
    #
    # For the split-canonical form, the `<id>` segment IS the manifest id.
    # For the flat form, resolve via reverse-lookup on the class name
    # against the manifest's `component_type` field — more robust than
    # a naive snake_case conversion (which mangles multi-word suffixes
    # like FilesystemMonitorSensorComponent → filesystem_monitor).
    registry: Registry = ctx.obj["registry"]

    # Reverse index: short class name → manifest id. Snake-case conversion
    # can be ambiguous for compound suffixes (FilesystemMonitorSensorComponent
    # → filesystem_monitor_sensor, but the real id is filesystem_monitor),
    # so we compute all reasonable candidates for each manifest entry and
    # match by class-name key.
    def _snake(name: str) -> str:
        s1 = _re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
        return _re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()

    def _id_to_candidate_class_names(cid: str, cname_field: str | None) -> list[str]:
        """Every plausible class name a `type:` line might use for this id."""
        variants: list[str] = []
        # PascalCase of the id, with common suffixes
        pascal = "".join(w.capitalize() for w in cid.split("_"))
        for suf in ("Component", "SensorComponent", "PipelineComponent", "ResourceComponent", "IOManagerComponent"):
            variants.append(pascal + suf)
        # The manifest's `name` field, spaces stripped
        if cname_field:
            variants.append(cname_field.replace(" ", "") + "Component")
        return variants

    _class_to_id: dict[str, str] = {}
    # Prefer the registry's own authoritative class name when a manifest
    # entry carries one (the `component_type` field, e.g.
    # "dagster_community_components.PostgresResourceComponent") — guessing
    # is only a fallback for the (currently large) subset of entries that
    # don't have it yet. An authoritative mapping always wins over a
    # same-named guess from some other component.
    for _c in registry.components:
        _ct = _c.get("component_type")
        if _ct:
            _class_to_id[_ct.rsplit(".", 1)[-1]] = _c["id"]
    for _c in registry.components:
        for _cls in _id_to_candidate_class_names(_c["id"], _c.get("name")):
            _class_to_id.setdefault(_cls, _c["id"])

    picked_ids: set[str] = set()
    for yaml_path in defs_yamls:
        try:
            content = yaml_path.read_text(encoding="utf-8")
        except OSError:
            continue
        for m in _re.finditer(r"^\s*type\s*:\s*([^\s#]+)", content, _re.MULTILINE):
            type_val = m.group(1).strip()
            if type_val.startswith("dagster_community_components."):
                cls_name = type_val.rsplit(".", 1)[-1]
                if cls_name in _class_to_id:
                    picked_ids.add(_class_to_id[cls_name])
            elif ".components." in type_val and type_val.endswith("Component"):
                parts = type_val.split(".")
                if "components" in parts:
                    idx = parts.index("components")
                    if idx + 1 < len(parts):
                        picked_ids.add(parts[idx + 1])

    if not picked_ids:
        console.print("\n[yellow]![/yellow] No community-component types detected in the defs.yaml files.")
        sys.exit(0)

    console.print(f"\nComponents detected ({len(picked_ids)}):")
    for cid in sorted(picked_ids):
        console.print(f"  • {cid}")

    # Aggregate requires_pip across all picked components.
    all_required: set[str] = set()
    unresolved: set[str] = set()
    for cid in sorted(picked_ids):
        component = registry.get(cid)
        if not component:
            unresolved.add(cid)
            continue
        req = (component.get("agent_hints") or {}).get("requires_pip") or []
        if isinstance(req, str):
            req = [req]
        for r in req:
            all_required.add(r)

    if unresolved:
        console.print(
            f"\n[yellow]![/yellow] {len(unresolved)} component(s) not found in the "
            f"registry (may be local-only): {sorted(unresolved)}"
        )

    if not all_required:
        console.print("\n[green]✓[/green] No pip deps declared by any picked component.")
        sys.exit(0)

    # Filter to only what's NOT importable.
    def _strip_pip_spec(pkg: str) -> str:
        name = _re.split(r"[<>=!~;\[\s]", pkg.strip(), maxsplit=1)[0]
        return name.replace("-", "_")

    missing: list[str] = []
    already: list[str] = []
    for pkg in sorted(all_required):
        mod = _strip_pip_spec(pkg)
        try:
            spec = _ilu.find_spec(mod)
        except Exception:  # noqa: BLE001
            spec = None
        if spec is None:
            missing.append(pkg)
        else:
            already.append(pkg)

    if already:
        console.print(f"\n[dim]Already installed ({len(already)}):[/dim]")
        for p in already:
            console.print(f"  [dim]• {p}[/dim]")
    if not missing:
        console.print("\n[green]✓[/green] All declared deps are already installed.")
        sys.exit(0)

    console.print(f"\nMissing dependencies ({len(missing)}):")
    for p in missing:
        console.print(f"  • {p}")

    if dry_run:
        console.print("\n[dim](dry-run — skipping install)[/dim]")
        sys.exit(0)

    if auto_install or click.confirm(
        "\nInstall these into the current environment?", default=True
    ):
        rc = install_requirements(missing, manager=manager)
        if rc != 0:
            err.print(f"[yellow]⚠[/yellow] pip install exited with code {rc}. Resolve manually:")
            err.print(f"   pip install {' '.join(missing)}")
            sys.exit(1)
        console.print(f"[green]✓[/green] Installed {len(missing)} package(s)")


# ── init ───────────────────────────────────────────────────────────────────────


@main.command()
@click.option(
    "--target-dir",
    help="Directory to write the AI-tool config files into. Defaults to the auto-detected project root, or cwd.",
)
@click.option("--force", is_flag=True, help="Overwrite existing files.")
@click.option(
    "--no-claude", "skip_claude", is_flag=True, help="Skip CLAUDE.md.",
)
@click.option(
    "--no-cursor", "skip_cursor", is_flag=True, help="Skip .cursorrules.",
)
@click.option(
    "--no-copilot", "skip_copilot", is_flag=True, help="Skip .github/copilot-instructions.md.",
)
@click.option(
    "--no-entry-point",
    "skip_entry_point",
    is_flag=True,
    help=(
        "Skip auto-injection of the `dagster_dg_cli.registry_modules` "
        "entry point into pyproject.toml. Without the entry point, the "
        "Dagster UI's Components tab won't list your project's components "
        "even though `dg list components` shows them."
    ),
)
@click.option(
    "--no-install",
    "skip_install",
    is_flag=True,
    help="Skip auto editable-install of the project into the venv.",
)
@click.option(
    "--auto-install",
    is_flag=True,
    help="Skip the confirmation prompt on the editable install.",
)
@click.option(
    "--manager",
    type=click.Choice(["auto", "uv", "pip"]),
    default="auto",
    show_default=True,
    help="Package manager for the editable install.",
)
def init(
    target_dir: str | None,
    force: bool,
    skip_claude: bool,
    skip_cursor: bool,
    skip_copilot: bool,
    skip_entry_point: bool,
    skip_install: bool,
    auto_install: bool,
    manager: str,
) -> None:
    """Drop AI-tool config files + wire up the Dagster UI's Components tab.

    Two things happen (both idempotent):

    1. Writes CLAUDE.md / .cursorrules / .github/copilot-instructions.md so
       AI assistants know about the community components registry.

    2. In a create-dagster project, injects the
       `dagster_dg_cli.registry_modules` entry point into pyproject.toml
       AND runs `uv pip install -e .` (or `pip install -e .`) so the
       project's custom components show up in the Dagster UI's Components
       tab. Without this step, `dg list components` sees them but the UI
       doesn't — which has bit customers for months.

    Skip individual steps with `--no-claude` / `--no-cursor` / `--no-copilot`
    / `--no-entry-point` / `--no-install`. Use `--auto-install` to skip the
    editable-install confirmation prompt.
    """
    if target_dir:
        root = Path(target_dir).resolve()
    else:
        root = (find_project_root() or Path.cwd()).resolve()

    console.print(f"Writing AI-tool config files to [dim]{root}[/dim]")

    targets: list[tuple[str, str, bool]] = []
    if not skip_claude:
        targets.append(("CLAUDE.md", CLAUDE_MD, True))
    if not skip_cursor:
        targets.append((".cursorrules", CURSORRULES, True))
    if not skip_copilot:
        targets.append((".github/copilot-instructions.md", COPILOT_INSTRUCTIONS, True))

    written = 0
    skipped = 0
    for relpath, content, _ in targets:
        path = root / relpath
        if path.exists() and not force:
            console.print(f"  [yellow]·[/yellow] {relpath} [dim](exists, --force to overwrite)[/dim]")
            skipped += 1
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        console.print(f"  [green]✓[/green] {relpath}")
        written += 1

    console.print(
        f"\n[green]✓[/green] AI-tool config: wrote {written}, skipped {skipped}. "
        "Reload Claude / Cursor for the new instructions to take effect."
    )

    # ── Entry point + editable install for create-dagster projects ────
    if not skip_entry_point:
        _ensure_registry_entry_point(root, skip_install=skip_install, auto_install=auto_install, manager=manager)


def _ensure_registry_entry_point(
    project_root: Path,
    *,
    skip_install: bool,
    auto_install: bool,
    manager: str,
) -> None:
    """Ensure the project is editable-installed so its components register
    with the Dagster UI's Components tab.

    Modern Dagster (1.13+) reads `[tool.dg.project].registry_modules` in
    pyproject.toml — that IS the discovery mechanism. Older Dagster
    needed a Python entry point (`[project.entry-points."dagster_dg_cli.registry_modules"]`)
    on top. Both aren't compatible — when the entry-point block is
    present AND points at a top-level module with an empty `__init__.py`,
    discovery walks the entry point (not the tool.dg glob) and finds
    nothing. So we PREFER the modern config and warn about (or offer to
    remove) any stale entry-point block that would shadow it.
    """
    # tomllib is stdlib in 3.11+; on 3.10 fall back to tomli, then tomlkit.
    try:
        import tomllib  # type: ignore[import-not-found]
    except ImportError:
        try:
            import tomli as tomllib  # type: ignore[import-not-found,no-redef]
        except ImportError:
            try:
                import tomlkit  # type: ignore[import-not-found]

                class tomllib:  # noqa: N801
                    @staticmethod
                    def loads(s: str) -> dict:
                        return dict(tomlkit.parse(s))
            except ImportError:
                # No TOML parser available — skip the auto-wire-up.
                return

    pyproject_path = project_root / "pyproject.toml"
    if not pyproject_path.exists():
        return  # not a Python project; skip silently

    try:
        cfg = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return

    tool_dg_project = cfg.get("tool", {}).get("dg", {}).get("project", {})
    root_module = tool_dg_project.get("root_module")
    if not root_module:
        # Not a create-dagster project — nothing to wire up.
        return

    console.print("\n[bold]Wiring up the Dagster UI's Components tab[/bold]")

    # The Dagster UI's Components tab reads Python entry points registered
    # under the `dagster_dg_cli.registry_modules` group. Discovery walks
    # ONLY the top-level attributes of the module the entry point names —
    # it does NOT recurse into sub-packages. So an entry point pointing
    # at the project's top-level module (typically an empty `__init__.py`)
    # finds nothing.
    #
    # The correct target is `<root_module>.components` — the sub-package
    # that holds the components — paired with a `components/__init__.py`
    # that re-exports each component class. That way discovery finds
    # every class as an attribute at the entry-point target level.
    components_module = f"{root_module}.components"
    entry_point_key = components_module.replace(".", "_")
    existing_ep = (
        cfg.get("project", {})
        .get("entry-points", {})
        .get("dagster_dg_cli.registry_modules", {})
    )

    # Migrate a stale entry point that points at the top-level module —
    # a legacy pattern this CLI used to inject before we understood the
    # discovery rules. It's the "empty __init__.py, so the Components tab
    # shows nothing" footgun.
    stale_key = root_module.replace(".", "_")
    if (
        stale_key != entry_point_key
        and existing_ep.get(stale_key) == root_module
    ):
        _remove_registry_entry_point(pyproject_path, stale_key)
        console.print(
            f"  [yellow]·[/yellow] Removed stale entry point "
            f"[dim]{stale_key} = \"{root_module}\"[/dim] (pointed at empty "
            f"top-level module — discovery couldn't find anything there)."
        )
        # Refresh view of existing_ep after removal.
        existing_ep = {k: v for k, v in existing_ep.items() if k != stale_key}

    if existing_ep.get(entry_point_key) == components_module:
        console.print(
            f"  [dim]·[/dim] Entry point already present: "
            f"[dim]{entry_point_key} = \"{components_module}\"[/dim]"
        )
    else:
        _write_registry_entry_point(pyproject_path, entry_point_key, components_module)
        console.print(
            f"  [green]✓[/green] Added entry point: "
            f"[dim][project.entry-points.\"dagster_dg_cli.registry_modules\"] "
            f"{entry_point_key} = \"{components_module}\"[/dim]"
        )

    # Ensure `components/__init__.py` re-exports every scaffolded class —
    # entry-point discovery only sees what's at the top-level of the
    # target module. If the components dir doesn't exist yet, skip; the
    # sync will happen the first time a component is added.
    components_dir = project_root / "src" / root_module / "components"
    if components_dir.is_dir():
        n_synced = _sync_components_init(components_dir)
        if n_synced:
            console.print(
                f"  [green]✓[/green] Synced [dim]components/__init__.py[/dim] "
                f"with {n_synced} class re-export{'s' if n_synced != 1 else ''}."
            )

    # Step 2: editable install.
    # Discovery only works when the project is installed into the venv —
    # entry points live in site-packages/*.dist-info/entry_points.txt,
    # written at install time.
    if skip_install:
        console.print(
            "  [yellow]·[/yellow] Skipping editable install (--no-install). "
            "You'll need to run `uv pip install -e .` manually before the "
            "Components tab picks up your project."
        )
        return

    do_install = auto_install or click.confirm(
        "  Editable-install this project into the venv? "
        "(needed for the Components tab to see the project)",
        default=True,
    )
    if not do_install:
        return

    rc = _editable_install_project(project_root, manager=manager)
    if rc == 0:
        console.print(
            "  [green]✓[/green] Editable install complete. "
            "Restart `dg dev` — the Components tab will show your project's components."
        )
    else:
        err.print(
            f"  [yellow]⚠[/yellow] Editable install exited {rc}. Resolve manually:\n"
            f"     cd {project_root} && uv pip install -e ."
        )


def _write_registry_entry_point(pyproject_path: Path, ep_key: str, ep_value: str) -> None:
    """Insert / update the `[project.entry-points."dagster_dg_cli.registry_modules"]`
    section in pyproject.toml. Uses tomlkit if available for round-trip
    formatting; falls back to naive text append if not.
    """
    try:
        import tomlkit

        doc = tomlkit.parse(pyproject_path.read_text(encoding="utf-8"))
        project = doc.setdefault("project", tomlkit.table())
        entry_points = project.setdefault("entry-points", tomlkit.table())
        # sub-tables live at "entry-points" → "dagster_dg_cli.registry_modules"
        # tomlkit represents dotted keys in the section header; the sub-table
        # is a nested table.
        section = entry_points.setdefault(
            "dagster_dg_cli.registry_modules", tomlkit.table()
        )
        section[ep_key] = ep_value
        pyproject_path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    except ImportError:
        # No tomlkit — do a plain text append (won't preserve comments
        # in the file but does the job for a fresh scaffold).
        block = (
            f"\n[project.entry-points.\"dagster_dg_cli.registry_modules\"]\n"
            f"{ep_key} = \"{ep_value}\"\n"
        )
        with pyproject_path.open("a", encoding="utf-8") as fh:
            fh.write(block)


@contextlib.contextmanager
def _locked(lock_path: Path):
    """Best-effort advisory file lock (POSIX only, via `fcntl.flock`).

    Serializes concurrent `add` invocations' read-modify-write of a shared
    file (`components/__init__.py`) so one doesn't silently clobber the
    other's update — e.g. two `add`s for two DIFFERENT components, run in
    parallel against the same create-dagster project, each re-scanning the
    directory and rewriting the whole managed block: without a lock, whichever
    process's scan+write finishes last "wins" with only what IT saw on disk at
    scan time, which can drop the other process's entry if the two scans
    interleaved. On platforms without `fcntl` (e.g. Windows) this is a no-op;
    run concurrent `add` invocations against different components serially there.
    """
    try:
        import fcntl
    except ImportError:
        yield
        return
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "w", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _sync_components_init(components_dir: Path) -> int:
    """Populate `components/__init__.py` with `from .<sub> import <Class>`
    lines for every scaffolded component class under this directory.

    The Dagster UI's Components tab discovers only what's at the top-level
    of the entry-point target — pointing that at `<pkg>.components`
    requires `components/__init__.py` to expose each class. Called from
    `init` (to backfill any existing scaffolds) and could be called from
    `add` (to append the new class each time one is installed — see
    _append_component_to_init).

    Returns the number of classes exposed. Skips subdirs that don't have
    a Component subclass or that already re-export via their own
    `__init__.py`; leaves user-authored code in the file alone by
    inserting a managed BEGIN/END sentinel block.

    The whole scan-then-rewrite is done under `_locked()` — see its
    docstring for the race this closes.
    """
    with _locked(components_dir / ".dg-community-init.lock"):
        return _sync_components_init_locked(components_dir)


def _sync_components_init_locked(components_dir: Path) -> int:
    import re

    entries: list[tuple[str, str]] = []  # (subpackage, ClassName)
    for sub in sorted(components_dir.iterdir()):
        if not sub.is_dir() or sub.name.startswith((".", "_")):
            continue
        # A subdir counts if it has an __init__.py that re-exports a
        # `*Component` class, OR a component.py that defines one.
        init_file = sub / "__init__.py"
        component_file = sub / "component.py"
        class_name: str | None = None
        if init_file.exists():
            m = re.search(
                r"from\s+\.component\s+import\s+([A-Z][A-Za-z0-9_]*)",
                init_file.read_text(encoding="utf-8"),
            )
            if m:
                class_name = m.group(1)
        if class_name is None and component_file.exists():
            m = re.search(
                r"^class\s+([A-Z][A-Za-z0-9_]*)\s*\([^)]*\bdg\.Component\b",
                component_file.read_text(encoding="utf-8"),
                re.MULTILINE,
            )
            if m:
                class_name = m.group(1)
        if class_name:
            entries.append((sub.name, class_name))

    if not entries:
        return 0

    marker_begin = "# BEGIN dagster-component managed re-exports"
    marker_end = "# END dagster-component managed re-exports"
    block_lines = [marker_begin]
    for sub, cls in entries:
        block_lines.append(f"from .{sub} import {cls}")
    block_lines.append(
        "__all__ = [" + ", ".join(f'"{cls}"' for _, cls in entries) + "]"
    )
    block_lines.append(marker_end)
    block = "\n".join(block_lines)

    init_path = components_dir / "__init__.py"
    existing = init_path.read_text(encoding="utf-8") if init_path.exists() else ""
    if marker_begin in existing and marker_end in existing:
        new = re.sub(
            re.escape(marker_begin) + r".*?" + re.escape(marker_end),
            block,
            existing,
            count=1,
            flags=re.DOTALL,
        )
    else:
        prefix = existing.rstrip() + "\n\n" if existing.strip() else ""
        new = prefix + block + "\n"
    init_path.write_text(new, encoding="utf-8")
    return len(entries)


def _remove_registry_entry_point(pyproject_path: Path, ep_key: str) -> None:
    """Delete a specific key from
    `[project.entry-points."dagster_dg_cli.registry_modules"]`. Drops the
    whole section if it ends up empty. tomlkit preserves formatting;
    plain text fallback handles envs without tomlkit but is regex-based
    and best-effort.
    """
    try:
        import tomlkit

        doc = tomlkit.parse(pyproject_path.read_text(encoding="utf-8"))
        section = (
            doc.get("project", {})
            .get("entry-points", {})
            .get("dagster_dg_cli.registry_modules")
        )
        if section is None or ep_key not in section:
            return
        del section[ep_key]
        # If the sub-table is now empty, drop it too, and drop the
        # parent entry-points table if that also becomes empty.
        entry_points = doc.get("project", {}).get("entry-points")
        if entry_points is not None and not section:
            del entry_points["dagster_dg_cli.registry_modules"]
            if not entry_points:
                del doc["project"]["entry-points"]
        pyproject_path.write_text(tomlkit.dumps(doc), encoding="utf-8")
    except ImportError:
        # Regex fallback — matches the header + all lines until the next
        # section or EOF. Best-effort; users on old Pythons without
        # tomlkit are the tail case.
        import re

        text = pyproject_path.read_text(encoding="utf-8")
        pattern = (
            r"\n?\[project\.entry-points\.\"dagster_dg_cli\.registry_modules\"\]\n"
            r"(?:[^\[]*)"
        )
        pyproject_path.write_text(re.sub(pattern, "\n", text), encoding="utf-8")


def _editable_install_project(project_root: Path, *, manager: str) -> int:
    """Run `uv pip install -e .` (or `pip install -e .`) in the project root.

    Reuses `install_requirements`'s manager-detection but points at the
    project root as the sole 'package' to install editable.
    """
    import shutil
    import subprocess

    if manager == "auto":
        manager = "uv" if shutil.which("uv") else "pip"

    if manager == "uv":
        # `uv pip install -e .` — but uv needs to know which venv to
        # target when we're not inside one. If VIRTUAL_ENV isn't set,
        # try to find `.venv/` in the project root.
        env = None
        import os
        if not os.environ.get("VIRTUAL_ENV") and (project_root / ".venv").exists():
            env = {**os.environ, "VIRTUAL_ENV": str(project_root / ".venv")}
        console.print(f"  → uv pip install -e . [dim](in {project_root})[/dim]")
        proc = subprocess.run(
            ["uv", "pip", "install", "-e", ".", "--no-deps"],
            cwd=str(project_root),
            env=env,
        )
        return proc.returncode
    else:
        console.print(f"  → pip install -e . [dim](in {project_root})[/dim]")
        proc = subprocess.run(
            [sys.executable, "-m", "pip", "install", "-e", ".", "--no-deps"],
            cwd=str(project_root),
        )
        return proc.returncode


# ── helpers ────────────────────────────────────────────────────────────────────


def _print_next_steps(
    component: dict,
    install_dir: Path,
    *,
    canonical_pkg: str | None = None,
    defs_dir: Path | None = None,
) -> None:
    """Print a friendly 'now what?' block after a successful install."""
    console.print("\n[bold]Next steps[/bold]")
    component_type = component.get("component_type") or _guess_component_type(component)

    # In canonical split layout, the editable YAML is `defs.yaml` in the
    # separate defs/ folder. In the legacy/non-canonical case it's
    # `example.yaml` next to the class.
    if canonical_pkg and defs_dir is not None:
        yaml_path = defs_dir / "defs.yaml"
    else:
        yaml_path = install_dir / "example.yaml"

    if yaml_path.exists():
        try:
            display_path = yaml_path.relative_to(Path.cwd())
        except ValueError:
            display_path = yaml_path
        console.print(
            f"  1. Open [dim]{display_path}[/dim] "
            "and edit the attributes for your use case."
        )
        snippet = yaml_path.read_text(encoding="utf-8").rstrip()
        if snippet:
            console.print()
            console.print("[dim]" + snippet + "[/dim]")
    elif component_type:
        console.print("  Add to your defs.yaml:")
        console.print(f"    [dim]type:[/dim] {component_type}")

    readme_path = install_dir / "README.md"
    if readme_path.exists():
        try:
            readme_display = readme_path.relative_to(Path.cwd())
        except ValueError:
            readme_display = readme_path
        console.print(
            f"\n  2. Read [dim]{readme_display}[/dim] "
            "for full configuration reference."
        )

    if canonical_pkg:
        console.print("\n  3. Run [bold]dg dev[/bold] to load the new component "
                      "(or [bold]dg launch --assets '*'[/bold] to materialize headlessly).")
    else:
        console.print("\n  3. Run [bold]dg dev[/bold] (or [bold]dagster dev[/bold]) "
                      "to load the new component.")


def _canonicalize_install(
    install_dir: Path,
    defs_dir: Path,
    pkg: str,
    component_id: str,
) -> None:
    """Split an installed component into the canonical `create-dagster` layout.

    Class files (component.py, schema.json, README.md, requirements.txt,
    .dg-community.json marker, __init__.py) stay in `install_dir`
    (`src/<pkg>/components/<id>/`).

    The instance YAML moves to `defs_dir` (`src/<pkg>/defs/<id>/defs.yaml`)
    with two adjustments:

      1. `example.yaml` is renamed to `defs.yaml` — that's the filename
         `dg` picks up when it walks the defs/ tree.
      2. The `type:` line is rewritten from the registry's package
         reference (`dagster_component_templates.<ClassName>` or
         `dagster_community_components.<ClassName>`) to the local
         module path (`<pkg>.components.<id>.component.<ClassName>`).
    """
    src = install_dir / "example.yaml"
    if not src.exists():
        return

    text = src.read_text(encoding="utf-8")
    new_lines: list[str] = []
    rewritten = False
    for line in text.splitlines():
        stripped = line.lstrip()
        if not rewritten and stripped.startswith("type:"):
            indent = line[: len(line) - len(stripped)]
            value = stripped[len("type:"):].strip()
            class_name = value.rsplit(".", 1)[-1] if "." in value else value
            local_type = f"{pkg}.components.{component_id}.component.{class_name}"
            new_lines.append(f"{indent}type: {local_type}")
            rewritten = True
        else:
            new_lines.append(line)

    defs_dir.mkdir(parents=True, exist_ok=True)
    dest = defs_dir / "defs.yaml"
    dest.write_text("\n".join(new_lines) + ("\n" if text.endswith("\n") else ""), encoding="utf-8")
    src.unlink()

    # Ensure `src/<pkg>/components/__init__.py` exists. Without this,
    # Python's importer doesn't recognize `<pkg>.components` as a
    # package, so dg's `registry_modules = ["<pkg>.components.*"]`
    # wildcard resolves but subsequent imports fail silently, and the
    # component doesn't show up in `dg list components` / the Dagster
    # UI's Components tab. Idempotent — no-op if the file already exists.
    components_parent = install_dir.parent  # src/<pkg>/components/
    components_init = components_parent / "__init__.py"
    if not components_init.exists():
        components_init.touch()


def _guess_component_type(component: dict) -> str | None:
    """Best-effort inference of the dotted component type for defs.yaml."""
    cid = component.get("id", "")
    parts = [p.capitalize() for p in cid.split("_")]
    return f"dagster_component_templates.{''.join(parts)}Component"


def _stdin_is_interactive() -> bool:
    """Whether a person can answer a prompt on stdin.

    `isatty()` alone is not enough on Windows: the NUL device (`< /dev/null`,
    `stdin=DEVNULL`) reports as a tty there, so also require that stdin is a
    real console (GetConsoleMode succeeds).
    """
    stdin = sys.stdin
    try:
        if stdin is None or not stdin.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        import msvcrt

        handle = msvcrt.get_osfhandle(stdin.fileno())
        mode = ctypes.c_uint32()
        return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)))
    except Exception:
        return False


def _add_as_package(
    ctx: click.Context,
    component_id: str,
    *,
    target_dir: str | None,
    force: bool,
    no_install: bool,
    auto_install: bool,
    yes: bool,
    manager: str,
    no_stub_attributes: bool = False,
) -> None:
    """Install a component via the `dagster-community-components` PyPI package.

    Writes only a stub defs.yaml referencing the component's dotted import path.
    Verifies (or installs) the umbrella PyPI package as a precondition.
    """
    cid, ref = parse_component_ref(component_id)
    if ref:
        err.print(
            "[yellow]⚠[/yellow] --as-package ignores @ref pinning — pin the "
            "PyPI package version instead with `pip install dagster-community-components==<ver>`."
        )

    registry: Registry = ctx.obj["registry"]
    cid = _resolve_alias(registry, cid)
    component = registry.get(cid)
    if not component:
        err.print(f"[red]✗[/red] Component not found: [bold]{cid}[/bold]")
        sys.exit(1)

    component_type = component.get("component_type") or _guess_component_type(component)
    # Convert from `dagster_component_templates.X` to `dagster_community_components.X`
    if component_type and component_type.startswith("dagster_component_templates."):
        component_type = component_type.replace(
            "dagster_component_templates.", "dagster_community_components.", 1
        )

    # Check the PROJECT's environment, not the CLI's own interpreter: under
    # `uvx dagster-component` the CLI runs from a throwaway tool venv, so an
    # in-process import always failed even after `uv add
    # dagster-community-components` in the project.
    project_root = find_project_root()
    py = project_python(project_root)
    if not package_installed("dagster_community_components", python=py):
        pkg = "dagster-community-components"
        cmd = " ".join(install_command([pkg], manager=manager, python=py))
        console.print(
            f"[yellow]·[/yellow] [bold]{pkg}[/bold] is not installed in the "
            f"project environment ([dim]{py}[/dim])."
        )
        interactive = _stdin_is_interactive()
        if no_install:
            do_install = False
        elif auto_install or yes:
            do_install = True
        elif interactive:
            do_install = click.confirm(f"Install it now ({cmd})?", default=True)
        else:
            # Never block on a prompt when nobody is at a terminal (agents,
            # CI, piped stdin): write the stub and say how to install.
            do_install = False
        if do_install:
            rc = install_requirements([pkg], manager=manager, python=py)
            if rc != 0:
                err.print(
                    f"[red]✗[/red] Install failed (exit {rc}). Resolve manually:\n"
                    f"   {cmd}"
                )
                sys.exit(1)
            console.print(f"[green]✓[/green] Installed {pkg}")
        else:
            err.print(
                f"[yellow]⚠[/yellow] Writing the stub anyway. Install the package "
                f"before `dagster dev`:\n   uv add {pkg}   [dim](or: {cmd})[/dim]"
            )

    # Resolve target directory for the stub defs.yaml.
    if target_dir:
        stub_dir = Path(target_dir).resolve()
    else:
        stub_dir = (project_root or Path.cwd()) / "components" / component.get(
            "category", "other"
        ) / cid

    stub_path = stub_dir / "defs.yaml"
    stub_dir.mkdir(parents=True, exist_ok=True)

    schema_url = component.get("schema_url") or ""

    # Figure out which attributes (if any) are genuinely REQUIRED by the
    # component's own schema.json, so the stub doesn't guess at a placeholder
    # like `asset_name: <id>` for a component where that field is optional —
    # or worse, mutually exclusive with another field (e.g. a check-only
    # component where `asset_name` and `target_asset_key` can't both be set).
    # Best-effort: if the schema can't be fetched, fall back to the
    # conservative legacy behavior of always stubbing `asset_name` rather
    # than silently omitting a field that might actually be required.
    required_fields: list[str] = []
    schema_fetch_failed = False
    if not no_stub_attributes:
        try:
            schema_json_url = file_url_for(component, "schema.json")
            schema_data = json.loads(fetch_file(schema_json_url))
            attrs = schema_data.get("attributes") or {}
            required_fields = [
                name for name, spec in attrs.items()
                if isinstance(spec, dict) and spec.get("required")
            ]
        except Exception:
            schema_fetch_failed = True

    body_lines: list[str] = []
    if schema_url:
        body_lines.append(f"# yaml-language-server: $schema={schema_url}")
    body_lines.append(f"type: {component_type}")

    if no_stub_attributes:
        pass  # bare `type:` line only, per --no-stub-attributes
    elif schema_fetch_failed:
        # Unknown schema — keep the old conservative placeholder rather than
        # guess that nothing is required.
        body_lines.append("attributes:")
        body_lines.append(f"  asset_name: {cid}  # TODO: change to your asset name")
        body_lines.append("  # (schema.json could not be fetched to verify required fields)")
        body_lines.append("  # See `dagster-component schema " + cid + "` for all fields,")
        body_lines.append(f"  # or {component.get('readme_url') or 'the README'} for full docs.")
    elif required_fields:
        body_lines.append("attributes:")
        if "asset_name" in required_fields:
            body_lines.append(f"  asset_name: {cid}  # TODO: change to your asset name")
        other_required = [f for f in required_fields if f != "asset_name"]
        if other_required:
            body_lines.append("  # TODO: also required: " + ", ".join(sorted(other_required)))
        body_lines.append("  # See `dagster-component schema " + cid + "` for all fields,")
        body_lines.append(f"  # or {component.get('readme_url') or 'the README'} for full docs.")
    else:
        # Nothing is required — don't guess at placeholder attributes that
        # might not apply or might conflict with each other.
        body_lines.append(
            "# No attributes are required — see `dagster-component schema "
            + cid + "` for available fields,"
        )
        body_lines.append(f"# or {component.get('readme_url') or 'the README'} for full docs.")

    stub_text = "\n".join(body_lines) + "\n"

    # Atomic create: two concurrent `add --as-package` invocations targeting
    # the same stub_path can no longer both silently "win" a check-then-write
    # race (reproduced locally: a plain `.exists()` check followed by a later
    # `write_text()` let both processes pass the check before either file
    # existed). `os.open(..., O_EXCL)` is atomic at the OS level, so the
    # loser gets a clear error instead.
    if force:
        stub_path.write_text(stub_text, encoding="utf-8")
    else:
        try:
            fd = os.open(stub_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            err.print(
                f"[red]✗[/red] {stub_path} already exists. Use --force to overwrite.\n"
                f"(If another `add` is running concurrently against this same target, "
                f"wait for it to finish instead of forcing.)"
            )
            sys.exit(1)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(stub_text)

    # Write a marker so list/remove can find it
    marker = stub_dir / ".dg-community.json"
    marker.write_text(
        json.dumps(
            {
                "id": cid,
                "name": component.get("name"),
                "category": component.get("category"),
                "mode": "as_package",
                "component_type": component_type,
                "registry_url": component.get("component_url"),
                "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
            indent=2,
        )
        + "\n", encoding="utf-8"
    )

    console.print(f"[green]✓[/green] Wrote {stub_path}")
    console.print(
        f"\nThe component is referenced as [bold]{component_type}[/bold] — "
        "no files were copied. Run `dagster dev` to load it."
    )


# ── add --from-plan (several components, one install) ─────────────────────────

_PLAIN_YAML = re.compile(r"^[A-Za-z_][A-Za-z0-9_./-]*$")
_YAML_RESERVED = {"true", "false", "yes", "no", "on", "off", "null", "y", "n", "~"}


def _yaml_scalar(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    text = str(value)
    if _PLAIN_YAML.match(text) and text.lower() not in _YAML_RESERVED:
        return text
    # A JSON string is a valid YAML double-quoted scalar.
    return json.dumps(text, ensure_ascii=False)


def _yaml_lines(value: object, indent: int = 0) -> list[str]:
    """Block-style YAML for plain JSON data (dicts, lists, scalars).

    The CLI has no YAML dependency; the plan's attributes are JSON, so this
    small emitter is all a defs.yaml needs."""
    pad = "  " * indent
    lines: list[str] = []
    if isinstance(value, dict):
        for key, val in value.items():
            k = _yaml_scalar(str(key))
            if isinstance(val, (dict, list)) and val:
                lines.append(f"{pad}{k}:")
                lines += _yaml_lines(val, indent + 1)
            elif isinstance(val, dict):
                lines.append(f"{pad}{k}: {{}}")
            elif isinstance(val, list):
                lines.append(f"{pad}{k}: []")
            else:
                lines.append(f"{pad}{k}: {_yaml_scalar(val)}")
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, (dict, list)) and item:
                sub = _yaml_lines(item, indent + 1)
                lines.append(f"{pad}- {sub[0].lstrip()}")
                lines += sub[1:]
            elif isinstance(item, dict):
                lines.append(f"{pad}- {{}}")
            elif isinstance(item, list):
                lines.append(f"{pad}- []")
            else:
                lines.append(f"{pad}- {_yaml_scalar(item)}")
    else:
        lines.append(f"{pad}{_yaml_scalar(value)}")
    return lines


def _published_component_type(component: dict) -> str | None:
    """The `type:` an --as-package defs.yaml uses for this component."""
    component_type = component.get("component_type") or _guess_component_type(component)
    if component_type and component_type.startswith("dagster_component_templates."):
        component_type = component_type.replace(
            "dagster_component_templates.", "dagster_community_components.", 1
        )
    return component_type


def _component_requirements(component: dict) -> list[str]:
    """A component's pip requirements: the manifest's `dependencies.pip`, else its requirements.txt."""
    pip = (component.get("dependencies") or {}).get("pip")
    if isinstance(pip, list):
        return [str(p).strip() for p in pip if str(p).strip()]
    try:
        text = fetch_file(file_url_for(component, "requirements.txt")).decode("utf-8")
    except Exception:
        return []
    return [
        line.strip() for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


_MISSING_REQUIREMENTS_SCRIPT = r"""
import json, re, sys
from importlib import metadata
try:
    from packaging.requirements import Requirement
except Exception:
    Requirement = None
missing = []
for line in json.loads(sys.argv[1]):
    name, spec, marker = re.split(r"[\s\[<>=!~;]", line, maxsplit=1)[0], None, None
    if Requirement is not None:
        try:
            r = Requirement(line)
            name, spec, marker = r.name, r.specifier, r.marker
        except Exception:
            pass
    if marker is not None and not marker.evaluate():
        continue
    try:
        version = metadata.version(name)
    except metadata.PackageNotFoundError:
        missing.append(line)
        continue
    if spec and not spec.contains(version, prereleases=True):
        missing.append(line)
print(json.dumps(missing))
"""


def _missing_requirements(requirements: list[str], python: str) -> list[str]:
    """Which requirements the project's environment doesn't already satisfy (all of them if it can't tell)."""
    if not requirements:
        return []
    try:
        proc = subprocess.run(
            [python, "-c", _MISSING_REQUIREMENTS_SCRIPT, json.dumps(requirements)],
            capture_output=True, text=True, timeout=120, check=False, encoding="utf-8",
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception:
        pass
    return list(requirements)


def _batch_install_command(
    packages: list[str], *, manager: str, python: str, project_root: Path | None
) -> list[str]:
    """One command for the whole batch. In a uv project, `uv add` records the
    packages in pyproject.toml so a later `uv sync` keeps them; otherwise the
    same install `add` uses for a single component."""
    resolved = manager
    if resolved == "auto":
        resolved = "uv" if shutil.which("uv") else "pip"
    if resolved == "uv" and project_root is not None and (project_root / "pyproject.toml").exists():
        return ["uv", "add", *packages]
    return install_command(packages, manager=manager, python=python)


def _load_plan(source: str) -> list[dict]:
    try:
        raw = sys.stdin.read() if source == "-" else Path(source).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError) as e:
        raise click.UsageError(f"--from-plan: can't read the plan: {e}") from e
    items = data.get("components") if isinstance(data, dict) else data
    if not isinstance(items, list) or not items:
        raise click.UsageError("--from-plan: expected {\"components\": [ ... ]} with at least one entry.")
    for i, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]:
            raise click.UsageError(f"--from-plan: entry {i} needs an \"id\".")
        attrs = item.get("attributes")
        if attrs is not None and not isinstance(attrs, dict):
            raise click.UsageError(f"--from-plan: entry {i} ({item['id']}): \"attributes\" must be an object.")
    return items


def _add_from_plan(
    ctx: click.Context,
    source: str,
    *,
    force: bool,
    no_install: bool,
    auto_install: bool,
    yes: bool,
    manager: str,
    as_json: bool,
) -> None:
    """Write several --as-package defs.yaml files and install their requirements once.

    Everything is checked before anything is written: an unknown id or an
    existing defs.yaml (without --force) fails the whole plan, so a half-applied
    plan never lands on disk."""
    out = Console(stderr=True) if as_json else console
    items = _load_plan(source)
    registry: Registry = ctx.obj["registry"]
    project_root = find_project_root()
    base = project_root or Path.cwd()

    planned: list[dict] = []
    seen_dirs: set[Path] = set()
    problems: list[str] = []
    for item in items:
        cid, ref = parse_component_ref(item["id"])
        if ref:
            out.print(f"[yellow]⚠[/yellow] {cid}: --from-plan ignores @ref pinning (pin the package version instead).")
        cid = _resolve_alias(registry, cid)
        component = registry.get(cid)
        if not component:
            problems.append(f"Component not found: {cid}")
            continue
        component_type = item.get("type") or _published_component_type(component)
        if not component_type:
            problems.append(f"{cid}: no component_type in the registry")
            continue
        target = item.get("target_dir")
        if target:
            target_dir = Path(target)
            if not target_dir.is_absolute():
                target_dir = base / target_dir
        else:
            target_dir = base / "components" / component.get("category", "other") / cid
        target_dir = target_dir.resolve()
        if target_dir in seen_dirs:
            problems.append(f"{cid}: two entries write to {target_dir}")
            continue
        seen_dirs.add(target_dir)
        defs_yaml = target_dir / "defs.yaml"
        if defs_yaml.exists() and not force:
            problems.append(f"{defs_yaml} already exists (use --force to overwrite)")
            continue
        planned.append({
            "id": cid,
            "component": component,
            "component_type": component_type,
            "target_dir": target_dir,
            "defs_yaml": defs_yaml,
            "attributes": item.get("attributes") or {},
        })
    if problems:
        for p in problems:
            err.print(f"[red]✗[/red] {p}")
        if as_json:
            click.echo(json.dumps({"ok": False, "errors": problems}, indent=2))
        sys.exit(1)

    # Requirements: the union over the plan, plus the umbrella package if the
    # project doesn't have it, minus what the project already satisfies.
    py = project_python(project_root)
    wanted: list[str] = []
    for p in planned:
        for req in _component_requirements(p["component"]):
            if req not in wanted:
                wanted.append(req)
    if not package_installed("dagster_community_components", python=py):
        wanted.insert(0, "dagster-community-components")
    missing = _missing_requirements(wanted, py) if wanted else []

    out.print(f"Plan: {len(planned)} component(s)")
    for p in planned:
        out.print(f"  • {p['id']} → [dim]{p['defs_yaml']}[/dim]")
    if missing:
        out.print(f"Dependencies to install ({len(missing)}): {', '.join(missing)}")
    if not auto_install and not yes and _stdin_is_interactive() and source != "-":
        if not click.confirm("\nContinue?", default=True):
            out.print("[yellow]Aborted.[/yellow]")
            sys.exit(1)

    written: list[dict] = []
    for p in planned:
        body: list[str] = []
        schema_url = p["component"].get("schema_url")
        if schema_url:
            body.append(f"# yaml-language-server: $schema={schema_url}")
        body.append(f"type: {p['component_type']}")
        if p["attributes"]:
            body.append("attributes:")
            body += _yaml_lines(p["attributes"], 1)
        p["target_dir"].mkdir(parents=True, exist_ok=True)
        p["defs_yaml"].write_text("\n".join(body) + "\n", encoding="utf-8")
        (p["target_dir"] / ".dg-community.json").write_text(
            json.dumps(
                {
                    "id": p["id"],
                    "name": p["component"].get("name"),
                    "category": p["component"].get("category"),
                    "mode": "as_package",
                    "component_type": p["component_type"],
                    "registry_url": p["component"].get("component_url"),
                    "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        out.print(f"[green]✓[/green] Wrote {p['defs_yaml']}")
        written.append({
            "id": p["id"],
            "component_type": p["component_type"],
            "target_dir": str(p["target_dir"]),
            "defs_yaml": str(p["defs_yaml"]),
        })

    install = {"packages": missing, "ran": False, "returncode": None, "command": None}
    if missing:
        cmd = _batch_install_command(missing, manager=manager, python=py, project_root=project_root)
        install["command"] = " ".join(cmd)
        if no_install:
            out.print(f"[yellow]·[/yellow] Skipped installing dependencies (--no-install): {install['command']}")
        else:
            out.print(f"\nInstalling {len(missing)} package(s) in one call...")
            # stdout is the JSON summary when --json: keep the installer's own output off it.
            proc = subprocess.run(
                cmd, check=False, cwd=str(project_root) if project_root else None,
                capture_output=as_json, text=True, encoding="utf-8", errors="replace",
            )
            if as_json:
                sys.stderr.write((proc.stdout or "") + (proc.stderr or ""))
            install["ran"] = True
            install["returncode"] = proc.returncode
            if proc.returncode != 0:
                err.print(f"[yellow]⚠[/yellow] Install exited with code {proc.returncode}. Resolve manually:\n   {install['command']}")
            else:
                out.print("[green]✓[/green] Dependencies installed")
    else:
        out.print("[green]✓[/green] Dependencies already satisfied")

    ok = not install["ran"] or install["returncode"] == 0
    if as_json:
        click.echo(json.dumps({"ok": ok, "components": written, "install": install}, indent=2))
    if not ok:
        sys.exit(2)


def _inject_schema_comment(
    yaml_path: Path, component: dict, *, ref: str | None = None
) -> None:
    """Prepend a `yaml-language-server: $schema=<url>` comment to a YAML file.

    This makes editors with the YAML language server (VSCode YAML extension,
    Cursor, Neovim's nvim-lspconfig with yamlls) provide autocomplete, hover
    docs, and validation against the component's schema.json — with no plugin
    config and no local server. The schema URL is fetched directly by the LSP.
    """
    if not yaml_path.exists():
        return
    schema_url = component.get("schema_url")
    if not schema_url:
        return
    if ref:
        schema_url = schema_url.replace("/main/", f"/{ref}/", 1)

    text = yaml_path.read_text(encoding="utf-8")
    if "yaml-language-server" in text:
        return  # already injected, don't double up
    header = f"# yaml-language-server: $schema={schema_url}\n"
    yaml_path.write_text(header + text, encoding="utf-8")


if __name__ == "__main__":
    main()
