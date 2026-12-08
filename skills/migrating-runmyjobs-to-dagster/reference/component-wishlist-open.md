# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.209** (the released wheel, `~/airflow-eval-scratch/venvs/rmj207` upgraded in place, with dagster-dbt 0.29.32 and Dagster 1.13.32). "Run" means executed in that venv (mocked dbt Cloud HTTP, a fake SMTP resource; no live service); "read" means checked in `component.py` or `schema.json`. `component-wishlist.md` is the evidence file (history of what was asked and delivered); this file is only what is still open. Components do not share helpers, so each ask is per component. A field diff of every exported class between 0.10.207 and 0.10.209 shows one addition for the classes this converter emits (`DbtCloudResourceComponent.dbt_cloud_host`) and nothing removed.

## Open

| # | Component | What happens (0.10.209, run) | Ask |
|---|---|---|---|
| 1 | `shell_command_asset`, `sql_asset`, `task_chain_asset`, `sap_job_trigger_asset`, `email_send_asset` (`run_window`) | **STILL OPEN, unchanged from 0.10.207 (run)**: the only fields are `run_window` and `run_window_exclude_dates` (`Optional[str]`, `Optional[List[str]]`). `run_window_exclude_dates: [last_business_day]`, `[month_end]`, `[month_start]`, `[first_business_day]`, `[Sat]`, `[weekend]` and `[holiday:us]` are all REJECTED at validation (`'month_end' is not a valid 'YYYY-MM-DD' date. Named/relative calendar rules (e.g. 'last_business_day', 'month_end') are not supported -- only literal ISO dates`); a literal ISO date loads. A RunMyJobs time window can reference a named calendar (month end, business days), so the converter still has to write the dates out (its loader rejects anything else with a message pointing here) | A rule such as `last_business_day` or `month_end`, if real exports need it (an explicit date list may be enough if the customer can supply it) |

## Closed in 0.10.209, verified by run (released wheel; mocked HTTP) and ADOPTED by the converter

| Item | Verdict | How verified in 0.10.209 |
|---|---|---|
| `dbt_cloud_resource` raised `KeyError` at load when `DBT_CLOUD_TOKEN` was unset | CLOSED, ADOPTED (gate 4 no longer needs a placeholder token; the note says so) | **run**: the component loads with the token variable unset (`account_id` given); the token is read lazily (`auth_token=dg.EnvVar(...)`, **read**). In the generated project with no `DBT_CLOUD_TOKEN` at all, the project loads and a dry run succeeds (`test_dbt_cloud_host_comes_from_dbt_cloud_host_and_the_token_is_not_needed_at_load_since_0_10_209`). The account id is still an integer read at load: with `DBT_CLOUD_ACCOUNT_ID` unset the load fails |
| `dbt_cloud_resource` had no host field | CLOSED, ADOPTED (`dbt_cloud_host: "{{ env.DBT_CLOUD_HOST or 'https://cloud.getdbt.com/' }}"`) | **run**: the field exists (default `https://cloud.getdbt.com/`); in the generated project with `DBT_CLOUD_HOST=https://emea.example.com/` the mocked trigger request URL starts with that host. No live dbt Cloud |

## Closed in 0.10.207, verified by run (released wheel) and ADOPTED by the converter

| Old # | Component | Verdict | How verified in 0.10.207 |
|---|---|---|---|
| 2 | `dbt_cloud_resource` with a `dbt_cloud_trigger_job` asset | CLOSED, ADOPTED | **run** (mocked `requests.request`, in the generated project: `tests/test_convert.py::test_dbt_cloud_step_runs_through_the_trigger_job_asset_...`): `DbtCloudResourceComponent` (`auth_token_env_var`, `account_id: "{{ env.DBT_CLOUD_ACCOUNT_ID }}"`) wired to the asset form materialized to success; the job POST and the polls carried `Authorization: Bearer <token>`. The resource raises `KeyError` at load when the token variable is unset (so the project needs `DBT_CLOUD_TOKEN` to load, as the workspace component already did). No live dbt Cloud |
| 3 | `dbt_cloud_trigger_job` asset form `pool`, retry policy, `dry_run` | CLOSED, ADOPTED | **run**: in the generated project the asset's op had `pool == 'batch'`, `retry_policy.max_retries == 2` and `dagster/max_runtime` `3600`; with `RMJ_DRY_RUN=1` it succeeded with no HTTP call (`dry_run` from the same environment switch as every other component) |
| 3 (timeout) | `dbt_cloud_trigger_job` step timeout | CLOSED as a field; enforcement is PARTLY | The converter sets `poll_timeout_seconds` = the process timeout (**run**: a mocked run that never finishes fails after the timeout, the asset run fails loudly; this one is enforced inside the asset) and `step_timeout_seconds` = the same value (**run**: tag visible on the op; on the asset shape it is not promoted to a run tag, so real enforcement needs the same `dagster/max_runtime` tag on the launching job or schedule and run monitoring on, per the component's own text: not exercised here) |
| 4 | `email_send_asset` body | CLOSED, ADOPTED | **run** (fake `smtplib.SMTP`, generated project): a chain whose body is supplied at run time is the component with no static `body`; run config `ops.<asset>.config.body` is sent (`'hello from caller'`), no body anywhere fails and sends nothing, a dry run sends nothing. `html_body` takes the HTML (a RunMyJobs Text that starts with `<html` is HTML there; here the caller must use `html_body`: a difference, said in the step's note). A body with a `$placeholder` a run-time value would have to fill stays a generated step |

New findings from adopting them (**run**/read; nothing is blocking): `dbt_cloud_trigger_job` has no `description`, `tags`/`asset_tags`, `owners` or `run_window` field (the converter attaches description and tags with `post_processing` and does not enforce a RunMyJobs window on dbt steps; re-read on 0.10.209: unchanged); `dbt_cloud_resource` takes `account_id` as an integer (the `{{ env.X }}` template resolved to it in the run). The host field and the load-time token error found then were fixed in 0.10.209 (above).

## Closed in 0.10.206 (re-verified; not asks)

- Old #2 `email_send_asset`: **run** (0.10.206): with no recipient anywhere the asset fails clearly; `ops.<asset>.config.to` in run config succeeds; `to_env_var` (comma-separated list) succeeds. The converter emits it for a caller-supplied recipient, subject or (0.10.207) body (`RMJ_MAIL_<ASSET>_TO`, `_SUBJECT`, run config `body`); `run_mail` Python remains for python output and for a body with a `$placeholder`. `resource_key` (the SMTP resource) is still required.
- Old #3 `dbt_cloud_trigger_job` as an asset with `deps`: **run**: loads and, with a working resource, runs to success against a mocked API. It is adopted in the 0.10.207 round (see above). `asset_name` and `deps` were already present in 0.10.200.
- `dry_run` on every chain component, with `dry_run: "{{ env.RMJ_DRY_RUN == '1' }}"` resolved by Dagster at load: **run** (set: SQL passes with no connection; unset: it runs and fails). The converter's `Rmj*` subclasses are removed.
- `run_window_exclude_dates`: **run** (see open #1).

## Closed in 0.10.200 (not re-run in 0.10.206)

- `pool`, `run_window`, `dry_run`, retry policy and `timeout_seconds` are fields of `shell_command_asset`, `sql_asset`, `task_chain_asset` and `sap_job_trigger_asset` (**run**: model fields read from the installed classes); `email_send_asset` has `pool`, `run_window` and `dry_run` but no `timeout_seconds` (not needed for an SMTP send).
- `shell_command_asset.success_exit_codes` (**read**); `filesystem_monitor_sensor` stability, minimum age and minimum size (**read**).
- Subclassing an exported component name works (**run**: `class My(ShellCommandAssetComponent)` resolves its model). The generated `Rmj*` subclasses were dropped in the 0.10.206 round (see above).

## Converter-side, not asks

`EventAutomationComponent` (`sensors/event_automation`) has `run_status`, `launch_job`, `retry_run` and `emit_event`; mapping status handlers and raise/wait events onto it is converter work that needs real export samples for the XML shapes.

## Not run against the real system (treat as unproven)

`SapJobTriggerAssetComponent` and `SapRFCResourceComponent` have never been run against a live SAP system (re-checked against 0.10.209: still NOT CHECKABLE here, needs a real SAP system). The three `tests/test_sap_xbp.py` tests (a fake XBP system written from SAP's documentation) pass on 0.10.206; that is not a live-SAP run.
