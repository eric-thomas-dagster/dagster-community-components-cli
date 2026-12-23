"""An Airflow class a project's code uses only as a type (annotations, `cast(TaskInstance, ...)`) is not a dependency, so the task converts; the class itself maps to the
runtime's TaskInstance. Callables using PostgresHook / MySqlHook run on the runtime's hook shims over the connection's SQLAlchemy URL."""
import sqlite3
import sys
import textwrap
from pathlib import Path

import pytest

dg = pytest.importorskip("dagster")
HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
from test_converter_stage2a_v6 import build, finfo, graph_assets, load, values  # noqa: E402
from test_convert_ir import task  # noqa: E402

OPS = '''
from typing import cast, Callable
from airflow.models import BaseOperator, TaskInstance


class TypedOp(BaseOperator):
    def __init__(self, *, n: int = 1, **kwargs):
        super().__init__(**kwargs)
        self.n = n

    def execute(self, context):
        ti: TaskInstance = cast(TaskInstance, context["ti"])
        return self.n * 7


class UsesOp(BaseOperator):
    def execute(self, context):
        return isinstance(context["ti"], TaskInstance)
'''


def _op(tmp_path, name):
    f = tmp_path / "ops.py"
    f.write_text(OPS, encoding="utf-8")
    src = OPS[OPS.index(f"class {name}"):]
    src = src[:src.index("\n\n\nclass ")] if "\n\n\nclass " in src else src
    return {"name": name, "module": "ops", "file": str(f), "source": textwrap.dedent(src), "template_fields": []}


def test_an_airflow_class_used_only_as_a_type_is_not_a_dependency(tmp_path):
    rep, pkg = build(tmp_path, [task("o", "TypedOp", operator_class=_op(tmp_path, "TypedOp"), args={"n": 2})], "ty1")
    assert not [c for c in rep["caveats"] if c["kind"] == "stub"], rep["caveats"]
    mod = load(pkg)
    res = dg.materialize(graph_assets(mod))
    assert res.success and values(res, mod)["d1/o"] == 14


def test_isinstance_on_task_instance_runs_on_the_runtimes_task_instance(tmp_path):
    """`TaskInstance` itself is the runtime's class (what context["ti"] is), so a real use of it, not only a type, converts and keeps its meaning."""
    rep, pkg = build(tmp_path, [task("o", "UsesOp", operator_class=_op(tmp_path, "UsesOp"))], "ty2")
    assert not [c for c in rep["caveats"] if c["kind"] == "stub"], rep["caveats"]
    mod = load(pkg)
    res = dg.materialize(graph_assets(mod))
    assert res.success and values(res, mod)["d1/o"] is True


def test_a_repo_helper_that_checks_isinstance_task_instance_converts(tmp_path):
    """osm-bjk's pg_cursor.py: a helper in another project file imports TaskInstance and tests isinstance(name, TaskInstance)."""
    (tmp_path / "pg_cursor_ty.py").write_text("from airflow.models import TaskInstance\n\n\n"
                                             "def label(name: str | TaskInstance | None = None):\n"
                                             "    return f'{name.dag_id} / {name.task_id}' if isinstance(name, TaskInstance) else name\n", encoding="utf-8")
    src = "from airflow.models import BaseOperator\nfrom pg_cursor_ty import label\n\n\nclass HelperOp(BaseOperator):\n    def execute(self, context):\n        return [label(context['ti']), label('x')]\n"
    (tmp_path / "ops_h.py").write_text(src, encoding="utf-8")
    cls = {"name": "HelperOp", "module": "ops_h", "file": str(tmp_path / "ops_h.py"), "source": src[src.index("class "):], "template_fields": []}
    rep, pkg = build(tmp_path, [task("o", "HelperOp", operator_class=cls)], "ty3")
    assert not [c for c in rep["caveats"] if c["kind"] == "stub"], rep["caveats"]
    mod = load(pkg)
    res = dg.materialize(graph_assets(mod))
    assert res.success and values(res, mod)["d1/o"] == ["d1 / o", "x"]


HOOK_SRC = '''
from {mod} import {hook}


def load():
    h = {hook}({arg}="wh")
    h.run("create table if not exists t(n int)")
    h.insert_rows("t", [(1,), (2,)])
    return h.get_first("select sum(n) from t")[0]
'''


@pytest.mark.parametrize("mod,hook,arg", [
    ("airflow.providers.postgres.hooks.postgres", "PostgresHook", "postgres_conn_id"),
    ("airflow.hooks.mysql_hook", "MySqlHook", "mysql_conn_id"),
])
def test_db_hooks_in_a_callable_run_on_the_connection_url(tmp_path, monkeypatch, mod, hook, arg):
    pytest.importorskip("dagster_community_components.resources.sql_url_resource.component")
    db = tmp_path / "w.db"
    sqlite3.connect(db).close()
    monkeypatch.setenv("WH_URL", f"sqlite:///{db}")
    t = task("l", "PythonOperator", callable=finfo(tmp_path, HOOK_SRC.format(mod=mod, hook=hook, arg=arg), "load"), op_args=[], op_kwargs={})
    rep, pkg = build(tmp_path, [t], f"hk_{hook.lower()}")
    assert not [c for c in rep["caveats"] if c["kind"] == "stub"], rep["caveats"]
    mod_ = load(pkg)
    res = dg.materialize(graph_assets(mod_))
    assert res.success and values(res, mod_)["d1/l"] == 3
