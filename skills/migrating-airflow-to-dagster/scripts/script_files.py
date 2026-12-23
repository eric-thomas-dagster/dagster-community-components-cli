"""Script files a BashOperator command runs by path, copied into the converted project under refusal rules, and the template files Airflow read from `template_searchpath`.

Airflow finds a script named by a relative path next to the DAG file or under the DAG's `template_searchpath`. The converted step runs in the Dagster code location, where those folders do not
exist, so a command that runs `./load.sh` fails there. This module finds the files the command names, copies them under `<package>/scripts/` (a path that already starts with `scripts/` keeps it, so `scripts/x.sh` lands at `<package>/scripts/x.sh`) and says so in a `degraded` caveat (the command is not
rewritten: the step must run from that folder, or the command must name the new path).

Refusal rules (a file is never copied when): its name has a `..` segment or is absolute; its real path (symlinks resolved) leaves the folder it was found under; it is larger than 1 MB; it is not
a regular file. The rules follow Airflow's own template loader, which refuses `..`, and the copy-safety practice of Databricks flowx (Apache-2.0, `template_files.py`, read as reference only); the
implementation here is our own.
"""

import shutil
from pathlib import Path
from typing import Any

import shell_check as SH

MAX_BYTES = 1_000_000


def safe_resolve(root: str | Path, rel: str) -> tuple[Path | None, str | None]:
    """(real path, None) of `rel` under `root`, or (None, why it is refused)."""
    if not rel or rel.startswith(("/", "~")) or "\\" in rel or "\x00" in rel:
        return None, "an absolute or malformed path"
    parts = Path(rel).parts
    if ".." in parts:
        return None, "a `..` segment"
    base = Path(root)
    cand = base / Path(*[p for p in parts if p != "."]) if parts else base
    try:
        real, real_root = cand.resolve(strict=True), base.resolve(strict=True)
    except (OSError, RuntimeError):
        return None, "not found"
    if real != real_root and real_root not in real.parents:
        return None, "a symbolic link that leaves the folder"
    if not real.is_file():
        return None, "not a regular file"
    if real.stat().st_size > MAX_BYTES:
        return None, f"larger than {MAX_BYTES} bytes"
    return real, None


def search_roots(dag: dict[str, Any], source_roots: list[str]) -> list[str]:
    """Where Airflow looked: the DAG's `template_searchpath`, then the DAG file's folder (and the extraction's folders)."""
    roots = [*(dag.get("template_searchpath") or [])]
    f = dag.get("file")
    for r in source_roots:
        if f:
            roots.append(str((Path(r) / f).parent))
        roots.append(r)
    seen: list[str] = []
    for r in roots:
        if r not in seen:
            seen.append(r)
    return seen


def command_of(t: dict[str, Any]) -> str | None:
    tf, a = t.get("template_fields") or {}, t.get("args") or {}
    c = a.get("command") if t.get("type") == "SSHOperator" else ((t.get("template_files") or {}).get("bash_command") or tf.get("bash_command"))
    return c if isinstance(c, str) else None


def copy_scripts(dag: dict[str, Any], source_roots: list[str], package_dir: Path) -> tuple[list[dict[str, str]], dict[str, str]]:
    """Copy each script a BashOperator command of `dag` runs by relative path into `package_dir/scripts/`. Returns (degraded caveats, {task: files copied}). Remote (SSH) commands are not touched."""
    caveats: list[dict[str, str]] = []
    copied: dict[str, str] = {}
    roots = search_roots(dag, source_roots)
    for t in dag.get("tasks", []):
        if t.get("type") not in ("BashOperator", "_BashDecoratedOperator") or t.get("is_mapped"):
            continue
        cmd = command_of(t)
        if not cmd:
            continue
        for ref in SH.script_refs(cmd):
            found, why = None, "not found under the DAG's template_searchpath or the DAG folder"
            for r in roots:
                p, w = safe_resolve(r, ref)
                if p is not None:
                    found = p
                    break
                if w not in ("not found",):
                    why = w or why
            if found is None:
                if why != "not found under the DAG's template_searchpath or the DAG folder" or ref.endswith((".sh", ".bash")):
                    caveats.append({"task": t["task_id"], "kind": "degraded", "reason": f"the command runs the script `{ref}`, which was not copied into the project ({why}): put it where the step can run it"})
                continue
            parts_ = [p for p in Path(ref).parts if p != "."]
            dest = package_dir / Path(*parts_) if parts_[0] == "scripts" else package_dir / "scripts" / Path(*parts_)      # `scripts/x.sh` keeps its own path (not scripts/scripts/x.sh)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(found, dest)
            rel = dest.relative_to(package_dir).as_posix()
            copied[t["task_id"]] = (copied.get(t["task_id"], "") + ", " if t["task_id"] in copied else "") + rel
            jinja = " Its text has Jinja that nothing renders (Airflow does not render a script run by path either)." if ("{{" in found.read_text(encoding="utf-8", errors="replace") or "{%" in found.read_text(encoding="utf-8", errors="replace")) else ""
            caveats.append({"task": t["task_id"], "kind": "degraded", "reason": f"the command runs the script `{ref}`, a file Airflow found at {found}: it was copied unchanged to `{rel}` in the package. The command still names `{ref}`: "
                                                                                 f"run the step from " + ("the package folder" if parts_[0] == "scripts" else "that folder") + f" (the Dagster code location's working directory is not the DAG folder) or change the path.{jinja}"})
    return caveats, copied


def jinja_statement_caveats(dag: dict[str, Any]) -> list[dict[str, str]]:
    """A template file used as a BashOperator's command that holds Jinja statements (`{% %}`): the converted step renders it at run time with the runtime's own Jinja environment, which the converter checked
    parses and uses only supported names, but not that it renders to what Airflow's did."""
    out = []
    for t in dag.get("tasks", []):
        txt = (t.get("template_files") or {}).get("bash_command")
        if isinstance(txt, str) and "{%" in txt and t.get("type") in ("BashOperator", "_BashDecoratedOperator"):
            out.append({"task": t["task_id"], "kind": "degraded", "reason": "the command is a script file read from template_searchpath with Jinja statements (`{% %}`): the converted step renders it at run time with the generated runtime's Jinja environment, "
                                                                            "not Airflow's; compare the rendered script with what Airflow rendered (the parity run covers it only where the DAG can run)"})
    return out
