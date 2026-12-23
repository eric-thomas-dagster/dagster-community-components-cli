"""The consumed / refused / ignored argument table is generated from the converter's code and must not drift; a DAG that passes an ignored argument gets a degraded caveat."""
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import convert_ir as C  # noqa: E402
import provider_args as PA  # noqa: E402
import provider_ops as P  # noqa: E402
import registry_map as RM  # noqa: E402
from test_convert_ir import dag, task  # noqa: E402

TABLE = HERE.parent.parent / "reference" / "provider-arg-table.md"


def test_the_table_file_matches_the_code():
    assert TABLE.read_text(encoding="utf-8") == PA.render(), "reference/provider-arg-table.md is out of date: run `python3 scripts/provider_args.py --write reference/provider-arg-table.md`"


def test_every_mapped_operator_has_a_row():
    listed = {o for r in PA.rows() for o in r["operators"]}
    assert set(P.TYPES) <= listed and set(RM.RESOURCE_PLANS) <= listed


def test_the_table_reads_known_arguments():
    rows = {o: r for r in PA.rows() for o in r["operators"] if r["route"].startswith("registry")}
    assert {"project_id", "region", "cluster_name", "cluster_config", "gcp_conn_id"} <= set(rows["DataprocCreateClusterOperator"]["consumed"])
    assert "virtual_cluster_config" in rows["DataprocCreateClusterOperator"]["refused"]
    assert {"job_id", "json", "polling_period_seconds"} <= set(rows["DatabricksRunNowOperator"]["consumed"])
    assert "bteq" in rows["BteqOperator"]["consumed"] and "xcom_push_flag" in rows["BteqOperator"]["consumed"]


def test_a_shim_operator_with_an_unread_argument_gets_a_caveat_and_a_default_does_not():
    base = {"connection_id": "c1", "airbyte_conn_id": "ab", "api_version": "v1", "wait_seconds": 3}
    ok = task("ab", "AirbyteTriggerSyncOperator", args=dict(base), template_fields={"connection_id": "c1"})
    assert P.unconsumed_args(ok, repr) == []
    bad = task("ab2", "AirbyteTriggerSyncOperator", args={**base, "api_version": "v2", "some_new_option": "x"}, template_fields={"connection_id": "c1"})
    assert P.unconsumed_args(bad, repr) == ["api_version", "some_new_option"]
    d = dag([bad], kind="once")
    _, summary = C.convert_dag(d, "", {}) if C.CAVEATS == "off" else (None, None)
    C.CAVEATS = "stub"
    try:
        _, summary = C.convert_dag(dag([bad], kind="once"), "", {})
    finally:
        C.CAVEATS = "off"
    cav = [c for c in summary["caveats"] if c.get("ignored_args")]
    assert cav and cav[0]["ignored_args"] == ["api_version", "some_new_option"] and "does not read them" in cav[0]["reason"]


def test_registry_plan_caveat_names_the_ignored_argument():
    t = task("mk", "DataprocCreateClusterOperator", args={"project_id": "p", "region": "r", "cluster_name": "c", "cluster_config": {}, "internal_ip_only": True}, template_fields={})
    plan, why = RM.plan_or_reason(t, repr)
    assert plan is not None and any("internal_ip_only" in c and "does not read" in c for c in plan.caveats)
