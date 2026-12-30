"""Validation gates for a generated project.

Gate 1: generated Python compiles.
Gate 2: `dg list defs --json` succeeds (definitions load).
Gate 3: the loaded definitions match the manifest's expectations (assets, deps, jobs, schedules).
Gate 4 (`execute`, opt-in): every asset runs once with RMJ_DRY_RUN=1: commands and SQL are rendered and logged but not executed, scripts
are compiled, retries/pools/dependencies are exercised by Dagster itself. A stub must fail with RMJ-CAVEAT and nothing else may fail.
Both outputs support it: the python runtime honors RMJ_DRY_RUN, and every generated registry component carries
`dry_run: "{{ env.RMJ_DRY_RUN == '1' }}"` (registry 0.10.206 `dry_run` field, resolved when the definitions load). A components project whose
YAML has such a component without that switch would run the real commands, so it is refused.
"""

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class GateResult:
    gate1: bool = True
    gate2: bool = True
    errors: list[str] = field(default_factory=list)
    passed_units: list[str] = field(default_factory=list)
    failed_units: dict[str, list[str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.gate1 and self.gate2 and not self.failed_units


def _load_defs(project: Path) -> tuple[dict | None, str]:
    proc = subprocess.run(["uv", "run", "dg", "list", "defs", "--json"], cwd=project,
                          capture_output=True, text=True, encoding="utf-8")
    if proc.returncode != 0:
        return None, (proc.stderr or proc.stdout)[-2000:]
    start = proc.stdout.find("{")
    try:
        return json.loads(proc.stdout[start:]), ""
    except json.JSONDecodeError as e:
        return None, f"could not parse dg output: {e}"


def validate(project: Path, manifest: dict) -> GateResult:
    res = GateResult()

    for py in sorted((project / "src").rglob("*.py")):
        try:
            compile(py.read_text(encoding="utf-8-sig"), str(py), "exec")
        except SyntaxError as e:
            res.gate1 = False
            res.errors.append(f"gate 1: {py}: {e}")
    if not res.gate1:
        return res

    defs, err = _load_defs(project)
    if defs is None:
        res.gate2 = False
        res.errors.append(f"gate 2: definitions failed to load: {err}")
        return res

    assets = {a["asset_key"]: set(a["dependency_keys"]) for a in defs["assets"]}
    jobs = {j["name"] for j in defs["jobs"]}
    scheds = {s["name"]: s["cron_schedule"] for s in defs["schedules"]}
    sensors = {s["name"] for s in defs.get("sensors", [])}

    for u in manifest["units"]:
        exp, problems = u["expected"], []
        if "asset" in exp:
            if exp["asset"] not in assets:
                problems.append(f"asset {exp['asset']!r} missing")
            elif assets[exp["asset"]] != set(exp.get("deps", [])):
                problems.append(f"asset {exp['asset']!r} deps {sorted(assets[exp['asset']])} != expected {sorted(exp.get('deps', []))}")
        if "sensor" in exp and exp["sensor"] not in sensors:
            problems.append(f"sensor {exp['sensor']!r} missing")
        if "job" in exp and exp["job"] not in jobs:
            problems.append(f"job {exp['job']!r} missing")
        for s in exp.get("schedules", []):
            if s["name"] not in scheds:
                problems.append(f"schedule {s['name']!r} missing")
            elif scheds[s["name"]] != s["cron"]:
                problems.append(f"schedule {s['name']!r} cron {scheds[s['name']]!r} != expected {s['cron']!r}")
        if problems:
            res.failed_units[u["id"]] = problems
        elif exp:
            res.passed_units.append(u["id"])
    return res


_EXEC_SCRIPT = r"""
import json, sys, warnings
from pathlib import Path
warnings.filterwarnings("ignore")
import dagster as dg
pkg_dir = next(p for p in Path("src").iterdir() if (p / "defs").is_dir())
defs = dg.load_from_defs_folder(path_within_project=pkg_dir)
job = defs.get_implicit_global_asset_job_def()
out = {}
import os
body_cfg = json.loads(os.environ.get("RMJ_EXEC_BODIES") or "{}")
for spec in defs.resolve_all_asset_specs():
    key = spec.key
    if not defs.get_assets_def(key).is_executable:      # an external asset (a RunMyJobs event): reported, never run
        continue
    run_config = {"ops": {key.to_python_identifier(): {"config": body_cfg["/".join(key.path)]}}} if "/".join(key.path) in body_cfg else None
    r = job.execute_in_process(asset_selection=[key], raise_on_error=False, run_config=run_config)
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
    out["/".join(key.path)] = {"ok": r.success, "error": err}
print("RMJ_EXEC_RESULT=" + json.dumps(out))
"""


@dataclass
class ExecResult:
    ran: dict[str, dict] = field(default_factory=dict)       # asset -> {ok, error}
    problem: str = ""

    @property
    def stubs(self) -> list[str]:
        return [a for a, r in self.ran.items() if not r["ok"] and "RMJ-CAVEAT" in r["error"]]

    @property
    def unexpected(self) -> dict[str, str]:
        return {a: r["error"] or "failed" for a, r in self.ran.items() if not r["ok"] and "RMJ-CAVEAT" not in r["error"]}

    @property
    def ok(self) -> bool:
        return not self.problem and not self.unexpected


_DRY_RUN_COMPONENTS = ("ShellCommandAssetComponent", "SqlAssetComponent", "TaskChainAssetComponent", "EnrichedDbtCloudWorkspaceComponent", "DbtCloudTriggerJobComponent",
                       "EmailSendAssetComponent", "SapJobTriggerAssetComponent", "WaitUntilAssetComponent")


def gate4_refusal_reason(project: Path) -> str | None:
    """Why gate 4 would refuse the project (a registry component that runs real work without the RMJ_DRY_RUN switch), else None."""
    import re
    docs = [(f, d) for f in (project / "src").rglob("defs.yaml") for d in f.read_text(encoding="utf-8-sig").split("\n---\n")]
    plain = sorted({str(f.relative_to(project)) for f, d in docs
                    if re.search(r"type:\s*dagster_community_components\.(" + "|".join(_DRY_RUN_COMPONENTS) + r")\b", d) and "RMJ_DRY_RUN" not in d})
    if plain:
        return (f"gate 4 refused: {', '.join(plain)} have a registry component with no dry_run switch, which would run the real commands. "
                "Set `dry_run: \"{{ env.RMJ_DRY_RUN == '1' }}\"` on it (the converter does)")
    return None


def execute(project: Path) -> ExecResult:
    """Gate 4: run every asset once in dry-run mode."""
    res = ExecResult()
    import re
    docs = [(f, d) for f in (project / "src").rglob("defs.yaml") for d in f.read_text(encoding="utf-8-sig").split("\n---\n")]
    refused = gate4_refusal_reason(project)
    if refused:
        res.problem = refused
        return res
    # A mail asset whose recipient or subject is supplied at run time reads it from an env var; give those a placeholder so the dry run can resolve them.
    mail_env = {m: ("dry run" if k.startswith("subject") else "dry-run@example.invalid")
                for _, d in docs for k, m in re.findall(r"\b((?:to|cc|bcc|subject)_env_var):\s*\"?([A-Z][A-Z0-9_]+)", d)}
    # A mail asset whose body is supplied at run time (no `body` or `html_body` in its YAML, registry 0.10.207) gets one through run config for the dry run.
    bodies = {m.group(1).strip().strip('"'): {"body": "dry run"} for _, d in docs if "EmailSendAssetComponent" in d and not re.search(r"\n\s+(body|html_body):", d)
              for m in [re.search(r"\basset_key:\s*(\S+)", d)] if m}
    # A step whose parameters are given when the run starts (env_from_config) gets a placeholder for each.
    for _, d in docs:
        if (c := re.search(r"\n  env_from_config: (\{.*\})", d)) and (n := re.search(r"\n  asset_name: (\S+)", d)):
            bodies[json.loads(n.group(1))] = {k: "dry run" for k in json.loads(c.group(1))}
    # The dbt Cloud resource's account id is an integer read at load (the token is read lazily since 0.10.209, and nothing is sent in a dry run), so give the account id a placeholder.
    dbt_env = {"DBT_CLOUD_ACCOUNT_ID": "1"} if any("DbtCloudResourceComponent" in d for _, d in docs) else {}
    # A generated SQL step's database is a resource whose URL is a dg.EnvVar, resolved when the run starts: give it a placeholder (a dry run never connects).
    conn_env = {m: "sqlite://" for f in (project / "src").rglob("rmj_connections.py") for m in re.findall(r"EnvVar\('(RMJ_CONN_\w+)'\)", f.read_text(encoding="utf-8"))}
    proc = subprocess.run(["uv", "run", "python", "-c", _EXEC_SCRIPT], cwd=project, capture_output=True, text=True,
                          env={**mail_env, **dbt_env, **conn_env, **__import__("os").environ, "RMJ_DRY_RUN": "1", "RMJ_EXEC_BODIES": json.dumps(bodies)}, encoding="utf-8")
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("RMJ_EXEC_RESULT=")), None)
    if proc.returncode != 0 or line is None:
        res.problem = f"gate 4 could not run: {(proc.stderr or proc.stdout)[-1500:]}"
        return res
    res.ran = json.loads(line.split("=", 1)[1])
    return res
