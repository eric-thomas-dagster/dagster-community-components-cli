# Rules the full edition's converter applies

The full edition of this skill converts an export with scripts. Here you apply the same rules by hand. Each rule below is what the script does, so two people (or two agents) working on the same folder get the same structure. Where this page and [mapping.md](mapping.md) disagree, mapping.md is newer.

## Contents

- [Read everything, name what you skip](#read-everything-name-what-you-skip)
- [Graph and Dummy jobs](#graph-and-dummy-jobs)
- [Asset names and groups](#asset-names-and-groups)
- [How each job starts](#how-each-job-starts)
- [Folder schedules](#folder-schedules)
- [Automation rules](#automation-rules)
- [Resources](#resources)
- [Fields a component does not have](#fields-a-component-does-not-have)
- [Outcomes](#outcomes)

## Read everything, name what you skip

- Every key or XML attribute you do not translate is a finding in the spec (`<FOLDER>/<job>: property <key> (<Type>) not read`), never a silent skip. The script lists every unread key; do the same with the inventory commands in [export-formats.md](export-formats.md).
- Connection profiles: drop every field whose name contains `password` (or key, token, secret) when you copy a profile into the spec.
- A sub-folder with `ReferencePath`: copy the referenced folder's jobs into it before anything else ([export-formats.md](export-formats.md#shared-folders-referencepath)).
- `Flow` entries that name no job of the folder are findings.
- Folder-level objects: resources go on every job; `WaitForEvents` on the first jobs (no Flow predecessor, no own waits); `AddEvents` on the last jobs (no Flow successor); `If` / `Notify` describe the folder's own end ([mapping.md](mapping.md#on-do-actions-and-notifications)).

## Graph and Dummy jobs

1. Producers: for each condition, the jobs that add it on OK (`AddEvents`, `OUTCOND +`, `Event:Add` / `DOCOND` in an `If OK`). Jobs that add it on another status are *failure producers*.
2. For each wait: deps on every producer (not itself). Several producers: Dagster waits for all of them (note it). Only failure producers: the waiter is started by an `event_automation` (`step_error` -> `materialize`), not by deps. No producer at all: external asset `ctm_condition/<condition in lower snake case>` and a dep on it.
3. `Flow` `Sequence: [A, B]`: B depends on A (`OTHER_FOLDER:A` names another folder's job). Then look for loops across Flow and conditions: a loop is broken as in [mapping.md](mapping.md#order-flow-and-conditions), before you write any `deps`.
4. `Run` / `DOFORCEJOB` actions: the target is started by an `event_automation` from the forcing job's status. Forcing one job lists only that job: nothing after it is ordered. Forcing a folder (no job name) lists **all** its jobs in `asset_keys`: a materialized asset does not start the ones after it, and deps give the order inside the run. A target not in the export is a finding.
5. Dummy jobs and `RunAsDummy: true` get no asset. Repeat until nothing changes: a dep on a Dummy is replaced by the Dummy's own deps, and the waiter also takes the Dummy's external-condition deps.

## Asset names and groups

- Name: `<folder>__<job>`, each part in lower snake case (every run of non-alphanumerics becomes `_`, trimmed). A part that would start with a digit gets the prefix `j_`.
- Jobs with the same name in different sub-folders of one folder: every one of them uses the whole path (`<folder>_<subfolder>__<job>`), so no name depends on the order of the file.
- `group_name`: the folder path joined with `__` in lower snake case (`fin_eod`, `fin_eod__intraday`).
- `description`: the Control-M Description, then `[Control-M: <FOLDER>/<sub>/<job>, <Type>]`.

## How each job starts

Decide in this order; the first that matches wins:

1. Started only by another job's NOTOK or a force action -> `event_automation` `materialize` (no schedule).
2. `Confirm` -> manual (an operator materializes it).
3. Cyclic -> its own cyclic schedule ([scheduling.md](scheduling.md#cyclic-jobs)).
4. Folder `OrderMethod: Manual` -> manual.
5. No day the schedule can hold and no deps -> manual.
6. Waits for a job in another folder, an external condition, or a job decided in 1-4 (or by this rule) -> automation rule. Repeat until no job changes.
7. Otherwise scheduled. A scheduled job whose scheduled upstreams all have the **same days** rides in their run; if any upstream has different days, it becomes rule-driven (rule 6's `cron_and_all_deps_updated` at its own order time). With the **same days but a later FromTime** choose by what an early upstream should do: a `wait_until_asset` gate in the folder's run when the whole chain runs every time (simplest, but it holds a run slot while it waits); the rule when the job must also run after the upstream was rerun by hand the same day.

## Folder schedules

- Group the scheduled jobs that have no scheduled upstream by (days and calendar rule, FromTime). Each group is one `cron_schedule` per cron the rule needs, named `<folder_id>_schedule_<n>`, numbered in order across the folder.
- Its `asset_keys`: the group's jobs, every scheduled job downstream of them with the same days whose scheduled upstreams are all in the run, and their FromTime gates.
- Time zone: the first job's `TimeZone` (else folder, Defaults, server); unknown codes are findings.
- Every schedule: `default_status: STOPPED`.

## Automation rules

- One rule per distinct (kind, cron, ignored deps, time zone, calendar), with `selection` = the waiting assets as `key:"<a>" or key:"<b>"`, named `controlm_wait_<n>`.
- Kind: the job has a schedule -> `cron_and_all_deps_updated: <its first schedule's cron>`; all its in-conditions OR, ungrouped -> `any_deps_updated_since_cron: <cron>` instead. No schedule -> `preset: eager` (all OR: `preset: any_of_updated`).
- `updates_reset_cron`: the New Day time, on every `cron_and_all_deps_updated` rule whose conditions are ODAT, unless the wait can cross New Day ([scheduling.md](scheduling.md#waiting-jobs-and-new-day)).
- `cron_timezone`: the job's time zone. Calendar: a named calendar -> `calendar_condition: holiday` + `holidays: <its dates>`; else the schedule's `calendar_condition` and `holidays`.
- Deps whose condition date is not ODAT (`PREV`, `****`, `AnyDate`, `PreviousOrderDate`) go in `ignore_selection`.
- A job with several schedules uses the first for its rule (note it); a weekday gate is not part of the rule (the asset's `run_window_only_on` still applies).
- All rules: one `automation_condition_applicator` in `defs/ctm_conditions/` with `if_not_applied: error`, and `definitions.py` with `defs_with_automation_rules(__file__)`.

## Resources

1. A job *needs the gate* when it asks for a quantity above 1, holds a shared lock, or holds more than one resource.
2. Every resource of a job that needs the gate is *gated*. Then every job (of a component with `resource_gate`) touching a gated resource takes **all** its resources from the gate, so holders exclude each other: `resource_gate: {resource_key: ctm_resource_gate, counters: {<name>: <qty>}, locks: {<name>: exclusive|shared}}`, and no pool.
3. Not gated: an exclusive lock -> `pool: ctm_lock_<name>` (limit 1); else the first quantitative resource -> `pool: ctm_<name>` (limit = its maximum). Any further resource is not enforced (note it).
4. The `resource_gate_resource` counter capacity: the Control-M maximum; until the user gives it, the largest quantity one job asks for, listed as a finding.
5. Bridged jobs hold nothing in Dagster.

## Fields a component does not have

Write only fields in the component's schema. When a behaviour needs a field the component lacks, leave the field out and write the loss: `<Class> has no <field>: <effect>` in the decision record (no `run_window`: the time window is not enforced; no `retry_policy_*`: the rerun limit is not applied; no `pool`: the resource is not enforced; no `freshness_cron`: the late notification is lost). If the missing field is `template_vars` and the text needs a run-time date, the job is a stub.

## Outcomes

| What the job became | Migration log status |
|---|---|
| component with the same behaviour, no decision-record loss | `complete` |
| component, with "not preserved" lines | `complete` (the lines carry the loss) |
| stub (`CTM-CAVEAT`) | `deferred (<reason>)` |
| `controlm_integration` | `bridged (<plug-in type>)` |
| Dummy | `removed (Dummy)` |
| Confirm / manual | `complete` with the header line `not scheduled: <why>` |
