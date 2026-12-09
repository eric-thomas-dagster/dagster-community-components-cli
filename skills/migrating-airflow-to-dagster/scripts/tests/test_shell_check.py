"""shell_check.py: variables a BashOperator / SSHOperator command reads but never sets, and programs the Dagster runtime may not have (idea credited to Databricks flowx, Apache-2.0; own implementation)."""
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import shell_check as S  # noqa: E402
import convert_ir as C  # noqa: E402
from test_convert_ir import dag, task  # noqa: E402


def test_reads_never_set_are_named_and_assigned_defaulted_and_provided_ones_are_not():
    assert S.environment_reads("sqlcmd -S $SERVER -Q x") == ["SERVER"]
    assert S.environment_reads("X=1\necho $X $Y ${Z:-d} ${W}") == ["Y", "W"]
    assert S.environment_reads("echo $Y; Y=1") == ["Y"]                          # set only after the read
    assert S.environment_reads("for f in a b; do echo $f; done; read LINE; echo $LINE $HOME $1 $? $@") == []
    assert S.environment_reads("export TOKEN=abc && curl -H $TOKEN") == []
    assert S.environment_reads("echo $A $B", env={"A": "1"}) == ["B"]            # the task's env carries A
    assert S.environment_reads("echo 'single $QUOTED' \\$ESC") == []
    assert S.environment_reads("echo {{ ds }} {{ var.value.x }} $RUN") == ["RUN"]  # Jinja is not a shell variable
    assert S.environment_reads("echo $AIRFLOW_CTX_DAG_ID") == ["AIRFLOW_CTX_DAG_ID"]


def test_heredocs_quoted_bodies_are_literal_unquoted_bodies_expand():
    assert S.environment_reads("cat <<'EOF'\nhello $HVAR\nEOF") == []
    assert S.environment_reads("cat <<EOF\nhello $HVAR\nEOF") == ["HVAR"]
    assert S.missing_tools("cat <<EOF\naws s3 ls\nEOF\npsql -f x") == ["psql"]    # the body is text, not commands


def test_command_words_after_keywords_prefixes_and_substitutions():
    assert S.missing_tools("sqlcmd -S x && aws s3 cp a b") == ["sqlcmd", "aws"]
    assert S.missing_tools("if [ -z \"$A\" ]; then jq . x; fi") == ["jq"]
    assert S.missing_tools("for f in a b; do ./run.sh $f; done") == ["./run.sh"]
    assert S.missing_tools("sudo timeout 30 xargs -n1 curl -s") == ["sudo", "curl"]
    assert S.missing_tools("x=$(jq -r .a f); echo $x") == ["jq"]
    assert S.missing_tools("case $1 in a) tar x;; b) unzip y;; esac") == ["unzip"]
    assert S.missing_tools("foo() { echo hi; }\nfoo") == []                         # a function the command defines
    assert S.missing_tools("env A=1 mytool --x") == ["mytool"]
    assert S.missing_tools("/usr/bin/env python3 x.py; /opt/tool/bin/load") == ["/opt/tool/bin/load"]
    assert S.missing_tools("echo 'unterminated") == []                            # a command that does not tokenize yields nothing
    assert S.missing_tools("set -e; cd /tmp; ls | grep x | wc -l; python3 -c 'import os'") == []


def test_bash_c_strings_are_scanned_and_the_provided_list_is_configurable():
    assert S.missing_tools("bash -c 'aws s3 ls; echo hi'") == ["aws"]
    S.set_provided_tools(["aws", "jq"])
    try:
        assert S.missing_tools("aws s3 ls | jq .") == []
        assert S.missing_tools("sqlcmd") == ["sqlcmd"]
    finally:
        S.set_provided_tools(None)
    assert S.missing_tools("aws s3 ls") == ["aws"]


def _cav(op="BashOperator", **kw):
    t = task("sh", op, **kw)
    return C.shell_task_caveats(t)


def test_bash_task_gets_one_degraded_caveat_per_kind():
    out = _cav(template_fields={"bash_command": "sqlcmd -S $SERVER -Q 'select 1'", "env": {"OTHER": "1"}})
    assert [c["kind"] for c in out] == ["degraded", "degraded"] and all(c["task"] == "sh" for c in out)
    assert "$SERVER" in out[0]["reason"] and "`sqlcmd`" in out[1]["reason"]
    assert _cav(template_fields={"bash_command": "echo hi"}) == []
    assert _cav(template_fields={"bash_command": "echo $SERVER", "env": {"SERVER": "x"}}) == []


def test_ssh_task_only_reports_variables_not_the_hosts_tools():
    out = _cav("SSHOperator", args={"command": "sqlcmd -S $SERVER", "ssh_conn_id": "h"})
    assert len(out) == 1 and "$SERVER" in out[0]["reason"] and "SSH host" in out[0]["reason"]


def test_caveats_off_adds_none(monkeypatch):
    monkeypatch.setattr(C, "CAVEATS", "off")
    assert _cav(template_fields={"bash_command": "aws s3 ls"}) == []


def test_the_caveat_reaches_the_python_output_report():
    d = dag([task("sh", "BashOperator", template_fields={"bash_command": "jq . $FILE"})], kind="once")
    _, summary = C.convert_dag(d, "", {})
    kinds = [(c["task"], c["kind"]) for c in summary["caveats"]]
    assert ("sh", "degraded") in kinds and any("$FILE" in c["reason"] for c in summary["caveats"])


def test_jinja_values_reaching_sql_identifiers_or_unquoted_shell_words_are_named():
    import jinja_safety as J
    assert J.sql_identifier_expressions("select * from {{ params.table }} where d = '{{ ds }}'") == ["{{ params.table }}"]
    assert J.sql_identifier_expressions("select * from analytics.{{ dag_run.conf['tbl'] }}_x join \"{{ params.s }}\".t") == ["{{ dag_run.conf['tbl'] }}", "{{ params.s }}"]
    assert J.sql_identifier_expressions("select * from events_{{ ds_nodash }} where id = {{ params.id }}") == []       # a date macro is not untrusted; a value position is a literal, not an identifier
    assert J.shell_unquoted_expressions("echo {{ params.x }} \"{{ params.y }}\" '{{ params.z }}' {{ dag_run.conf['k'] }}") == ["{{ params.x }}", "{{ dag_run.conf['k'] }}"]
    assert J.shell_unquoted_expressions("echo {{ ds }} {{ ti.xcom_pull('a') }}") == ["{{ ti.xcom_pull('a') }}"]
    t = task("sh", "BashOperator", template_fields={"bash_command": "rm -rf {{ params.dir }}"})
    out = C.shell_task_caveats(t)
    assert out and "outside quotes" in out[0]["reason"]
    s = task("q", "SQLExecuteQueryOperator", template_fields={"sql": "truncate table {{ params.t }}"})
    out = C.shell_task_caveats(s)
    assert len(out) == 1 and "identifier position" in out[0]["reason"]
    assert C.shell_task_caveats(task("q2", "SQLExecuteQueryOperator", template_fields={"sql": "select 1"})) == []
