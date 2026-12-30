# airflow-to-dagster

Move Apache Airflow DAGs (2.2+ and 3.x; 1.10, 2.0 and 2.1 are untested) to Dagster and prove they still behave the same. `SKILL.md` is the method an agent follows; the scripts in `scripts/` do the deterministic work.

## How the DAGs get converted

Three routes, pick per DAG. Run the converter first.

| Route | Use it when | What you get |
|---|---|---|
| **Converter** (`convert_ir.py`) | Always, first. It is deterministic given an IR (the IR comes from executing the DAGs, so it depends on the Airflow version and providers installed where it was extracted) and costs no model effort. | Dagster code for every DAG it can map, a report of what it stubbed or degraded, and generated tests. |
| **Hybrid** | The converter left a stub or a `degraded` caveat. | The converter's project as read-only reference. A worker (Claude) fixes only what the converter could not, with the original DAG as the source of truth. |
| **Spec rewrite** (`dag_spec.py`, `rewrite_prompt.py`) | The converter deferred the DAG, or you want idiomatic output. | A spec and prompt from which Claude writes Dagster, gated the same way as converter output. Costs model effort per DAG. |

A DAG with no stub or degraded caveat that passes `validate_defs.py` and parity is done **for the behavior parity can observe**. Parity runs in a sandbox with no external systems: a task that calls a real service (warehouse, cluster, SMTP, hosted Airflow service) still needs a side-by-side run against that system, on the same logical window, before the DAG counts as done.

## Quick start

```bash
# 0. Install (the scripts read YAML; converted code imports jinja2 and croniter). Airflow goes in a SEPARATE venv, same version as the DAGs.
uv pip install dagster dagster-webserver dagster-dg-cli jinja2 croniter pyyaml

# 1. Inventory (read-only, never imports DAG code)
python3 scripts/inventory.py path/to/airflow_repo --out manifest.json

# 2. Extract the IR WITHOUT running any DAG code (the default). Reads the files with Python's `ast`; never imports Airflow or the DAGs.
python3 scripts/static_ir.py path/to/dags --out ir.json          # --airflow-major 3 for Airflow 3 projects
#    Read statically: sensors, .expand()/.partial().expand() mapped tasks, setup/teardown, Asset/Dataset outlets and schedules, task groups (also @task_group), same-repo helper modules that add tasks, gusty YAML directories.
#    What a literal reading cannot decide (random or runtime-built tasks, a Variable.get argument, a .map()/.zip() mapping input, looped or mapped task groups, ...)
#    is listed under `needs_execution` with the reason, never guessed; convert_ir.py defers those DAGs and says why.
#    OPT-IN fallback for exactly those DAGs: executes DAG code, so only in a container with no network and no credentials. See "Safety" below.
python3 scripts/airflow_ir.py path/to/dags --out runtime_ir.json --execute && python3 scripts/static_ir.py path/to/dags --out ir.json --merge-runtime runtime_ir.json
# add --stand-in-missing to read DAGs whose helper modules or packages are not installed: tasks and callables from them become stubs, and the DAG is marked degraded
python3 scripts/airflow_truth.py path/to/dags --out truth.json --execute   # optional: Airflow's own DAG/task lists (also executes)
python3 scripts/reconcile.py manifest.json truth.json --out manifest.json

# 3. Convert, then record the outcome
python3 scripts/convert_ir.py ir.json --out-dir my_project/src/my_pkg/defs --report report.json   # executes nothing; add --smoke-import --execute to also import every generated module (guarded)
python3 scripts/apply_conversion.py manifest.json ir.json report.json --out manifest.json

# 4. Gates
python3 scripts/validate_defs.py my_project --manifest manifest.json --advance --execute   # OPT-IN: `dg list defs` imports the project, so --execute (guarded, never installs)
python3 scripts/status.py summary manifest.json                 # exits nonzero while any unit is pending

# 5. Side by side with Airflow, then cutover checklists
python3 scripts/parity_incremental.py parity_config.json --all
python3 scripts/cutover.py manifest.json report.json --ir ir.json --out-dir cutover
```

Create the target project first with `uvx create-dagster project <name> --uv-sync`, or let `convert_ir.py --scaffold --out-dir <project>/src/<pkg>/defs` write the same files. The default output is a components project (`defs/<dag>/components/defs.yaml` plus a small `<dag>_steps.py` for what no registry component expresses); `--output python` writes one module per DAG. `convert_ir.py --help` lists the options. Hybrid and spec-rewrite commands are in `SKILL.md` (Phase 4).

## What to expect

- **Unconvertible parts are loud.** A task the converter cannot translate becomes a stub that names the Dagster equivalent. A translated task with a stated difference is `degraded`. Both show in `report.json`. The converter never guesses silently.
- **Connections move by name only**, never by value (`connections_to_resources.py`).
- **Services map to resources.** An operator that calls a service becomes plain Python inside an asset that uses a registry resource, not a separate component.
- **Tests are generated** per DAG: load, shape, schedule, and a materialize run when the DAG touches no external system.

## How good is it (honest numbers)

Scored against real Airflow, comparing behavior (outcome, task states, values, calls), not just that the code loads.

| Blind set | DAGs drawn | Strict equivalent (measured before any fix), with its denominator |
|---|---|---|
| `ho3` | 83 | 40.6% (26 equivalent; 64 scorable if the 13 baseline-failed and 6 not-comparable DAGs are removed, which is how the percentage is reached: the denominator is derived, not recorded in the notes) |
| `ho4` | 158 | 63% (the scorable denominator is not recorded in the notes) |
| `ho5` | 177 | 40.6% (52 of 128 scorable) |

The range is **40.6% to 63%**, and it comes from small draws of **public example-style DAGs** (Apache Airflow examples and tutorials, Astronomer teaching DAGs, public repos), not enterprise estates. All three sets are now training data (below).

- Every one of these sets is now **training data**: each drove converter fixes, so a rerun is not a held-out number. No held-out set remains; a fresh sample from an unread corpus is needed for a new estimate.
- The spread between draws (63% vs 40.6%) is itself a finding, on small draws: expect roughly 40 to 60% of unseen DAGs to convert to something behaviorally equivalent, and the rest to need the hybrid or rewrite route.
- An outside field test (MAR-322, 9 DAGs) found one high-severity bug and ten smaller ones; all are fixed and all 9 DAGs reach a valid parity verdict. That project is training data too.
- Nothing here has run against real external systems (cloud warehouses, Kubernetes clusters, SMTP, hosted Airflow services). Parity covers DAGs without external systems; operator-based tasks and sensors need a side-by-side run on the same logical window.

- Sixth pass: `AirflowFailException` and `AirflowSensorTimeout` are never retried in any form (checked against real Airflow 2.11 attempt counts), `--output components` carries owners, tags and description where the registry component has the field (the rest are gap rows 5 to 7), and `SKILL.md` is 139 lines with the long text in `reference/skill-notes.md`. See `reference/converter-triage.md`.
- Fifth pass (idiom review of the MAR-322 output against `dagster-expert`; training data): sensor timeouts are no longer retried, assets carry owners/tags/description, shared callback and structural-check code, the report names the right SQL component. Parity on that project is unchanged (9/9 identical, 13 files and tables identical). See `reference/converter-triage.md`.

Credits: the shell environment and tool checks, the import-failure skeleton, the rewrite lint and input envelope, the script-copy rules, the Jinja-safety caveats, the Teradata script attachment, the BTEQ reader, the Dataproc removal-safety conditions, the argument table and the 1.10 import warning are our own implementations of ideas from Databricks flowx (Apache-2.0, https://github.com/databricks/flowx; Copyright Databricks, Inc.), read as reference; no flowx code was copied (`reference/converter-triage.md`, Pass 22 and Pass 25).

Per-set detail, the verdict snapshot and the rewrite-route measurements are in [reference/full-notes.md](reference/full-notes.md) and [reference/converter-triage.md](reference/converter-triage.md).

## Safety: customer DAGs are not run by default

A DAG file may touch production data when it runs (top-level code, `Variable.get`, hooks, operators). So the default pipeline is `inventory.py` -> `static_ir.py` -> `convert_ir.py` and **never executes DAG code**. `corpus_counts.py` runs the same two steps over DAG folders and prints only counts, so results on a private corpus can be shared. Everything that does execute DAG or task code (`airflow_ir.py`, `airflow_truth.py`, the parity harness `eval_behavior.py` / `parity_incremental.py` / `compare_behavior.py`, `safe_eval.py`, `run_in_sandbox.py`, `eval_corpus.py build`, and the gates that import the converted or rewritten project: `accept_rewrite.py`, `validate_defs.py`, `convert_ir.py --smoke-import`) refuses to start without `--execute` (or `AF_MIGRATION_EXECUTE=1`) and prints why. Installing a converted project's requirements for the behavior harness is a separate opt-in (`eval_behavior.py --allow-install`: plain requirement lines only, wheels only, credentials removed, only the package index reachable). Once opted in it runs inside `scripts/parity/exec_guard.py`:

- non-loopback network connections and DNS lookups are refused at the socket level (loopback and unix sockets stay open); the error names the host and the flag that would allow it (`--allow-network HOST`, repeatable);
- `AIRFLOW_CONN_*`, `AIRFLOW_VAR_*` and credential-looking variables (`AWS_*`, `AZURE_*`, `GOOGLE_*`, `SNOWFLAKE_*`, `PG*`, `DATABASE_URL`, `SSH_AUTH_SOCK`, `DOCKER_HOST`, `NETRC`, `KUBECONFIG`, remote `*_PROXY`, `*_TOKEN`, `*_PASSWORD`, ...) in the parent environment are removed (names listed in the banner, never values); give the run variables only through `--sandbox-env FILE`. `HOME`, `XDG_CONFIG_HOME` and `XDG_DATA_HOME` point at an empty private temp directory, so `~/.aws`, `~/.snowsql`, `~/.config/gcloud`, `~/.pgpass` and `~/.kube` are not found;
- a connection URI whose host is not loopback (or an inert `.test` name) is refused unless `--allow-network` names it;
- common network command-line tools (`curl`, `ssh`, `psql`, `aws`, ...) are shimmed on `PATH`; one banner line says what was blocked, and a closing line lists what was actually refused.

**What this does not do:** a socket guard stops network access from Python processes. It does not stop local file writes, access to production through a mounted path or a local socket (a unix-socket database, a docker socket), or a non-Python subprocess that is not on the shim list or is called by absolute path. A Python child is guarded only when it is started with the guard's environment (`exec_guard.child_env()`, which every launcher in this skill uses; a child that cannot start the guard exits 4 instead of running unguarded): `python -I` / `-S`, an `env=` without `PYTHONPATH`, or code that does `os.execve` with its own environment is not covered. The `HOME` redirect does not stop a program that reads an absolute path (`/home/<user>/.aws`) or looks the home up in the password database; loopback tunnels and unix sockets are open by design. For real use run the opt-in tools in a container with no network and no credentials, on a copy of the code.

**What the default costs:** a literal reading cannot see DAGs generated by code it does not follow (random or computed loops and factories, imports it cannot find in the repo, `Variable.get` arguments, Cosmos `DbtDag`, `@asset` functions), so those need the opt-in path. Measured on the training corpora (IR agreement with the runtime IRs only, rows are DAG x Airflow version, duplicates exist): 1,170 of 3,510 rows are read statically without the two scale-testing repos (was 927; 33% vs 26%), 2,340 are `needs_execution` (was 2,569), none are missed (was 14), and 1,113 of the 1,170 agree on all six fields (was 852 of 927). `reference/converter-triage.md`, Pass 24. The static reading has no run to check it against: for gusty it follows gusty's documented layout and was never compared with the library; parity compares two runs, so it needs execution (against stand-ins only, below). `safe_eval.py` runs a converted project against local stand-ins and reports, per task, whether it ran on a stand-in, ran locally, or had no stand-in and was not verified; its output is a FAKE RUN and never production-equivalent.

## Limits to know first

- The default extraction (`static_ir.py`) does not execute DAG code and so cannot read what only exists after the code runs; those DAGs are reported as `needs_execution`. Its operator `args` are the constructor arguments as written: Airflow may store one under another attribute (`aws_conn_id`, `execution_date`), and a user-defined operator class is recorded by name only (no `operator_class` source), so the converter stubs it. `airflow_ir.py --execute` and `airflow_truth.py --execute` run DAG code (inside the guard above, which does not stop local file writes): use a container with no network and no credentials.
- Operators outside the provider tables (Glue, Dataflow, and others) become stubs; the report names the integration that fits. Dataproc, EMR, Athena, Redshift Data, BteqOperator / TeradataOperator (plain SQL only) and the BigQuery dataset and table operators have a registry-resource plan, used by both outputs with `--service-calls registry` (the default; `--service-calls shims` stubs them in Python output). A Dataproc create-cluster -> job(s) -> delete-cluster lifecycle is folded into the job steps (create before the first job, delete in a `finally` after the last) only when a removal-safety gate passes (`scripts/elision.py`: no consumed output, no dependent trigger rule, no cluster name used elsewhere, no other task inside the lifecycle); otherwise the tasks stay and the report says which condition failed. The resource plans were run against recording fakes, not live services.
- Not enforced in Dagster, reported as degraded or deferred: `pool_slots` above 1, `fail_stop`, and a few schedule shapes. `catchup=True` defers the DAG unless `--catchup ignore`.
- A source on Airflow 3 needs the converter; `dagster-airlift` reads only Airflow 2's REST API.
- Airflow versions: tested on 2.2+ and 3.x (`reference/compatibility.md`). 1.10, 2.0 and 2.1 were never installed or run; `inventory.py` warns when a DAG file uses 1.10-era import paths, and such DAGs need a 2.x installation to extract the IR.
- Airflow's run history does not migrate.

The full list is under "Limitations" in [reference/full-notes.md](reference/full-notes.md).

## Where things are

- `SKILL.md`: the workflow (phases 0 to 7), hard rules, the tier choice (observe, bridge, native).
- `scripts/`: the converter, extractors, manifest and gates, parity harness, rewrite-route tooling. `scripts/tests/` has the suite (1695 passed, 236 skipped on registry 0.10.328, and 1 that needs Python's `venv` module; the skipped tests need optional installs (for example dagster-aws, dagster-gcp, dagster-k8s, a Docker daemon) and say so when they skip).
- `reference/`: `conversion.md` and `mapping.md` (what maps to what), `parity.md`, `cutover-checklist.md`, `rewrite-route.md` and `rewrite-patterns/`, `converter-triage.md` (what changed and why, pass by pass), `component-wishlist-open.md` (open registry gaps), and `full-notes.md`, `skill-notes.md` (long-form text moved out of `SKILL.md`).
- `reference/provider-coverage.md`: Airflow provider operators, sensors and hooks against the registry (class A to D, usage-weighted, data-quality tools); `provider-coverage-for-components-team.md` is the one-page ask list; both are rebuilt by `scripts/provider_coverage.py` (re-run steps are in the file).
- `examples/`: completed trials, a wave plan with cutover checklists, and the rewrite route on sample DAGs.
