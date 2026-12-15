import importlib
import sys
from pathlib import Path

import pytest

from ssis_to_dagster import convert as C
from ssis_to_dagster.parser import load

FIX = Path(__file__).parent / "fixtures"


def generate(src: Path, out: Path, pkg: str):
    proj = load(src)
    results = C.convert(proj)
    manifest = C.write_project(proj, results, out, pkg)
    return proj, results, manifest


@pytest.fixture(scope="session")
def cookbook(tmp_path_factory):
    out = tmp_path_factory.mktemp("cookbook")
    proj, results, manifest = generate(FIX / "cookbook", out, "cookbook_demo")
    sys.path.insert(0, str(out / "src"))
    yield {"out": out, "proj": proj, "results": results, "manifest": manifest,
           "pkg": lambda slug: importlib.import_module(f"cookbook_demo.defs.{slug}.package")}
    sys.path.remove(str(out / "src"))


@pytest.fixture(scope="session")
def wwi(tmp_path_factory):
    out = tmp_path_factory.mktemp("wwi")
    proj, results, manifest = generate(FIX / "wwi_daily_etl", out, "wwi_demo")
    sys.path.insert(0, str(out / "src"))
    yield {"out": out, "proj": proj, "results": results, "manifest": manifest,
           "pkg": lambda slug: importlib.import_module(f"wwi_demo.defs.{slug}.package")}
    sys.path.remove(str(out / "src"))


@pytest.fixture(scope="session")
def registry(tmp_path_factory):
    out = tmp_path_factory.mktemp("registry")
    proj, results, manifest = generate(FIX / "registry", out, "registry_demo")
    sys.path.insert(0, str(out / "src"))
    yield {"out": out, "proj": proj, "results": results, "manifest": manifest,
           "pkg": lambda slug: importlib.import_module(f"registry_demo.defs.{slug}.package")}
    sys.path.remove(str(out / "src"))
