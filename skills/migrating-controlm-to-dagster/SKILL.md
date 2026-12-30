---
name: migrating-controlm-to-dagster
description: Guide for migrating BMC Control-M job definitions (Automation API "jobs as code" JSON or the XML DEFTABLE export) to Dagster built from dagster-community-components registry components. Use when the user mentions migrating, porting or converting Control-M folders or jobs to Dagster, wants to assess such a migration, or asks what a Control-M construct (in/out conditions, ODATE, calendars, cyclic jobs, resources, On-Do actions) maps to in Dagster. Load dagster-expert alongside this skill for Dagster specifics.
---

# Control-M to Dagster migration

## Install first

```
uv sync --extra dev        # in this skill's directory: click, PyYAML, defusedxml, plus dagster, dagster-dg-cli and dagster-community-components (0.10.328 or later)
```

| Feature | Needs |
|---|---|
| `extract`, `convert`, `status` | the base install only (no Dagster) |
| `validate`, running the generated project, the tests | the `dev` extra (dagster, `dg`, the registry) |
| SQL, transfer, SAP, mail and bridge steps in the generated project | `CTM_CONN_<PROFILE>`, `CTM_CP_<PROFILE>_USER/_PASSWORD`, `SMTP_*`, `CTM_AAPI_*` in the deployment's environment or secret store; the generated `.env.example` lists the names (never values) |

Tests: `uv run --extra dev pytest -q` (one test waits a minute for a file watcher to time out). They convert the samples, run `dg check defs` on each generated project, and materialize a sample with local stand-ins: files for the watcher and the transfer, SQLite for the database, a fake Automation API for the bridge.

Control-M stays authoritative until a folder shows parity. Every job gets an explicit disposition and every semantic difference is written down, never papered over. The CLI enumerates and converts deterministically; you handle the judgment calls it flags.

## Hard rules

1. **Registry components, not Python.** Every job becomes a registry component (`dagster_community_components.*`). The generated project contains no Python step: only `definitions.py`, which loads the YAML and applies the automation rules. Before saying no component fits something, search: `dagster-component search "<words>" --json` (one quoted argument).
2. **Stubs are loud.** A job no component can run becomes a shell component that fails with `CTM-CAVEAT: <reason>` and keeps its place in the graph (deps, schedule, pool). Never replace a stub with a body that succeeds.
3. **No silent omissions.** An attribute the installed component does not have is dropped with a named note on the job and a row in the report's gap table; a property the extractor does not read is an extraction warning. `status summary` lists every unit still pending.
4. **Don't invent semantics.** Where Control-M behaviour has no equivalent (ODATE kept across midnight, OR between conditions, shared control resources, Run-As), say so on the job; don't approximate quietly.
5. **No secrets in files.** Connection profiles lose their password fields at extraction; the project reads credentials from env vars.

## Workflow

1. **Inventory.** `controlm-to-dagster extract <files...>` prints folders, jobs by type, conditions waited/added, resources, profiles, calendars and warnings. Feed every file of the export at once (JSON definitions, DEFTABLE XML, the DEFCAL calendars export) so cross-folder conditions and named calendars resolve.
2. **Convert.** `controlm-to-dagster convert <files...> -o <project> [--timezone <server IANA zone>] [--new-day HHMM]`. Writes the project, `MIGRATION.md` (the per-job report) and `migration_manifest.json`. Opt-in modes (defaults unchanged): `--remote ssh` (shell jobs with an agent host run there through `ssh_asset`), `--run-as sudo` (shell jobs run as their Run-As user on the code location), `--partitions daily` (scheduled runs partitioned daily, partition key = ODATE). `--no-resource-gate` keeps plain pools instead of the `resource_gate` for resources a pool cannot express.
3. **Validate.** In the project: `uv sync`, then `dg check defs`. With `CTM_DRY_RUN=1`, `dg dev` and materialize: every component renders its command, SQL or copy without running it (the bridge runs in demo mode).
4. **Resolve the report.** Work the "Needs your input" section and every *converted with caveats* row (`status summary <project>`; `status advance <project> <unit> --note ...` once reviewed, `status defer` for a job that stays in Control-M for now).
5. **Rewrite what the converter could not do** (optional, per folder): see "Two routes" below.
6. **Run side by side.** Turn schedules on (they start STOPPED) and the automation condition sensor, set pool limits (`dagster instance concurrency set ...`), compare a few days of outputs with Control-M before turning the Control-M folder off.

## Two routes: convert (default) and rewrite

| | `convert` (default) | `rewrite` (opt-in, per top-level folder) |
|---|---|---|
| What it does | transforms the model job by job, deterministically, into registry components | `analyze` writes a facts-only spec per folder, `prompt rewrite` writes the instructions, you (Claude, with `dagster-expert` and `dagster-community-components`) write the folder's Dagster code from scratch, `accept` runs the gates |
| Use it for | the whole estate first; every job it converts cleanly | folders where the converter writes a stub (`%%RUNCOUNT`, date arithmetic, dated file names), bridges a plug-in, or reports caveats you want gone (OR conditions, Run-As, time windows), and pilot folders where idiomatic code matters |
| Cost | none per job | model effort per folder; `accept` takes about 3 minutes on the sample (most of it `dg check defs`) |
| Fallback | | the converter's output stays the reference draft and the fallback; a folder that fails a gate stays deferred |

```
controlm-to-dagster convert <files...> -o conv --timezone America/New_York                         # the default route and the reference draft
controlm-to-dagster analyze <files...> -o rewrite --timezone America/New_York --manifest conv/migration_manifest.json   # <unit>.spec.md/.json + ESTATE.md
controlm-to-dagster prompt rewrite --spec-dir rewrite --project <project> --package <pkg> --converter-dir conv          # <unit>.prompt.md + ESTATE.prompt.md
# ... load dagster-expert and dagster-community-components, follow rewrite/<unit>.prompt.md, write src/<pkg>/defs/<unit>/ ...
controlm-to-dagster accept rewrite/<unit>.spec.json --project <project> --manifest conv/migration_manifest.json [--run-commands]   # exit 0 only when every gate passes
```

The rewrite can live in the converter's project (replace `defs/<unit>/`, keep the other folders: the hybrid the tests use) or in a new project. The spec holds only facts: each job with its type, command / script / SQL text verbatim, variables, When, the cron the converter derives and the criteria it cannot, the in-folder order, waits on other folders, resources, rerun limits, On-Do actions, connection profile names and types (never values), and what the converter does with the job today. The gates (`reference/rewrite-route.md`): `definitions_load`, `matches_spec` (every job maps to an asset or sensor, order pairs kept, schedules, pools, retries), `commands_preserved`, `completeness` (a header line per job, On-Do statement, condition, resource, calendar, profile), `materialize`, `no_stub_left` (`CTM-CAVEAT`), `no_secret_values`, `no_invented_apis`. Passing them means the structure and accounting match the export and the folder loads; it does not mean the run results match Control-M.

## What converts to what

`reference/mapping.md` has the full table with sources. In short:

| Control-M | Dagster (registry component) |
|---|---|
| Job:Command, Job:Script, Job:EmbeddedScript, XML Command / Job / in-stream script | `ShellCommandAssetComponent` (`command`, or `script` + `interpreter` from the shebang or file extension) |
| Job:FileWatcher:Create / Delete, XML `ctmfw` | `WaitUntilAssetComponent` (`file_exists` with `minimum_size`, `min_age_seconds` / `max_age_seconds`, dated paths via `template_vars`, poll interval, time limit; delete = `shell_exit_zero`) |
| Job:Database:SQLScript / EmbeddedQuery / StoredProcedure | `SqlAssetComponent` (`sql_file` with `script_variables` / `sql` / `CALL`), connection from `CTM_CONN_<PROFILE>` |
| Job:FileTransfer (Local, SFTP, FTP profiles) | `ObjectStoreCopyAssetComponent` (fsspec URLs, one asset per transfer entry, in order, dated paths via `template_vars`, credentials read at run time via `*_storage_options_env_vars`, pre/post commands, `after_transfer`, ASCII = `text_mode`; S3 / Azure / GCS profiles too; a file-watcher option is a `WaitUntilAssetComponent` in front) |
| Job:Hadoop:Spark:Python / ScalaJava, HDFSCommands | `SparkSubmitAssetComponent` (`pre_commands` / `post_commands`); `hdfs dfs` through the shell component |
| Job:SAP:R3:CREATE (ABAP / external steps, variant parameters, after-event start), Job:SAP:R3:COPY, MonitorSapJob, TriggerSapEvent, WatchSapEvent, Job:SAP:BW:ProcessChain | `SapJobTriggerAssetComponent` (XBP / process chain over RFC), one `SapRFCResourceComponent` per SAP connection profile |
| Job:Dummy, RunAsDummy | removed; the jobs after it depend on the jobs before it |
| **Fallback only:** application plug-ins no registry component runs (Informatica, Application Integrator jobs, the other SAP job types, ...) | `ControlMIntegrationComponent` bridge: the job stays in Control-M and Dagster orders it (`/run/order`, ODATE = the run's logical date as YYYYMMDD, `ctm_server` = the folder's server, TLS verified) and waits |
| In-conditions / out-conditions / Flow | asset `deps`; a condition no job adds is an external asset (`ExternalAssetCatalogComponent`) |
| When (week days, month days, months, rule-based and named calendars, StartDate) | `CronScheduleComponent` (`calendar_condition`, `start_date`, `end_date`); a rule cron cannot say (working day n of a calendar, days that move, week of month, excluded calendars) is worked out into `only_on_dates`; one schedule per folder day-set |
| Waiting for another folder / an external condition | `AutomationConditionApplicatorComponent` rule (`cron_and_all_deps_updated` = the order time has passed and every dependency has updated, in either order, reset at New Day; `any_deps_updated_since_cron` / `any_of_updated` for OR or when several jobs add the one condition; `eager`), with the schedule's time zone and calendar |
| Cyclic (interval, specific times) | its own `CronScheduleComponent` (start times counted from FromTime, `if_running: skip`) / `IntervalScheduleComponent`; "until its output says done" is one start that retries |
| Sub-folder with `ReferencePath` | the referenced folder's jobs copied into it, with the sub-folder's variables |
| Confirm, OrderMethod Manual, Schedule Never | no schedule: an operator starts it |
| FromTime / ToTime | schedule time; a later FromTime of a following job is a `WaitUntilAssetComponent` `time_of_day` gate; ToTime is `run_window` |
| On NOTOK Rerun **and** a RerunLimit / MAXRERUN | `retry_policy_*` (one without the other reruns nothing in Control-M, so no retries) |
| Quantitative resource / exclusive control resource | `pool` (`ctm_<name>` / `ctm_lock_<name>`); Quantity > 1, shared locks and several resources: `resource_gate` + one `ResourceGateResourceComponent` (every converted job type, SAP included since 0.10.236; not bridged jobs) |
| On-Do Mail / Shout | `EventAutomationComponent` (`email` / `log`) on `step_error` (with an exit-code pattern), `asset_materialized`, both for ANY, `asset_check_failed` (a failure set to OK) or `log_pattern` (output text); on the folder's own end, `run_status` of its scheduled run |
| On-Do Force job / Run, condition added on NOTOK | `EventAutomationComponent` `materialize` |
| On exit code -> Set To OK; On output -> Set To OK / NOTOK; On NOTOK -> Set To OK | `success_exit_codes`; `succeed_on_output_pattern` / `fail_on_output_pattern`; `continue_on_failure` + WARN check |
| %%VAR | job/folder/Defaults variables substituted; ODATE system variables and `%%$CALCDATE` -> run-time `template_vars` tokens (`{ds_nodash:-3d}`); `%%RUNCOUNT` -> `{try_number}`; globals -> `CTM_VAR_<NAME>` env; `%%JOBNAME` in a mail -> `{asset_key}` |
| Notify DoesNotEnd / Shout LATETIME | `freshness_cron` + `freshness_max_lag_minutes` |

## The semantic differences to explain to the user

- **ODATE.** Control-M fixes a job's order date at New Day and keeps it across midnight and reruns. By default the project is unpartitioned: ODATE variables use the run's logical date (the schedule tick; "now" for a manual run or one an automation rule starts); a manual rerun can pin the date with the `template_vars/logical_date` run tag. `convert --partitions daily` partitions each scheduled run's assets daily (weekday crons included), so the partition key is the ODATE; watchers, transfers and the bridge stay unpartitioned.
- **Ordering vs scheduling.** No Active Jobs file: a schedule starts a run, conditions are dependencies, a failed run waits for re-execution from the UI, not in Active Jobs.
- **OR.** A job whose in-conditions are all OR, or whose one condition several jobs add, runs once any dependency updated since its order time (`any_deps_updated_since_cron`). Mixed `(A AND B) OR C` groups become AND (noted per job).
- **Loops.** Conditions that lead back to the first job cannot be asset dependencies: the wait that closes the loop is dropped, so one run is one lap (noted).
- **Date lists end.** A schedule written as `only_on_dates` covers this year and the next two (or as far as the calendar file goes). The note on the job gives the last date: convert again, or extend the list, before then.
- **A rule that cannot be worked out** (its calendar is not in the files, a periodic calendar) leaves the job without a schedule and says why; it never runs on the plain day instead. Get the calendar export and convert again.
- **Condition dates.** PREV / NEXT / any-date conditions are not date-matched; rules ignore them (noted).
- **Resources.** A pool slot is 1 per step. Jobs with quantities > 1, shared control resources or several resources hold them through the project's `resource_gate` (set each counter's capacity); SAP jobs too (0.10.236). Bridged jobs hold nothing in Dagster (Control-M enforces their resources) and say so.
- **Run-As / agent host.** By default every step runs on the code location (noted). `convert --run-as sudo` runs shell jobs as their Run-As user (`run_as_user`, sudoers NOPASSWD); `convert --remote ssh` runs shell jobs that have an agent host on that host over SSH (`ssh_asset`, connection settings by env var name).
- **Names.** Two jobs of the same name in different sub-folders use their whole path (`f_sub1__load`, `f_sub2__load`).
- **The bridge is a fallback, not the target.** It only takes plug-in jobs that no registry component runs, and the report marks each one FALLBACK with the reason; port them, then retire them in Control-M.

## Registry gaps

`reference/component-wishlist-open.md` lists the gaps the samples hit, with the effect of each. Report new ones there, not in code.

## Files

- `src/controlm_to_dagster/` - `extract.py` (JSON + XML + DEFCAL into one model), `schedule.py` (When -> cron), `variables.py` (%%VAR), `convert.py` (the project writer), `report.py` (MIGRATION.md, manifest), `rewrite/` (`spec.py`, `prompt.py`, `accept.py`: the rewrite route), `cli.py`, `registry_fields.json` (field snapshot of the components used; refresh with `tools/snapshot_registry_fields.py` after a registry upgrade).
- `tests/fixtures/` - samples written for this skill from BMC's public documentation and examples; `tests/fixtures/SOURCES.md` says where each construct comes from; `tests/fixtures/rewrite/fin_reporting/` is the hand-written rewrite the gate tests accept.
