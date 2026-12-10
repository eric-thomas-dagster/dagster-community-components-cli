"""shell_check.py, deeper handling: bash -c strings, scoped assignments, export, set options, cd and relative paths, heredocs, command substitution, and what is not modelled."""
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import shell_check as S  # noqa: E402
import convert_ir as C  # noqa: E402
from test_convert_ir import task  # noqa: E402


def test_variables_inside_a_single_quoted_bash_c_string_are_read_by_the_inner_shell():
    assert S.environment_reads("bash -c 'echo $A ${B}'") == ["A", "B"]
    assert S.environment_reads("bash -c 'A=1; echo $A $HOME'") == []                   # set inside the inner shell
    assert S.environment_reads("bash -c 'echo ${A:-d}'") == []
    assert S.environment_reads("bash -c \"echo $A\"") == ["A"]                           # double quotes: the OUTER shell expands it, reported once
    assert S.environment_reads("bash -c 'echo $A'", env={"A": "1"}) == []


def test_unexported_outer_variables_are_not_seen_by_a_bash_c_child():
    f = S.findings("X=1\nbash -c 'echo $X'")
    assert f.unexported == ["X"] and f.reads == []
    assert S.findings("export X=1\nbash -c 'echo $X'").unexported == []
    assert S.findings("X=1\nexport X\nbash -c 'echo $X'").unexported == []
    assert S.findings("declare -x X=1; bash -c 'echo $X'").unexported == []
    assert S.findings("X=1 bash -c 'echo $X'").unexported == [] and S.findings("X=1 bash -c 'echo $X'").reads == []   # a prefix assignment reaches the child
    assert S.findings("env X=1 bash -c 'echo $X'").reads == []


def test_prefix_assignments_are_scoped_to_their_command():
    assert S.environment_reads("FOO=bar mytool; echo $FOO") == ["FOO"]                  # not set for the shell
    assert S.environment_reads("FOO=bar; echo $FOO") == []                              # a plain assignment is
    assert S.environment_reads("A=1 B=2 cmd $A") == ["A"]                               # the argument is expanded before the assignment applies


def test_set_options_are_carried_into_the_wording():
    f = S.findings("set -euo pipefail\necho $X")
    assert f.options == {"errexit": True, "nounset": True, "pipefail": True}
    assert S.findings("set -e; set +e").options == {"errexit": False}
    assert S.findings("set -o pipefail").options == {"pipefail": True}
    out = S.shell_caveats("set -eu\necho $X", None, operator="BashOperator")
    assert "FAILS" in out[0]
    out = S.shell_caveats("set -o pipefail\nsqlcmd -Q x | tee o", None, operator="BashOperator")
    assert any("stops the step" in c and "pipefail" in c for c in out)


def test_cd_and_relative_paths():
    assert S.findings("cat data/in.csv > out.csv").rel_paths == ["data/in.csv", "out.csv"]
    assert S.findings("cd /opt/job && cat data/in.csv > out.csv").rel_paths == []       # anchored by an absolute cd
    assert S.findings("cd sub && cat data/in.csv").rel_paths == ["data/in.csv"]          # a relative cd anchors nothing
    assert S.findings("cat data/in.csv", cwd="/opt/job").rel_paths == []                # the operator's cwd
    assert S.findings("cat /abs/x ~/y $D/z s3://b/k https://h/p > /dev/null").rel_paths == []
    out = S.shell_caveats("cat data/in.csv", None, operator="BashOperator")
    assert any("temporary directory" in c for c in out)
    assert not any("temporary directory" in c for c in S.shell_caveats("cat data/in.csv", None, operator="SSHOperator", remote=True))


def test_heredocs_into_a_shell_are_scripts():
    assert S.missing_tools("bash <<'EOF'\naws s3 ls\nEOF") == ["aws"]
    assert S.missing_tools("cat <<'EOF'\naws s3 ls\nEOF") == []
    assert S.findings("bash <<'EOF'\necho $INNER\nEOF").reads == ["INNER"]
    assert S.findings("bash <<EOF\necho $OUTER\nEOF").reads == ["OUTER"]                # unquoted: this shell expands it (reported once)


def test_command_substitution_assignments_do_not_leak_and_inner_reads_are_found():
    assert S.environment_reads("x=$(Y=1; echo $Y); echo $Y") == ["Y"]
    assert S.environment_reads("x=$(Y=1; echo $Y)") == []
    assert S.missing_tools("x=$(jq . f)") == ["jq"]


def test_unmodelled_constructs_are_named_and_reads_after_a_source_are_uncertain():
    f = S.findings("source ./env.sh\necho $TOKEN")
    assert f.reads == [] and f.uncertain == ["TOKEN"] and f.unmodelled == ["source ./env.sh"]
    out = S.shell_caveats("source ./env.sh\necho $TOKEN", None, operator="BashOperator")
    assert any("after a `source`" in c for c in out) and any("does not follow" in c for c in out)
    assert S.findings("eval \"$CMD\"").unmodelled == ["eval"]
    assert S.findings("trap 'rm x' EXIT; set -a").unmodelled[:2] == ["trap", "set -a"]
    assert S.findings("echo ${!ref}").unmodelled == ["indirect expansion ${!name}"]
    assert S.findings('echo "unterminated') is None                                     # still nothing for a command it cannot tokenize


def test_pipefail_with_a_dbt_command_keeps_the_shell_command(tmp_path):
    t = task("d", "BashOperator", template_fields={"bash_command": "set -o pipefail; dbt run | tee out.log"})
    import registry_map as RM
    plan, why = RM.dbt_shell_plan(t, lambda v: repr(v))
    assert plan is None                                                                  # the pipe and `;` keep the command as a shell step, so pipefail is carried verbatim by bash -c
    assert C.shell_task_caveats(t)


def test_the_caveats_reach_the_report_for_a_realistic_command():
    t = task("sh", "BashOperator", template_fields={"bash_command": "set -euo pipefail\ncd data\nX=1\nbash -c 'sqlcmd -S $SERVER -i load.sql'\ncat out/a.csv"})
    reasons = [c["reason"] for c in C.shell_task_caveats(t)]
    assert any("$SERVER" in r and "FAILS" in r for r in reasons) and any("relative path" in r for r in reasons) and any("`sqlcmd`" in r for r in reasons)
