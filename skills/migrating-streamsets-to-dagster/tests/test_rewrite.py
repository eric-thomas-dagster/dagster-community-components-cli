"""The rewrite route: specs (facts only, no secrets), prompts, and acceptance gates that accept a good rewrite and reject broken ones.

The good rewrite is `fixtures/rewrite/aws_marketplace_data_disbursed/`: written by following the generated prompt, accepted by every gate. Each negative case breaks one thing
in a copy of it and checks that the right gate fails.
"""
import json
import re
import shutil
import sys
import textwrap
from pathlib import Path

import pytest

from streamsets_to_dagster import manifest as mf
from streamsets_to_dagster.loader import load
from streamsets_to_dagster.rewrite import accept as acc
from streamsets_to_dagster.rewrite.prompt import render_estate, render_unit
from streamsets_to_dagster.rewrite.spec import build_specs, norm_text, render_estate_md, render_spec_md

REW = Path(__file__).parent / "fixtures" / "rewrite" / "aws_marketplace_data_disbursed"
UNIT = "aws_marketplace_data_disbursed"
TITLE = "AWS Marketplace Data - Disbursed"


@pytest.fixture(scope="module")
def built(request):
    fix = Path(__file__).parent / "fixtures" / "sdc"
    return build_specs(load(fix))


def _project(tmp: Path, edit=None) -> Path:
    proj = tmp / "proj"
    pkg = proj / "src" / "rwfix"
    (pkg / "defs").mkdir(parents=True)
    (proj / "tests").mkdir()
    (proj / "pyproject.toml").write_text('[project]\nname = "rwfix"\nversion = "0.1.0"\n\n[tool.dg]\ndirectory_type = "project"\n\n[tool.dg.project]\nroot_module = "rwfix"\n', encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "defs" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "definitions.py").write_text(textwrap.dedent("""\
        from pathlib import Path

        from dagster import definitions, load_from_defs_folder


        @definitions
        def defs():
            return load_from_defs_folder(path_within_project=Path(__file__).parent)
        """), encoding="utf-8")
    mod = (REW / f"{UNIT}.py").read_text(encoding="utf-8")
    test = (REW / f"test_{UNIT}_behavior.py").read_text(encoding="utf-8")
    if edit:
        mod, test = edit(mod, test)
    (pkg / "defs" / f"{UNIT}.py").write_text(mod, encoding="utf-8")
    if test is not None:
        (proj / "tests" / f"test_{UNIT}_behavior.py").write_text(test, encoding="utf-8")
    return proj


def _ctx(built, proj):
    return acc.Ctx(built[0][TITLE], proj, sys.executable, "rwfix")


# ---------------------------------------------------------------- spec and prompt


def test_every_pipeline_gets_a_spec_that_accounts_for_every_stage_and_holds_no_secret(built):
    specs, estate, manifest = built
    assert len(specs) == 6 and sorted(estate["units"]) == sorted(specs)
    for t, s in specs.items():
        assert {st["instance"] for st in s["stages"]} <= set(s["accounting"]) and "error_handling" in s["accounting"]
        assert s["expected"]["asset"] == manifest["pipelines"][t]["asset"]
        assert set(s["manifest_units"]) == {u["id"] for u in manifest["units"] if u["source"] == t or u["source"].startswith(t + " / ")}
        for k in s["secret_parameters"]:
            assert s["parameters"][k] == "<redacted>"
        assert "ToErrorNullDTarget" not in s["accounting"]                       # the error destination is a class, not a stage of the graph
    d = specs[TITLE]
    assert d["expected"]["lineage_sources"] == ["s3/aws-marketplace-cas-bucket/aws-marketplace-cas"] and d["expected"]["trigger"] == "sensor"
    assert d["expected"]["retries"] is None                                      # Retry Pipeline on Error, forever
    assert [t["id"] for t in d["texts"]] == ["JDBCQuery_01:config.query"] and "SET current = 0" in d["texts"][0]["text"]
    assert ["AmazonS3_01", "ExpressionEvaluator_02"] in d["expected"]["order_pairs"]   # the event lane counts as an order pair
    s3 = next(st for st in d["stages"] if st["instance"] == "AmazonS3_01")
    assert not any(k.rsplit(".", 1)[-1].startswith(("avro", "json", "xml")) for k in s3["conf"])   # only the selected data format's settings
    drift = specs["Drift Synchronization for Hive"]
    assert {i for i, _ in drift["converter"]["stubs"]} == {"HiveMetadata_01", "HadoopFS_01", "HiveMetastore_01", "HiveQuery_01"}


def test_the_spec_and_prompts_render_and_name_the_gates(built):
    specs, estate, _ = built
    md = render_spec_md(specs[TITLE])
    assert "Objects the header docstring must account for" in md and "`ss_aws_marketplace_data_disbursed`" in md and "SET current = 0" in md
    p = render_unit(specs[TITLE], md, "rwfix", "conv")
    for word in ("dagster-expert", "dagster-community-components", f"tests/test_{UNIT}_behavior.py", "SDC-CAVEAT", "loaded through that object only", md):
        assert word in p
    e = render_estate(estate, render_estate_md(estate, specs), specs, "rwfix")
    assert all(s["unit_id"] in e for s in specs.values())


def test_norm_text_ignores_whitespace_and_parameter_spelling():
    assert norm_text("UPDATE ${record:value('/t')}\n  SET a = 0") == norm_text("UPDATE  ${ record:value('/t') } SET a = 0")


# ---------------------------------------------------------------- gates


def test_the_fixture_rewrite_passes_every_gate_and_advances_its_manifest_unit(built, tmp_path):
    proj = _project(tmp_path)
    results = acc.run_gates(built[0][TITLE], proj, sys.executable, "rwfix")
    assert {r["gate"]: r["passed"] for r in results} == dict.fromkeys(
        ["definitions_load", "matches_spec", "texts_preserved", "completeness", "behavior_test", "no_stub_left", "no_secret_values", "no_invented_apis"], True), results
    m = json.loads(json.dumps(built[2]))
    stats = acc.record(m, built[0][TITLE], results)
    u = next(u for u in m["units"] if u["id"] in built[0][TITLE]["manifest_units"])
    assert stats["advanced"] == 1 and u["status"] == "complete" and u["route"] == "rewrite"


@pytest.mark.parametrize("name,edit,gate,why", [
    ("key renamed", lambda m, t: (m.replace('ASSET = "ss_aws_marketplace_data_disbursed"', 'ASSET = "marketplace_disbursed"'), t), "matches_spec", "is missing"),
    ("lineage lost", lambda m, t: (m.replace("deps=[SOURCE],", ""), t), "matches_spec", "no longer upstream"),
    ("no retry", lambda m, t: (m.replace("retry_policy=dg.RetryPolicy(max_retries=3),", ""), t), "matches_spec", "retry"),
    ("no sensor", lambda m, t: (m.replace("sensors=[ss_aws_marketplace_data_disbursed_sensor],", ""), t), "matches_spec", "no sensor"),
    ("query changed", lambda m, t: (m.replace("SET current = 0", "SET current = 2"), t), "texts_preserved", "JDBCQuery_01:config.query"),
    ("stage unaccounted", lambda m, t: (re.sub(r"(?m)^- FieldMapper_02:.*\n", "", m), t), "completeness", "FieldMapper_02"),
    ("stub left", lambda m, t: (m.replace("def map_value(v):", "def map_value(v):\n    raise RuntimeError('SDC-CAVEAT: not ported')"), t), "no_stub_left", "loud stub remains"),
    ("secret literal", lambda m, t: (m + '\nDB_PASSWORD = "hunter2-real"\n', t), "no_secret_values", "credential"),
    ("invented import", lambda m, t: (m.replace("import sqlalchemy as sa", "import sqlalchemy as sa\nfrom dagster_aws.s3 import NoSuchThing"), t), "no_invented_apis", "NoSuchThing"),
    ("no behavior test", lambda m, t: (m, None), "behavior_test", "does not exist"),
    ("pool lost", lambda m, t: (m.replace('pool="mysql_database",', ""), t), "matches_spec", "pool"),
    ("trigger names nothing real", lambda m, t: (m.replace("- trigger: replaced by `ss_aws_marketplace_data_disbursed_sensor`", "- trigger: replaced by `no_such_schedule`"), t),
     "matches_spec", "no_such_schedule"),
    ("secret on a line that says test", lambda m, t: (m + '\nTEST_DB_PASSWORD = "hunter2-real"  # test\n', t), "no_secret_values", "credential"),
])
def test_a_broken_rewrite_fails_the_gate_that_owns_the_break(built, tmp_path, name, edit, gate, why):
    ctx = _ctx(built, _project(tmp_path, edit))
    fn = {"matches_spec": acc.g_matches, "texts_preserved": acc.g_texts, "completeness": acc.g_complete, "no_stub_left": acc.g_stubs,
          "no_secret_values": acc.g_secrets, "no_invented_apis": acc.g_apis, "behavior_test": acc.g_behavior}[gate]
    r = fn(ctx)
    assert not r["passed"] and why in r["detail"], (name, r)


@pytest.mark.parametrize("line", [
    'PASSWORD_ENV = "SDC_SECRET_JDBCMULTITABLECONSUMER_01_PASSWORD"',          # an environment variable NAME
    'url = f"databricks://token:{token}@{host}?http_path={path}"',            # a template, no literal value
    'password = "<redacted>"',
])
def test_the_secret_scan_judges_the_value_not_the_line(line):
    assert acc._secret_values(line) == []
    assert acc._secret_values('password = "hunter2-real"') == ["hunter2-real"]


def test_a_failed_rewrite_defers_the_unit_and_keeps_a_converter_completed_unit_on_the_converter(built):
    spec = built[0][TITLE]
    fail = [acc.gate("matches_spec", False, "the output asset is missing")]
    m = json.loads(json.dumps(built[2]))
    acc.record(m, spec, fail)
    u = next(u for u in m["units"] if u["id"] in spec["manifest_units"])
    assert u["status"] == "deferred" and "converter's output remains the fallback" in u["reason"]
    m = json.loads(json.dumps(built[2]))
    mf.advance(m, spec["manifest_units"][0], "gates 1-3 passed")
    stats = acc.record(m, spec, fail)
    u = next(u for u in m["units"] if u["id"] in spec["manifest_units"])
    assert stats["kept_converter"] == 1 and u["status"] == "complete" and u["route"] == "converter" and not u["rewrite_attempt"]["passed"]


def test_cli_analyze_prompt_accept(tmp_path, fix):
    from click.testing import CliRunner

    from streamsets_to_dagster.cli import main
    r = CliRunner().invoke(main, ["analyze", str(fix), "--out-dir", str(tmp_path / "rw"), "--pipeline", TITLE])
    assert r.exit_code == 0, r.output
    assert (tmp_path / "rw" / f"{UNIT}.spec.json").exists() and (tmp_path / "rw" / "ESTATE.md").exists()
    r = CliRunner().invoke(main, ["prompt", str(tmp_path / "rw"), "--package", "rwfix"])
    assert r.exit_code == 0 and (tmp_path / "rw" / f"{UNIT}.prompt.md").exists(), r.output
    r = CliRunner().invoke(main, ["analyze", str(fix), "--out-dir", str(tmp_path / "x"), "--pipeline", "No such pipeline"])
    assert r.exit_code != 0 and "no pipeline titled" in r.output
