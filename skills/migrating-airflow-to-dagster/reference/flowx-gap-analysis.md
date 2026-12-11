# Gap analysis: this skill vs Databricks flowx (December 2026)

**flowx** (https://github.com/databricks-solutions/flowx, Apache-2.0, in the `databricks-solutions` org; docs at https://databricks-solutions.github.io/flowx/) converts Apache Airflow DAGs and Azure Data Factory pipelines to Databricks Lakeflow Jobs, packaged as Declarative Automation Bundles (`databricks.yml`, `resources/jobs/*.yml`, notebooks). It ships as agent skills, a Claude Code plugin, and an MCP server that can run as a Databricks App. The repos and docs don't say whether Databricks officially supports it. It is young and active (about 170 commits).

Its Airflow coverage table is at https://github.com/databricks-solutions/flowx/blob/main/skills/flowx-convert/sources/airflow-coverage.md. The claims below come from its public README, docs and coverage table, read in December 2026. Nothing was installed or run. Earlier passes adopted several flowx ideas (own implementations, credited in `README.md` and `converter-triage.md` passes 22 and 25).

## How the two approaches differ

| | flowx | this skill |
|---|---|---|
| Target | Databricks Lakeflow Jobs (DAB YAML + notebooks) | Dagster assets, components, schedules, sensors; registry components first |
| Reading the DAGs | static `ast` walk only; "anything the static walk can't see, it can't convert" | static `ast` by default (`static_ir.py`); an **opt-in** guarded execution path (`airflow_ir.py --execute`, `exec_guard.py`) for factories and runtime-built DAGs |
| Translation | deterministic translators, then an LLM "agentic" fix of single-task leaf gaps | deterministic converter (`convert_ir.py`), then a spec-driven rewrite route for whole DAGs with nine acceptance gates (`accept_rewrite.py`) |
| Running anything | never runs the source DAGs or the output; validation is `databricks bundle validate` | **runs, on a safe ladder** (`safe-validation.md`): static load with inert placeholders, generated tests and stand-in parity with the network blocked, then opt-in staging runs and read-only output comparison behind a production guard |
| Loud failure | unsupported construct becomes a placeholder notebook that raises `NotImplementedError` | same principle (`AIRFLOW-CAVEAT` stubs, hard rules 1 and 2), plus every unit in a manifest that must end `complete` or `deferred (reason)` |

## What flowx does that this skill does not (or did not)

| flowx | Status here |
|---|---|
| ADF as a second source, one shared Pipeline IR | not in scope (Airflow only) |
| MCP server / Databricks App delivery, Genie Code | not in scope; this skill runs in Claude Code with `dg` |
| `DatabricksNotebookOperator`, `DatabricksSql*`, `DatabricksCopyInto` converted | **closed in this change** for Notebook, Task and SQL operators, on registry `databricks_jobs_resource` / `databricks_sql_resource` (`reference/databricks.md`). `DatabricksCopyIntoOperator` and the Databricks sensors are reported stubs with the target named |
| Named Databricks arguments (`notebook_task=`, `new_cluster=`, ...) merged into the run body | **closed** (the static path used to submit an empty body); `databricks_conn_id` from `default_args` is applied as Airflow does (`static_ir.conn_defaults`) |
| `.expand()` over a literal list read statically | already read; **widened**: a mapped call passed as another task's argument (`combine(fetch.expand(x=LIST))`) is now followed, where it used to fall back to execution |
| File and table sensors become Lakeflow `file_arrival` / `table_update` **triggers** (not polling) | gap: the converter's sensors poll inside the run (a step); `@dg.sensor` and `AutomationCondition` forms are opt-in idioms (`conversion.md`, "Opt-in idiom options"); the rewrite route writes real sensors (`rewrite-patterns/sensors.md`). Follow-up |
| Native backfill parameter (`{{backfill.iso_datetime}}`) and interval macros computed by a generated first task | partly: macros are rebuilt from run tags; `catchup=True` is a **degraded caveat** by default, with `--mapping partitions` / `partitions.md` for partitioned backfills. Making partitions the default for catchup DAGs is a follow-up |
| Per-pipeline complexity report (`profile_report.csv`) and `inventory.json` coverage counts | equivalent: `inventory.py` (MECH / JUDG / REDESIGN per unit), `plan.py` (pattern, complexity bucket, wave, effort), `report.json` (converted / stub / degraded per task) |
| Reconciliation audit that blocks output on unexplained loss | equivalent: `reconcile.py` against Airflow's own view, `status.py summary` exits nonzero on any unit not `complete` or `deferred` |
| Multiple bundle layouts and ordered deploy | not applicable (Dagster code locations; `dg` deploy) |

## What this skill does that flowx does not

- **Runs and compares, safely.** flowx has no way to execute a migrated job and compare it with the original. Here: generated pytest per DAG, the stand-in parity harness (task states, values, calls and commands), and now level-2 staging runs and level-3 read-only output comparison (`compare_outputs.py`). All sit behind `prod_guard.py`, which refuses production and unknown targets unless the user confirms that exact target.
- **Constructs flowx leaves as placeholders or does not address:** pools (`pool=` and concurrency limits), `on_failure_callback` and other callbacks (hooks and run-status sensors), SLAs (`af_sla_check`), runtime branching (`BranchPythonOperator`, `@task.branch`, short-circuit), all trigger rules, `ExternalTaskSensor` (some shapes), `@task_group`, mapped task groups, setup/teardown, Datasets/Assets without Databricks table metadata, Connections (resources by name, never values), Variables (`AIRFLOW_VAR_*`), and DAG factories through the guarded execution path.
- **Components first.** Service-calling operators use registry components even in generated Python (`--service-calls registry`, new). Shell, Python, container, dbt (Cosmos) and Soda tasks become asset components with `--output components`. When a component is missing something the converter needs, the component gets fixed (dagster-component-templates e7ef1e9 added the remaining RunNow fields, workspace-URL hostnames and `execute()` to the Databricks resources).
- **Incremental tiers:** observe and bridge with Airlift before a native rewrite, so Airflow stays authoritative until parity is shown.
- **Measured claims:** corpus measurements (static-vs-runtime agreement, converter pass rates with denominators) in `converter-triage.md`.

## Open gaps (follow-ups)

1. Sensors as Dagster sensors or automation conditions by default, not in-run polls.
2. `catchup=True` DAGs converted to partitioned assets with a backfill plan by default.
3. `--output components` refuses a whole DAG when any task has a pool, callback, retry policy, XCom input or a DAG-level caveat. Those DAGs stay Python, and the report does not yet say why. The Python output now calls registry resources for service operators, which narrows the gap.
4. `DatabricksWorkflowTaskGroup` as one job (bundle) or Pipes calls on a shared cluster, instead of a stub.
5. Switch the Databricks SQL plan to `databricks_sql_resource.execute()`, and RunNow to the new fields, once a dagster-community-components PyPI release includes e7ef1e9; then raise `VERIFIED_IN` in `registry_map.py`.
