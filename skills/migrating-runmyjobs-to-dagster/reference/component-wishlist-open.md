# Open gaps for the components (handoff, gaps only)

Re-checked against `dagster-community-components` **0.10.206** (venv `~/airflow-eval-scratch/venvs/reg206`). "Run" means executed in that venv; "read" means checked in `component.py` or `schema.json`. `component-wishlist.md` is the evidence file (history of what was asked and delivered); this file is only what is still open. Components do not share helpers, so each ask is per component.

## Open

| # | Component | What happens | Ask |
|---|---|---|---|
| 1 | `shell_command_asset`, `sql_asset`, `task_chain_asset`, `sap_job_trigger_asset`, `email_send_asset` (`run_window`) | CHANGED, narrower. **Read** (0.10.206): `run_window_exclude_dates` now exists on `shell_command_asset`, `sql_asset`, `task_chain_asset`, `sap_job_trigger_asset` and `email_send_asset`, which covers an explicit list of excluded dates (holidays). Still open: a RunMyJobs time window can reference a named calendar (month-end, business days), and `run_window` stays `'HH:MM-HH:MM tz [days]'`; the converter keeps a named calendar as a "not enforced" caveat. The exclude-dates behavior itself was not run. | A named-calendar form, or a rule such as `last_business_day`, if the fixtures need it (an explicit date list may be enough for the converter to expand a calendar itself) |

See `component-coverage.md` for the per-construct table (what is a component, what stays Python, and why).

## Closed in 0.10.206 (re-verified; not asks)

- Old #2 `email_send_asset`: **run** (0.10.206, `dry_run`): with no `to` and no recipient anywhere the asset fails clearly at run time (`run success: False`), and with `ops.<asset>.config.to` set in run config it succeeds. `to`, `cc`, `bcc` and `subject` also take `*_env_var` fields (`to_env_var`, `cc_env_var`, `bcc_env_var`, `subject_env_var`) and `subject` is read from run config too; precedence is run config, then the field, then the env var (**read**). The converter's generated `run_mail` Python for a caller-supplied recipient can become the component (converter work). The required `resource_key` (the SMTP resource) is still a required field.
- Old #3 `dbt_cloud_trigger_job`: **run**: `DbtCloudTriggerJobComponent` with `asset_name: trig`, `dbt_cloud_job_id: 1` and `deps: [up]` loads as an asset `trig` that depends on `up`; it has `asset_name`, `deps`, `wait_for_completion`, `steps_override` (a field diff of the exported class shows `asset_name` and `deps` were already present in 0.10.200, so the earlier row saying it was an op-job with no asset form was wrong, not a 0.10.206 change). It was not run against dbt Cloud.
- Old #1 (part): `run_window_exclude_dates` on the four chain components and `email_send_asset`: **read** (see open row 1).

## Closed in 0.10.200 (not re-run in 0.10.206)

- `pool`, `run_window`, `dry_run`, retry policy and `timeout_seconds` are fields of `shell_command_asset`, `sql_asset`, `task_chain_asset` and `sap_job_trigger_asset` (**run**: model fields read from the installed classes); `email_send_asset` has `pool`, `run_window` and `dry_run` but no `timeout_seconds` (not needed for an SMTP send).
- `shell_command_asset.success_exit_codes` (**read**); `filesystem_monitor_sensor` stability, minimum age and minimum size (**read**).
- Subclassing an exported component name works (**run**: `class My(ShellCommandAssetComponent)` resolves its model). The generated `Rmj*` subclasses in `components.py` are now converter work, not a component ask: with `dry_run` on shell, SQL, SAP, email and task chain, they could be dropped (not done; they also read `RMJ_DRY_RUN`).

## Converter-side, not asks

`EventAutomationComponent` (`sensors/event_automation`) has `run_status`, `launch_job`, `retry_run` and `emit_event`; mapping status handlers and raise/wait events onto it is converter work that needs real export samples for the XML shapes.

## Not run against the real system (treat as unproven)

`SapJobTriggerAssetComponent` and `SapRFCResourceComponent` have never been run against a live SAP system (re-checked against 0.10.206: still NOT CHECKABLE here, needs a real SAP system). Two `tests/test_sap_xbp.py` tests fail against the installed registry (see SKILL.md, Install first).
