# Slim skill against the full skill: rewrite benchmark (2026-12-22)

Arm **C (full)**: the `migrating-airflow-to-dagster` kit. It gives the spec, the full prompt, an Airflow baseline, the converter's output as a reference, and the tools: `accept_rewrite.py` (10 gates) and `compare_behavior.py`.
Arm **S (slim)**: only the DAG source and the markdown-only `migrating-airflow-to-dagster-slim` skill (`plugins/migrating-airflow-to-dagster-slim/`). It has no baseline, no tools and no converter output.

Both arms read `dagster-expert` (from Dagster's `dagster` plugin) and the `dagster-community-components` skill.

**Setup**
- **DAGs:** 20, sampled with `eval_sample.py`, seed 20261222: bash 4, branching 5, mapping 4, python 5, sensor 2.
- **Workers:** one fresh worker per DAG per arm. None had seen the skill's internals (`eval_kit.py check` passed on both runs).
- **Scoring:** both arms were scored afterwards in the same way: `eval_gates.py --execute` and `eval_behavior.py batch --execute`. Behaviour was compared against real Airflow 2.10.5 / 3.x in WSL, with no network and no credentials.

## Result

- **Either acceptable form: tied.** Strict, with declared differences, or matching a by-design failure: 17/19 for both arms.
- **Strictly equivalent:** full 12/19, slim 10/19. Exact McNemar p = 0.625; the paired difference is +11 points (95% CI -9 to +28). On this sample the gap is not significant.
- **Tokens:** slim used 6% fewer per DAG (153k mean against 163k on the 19 paired DAGs).
- **Time:** slim took less wall time per DAG (median 4.4 min against 6.1 min).
- **Acceptance gates:** full 20/20, slim 15/20.
  - 3 of the slim failures are format only: the decision record lacked an `xcom` or `task groups` line. The slim skill does not ask for that format.
  - 1 is `example_branch_python_operator_decorator`, whose Airflow baseline fails, so it is not comparable.
  - 1 is real: `toy_custom_names_dynamic_tasks_taskflow` has the task state of `get_fruits` hidden inside a graph asset. It is the one DAG where only slim is `different`.
- **Discordant DAGs:**
  - Full only: `dag_test_example` (full `different`, slim `equivalent`).
  - Slim only: `toy_custom_names_dynamic_tasks_taskflow` (above).
  - Both `different`: `2_4_example_toy_dag_map_function`.
  - Strict for full but "with differences" for slim: `example_short_circuit_decorator`, `downstream_datasets_taskflow_toy`, `example_weekday_branch_operator`. `example_short_circuit_decorator` comes from the registry `conditional_asset`, which stores `{"passed": bool}`, not the callable's value.

**Reading:** the slim skill reaches the same rate of acceptable rewrites as the full kit at lower cost. The full kit's tools add strictness; most of that shows up as fewer declared differences.

## Caveats

- **Small sample:** read the intervals, not the point estimates.
- **The converter route did not run in this measurement.** `eval_behavior.py` loads `pkg.defs.<dag>` as a module, but the current converter writes a `defs/<dag>/` folder ("no asset was found in the route's output"). The hybrid rows below therefore show the converter at 0. That is a harness bug, not a converter result.
- **The baselines were obtained differently.** For arm C, Airflow ran twice for its kit baselines. Arm S was scored against the corpus baselines.
- **Run 1 was discarded.** It is archived as `*_noexpert`: its workers had no `dagster-expert`, because the skill moved to the `dagster` plugin.
- **Workers ran in parallel** and some shared `/tmp` and the coordinator's scratchpad until the prompt forbade it. Every affected project was checked to contain only its own files.
- **One full worker waited out a pip cache** (`example_branch_python_operator_decorator`): 282k tokens and 33 minutes. Its DAG is excluded from pairing because the Airflow baseline fails.
- **`dagster-component add --as-package` failed for 3 full-arm workers** ("dagster-community-components is not installed" inside the project venv). They wrote `defs.yaml` by hand.

## Paired comparison: `benchfull` against `benchslim`

19 DAGs are paired (both runs scored, Airflow baseline ran). Left out (no behaviour result in a run, or baseline failed): 1: `apache_airflow::example_branch_python_operator_decorator` (benchfull: baseline-failed, benchslim: baseline-failed).

Each DAG was rewritten once per run by an independent worker; the same DAG, so the test is paired. The prompt differs between runs (arm C's carries the converter section) and workers are stochastic: a difference mixes the two. Small sample: read the intervals, not the point estimates.

| measure | benchfull yes | benchslim yes | both | benchfull only | benchslim only | neither | benchfull minus benchslim (Newcombe paired 95% CI) | exact McNemar p |
|---|---|---|---|---|---|---|---|---|
| strictly equivalent | 12/19 = 63% (95% CI 41-81%) | 10/19 = 53% (95% CI 32-73%) | 9 | 3 | 1 | 6 | +11 points (-9 to +28) | 0.625 |
| strictly equivalent, substantive comparison | 10/19 = 53% (95% CI 32-73%) | 9/19 = 47% (95% CI 27-68%) | 8 | 2 | 1 | 8 | +5 points (-11 to +21) | 1.000 |
| either form (strict, with differences, matches a by-design failure) | 17/19 = 89% (95% CI 69-97%) | 17/19 = 89% (95% CI 69-97%) | 16 | 1 | 1 | 1 | +0 points (-19 to +19) | 1.000 |

## Per DAG

| DAG | benchfull | benchslim | converter (converter 9eb28db) | converter p11 |
|---|---|---|---|---|
| `example_short_circuit_decorator` | equivalent | equivalent-with-differences | n/a | n/a |
| `example_time_delta_sensor_async` | equivalent (thin) | equivalent (thin) | n/a | n/a |
| `dag_test_example` | different | equivalent | n/a | n/a |
| `task_group_branching` | equivalent | equivalent | n/a | n/a |
| `2_4_example_toy_dag_map_function` | different | different | n/a | n/a |
| `datasets_ml_example_publish` | matches-baseline-failure | matches-baseline-failure | n/a | n/a |
| `downstream_datasets_taskflow_toy` | equivalent | equivalent-with-differences | n/a | n/a |
| `pandas_xcom` | equivalent | equivalent | n/a | n/a |
| `setup_teardown_csv_methods` | equivalent-with-differences | equivalent-with-differences | n/a | n/a |
| `pool_example` | equivalent | equivalent | n/a | n/a |
| `toy_custom_names_dynamic_tasks_taskflow` | matches-baseline-failure | different | n/a | n/a |
| `toy_taskflow_bash` | equivalent | equivalent | n/a | n/a |
| `test_policies_dag` | matches-baseline-failure | matches-baseline-failure | n/a | n/a |
| `example_short_circuit_operator` | equivalent-with-differences | equivalent-with-differences | n/a | n/a |
| `example_weekday_branch_operator` | equivalent (thin) | equivalent-with-differences | n/a | n/a |
| `dag_file_2` | equivalent | equivalent | n/a | n/a |
| `my_astronauts_dag` | equivalent | equivalent | n/a | n/a |
| `example_astronauts` | equivalent | equivalent | n/a | n/a |
| `example_dataset_producer` | equivalent | equivalent | n/a | n/a |

## Hybrid policy: the converter where it is strict-substantive, a rewrite elsewhere

The converter (converter 9eb28db, held out for these DAGs) converted **0 of 19** DAGs strict-substantive (0/19 = 0% (95% CI 0-17%)): those cost zero model tokens. The other 19 DAGs take a rewrite.

| policy | strict | strict-substantive | DAGs written by a model |
|---|---|---|---|
| converter only | 0/19 = 0% (95% CI 0-17%) | 0/19 = 0% (95% CI 0-17%) | 0 |
| benchfull only (rewrite every DAG) | 12/19 = 63% (95% CI 41-81%) | 10/19 = 53% (95% CI 32-73%) | 19 |
| benchslim only (rewrite every DAG) | 10/19 = 53% (95% CI 32-73%) | 9/19 = 47% (95% CI 27-68%) | 19 |
| hybrid, fallback benchfull | 12/19 = 63% (95% CI 41-81%) | 10/19 = 53% (95% CI 32-73%) | 19 |
| hybrid, fallback benchslim | 10/19 = 53% (95% CI 32-73%) | 9/19 = 47% (95% CI 27-68%) | 19 |
| hybrid, fallback the better of benchfull/benchslim per DAG (upper bound: chosen after the fact) | 13/19 = 68% (95% CI 46-85%) | 11/19 = 58% (95% CI 36-77%) | 19 |

The hybrid's strict count takes the converter's result (strict-substantive) on covered DAGs and the arm's strict result (substantive or thin) on the rest; its strict-substantive count takes the arm's substantive result on the rest.


## Token cost

19 paired DAGs. Tokens per worker (one worker per DAG per run), as reported in the ledger. Mean / median.


| run | DAGs costed | tokens per DAG (mean / median) | total tokens | strict | strict-substantive | tokens per strict result | tokens per strict-substantive result |
|---|---|---|---|---|---|---|---|
| benchfull | 19/19 | 163,321 / 166,186 | 3,103,102 | 12 | 10 | 258,592 | 310,310 |
| benchslim | 19/19 | 153,408 / 154,291 | 2,914,755 | 10 | 9 | 291,476 | 323,862 |

## Hybrid against rewrite-only

The hybrid takes the converter's result where it converted the DAG strict-substantive (zero tokens) and rewrites only the rest with the fallback run's arm.

| policy | DAGs written by a model | tokens | strict | strict-substantive | tokens per strict-substantive result | tokens saved against rewrite-only |
|---|---|---|---|---|---|---|
| benchfull only | 19 | 3,103,102 | 12 | 10 | 310,310 | |
| hybrid, fallback benchfull | 19 | 3,103,102 | 12 | 10 | 310,310 | 0 (0%) |
| benchslim only | 19 | 2,914,755 | 10 | 9 | 323,862 | |
| hybrid, fallback benchslim | 19 | 2,914,755 | 10 | 9 | 323,862 | 0 (0%) |

