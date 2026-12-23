#!/usr/bin/env python3
"""Run a migration skill's converter on uploaded pipeline definitions and package a Dagster project.

Written for the static_site `site_type: upload` page (a Vercel Sandbox runs it), and usable on its own:

    python runner.py prepare --input DIR --work DIR [--tool auto|airflow|adf|streamsets|snaplogic|runmyjobs|
                             alteryx|controlm|ssis|dbt_cloud] [--pkg NAME]
                             [--option NAME=VALUE ...]
    python runner.py check   --work DIR

prepare  reads the input WITHOUT executing it (every converter is static), writes the Dagster project to WORK/project,
         a per-pipeline WORK/report.json, and installs the project's Python requirements (the only step that needs
         network access: run it with access to PyPI only).
check    runs `dg check defs` on the project (this imports the generated code, so run it with no network access),
         writes REPORT.md into the project and zips it to WORK/result.zip.

Converter options (OPTIONS below) come from the tool page's fields (env SKILL_FIELD_<NAME>, set by skill_run) or
`--option NAME=VALUE`. Each is checked against a fixed list of choices or a pattern before it reaches a command line;
an empty value keeps the skill's default. The values used are recorded in report.json and REPORT.md.

Both write WORK/status.json as they go: {"phase", "message", "log": [...]}; the page shows it.
The skills are read from the checkout this file lives in (tools/migrate_service/../../skills), so the page always
runs the skill version it fetched; report.json names that commit (SKILL_COMMIT env var, or `git rev-parse`).
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILLS = REPO / "skills"
TOOLS = {
    "airflow": "migrating-airflow-to-dagster",
    "adf": "migrating-adf-to-dagster",
    "streamsets": "migrating-streamsets-to-dagster",
    "snaplogic": "migrating-snaplogic-to-dagster",
    "runmyjobs": "migrating-runmyjobs-to-dagster",
    "alteryx": "migrating-alteryx-to-dagster",
    "controlm": "migrating-controlm-to-dagster",
    "ssis": "migrating-ssis-to-dagster",
    "dbt_cloud": "migrating-dbt-cloud-to-dagster",
}
LABELS = {"airflow": "Apache Airflow", "adf": "Azure Data Factory", "streamsets": "StreamSets", "snaplogic": "SnapLogic",
          "runmyjobs": "Redwood RunMyJobs", "alteryx": "Alteryx", "controlm": "Control-M", "ssis": "SSIS", "dbt_cloud": "dbt Cloud"}
MODULES = {"adf": "adf_to_dagster", "streamsets": "streamsets_to_dagster", "snaplogic": "snaplogic_to_dagster",
           "runmyjobs": "runmyjobs_to_dagster", "alteryx": "alteryx_to_dagster", "controlm": "controlm_to_dagster",
           "ssis": "ssis_to_dagster", "dbt_cloud": "dbt_cloud_to_dagster"}
# Skills whose package imports a sibling skill's package (ssis_to_dagster uses adf_to_dagster's shared gates).
SIBLINGS = {"ssis": ["adf"]}
# Row statuses beyond converted / stubbed / failed, and how the page colours them.
STATUS_TONES = {"bridged": "warn", "deferred": "warn", "skipped": "warn", "removed": "good"}
STATUS_WORDS = {"converted": "converted cleanly", "stubbed": "with stubs to finish by hand", "failed": "not converted",
                "bridged": "bridged (the job stays in Control-M and Dagster orders it)", "deferred": "deferred with a reason",
                "skipped": "skipped (deleted in the source)", "removed": "removed (dummy jobs, their dependencies rewired)"}
WORKFLOW_SUFFIXES = {"alteryx": (".yxmd", ".yxmc", ".yxwz", ".yxzp", ".yxmz"), "ssis": (".dtsx", ".ispac", ".dtproj")}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "site-packages"}
MAX_LOG = 400
# The page's secret fields (SKILL_SECRET_<NAME>), taken out of the environment when prepare starts, so no converter,
# package install or converted code this runner starts can read them; only the step that needs one gets it.
_SECRETS: dict[str, str] = {}


# --- converter options ---------------------------------------------------------------------------------------------
# name -> (step, flag, kind, allowed, label). step: the command the flag goes to (airflow: "reader" = static_ir.py,
# "convert" = convert_ir.py; the other tools: "convert"). kind: choice (allowed = values), text (allowed = a regex the
# whole value must match), flag (a checkbox: allowed = (flag when checked, flag when unchecked), either may be None).
# A value never reaches a command line unchecked, and a text value never starts with "-".
_DATE = r"\d{4}-\d{2}-\d{2}"
_RELDIR = r"(?!.*\.\.)(?![/\\])[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}"
_NAMES = r"[A-Za-z0-9_.+-]+(,[A-Za-z0-9_.+-]+)*"
_IDS = r"\d+(,\d+)*"
OPTIONS: dict[str, dict[str, tuple]] = {
    "airflow": {
        "airflow_major": ("reader", "--airflow-major", "choice", ("2", "3"), "Airflow version"),
        "expand_factories": ("reader", None, "flag", (None, "--no-expand"), "Expand loops, factories and dag-factory YAML"),
        "dags_root": ("reader", "--pythonpath", "text", _RELDIR, "Extra import root inside the upload"),
        "output": ("convert", "--output", "choice", ("components", "python"), "Output"),
        "mapping": ("convert", "--mapping", "choice", ("graph", "partitions"), "Mapping"),
        "granularity": ("convert", "--granularity", "choice", ("product", "task"), "Granularity"),
        "catchup": ("convert", "--catchup", "choice", ("defer", "ignore", "partitions"), "catchup=True DAGs"),
        "partition_start": ("convert", "--partition-start", "text", _DATE, "Partitions start"),
        "service_calls": ("convert", "--service-calls", "choice", ("registry", "shims"), "Service calls"),
        "sensor_triggers": ("convert", "--sensor-triggers", "choice", ("auto", "split", "off"), "Root sensors"),
        "dataset_keys": ("convert", "--dataset-keys", "choice", ("path", "script-orchestrator"), "Dataset asset keys"),
        "caveats": ("convert", "--caveats", "choice", ("raise", "skip", "off"), "Stubbed steps"),
        "dbt_dir": ("convert", "--dbt-dir", "text", _RELDIR, "dbt projects folder"),
        "provided_tools": ("convert", "--provided-tools", "text", _NAMES, "Programs in the image"),
        "return_all": ("convert", "--return-all", "flag", ("--return-all", None), "Return every Python task's value"),
    },
    "streamsets": {
        "dataframe_route": ("convert", "--dataframe-route", "flag", ("--dataframe-route", None), "Polars route for linear pipelines"),
    },
    "runmyjobs": {
        "output": ("convert", "--output", "choice", ("components", "python"), "Output"),
        "chains": ("convert", "--chains", "choice", ("task", "assets"), "Chains as"),
        "dbt_model_jobs": ("convert", "--dbt-model-jobs", "text", _IDS, "dbt Cloud jobs with per-model assets"),
    },
    "adf": {},
    "snaplogic": {},
    "alteryx": {},
    "ssis": {},
    "controlm": {
        "timezone": ("convert", "--timezone", "text", r"[A-Za-z][A-Za-z0-9_+-]*(/[A-Za-z0-9_+-]+){0,2}", "Control-M server time zone"),
        "new_day": ("convert", "--new-day", "text", r"([01]\d|2[0-3])[0-5]\d", "New Day time (HHMM)"),
        "partition_start": ("convert", "--partition-start", "text", _DATE, "First partition of the bridge assets"),
        "run_as": ("convert", "--run-as", "choice", ("none", "sudo"), "Shell jobs run as"),
    },
    # dbt Cloud: the fetch step reads the account through the Admin API (GET only) with the token from the page's secret
    # field dbt_cloud_token; the base URL must be a dbt Cloud access URL, so the token can only go to dbt Cloud.
    "dbt_cloud": {
        "dbt_account_id": ("fetch", "--account-id", "text", r"\d{1,12}", "dbt Cloud account ID"),
        "dbt_base_url": ("fetch", "--base-url", "text", r"https://([a-z0-9-]+\.)*(getdbt\.com|dbt\.com)/?", "dbt Cloud access URL"),
        "dbt_manifest_jobs": ("fetch", "--manifest-from-job", "pairs", r"\d+=\d+", "Manifests from jobs (PROJECT_ID=JOB_ID)"),
        "dbt_projects": ("map", "--dbt-project", "pairs", r"\d+=" + _RELDIR, "dbt project folders (PROJECT_ID=FOLDER in the upload)"),
        "dbt_environments": ("convert", "--environment", "pairs", r"\d+=\d+", "Environments (PROJECT_ID=ENVIRONMENT_ID)"),
        "chaining": ("convert", "--chaining", "choice", ("sensor", "eager"), "Job-completion triggers"),
        "local_duckdb": ("convert", None, "flag", ("--local-duckdb", None), "Add a local DuckDB output to profiles.yml"),
    },
}
_TRUE, _FALSE = ("true", "1", "on", "yes"), ("false", "0", "off", "no")


def collect_options(tool: str, given: list[str] | None = None, environ=None) -> dict[str, str]:
    """The tool's options from SKILL_FIELD_<NAME> env vars, overridden by NAME=VALUE pairs; empty values dropped."""
    environ = os.environ if environ is None else environ
    vals = {n: environ.get("SKILL_FIELD_" + n.upper(), "") for n in OPTIONS[tool]}
    for kv in given or []:
        name, sep, value = kv.partition("=")
        if not sep or name not in OPTIONS[tool]:
            raise ValueError(f"unknown option for {LABELS[tool]}: {name!r} (known: {', '.join(OPTIONS[tool]) or 'none'})")
        vals[name] = value
    return {n: v.strip() for n, v in vals.items() if v and v.strip()}


def option_args(tool: str, values: dict[str, str]) -> dict[str, list[str]]:
    """Validated values -> extra argv per step. Raises ValueError naming the option on a value that is not allowed."""
    out: dict[str, list[str]] = {}
    for name, value in values.items():
        step, flag, kind, allowed, label = OPTIONS[tool][name]
        if kind == "choice":
            if value not in allowed:
                raise ValueError(f"{label} ({name}): {value!r} is not one of {', '.join(allowed)}")
            args = [flag, value]
        elif kind == "text":
            if value.startswith("-") or not re.fullmatch(allowed, value):
                raise ValueError(f"{label} ({name}): {value!r} is not allowed")
            args = [flag, value]
        elif kind == "pairs":                              # comma-separated items, each passed as its own flag
            items = [x.strip() for x in value.split(",") if x.strip()]
            if not items or any(not re.fullmatch(allowed, x) for x in items):
                raise ValueError(f"{label} ({name}): {value!r} is not allowed")
            args = [a for x in items for a in (flag, x)]
        else:
            low = value.lower()
            if low not in _TRUE + _FALSE:
                raise ValueError(f"{label} ({name}): {value!r} is not true or false")
            f = allowed[0] if low in _TRUE else allowed[1]
            args = [f] if f else []
        out.setdefault(step, []).extend(args)
    return out


class Status:
    """WORK/status.json: {phase, message, progress (0-100), log}. skill_run relays it to the run's log as it changes
    (progress as a `progress: N%` line, which the tool page draws as a bar)."""
    def __init__(self, work: Path):
        self.path = work / "status.json"
        self.data = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {"log": []}

    def set(self, phase: str, message: str = "", **extra) -> None:
        self.data.update(phase=phase, message=message, updated_at=time.time(), **extra)
        self._write()

    def log(self, line: str) -> None:
        print(line, flush=True)
        self.data.setdefault("log", []).append(line[:500])
        self.data["log"] = self.data["log"][-MAX_LOG:]
        self._write()

    def _write(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
        tmp.replace(self.path)


def files_under(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            yield Path(dirpath) / f


def unpack(input_dir: Path, tool: str = "") -> None:
    """Unzip any .zip at the top of the input (a browser upload), refusing paths that escape the folder. A zip that
    looks like a RunMyJobs CAR stays packed (only when the tool is RunMyJobs or not chosen: a zip of Control-M XML
    looks the same)."""
    for z in list(input_dir.glob("*.zip")):
        if z.suffix.lower() == ".zip" and zipfile.is_zipfile(z):
            if tool in ("", "auto", "runmyjobs") and _looks_like_car(z):
                continue
            dest = input_dir / z.stem
            with zipfile.ZipFile(z) as zf:
                for m in zf.infolist():
                    target = (dest / m.filename).resolve()
                    if not str(target).startswith(str(dest.resolve())):
                        raise SystemExit(f"refusing zip entry outside the folder: {m.filename}")
                zf.extractall(dest)
            z.unlink()


def _looks_like_car(z: Path) -> bool:
    if z.suffix.lower() == ".car":
        return True
    try:
        with zipfile.ZipFile(z) as zf:
            names = zf.namelist()[:200]
        return any(n.lower().endswith(".xml") for n in names) and not any(n.endswith((".py", ".json", ".slp")) for n in names)
    except zipfile.BadZipFile:
        return False


def detect(input_dir: Path) -> tuple[str, dict]:
    """Score each tool by what the files look like. Returns the best tool and the scores."""
    score = {t: 0 for t in TOOLS}
    for p in files_under(input_dir):
        suf = p.suffix.lower()
        if suf == ".slp":
            score["snaplogic"] += 5
            continue
        if suf == ".car":
            score["runmyjobs"] += 5
            continue
        if suf in WORKFLOW_SUFFIXES["alteryx"]:
            score["alteryx"] += 5
            continue
        if suf in WORKFLOW_SUFFIXES["ssis"]:
            score["ssis"] += 5
            continue
        if p.name in ("projects.json", "jobs.json", "environments.json") and (p.parent / "jobs.json").exists():
            score["dbt_cloud"] += 3
            continue
        if suf not in (".py", ".json", ".yaml", ".yml", ".xml"):
            continue
        try:
            head = p.read_text(encoding="utf-8", errors="ignore")[:200_000]
        except OSError:
            continue
        if suf == ".py" and re.search(r"^\s*(from|import)\s+airflow\b", head, re.M):
            score["airflow"] += 3
        elif suf in (".yaml", ".yml") and re.search(r"^\s*(default_args|schedule_interval|operator):", head, re.M):
            score["airflow"] += 1
        elif suf == ".json":
            if "Microsoft.DataFactory" in head or ('"activities"' in head and '"properties"' in head):
                score["adf"] += 3
            if '"pipelineConfig"' in head or ('"stages"' in head and '"stageName"' in head) or '"pipelineDefinition"' in head:
                score["streamsets"] += 3
            if re.search(r'"Type"\s*:\s*"(Folder|SimpleFolder|Job:[A-Za-z]+)', head):
                score["controlm"] += 3
        elif suf == ".xml" and re.search(r"<(DEFTABLE|FOLDER|SMART_FOLDER|TABLE)\b", head):
            score["controlm"] += 3
        elif suf == ".xml" and re.search(r"redwood|JobDefinition|JobChain|ProcessDefinition", head, re.I):
            score["runmyjobs"] += 2
    best = max(score, key=lambda t: score[t])
    return (best if score[best] > 0 else ""), score


def sh(cmd: list, st: Status, cwd: Path | None = None, env: dict | None = None, timeout: int = 1800) -> subprocess.CompletedProcess:
    st.log("$ " + " ".join(str(c) for c in cmd)[:300])
    r = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, encoding="utf-8")
    for line in (r.stdout + r.stderr).splitlines()[-60:]:
        st.log("  " + line)
    return r


def skill_commit() -> str:
    if os.environ.get("SKILL_COMMIT"):
        return os.environ["SKILL_COMMIT"]
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True, encoding="utf-8").stdout.strip()
    except OSError:
        return ""


# --- per tool: convert, then a normalized list of pipelines -------------------------------------------------------

def _airflow_scaffold(project: Path, pkg: str) -> None:
    """The layout `create-dagster project` writes (no network needed), so `dg check defs` and `uv sync` work."""
    (project / "src" / pkg / "defs").mkdir(parents=True, exist_ok=True)
    _airflow_pyproject(project, pkg, [])
    (project / "src" / pkg / "__init__.py").write_text("", encoding="utf-8")
    (project / "src" / pkg / "definitions.py").write_text(
        "from pathlib import Path\n\nfrom dagster import definitions, load_from_defs_folder\n\n\n"
        "@definitions\ndef defs():\n    return load_from_defs_folder(path_within_project=Path(__file__).parent)\n", encoding="utf-8")


def _airflow_pyproject(project: Path, pkg: str, extra: list[str]) -> None:
    deps = "".join(f'    "{d}",\n' for d in ["dagster", "dagster-community-components", "jinja2", "croniter", "pyyaml", *extra])
    (project / "pyproject.toml").write_text(f"""[project]
name = "{pkg.replace('_', '-')}"
version = "0.1.0"
description = "Dagster project converted from Airflow DAGs by the migrating-airflow-to-dagster skill"
requires-python = "{'>=3.12,<3.13' if extra else '>=3.10,<3.15'}"
dependencies = [
{deps}]

[dependency-groups]
dev = ["dagster-webserver", "dagster-dg-cli", "pytest"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/{pkg}"]

[tool.dg]
directory_type = "project"

[tool.dg.project]
root_module = "{pkg}"
registry_modules = ["{pkg}.components.*"]
""", encoding="utf-8")
    (project / ".python-version").write_text("3.12\n", encoding="utf-8")


def pin_installed(project: Path, report: dict) -> list[str]:
    """The converted requirements, pinned to the versions this run installed and checked, go into pyproject.toml, so a
    plain `uv sync` in the download gets the same set (an unpinned DAG requirement can resolve to a release too old for
    the Python it lands on). Requirements that could not be installed stay out and are listed in the report."""
    req = report.get("requirements") or {}
    skip = set(req.get("not_installed") or [])
    frozen = subprocess.run(["uv", "pip", "freeze", "--python", sys.executable], capture_output=True, text=True, encoding="utf-8").stdout
    norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()  # noqa: E731
    have = {norm(ln.split("==")[0]): ln.split("==")[1].strip() for ln in frozen.splitlines() if "==" in ln}
    out = []
    for w in req.get("wanted") or []:
        if w in skip:
            continue
        name = re.split(r"[<>=!~\[ ;]", w, maxsplit=1)[0]
        extras = re.match(r"[^\[]*(\[[^\]]*\])?", w).group(1) or ""
        v = have.get(norm(name))
        if v and norm(name) not in {"dagster", "dagster-community-components", "jinja2", "croniter", "pyyaml"}:
            out.append(f"{name}{extras}=={v}")
    _airflow_pyproject(project, report["pkg"], list(dict.fromkeys(out)))
    return out


def write_env(project: Path, env: dict) -> int:
    """The inert placeholders the check ran with go into `.env` (which `dg` reads), so `dg check defs` passes in the
    download as it did here. Every value is a placeholder (hosts under the reserved .invalid TLD): replace them with real
    connection details before running anything. An existing `.env` from the converter is left alone."""
    names = sorted(k for k, v in env.items() if os.environ.get(k) != v and k not in ("DAGSTER_HOME", "PATH", "PYTHONPATH"))
    head = "# Inert placeholders the migration check ran with. Replace each value before running anything.\n"
    dot = project / ".env"
    if not names or (dot.exists() and not dot.read_text(encoding="utf-8", errors="ignore").startswith(head)):
        return 0
    dot.write_text(head
                                  + "".join(f"{k}={env[k]}\n" for k in names), encoding="utf-8")
    return len(names)


def convert_airflow(inp: Path, project: Path, pkg: str, st: Status, extra: dict | None = None) -> list[dict]:
    extra = extra or {}
    skill = SKILLS / TOOLS["airflow"] / "scripts"
    _airflow_scaffold(project, pkg)
    work = project.parent
    folders = sorted({p.parent for p in files_under(inp) if p.suffix == ".py"} or {inp})
    roots = [inp]                                          # the upload root holds every DAG folder
    reader = list(extra.get("reader", []))
    if "--pythonpath" in reader:                           # relative to the upload: resolve, and keep it inside
        i = reader.index("--pythonpath") + 1
        root = (inp / reader[i]).resolve()
        if not root.is_dir() or (root != inp.resolve() and inp.resolve() not in root.parents):
            raise RuntimeError(f"extra import root {reader[i]!r} is not a folder in the upload")
        reader[i] = str(root)
    r = sh([sys.executable, skill / "static_ir.py", *roots, "--out", work / "ir.json", *reader], st)
    if r.returncode != 0 or not (work / "ir.json").exists():
        raise RuntimeError("the Airflow reader failed: " + (r.stderr or r.stdout)[-400:])
    defs = project / "src" / pkg / "defs"
    r = sh([sys.executable, skill / "convert_ir.py", work / "ir.json", "--out-dir", defs, "--report", work / "conversion_report.json",
            "--copy-local-modules", "--no-smoke-import", *extra.get("convert", [])], st, cwd=project)
    if not (work / "conversion_report.json").exists():
        raise RuntimeError("the Airflow converter failed: " + (r.stderr or r.stdout)[-400:])
    shutil.copy(work / "conversion_report.json", project / "conversion_report.json")
    rep = json.loads((work / "conversion_report.json").read_text(encoding="utf-8"))
    ir = json.loads((work / "ir.json").read_text(encoding="utf-8"))
    reqs = project / "src" / pkg / "converted_requirements.txt"
    if reqs.exists():
        shutil.copy(reqs, project / "converted_requirements.txt")
    rows = []
    for name, d in sorted((rep.get("dags") or {}).items()):
        cav = d.get("caveats") or []
        stubs = [c for c in cav if c.get("kind") == "stub"]
        reasons = [f"{c.get('task', '')}: {c.get('reason', '')}"[:400] for c in (stubs or cav)][:8]
        if d.get("status") != "converted":
            status = "failed"
            reasons = [str(d.get("reason") or d.get("status"))[:400]] + reasons
        elif stubs:
            status = "stubbed"
        else:
            status = "converted"
        rows.append({"pipeline": name, "status": status, "reasons": reasons, "assets": d.get("assets"),
                     "schedule": d.get("schedule"), "degraded": sum(1 for c in cav if c.get("kind") == "degraded")})
    seen = {r["pipeline"] for r in rows}
    for item in (rep.get("needs_execution") or ir.get("needs_execution") or []):
        did = str(item.get("dag_id") or item.get("file") or "?") if isinstance(item, dict) else str(item)
        if did in seen:
            continue
        seen.add(did)
        why = (item.get("reason") or item.get("why") or "needs execution to read") if isinstance(item, dict) else "needs execution to read"
        rows.append({"pipeline": did, "status": "failed", "reasons": [f"not read statically: {why}"[:400]]})
    for item in ir.get("unparsed") or []:
        f = item.get("file") if isinstance(item, dict) else str(item)
        rows.append({"pipeline": str(f), "status": "failed", "reasons": ["file did not parse: " + str(item.get("error", "") if isinstance(item, dict) else "")[:300]]})
    return rows


def _skill_cli(tool: str) -> tuple[list, dict]:
    paths = [str(SKILLS / TOOLS[t] / "src") for t in [tool, *SIBLINGS.get(tool, [])]]
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([*paths, os.environ.get("PYTHONPATH", "")]))
    return [sys.executable, "-c", f"from {MODULES[tool]}.cli import main; main()"], env


def _manifest_rows(project: Path) -> list[dict]:
    mf = project / "migration_manifest.json"
    if not mf.exists():
        return []
    m = json.loads(mf.read_text(encoding="utf-8"))
    by: dict[str, dict] = {}
    for u in m.get("units") or []:
        src = str(u.get("source") or u.get("id"))
        pipe = src.split("/")[0].split(" (")[0] if u.get("kind") not in ("pipeline", "chain") else src
        row = by.setdefault(pipe, {"pipeline": pipe, "status": "converted", "reasons": [], "units": 0})
        row["units"] += 1
        cls, cav = u.get("classification"), (u.get("caveat") or "")
        if cls == "NONE" or cav == "stub" or "stub" in cav:
            row["status"] = "stubbed" if row["status"] != "failed" else "failed"
            row["reasons"].append(f"{src}: {cav or 'no automatic translation'} {'; '.join(u.get('notes') or [])}"[:400])
        elif cls == "JUDG" and len(row["reasons"]) < 8:
            row["reasons"].append(f"{src}: needs review ({cav or 'judgment'}) {'; '.join((u.get('notes') or [])[:2])}"[:400])
    for r in by.values():
        r["reasons"] = r["reasons"][:8]
    return sorted(by.values(), key=lambda r: r["pipeline"])


def convert_other(tool: str, inp: Path, project: Path, pkg: str, st: Status, extra: dict | None = None) -> tuple[list[dict], dict]:
    """Run the skill's own `convert` with the arguments it takes, then read its manifest or coverage report into rows.
    Returns (rows, info): info holds what the summary should say beyond the counts (coverage, registry gaps, notes)."""
    base, env = _skill_cli(tool)
    more = list((extra or {}).get("convert", []))
    info: dict = {}
    if tool == "snaplogic":
        r = sh(base + ["convert", inp, "--out", project, "--pkg", pkg, *more], st, env=env)
    elif tool == "runmyjobs":
        cars = [p for p in files_under(inp) if p.suffix.lower() in (".car", ".zip")]
        model = project.parent / "model.yaml"
        r = sh(base + ["extract", cars[0] if len(cars) == 1 else inp, "--out", model], st, env=env)
        if r.returncode != 0:
            raise RuntimeError("the RunMyJobs extractor failed: " + (r.stderr or r.stdout)[-400:])
        if "--output" not in more:
            more = ["--output", "components", *more]
        r = sh(base + ["convert", model, "--out-dir", project, "--pkg", pkg, *more], st, env=env)
    elif tool == "alteryx":
        found = [p for p in files_under(inp) if p.suffix.lower() in WORKFLOW_SUFFIXES["alteryx"]]
        if not found:
            raise RuntimeError("No Alteryx workflows found: upload .yxmd, .yxmc, .yxwz or .yxzp files (or a zip of them).")
        # The upload's folders are searched for macros too, so a macro next to the workflow (or in a subfolder) resolves.
        r = sh(base + ["convert", inp, "--out", project, "--pkg", pkg, "--macro-dir", inp, *more], st, env=env)
    elif tool == "controlm":
        # convert takes files, not folders: every Automation API JSON and DEFTABLE XML in the upload.
        found = sorted(p for p in files_under(inp) if p.suffix.lower() in (".json", ".xml") and _looks_like_controlm(p))
        if not found:
            raise RuntimeError("No Control-M exports found: upload Automation API JSON or DEFTABLE XML files (or a zip of them).")
        r = sh(base + ["convert", *found, "-o", project, "--package", pkg, "--force", *more], st, env=env)
    elif tool == "ssis":
        found = [p for p in files_under(inp) if p.suffix.lower() in WORKFLOW_SUFFIXES["ssis"]]
        if not found:
            raise RuntimeError("No SSIS packages found: upload .dtsx or .ispac files, or an SSDT project folder (zipped).")
        # One .ispac or .dtproj is the project; otherwise the folder (the loader walks it for packages, .conmgr and .params).
        projs = [p for p in found if p.suffix.lower() in (".ispac", ".dtproj")]
        src = projs[0] if len(projs) == 1 and not any(p.suffix.lower() == ".dtsx" and projs[0].parent not in p.parents and p.parent != projs[0].parent
                                                     for p in found) else inp
        r = sh(base + ["convert", src, "--out-dir", project, "--pkg", pkg, *more], st, env=env)
    elif tool == "dbt_cloud":
        r, info = _convert_dbt_cloud(base, env, inp, project, pkg, st, extra or {})
    else:
        r = sh(base + ["convert", inp, "--out-dir", project, "--pkg", pkg, *more], st, env=env)
    if r.returncode != 0 or not (project / "pyproject.toml").exists():
        raise RuntimeError(f"the {LABELS[tool]} converter failed: " + (r.stderr or r.stdout)[-600:])
    if tool == "snaplogic" and (project / "coverage.json").exists():
        cov = json.loads((project / "coverage.json").read_text(encoding="utf-8"))
        rows = []
        pipes = cov.get("pipelines") if isinstance(cov, dict) else cov
        for p in (pipes.values() if isinstance(pipes, dict) else pipes) or []:
            stubs = [s for s in p.get("snaps", []) if s.get("status") in ("stub", "unsupported")]
            rows.append({"pipeline": p.get("name") or p.get("pipeline"), "status": "stubbed" if stubs else "converted",
                         "reasons": [f"{s.get('label') or s.get('class')}: {s.get('status')}"
                                     + (f" ({'; '.join(s['todos'])})" if s.get("todos") else "") for s in stubs][:8]})
        return rows, info
    mapper = {"alteryx": _alteryx_rows, "controlm": _controlm_rows, "ssis": _ssis_rows, "dbt_cloud": _dbt_cloud_rows}.get(tool)
    if mapper:
        rows, more_info = mapper(project)
        info.update(more_info)
        return rows, info
    return _manifest_rows(project), info


def _looks_like_controlm(p: Path) -> bool:
    """An Automation API JSON (objects with "Type": Folder / Job:... / ConnectionProfile:...) or a DEFTABLE / DEFCAL XML,
    so a repo's package.json or pom.xml is not handed to the converter."""
    try:
        head = p.read_text(encoding="utf-8-sig", errors="ignore")[:200_000]
    except OSError:
        return False
    if p.suffix.lower() == ".json":
        return bool(re.search(r'"Type"\s*:\s*"(Folder|SimpleFolder|Job:|ConnectionProfile:|Calendar|Resource)', head)) or '"Defaults"' in head
    return bool(re.search(r"<(DEFTABLE|DEFCAL|FOLDER|SMART_FOLDER|SUB_FOLDER|TABLE|SMART_TABLE)\b", head))


def _alteryx_rows(project: Path) -> tuple[list[dict], dict]:
    cov = json.loads((project / "coverage.json").read_text(encoding="utf-8"))
    rows = []
    for w in cov.get("per_workflow") or []:
        name = w.get("workflow") or Path(str(w.get("source", "?")).split("!")[-1]).stem
        if not w.get("slug"):
            rows.append({"pipeline": name, "status": "failed", "reasons": [str(x)[:400] for x in (w.get("warnings") or ["did not load"])][:8]})
            continue
        c = w.get("counts") or {}
        hard = [t for t in w.get("tools") or [] if t.get("status") in ("stub", "unsupported")]
        todo = [t for t in w.get("tools") or [] if t.get("status") in ("python-with-todo", "component-with-todo")]
        reasons = [f"{t.get('tool')} {t.get('label') or t.get('tool_id')}: {t.get('status')}"
                   + (f" ({'; '.join(t.get('todos') or [])})" if t.get("todos") else "") for t in hard + todo]
        reasons.append(f"{w.get('compute_tools', 0)} tools: {c.get('component', 0)} registry components, {c.get('python', 0)} Python, "
                       f"{c.get('stub', 0) + c.get('unsupported', 0)} stubs ({w.get('component_pct', 0)}% components)")
        rows.append({"pipeline": name, "status": "stubbed" if hard else "converted", "reasons": [x[:400] for x in reasons][:8]})
    return rows, {"coverage": f"{cov.get('compute_tools', 0)} Alteryx tools: {cov.get('component_pct', 0)}% as registry components, "
                              f"{cov.get('converted_pct', 0)}% converted"}


def _controlm_rows(project: Path) -> tuple[list[dict], dict]:
    m = json.loads((project / "migration_manifest.json").read_text(encoding="utf-8"))
    status = {"converted": "converted", "converted with caveats": "converted", "bridged": "bridged", "stub": "stubbed", "removed": "removed"}
    rows = []
    for u in m.get("units") or []:
        if u.get("kind") != "job":
            continue
        s = status.get(u.get("status"), "failed")
        notes = [str(n) for n in u.get("notes") or []]
        if u.get("status") == "converted with caveats":
            notes = ["converted with caveats (review)"] + notes
        rows.append({"pipeline": u.get("source"), "status": s, "component": u.get("component"),
                     "reasons": [n[:400] for n in notes][:8]})
    gaps = m.get("gaps") or []
    return rows, {"gaps": [f"{g.get('component')}: {g.get('feature')}" for g in gaps],
                  "notes": [str(w)[:300] for w in (m.get("warnings") or [])][:5]}


def _ssis_rows(project: Path) -> tuple[list[dict], dict]:
    m = json.loads((project / "migration_manifest.json").read_text(encoding="utf-8"))
    rows = []
    for u in m.get("units") or []:
        if u.get("kind") != "package":
            continue
        c = u.get("coverage") or {}
        stubs = [str(s.get("task") if isinstance(s, dict) else s) + (f": {s.get('reason')}" if isinstance(s, dict) and s.get("reason") else "")
                 for s in u.get("stubs") or []]
        reasons = stubs + [f"{c.get('tasks', 0)} tasks: {c.get('component', 0)} registry components, {c.get('python', 0)} Python, "
                           f"{c.get('stub', 0)} stubs" + (f", {c['disabled']} disabled" if c.get("disabled") else "")]
        rows.append({"pipeline": u.get("source"), "status": "stubbed" if (u.get("caveat") == "stub" or c.get("stub")) else "converted",
                     "reasons": [x[:400] for x in reasons][:8]})
    cov = m.get("coverage") or {}
    info = {"coverage": f"{cov.get('tasks', 0)} SSIS tasks: {cov.get('component', 0)} registry components, {cov.get('python', 0)} Python, "
                        f"{cov.get('stub', 0)} stubs"} if cov else {}
    if m.get("secrets_dropped"):
        info["notes"] = [f"{m['secrets_dropped']} secret value(s) in the packages were dropped (names kept)"]
    return rows, info


def _dbt_cloud_rows(project: Path) -> tuple[list[dict], dict]:
    r = json.loads((project / "migration_report.json").read_text(encoding="utf-8"))
    status = {"convert": "converted", "defer": "deferred", "skip": "skipped"}
    rows = []
    for j in r.get("jobs") or []:
        s = status.get(j.get("status"), "failed")
        diffs = [d for d in j.get("differences") or [] if isinstance(d, dict) and d.get("severity") != "equivalent"]
        reasons = [str(j["reason"])] if j.get("reason") else []
        if s == "converted":
            reasons += [f"{d.get('code')}: {d.get('text')}" for d in diffs]
        rows.append({"pipeline": f"{j.get('name')} (job {j.get('id')})", "status": s, "kind": j.get("kind"),
                     "reasons": [x[:400] for x in reasons][:8]})
    notes = []
    for p in r.get("projects") or []:
        for n in p.get("notes") or []:
            notes.append(f"project {p.get('name')}: {n}"[:300])
        if not p.get("dbt_dir") and p.get("manifest"):
            notes.append(f"project {p.get('name')}: converted from a manifest; copy the dbt project ({p.get('repository') or 'its repository'}) "
                         f"into dbt_projects/{p.get('slug')}/ as is")
    return rows, {"notes": notes[:6]}


def _find_dbt_export(inp: Path) -> Path | None:
    for d in sorted({p.parent for p in files_under(inp) if p.name == "jobs.json"}, key=lambda d: len(d.parts)):
        if (d / "projects.json").exists() and (d / "environments.json").exists():
            return d
    return None


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")


def _convert_dbt_cloud(base: list, env: dict, inp: Path, project: Path, pkg: str, st: Status, extra: dict) -> tuple:
    """dbt Cloud reads the account's configuration (Admin API JSON), not dbt code: the dbt project needs no conversion
    and is copied in as is. The export comes from the upload (a folder with projects.json, environments.json, jobs.json)
    or, when the page's dbt Cloud fields are filled in, from the Admin API with the token the person gave. The dbt
    project(s) come from the upload or the repo URL, matched to the export's projects."""
    work = project.parent
    export = _find_dbt_export(inp)
    fetch = list(extra.get("fetch", []))
    token = _SECRETS.get("SKILL_SECRET_DBT_CLOUD_TOKEN", "")
    if export is None:
        if "--account-id" not in fetch or not token:
            raise RuntimeError("No dbt Cloud export found. Upload the Admin API export (projects.json, environments.json, jobs.json, ...; "
                               "see the skill's docs/migration-intake.md), or fill in the dbt Cloud account ID, access URL and API token "
                               "and give the dbt project as a zip or repo URL.")
        export = work / "export"
        r = sh(base + ["fetch", "--out", export, *fetch], st, env={**env, "DBT_CLOUD_API_TOKEN": token})
        if r.returncode != 0 or not (export / "jobs.json").exists():
            errs = [ln for ln in (r.stdout + r.stderr).splitlines() if ln.startswith("Error:")]
            hint = " (check the token: a read-only service token with Account Viewer and Job Viewer)" if any(
                "401" in e or "403" in e for e in errs) else ""
            raise RuntimeError("dbt Cloud fetch failed: " + (errs[-1][7:] if errs else (r.stderr or r.stdout)[-600:]) + hint)
    elif fetch:
        st.log("an export was uploaded, so the dbt Cloud account fields are not used")
    projects = json.loads((export / "projects.json").read_text(encoding="utf-8-sig"))
    projects = projects.get("data", projects) if isinstance(projects, dict) else projects
    projects = [p for p in projects or [] if isinstance(p, dict) and p.get("state", 1) == 1]
    skip = {"dbt_packages", "target", "dbt_modules", "logs"}
    dbt_dirs = sorted({p.parent for p in files_under(inp) if p.name == "dbt_project.yml" and not skip & set(p.relative_to(inp).parts)
                       and export not in p.parents}, key=lambda d: len(d.parts))
    given: dict[str, Path] = {}
    m = extra.get("map", [])
    for pid, rel in (x.split("=", 1) for x in m[1::2]):     # PROJECT_ID=FOLDER, a folder inside the upload
        d = (inp / rel).resolve()
        if not (d / "dbt_project.yml").is_file():             # an uploaded zip unpacks into its own folder: match by suffix
            d = next((x.resolve() for x in dbt_dirs if x.as_posix().rstrip("/").endswith("/" + rel.strip("/"))), d)
        if inp.resolve() not in d.parents or not (d / "dbt_project.yml").is_file():
            raise RuntimeError(f"dbt project folder {rel!r} (project {pid}) is not a folder with dbt_project.yml in the upload")
        given[pid] = d
    pairs, notes = [], []
    for p in projects:
        sub = str(p.get("dbt_project_subdirectory") or "").strip("/")
        repo = _slug(str((p.get("repository") or {}).get("remote_url") or "").rstrip("/").split("/")[-1].removesuffix(".git"))
        names = {_slug(p.get("name", "")), str(p.get("id"))} | ({repo} if repo else set())
        # A GitHub download unpacks as <owner>-<repo>-<sha>/: the repo name is inside a folder name on the way down.
        cands = [given[str(p["id"])]] if str(p["id"]) in given else [
            d for d in dbt_dirs if (sub and d.as_posix().endswith("/" + sub)) or _slug(d.name) in names
            or (repo and not sub and any(repo in _slug(x) for x in d.relative_to(inp).parts))]
        if not cands and len(projects) == 1 and len(dbt_dirs) == 1:
            cands = dbt_dirs
        if len(cands) >= 1:
            pairs += ["--dbt-project", f"{p['id']}={cands[0]}"]
            st.log(f"dbt project for {p.get('name')} ({p['id']}): {cands[0].relative_to(inp)}")
        elif not (export / "manifests" / f"{p['id']}.json").exists():
            notes.append(f"no dbt project in the upload matched dbt Cloud project {p.get('name')} ({p['id']})"
                         + (f"; dbt projects found: {', '.join(str(d.relative_to(inp)) for d in dbt_dirs)} (name one with the dbt project "
                            "folders field, PROJECT_ID=FOLDER)" if dbt_dirs else ""))
    r = sh(base + ["convert", export, "--out-dir", project, "--package", pkg, "--force", *pairs, *extra.get("convert", [])], st, env=env)
    return r, {"notes": notes}


# --- phases --------------------------------------------------------------------------------------------------------

def prepare(a) -> int:
    work, inp = Path(a.work).resolve(), Path(a.input).resolve()
    work.mkdir(parents=True, exist_ok=True)
    st = Status(work)
    st.set("converting", "Reading the upload", skill_commit=skill_commit(), progress=2)
    _SECRETS.update({k: os.environ.pop(k) for k in list(os.environ) if k.startswith("SKILL_SECRET_")})
    try:
        unpack(inp, a.tool)
        n = sum(1 for _ in files_under(inp))
        tool = a.tool
        if tool in ("", "auto"):
            tool, scores = detect(inp)
            st.log(f"detected: {tool or 'nothing recognised'} {scores}")
            if not tool:
                raise RuntimeError("Nothing recognised (" + ", ".join(LABELS.values()) + "). Pick the tool by hand, or check the zip.")
        pkg = re.sub(r"[^a-z0-9_]", "_", (a.pkg or "migrated_pipelines").lower()).strip("_") or "migrated_pipelines"
        if pkg[0].isdigit():
            pkg = "p_" + pkg
        options = collect_options(tool, getattr(a, "option", None))
        extra = option_args(tool, options)                 # a value that is not allowed stops here, before any command
        if options:
            st.log("options: " + ", ".join(f"{k}={v}" for k, v in sorted(options.items())))
        project = work / "project"
        if project.exists():
            shutil.rmtree(project)
        st.set("converting", f"Converting {n} file(s) with the {TOOLS[tool]} skill", tool=tool, tool_label=LABELS[tool], pkg=pkg, progress=10)
        t0 = time.time()
        rows, info = (convert_airflow(inp, project, pkg, st, extra), {}) if tool == "airflow" else convert_other(tool, inp, project, pkg, st, extra)
        counts = count_rows(rows)
        report = {"title": f"{LABELS[tool]} to Dagster", "tool": tool, "pkg": pkg, "skill": TOOLS[tool], "skill_commit": skill_commit(),
                  "options": options, "files": n, "seconds_convert": round(time.time() - t0, 1), "counts": counts,
                  "columns": ["pipeline", "status", *[c for c in ("component", "kind") if any(r.get(c) for r in rows)], "reasons"],
                  "rows": rows, "info": info,
                  "status_tones": {k: v for k, v in STATUS_TONES.items() if k in counts}}
        (work / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
        st.set("installing", f"Converted: {counts_phrase(counts)}. Installing the project's requirements", progress=35)
        # Requirements install against a frozen copy of the base environment: a DAG's old pin must never downgrade a
        # package Dagster needs (a six==1.7.3 pin broke dagster's import). A requirement that cannot fit is reported.
        wanted: list[str] = []
        for rq in (project / "converted_requirements.txt", project / "requirements.txt"):
            if rq.exists():
                wanted += [ln.split("#")[0].strip() for ln in rq.read_text(encoding="utf-8").splitlines() if ln.split("#")[0].strip()]
        if tool != "airflow":
            wanted += _pyproject_deps(project / "pyproject.toml")
        wanted = list(dict.fromkeys(w for w in wanted if not w.startswith("-")))
        not_installed = install_constrained(wanted, work, st)
        report["requirements"] = {"wanted": wanted, "not_installed": not_installed}
        (work / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
        st.set("converted", "Converted; ready to check", progress=70)
        return 0
    except Exception as e:  # noqa: BLE001  the page shows the message
        st.set("failed", str(e)[:1500])
        return 1


def count_rows(rows: list[dict]) -> dict[str, int]:
    """converted / stubbed / failed always (the page and the agent prompt read them), then any other status a row has."""
    counts = {k: sum(1 for r in rows if r["status"] == k) for k in ("converted", "stubbed", "failed")}
    for r in rows:
        if r["status"] not in counts:
            counts[r["status"]] = sum(1 for x in rows if x["status"] == r["status"])
    return counts


def counts_phrase(counts: dict[str, int]) -> str:
    return ", ".join(f"{n} {STATUS_WORDS.get(k, k)}" for k, n in counts.items() if n or k in ("converted", "stubbed", "failed"))


def install_constrained(wanted: list[str], work: Path, st: Status) -> list[str]:
    if not wanted:
        return []
    frozen = subprocess.run(["uv", "pip", "freeze", "--python", sys.executable], capture_output=True, text=True, encoding="utf-8").stdout
    cons = work / "base-constraints.txt"
    # Pin only the dagster family to what is installed: Dagster's own requirements then keep a DAG's old pin from
    # downgrading anything Dagster needs (six==1.7.3 once broke `import dagster`), and the rest resolves freely.
    lines = [ln for ln in frozen.splitlines() if "==" in ln and ln.lower().startswith(("dagster==", "dagster-pipes==", "dagster-shared==",
             "dagster-dg-cli==", "dagster-dg-core==", "dagster-cloud-cli==", "dagster-graphql==", "dagster-webserver=="))]
    cons.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # The pins go in as requirements too: a constraint only binds a package that is being resolved, and dagster must be
    # in every resolve so its own requirements (six>=1.17, ...) hold.
    base = ["uv", "pip", "install", "--python", sys.executable, "-c", cons, *lines]
    if sh(base + wanted, st, timeout=900).returncode == 0:
        return []
    missing = []
    for w in wanted:                                     # one at a time, then unpinned, then give up on it
        name = re.split(r"[<>=!~\[ ;]", w, maxsplit=1)[0]
        if sh(base + [w], st, timeout=300).returncode != 0 and (name == w or sh(base + [name], st, timeout=300).returncode != 0):
            missing.append(w)
    return missing


def _pyproject_deps(path: Path) -> list[str]:
    if not path.exists():
        return []
    try:
        import tomllib
        d = tomllib.loads(path.read_text(encoding="utf-8"))
        return [x for x in d.get("project", {}).get("dependencies", []) if not x.startswith(("dagster-dg", "dagster-webserver"))]
    except Exception:  # noqa: BLE001
        return []


def _scan_env_names(project: Path) -> set[str]:
    names: set[str] = set()
    defaulted: set[str] = set()
    for p in files_under(project):
        if p.suffix in (".py", ".yaml", ".yml", ".example") or p.name.startswith(".env"):
            txt = p.read_text(encoding="utf-8", errors="ignore")
            names |= set(re.findall(r"env\.([A-Z][A-Z0-9_]+)", txt)) | set(re.findall(r"EnvVar\(\s*['\"]([A-Z][A-Z0-9_]+)", txt))
            names |= set(re.findall(r"environ(?:\.get)?\(\s*['\"]([A-Z][A-Z0-9_]+)", txt)) | set(re.findall(r"^([A-Z][A-Z0-9_]+)=", txt, re.M))
            names |= set(re.findall(r"_env_var:\s*['\"]?([A-Z][A-Z0-9_]+)", txt))
            names |= set(re.findall(r"env_var\(\s*['\"]{1,2}([A-Z][A-Z0-9_]+)['\"]{1,2}\s*\)", txt))   # dbt, no default
            defaulted |= set(re.findall(r"env_var\(\s*['\"]{1,2}([A-Z][A-Z0-9_]+)['\"]{1,2}\s*,", txt))  # dbt, with a default
    return names - defaulted          # a placeholder would replace a working default (DBT_TARGET picks the profile output)


def placeholder_env(project: Path, work: Path, tool: str, st: Status) -> dict:
    """The check imports the converted code, so it runs the way the Airflow skill's `safe_validate.py --level static`
    does: credential variables removed, and every variable the project reads set to an inert placeholder (hosts under
    the reserved .invalid TLD), so nothing it reads can reach a real system."""
    sys.path.insert(0, str(SKILLS / TOOLS["airflow"] / "scripts"))
    try:
        import safe_validate as sv
        rep = work / "conversion_report.json"
        env, removed, names = sv.validation_env(project, rep if rep.exists() else None)
    except Exception as e:  # noqa: BLE001  fall back to a scan of the env names the project mentions
        st.log(f"safe_validate not usable ({e}); scanning for env names instead")
        env, names = dict(os.environ), set()
    # Names safe_validate does not look for: dbt's env_var('NAME') in profiles.yml and dbt_project.yml (dbt parse fails on
    # an unset one), and the NAME= lines of a converter's .env.example. Set only when unset, to the same inert kind of value.
    extra = sorted(_scan_env_names(project) - set(env))
    env.update({n: "placeholder" for n in extra})
    names = sorted(set(names) | set(extra))
    # An all-digits placeholder for an ID (AZURE_TENANT_ID=0) reaches YAML as an int and fails a string field; an
    # all-zero GUID is still inert and stays a string.
    for k, v in list(env.items()):
        if k.endswith("_ID") and str(v).isdigit() and os.environ.get(k) != v:
            env[k] = "00000000-0000-0000-0000-000000000000"
    st.log(f"check environment: {len(names)} variable(s) set to inert placeholders")
    return env


def check(a) -> int:
    work = Path(a.work).resolve()
    st = Status(work)
    project = work / "project"
    report = json.loads((work / "report.json").read_text(encoding="utf-8"))
    st.set("checking", "Running dg check defs on the converted project", progress=75)
    for k in [k for k in os.environ if k.startswith("SKILL_SECRET_")]:   # the check imports converted code: no secrets
        os.environ.pop(k)
    env = placeholder_env(project, work, report.get("tool", ""), st)
    if report.get("tool") == "airflow":
        pins = pin_installed(project, report)
        st.log(f"pyproject.toml: {len(pins)} converted requirement(s) pinned to the checked versions")
    report["env_placeholders"] = write_env(project, env)
    env["DAGSTER_HOME"] = str(work / "dagster_home")
    # The project is not installed into this environment: its own package (some register components from it, e.g. the dbt
    # Cloud skill's DbtCloudProjectComponent) must still import, as it would after `uv sync` in the download.
    env["PYTHONPATH"] = os.pathsep.join(x for x in (str(project / "src"), env.get("PYTHONPATH", "")) if x)
    (work / "dagster_home").mkdir(exist_ok=True)
    dg = shutil.which("dg") or str(Path(sys.executable).parent / "dg")
    t0 = time.time()
    r = sh([dg, "check", "defs", "--use-active-venv"], st, cwd=project, env=env, timeout=1200)
    if r.returncode != 0 and "no such option" in (r.stderr + r.stdout).lower():
        r = sh([dg, "check", "defs"], st, cwd=project, env=env, timeout=1200)
    out = (r.stdout + r.stderr).strip()
    report["dg_check"] = {"passed": r.returncode == 0, "seconds": round(time.time() - t0, 1), "output": out[-4000:]}
    # The tool page draws `checks` and `summary` for any job's report.
    report["checks"] = [{"name": "dg check defs", "passed": r.returncode == 0,
                         "detail": "" if r.returncode == 0 else out[-300:]}]
    report["counts"] = count_rows(report["rows"])               # the agent may have changed rows
    report["migration_md"] = (project / "MIGRATION.md").exists()  # the skill's own report (not every skill writes one)
    report["summary"] = summary(report)
    (work / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    (project / "site_report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    (project / "REPORT.md").write_text(report_md(report), encoding="utf-8")
    zpath = work / "result.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in files_under(project):
            if p.suffix == ".pyc":
                continue
            zf.write(p, Path(report.get("pkg") or "dagster_project") / p.relative_to(project))
    st.set("done", progress=100, message="dg check defs passed" if r.returncode == 0 else "dg check defs failed: see the report",
           dg_check_passed=r.returncode == 0)
    return 0


def summary(rep: dict) -> str:
    unit = {"dbt_cloud": "job(s)", "controlm": "job(s)", "alteryx": "workflow(s)", "ssis": "package(s)"}.get(rep.get("tool"), "pipeline(s)")
    out = (f"{rep['files']} file(s) read with the {rep['skill']} skill. {sum(rep['counts'].values())} {unit}: {counts_phrase(rep['counts'])}.")
    info = rep.get("info") or {}
    if info.get("coverage"):
        out += f" {info['coverage']}."
    if info.get("gaps"):
        out += f" {len(info['gaps'])} registry gap(s) recorded for the component wishlist: {'; '.join(info['gaps'][:3])}."
    out += " The download is a Dagster project; REPORT.md lists what to do next"
    out += ", and the skill's MIGRATION.md explains every difference." if rep.get("migration_md") else "."
    if info.get("notes"):
        out += "\n\n" + " ".join(n.rstrip(".") + "." for n in info["notes"])
    return out


def report_md(rep: dict) -> str:
    c = rep["counts"]
    lines = [f"# {rep['title']}: migration report", "",
             f"Converted by the `{rep['skill']}` skill at commit `{rep.get('skill_commit', '')[:12]}` "
             f"(https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/{rep.get('skill_commit') or 'main'}/skills/{rep['skill']}).", ""]
    lines += [f"- {STATUS_WORDS.get(k, k)[:1].upper() + STATUS_WORDS.get(k, k)[1:]}: **{n}**" for k, n in c.items()] + [""]
    info = rep.get("info") or {}
    lines += [x for x in (info.get("coverage"), *(f"Registry gap: {g}" for g in info.get("gaps") or []), *(info.get("notes") or [])) if x]
    if rep.get("migration_md"):
        lines += ["", "The skill's own report, `MIGRATION.md`, lists every unit and every difference from the source.", ""]
    if rep.get("options"):
        lines += ["Options: " + ", ".join(f"`{k}={v}`" for k, v in sorted(rep["options"].items())), ""]
    if "dg_check" in rep:
        lines += [f"`dg check defs`: **{'passed' if rep['dg_check']['passed'] else 'failed'}**", ""]
        if not rep["dg_check"]["passed"]:
            lines += ["```", rep["dg_check"]["output"][-3000:], "```", ""]
    lines += ["## Next steps", "", "```", "uv sync", "uv run dg check defs", "uv run dg dev", "```", "",
              "`.env` holds inert placeholders (hosts under `.invalid`) so the check passes: replace each value with real "
              "connection details (no values were read from your code). Stubbed steps raise a marked "
              "error when they run: replace them by hand, or use the skill's rewrite route. Nothing here has run against your "
              "systems: compare outputs side by side before cutting over.", "", "## Pipelines", "",
              "| Pipeline | Status | Reasons |", "|---|---|---|"]
    for r in rep["rows"]:
        why = "<br>".join(x.replace("|", "\\|").replace("\n", " ") for x in r.get("reasons") or [])
        lines.append(f"| {r['pipeline']} | {r['status']} | {why} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--input", required=True)
    p.add_argument("--work", required=True)
    p.add_argument("--tool", default=os.environ.get("SKILL_FIELD_TOOL") or "auto")
    p.add_argument("--pkg", default=os.environ.get("SKILL_FIELD_PROJECT_NAME") or "")
    p.add_argument("--option", action="append", default=[], metavar="NAME=VALUE",
                   help="a converter option (see OPTIONS); overrides SKILL_FIELD_<NAME>")
    c = sub.add_parser("check")
    c.add_argument("--work", required=True)
    a = ap.parse_args()
    return prepare(a) if a.cmd == "prepare" else check(a)


if __name__ == "__main__":
    sys.exit(main())
