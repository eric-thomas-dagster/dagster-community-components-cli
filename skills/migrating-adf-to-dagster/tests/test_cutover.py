import importlib.util
import re
import sys
from pathlib import Path

import pytest

from adf_to_dagster import cutover
from adf_to_dagster import manifest as mf
from adf_to_dagster.convert import convert
from adf_to_dagster.loader import load

FIX = Path(__file__).parent / "fixtures"
TOOLS = Path(__file__).parent.parent / "tools"


@pytest.fixture(scope="module")
def man():
    return mf.build_manifest(convert(load(FIX / "synthetic"), pkg="cut"))


def test_env_example_has_names_only(man):
    text = cutover.render_env_example(man)
    names = [ln for ln in text.splitlines() if ln and not ln.startswith("#")]
    assert names and all(re.fullmatch(r"[A-Z][A-Z0-9_]*=", ln) for ln in names)      # nothing after the equals sign
    assert len(names) == len({n for n in names})
    assert "ADF_CONN_SQLLS=" in names and "DATABRICKS_TOKEN=" in names


def test_connections_table_covers_every_linked_service(man):
    f = load(FIX / "synthetic")
    table = cutover.render_connections(man)
    for name in f.linked_services:
        assert f"| {name} |" in table
    assert "sql_url_resource" in table and "DEFERRED: no generated code uses it" in table      # LocalFiles is used by nothing translated


def test_cutover_checklist_is_per_pipeline_and_gated_on_approval(man):
    f = load(FIX / "synthetic")
    text = cutover.render_cutover(man)
    for p in f.pipelines:
        assert f"## {p}" in text
    assert "explicit approval" in text and "Rollback" in text
    assert "Dagster+" not in text and "dg plus" not in text


def test_deferred_list_shows_reasons_and_follows_status():
    r = convert(load(FIX / "synthetic"), pkg="cut2")
    m = mf.build_manifest(r)
    stub = next(u for u in m["units"] if u["classification"] == "NONE")
    mf.defer(m, stub["id"], "owner will rewrite in SQL")
    assert "owner will rewrite in SQL" in cutover.render_deferred(m)


def test_every_registry_resource_named_exists_when_installed():
    spec = importlib.util.find_spec("dagster_community_components")
    if spec is None:
        pytest.skip("dagster-community-components not installed")
    from importlib.metadata import version
    if tuple(int(x) for x in version("dagster-community-components").split(".")[:3]) < (0, 10, 200):
        pytest.skip("names were checked against 0.10.200")
    root = Path(spec.origin).parent
    have = {p.name for p in root.rglob("*") if p.is_dir()}
    wanted = {n for res, _ in cutover.RESOURCE_FOR.values() for n in re.findall(r"\b([a-z0-9_]+_resource)\b", res)}
    assert wanted and wanted <= have, wanted - have


def test_verdict_snapshot_matches_and_detects_regressions(monkeypatch):
    monkeypatch.setenv("ADF_DRY_RUN", "1")      # tools/corpus.py sets it on import; monkeypatch restores the original afterwards
    sys.path.insert(0, str(TOOLS))
    import verdict_snapshot as vs
    snap = __import__("json").loads(vs.DEFAULT_SNAPSHOT.read_text(encoding="utf-8"))
    now = vs.measure(vs.DEFAULT_DIR)
    assert vs.compare(snap, now)["regressions"] == []
    worse = {k: dict(v) for k, v in now.items()}
    k = next(k for k, v in worse.items() if v["outcome"] == "ok")
    worse[k]["outcome"] = "UNEXPECTED"
    k2 = next(x for x in worse if x != k)
    worse[k2]["stubs"] += 1
    del worse[next(x for x in worse if x not in (k, k2))]
    res = vs.compare(snap, worse)
    assert len(res["regressions"]) == 3      # outcome, stub count, and the missing one


def test_every_pipeline_unit_carries_a_component_coverage_score(man):
    pipes = [u for u in man["units"] if u["kind"] == "pipeline"]
    assert pipes and all("coverage" in u for u in pipes)
    for u in pipes:
        c = u["coverage"]
        assert c["component"] + c["python"] + c["stub"] == c["activities"]
        assert c["component_share"] == (round(c["component"] / c["activities"], 3) if c["activities"] else 0.0)
    by = {u["source"]: u["coverage"] for u in pipes}
    assert by["FabricPbi"]["component"] == 1 and by["FabricPbi"]["component_share"] == 1.0      # a lone refresh is one component asset
    assert by["CopyFiles"]["component"] == 0 and by["CopyFiles"]["python"] == 1                 # an inline file copy is Python
    assert by["CalledSsis"]["stub"] == 1
    assert "## Component coverage per pipeline" in mf.render_report(man)
