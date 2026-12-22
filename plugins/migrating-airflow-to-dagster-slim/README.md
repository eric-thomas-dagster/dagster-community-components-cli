# Airflow to Dagster migration (slim)

A skill that helps Claude migrate Apache Airflow DAGs (Airflow 2.x and 3.x, including MWAA, Cloud Composer and Astronomer) to Dagster. It works one DAG at a time: Claude reads the DAG file as text, writes a short fact sheet (the spec), rewrites the DAG as Dagster assets, components, schedules and sensors, and checks the result against ten acceptance checks before calling a DAG done. Every Airflow task gets an explicit outcome, and every behaviour that changes is written down.

This is the slim, markdown-only edition of the migration skill from Eric's component library. The full edition, with a converter and test harnesses, lives in `skills/migrating-airflow-to-dagster/` of the same repository.

## Install

In Claude Code:

```
/plugin install migrating-airflow-to-dagster-slim --marketplace eric-thomas-dagster/dagster-community-components-cli
```

Or upload the `skills/migrating-airflow-to-dagster-slim/` folder as a skill on claude.ai.

The skill checks every Dagster API against the `dagster-expert` skill, which ships in Dagster's own `dagster` plugin:

```
/plugin marketplace add dagster-io/skills
/plugin install dagster@dagster
```

If you have the older `dagster-expert` plugin installed, uninstall it (`/plugin uninstall dagster-expert`): it is now a stub with no Dagster guidance, and with both installed the stub may load instead.

## What it contains

- `skills/migrating-airflow-to-dagster-slim/SKILL.md`: the workflow, hard rules and acceptance checks.
- `skills/migrating-airflow-to-dagster-slim/references/mapping.md`: what each Airflow construct becomes in Dagster.
- `skills/migrating-airflow-to-dagster-slim/references/control-flow.md`: patterns for branching, skips, trigger rules, dynamic mapping, sensors, callbacks, pools and templating.

## What it runs, sends and needs

The plugin ships only markdown: no scripts, hooks, MCP servers or binaries. Following the skill, Claude runs ordinary developer commands in your own project with your approval: `uvx create-dagster` and `uv add` (which download packages from PyPI), `dg check defs`, `dg list defs` and `pytest`. It never executes the Airflow DAG files, needs no environment variables, API keys or credentials, collects no data and sends nothing to any server. The skill forbids running converted code against production without your explicit approval of the exact target.

It works best in Claude Code or another agent with a shell; on claude.ai it can plan a migration and draft code, but cannot run the checks.

## Example prompts

- "Migrate the DAG in `dags/orders_daily.py` to Dagster."
- "Assess what it would take to move our Airflow project in `airflow/` to Dagster, and which DAGs to do first."
- "What does a `BranchPythonOperator` with a `none_failed_min_one_success` join become in Dagster?"

## License

MIT, see `LICENSE`.
