# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.206** (read in `~/airflow-eval-scratch/venvs/reg206`; run in `~/airflow-eval-scratch/venvs/rmj206`, same release plus dagster-dbt 0.29.32 and Dagster 1.13.32). "Run" means executed in that venv; "read" means checked in `component.py` or `schema.json`. `component-wishlist.md` is the evidence file (history of what was asked and delivered); this file is only what is still open. Components do not share helpers, so each ask is per component.

## Re-checked against unreleased GitHub main (2026-12-04)

Wheel built from `eric-thomas-dagster/dagster-component-templates` main at `e1f50166e` (not on PyPI; pyproject still says 0.10.206), installed with dagster-dbt into `~/airflow-eval-scratch/venvs/regmain`. Rows 2, 3 and 4 are FIXED ON MAIN, NOT YET RELEASED (**run**, mocked dbt Cloud HTTP and a fake SMTP resource); they stay open until a release the converter can pin. Row 1 is STILL OPEN.

## Open

| # | Component | What happens | Ask |
|---|---|---|---|
| 1 | `shell_command_asset`, `sql_asset`, `task_chain_asset`, `sap_job_trigger_asset`, `email_send_asset` (`run_window`) | **STILL OPEN on main** (**run** on regmain: the only fields are `run_window` and `run_window_exclude_dates`; `run_window_exclude_dates: [last_business_day]` or `[month_end]` is accepted at build and is just a string that never equals a date, so it silently excludes nothing; the upstream commit f77969a0c says named calendar rules are deferred). NARROWER. **Run** (0.10.206): `run_window_exclude_dates` skips (does not fail) on an excluded date and runs on another date, on a shell asset and on a task chain. Still open: a RunMyJobs time window can reference a named calendar (month end, business days) and the field takes an explicit list of dates only, so the converter needs the dates written out in the model. | A rule such as `last_business_day` or `month_end`, if real exports need it (an explicit date list may be enough if the customer can supply it) |
| 2 | `dbt_cloud_resource` (`DbtCloudResourceComponent`) | **FIXED ON MAIN, not yet released (commit f77969a0c; run on regmain with mocked HTTP: the asset form wired to the resource materializes successfully and every call sends `Authorization: Bearer <token>`).** Original 0.10.206 finding: **Run** (0.10.206, dagster-dbt 0.29.32, mocked HTTP layer): a `dbt_cloud_trigger_job` asset (`asset_name`, `deps`) wired to this resource fails when materialized: `build_defs` passes `auth_token=dg.EnvVar(...)` to the legacy `DbtCloudResource`, which formats it into the `Authorization` header and raises Dagster's "direct access of EnvVar" error. The same asset with `dagster_dbt.DbtCloudClientResource(auth_token=dg.EnvVar(...))` registered under the same key ran to success and sent `Bearer <token>`. No live dbt Cloud account was used. | Resolve the env var to a string (or use `DbtCloudClientResource`) in `build_defs` |
| 3 | `dbt_cloud_trigger_job` (asset form) | **FIXED ON MAIN, not yet released (commit f77969a0c; run: `pool`, `retry_policy_max_retries`, `retry_policy_delay_seconds`, `retry_policy_backoff` and `dry_run` exist and are wired into the asset form: the asset's op carries `pool: p1` and `RetryPolicy(max_retries=2)`, and `dry_run: true` materializes with no resource registered and no HTTP call). Not added: an op-level timeout (the only timeout is `poll_timeout_seconds`, which bounds the poll, not the step).** Original 0.10.206 finding: **Read** (0.10.206 field list and `build_defs`): with `asset_name` the asset has `deps` and `group_name` but no `pool`, retry policy, timeout or `dry_run`, so a RunMyJobs queue, restart handler and the gate-4 dry run cannot be expressed; the converter keeps its generated Python step for that reason. `schedule` and `tags` apply to the op-job shape only. | `pool`, `retry_policy_*`, `dry_run` on the asset shape |
| 4 | `email_send_asset` | **FIXED ON MAIN, not yet released (commit f77969a0c; run with a fake SMTP resource: `ops.<asset>.config.body` and `html_body` in run config are sent; with no body anywhere the asset fails; `body` became optional, a model-field change from required).** Original 0.10.206 finding: **Read** (`component.py`): the run-config schema holds `to`, `cc`, `bcc`, `subject` only, so a `System_Mail_Send` whose body (`Text`) comes from the caller stays a generated Python step. Not run. | `body` (and `html_body`) from run config or an env var |

See `component-coverage.md` for the per-construct table (what is a component, what stays Python, and why).

## Closed in 0.10.206 (re-verified; not asks)

- Old #2 `email_send_asset`: **run** (0.10.206): with no recipient anywhere the asset fails clearly; `ops.<asset>.config.to` in run config succeeds; `to_env_var` (comma-separated list) succeeds. The converter now emits it for a caller-supplied recipient or subject (`RMJ_MAIL_<ASSET>_TO`, `_SUBJECT`); `run_mail` Python remains only for python output and for a caller-supplied body (open #4). `resource_key` (the SMTP resource) is still required.
- Old #3 `dbt_cloud_trigger_job` as an asset with `deps`: **run**: loads and, with a working resource, runs to success against a mocked API. It is NOT adopted by the converter (open #2 and #3 say why). `asset_name` and `deps` were already present in 0.10.200.
- `dry_run` on every chain component, with `dry_run: "{{ env.RMJ_DRY_RUN == '1' }}"` resolved by Dagster at load: **run** (set: SQL passes with no connection; unset: it runs and fails). The converter's `Rmj*` subclasses are removed.
- `run_window_exclude_dates`: **run** (see open #1).

## Closed in 0.10.200 (not re-run in 0.10.206)

- `pool`, `run_window`, `dry_run`, retry policy and `timeout_seconds` are fields of `shell_command_asset`, `sql_asset`, `task_chain_asset` and `sap_job_trigger_asset` (**run**: model fields read from the installed classes); `email_send_asset` has `pool`, `run_window` and `dry_run` but no `timeout_seconds` (not needed for an SMTP send).
- `shell_command_asset.success_exit_codes` (**read**); `filesystem_monitor_sensor` stability, minimum age and minimum size (**read**).
- Subclassing an exported component name works (**run**: `class My(ShellCommandAssetComponent)` resolves its model). The generated `Rmj*` subclasses were dropped in the 0.10.206 round (see above).

## Converter-side, not asks

`EventAutomationComponent` (`sensors/event_automation`) has `run_status`, `launch_job`, `retry_run` and `emit_event`; mapping status handlers and raise/wait events onto it is converter work that needs real export samples for the XML shapes.

## Not run against the real system (treat as unproven)

`SapJobTriggerAssetComponent` and `SapRFCResourceComponent` have never been run against a live SAP system (re-checked against 0.10.206: still NOT CHECKABLE here, needs a real SAP system). The three `tests/test_sap_xbp.py` tests (a fake XBP system written from SAP's documentation) pass on 0.10.206; that is not a live-SAP run.
