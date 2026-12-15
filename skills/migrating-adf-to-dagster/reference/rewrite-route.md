# The rewrite route: gates, measured evidence, limits

The second route of the skill (`SKILL.md`, "Two routes"), for Azure Data Factory, Azure Synapse and Microsoft Fabric Data Factory pipelines alike: `analyze` writes a facts-only spec per pipeline, `prompt` writes the instructions, Claude writes the Dagster code from scratch with `dagster-expert` and `dagster-community-components`, `accept` runs the gates, `equivalence` compares the result with the converter's. The converter stays the default and the fallback. This file says what was measured. **Nothing here shows the rewrite route is better**; where the two differ, the differences are listed.

## Where the code is, and who else uses it

`src/adf_to_dagster/rewrite/`: `spec.py` (the platform-neutral spec and its markdown), `adf_spec.py` (the ADF / Synapse / Fabric spec builder), `introspect.py` (loads a project's definitions in a subprocess, reads header docstrings and the text corpus), `gates.py`, `prompt.py`, `equivalence.py`, `cli.py` (`add_rewrite_commands`, which registers the four commands on any click group). The SSIS skill (`skills/migrating-ssis-to-dagster/`) reuses all of it with its own spec builder and idioms; the formats follow the RunMyJobs and Airflow skills' rewrite routes (`<unit>.spec.md`/`.spec.json`, `<unit>.prompt.md`, `<unit>.gates.json`, `route: converter | rewrite` in the manifest, the header grammar `` `<id>`: replaced by `asset` `` / `folded into` / `merged into` / `dropped: <reason>`, and `reimplemented` for a step whose text is not kept).

## The gates (`accept`)

| Gate | What it checks | Notes |
|---|---|---|
| `definitions_load` | `dg check defs` in the project, then the definitions are loaded in a subprocess for the gates below | |
| `matches_spec` | every activity named in the header maps to an existing asset or sensor; every `dependsOn` pair is kept (downstream, or folded into one asset); schedules equal the triggers' cron and time zone; retries are at least the activity's `policy.retry`; an event trigger has a sensor; a dropped activity must be inactive in the source; each `must_mention` behavior (an outcome other than Succeeded, a tumbling window, pipeline concurrency) is stated in the header | a pair whose later activity became a sensor is counted and not compared |
| `texts_preserved` | each SQL text (one per `GO` batch), procedure name, URL, notebook / Spark job / item name and dataset location is in the unit's code, YAML or SQL files (case, whitespace, quotes, brackets, trailing `;` and `${x}`, `{x}`, `@{x}` references normalised), or the step's header line says `reimplemented` | |
| `completeness` | every object in the spec's accounting list (activities, nested ones included; linked services; triggers) has a header line | |
| `generated_tests` | writes and runs `tests/test_<unit>_rewrite.py`: keys, order, schedules, retries, then materializes in one run every asset whose activities reach no external system, with each SQL linked service pointed at one local SQLite or DuckDB database (`--sql-engine`, seeded by `--sql-seed`) | an asset that calls an external service, runs a stored procedure, copies to or from anything but SQL, or (with `--no-sql`) touches SQL at all is reported as not materialized, with the reason |
| `no_stub_left` | no `ADF-CAVEAT` text and no `adf_caveat(...)` call in the unit's code | |
| `no_secret_values` | credential-looking literals, URLs with credentials, `AccountKey=` / `Password=` connection-string parts | pattern scan, not a proof |
| `no_invented_apis` | imports resolve; every component `type:` is a real class | |

A gate that cannot run fails. Passing means the structure, schedules, retries, texts and accounting match the factory and the unit loads and, where safe, runs. It does not mean behavior matches ADF run results; run both in parallel before cutover.

## Sample: what was run

`examples/rewrite/` (regenerate with `uv run --extra dev python examples/rewrite/run_all.py`): specs and prompts for all 7 pipelines of the three platform fixtures (`tests/fixtures/synapse`, `fabric`, `native`), and rewrites of **4**, written by Claude in one session from the generated prompts (no repetition, so no variance estimate):

| Pipeline | Platform | Converter today | Rewrite | Gates | Materialized by the gate |
|---|---|---|---|---|---|
| `Score Sales` | Synapse | stubbed (both Spark jobs: the definition name is not a valid asset name, and the overrides cannot be passed to the registry component) | two assets over azure-synapse-artifacts (execute as saved; debug with the overrides, the saved definition untouched), the blob trigger as `adls_monitor` | 8 / 8 | 0 of 2 (Spark) |
| `Ingest Sales` | Synapse | degraded | `sql_to_file_asset` for the copy, the notebook over azure-synapse-artifacts, two `sql_asset`s, `cron_schedule` | 8 / 8 (`--no-sql`: T-SQL) | 0 of 4 |
| `Load Sales` | Fabric | stubbed (Lakehouse to Warehouse copy) | 8 assets: Fabric notebook and dataflow through the registry's `FabricWorkspaceResource`, the copy as a cross-database INSERT ... SELECT, `semantic_model_refresh_asset`, the failure mail as a run-failure sensor, two `cron_schedule`s | 8 / 8 | 1 of 8 (the row count, against DuckDB with a seed) |
| `adf_First_Pipeline` | ADF (Microsoft sample) | stubbed (the dataset names no file) | folder wait and byte copy with fsspec, daily time-window partitions from the tumbling window trigger | 8 / 8 | 0 of 2 |

Not rewritten: `Notify Team` and `Score Events` (Fabric), `adf_Second_Pipeline` (ADF). Their specs and prompts are generated and in the example folder; `Load Sales` inlines what `Notify Team` does (its header says so).

Equivalence (`examples/rewrite/equivalence.md`) compares each rewrite with the converter's output against the spec: assets, order pairs kept, schedules, retries, stubs left. It does not run either side against Azure. Result on the 4: both routes keep every order pair (the converter folds activities into one or two assets; the rewrite keeps them as separate assets, except where the header names a sensor), both have schedules equal to the triggers, both have retries at least the source's; the converter leaves 2 stubs in each of the 4 and the rewrite none; texts kept verbatim are equal except `adf_First_Pipeline` (converter 0 of 3: its stub carries no dataset location; rewrite 3 of 3).

## Failure patterns found and fixed

Fixes went into the spec builder or the gates, not into the unit:

- **A Copy from Blob into SQL marked local**: the spec looked only at linked-service types. It now requires a SQL source and a SQL sink for a Copy (and a SQL source for a Lookup) before the gate may materialize it.
- **Stored procedures marked local**: a procedure exists only in the source database; such steps are now external, with that reason.
- **A bare schema name as a text to keep** (`dbo`): schema and table are now one `schema.table` text.
- **T-SQL with schemas on SQLite**: SQLite has no `dbo`; `--sql-engine duckdb` was added (DuckDB has schemas), and `Load Sales` materializes its row count against it.
- **`{{ env.X }}` is None when the variable is unset**, and `SemanticModelRefreshAssetComponent` rejects None, so the project did not load (`dg check defs` failed). The rewrite first used `{{ env.X or 'unset-X' }}`; since registry 0.10.234 (templates #232) it writes `workspace_id_env_var` / `dataset_id_env_var`, read when the refresh runs, so the project loads with them unset and a run names the missing variable.

Two bugs in the measurement itself, found when equivalence first said the converter's schedules differ from the source on 3 of the 4: a schedule that targets assets directly runs an anonymous asset job that is not in `defs.jobs`, and a partitioned job's schedule has no cron until the repository is resolved. Introspection now reads schedules from the resolved repository with their own asset lists (`test_a_schedule_that_targets_assets_directly_counts`); the converter was right.

## Cost, measured and not measured

Measured: the generated prompts are 12 to 23 KB (about 3,000 to 6,000 tokens at 4 characters per token, an estimate), the spec 3 to 13 KB of that. Each `accept` run takes about 3 minutes on this Windows machine (`dg check defs` and a pytest subprocess that loads the registry); the RunMyJobs skill measured about 30 s on its machine. The four rewrites are 464 lines of Python and YAML together. Not measured: output tokens and the number of iterations per pipeline (this session did not record them); the one failure that needed a second round (`Load Sales`, the `env` None above) was a load error that `definitions_load` reported.

## Not run

Any rewrite against a live Synapse workspace, Fabric workspace or factory; the node-size mapping of a Spark job override; the three pipelines not rewritten; a second author following the prompts; repeat runs for variance; a parallel run against ADF results.
