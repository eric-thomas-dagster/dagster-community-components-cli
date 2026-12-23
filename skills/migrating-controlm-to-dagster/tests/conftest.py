import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from controlm_to_dagster.cli import main

FIX = Path(__file__).parent / "fixtures"
JSON = FIX / "json" / "eod_finance.json"
XML = FIX / "xml" / "deftable_ops.xml"
CAL = FIX / "xml" / "calendars.xml"
RUNNABLE = FIX / "runnable" / "local_flow.json"


def convert_to(out: Path, *inputs, extra=()):
    res = CliRunner().invoke(main, ["convert", *map(str, inputs), "-o", str(out), "--force", *extra])
    assert res.exit_code == 0, res.output + repr(res.exception)
    return out


def _env(project, env=None):
    e = dict(os.environ)
    e["PYTHONPATH"] = str(Path(project) / "src")
    e["DAGSTER_HOME"] = str(Path(project) / ".dagster_home")
    Path(e["DAGSTER_HOME"]).mkdir(exist_ok=True)
    e.update(env or {})
    return e


def dg_check(project, env=None):
    dg = Path(sys.executable).with_name("dg.exe" if os.name == "nt" else "dg")
    if not dg.exists():
        dg = shutil.which("dg")
    r = subprocess.run([str(dg), "check", "defs", "--use-active-venv"], cwd=project, capture_output=True, text=True,
                       env=_env(project, env), timeout=600, encoding="utf-8")
    return r.returncode, r.stdout + r.stderr


def run_in_project(project, script, env=None):
    """Load the generated project's Definitions (definitions.py, so the automation rules apply) in a subprocess and run
    `script`, which sees `dg` and `defs`; returns stdout, raising with stderr on a crash."""
    pre = ("import dagster as dg, importlib\n"
           "defs = importlib.import_module('ctm_migrated.definitions').defs\n"
           "job = defs.get_implicit_global_asset_job_def()\n")
    r = subprocess.run([sys.executable, "-c", pre + script], cwd=project, capture_output=True, text=True,
                       env=_env(project, env), timeout=600, encoding="utf-8")
    if r.returncode != 0:
        raise AssertionError(r.stdout[-4000:] + "\n" + r.stderr[-6000:])
    return r.stdout


@pytest.fixture(scope="session")
def json_project(tmp_path_factory):
    return convert_to(tmp_path_factory.mktemp("json") / "proj", JSON)


@pytest.fixture(scope="session")
def xml_project(tmp_path_factory):
    return convert_to(tmp_path_factory.mktemp("xml") / "proj", XML, CAL)
