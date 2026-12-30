---
name: migrating-runmyjobs-to-dagster
description: Guide for migrating Redwood RunMyJobs (formerly SAP CPS / Redwood Server) process definitions, chains, schedules and queues to Dagster. Use when the user mentions migrating, porting or converting RunMyJobs or Redwood jobs to Dagster, wants to assess such a migration, or asks what a RunMyJobs construct maps to in Dagster. Load dagster-expert alongside this skill for Dagster specifics.
---

# RunMyJobs to Dagster migration

## Install first

```
uv sync --extra dev        # in this skill's directory: click, PyYAML, defusedxml, plus dagster, dagster-dg-cli and dagster-community-components (0.10.328 or later: the converter writes fields first released there, and its tests and the generated projects were run on it)
```

| Feature | Needs |
|---|---|
| `extract`, `inventory`, `convert`, `report`, `status`, `snapshot`, `env-example`, `cutover` | the base install only (no Dagster) |
| `validate`, `accept`, `equivalence`, running the generated project | the `dev` extra (dagster, `dg`, the registry); generated projects pin their own copy in their `pyproject.toml` |
| `fetch-ext`, `extract-json` | `RMJ_API_KEY`; `fetch` needs `RMJ_PASSWORD` (source-side only, never needed at run time) |
| SQL, mail, SAP and dbt Cloud steps in the generated project | `RMJ_CONN_<NAME>`, `SMTP_*`, `SAP_*`, `DBT_CLOUD_*` in your deployment's environment configuration or secret store; `env-example` lists the names the project reads |

Tests: `uv run --extra dev pytest -q` (about 22 minutes on Windows; the `accept` tests need `dg`). On registry 0.10.235: 260 tests, none skipped on Windows with Git for Windows installed (the generated steps call Python, not POSIX tools; the Perl and ksh tests use the `perl` and `sh` on PATH and skip only where neither exists); on Linux the two CMD tests skip (they need cmd.exe); the `tests/test_sap_xbp.py` tests use a fake XBP system written from SAP's documentation, not a live SAP system.

Migrate honestly and incrementally: RunMyJobs stays authoritative until parity is shown, every source object gets an explicit disposition, and semantic differences are documented, never papered over.

A deterministic CLI enumerates and converts (so completeness does not depend on you); you handle the judgment calls the converter flags.

## Hard rules

1. **Stubs must be loud, never quiet.** Every unit is translated, translated with a stated caveat, or a stub that fails with `RMJ-CAVEAT: <reason>`. A stub keeps its place in the chain (dependencies, schedule, pool), so the project loads and the gap shows up in the report and in the run. A body that just returns success is never acceptable. Stub units stay pending until ported or deferred with a reason.
2. **No silent omissions.** Every manifest unit ends `complete` or `deferred (reason)`. `status summary` exits nonzero otherwise. Run it before claiming done.
3. **Do not invent Redwood semantics.** `reference/mapping.md` lists what is verified and what is not. Anything outside it gets checked against the Redwood documentation (or a real export) before you rely on it, and the finding is recorded.
4. **Fix classes, not instances.** If the same conversion pattern fails repeatedly, fix the converter (or the mapping rule), regenerate, and re-validate. Do not hand-patch each unit.
5. **State losses plainly.** Preconditions, calendars and status handlers that are not enforced are listed in the report as behavior changes (a "degraded" caveat).
6. **Prefer registry components.** `--output components` writes `dagster-community-components` YAML (`ShellCommandAssetComponent`, `SqlAssetComponent`, `TaskChainAssetComponent`, `EmailSendAssetComponent`, `SapJobTriggerAssetComponent`, `DbtCloudTriggerJobComponent` with `DbtCloudResourceComponent`, `CronScheduleComponent`, `FilesystemMonitorSensorComponent`; generated projects pin registry 0.10.217 or later, `MIN_REGISTRY` in `convert.py`). Generated Python is for what no component covers (stubs, and a mail body that holds a `$placeholder` only a run-time value could fill). `--output python` (the CLI default) keeps one generated module but writes a registry component, under `defs/components/`, wherever generated Python would lose behaviour: SAP jobs, calls with a `run_window`, file events, and schedules with an end date or a calendar condition (the schedule and sensor run the generated job by name); without those its output is as before and does not need the registry. When the same gap recurs, ask for a component (`reference/component-wishlist-open.md`) instead of growing generated code.

## Workflow

### Phase 0: Input

The tool consumes an intermediate YAML model. For a real export, extract it from the CAR (a directory or a `.car` zip):

```
runmyjobs-to-dagster extract path/to/car --out model.yaml
```

The extractor reads process definitions today (verified against a real sample). Redwood's own public exports (five Apache-2.0 repositories, the only ones a GitHub search found; vendored in tests/fixtures/redwood_public and run by tests/test_redwood_public.py) add Tables, Report objects, table loops, a Trigger, Libraries and RedwoodScript examples. Chains are parsed and checked against three real exports (tests/fixtures/car_chains, car_plan_to_produce, car_isu): steps and calls in order, call parameters (literals and references to the caller's parameters), wait events, call and step time-window preconditions, status handlers (restart, mark completed, raise error), chain parameters, event definitions, and chains embedded inside a call (`System_Internal_Chain<n>` wrappers, read from direct children so their steps are not mixed into the parent). A call to another chain is inlined as assets named after the call. Queue limits and submit frames (bound to targets through job groups) are still parsed from the data model reference only (unverified XML shape; the extractor warns). Calls to RunMyJobs built-ins are mapped without a definition in the export: `System_DoNothing` is a no-op step, `System_Sleep` a real wait of its `Milliseconds`, `System_Mail_Send` a real SMTP step (`EmailSendAssetComponent`, or `run_mail` in python output; `SMTP_*` env vars; attachments are not sent), `SAP_AbapRun` and `SAP_BW_ProcessChain` a `SapJobTriggerAssetComponent` (job name, ABAP program and ABAP variant passed; any other call parameter named in the note) and other `SAP_*` jobs loud stubs that keep their parameters; any other missing definition is a stub saying to export it. Definition types: BASH/KSH/SH/shell and Python run as commands; PERL, CSH/TCSH and PS1/POWERSHELL run their interpreter on a temporary copy of the script from the shell component (no interpreter field there, so the code location needs bash and the interpreter; parameters become variables of the script's language); SQLPLUS pipes the script to `sqlplus -s -L /nolog` with the connect string from `RMJ_SQLPLUS_<NAME>`; JDBC becomes a SQL asset on `RMJ_CONN_<NAME>`; CMD stays a loud stub (the registry shell component always runs `/bin/bash`); RedwoodScript is a loud stub with its source; anything else is a loud stub naming its type (these newer types are mapped from Redwood's type names; no real export sample has them). Status handlers: restart becomes a retry, mark completed logs the failure and continues (shell and Python steps), raise error is the normal failure with its message in the note, go-to-step is reported. A step or call precondition on a built-in weekly window (`System_Week_<Day>`, `System_Week_WorkDays`) with an IANA time zone becomes a `run_window` on the call (`00:00-24:00 <tz> <days>`: the asset skips on other days); one on `System_Month_End` or `System_Month_LastWorkDay`, a custom window or an expression stays a named "not enforced" caveat (the registry has no "only on" rule for month days). TimeWindow objects themselves and events are not resolved yet: any object type the extractor does not read is recorded in the model (`unparsed_objects`) and becomes a pending `unparsed_object` unit in the manifest, so it cannot be dropped silently; write a time window's hours, days and closed dates into `run_window` and `run_window_exclude_dates` by hand (file events can be written by hand in the model under `file_events:` with `target`, `directory`, `pattern`, `poll_seconds`, `min_size_bytes`, `min_age_seconds`, `stable`; the converter turns each into a `FilesystemMonitorSensorComponent` that starts stopped, plus its own job in `defs/jobs.py`); anything skipped is named in a warning. Schedules may be absent from a CAR export, so the extractor warns when none are found. Given only a job listing (HTML report), run `runmyjobs-to-dagster inventory-html <report.html>` to size and triage it (the model-to-manifest command is `inventory`); `docs/first-week-asks.md` lists what to request next. The converter recognises steps that call `JD_dbt_Cloud_Job_Trigger` (dbt Cloud) or an `HVR`/`LDP` refresh definition and notes them as heuristic. For definitions without a CAR export use `fetch-ext` then `extract-json` (Inbound REST Extension, API key in `RMJ_API_KEY`; exact JSON shapes from its swagger, but no schedule or time-window endpoints; user setup steps are in `docs/rmj-api-setup.md`). `runmyjobs-to-dagster fetch <base-url> --user U` (password in `RMJ_PASSWORD`) pulls objects from an on-premises built-in REST interface into a directory that `extract` reads; it is untested against a live server and unavailable on SaaS. A call parameter set by a RunMyJobs expression (`=...` or `${...}`) is not evaluated: it is passed as an empty string and the unit needs review (it used to arrive as its own text). A step that loops over a Table (`loopOverNextJobChainStep`) and drives one column into the next step becomes static partitions keyed by that column's values, with the driver step removed, when the Table is in the export and the chain has no schedule; otherwise the loop is named on the chain. A Report definition is a stub that keeps its query and says to rebuild it on Dagster's run history or retire it. Trigger and Table objects get specific hints, and Application and Partition objects (folders) are not gaps. If a skipped object matters, get a sample of it and extend `extract_car.py` against that sample (never guess the XML). `runmyjobs-to-dagster sample` writes a hand-written example model.

If the customer's RunMyJobs MCP server is connected (and no CAR export is available), follow `reference/mcp-extraction.md`: read-only tools only, raw responses saved for audit, hypotheses about queues, chains and schedules checked and recorded, and the result checked with `runmyjobs-to-dagster validate-model`.

### Phase 1: Inventory (read-only)

```
runmyjobs-to-dagster inventory model.yaml --out migration_manifest.json
```

Each unit lists its source object, the Dagster artifact it will become, and a classification: MECH (converter output expected correct), JUDG (needs a person or you to confirm or fix), NONE (no automatic translation).

### Phase 1.5: Go/no-go

MIGRATION.md ends with a per-chain **Needs your input** checklist (also kept in the manifest, so `report` reproduces it). Put those questions to the customer; the answers (partition keys, owners, event producers, window hours, connection details) are what the converter cannot read from an export.

Before generating anything, review the JUDG and NONE units against what this team depends on (precondition-gated steps, named calendars, event-driven chains, RedwoodScript volume, connector job types such as SAP). Record the outcome in the report: migrate, migrate with conditions (the common case), or do not migrate yet with the specific unmitigated gaps named.

### Phase 2: Convert

```
runmyjobs-to-dagster convert model.yaml --out-dir out --pkg my_migrated --output components   # or --output python
cd out && uv sync
```

`--output components` (recommended) writes one `defs.yaml` per chain or application with a registry component for each call and each schedule; a linear chain of shell, script, SQL, Python, mail and SAP background-job steps whose queue and time window agree becomes ONE `TaskChainAssetComponent` (one asset, stops at the first failed step unless the step has `continue_on_failure`; each step keeps its own timeout and retries; `--chains assets` turns this off). Any chain with parallel calls, different queues or windows, or a dbt Cloud, HVR or stub step keeps one asset per call, and MIGRATION.md says why. Shell steps take `success_exit_codes` (from the return-code mapping), and a `run_window` (hand-written in the model, `HH:MM-HH:MM tz days`, plus optional `run_window_exclude_dates`, `run_window_only_on`, `run_window_holidays` and `run_window_holiday_calendar`) skips instead of failing outside the window or on an excluded date. SQL steps read a SQLAlchemy URL from `RMJ_CONN_<NAME>` through the component's own `connection_env` (no generated resource). SAP_AbapRun and SAP_BW_ProcessChain become `SapJobTriggerAssetComponent` (with a generated `SapRFCResourceComponent`; never run against a live SAP system), and System_Mail_Send becomes `EmailSendAssetComponent` over `SMTPResourceComponent`; a recipient or subject the caller supplies becomes `to_env_var` / `subject_env_var` (`RMJ_MAIL_<ASSET>_TO`) and run config `ops.<asset>.config.to` overrides it (a body supplied at run time is run config `body` / `html_body`; a body with a `$placeholder` stays a generated step). dbt Cloud jobs are one asset each by default (the project's per-model assets are switched off); `--dbt-model-jobs 7,12` (or `"models": true` on a job in the job list) keeps per-model lineage, checks and events for those jobs, as a second component instance. A dbt Cloud step becomes the component's mirrored executable job asset when `convert --dbt-jobs dbt_jobs.json` (from `fetch-dbt-jobs`) has its job id; otherwise it is a `DbtCloudTriggerJobComponent` asset (python output: a generated `run_dbt_cloud` step). Submit frames become `CronScheduleComponent`s with the time zone and `end_date`; a last day of the month, or a first or last business day (Monday to Friday, minus the schedule's `holidays` / `holiday_calendar` when the model has them), is a candidate-day cron plus `calendar_condition`. A month-end or last-workday precondition is `run_window_only_on`; a Perl, CSH, KSH, PowerShell or CMD definition is the shell component's `interpreter` + `script`; an Error handler that marks the job Completed is `continue_on_failure`; a `System_Sleep` with a literal duration is a `WaitUntilAssetComponent`. Python output is one generated module plus the registry components named in hard rule 6; both outputs are dry-run by gate 4.

### What the output looks like (idiomatic Dagster, 2026-12-13)

- **One folder per pipeline.** Each chain (or the standalone processes of an application) gets `defs/<chain>/`. Python output: `defs/<chain>/<chain>.py` (its assets, its job and schedules) with its registry components in `defs/<chain>/components/defs.yaml`. Components output: `defs/<chain>/defs.yaml`, plus `defs/<chain>/components/defs.yaml` and `defs/<chain>/<chain>_steps.py` only when the chain also needs generated Python. Project-wide components stay in `defs/integrations/`, `defs/dbt_cloud/`, and `defs/rmj_event/` (the event catalog and, as a second document of the same `defs.yaml`, the automation rule). There is no `defs/runmyjobs.py` or `defs/python_assets/` any more.
- **No no-op assets.** `System_DoNothing` calls (and `System_Sleep` of 0 ms) are placeholders or join points: no asset is written; the steps after one depend on the steps before it. A no-op that waits for an event is kept (the wait is behaviour), and a chain made only of no-ops keeps one asset. Each removed call is still a report row (`(none: no-op removed)`).
- **Pipeline-to-pipeline links depend on the upstream pipeline, not on an output asset.** When a definition of the export raises the event another pipeline waits for (`raise_events: [{event, on: Completed}]` on a chain or process, read from `JobDefinitionRaiseEvent` or hand-written: no export sample shows that XML, so the extractor does not read it), or writes the file another pipeline's file event watches (its hand-written `outputs` holds a path in the event's directory matching the pattern), the waiting assets depend on the upstream pipeline's **terminal assets** (a chain's assets nothing else in it depends on; for a file, the step that writes it) and carry an `AutomationConditionApplicatorComponent` rule (`all_of_updated_since_last_run`), so they run when the upstream pipeline finishes. No event asset or sensor is written for that link.
- **Events with no raiser in the export are external assets.** `rmj_event/<event>` in an `ExternalAssetCatalogComponent`; raise one by reporting a materialization (`POST /report_asset_materialization/rmj_event/<event>` or GraphQL `reportRunlessAssetEvents`). The assets that wait get the same automation rule; `definitions.py` calls `defs_with_automation_rules(__file__)`. A chain's scheduled job holds only the assets before the wait; turn on the automation condition sensor.
- **Python steps run in a Dagster Pipes session** (python output): a script runs as before, and may report back with `dagster_pipes.open_dagster_pipes()` (metadata lands on the asset). **Generated SQL steps take their database as a resource**: `defs/rmj_connections.py` binds `RmjSqlConnection(url=dg.EnvVar("RMJ_CONN_<NAME>"))`, read when a run starts (every run of a job that includes a SQL step needs the variable set).
- **Runs of one frame never overlap.** Every schedule is a `CronScheduleComponent` with `if_running: skip`, in both outputs.
- **A frame plus a wait event is one rule, not a schedule.** `cron_and_all_deps_updated` starts the first assets when the frame's time has passed and every event was raised; the sensor `default_automation_condition_sensor` must be on.
- **Values given at launch.** A parameter with no value in the export is run config (`env_from_config`); a mandatory one stops a run that does not give it, a scheduled run included, so ask for the value or put it in the YAML before turning the schedule on.
- **Opt-in run-date partitions.** Hand-write `partitions: {type: daily|hourly|weekly|monthly, start: YYYY-MM-DD, timezone, end_offset, param: <the parameter that carried the run date>}` on a chain: shell, task chain and SQL components get `partition_type` / `partition_start` / ..., the run-date parameter becomes `{partition_key}` (with `template_vars: true`, so the `RMJ_PARAM_*` env var gets it too), python output uses `dg.DailyPartitionsDefinition` etc., and the chain's schedules are partitioned `CronScheduleComponent`s (each tick runs the latest finished partition; backfills from the UI). A Python step whose script takes the run date stays generated Python.
- **Opt-in key paths.** `convert --asset-keys path` names a chain step's asset `chain/step` (a key path, so the catalog folds each chain into a folder) instead of `chain__step`. It renames every chain step's asset: choose it before the first production run.
- **The full RunMyJobs source is asset metadata** (`runmyjobs_source`, through `post_processing` on components); the `runmyjobs_source` tag is a shortened (63-character) searchable copy.
- **Operations, after cut-over:**
  - *Freshness.* A scheduled pipeline's terminal assets (not those driven by events) get a time-window freshness policy: overdue after the longest gap between its schedule's ticks plus a quarter of it (at least an hour), so a missed or failed run shows on the asset and can alert (Dagster+). Every asset component takes it as `freshness_max_lag_minutes` (shell and task chain since 0.10.227; SQL, email, SAP, wait and dbt Cloud since 0.10.230); generated Python as `dg.FreshnessPolicy.time_window`. End-dated schedules and crons the converter did not write get none.
  - *Closed run windows.* A windowed component writes `on_window_closed: continue` (0.10.230): outside its window it does no work and materializes marked skipped (metadata `skipped: true`, `skip_reason: window_closed`), so the steps after it still run, as RunMyJobs goes on past a skipped call. Write `on_window_closed: skip_downstream` on a process or chain in the model to stop the steps after it instead. Python output enforces a window only where the call is written as a registry component.
  - *Tolerated failures.* A step RunMyJobs marks completed on error carries on (`continue_on_failure` / `ignore_failure`) and gets the asset check `tolerated_failure` (WARN), which fails when the latest materialization recorded a failure. Registry components declare it themselves (`failure_check: warn`, 0.10.230), so components output needs no Python for it; generated Python steps get the same check from the runtime (`rmj_tolerated_failure_check`).
  - *Run metadata.* Generated shell, SQL and Python steps record the rendered command, duration, exit code, output tail and partition key on every materialization (a Python script's own Pipes metadata wins); the registry components record their own (exit code, output preview, step results).
  - *Owners.* Hand-written `owners: [team:x | email]` on a chain (its assets) or a process (wins over the chain); checked when the model loads.
  - *Code versions.* Every asset gets a code version hashed from what it runs (command, script, SQL and parameters; a component's attributes), so an edit marks the asset and its downstream changed.
- **A closed run window skips the steps after it in Dagster** (RunMyJobs goes on). Asked of the components as `on_window_closed: materialize` (`reference/component-wishlist-open.md`, row A).

This writes a Dagster project, `migration_manifest.json` and a first `MIGRATION.md`. The report's pool section lists the `dagster instance concurrency set` commands for the queue limits; apply them (and enable run monitoring so cancelled runs free their slots) before running anything, because a pool has no limit until one is set.

### Phase 3: Validate (gates)

```
runmyjobs-to-dagster validate out --advance
```

- Gate 1: generated Python compiles.
- Gate 2: `dg list defs --json` loads the definitions.
- Gate 3: loaded assets, dependencies, jobs and schedule crons match the manifest.

- Gate 4 (opt-in, `--execute`): runs every asset once with `RMJ_DRY_RUN=1`. Commands and SQL are rendered and logged, not executed; scripts are compiled; Dagster exercises dependencies, pools and retries. A stub must fail with `RMJ-CAVEAT` and nothing else may fail. Both outputs support it: the python runtime honors the flag, and every generated registry component carries `dry_run: "{{ env.RMJ_DRY_RUN == '1' }}"` (the registry's own `dry_run` field, resolved when the definitions load; there is no project subclass). A registry component without that switch would run the real commands, so gate 4 refuses it. A mail asset whose recipient comes from an env var gets a placeholder value for the dry run.

`--advance` marks passing MECH units complete (with `--execute`, only those whose asset also ran). A MECH unit passing means the structure matches the source model and the step rendered and ran without error, not that its behavior matches RunMyJobs.

### Phase 4: Resolve flagged units

For each pending JUDG or NONE unit: read its notes, fix or port it (RedwoodScript to Python, preconditions to schedule windows, sensors or skip logic, status handlers to retries or run-failure sensors), re-run `validate`, then:

```
runmyjobs-to-dagster status advance migration_manifest.json U005 --evidence "ported; validate passes; <what you checked>"
runmyjobs-to-dagster status defer   migration_manifest.json U009 --reason "SAP connector job; needs a separate integration"
```

If a gate fails, retry with the validator output in context (cap around ten attempts, then defer with the failure class).

### Phase 5: Side by side, then cutover

Run Dagster alongside RunMyJobs on the same logical window. Compare run results and timing (row counts, file outputs, durations). The `runmyjobs_integration` component's reconciliation job is a starting point for drift checks. Cut over per application or chain: pause the RunMyJobs submit frame, enable the Dagster schedule; rollback is the reverse. Nothing is paused or enabled without the owner's explicit approval, one chain at a time.

```
runmyjobs-to-dagster env-example out --model model.yaml                      # out/.env.example (names only, never values) + out/env-resources.md (variable -> Dagster resource)
runmyjobs-to-dagster cutover model.yaml out/migration_manifest.json --project out --out-dir cutover   # one checklist per chain + cutover-index.md
```

Each checklist starts with blockers (any unit not complete, any stub), then secrets by name, pool limits, the schedule and sensor check, the behavior that changed, the cutover and rollback steps, and the customer questions. Both commands only write text.

**Resource-first.** A step that calls a service (database, mail server, SAP, dbt Cloud, HTTP, cloud storage) uses a Dagster resource, and the call is plain Python inside the asset: a registry `*_resource` component (`sql_url_resource`, `smtp_resource`, `sap_rfc_resource`, `dbt_cloud_resource`, `http_resource`) or an integration-library resource first; a small shim or a loud stub only when neither exists. Check names and fields against the installed package (`dagster-component info/schema`), never from memory. `env-resources.md` maps each variable to its resource.

### Verdicts and what a pass means

No run of the RunMyJobs original is compared anywhere in this skill, so none of its results is a behavior verdict. `validate` and `accept` say the structure, schedules, pools, retries and commands match the model and the project loads and, where safe, runs. `equivalence` compares the two routes against the model's facts, not against RunMyJobs runs. When you do run both systems side by side, record each unit as one of: equivalent; equivalent with differences (name them); fails the same way as the source; source could not run (not a pass and not a failure); not comparable. State what the comparison did not observe (side effects, timing, calendars, events).

- **Training and held-out.** Every fixture under `tests/fixtures` was read while the extractor and converter were built, so all of them are training data and there is no held-out corpus. A conversion rate over them says nothing about unseen estates; the first held-out evidence is the customer's own export. Count units per source (not one big chain) when quoting a rate.
- **Harness first.** Before blaming the converter for a failed gate or dry run, check: `RMJ_DRY_RUN` set or unset as intended, a missing `RMJ_CONN_<NAME>`, `end_date` already past on a schedule, a retry delay making a test slow, a model with no chains or no schedules (the extractor warns), and a baseline that ran nothing.
- **Regression guard.** `runmyjobs-to-dagster snapshot check` converts every fixture, compares each unit with `reference/verdict-snapshot.json` (classification and caveat, structural only) and exits 1 when a unit got worse or disappeared. After an intended improvement run `snapshot save` and review the diff.

### Phase 6: Report

`status summary` must pass. Then:

```
runmyjobs-to-dagster report migration_manifest.json --out MIGRATION.md
```

The report states: the go/no-go outcome, every disposition, schedule equivalence (source frame vs. cron and time zone), what was deferred and why, and the behaviors that changed.

## Two routes: convert (default) and rewrite

| | `convert` (default) | `rewrite` (opt-in, per unit) |
|---|---|---|
| What it does | transforms the extracted model one object at a time, deterministically | analyzes the unit into a facts-only spec, generates a prompt, you write the Dagster project from scratch (with `dagster-expert` and `dagster-community-components`), gates accept or reject it |
| Use it for | everything it translates (MECH units), and as the first pass over the whole estate | units the converter **stubs or degrades** (RedwoodScript, a "last day of month" frame, a precondition you can now enforce), redesign-heavy chains, pilots where idiomatic output matters |
| Cost | none per unit (no model) | model effort per unit: read a spec and prompt (about 4,000 to 6,000 tokens of input for the small units measured, an estimate; output and iterations were not measured), search the registry, write, iterate on the gates; about 30 s per `accept` run. Details and what was not measured: `reference/rewrite-route.md` |
| Fallback | | the converter's output stays the reference draft and the fallback; a rewrite that fails a gate stays deferred |

Both routes share the manifest and the completeness rule: `route: converter | rewrite` is recorded per unit, with the rewrite's gate result. Nothing is complete without its gates. If the skill's tiers (inventory, convert, validate) are in your head: they are the same steps for both routes; only Phase 2 differs.

```
runmyjobs-to-dagster convert model.yaml --out-dir out --pkg my_migrated --output components   # the default route, and the reference draft
runmyjobs-to-dagster analyze model.yaml --out-dir rewrite --manifest out/migration_manifest.json   # <unit>.spec.md/.json + ESTATE.md, deterministic
runmyjobs-to-dagster prompt rewrite --project my_rewrite --package my_rewrite --converter-dir out   # <unit>.prompt.md + ESTATE.prompt.md
# ... load dagster-expert and dagster-community-components, follow rewrite/<unit>.prompt.md, write src/my_rewrite/defs/<unit>/ ...
runmyjobs-to-dagster accept rewrite/<unit>.spec.json --project my_rewrite --manifest out/migration_manifest.json   # the gates; exit 0 only when all pass
runmyjobs-to-dagster equivalence rewrite/<unit>.spec.json --converter-project out --rewrite-project my_rewrite   # behavior comparison of the two routes
```

The spec holds only facts (inferred statements are marked *inferred*): every call with its type, resolved parameters and the command or SQL verbatim, parameters and defaults, the order graph, schedules (with the cron the converter derives and the elements it cannot), queues and what is shared, preconditions, status handlers, wait and raised events, partitions (run date, or the rows of a Table a loop ran over), owners, run-window rules, failures RunMyJobs tolerates, parameters set by RunMyJobs expressions, Report queries, the RedwoodScript patterns each script uses (with the definitions it looks up), notification targets, connection names (never values), time zones, what must be preserved, what differences are acceptable, and what the converter does with the unit today. `ESTATE.md` relates the units (chains calling chains, shared queues and definitions, events) so asset boundaries can be chosen across units. The gates are in `reference/rewrite-route.md` (since spec version 2 they also check that every asset holding a call keeps the spec's partitions and owners); the loud-stub rule applies: a rewrite that still contains an `RMJ-CAVEAT` stub fails the gate and the unit stays deferred.

**RedwoodScript is ported on this route, not stubbed.** `analyze` names the patterns each script uses (submit, submit and wait, wait for children, output parameters, locks, table loops, job history, repository administration, plain logic) and `reference/rewrite-patterns/` gives the Dagster shape for each, with a runnable example that `tests/test_rewrite_patterns.py` executes. The patterns come from Redwood's public exports, where every one of the 25 RedwoodScript sources matches one. Scripts that administer RunMyJobs itself (create definitions, hold queues) have nothing to port: they stay stubbed and deferred for a person to retire.

**Or keep it running in RunMyJobs for now: `convert --bridge`** (opt-in, registry 0.10.232). Instead of a stub, each RedwoodScript definition (except scripts that administer RunMyJobs) and each unmapped definition type becomes an asset that submits the definition to RunMyJobs over its Inbound REST API (`runmyjobs_integration`, `api_style: inbound_rest`) and waits for it. Set `RMJ_BRIDGE_ENDPOINT` and `RMJ_BRIDGE_API_KEY`. Bridged units stay "needs review"; the status path has not been confirmed against a real tenant. Port them later with the route above.

## Progress reporting

Every step reports progress two ways, so whatever runs the skill (a Dagster job, CI, a person) sees it in either place:
- **stderr**: one line per update, `MIGRATION_STATUS {"skill": "runmyjobs", "state": "running", "phase": "convert", "units_done": 5, "units_total": 10, "percent": 50.0, "message": "convert: 5/10 complete", ...}`. This line always appears, even when no file is set.
- **a file**: set `MIGRATION_STATUS_FILE=/path/status.json`. The same JSON is rewritten atomically on each update.

`convert`, `inventory`, `validate`, `accept` and every `status` command report on their own. A long step is re-sent every 30 s (`MIGRATION_STATUS_INTERVAL`). The last line says `state` `done`, or `failed` with the error. Fields: `skill`, `state` (running/done/failed), `phase` (inventory/convert/validate/run/report), `phase_index`/`phase_total`, `units_total`, `units_done`, `units_deferred`, `units_stubbed`, `percent`, `current`, `message`, `started_at`, `updated_at`. `MIGRATION_STATUS=off` turns off the stderr lines; the file is still written.

**Report your own steps too.** Between the commands, when you are working through units by hand (writing judgment code, reviewing stubs, running a unit's tests), call:

    python src/runmyjobs_to_dagster/migration_status.py set --skill runmyjobs --phase <phase> --done <n> --total <m> [--current "<unit>"] [--message "<text>"]

At the end, call it with `--state done`, or with `--state failed --message "<why>"`. The command merges into the current file and prints the stderr line. Use the same unit count as the manifest (`status summary` reports it) so the numbers stay consistent.

## Scripts and commands

| Command | Purpose |
|---|---|
| `inventory` | Enumerate source objects of a model YAML into a manifest (read-only) |
| `inventory-html` | Size and triage an HTML job listing (names and descriptions only) |
| `convert` | Generate the Dagster project and manifest |
| `validate [--advance] [--execute]` | Gates 1-3 (and the dry-run gate 4) and manifest comparison |
| `status summary / advance / defer / reopen` | Per-unit state; summary is the completeness gate |
| `report` | Render MIGRATION.md from the manifest |
| `analyze` | Rewrite route: spec per unit and the estate view (read-only) |
| `prompt` | Rewrite route: the prompt per unit and for the estate |
| `accept` | Rewrite route: the acceptance gates; records `route: rewrite` and the gate result in the manifest |
| `equivalence` | Compare the converter's and the rewrite's behavior per unit |
| `env-example` | Names-only `.env.example` and a variable -> resource table for a generated project |
| `cutover` | One cutover checklist per chain (writes text only) |
| `snapshot save / check` | Regression snapshot of per-unit converter results over the fixtures; `check` exits 1 on a worse result |

`reference/component-wishlist-open.md` lists only the open asks for the components repo (checked against 0.10.230: nothing open; asks A to D shipped in 0.10.230 and are adopted); `reference/component-wishlist.md` is the evidence behind it. See `reference/mapping.md` for the object mapping and its verification status, and `reference/dagster-targets.md` for what each Dagster target (pools, schedules, sensors, run-status sensors, declarative automation, freshness policies) does and how to configure it.
