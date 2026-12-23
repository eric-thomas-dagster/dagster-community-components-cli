"""The unrendered-Airflow-Jinja lint on a defs.yaml: Airflow Jinja inside `{% raw %}...{% endraw %}` survives Dagster's load-time render and is rendered later by a step that sets
`render_template: true` (registry task_graph_job, 0.10.274), so it passes there. The shapes follow the bench9slim rewrites (literal_wrapper_example, example_python_operator,
example_bash_decorator). Without `render_template: true` the braces stay literal: that passes only for text the source DAG wrapped in `literal(...)`."""
import sys
import textwrap
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import accept_rewrite as A  # noqa: E402


def lint(yaml_text: str, literals=frozenset()) -> list[str]:
    return A.lint_worker_output({"defs/d/defs.yaml": textwrap.dedent(yaml_text)}, literals)


HEAD = '''
type: dagster_community_components.TaskGraphJobComponent
attributes:
  job_name: d
  steps:
'''


def test_raw_block_in_a_rendered_step_passes():
    assert lint(HEAD + '''
    - id: print_ds
      python_callable: mod:print_ds
      render_template: true
      op_kwargs:
        ds: "{% raw %}{{ ds }}{% endraw %}"
        day: "{% raw %}{{ dag_run.logical_date.strftime('%A').lower() }}{% endraw %}"
''') == []


def test_raw_block_inherits_render_template_from_an_enclosing_mapping():
    assert lint('''
type: dagster_community_components.TaskGraphJobComponent
attributes:
  job_name: d
  render_template: true
  steps:
    - id: a
      command: "{% raw %}echo {{ ts }}{% endraw %}"
''') == []


def test_raw_block_without_render_template_is_flagged():
    hits = lint(HEAD + '''
    - id: a
      command: "{% raw %}echo {{ ds }}{% endraw %}"
''')
    assert len(hits) == 1 and "render_template: true" in hits[0] and "{{ ds }}" in hits[0]


def test_render_template_false_overrides_an_enclosing_true():
    hits = lint('''
attributes:
  render_template: true
  steps:
    - id: a
      render_template: false
      command: "{% raw %}echo {{ ds }}{% endraw %}"
''')
    assert len(hits) == 1


def test_literal_text_in_an_unrendered_step_passes():
    # literal_wrapper_example: the DAG wraps the template in literal(...) so Airflow prints the braces
    assert lint(HEAD + '''
    - id: literal
      render_template: false
      command: "{% raw %}echo {{ params.the_best_number }}{% endraw %}"
''', literals=frozenset({"{{ params.the_best_number }}"})) == []


def test_jinja_outside_raw_is_still_flagged_even_in_a_rendered_step():
    hits = lint(HEAD + '''
    - id: a
      render_template: true
      command: "echo {{ ds }}"
''')
    assert len(hits) == 1 and "unrendered Airflow Jinja" in hits[0]


def test_raw_block_in_a_comment_is_ignored():
    assert lint(HEAD + '''
    # was: echo {% raw %}{{ ds }}{% endraw %}
    - id: a
      command: "echo hi"
''') == []
