# Measuring the skill on your own DAGs (laptop runbook)

`scripts/local_eval.py` runs the whole measurement on a DAG folder you cannot share: read, execute what reading cannot decide, convert, run every converted DAG against stand-ins, and write a counts-only summary. Everything stays on your machine; only `share/summary.md` is meant to leave it, and you read it first.

## 1. Set up (once)

- Python 3.10 or later, and `pip install pyyaml jinja2 croniter`.
- Docker Desktop (macOS or Windows) or Docker Engine (Linux), running: needed for steps 2 and 4. The first run pulls `apache/airflow:2.10.5`, `apache/airflow:3.0.6` and `python:3.12-slim` (about 3 GB).
- A checkout of this repo at the commit you want to measure (the summary records the commit).

## 2. Run

Read and convert only (no Docker, a minute or two):

```bash
python3 skills/migrating-airflow-to-dagster/scripts/local_eval.py /path/to/airflow-repo/dags --out ~/local_eval_out
```

Everything (Docker; tens of minutes for a few hundred DAGs):

```bash
python3 skills/migrating-airflow-to-dagster/scripts/local_eval.py /path/to/airflow-repo/dags --project-root /path/to/airflow-repo --out ~/local_eval_out --execute --run
```

- `--project-root` is the repo root when DAGs import helpers from outside the DAG folder (`from include.x import ...`); it defaults to the DAG folder's parent.
- `--execute` imports only what the static reader left undecided, inside Airflow containers started with `--network none` and no credentials. Modules that are not installed get stand-ins (`--no-stand-ins` turns that off).
- `--run` builds a Dagster image with the converted project's requirements (the only step with network access), then runs every converted DAG with `--network none` against local stand-ins. It is a FAKE RUN: it shows the converted code loads, wires up and runs, not that it matches production. `--jobs`, `--timeout` and `--budget-minutes` tune it.

## 3. Read the results

| File | What it is | Share? |
|---|---|---|
| `share/summary.md`, `share/summary.json` | counts, the skill commit, and failure reasons sorted into fixed categories: no DAG ids, task ids, file names, paths, SQL, code or error text | yes, after reading it |
| `conv/` | the converted Dagster project (`src/pkg/defs/`), `report.json` (every DAG and task with its caveats), `runs.json` (each DAG's run, with error text) | no: it is your code |
| `static_ir.json`, `ir.json`, `runtime_ir.json`, `airflow/` | what was read from your DAGs | no |

The counts that matter most:

- `runnable_tasks_in_converted`: tasks in converted DAGs that are real code (not a stub).
- `converted_no_stub`: DAGs that convert with every task carried.
- `run.dags_run_clean`: converted DAGs whose whole fake run succeeded.
- `run.failure_categories`: why the rest failed. "a file, folder or command the sandbox does not have" and "a project module the converted project does not have" are usually the sandbox, not the converter; "a Python error in the converted code" is where converter bugs show up, and `conv/runs.json` has the messages (private).

## 4. If something goes wrong

- `the Dagster image did not build`: a pinned requirement does not install on Python 3.12. Edit `conv/src/pkg/converted_requirements.txt`, or rerun without `--run`.
- Many runs fail with the same "whole run" category: one shared file (`defs/resources.py` or `defs/registry_resources/defs.yaml`) does not load, and it fails every DAG. `conv/runs.json` has the first error.
- Docker on Apple silicon: the images run under emulation where no arm64 build exists; slower, same results.
