#!/usr/bin/env python3
"""Run a migration skill's converter on uploaded pipeline definitions and package a Dagster project.

Written for the static_site `site_type: upload` page (a Vercel Sandbox runs it), and usable on its own:

    python runner.py prepare --input DIR --work DIR [--tool auto|airflow|adf|streamsets|snaplogic|runmyjobs] [--pkg NAME]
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
from __future__ import annotations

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
}
LABELS = {"airflow": "Apache Airflow", "adf": "Azure Data Factory", "streamsets": "StreamSets", "snaplogic": "SnapLogic",
          "runmyjobs": "Redwood RunMyJobs"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "site-packages"}
MAX_LOG = 400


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
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {"log": []}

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
        tmp.write_text(json.dumps(self.data, indent=1))
        tmp.replace(self.path)


def files_under(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            yield Path(dirpath) / f


def unpack(input_dir: Path) -> None:
    """Unzip any .zip at the top of the input (a browser upload), refusing paths that escape the folder."""
    for z in list(input_dir.glob("*.zip")):
        if z.suffix.lower() == ".zip" and zipfile.is_zipfile(z):
            if _looks_like_car(z):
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
        if suf not in (".py", ".json", ".yaml", ".yml", ".xml"):
            continue
        try:
            head = p.read_text(errors="ignore")[:200_000]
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
        elif suf == ".xml" and re.search(r"redwood|JobDefinition|JobChain|ProcessDefinition", head, re.I):
            score["runmyjobs"] += 2
    best = max(score, key=lambda t: score[t])
    return (best if score[best] > 0 else ""), score


def sh(cmd: list, st: Status, cwd: Path | None = None, env: dict | None = None, timeout: int = 1800) -> subprocess.CompletedProcess:
    st.log("$ " + " ".join(str(c) for c in cmd)[:300])
    r = subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    for line in (r.stdout + r.stderr).splitlines()[-60:]:
        st.log("  " + line)
    return r


def skill_commit() -> str:
    if os.environ.get("SKILL_COMMIT"):
        return os.environ["SKILL_COMMIT"]
    try:
        return subprocess.run(["git", "-C", str(REPO), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    except OSError:
        return ""


# --- per tool: convert, then a normalized list of pipelines -------------------------------------------------------

def _airflow_scaffold(project: Path, pkg: str) -> None:
    """The layout `create-dagster project` writes (no network needed), so `dg check defs` and `uv sync` work."""
    (project / "src" / pkg / "defs").mkdir(parents=True, exist_ok=True)
    _airflow_pyproject(project, pkg, [])
    (project / "src" / pkg / "__init__.py").write_text("")
    (project / "src" / pkg / "definitions.py").write_text(
        "from pathlib import Path\n\nfrom dagster import definitions, load_from_defs_folder\n\n\n"
        "@definitions\ndef defs():\n    return load_from_defs_folder(path_within_project=Path(__file__).parent)\n")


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
""")
    (project / ".python-version").write_text("3.12\n")


def pin_installed(project: Path, report: dict) -> list[str]:
    """The converted requirements, pinned to the versions this run installed and checked, go into pyproject.toml, so a
    plain `uv sync` in the download gets the same set (an unpinned DAG requirement can resolve to a release too old for
    the Python it lands on). Requirements that could not be installed stay out and are listed in the report."""
    req = report.get("requirements") or {}
    skip = set(req.get("not_installed") or [])
    frozen = subprocess.run(["uv", "pip", "freeze", "--python", sys.executable], capture_output=True, text=True).stdout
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
    if not names or (dot.exists() and not dot.read_text(errors="ignore").startswith(head)):
        return 0
    dot.write_text(head
                                  + "".join(f"{k}={env[k]}\n" for k in names))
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
    rep = json.loads((work / "conversion_report.json").read_text())
    ir = json.loads((work / "ir.json").read_text())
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
    src = SKILLS / TOOLS[tool] / "src"
    mod = {"adf": "adf_to_dagster", "streamsets": "streamsets_to_dagster", "snaplogic": "snaplogic_to_dagster",
           "runmyjobs": "runmyjobs_to_dagster"}[tool]
    env = dict(os.environ, PYTHONPATH=str(src) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    return [sys.executable, "-c", f"from {mod}.cli import main; main()"], env


def _manifest_rows(project: Path) -> list[dict]:
    mf = project / "migration_manifest.json"
    if not mf.exists():
        return []
    m = json.loads(mf.read_text())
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


def convert_other(tool: str, inp: Path, project: Path, pkg: str, st: Status, extra: dict | None = None) -> list[dict]:
    base, env = _skill_cli(tool)
    more = list((extra or {}).get("convert", []))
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
    else:
        r = sh(base + ["convert", inp, "--out-dir", project, "--pkg", pkg, *more], st, env=env)
    if r.returncode != 0 or not (project / "pyproject.toml").exists():
        raise RuntimeError(f"the {LABELS[tool]} converter failed: " + (r.stderr or r.stdout)[-600:])
    rows = _manifest_rows(project)
    if tool == "snaplogic" and (project / "coverage.json").exists():
        cov = json.loads((project / "coverage.json").read_text())
        rows = []
        pipes = cov.get("pipelines") if isinstance(cov, dict) else cov
        for p in (pipes.values() if isinstance(pipes, dict) else pipes) or []:
            stubs = [s for s in p.get("snaps", []) if s.get("status") in ("stub", "unsupported")]
            rows.append({"pipeline": p.get("name") or p.get("pipeline"), "status": "stubbed" if stubs else "converted",
                         "reasons": [f"{s.get('label') or s.get('class')}: {s.get('status')}"
                                     + (f" ({'; '.join(s['todos'])})" if s.get("todos") else "") for s in stubs][:8]})
    return rows


# --- phases --------------------------------------------------------------------------------------------------------

def prepare(a) -> int:
    work, inp = Path(a.work).resolve(), Path(a.input).resolve()
    work.mkdir(parents=True, exist_ok=True)
    st = Status(work)
    st.set("converting", "Reading the upload", skill_commit=skill_commit(), progress=2)
    try:
        unpack(inp)
        n = sum(1 for _ in files_under(inp))
        tool = a.tool
        if tool in ("", "auto"):
            tool, scores = detect(inp)
            st.log(f"detected: {tool or 'nothing recognised'} {scores}")
            if not tool:
                raise RuntimeError("No Airflow DAGs, ADF pipelines, StreamSets or SnapLogic pipelines, or RunMyJobs exports found. Pick the tool by hand, or check the zip.")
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
        rows = convert_airflow(inp, project, pkg, st, extra) if tool == "airflow" else convert_other(tool, inp, project, pkg, st, extra)
        counts = {k: sum(1 for r in rows if r["status"] == k) for k in ("converted", "stubbed", "failed")}
        report = {"title": f"{LABELS[tool]} to Dagster", "tool": tool, "pkg": pkg, "skill": TOOLS[tool], "skill_commit": skill_commit(),
                  "options": options, "files": n, "seconds_convert": round(time.time() - t0, 1), "counts": counts,
                  "columns": ["pipeline", "status", "reasons"], "rows": rows}
        (work / "report.json").write_text(json.dumps(report, indent=1))
        st.set("installing", f"Converted: {counts['converted']} clean, {counts['stubbed']} with stubs, {counts['failed']} not converted. Installing the project's requirements", progress=35)
        # Requirements install against a frozen copy of the base environment: a DAG's old pin must never downgrade a
        # package Dagster needs (a six==1.7.3 pin broke dagster's import). A requirement that cannot fit is reported.
        wanted: list[str] = []
        for rq in (project / "converted_requirements.txt", project / "requirements.txt"):
            if rq.exists():
                wanted += [ln.split("#")[0].strip() for ln in rq.read_text().splitlines() if ln.split("#")[0].strip()]
        if tool != "airflow":
            wanted += _pyproject_deps(project / "pyproject.toml")
        wanted = list(dict.fromkeys(w for w in wanted if not w.startswith("-")))
        not_installed = install_constrained(wanted, work, st)
        report["requirements"] = {"wanted": wanted, "not_installed": not_installed}
        (work / "report.json").write_text(json.dumps(report, indent=1))
        st.set("converted", "Converted; ready to check", progress=70)
        return 0
    except Exception as e:  # noqa: BLE001  the page shows the message
        st.set("failed", str(e)[:1500])
        return 1


def install_constrained(wanted: list[str], work: Path, st: Status) -> list[str]:
    if not wanted:
        return []
    frozen = subprocess.run(["uv", "pip", "freeze", "--python", sys.executable], capture_output=True, text=True).stdout
    cons = work / "base-constraints.txt"
    # Pin only the dagster family to what is installed: Dagster's own requirements then keep a DAG's old pin from
    # downgrading anything Dagster needs (six==1.7.3 once broke `import dagster`), and the rest resolves freely.
    lines = [ln for ln in frozen.splitlines() if "==" in ln and ln.lower().startswith(("dagster==", "dagster-pipes==", "dagster-shared==",
             "dagster-dg-cli==", "dagster-dg-core==", "dagster-cloud-cli==", "dagster-graphql==", "dagster-webserver=="))]
    cons.write_text("\n".join(lines) + "\n")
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
        d = tomllib.loads(path.read_text())
        return [x for x in d.get("project", {}).get("dependencies", []) if not x.startswith(("dagster-dg", "dagster-webserver"))]
    except Exception:  # noqa: BLE001
        return []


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
        from importlib import import_module
        env, names = dict(os.environ), set()
        for p in files_under(project):
            if p.suffix in (".py", ".yaml", ".yml", ".example") or p.name.startswith(".env"):
                txt = p.read_text(errors="ignore")
                names |= set(re.findall(r"env\.([A-Z][A-Z0-9_]+)", txt)) | set(re.findall(r"EnvVar\(\s*['\"]([A-Z][A-Z0-9_]+)", txt))
                names |= set(re.findall(r"environ(?:\.get)?\(\s*['\"]([A-Z][A-Z0-9_]+)", txt)) | set(re.findall(r"^([A-Z][A-Z0-9_]+)=", txt, re.M))
                names |= set(re.findall(r"_env_var:\s*['\"]?([A-Z][A-Z0-9_]+)", txt))
        env.update({n: "placeholder" for n in names})
        names = sorted(names)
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
    report = json.loads((work / "report.json").read_text())
    st.set("checking", "Running dg check defs on the converted project", progress=75)
    env = placeholder_env(project, work, report.get("tool", ""), st)
    if report.get("tool") == "airflow":
        pins = pin_installed(project, report)
        st.log(f"pyproject.toml: {len(pins)} converted requirement(s) pinned to the checked versions")
    report["env_placeholders"] = write_env(project, env)
    env["DAGSTER_HOME"] = str(work / "dagster_home")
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
    c = report["counts"]
    report["summary"] = (f"{report['files']} file(s) read with the {report['skill']} skill: {c['converted']} pipeline(s) converted cleanly, "
                         f"{c['stubbed']} with stubs to finish by hand, {c['failed']} not converted. The download is a Dagster project; "
                         "REPORT.md inside it lists what to do next.")
    (work / "report.json").write_text(json.dumps(report, indent=1))
    (project / "MIGRATION_REPORT.json").write_text(json.dumps(report, indent=1))
    (project / "REPORT.md").write_text(report_md(report))
    zpath = work / "result.zip"
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in files_under(project):
            if p.suffix == ".pyc":
                continue
            zf.write(p, Path(report.get("pkg") or "dagster_project") / p.relative_to(project))
    st.set("done", progress=100, message="dg check defs passed" if r.returncode == 0 else "dg check defs failed: see the report",
           dg_check_passed=r.returncode == 0)
    return 0


def report_md(rep: dict) -> str:
    c = rep["counts"]
    lines = [f"# {rep['title']}: migration report", "",
             f"Converted by the `{rep['skill']}` skill at commit `{rep.get('skill_commit', '')[:12]}` "
             f"(https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/{rep.get('skill_commit') or 'main'}/skills/{rep['skill']}).", "",
             f"- Pipelines converted cleanly: **{c['converted']}**", f"- Converted with stubs (marked steps that raise until written by hand): **{c['stubbed']}**",
             f"- Not converted: **{c['failed']}**", ""]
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
