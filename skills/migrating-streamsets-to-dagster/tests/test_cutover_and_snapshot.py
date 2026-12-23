import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from streamsets_to_dagster import cutover, snapshot
from streamsets_to_dagster.cli import main
from streamsets_to_dagster.convert import convert
from streamsets_to_dagster.loader import load
from streamsets_to_dagster.manifest import build_manifest

SNAP = Path(__file__).parent.parent / "reference" / "regression-snapshot.json"
REG200 = list((Path.home() / "airflow-eval-scratch/venvs/reg200/lib").glob("python*/site-packages/dagster_community_components/resources"))


@pytest.fixture
def manifest(fix):
    return build_manifest(convert(load(fix)))


def test_env_example_has_names_only(manifest):
    text = cutover.env_example(manifest)
    assert "SDC_SECRET_JDBCQUERY_01_PASSWORD=" in text
    for line in text.splitlines():
        assert line.startswith("#") or re.fullmatch(r"[A-Za-z0-9_]+=", line) or not line


def test_checklist_per_pipeline_names_resources_and_requires_approval(manifest, tmp_path):
    paths = cutover.write_all(manifest, tmp_path / "cutover", tmp_path / ".env.example")
    assert len([p for p in paths if p.name.startswith("cutover-") and p.name != "cutover-index.md"]) == 6
    md = (tmp_path / "cutover" / "cutover-aws_marketplace_data.md").read_text(encoding="utf-8")
    assert "`aws_s3_resource`" in md and "`sql_url_resource`" in md and "explicit approval" in md
    cdc = (tmp_path / "cutover" / "cutover-mysql_cdc_to_delta_lake.md").read_text(encoding="utf-8")
    assert "BLOCKERS" in cdc and "mysql_cdc_monitor) was generated STOPPED" in cdc and "initial_offset" in cdc          # a micro-batch on the monitor sensor (0.10.232)
    assert "keep it on StreamSets" not in cdc


def test_no_hosted_only_wording_in_generated_files(manifest, tmp_path):
    cutover.write_all(manifest, tmp_path / "c", tmp_path / ".env.example")
    blob = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "c").iterdir())
    assert not re.search(r"dagster\+|dg plus|dagster cloud", blob, re.I)


@pytest.mark.skipif(not REG200, reason="registry 0.10.200 venv not present")
def test_resource_names_exist_in_registry_200():
    for _rx, _k, res, *_ in cutover.KINDS:
        if res:
            assert (REG200[0] / res).is_dir(), res


def test_cli_cutover_command(manifest, tmp_path):
    m = tmp_path / "m.json"
    m.write_text(json.dumps(manifest), encoding="utf-8")
    r = CliRunner().invoke(main, ["cutover", str(m), "--out-dir", str(tmp_path / "o"), "--env-file", str(tmp_path / "e")])
    assert r.exit_code == 0 and (tmp_path / "o" / "cutover-index.md").exists()


def test_snapshot_matches_committed_fixtures(fix):
    text, ok = snapshot.check(fix, SNAP)
    assert ok, text


def test_snapshot_flags_a_worse_result():
    old = json.loads(SNAP.read_text(encoding="utf-8"))
    new = json.loads(SNAP.read_text(encoding="utf-8"))
    k = next(k for k, v in new["units"].items() if v["class"] == "JUDG")
    new["units"][k]["class"] = "NONE"
    new["pipelines"]["AWS Marketplace Data"]["stubs"].append("X_01")
    res = snapshot.compare(old, new)
    assert len(res["regressions"]) == 2 and not snapshot.compare(old, old)["regressions"]


def test_every_pipeline_carries_a_component_coverage_score(manifest):
    from streamsets_to_dagster.manifest import render_report
    pipes = manifest["pipelines"]
    assert pipes and all(p.get("coverage") for p in pipes.values())
    for p in pipes.values():
        c = p["coverage"]
        assert c["component"] + c["python"] + c["stub"] == c["stages"]
    assert pipes["Drift Synchronization for Hive"]["coverage"]["stub"] == 4        # the four Hive/HDFS stages are loud stubs
    assert "## Component coverage per pipeline" in render_report(manifest)


def test_a_split_destination_counts_as_one_component_stage():
    from test_destination_split import HTTP, _pipe
    name, conf = HTTP
    est = _pipe(name, {**conf, "conf.resourceUrl": "http://127.0.0.1:1/in"})
    c = build_manifest(convert(est, "cov"))["pipelines"]["Split Demo"]["coverage"]
    assert (c["stages"], c["component"], c["python"], c["stub"]) == (2, 1, 1, 0) and c["component_share"] == 0.5
