"""Rewrite route: the worker-output lint gate (no Airflow import, no unrendered Airflow Jinja), the input envelope bound to what the worker was given, and the skeleton route for DAG files that
fail to import. Ideas credited to Databricks flowx (Apache-2.0); own implementation."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import accept_rewrite as A  # noqa: E402
import dag_spec as DS  # noqa: E402
import import_failures as IMF  # noqa: E402
import rewrite_prompt as RP  # noqa: E402


def test_lint_rejects_airflow_imports_and_airflow_jinja_in_strings_but_not_docstrings_comments_or_dagster_templates():
    ok = {"a.py": '"""Header: was `{{ ds }}` and `from airflow import DAG` in the source."""\n# from airflow import DAG  {{ ds }}\nimport dagster as dg\nX = "select 1"\ndef f():\n    """doc {{ params.x }}"""\n',
          "defs.yaml": "# {{ ds }} in a comment\ntype: x\nattributes:\n  a: \"{{ env.MY_VAR }}\"\n  b: \"{{ context.project_root }}/x\"\n"}
    assert A.lint_worker_output(ok) == []
    bad = {"a.py": "from airflow.operators.bash import BashOperator\nimport airflow\nSQL = 'select * from t where d = {{ ds }}'\nB = '{% if x %}y{% endif %}'\n",
           "defs.yaml": "attributes:\n  sql: \"select {{ params.limit }}\"\n"}
    hits = A.lint_worker_output(bad)
    assert len(hits) == 5, hits
    assert any("from airflow.operators.bash" in h for h in hits) and any("{{ ds }}" in h for h in hits) and any("params.limit" in h for h in hits)
    g = A.g_lint(bad)
    assert g["gate"] == "no_airflow_or_jinja" and g["passed"] is False
    assert A.g_lint(ok)["passed"] is True


def test_relative_and_dagster_imports_are_not_airflow():
    assert A.lint_worker_output({"m.py": "from .runtime import x\nfrom airflowish import y\nimport dagster_airlift\n"}) == []


def _spec():
    return {"dag_id": "d1", "tasks": [{"task_id": "a"}], "source_file": "d1.py"}


def test_envelope_binds_spec_text_and_source_and_a_changed_input_fails(tmp_path):
    spec = _spec()
    (tmp_path / "d1.spec.json").write_text(json.dumps(spec), encoding="utf-8")
    (tmp_path / "d1.spec.md").write_text("# spec\n", encoding="utf-8")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "d1.py").write_text("print(1)\n", encoding="utf-8")
    env = RP.envelope(spec, "# spec\n", None, RP.source_hashes(spec, [tmp_path / "src"]))
    assert env["source_sha256"]["d1.py"] and env["converter_report_sha256"] is None
    (tmp_path / "d1.envelope.json").write_text(json.dumps(env), encoding="utf-8")
    g = A.g_envelope(tmp_path / "d1.spec.json", spec, tmp_path / "src")
    assert g["passed"] is True
    (tmp_path / "src" / "d1.py").write_text("print(2)\n", encoding="utf-8")
    assert A.g_envelope(tmp_path / "d1.spec.json", spec, tmp_path / "src")["passed"] is False
    (tmp_path / "d1.spec.md").write_text("# spec edited\n", encoding="utf-8")
    g = A.g_envelope(tmp_path / "d1.spec.json", spec, None)
    assert g["passed"] is False and "spec text changed" in g["detail"]
    spec2 = {**spec, "tasks": []}
    (tmp_path / "d1.spec.json").write_text(json.dumps(spec2), encoding="utf-8")
    assert "spec changed" in A.g_envelope(tmp_path / "d1.spec.json", spec2, None)["detail"]
    (tmp_path / "d1.envelope.json").unlink()
    assert A.g_envelope(tmp_path / "d1.spec.json", spec2, None) is None          # no envelope: nothing to check


def test_the_prompt_command_writes_an_envelope_next_to_the_prompt(tmp_path):
    (tmp_path / "d1.spec.json").write_text(json.dumps(_spec()), encoding="utf-8")
    (tmp_path / "d1.spec.md").write_text("# spec\n", encoding="utf-8")
    assert RP.main([str(tmp_path / "d1.spec.json"), "--out-dir", str(tmp_path / "out")]) == 0
    env = json.loads((tmp_path / "out" / "d1.envelope.json").read_text(encoding="utf-8"))
    assert env["spec_sha256"] == RP.sha256_text(RP.canonical(_spec())) and len(env["envelope_sha256"]) == 64
    assert "lint" in (tmp_path / "out" / "d1.prompt.md").read_text(encoding="utf-8")


BROKEN = '''from airflow import DAG
from airflow.operators.bash import BashOperator
from airflow.providers.microsoft.mssql.operators.mssql import MsSqlOperator
import missing_helper
with DAG("broken_dag", schedule="@daily") as dag:
    a = BashOperator(task_id="a", bash_command="echo hi")
    b = MsSqlOperator(task_id="b", sql="select 1")
    a >> b
'''


def test_an_import_failure_gets_a_skeleton_row_with_static_operators_and_routes_to_the_spec_rewrite(tmp_path):
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "broken.py").write_text(BROKEN, encoding="utf-8")
    ir = {"airflow_version": "2.10.5", "dags": [], "source_roots": [str(tmp_path / "dags")],
          "import_errors": {"broken.py": "ModuleNotFoundError: No module named 'missing_helper'", "gone.py": "SyntaxError: x", "other (IR extraction)": "ValueError: boom"}}
    rows = {(r["file"] or r["dag_ids"][0]): r for r in IMF.rows(ir)}
    r = rows["broken.py"]
    assert r["route"] == "spec-rewrite" and r["dag_ids"] == ["broken_dag"] and r["operators"] == {"BashOperator": 1, "MsSqlOperator": 1}
    assert r["task_ids"] == ["broken_dag.a", "broken_dag.b"] and "missing_helper" in r["error"] and len(r["static"]["sha256"]) == 64
    assert rows["gone.py"]["operators"] == {} and "not found" in rows["gone.py"]["next"]
    assert rows["other"]["kind"] == "ir_extraction"


def test_skeleton_spec_reaches_dag_spec_and_the_prompt(tmp_path):
    (tmp_path / "dags").mkdir()
    (tmp_path / "dags" / "broken.py").write_text(BROKEN, encoding="utf-8")
    ir = {"airflow_version": "2.10.5", "dags": [], "source_roots": [str(tmp_path / "dags")], "import_errors": {"broken.py": "ModuleNotFoundError: No module named 'missing_helper'"}}
    (tmp_path / "ir.json").write_text(json.dumps(ir), encoding="utf-8")
    (tmp_path / "report.json").write_text(json.dumps({"dags": {}, "import_failed": IMF.rows(ir)}), encoding="utf-8")
    assert DS.main([str(tmp_path / "ir.json"), "--report", str(tmp_path / "report.json"), "--out-dir", str(tmp_path / "rw")]) == 0
    spec = json.loads((tmp_path / "rw" / "broken_dag.spec.json").read_text(encoding="utf-8"))
    assert spec["skeleton"] is True and [t["task_id"] for t in spec["tasks"]] == ["a", "b"] and spec["operators_static"]["MsSqlOperator"] == 1
    assert "No Airflow IR exists" in (tmp_path / "rw" / "broken_dag.spec.md").read_text(encoding="utf-8")
    assert RP.main([str(tmp_path / "rw"), "--out-dir", str(tmp_path / "rw")]) == 0
    prompt = (tmp_path / "rw" / "broken_dag.prompt.md").read_text(encoding="utf-8")
    assert prompt.startswith("> **This DAG did not import in Airflow") and "ModuleNotFoundError" in prompt


def test_registry_plans_name_the_arguments_they_never_read():
    """the uniform consumed / ignored table: an argument set to a non-default value that the resource plan does not read is a degraded caveat, not a silent drop (idea: Databricks flowx, Apache-2.0)."""
    import registry_map as RM
    t = {"task_id": "h", "type": "HttpOperator", "args": {"endpoint": "/x", "http_conn_id": "c", "method": "GET", "bogus_arg": "v", "also_unused": [1], "empty": None}, "template_fields": {"endpoint": "/x"}}
    plan, why = RM.plan_or_reason(t, lambda v: repr(v))
    assert why is None
    ign = [c for c in plan.caveats if c.startswith("operator argument(s)")]
    assert len(ign) == 1 and "`also_unused`, `bogus_arg`" in ign[0] and "`endpoint`" not in ign[0] and "`empty`" not in ign[0]
    t["args"] = {"endpoint": "/x", "http_conn_id": "c", "method": "GET"}
    plan, _ = RM.plan_or_reason(t, lambda v: repr(v))
    assert not [c for c in plan.caveats if c.startswith("operator argument(s)")]


def test_a_teradata_stub_carries_the_bteq_script_into_the_report_and_the_prompt(tmp_path):
    import convert_ir as C
    from test_convert_ir import dag, task
    script = ".LOGON host/user,pw\nSELECT 1;\n.QUIT\n"
    d = dag([task("bt", "BteqOperator", args={"bteq": script, "ttu_conn_id": "ttu_default"}, template_fields={"bteq": script})], kind="once")
    _, summary = C.convert_dag(d, "", {})
    stub = next(c for c in summary["caveats"] if c["kind"] == "stub")
    assert stub["attached_source"]["kind"] == "BTEQ" and stub["attached_source"]["text"] == script.replace(",pw", ",<redacted>") and stub["attached_source"]["connection"] == "ttu_default"
    assert "attached" in stub["reason"]
    cp = {"dir": "x", "module": "m", "status": "converted", "reason": None, "stubs": [stub], "degraded": [], "notes": [], "shims": [], "local_modules": [], "requirements": [], "runtime": False}
    assert "SELECT 1;" in RP.converter_reference_section(cp) and "SELECT 1;" in RP.converter_section(cp)
    big = task("bt2", "BteqOperator", template_fields={"bteq": "x" * 40000})
    assert C.attached_source(big)["truncated"] is True and len(C.attached_source(big)["text"]) == C.ATTACH_LIMIT
    assert C.attached_source(task("o", "BashOperator", template_fields={"bash_command": "echo"})) is None
