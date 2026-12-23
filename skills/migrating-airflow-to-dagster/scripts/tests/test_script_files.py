"""Scripts a BashOperator command runs by path: copied into the package under refusal rules; template files read from template_searchpath (airflow_ir) refuse `..` and escaping links."""
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
import script_files as SF  # noqa: E402
import shell_check as SH  # noqa: E402
import pytest  # noqa: E402


def test_script_refs_find_relative_scripts_only():
    assert SH.script_refs("./load.sh --x && bash run.sh a && source env.sh && python3 -c 'x' && /opt/abs.sh && scripts/go.sh") == ["./load.sh", "run.sh", "env.sh", "scripts/go.sh"]
    assert SH.script_refs("bash -c 'echo hi'") == []
    assert SH.script_refs("echo $X") == []


def test_safe_resolve_rules(tmp_path):
    root = tmp_path / "dags"
    (root / "sub").mkdir(parents=True)
    (root / "a.sh").write_text("echo a\n", encoding="utf-8")
    (root / "sub" / "b.sh").write_text("echo b\n", encoding="utf-8")
    outside = tmp_path / "secret.sh"
    outside.write_text("echo secret\n", encoding="utf-8")
    os.symlink(outside, root / "link.sh")
    os.symlink(root / "a.sh", root / "inside.sh")
    assert SF.safe_resolve(root, "a.sh")[0] == (root / "a.sh").resolve()
    assert SF.safe_resolve(root, "./sub/b.sh")[0] is not None
    assert SF.safe_resolve(root, "inside.sh")[0] is not None                         # a link that stays inside the folder
    assert SF.safe_resolve(root, "../secret.sh") == (None, "a `..` segment")
    assert SF.safe_resolve(root, "sub/../a.sh")[1] == "a `..` segment"
    assert SF.safe_resolve(root, "/etc/passwd")[1] == "an absolute or malformed path"
    assert SF.safe_resolve(root, "link.sh") == (None, "a symbolic link that leaves the folder")
    assert SF.safe_resolve(root, "sub")[1] == "not a regular file"
    assert SF.safe_resolve(root, "nope.sh")[1] == "not found"
    (root / "big.sh").write_text("x" * (SF.MAX_BYTES + 1), encoding="utf-8")
    assert "larger" in SF.safe_resolve(root, "big.sh")[1]


def test_copy_scripts_copies_found_and_refused_scripts_are_named(tmp_path):
    dags, tpl, pkg = tmp_path / "dags", tmp_path / "tpl", tmp_path / "pkg"
    (dags).mkdir()
    (tpl / "bin").mkdir(parents=True)
    pkg.mkdir()
    (tpl / "bin" / "load.sh").write_text("echo {{ ds }}\n", encoding="utf-8")
    (tmp_path / "evil.sh").write_text("echo evil\n", encoding="utf-8")
    os.symlink(tmp_path / "evil.sh", dags / "evil.sh")
    dag = {"dag_id": "d", "file": "d.py", "template_searchpath": [str(tpl)], "tasks": [
        {"task_id": "a", "type": "BashOperator", "template_fields": {"bash_command": "bin/load.sh now"}},
        {"task_id": "b", "type": "BashOperator", "template_fields": {"bash_command": "bash evil.sh"}},
        {"task_id": "c", "type": "BashOperator", "template_fields": {"bash_command": "bash ../escape.sh"}},
        {"task_id": "s", "type": "SSHOperator", "args": {"command": "./remote.sh"}}]}
    cav, copied = SF.copy_scripts(dag, [str(dags)], pkg)
    assert copied == {"a": "scripts/bin/load.sh"} and (pkg / "scripts" / "bin" / "load.sh").read_text(encoding="utf-8") == "echo {{ ds }}\n"
    by = {c["task"]: c["reason"] for c in cav}
    assert "copied unchanged" in by["a"] and "Jinja that nothing renders" in by["a"]
    assert "not copied into the project (a symbolic link that leaves the folder)" in by["b"] and "`..` segment" in by["c"]
    assert "s" not in by and not (pkg / "scripts" / "evil.sh").exists()


def test_jinja_statement_caveat_for_a_template_file_command():
    dag = {"tasks": [{"task_id": "a", "type": "BashOperator", "template_files": {"bash_command": "{% if params.x %}echo x{% endif %}"}, "template_fields": {}},
                     {"task_id": "b", "type": "BashOperator", "template_files": {"bash_command": "echo {{ ds }}"}, "template_fields": {}}]}
    assert [c["task"] for c in SF.jinja_statement_caveats(dag)] == ["a"]


def test_airflow_ir_template_path_refuses_dotdot_and_escaping_links(tmp_path):
    py = os.environ.get("EVAL_AIRFLOW_PYTHON")
    if not py:
        pytest.skip("EVAL_AIRFLOW_PYTHON (an environment with Airflow) is not set")
    root = tmp_path / "root"
    root.mkdir()
    (root / "q.sql").write_text("select 1", encoding="utf-8")
    (tmp_path / "out.sql").write_text("select secret", encoding="utf-8")
    os.symlink(tmp_path / "out.sql", root / "l.sql")
    code = ("import sys, json; sys.path.insert(0, sys.argv[1]); import airflow_ir as AI; r = sys.argv[2]; "
            "print(json.dumps([AI._template_path(r, n) for n in ('q.sql', '../out.sql', 'l.sql', '/etc/passwd', 'missing.sql')]))")
    out = subprocess.run([py, "-I", "-c", code, str(HERE.parent), str(root)], capture_output=True, text=True, check=True, encoding="utf-8").stdout
    assert json.loads(out) == [str(root / "q.sql"), None, None, None, None]


def test_convert_ir_cli_copies_scripts_reports_import_failures_and_honours_provided_tools(tmp_path):
    from test_convert_ir import dag, task
    dags = tmp_path / "dags"
    dags.mkdir()
    (dags / "run.sh").write_text("echo run\n", encoding="utf-8")
    (dags / "broken.py").write_text("from airflow import DAG\nfrom airflow.operators.bash import BashOperator\nimport nothere\nwith DAG('bd') as d:\n    BashOperator(task_id='x', bash_command='echo')\n", encoding="utf-8")
    d = dag([task("a", "BashOperator", template_fields={"bash_command": "bash run.sh && aws s3 ls"})], kind="once")
    d["file"] = "d1.py"
    ir = {"airflow_version": "2.10.5", "dags": [d], "source_roots": [str(dags)], "import_errors": {"broken.py": "ModuleNotFoundError: nothere"}}
    (tmp_path / "ir.json").write_text(json.dumps(ir), encoding="utf-8")
    defs = tmp_path / "proj" / "src" / "pkg" / "defs"
    defs.mkdir(parents=True)

    def run(*extra):
        r = subprocess.run([sys.executable, str(HERE.parent / "convert_ir.py"), str(tmp_path / "ir.json"), "--out-dir", str(defs), "--report", str(tmp_path / "r.json"), "--no-smoke-import", *extra],
                           capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == 0, r.stderr[-800:]
        return json.loads((tmp_path / "r.json").read_text(encoding="utf-8")), r.stderr
    rep, err = run()
    e = rep["dags"]["d1"]
    assert e["scripts_copied"] == {"a": "scripts/run.sh"} and (defs.parent / "scripts" / "run.sh").exists()
    reasons = " | ".join(c["reason"] for c in e["caveats"])
    assert "`aws`" in reasons and "copied unchanged to `scripts/run.sh`" in reasons
    assert rep["import_failed"][0]["route"] == "spec-rewrite" and rep["import_failed"][0]["operators"] == {"BashOperator": 1} and "did not import" in err
    rep2, _ = run("--provided-tools", "aws")
    assert "`aws`" not in " | ".join(c["reason"] for c in rep2["dags"]["d1"]["caveats"])
