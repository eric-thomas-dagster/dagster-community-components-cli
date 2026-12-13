"""The rewrite route knows registry 0.10.227: the prompt carries the `template_vars` rule when the DAG has Airflow templates, the resource table lists the 0.10.227 families and asset components,
and the `no_airflow_or_jinja` gate fails an Airflow `{{ ds }}` in a defs.yaml and a `{ds}` token in a component without `template_vars: true`."""
import sys
from pathlib import Path

HERE = Path(__file__).parent
SCRIPTS = HERE.parent
SKILL = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
import accept_rewrite as A  # noqa: E402
import rewrite_patterns as RPAT  # noqa: E402
import rewrite_prompt as RP  # noqa: E402
import rewrite_resources as RR  # noqa: E402


def task(tid, op, **kw):
    return {"task_id": tid, "operator": op, "upstream": [], "downstream": [], "retries": 0, "trigger_rule": "all_success", "reads_value_from": [], **kw}


def prompt(spec):
    return RP.render(spec, "SPEC-MD-BODY\n", None, "p", "p")


TEMPLATED = {"dag_id": "t", "schedule": {"cron": "0 6 * * *"}, "converter": None, "tasks": [
    task("export", "BashOperator", arguments={"bash_command": "scripts/export.sh {{ ds_nodash }}"}),
    task("load", "SQLExecuteQueryOperator", arguments={"sql": "INSERT INTO m SELECT * FROM s WHERE d = '{{ ds }}'", "conn_id": "wh"})]}
PLAIN = {"dag_id": "p", "schedule": {}, "converter": None, "tasks": [task("run", "BashOperator", arguments={"bash_command": "make all"})]}


def test_a_dag_with_airflow_templates_gets_the_template_vars_rule_and_one_without_does_not():
    assert RR.has_airflow_templates(TEMPLATED) and not RR.has_airflow_templates(PLAIN)
    p = prompt(TEMPLATED)
    for needle in ("template_vars: true", "`{ds}`", "becomes `''` silently", "schedule tick", "NOT Airflow 2's previous data interval", "named_parameters: true",
                   "`spark_submit_asset`, `hive_query_asset` and `dbt_command_asset` have no `template_vars`", "no partition fields", "--no-check-yaml"):
        assert needle in p, needle
    assert "template_vars" not in prompt(PLAIN)
    assert "templating_config" in RPAT.detect(TEMPLATED)
    assert "template_vars: true" in RPAT.render(["templating_config"])                    # the pattern doc says the same


def test_the_resource_table_lists_the_0_10_227_families_and_their_asset_components():
    spec = {"dag_id": "s", "schedule": {}, "converter": None, "tasks": [
        task("q", "SQLExecuteQueryOperator"), task("m", "EmailOperator"), task("s", "SparkSubmitOperator"), task("h", "HiveOperator"), task("b", "BteqOperator"),
        task("c", "DataprocCreateClusterOperator"), task("d", "DbtRunOperator")]}
    fams = RR.families(spec)
    assert {"sql", "smtp", "spark", "hive", "teradata", "dataproc", "dbt_command"} <= set(fams)
    t = RR.resource_table(fams)
    for needle in ("`teradata_resource`", "`hive_query_asset`", "ephemeral_cluster", "keep_preexisting=False", "Asset components (0.10.227)", "`sql_asset` (", "`email_send_asset` (",
                   "`spark_submit_asset` (", "`dbt_command_asset` ("):
        assert needle in t, needle
    plain = RR.resource_table(["http"])
    assert "Asset components" not in plain                                                  # no component line for a family without one


def test_every_0_10_227_id_is_in_the_registry_reference():
    text = (SKILL / "reference" / "registry-resources-0.10.194.md").read_text(encoding="utf-8")
    assert "## Added in 0.10.227" in text
    for rid in ("teradata_resource", "hive_query_asset", "dbt_command_asset", "spark_submit_asset", "ephemeral_cluster", "template_vars", "fail_on_warn"):
        assert rid in text, rid


def test_the_gate_fails_double_braces_and_tokens_without_template_vars_and_passes_the_right_forms():
    leak = A.lint_worker_output({"defs/x/defs.yaml": 'type: a.ShellCommandAssetComponent\nattributes:\n  command: "export.sh {{ ds_nodash }}"\n  template_vars: true\n'})
    assert len(leak) == 1 and "template_vars" in leak[0] and "''" in leak[0]
    off = A.lint_worker_output({"defs/x/defs.yaml": 'type: a.ShellCommandAssetComponent\nattributes:\n  command: "export.sh {ds_nodash}"\n'})
    assert len(off) == 1 and "`{ds_nodash}` without `template_vars: true`" in off[0]
    two = ('type: a.ShellCommandAssetComponent\nattributes:\n  command: "export.sh {ds_nodash}"\n  template_vars: true\n---\n'
           'type: a.SqlAssetComponent\nattributes:\n  sql_statements: ["DELETE FROM m WHERE d = {ts}"]\n')
    assert len(A.lint_worker_output({"defs/y/defs.yaml": two})) == 1                          # judged per component: the second document has no template_vars
    ok = ('type: a.SqlAssetComponent\nattributes:\n  connection_string_env_var: WH_URL\n  template_vars: true\n  sql_statements: ["DELETE FROM m WHERE d = \'{ds}\'"]\n---\n'
          'type: a.ShellCommandAssetComponent\nattributes:\n  command: "echo ${ds} {partition_key}"\n  env: {X: "{{ env.X }}"}\n'
          '# header: the Airflow task rendered {{ ds }}\n')
    assert A.lint_worker_output({"defs/z/defs.yaml": ok}) == []                              # `${ds}`, `{partition_key}`, `{{ env.X }}` and comments pass
    g = A.g_lint({"defs/x/defs.yaml": 'attributes:\n  command: "run {ds}"\n'})
    assert g["gate"] == "no_airflow_or_jinja" and not g["passed"]


def test_the_load_gate_falls_back_to_no_check_yaml_only_for_the_stale_0_10_227_snapshot_fields():
    stale = ("defs.yaml:12 - dagster_community_components.SqlAssetComponent attributes Additional properties are not allowed ('autocommit', 'partition_type' were unexpected)\n"
             "defs.yaml:23 - dagster_community_components.TaskChainAssetComponent attributes.template_vars Additional properties are not allowed ('template_vars' was unexpected)\n")
    assert A.stale_snapshot_fields(stale) == {"autocommit", "partition_type", "template_vars"}
    assert A.stale_snapshot_fields("Additional properties are not allowed ('made_up_field' was unexpected)") is None      # a field no class has: the gate fails as before
    assert A.stale_snapshot_fields(stale + "defs.yaml:3 - 'asset_key' is a required property") is None                  # any other schema error: no fallback
    assert A.stale_snapshot_fields("some other failure") is None


def test_dgs_virtualenv_warning_does_not_block_the_fallback():
    out = ("The active virtual environment does not match the virtual environment found in the project\n"
           "defs.yaml:12 - x.SqlAssetComponent attributes Additional properties are not allowed ('autocommit' was unexpected)\n")
    assert A.stale_snapshot_fields(out) == {"autocommit"}


def test_a_format_token_without_template_vars_is_flagged_too():
    import accept_rewrite as AR
    assert AR.TV_TOKEN.search("hql: \"PARTITION (hr='{logical_date:%H}')\"") and AR.TV_TOKEN.search("x {logical_date}")
    assert not AR.TV_TOKEN.search("awk '{print $1}' ${ds} {{ env.X }}")
