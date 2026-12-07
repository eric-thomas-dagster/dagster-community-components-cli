"""Component installation — fetch files, write to disk, install requirements."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .registry import fetch_file

# Files that may be present in a component directory in the registry.
# We attempt each — missing files are skipped silently.
COMPONENT_FILES = (
    "component.py",
    "io_manager.py",        # split-architecture IO managers
    "__init__.py",          # split-architecture re-exports
    "README.md",
    "schema.json",
    "example.yaml",
    "requirements.txt",
)


class InstallError(Exception):
    pass


def parse_component_ref(spec: str) -> tuple[str, str | None]:
    """Split an `id@ref` spec into (id, ref).

    Examples:
        "postgres_resource"             -> ("postgres_resource", None)
        "s3_parquet_io_manager@v1.2.0"  -> ("s3_parquet_io_manager", "v1.2.0")
        "one_hot_encoding@a1b2c3d"      -> ("one_hot_encoding", "a1b2c3d")
    """
    if "@" in spec:
        cid, ref = spec.split("@", 1)
        return cid.strip(), ref.strip() or None
    return spec.strip(), None


def file_url_for(component: dict, filename: str, ref: str | None = None) -> str:
    """Build the raw-content URL for a file inside a component directory.

    The manifest has `<file>_url` for component.py, README.md, etc. — but we
    can't rely on every file being listed. Instead, derive the URL from the
    `component_url` (which we know exists) by swapping the trailing filename.

    If `ref` is provided, the `/main/` segment in the URL is replaced with
    `/<ref>/` so files are pulled from the pinned commit / tag / branch.
    """
    base = component.get("component_url")
    if not base:
        raise InstallError(f"Component '{component.get('id')}' has no component_url in manifest")
    if ref:
        base = base.replace("/main/", f"/{ref}/", 1)
    # base ends in `.../component.py` — strip it, append the requested filename
    prefix = base.rsplit("/", 1)[0]
    return f"{prefix}/{filename}"


def fetch_component_files(
    component: dict, *, ref: str | None = None
) -> dict[str, bytes]:
    """Download every known file for a component. Returns {filename: bytes}.

    If `ref` is provided, files are pulled from that commit / tag / branch
    instead of `main`.
    """
    out: dict[str, bytes] = {}
    for filename in COMPONENT_FILES:
        url = file_url_for(component, filename, ref=ref)
        try:
            out[filename] = fetch_file(url)
        except Exception:
            # File doesn't exist for this component — skip
            continue
    if "component.py" not in out:
        ref_msg = f" at ref '{ref}'" if ref else ""
        raise InstallError(
            f"Could not fetch component.py for '{component['id']}'{ref_msg} — "
            f"the registry may be stale or the ref may not exist"
        )
    return out


_CLAIM_NAME = ".dg-community-install.lock"


def write_files(target_dir: Path, files: dict[str, bytes], *, force: bool = False) -> list[Path]:
    """Write fetched files into target_dir. Returns list of paths written.

    Claims `target_dir` atomically before checking/writing anything else.
    The original shape here was a check-then-act race: `.exists() and
    any(iterdir())` followed, later, by a separate `mkdir(exist_ok=True)` and
    per-file writes — two concurrent `add` invocations targeting the same
    not-yet-created `target_dir` could both pass the "doesn't exist yet"
    check before either created it, then both proceed to write, silently
    interleaving two installs with no error from either side. Reproduced
    locally by running `add` for the same component id twice in parallel
    against an empty target.

    The fix: create a claim file inside `target_dir` with `O_EXCL`, which is
    atomic at the OS level — only one concurrent caller can win it. Only the
    winner proceeds to the (now race-free) "already has real content?" check
    and the actual writes; everyone else gets a clear, actionable error
    instead of silently racing the winner. The claim is removed in a
    `finally`, so it never blocks a later, non-concurrent re-run — except in
    the rare case of a hard crash/kill mid-install, in which case `--force`
    (or manually removing the `.dg-community-install.lock` file) unblocks it.
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    claim_path = target_dir / _CLAIM_NAME

    held_claim = False
    try:
        fd = os.open(str(claim_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        if not force:
            raise InstallError(
                f"Another `add`/`update` appears to be writing to this target right "
                f"now: {target_dir}\n"
                f"Wait for it to finish and retry, or use --force if you're sure "
                f"nothing else is running (a stale lock can be left behind by a "
                f"killed/crashed process)."
            )
        # --force: proceed even though a (possibly stale) claim is present.
    else:
        os.close(fd)
        held_claim = True

    try:
        existing = [p for p in target_dir.iterdir() if p.name != _CLAIM_NAME]
        if existing and not force:
            raise InstallError(
                f"Target directory is not empty: {target_dir}\n"
                f"Use --force to overwrite, or --target-dir to choose a different location."
            )

        written: list[Path] = []
        for name, content in files.items():
            path = target_dir / name
            path.write_bytes(content)
            written.append(path)
        return written
    finally:
        if held_claim:
            claim_path.unlink(missing_ok=True)


def write_marker(
    target_dir: Path, component: dict, *, ref: str | None = None
) -> Path:
    """Write a marker file recording install metadata.

    Used by `dagster-component list` to detect components installed by us, and
    by future `outdated` tooling to compare a pinned ref against latest.
    """
    marker = target_dir / ".dg-community.json"
    payload = {
        "id": component.get("id"),
        "name": component.get("name"),
        "category": component.get("category"),
        "ref": ref or "main",
        "version": component.get("version", "1.0.0"),
        "registry_url": component.get("component_url"),
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    marker.write_text(json.dumps(payload, indent=2) + "\n")
    return marker


def parse_requirements(target_dir: Path) -> list[str]:
    """Return non-comment, non-empty lines from the component's requirements.txt."""
    req_file = target_dir / "requirements.txt"
    if not req_file.exists():
        return []
    out: list[str] = []
    for line in req_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        out.append(line)
    return out


def install_requirements(packages: list[str], *, manager: str = "auto") -> int:
    """Install pip packages. Returns the subprocess exit code (0 = success)."""
    if not packages:
        return 0

    if manager == "auto":
        manager = _detect_package_manager()

    if manager == "uv":
        cmd = ["uv", "pip", "install", *packages]
    else:
        cmd = [sys.executable, "-m", "pip", "install", *packages]

    proc = subprocess.run(cmd, check=False)
    return proc.returncode


def _detect_package_manager() -> str:
    """Return 'uv' if uv is on PATH, else 'pip'."""
    return "uv" if shutil.which("uv") else "pip"


def remove_component(target_dir: Path) -> None:
    """Remove a previously-installed component directory."""
    if not target_dir.exists():
        raise InstallError(f"Not found: {target_dir}")
    marker = target_dir / ".dg-community.json"
    if not marker.exists():
        raise InstallError(
            f"Not a community component (no .dg-community.json marker): {target_dir}\n"
            f"Refusing to remove to avoid clobbering hand-written code."
        )
    shutil.rmtree(target_dir)
