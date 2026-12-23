"""The unrendered-Airflow-Jinja lint exempts a template the same module renders with jinja2 at run time (the skill's "Templated bash commands": keep the @task.bash / BashOperator template as
written and render it with jinja2), and only that: a module that imports jinja2 but never renders the string is still flagged. The snippets follow the shapes of real bench8slim rewrites
(example_bash_decorator, example_bash_operator, example_dag). Also: the decision-record gate takes detail after the verdict
(`- custom operators: preserved: <detail>`, the slim skill 1.3.7 example) and still fails a line with no verdict."""
import sys
import textwrap
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import accept_rewrite as A  # noqa: E402


def lint(src: str) -> list[str]:
    return A.lint_worker_output({"defs/mod.py": textwrap.dedent(src)})


# example_dag shape: a module-level template passed to a helper that calls env.from_string on its parameter
EXAMPLE_DAG = '''
import textwrap
import jinja2

templated_command = textwrap.dedent(
    """
{% for i in range(5) %}
    echo "{{ ds }}"
    echo "{{ macros.ds_add(ds, 7)}}"
{% endfor %}
"""
)


def render_command(template: str, ds: str) -> str:
    env = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    return env.from_string(template).render(ds=ds)


def templated(params=None):
    return run_bash(render_command(templated_command, "2024-01-01"))
'''

# example_bash_operator shape: module constants (a string and a dict of env templates) rendered through a BashOperator-like helper, env values via a comprehension
EXAMPLE_BASH_OPERATOR = '''
import jinja2

RUNME_COMMAND = 'echo "{{ task_instance_key_str }}" && sleep 1'
SHOW_ENV = {
    "DAG_FOLDER": "{{ ti.xcom_pull(task_ids='describe', key='dag_folder') }}",
}


def render(template: str, ctx: dict) -> str:
    return jinja2.Environment(undefined=jinja2.StrictUndefined).from_string(template).render(**ctx)


def run_bash_operator(context, task_id, bash_command, env=None):
    ctx = {"ti": None}
    command = render(bash_command, ctx)
    if env is not None:
        rendered_env = {k: render(v, ctx) for k, v in env.items()}
    return command


def runme(context):
    return run_bash_operator(context, "runme", RUNME_COMMAND)


def show(context):
    return run_bash_operator(context, "show", "echo", env=SHOW_ENV)
'''

# example_bash_decorator shape: a module-level Environment, a recursive _render, and keyword arguments (dict values) passed two calls deep
EXAMPLE_BASH_DECORATOR = '''
import jinja2

_JINJA = jinja2.Environment(undefined=jinja2.StrictUndefined, keep_trailing_newline=True)


def _render(value, context):
    if isinstance(value, str):
        return _JINJA.from_string(value).render(**context)
    if isinstance(value, dict):
        return {k: _render(v, context) for k, v in value.items()}
    return value


def _run_bash_task(fn, task_id, *, params=None, env=None, op_kwargs=None):
    context = {}
    kwargs = _render(dict(op_kwargs or {}), context)
    command = _render(fn(**kwargs), context)
    rendered_env = _render(env, context) if env is not None else None
    return command, rendered_env


def sleep_in_step(params=None):
    return _run_bash_task(sleep_in, "sleep_in", params=params, op_kwargs={"day": "{{ dag_run.logical_date.strftime('%A').lower() }}"})


def make_dirs_step(params=None):
    return _run_bash_task(make_dirs, "make_dirs", params=params, env={"BASE_DIR": "{{ dag_run.logical_date.strftime('%Y/%m/%d') }}"})
'''


def test_example_dag_shape_passes():
    assert lint(EXAMPLE_DAG) == []


def test_example_bash_operator_shape_passes():
    assert lint(EXAMPLE_BASH_OPERATOR) == []


def test_example_bash_decorator_shape_passes():
    assert lint(EXAMPLE_BASH_DECORATOR) == []


def test_direct_template_and_from_import_alias_pass():
    assert lint('''
        from jinja2 import Template as T, Environment
        a = T("echo {{ ds }}").render(ds="x")
        b = Environment().from_string("echo {{ params.x }}").render(params={})
    ''') == []
    assert lint('''
        import jinja2 as j2
        CMD = "echo {{ ds_nodash }}"
        out = j2.Template(CMD).render(ds_nodash="x")
    ''') == []


def test_imports_jinja2_but_never_renders_the_string_is_flagged():
    hits = lint('''
        import subprocess
        import jinja2

        CMD = "echo {{ ds }}"
        OTHER = "echo {{ params.name }}"


        def render(template, ctx):
            return jinja2.Environment().from_string(template).render(**ctx)


        def run(ctx):
            render(OTHER, ctx)
            subprocess.run(["bash", "-c", CMD], check=True)
    ''')
    assert len(hits) == 1 and "unrendered Airflow Jinja" in hits[0] and "{{ ds }}" in hits[0]


def test_non_rendered_parameter_of_a_renderer_is_flagged():
    # render() renders `template` only: a string passed as its context argument is not rendered
    hits = lint('''
        import jinja2


        def render(template, label):
            print(label)
            return jinja2.Template(template).render()


        render("echo hi", "{{ ds }}")
    ''')
    assert len(hits) == 1 and "{{ ds }}" in hits[0]


def test_without_jinja2_import_still_flagged():
    hits = lint('''
        class Env:
            def from_string(self, s):
                return s

        Env().from_string("echo {{ ds }}")
    ''')
    assert len(hits) == 1


# ---- decision record: the verdict comes first; detail after `preserved` is accepted (the slim skill's 1.3.7 example) ------------------------------------------
import rewrite_patterns as RP  # noqa: E402

CUSTOM_OP_SPEC = {"dag_id": "d", "tasks": [], "custom_operators": [{"class": "MyOperator", "source": "class MyOperator(BaseOperator): ..."}]}


@pytest.mark.parametrize("line", [
    "- custom operators: preserved",
    "- custom operators: preserved: MyOperator copied without its Airflow base class; execute body kept",
    "- custom operators: preserved (MyOperator copied without its Airflow base class; execute body kept)",
    "- custom operators: not preserved: the metadata-database read is replaced by an env var",
    "- custom operators: fallback to plain Python: execute body called as a function",
])
def test_custom_operators_line_with_verdict_passes(line):
    assert "custom operators" in RP.flagged(CUSTOM_OP_SPEC)
    ok, detail, _ = RP.check_record(CUSTOM_OP_SPEC, f"Decision record:\n{line}\n")
    assert ok, detail


@pytest.mark.parametrize("line", [
    "- custom operators: MyBasicMathOperator is copied into the module",   # the bench8slim failure: no verdict
    "- custom operators:",
    "- custom operators: not preserved:",                                     # a loss needs a reason
])
def test_custom_operators_line_without_verdict_fails(line):
    ok, detail, _ = RP.check_record(CUSTOM_OP_SPEC, f"Decision record:\n{line}\n")
    assert not ok, detail
