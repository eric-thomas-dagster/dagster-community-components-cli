# Open gaps for the components (handoff, gaps only)

**2026-12-14, first written on `dagster-community-components` 0.10.231, re-checked on 0.10.232** (installed from PyPI; the converter's tests run on it).
Found while converting the samples in `tests/fixtures/`. "Run" means seen in a generated project executed by the
tests (stand-ins, no live Control-M); "read" means checked in the component's `component.py` / `schema.json`.
Rows 1-15 come from the converter's gap list; rows 16-22 from running the generated projects. Each row was searched first with `dagster-component search "<words>" --json` (the searches are named) so none is
a component that already exists under another id. Components do not share helpers, so each ask is per component.

Every row is also written per job into the generated `MIGRATION.md` ("Registry gaps hit by this export"),
from the converter's own list, so a real export shows which of these it hits.

## Landed in 0.10.232 (checked against the installed 0.10.232; converter adoption status)

0.10.232 closed every row below except 13. "Adopted" means the converter now writes the new field and the tests run it;
"not yet" means the field exists but the converter still writes the 0.10.231 workaround (a stub, a note or a caveat), so the
generated `MIGRATION.md` may still list the gap. Adopting the "not yet" rows is converter work, not a registry ask.

| # | What landed (field / behaviour) | Converter |
|---|---|---|
| 1 | `controlm_integration` `odate_format` (default `%Y%m%d`) | **adopted**: written explicitly; the run test asserts `"odate": "20260302"` |
| 2 | `controlm_integration` per-job / component `ctm_server` (the order's `ctm`), `host` is the agent again | **adopted** |
| 3 | `controlm_integration` `partition_type: none` (orders with the run's logical date), `partition_end_offset` | **adopted**: `partition_type: none`, so a bridged job rides in scheduled and rule-driven runs |
| 4 | `controlm_integration` `demo_mode` defaults to false, `verify_ssl` (default true) / `ca_bundle_path`, `name_prefix` | **adopted**: `demo_mode` and `verify_ssl: true` written explicitly; one instance, so no prefix |
| 5 | `cron_schedule` `only_on_dates`, `start_date`, `if_running` | not yet (named calendars still ride on `calendar_condition: holiday`) |
| 6 | `automation_condition_applicator` `any_of_updated` preset; calendar conditions on rules | not yet (OR conditions are still AND, noted) |
| 7 | `wait_until_asset` `template_vars`, `min_age_seconds` / `max_age_seconds`, `run_window*`, `retry_policy_*` | partly: `run_window` is now kept (the converter already wrote it; it was dropped before); dated watchers are still stubs |
| 8 | `object_store_copy_asset` `template_vars`, `*_storage_options_env_vars`, `pre_command` / `post_command`, `run_window*`, `freshness_*` | not yet (dated transfers still stubs) |
| 9 | `spark_submit_asset` `pre_commands` / `post_commands`, `run_window*`, `freshness_*` | partly: `run_window` / freshness now kept; pre/post not yet |
| 10 | `ssh_asset` `template_vars`, `run_window*`, `pool`, `dry_run`, `success_exit_codes` | not yet (Run-As jobs still run locally, noted) |
| 11 | `sql_asset` `script_variables` | not yet |
| 12 | `shell_command_asset` `succeed_on_output_pattern` | not yet |
| 14 | `shell_command_asset` `run_as_user` | not yet |
| 15 | `spark_submit_asset` / `sql_asset` dry runs no longer need the master env var / the SQL file | **adopted**: the dry-run test sets no `CTM_SPARK_MASTER` and only the stub fails |
| 16 | `event_automation` `{asset_key}` (and `{partition_key}`) template tokens | not yet (one automation per job remains) |
| 17 | `wait_until_asset`'s op is named after its asset | **adopted**: the `_wait_until_` special case is gone |
| 18 | per-component extras (`dagster-community-components[sql-asset]`, `[object-store-copy-asset]`, `[sftp]`) | not yet (the generated `pyproject.toml` still lists the packages by hand, which works) |
| 19 | `template_vars` `retry_number` / `try_number`, day/hour/week offsets (`{ds:-3d}`), the `template_vars/logical_date` run tag | not yet (`%%RUNCOUNT` and `%%$CALCDATE` jobs are still stubs) |
| 20 | `automation_condition_applicator` `if_not_applied` (`warn` default, `error`) | not yet (the converter always writes `defs_with_automation_rules`, so it is not hit) |
| 21 | `cron_schedule` restricted-day crons with daily partitions | not yet |
| 22 | `object_store_copy_asset` `text_mode` / `newline` | not yet |

## Open (still, on 0.10.232)

| # | Component | Gap | Effect on a Control-M migration today | Ask | Evidence |
|---|---|---|---|---|---|
| 13 | (Dagster core / no component) | A pool slot is one per step: no quantity per step, no shared vs exclusive locks, one pool per step | Quantitative resources with `Quantity > 1`, shared control resources and jobs with several resources are not enforced (noted). Searched: `"semaphore lock concurrency"` -> nothing | A resource-gate component (acquire N units of named counters / shared-exclusive locks before the step, e.g. backed by the instance's concurrency table) | **read** |

## Converter follow-ups (the registry already has the piece; not asks)

Found while building this skill; they need converter work here, not registry work:

- **SAP R/3 and BW jobs -> `sap_job_trigger_asset`** (search `"sap job"`): `Job:SAP:R3:COPY` -> `copy_job`, BW process
  chains -> `process_chain_id`, instead of the bridge. Not mapped yet because the Control-M SAP job field names could
  not be checked against a public sample.
- **`Notify:ExecutionTime` / `Shout EXECTIME` -> `event_automation` `run_duration` trigger**, and **`Notify:DoesNotStart`
  / `Shout LATESUB` -> `absence` trigger**. Today they are notes (late end already becomes a freshness policy).
- **Event-driven file watchers -> `filesystem_monitor` / `s3_monitor` sensors** as an opt-in alternative to the
  blocking `wait_until_asset` step (one run per file instead of a slot held while waiting).
- **Run-As / agent host -> `ssh_asset`** as an opt-in mode once row 10 is closed.

## Not gaps (checked)

- **Mail and shout on job end**: `event_automation` (`step_error` / `asset_materialized` -> `email` / `log`) covers
  them (template tokens: row 16).
- **Month days AND weekdays**: `cron_schedule` holds the month days and `run_window_only_on` (shell / SQL components)
  the weekdays; components without `run_window_only_on` get a note and a gap row in the generated report.
- **Business-day and last-day rules**: `calendar_condition` (`business_day`, `day_of_month:-n`, `first_business_day`).
