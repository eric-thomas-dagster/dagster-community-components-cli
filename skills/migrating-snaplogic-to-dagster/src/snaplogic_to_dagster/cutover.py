"""Cutover pack: CONNECTIONS.md (SnapLogic Accounts -> Dagster resources), .env.example (names only), CUTOVER.md (per-pipeline checklist with the coverage line),
DEFERRED.md (every snap that is not plainly native). Nothing here touches SnapLogic or a Dagster deployment, and no value is ever written."""

from pathlib import Path

LABEL = "Converted and tested against documented behavior only: no SnapLogic engine was available, so equivalence to SnapLogic is not claimed."


def _cov_line(cov: dict) -> str:
    return (f"component coverage: {cov['native']} native, {cov['native-with-todo']} native-with-todo, {cov['stub']} stub, {cov['unsupported']} unsupported "
            f"of {cov['snaps']} snaps ({cov['native_pct']}% native, {cov['converted_pct']}% converted incl. TODO)")


def render_env(proj) -> str:
    lines = ["# Names only. Set real values in your deployment's environment configuration or secret store; never commit them here.",
             "# SNAPLOGIC_FILE_ROOT: directory that stands in for SnapLogic's project-space file store (paths without a scheme, sldb:/// and plexfs:/).",
             "SNAPLOGIC_FILE_ROOT=", ""]
    for a in proj.accounts.values():
        if a.env and a.used_by and a.yaml_doc and any(a in r.accounts for r in proj.pipelines):
            lines.append(f"# {a.label} ({a.ref_class}) used by: {', '.join(sorted(a.used_by))}")
            lines += [f"{e}=" for e in a.env]
    tasks = getattr(proj, "tasks", [])
    if tasks:
        lines += ["", "# SnapLogic tasks for Pipeline Execute children not in the export (defs/snaplogic_tasks): org, login, and each task's invoke URL from SnapLogic",
                  "SNAPLOGIC_ORG=", "SNAPLOGIC_EMAIL=", "SNAPLOGIC_PASSWORD="]
        lines += [t["env"] + "=" for t in tasks if t.get("env")]
    return "\n".join(lines) + "\n"


def render_connections(proj) -> str:
    lines = ["# Connections to resources", "", LABEL, "",
             "Every SnapLogic Account the exports reference, and how it is reached from Dagster. A snap that calls a service becomes a registry `*ResourceComponent` plus plain "
             "Python inside the op. A `.slp` carries only an account's label and class, never credentials: set the environment names listed, in your deployment's environment "
             "configuration or secret store.", "",
             "Install the project with its dependencies (`pip install -e .` or `uv sync` in the project root) before running pipelines: the registry resources "
             "import their client packages (dagster-snowflake, dagster-aws, ...) on first use, so the project loads without them, but an op that calls a service "
             "whose package from `pyproject.toml` is missing fails with an install hint.", "",
             "| Account (label) | SnapLogic class | Dagster resource | Emitted | Environment names | Used by | Notes |", "|---|---|---|---|---|---|---|"]
    emitted = {a.key for r in proj.pipelines for a in r.accounts}
    for a in sorted(proj.accounts.values(), key=lambda x: x.key):
        lines.append(f"| {a.label} | {a.ref_class or '-'} | {a.component or 'none found'} (`{a.key}`) | {'yes' if a.key in emitted else 'no'} | "
                     f"{', '.join(a.env) or '-'} | {', '.join(sorted(a.used_by)) or '-'} | {a.note} |")
    if not proj.accounts:
        lines.append("| - | - | - | - | - | - | no snap references an Account |")
    return "\n".join(lines) + "\n"


def render_cutover(proj, manifest: dict) -> str:
    lines = ["# Cutover checklist", "", LABEL, "",
             f"Overall {_cov_line(manifest['total'])}.", "",
             "One pipeline at a time, only with the pipeline owner's explicit approval at each step. Nothing here changes SnapLogic: no SnapLogic task is paused by this "
             "tool. A pipeline's tasks live outside the `.slp`, in `.slt` files: with those in the export the schedules below are the tasks' own, without them each "
             "schedule is a placeholder. Every schedule is stopped.", ""]
    if proj.task_notes:
        lines += ["Task files that match no converted pipeline:", ""] + [f"- {n}" for n in proj.task_notes] + [""]
    for r in proj.pipelines:
        cov = r.coverage()
        blockers = cov["stub"] + cov["unsupported"] + cov["native-with-todo"]
        lines += [f"## {r.name} (`{r.slug}`)", "",
                  f"- {_cov_line(cov)}",
                  f"- Disposition: {'ready to compare' if blockers == 0 else 'not ready: ' + str(blockers) + ' snap(s) need a decision (see DEFERRED.md)'}",
                  f"- [ ] Environment names set for: {', '.join(e for a in r.accounts for e in a.env) or 'none needed'} (see `.env.example`)",
                  "- [ ] Resolve every TODO(SNAPLOGIC) in the module and every row for this pipeline in DEFERRED.md",
                  "- [ ] Run the asset in a non-production environment and compare its outputs with a SnapLogic run of the same inputs (this tool compared nothing)",
                  *[f"- Schedule `{x['name']}` (stopped): cron `{x['cron']}` {x['timezone']}, from SnapLogic task {x['task']!r}" for x in r.schedules],
                  *[f"- Not run by SnapLogic, so not converted: {x['label']} ({x['class']}): {x['reason']}" for x in r.dropped],
                  *[f"- Finding: {w}" for w in r.warnings],
                  "- [ ] Who starts it today? Find the SnapLogic task (triggered or scheduled) that runs this pipeline and record it here; the task URL is needed for tier 1 below",
                  "- [ ] With approval, stop the SnapLogic task; keep it, do not delete it, until Dagster has run a full cycle cleanly. Rollback: re-enable the SnapLogic task",
                  "- Tier-1 option (no conversion needed): registry `SnapLogicProjectComponent` with `tasks:` declaring this pipeline's task and its `invoke_url` "
                  "(the URL cannot be derived from the export) lets Dagster observe or invoke the existing SnapLogic task while this conversion is finished.", ""]
    for s in proj.skipped:
        lines.append(f"- Skipped {s['source']}: {s['reason']}")
    return "\n".join(lines) + "\n"


def render_deferred(proj) -> str:
    lines = ["# Deferred and open snaps", "", LABEL, "",
             "A snap is here when it is native-with-todo (an unverified assumption, or an expression that fails with `SNAPLOGIC-CAVEAT` when evaluated), a stub or "
             "unsupported (its op fails with `SNAPLOGIC-CAVEAT`). Plainly native snaps are not listed; their ignored settings are in `coverage.json` notes.", "",
             "| Pipeline | Snap | Class | Status | Why |", "|---|---|---|---|---|"]
    n = 0
    for r in proj.pipelines:
        for o in r.outcomes:
            if o.status == "native":
                continue
            n += 1
            why = " ; ".join(o.todos).replace("|", "/").replace("\n", " ")
            lines.append(f"| {r.slug} | {o.label} | {o.class_id.replace('com-snaplogic-snaps-', '')} | {o.status} | {why or '-'} |")
        for x in r.dropped:
            n += 1
            lines.append(f"| {r.slug} | {x['label']} | {x['class']} | dropped | {x['reason']}: SnapLogic does not run it, so it is not converted (nor counted) |")
    for s in proj.skipped:
        lines.append(f"| (file) | {Path(s['source']).name} | - | skipped | {s['reason']} |")
    if not n and not proj.skipped:
        lines.append("| - | - | - | - | nothing deferred |")
    return "\n".join(lines) + "\n"


def write_all(proj, manifest: dict, out_dir) -> list[str]:
    out = Path(out_dir)
    files = {".env.example": render_env(proj), "CONNECTIONS.md": render_connections(proj), "CUTOVER.md": render_cutover(proj, manifest),
             "DEFERRED.md": render_deferred(proj)}
    for n, t in files.items():
        (out / n).write_text(t, encoding="utf-8")
    return list(files)
