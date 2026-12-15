"""Validation gates for a generated project. Gates 1-3 are the ADF skill's (`adf_to_dagster.validate`: compile, `dg list defs`, assets and deps
match the manifest); gate 4 runs every asset once with SSIS_DRY_RUN=1, where a stub must fail with SSIS-CAVEAT and nothing else may fail."""
from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from adf_to_dagster.validate import GateResult, validate as _validate  # shared with the ADF skill

__all__ = ["GateResult", "validate", "execute", "ExecResult"]


def validate(project: Path, manifest: dict) -> GateResult:
    return _validate(Path(project), manifest)


_EXEC = r"""
import json, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
import dagster as dg
pkg_dir = next(p for p in Path("src").iterdir() if (p / "defs").is_dir())
defs = dg.load_from_defs_folder(path_within_project=pkg_dir)
job = defs.get_implicit_global_asset_job_def()
out = {}
for spec in defs.resolve_all_asset_specs():
    r = job.execute_in_process(asset_selection=[spec.key], raise_on_error=False)
    err = ""
    if not r.success:
        for e in r.all_events:
            d = e.event_specific_data
            if e.is_failure and getattr(d, "error", None):
                er = d.error
                while getattr(er, "cause", None):
                    er = er.cause
                err = (er.message or er.cls_name or "").strip()
                break
    out["/".join(spec.key.path)] = {"ok": r.success, "error": err}
print("SSIS_EXEC_RESULT=" + json.dumps(out))
"""


@dataclass
class ExecResult:
    ran: dict = field(default_factory=dict)
    problem: str = ""

    @property
    def stubs(self) -> list[str]:
        return [a for a, r in self.ran.items() if not r["ok"] and "SSIS-CAVEAT" in r["error"]]

    @property
    def unexpected(self) -> dict[str, str]:
        return {a: r["error"] or "failed" for a, r in self.ran.items() if not r["ok"] and "SSIS-CAVEAT" not in r["error"]}

    @property
    def ok(self) -> bool:
        return not self.problem and not self.unexpected


def execute(project: Path) -> ExecResult:
    res = ExecResult()
    project = Path(project)
    for f in (project / "src").rglob("defs.yaml"):
        t = f.read_text(encoding="utf-8")
        m = re.search(r"type:\s*dagster_community_components\.(\w+)", t)
        if m and not m.group(1).endswith("ResourceComponent") and "dry_run:" not in t:   # a resource only connects when an asset uses it
            res.problem = f"gate 4 refused: {f} uses a registry component without dry_run, which would connect to the real service"
            return res
    proc = subprocess.run(["uv", "run", "python", "-c", _EXEC], cwd=project, capture_output=True, text=True,
                          env={**os.environ, "SSIS_DRY_RUN": "1"})
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("SSIS_EXEC_RESULT=")), None)
    if proc.returncode != 0 or line is None:
        res.problem = f"gate 4 could not run: {(proc.stderr or proc.stdout)[-1500:]}"
        return res
    res.ran = json.loads(line.split("=", 1)[1])
    return res
