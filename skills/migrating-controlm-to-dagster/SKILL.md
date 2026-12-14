---
name: migrating-controlm-to-dagster
description: Guide for migrating BMC Control-M job definitions (Automation API "jobs as code" JSON or the XML DEFTABLE export) to Dagster built from dagster-community-components registry components. Use when the user mentions migrating, porting or converting Control-M folders or jobs to Dagster, wants to assess such a migration, or asks what a Control-M construct (in/out conditions, ODATE, calendars, cyclic jobs, resources, On-Do actions) maps to in Dagster. Load dagster-expert alongside this skill for Dagster specifics.
---

# Control-M to Dagster migration

## Install first

```
uv sync --extra dev        # in this skill's directory: click, PyYAML, defusedxml, plus dagster, dagster-dg-cli and dagster-community-components (0.10.231 or later)
```

| Feature | Needs |
|---|---|
| `extract`, `convert`, `status` | the base install only (no Dagster) |
| `validate`, running the generated project, the tests | the `dev` extra (dagster, `dg`, the registry) |
| SQL, transfer, mail and bridge steps in the generated project | `CTM_CONN_<PROFILE>`, `CTM_CP_<PROFILE>_USER/_PASSWORD`, `SMTP_*`, `CTM_AAPI_*` in the deployment's environment or secret store; the generated `.env.example` lists the names (never values) |

Tests: `uv run --extra dev pytest -q` (20 tests, about 3.5 minutes on Windows with registry 0.10.231; one test waits a minute for a file watcher to time out). They convert the samples, run `dg check defs` on each generated project, and materialize a sample with local stand-ins: files for the watcher and the transfer, SQLite for the database, a fake Automation API for the bridge.

Control-M stays authoritative until a folder shows parity. Every job gets an explicit disposition and every semantic difference is written down, never papered over. The CLI enumerates and converts deterministically; you handle the judgment calls it flags.

## Hard rules

1. **Registry components, not Python.** Every job becomes a registry component (`dagster_community_components.*`). The generated project contains no Python step: only `definitions.py`, which loads the YAML and applies the automation rules. Before saying no component fits something, search: `dagster-component search "<words>" --json` (one quoted argument).
2. **Stubs are loud.** A job no component can run becomes a shell component that fails with `CTM-CAVEAT: <reason>` and keeps its place in the graph (deps, schedule, pool). Never replace a stub with a body that succeeds.
3. **No silent omissions.** An attribute the installed component does not have is dropped with a named note on the job and a row in the report's gap table; a property the extractor does not read is an extraction warning. `status summary` lists every unit still pending.
4. **Don't invent semantics.** Where Control-M behaviour has no equivalent (ODATE kept across midnight, OR between conditions, shared control resources, Run-As), say so on the job; don't approximate quietly.
5. **No secrets in files.** Connection profiles lose their password fields at extraction; the project reads credentials from env vars.

## Workflow

1. **Inventory.** `controlm-to-dagster extract <files...>` prints folders, jobs by type, conditions waited/added, resources, profiles, calendars and warnings. Feed every file of the export at once (JSON definitions, DEFTABLE XML, the DEFCAL calendars export) so cross-folder conditions and named calendars resolve.
2. **Convert.** `controlm-to-dagster convert <files...> -o <project> [--timezone <server IANA zone>] [--new-day HHMM]`. Writes the project, `MIGRATION.md` (the per-job report) and `migration_manifest.json`.
3. **Validate.** In the project: `uv sync`, then `dg check defs`. With `CTM_DRY_RUN=1`, `dg dev` and materialize: every component renders its command, SQL or copy without running it (the bridge runs in demo mode).
4. **Resolve the report.** Work the "Needs your input" section and every *converted with caveats* row (`status summary <project>`; `status advance <project> <unit> --note ...` once reviewed, `status defer` for a job that stays in Control-M for now).
5. **Run side by side.** Turn schedules on (they start STOPPED) and the automation condition sensor, set pool limits (`dagster instance concurrency set ...`), compare a few days of outputs with Control-M before turning the Control-M folder off.

## What converts to what

`reference/mapping.md` has the full table with sources. In short:

| Control-M | Dagster (registry component) |
|---|---|
| Job:Command, Job:Script, Job:EmbeddedScript, XML Command / Job / in-stream script | `ShellCommandAssetComponent` (`command`, or `script` + `interpreter` from the shebang or file extension) |
| Job:FileWatcher:Create / Delete, XML `ctmfw` | `WaitUntilAssetComponent` (`file_exists` with `minimum_size`, poll interval, time limit; delete = `shell_exit_zero`) |
| Job:Database:SQLScript / EmbeddedQuery / StoredProcedure | `SqlAssetComponent` (`sql_file` / `sql` / `CALL`), connection from `CTM_CONN_<PROFILE>` |
| Job:FileTransfer (Local, SFTP, FTP profiles) | `ObjectStoreCopyAssetComponent` (fsspec URLs, credentials from env) |
| Job:Hadoop:Spark:Python / ScalaJava, HDFSCommands | `SparkSubmitAssetComponent`; `hdfs dfs` through the shell component |
| Job:Dummy, RunAsDummy | removed; the jobs after it depend on the jobs before it |
| Other application plug-ins (SAP, Informatica, AI jobs, ...) | `ControlMIntegrationComponent` bridge: the job stays in Control-M and Dagster orders it (`/run/order`) and waits |
| In-conditions / out-conditions / Flow | asset `deps`; a condition no job adds is an external asset (`ExternalAssetCatalogComponent`) |
| When (week days, month days, months, rule-based and named calendars) | `CronScheduleComponent` (`calendar_condition`, `holidays`); one schedule per folder day-set |
| Waiting for another folder / an external condition | `AutomationConditionApplicatorComponent` rule (`cron` = wait for all deps since the order time, or `eager`) |
| Cyclic (interval, specific times) | its own `CronScheduleComponent` / `IntervalScheduleComponent` |
| Confirm, OrderMethod Manual, Schedule Never | no schedule: an operator starts it |
| FromTime / ToTime | schedule time; a later FromTime of a following job is a `WaitUntilAssetComponent` `time_of_day` gate; ToTime is `run_window` |
| RerunLimit, MAXRERUN, On NOTOK Rerun | `retry_policy_*` |
| Quantitative resource / exclusive control resource | `pool` (`ctm_<name>` / `ctm_lock_<name>`) |
| On-Do Mail / Shout | `EventAutomationComponent` (`email` / `log`) on `step_error` or `asset_materialized` |
| On-Do Force job / Run, condition added on NOTOK | `EventAutomationComponent` `materialize` |
| On exit code -> Set To OK; On output -> Set To NOTOK; On NOTOK -> Set To OK | `success_exit_codes`; `fail_on_output_pattern`; `continue_on_failure` + WARN check |
| %%VAR | job/folder/Defaults variables substituted; ODATE system variables -> run-time `template_vars` tokens; globals -> `CTM_VAR_<NAME>` env |
| Notify DoesNotEnd / Shout LATETIME | `freshness_cron` + `freshness_max_lag_minutes` |

## The semantic differences to explain to the user

- **ODATE.** Control-M fixes a job's order date at New Day and keeps it across midnight and reruns. The project is unpartitioned: ODATE variables use the run's logical date (the schedule tick; "now" for a manual run). Partition the project daily if business dates must be pinned; the bridge assets are already daily-partitioned (and send the partition as ODATE, see the wishlist).
- **Ordering vs scheduling.** No Active Jobs file: a schedule starts a run, conditions are dependencies, a failed run waits for re-execution from the UI, not in Active Jobs.
- **AND only.** Dagster waits for all dependencies: OR between conditions and "any one of several jobs adds it" become AND (noted per job).
- **Condition dates.** PREV / NEXT / any-date conditions are not date-matched; rules ignore them (noted).
- **Resources.** A pool slot is 1 per step: quantities > 1, shared control resources and several resources per job are not enforced (noted).
- **Run-As / agent host.** Every step runs on the code location as its user. `SSHAssetComponent` can run a command remotely but lacks `template_vars`, `run_window` and `pool` (wishlist).

## Registry gaps

`reference/component-wishlist-open.md` lists the gaps the samples hit, with the effect of each. Report new ones there, not in code.

## Files

- `src/controlm_to_dagster/` - `extract.py` (JSON + XML + DEFCAL into one model), `schedule.py` (When -> cron), `variables.py` (%%VAR), `convert.py` (the project writer), `report.py` (MIGRATION.md, manifest), `cli.py`, `registry_fields.json` (field snapshot of the components used; refresh with `tools/snapshot_registry_fields.py` after a registry upgrade).
- `tests/fixtures/` - samples written for this skill from BMC's public documentation and examples; `tests/fixtures/SOURCES.md` says where each construct comes from.
