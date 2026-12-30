"""Control-flow semantics of the generated runtime against SSIS's rules: precedence constraints (Success / Failure / Completion, expressions,
AND / OR), MaximumErrorCount, disabled tasks, event handlers that bubble and stop on Propagate, loops, Execute SQL against SQLite."""
import pytest
import sqlalchemy as sa

from ssis_to_dagster.runtime import (FAILURE, COMPLETION, Ctx, SsisCaveat, SsisError, constraint, enum_files, enum_rows, exec_sql, for_loop,
                                     foreach, run_flow, run_package, split_batches, step)


def mk(**vars):
    return Ctx("P", [(f"User::{k}", v, None) for k, v in vars.items()], {}, {"DB": {"kind": "OLEDB"}}, log=lambda *a: None)


def ok(trace, name):
    return lambda ctx: trace.append(name)


def boom(trace, name, exc=SsisError):
    def f(ctx):
        trace.append(name)
        raise exc(f"{name} failed")
    return f


def test_success_failure_completion_paths():
    t = []
    st = run_flow(mk(), "C", [step("A", boom(t, "A")), step("OnFail", ok(t, "OnFail")), step("OnOk", ok(t, "OnOk")), step("Always", ok(t, "Always"))],
                  [constraint("A", "OnFail", value=FAILURE), constraint("A", "OnOk"), constraint("A", "Always", value=COMPLETION)], max_errors=2)
    assert t == ["A", "OnFail", "Always"] and st["OnOk"] == "NotRun"


def test_failure_handled_by_a_constraint_still_counts_against_maximum_error_count():
    t = []
    with pytest.raises(SsisError, match="A failed"):
        run_flow(mk(), "C", [step("A", boom(t, "A")), step("Cleanup", ok(t, "Cleanup"))], [constraint("A", "Cleanup", value=FAILURE)], max_errors=1)
    assert t == ["A", "Cleanup"]                # the failure path ran, then the container failed (SSIS's rule)


def test_not_run_propagates_and_or_constraints_need_one():
    t = []
    st = run_flow(mk(), "C", [step("A", ok(t, "A")), step("B", ok(t, "B")), step("C", ok(t, "C")), step("D", ok(t, "D"))],
                  [constraint("A", "B", value=FAILURE), constraint("B", "C"), constraint("A", "D", logical_and=False), constraint("B", "D", logical_and=False)])
    assert t == ["A", "D"] and st["B"] == st["C"] == "NotRun"


def test_expression_constraints():
    t = []
    c = mk(N=0)
    run_flow(c, "C", [step("A", ok(t, "A")), step("IfMore", ok(t, "IfMore")), step("ExprOnly", ok(t, "ExprOnly"))],
             [constraint("A", "IfMore", eval_op=3, expr=lambda ctx: ctx.v("User::N") > 0), constraint("A", "ExprOnly", eval_op=1, expr=lambda ctx: True)])
    assert t == ["A", "ExprOnly"]
    with pytest.raises(SsisError, match="NULL"):
        run_flow(mk(), "C", [step("A", ok(t, "A")), step("B", ok(t, "B"))], [constraint("A", "B", eval_op=1, expr=lambda ctx: None)])


def test_disabled_task_is_skipped_and_counts_as_success():
    t = []
    run_flow(mk(), "C", [step("A", boom(t, "A"), disabled=True), step("B", ok(t, "B"))], [constraint("A", "B")])
    assert t == ["B"]


def test_events_bubble_to_every_container_until_propagate_is_false():
    t = []
    pkg_handlers = {"OnError": lambda ctx: t.append(("pkg OnError", ctx.v("System::SourceName"))),
                    "OnPreExecute": lambda ctx: t.append(("pkg OnPre", ctx.v("System::SourceName")))}
    seq_handlers = {"OnError": lambda ctx: (t.append(("seq OnError", ctx.v("System::SourceName"))), ctx.set("System::Propagate", False))}

    def seq(ctx):
        run_flow(ctx, "Seq", [step("Task", boom(t, "Task"))], [])

    with pytest.raises(SsisError):
        run_package(mk(), lambda ctx: run_flow(ctx, "P", [step("Seq", seq, handlers=seq_handlers)], []), pkg_handlers)
    errors = [e for e in t if isinstance(e, tuple) and "OnError" in e[0]]
    # the task's error, then the sequence's own failure, stop at the sequence's handler (Propagate = False); only the package's failure reaches
    # the package handler
    assert errors == [("seq OnError", "Task"), ("seq OnError", "Seq"), ("pkg OnError", "P")]
    assert ("pkg OnPre", "Task") in t        # OnPreExecute of an inner task reaches the package handler


def test_a_stub_stops_the_run_at_once():
    t = []
    with pytest.raises(SsisCaveat):
        run_flow(mk(), "C", [step("Stub", boom(t, "Stub", SsisCaveat)), step("After", ok(t, "After"))], [constraint("Stub", "After", value=COMPLETION)], 5)
    assert t == ["Stub"]


def test_for_loop_and_foreach():
    c = mk(I=0, Sum=0, F="")
    for_loop(c, "L", lambda ctx: ctx.set("I", 1), lambda ctx: ctx.v("I") <= 3, lambda ctx: ctx.set("I", ctx.v("I") + 1),
             lambda ctx: ctx.set("Sum", ctx.v("Sum") + ctx.v("I")))
    assert c.v("Sum") == 6
    seen = []
    foreach(c, "E", enum_rows([{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]), [(1, "User::F")], lambda ctx: seen.append(ctx.v("F")))
    assert seen == ["x", "y"]


def test_enum_files(tmp_path):
    for n in ("b.csv", "a.csv", "c.txt"):
        (tmp_path / n).write_text("x", encoding="utf-8")
    assert enum_files(None, str(tmp_path), "*.csv", 1) == ["a.csv", "b.csv"]
    assert enum_files(None, str(tmp_path), "*.csv", 2) == ["a", "b"]


def test_exec_sql_single_row_full_and_parameters(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'db.sqlite').as_posix()}"
    with sa.create_engine(url).begin() as cx:
        cx.execute(sa.text("CREATE TABLE t (k INTEGER, v TEXT)"))
        cx.execute(sa.text("INSERT INTO t VALUES (1, 'a'), (2, 'b'), (3, '?')"))
    monkeypatch.setenv("SSIS_CONN_DB", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    c = mk(K=2, V="", Rows=None, N=0)
    exec_sql(c, "one", "DB", "SELECT v FROM t WHERE k = ?", params=[("0", "User::K")], result_type="SingleRow", results=[("0", "User::V")])
    assert c.v("V") == "b"
    exec_sql(c, "all", "DB", "SELECT k, v FROM t WHERE v <> '?' ORDER BY k", result_type="Full", results=[("0", "User::Rows")])
    assert enum_rows(c.v("Rows")) == [[1, "a"], [2, "b"]]
    exec_sql(c, "count", "DB", "SELECT COUNT(*) AS n FROM t", result_type="SingleRow", results=[("n", "User::N")])
    assert c.v("N") == 3
    c.close()


def test_split_batches_on_go():
    assert [b.strip() for b in split_batches("SELECT 1\nGO\nSELECT 2\n")] == ["SELECT 1", "SELECT 2"]
    assert split_batches("SELECT 'GO'") == ["SELECT 'GO'"]


def test_exec_sql_commits_each_batch_as_it_ends(tmp_path, monkeypatch):
    """Without a transaction SSIS keeps what the batches before a failing one wrote."""
    url = f"sqlite:///{(tmp_path / 'b.db').as_posix()}"
    monkeypatch.setenv("SSIS_CONN_DB", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    with pytest.raises(Exception, match="nowhere"):
        exec_sql(mk(), "T", "DB", "CREATE TABLE t (a INT)\nGO\nINSERT INTO t VALUES (1)\nGO\nINSERT INTO nowhere VALUES (1)")
    with sa.create_engine(url).connect() as c:
        assert c.execute(sa.text("SELECT a FROM t")).fetchall() == [(1,)]


def test_execute_process_reads_and_writes_its_variables(monkeypatch):
    import sys

    from ssis_to_dagster.runtime import exec_process
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    ctx = mk(In="abc", Out="", Err="")
    exec_process(ctx, "P", sys.executable, "-m base64 -e -", stdin="User::In", stdout="User::Out", stderr="User::Err")
    assert ctx.v("User::Out").strip() == "YWJj" and ctx.v("User::Err") == ""


@pytest.mark.parametrize("short_rows", [True, False])
def test_a_flat_file_row_that_ends_early(tmp_path, monkeypatch, short_rows):
    from ssis_to_dagster.runtime import _df_flat_source
    f = tmp_path / "f.csv"
    f.write_bytes(b"a,b,c\r\n1,2,3\r\n4\r\n")
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    monkeypatch.setenv("SSIS_FILE_F", str(f))
    ctx = Ctx("P", [], {}, {"F": {"kind": "FLATFILE"}}, log=lambda *a: None)
    comp = {"name": "Src", "conn": "F", "file_columns": [{"name": n, "delimiter": ","} for n in "abc"], "header": True, "codepage": 1252, "retain_nulls": True,
            "columns": [(n, n, "wstr", 10, 0) for n in "abc"], "output": "Out", "short_rows": short_rows}
    if short_rows:
        out = _df_flat_source(ctx, "T", comp, {})["Out"]
        assert out["a"].tolist() == ["1", "4"] and out["b"].isna().tolist() == [False, True] and out["c"].isna().tolist() == [False, True]
    else:
        with pytest.raises(SsisError, match="1 column"):
            _df_flat_source(ctx, "T", comp, {})
