# Open gaps for the components (handoff, gaps only)

Checked against `dagster-community-components` **0.10.200** (venv `~/airflow-eval-scratch/venvs/reg200`). "Run" means executed in that venv; "read" means checked in `component.py` or `schema.json`. `component-wishlist.md` is the evidence file (history of what was asked and delivered); this file is only what is still open. Components do not share helpers, so each ask is per component.

## Open

| # | Component | What happens | Ask |
|---|---|---|---|
| 1 | `shell_command_asset`, `sql_asset`, `task_chain_asset`, `sap_job_trigger_asset` (`run_window`) | **Read.** `run_window` is `'HH:MM-HH:MM tz [days]'` only. A RunMyJobs time window can also be a named calendar or exclude dates (holidays, month-end); the converter keeps these as a "not enforced" caveat. | Optional `run_window_exclude_dates: [YYYY-MM-DD, ...]` (a named calendar can come later), inlined in each of the four components. |
| 2 | `email_send_asset` | **Read.** `to` is a required static list. Three `System_Mail_Send` calls in the fixtures take the recipient from the caller (run config), so they stay generated Python (`run_mail`) instead of the component. There is no field that reads recipients, subject or body from run config or an environment variable | `to`, `cc`, `bcc` (and `subject`) accepted from run config or an `*_env_var`, as other components take `*_env_var` settings | read: model fields |
| 3 | `dbt_cloud_trigger_job` | **Read.** It is a Dagster op-job (`dbt_cloud_job_id`, `wait_for_completion`, `steps_override`), not an asset, so a chain step that triggers dbt Cloud cannot be a component asset with upstream deps; the converter emits generated Python unless `--dbt-jobs` maps the job onto the mirrored asset of `EnrichedDbtCloudWorkspaceComponent` | An asset form (`asset_name`, `deps`) of the trigger | read: model fields (no dbt steps are in the fixtures, so not exercised) |

See `component-coverage.md` for the per-construct table (what is a component, what stays Python, and why).

## Closed (run or read in 0.10.200; not asks)

- `pool`, `run_window`, `dry_run`, retry policy and `timeout_seconds` are fields of `shell_command_asset`, `sql_asset`, `task_chain_asset` and `sap_job_trigger_asset` (**run**: model fields read from the installed classes); `email_send_asset` has `pool`, `run_window` and `dry_run` but no `timeout_seconds` (not needed for an SMTP send).
- `shell_command_asset.success_exit_codes` (**read**); `filesystem_monitor_sensor` stability, minimum age and minimum size (**read**).
- Subclassing an exported component name works (**run**: `class My(ShellCommandAssetComponent)` resolves its model). The generated `Rmj*` subclasses in `components.py` are now converter work, not a component ask: with `dry_run` on shell, SQL, SAP, email and task chain, they could be dropped (not done; they also read `RMJ_DRY_RUN`).

## Converter-side, not asks

`EventAutomationComponent` (`sensors/event_automation`) has `run_status`, `launch_job`, `retry_run` and `emit_event`; mapping status handlers and raise/wait events onto it is converter work that needs real export samples for the XML shapes.

## Not run against the real system (treat as unproven)

`SapJobTriggerAssetComponent` and `SapRFCResourceComponent` have never been run against a live SAP system. Two `tests/test_sap_xbp.py` tests fail against the installed registry (see SKILL.md, Install first).
