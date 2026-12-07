# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.207** (the released wheel, `~/airflow-eval-scratch/venvs/reg207`, with dagster-dbt 0.29.32 and Dagster 1.13.32). "Run" means executed in that venv (mocked dbt Cloud HTTP, a fake SMTP resource; no live service); "read" means checked in `component.py` or `schema.json`. `component-wishlist.md` is the evidence file (history of what was asked and delivered); this file is only what is still open. Components do not share helpers, so each ask is per component. A field diff of every exported class between 0.10.206 and 0.10.207 shows additions only for the classes this converter emits (plus `EmailSendAssetComponent.body` going required to optional).

## Open

| # | Component | What happens (0.10.207, run) | Ask |
|---|---|---|---|
| 1 | `shell_command_asset`, `sql_asset`, `task_chain_asset`, `sap_job_trigger_asset`, `email_send_asset` (`run_window`) | **STILL OPEN, CHANGED to fail loudly (run)**: the only fields are `run_window` and `run_window_exclude_dates`. `run_window_exclude_dates: [last_business_day]` or `[month_end]` is now REJECTED at validation (`'month_end' is not a valid 'YYYY-MM-DD' date. Named/relative calendar rules (e.g. 'last_business_day', 'month_end') are not supported -- only literal ISO dates`), where 0.10.206 and unreleased main accepted it as a string that silently excluded nothing. Explicit ISO dates still skip (do not fail) on an excluded date (run on 0.10.206). A RunMyJobs time window can reference a named calendar (month end, business days), so the converter still has to write the dates out | A rule such as `last_business_day` or `month_end`, if real exports need it (an explicit date list may be enough if the customer can supply it) |

## Closed in 0.10.207, verified by run (released wheel)

| Old # | Component | Verdict | How verified in 0.10.207 |
|---|---|---|---|
| 2 | `dbt_cloud_resource` with a `dbt_cloud_trigger_job` asset | CLOSED | **run** (mocked `requests.request`): `DbtCloudResourceComponent` (`auth_token_env_var`, `account_id`) wired to the asset form (`asset_name`, `dbt_cloud_job_id`, `dbt_cloud_resource_key`) materialized to success; every call (`POST .../jobs/1/run/`, run poll, artifacts) sent `Authorization: Bearer <token>`. No more "direct access of EnvVar" error. No live dbt Cloud |
| 3 | `dbt_cloud_trigger_job` asset form `pool`, retry policy, `dry_run` | CLOSED | **run**: `pool: p1` and `retry_policy_max_retries: 2` land on the asset's op (`op.pool == 'p1'`, `RetryPolicy(max_retries=2, delay=1)`); `dry_run: true` materializes with no resource registered and no HTTP call. Fields present: `pool`, `retry_policy_max_retries`, `retry_policy_delay_seconds`, `retry_policy_backoff`, `dry_run` |
| 3 (timeout) | `dbt_cloud_trigger_job` step timeout | CLOSED as a field, PARTLY for enforcement | **run/read**: new `step_timeout_seconds` sets the `dagster/max_runtime` tag. On the op-job shape it becomes the run tag, which the run-monitoring daemon enforces. On the asset shape it is an op tag for visibility only; real enforcement needs the same `dagster/max_runtime` tag on the schedule, sensor or launch that starts the run, and the run-monitoring daemon must be enabled (component's own docstring). `poll_timeout_seconds` still bounds only the poll |
| 4 | `email_send_asset` body | CLOSED | **run** (fake SMTP resource): `ops.<asset>.config.body` and `html_body` in run config are sent (`body: 'hello from caller'`, `html_body: '<b>hi</b>'`); with no body anywhere the asset fails. `body` and `html_body` are model fields; `body` became optional (was required), a field change for any generated YAML that relied on it being required |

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

`SapJobTriggerAssetComponent` and `SapRFCResourceComponent` have never been run against a live SAP system (re-checked against 0.10.207: still NOT CHECKABLE here, needs a real SAP system). The three `tests/test_sap_xbp.py` tests (a fake XBP system written from SAP's documentation) pass on 0.10.206; that is not a live-SAP run.
