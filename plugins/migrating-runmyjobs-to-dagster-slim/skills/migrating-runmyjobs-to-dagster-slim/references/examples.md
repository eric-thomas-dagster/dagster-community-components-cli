# Worked examples

Three units, each with the XML it comes from, the `defs.yaml`, the header and decision record, and a test. The YAML and tests below load and pass on Dagster 1.13.35 with dagster-community-components 0.10.280 (`dg check defs`, `pytest`). Copy the closest one.

## Contents

- [Test helpers](#test-helpers)
- [1. A scheduled chain with a restart handler and a precondition](#1-a-scheduled-chain-with-a-restart-handler-and-a-precondition)
- [2. Script types: Perl, SQLPLUS, JDBC](#2-script-types-perl-sqlplus-jdbc)
- [3. A chain started by an outside event or a file](#3-a-chain-started-by-an-outside-event-or-a-file)
- [Equivalence rows for these units](#equivalence-rows-for-these-units)

## Test helpers

`defs.yaml` reads `RMJ_DRY_RUN` when the definitions load, so a test sets it **before** loading them. `tests/helpers.py` (with `tests/__init__.py`, which `create-dagster` writes):

```python
import importlib
import os


def load(dry_run: bool = True):
    """Load the project's definitions with RMJ_DRY_RUN set first: defs.yaml reads it when it loads."""
    os.environ["RMJ_DRY_RUN"] = "1" if dry_run else "0"
    import <pkg>.definitions as m
    m = importlib.reload(m)
    return m.defs() if callable(m.defs) else m.defs


def force_exit(monkeypatch, marker: str, code: int = 1):
    """Make every command whose text (or script file) contains `marker` exit with `code` instead of running."""
    import subprocess
    real = subprocess.Popen

    def fake(cmd, *args, **kwargs):
        parts = [cmd] if isinstance(cmd, str) else [str(c) for c in cmd]
        text = " ".join(parts)
        for p in parts:
            if os.path.isfile(p):
                try:
                    with open(p, encoding="utf-8") as f:
                        text += f.read()
                except (OSError, UnicodeDecodeError):
                    pass
        if marker in text:
            cmd = f"exit {code}"
            kwargs["shell"] = True
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", fake)
```

(`create-dagster` writes `definitions.py` as a function decorated `@definitions`; with automation rules it is `defs = defs_with_automation_rules(__file__)`. The last line handles both.)

`force_exit` makes a shell call fail (or exit with any code) without editing the YAML: the components run commands through `subprocess.Popen`, and the helper swaps any command whose text or script file contains the marker for `exit <code>`.

## 1. A scheduled chain with a restart handler and a precondition

Source (a small CAR):

```xml
<JobDefinition><Name>NIGHTLY</Name><JobChain><RestartCount>0</RestartCount>
<JobChainStep><Name>extract</Name><SequenceNumber>1</SequenceNumber><RestartCount>2</RestartCount>
<JobChainStepStatusHandler><Action>RestartStep</Action><Status>Error</Status></JobChainStepStatusHandler>
<JobChainCall><SequenceNumber>1</SequenceNumber><JobDefinition type="JobDefinition" path="GLOBAL.EXTRACT"/></JobChainCall></JobChainStep>
<JobChainStep><Name>load</Name><SequenceNumber>2</SequenceNumber>
<JobChainStepPrecondition><TimeWindow type="TimeWindow" path="GLOBAL.BIZ"/></JobChainStepPrecondition>
<JobChainCall><SequenceNumber>1</SequenceNumber><JobDefinition type="JobDefinition" path="GLOBAL.LOAD"/></JobChainCall></JobChainStep>
</JobChain></JobDefinition>
<JobDefinition><Name>EXTRACT</Name><JobDefinitionType type="JobDefinitionType" path="GLOBAL.Shell"/><Script><Source>echo hi</Source></Script></JobDefinition>
<JobDefinition><Name>LOAD</Name><JobDefinitionType type="JobDefinitionType" path="GLOBAL.Shell"/><Script><Source>echo load</Source></Script></JobDefinition>
<JobGroup><Name>JG</Name><JobDefinition type="JobDefinition" path="GLOBAL.NIGHTLY"/><SubmitFrame type="SubmitFrame" path="GLOBAL.SF"/></JobGroup>
<SubmitFrame><Name>SF</Name><SubmitFrameElement><Unit>Days</Unit><EveryNumberOf>1</EveryNumberOf><StartTime>9000000</StartTime></SubmitFrameElement></SubmitFrame>
```

Spec facts: two steps, one call each; step `extract` restarts on Error up to 2 times; step `load` has a precondition on window `BIZ`, which is not in the export; job group `JG` binds frame `SF` (daily, start 9000000 ms after midnight = 02:30) to the chain; no time zone in the export.

Expected behaviour:

| Call | Default run | If `extract` fails every attempt | Source |
|---|---|---|---|
| `extract` | Completed | Error after 3 attempts | read from XML |
| `load` | Completed | not started | read from XML |

`src/<pkg>/defs/nightly/defs.yaml`:

```yaml
# RunMyJobs chain `NIGHTLY` (partition GLOBAL).
#
# NIGHTLY/extract: replaced by `nightly__extract`
# NIGHTLY/load: replaced by `nightly__load`
# SF (submit frame, via job group JG): replaced by schedule `nightly_schedule_1`
# NIGHTLY#handler1 (step extract: on Error RestartStep, RestartCount 2): replaced by retry_policy_max_retries 2 on `nightly__extract`
# NIGHTLY#precondition1 (step load: time window GLOBAL.BIZ): dropped: window BIZ is not in the export; not enforced
#
# Decision record:
# - step order and parallel calls: preserved (nightly__load depends on nightly__extract)
# - schedule: preserved: 30 2 * * * (StartTime 9000000 ms); time zone not preserved: the export names none, UTC assumed
# - status handlers: preserved: RestartStep becomes retry_policy_max_retries 2 (delay 0 in the export)
# - time windows / preconditions: not preserved: BIZ not in the export
# - run as user: preserved (no RunAsUser set)
# - failure semantics: preserved (a failed extract stops load)
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: nightly__extract
  command: echo hi
  retry_policy_max_retries: 2
  group_name: nightly
  kinds: [runmyjobs]
  description: "[RunMyJobs: NIGHTLY/extract, definition EXTRACT, Shell]"
  dry_run: '{{ env.RMJ_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: nightly__load
  command: echo load
  deps: [nightly__extract]
  group_name: nightly
  kinds: [runmyjobs]
  description: "[RunMyJobs: NIGHTLY/load, definition LOAD, Shell]"
  freshness_max_lag_minutes: 1800
  dry_run: '{{ env.RMJ_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: nightly_schedule_1
  cron_expression: "30 2 * * *"
  execution_timezone: UTC
  asset_keys: [nightly__extract, nightly__load]
  default_status: STOPPED
```

Once the user gives the hours of `BIZ` (say 08:00-18:00 Europe/Brussels, weekdays), `nightly__load` gets `run_window: "08:00-18:00 Europe/Brussels mon,tue,wed,thu,fri"` and `on_window_closed: continue`, and the precondition line becomes `replaced by run_window on nightly__load`.

`tests/test_nightly.py`:

```python
import dagster as dg

from tests.helpers import force_exit, load

KEYS = {dg.AssetKey("nightly__extract"), dg.AssetKey("nightly__load")}


def _job(defs):
    return defs.resolve_implicit_global_asset_job_def().get_subset(asset_selection=KEYS)


def test_schedule_matches_submit_frame():
    sched = load().resolve_schedule_def("nightly_schedule_1")
    assert sched.cron_schedule == "30 2 * * *"
    assert sched.execution_timezone == "UTC"


def test_edges_match_spec():
    graph = load().resolve_asset_graph()
    assert graph.get(dg.AssetKey("nightly__load")).parent_keys == {dg.AssetKey("nightly__extract")}


def test_default_run_all_complete():
    res = _job(load(dry_run=False)).execute_in_process(instance=dg.DagsterInstance.ephemeral())
    assert res.success
    assert {e.asset_key for e in res.get_asset_materialization_events()} == KEYS


def test_extract_fails_load_not_run(monkeypatch):
    force_exit(monkeypatch, "echo hi", 1)
    res = _job(load(dry_run=False)).execute_in_process(instance=dg.DagsterInstance.ephemeral(), raise_on_error=False)
    assert not res.success
    assert {e.asset_key for e in res.get_asset_materialization_events()} == set()     # load not started
    assert len([e for e in res.all_events if e.event_type_value == "STEP_UP_FOR_RETRY"]) == 2
```

## 2. Script types: Perl, SQLPLUS, JDBC

Source: three process definitions of application `Types_Demo`, queue `GLOBAL.System`. `Perl_Report` has parameter `OUTFILE` (default `/tmp/rmj_types_demo.txt`) and reads it as the Perl variable `$OUTFILE`:

```perl
use strict;
open(my $fh, ">", $OUTFILE) or die "cannot write $OUTFILE";
print $fh "perl ran\n";
close($fh);
```

`SqlPlus_Stats` runs `SET SERVEROUTPUT ON` / `exec dbms_stats.gather_schema_stats('APP');`; `Jdbc_Purge` runs `delete from staging_orders where loaded = 1`. Each is its own unit (folder).

```yaml
# defs/perl_report/defs.yaml
# RunMyJobs process definition `Perl_Report` (GLOBAL, application Types_Demo).
#
# Perl_Report: replaced by `perl_report`
# System (queue): replaced by pool `system` (dagster instance concurrency set system <n>)
#
# Decision record:
# - parameters: preserved: OUTFILE set from RMJ_PARAM_OUTFILE in a prepended line
# - queues: preserved (pool system; limit set on the instance)
# - schedule: not preserved: no submit frame in the export
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: perl_report
  interpreter: perl
  script: |
    my $OUTFILE = $ENV{RMJ_PARAM_OUTFILE};
    use strict;
    open(my $fh, ">", $OUTFILE) or die "cannot write $OUTFILE";
    print $fh "perl ran\n";
    close($fh);
  env_vars: {OUTFILE: "/tmp/rmj_types_demo.txt", RMJ_PARAM_OUTFILE: "/tmp/rmj_types_demo.txt"}
  pool: system
  group_name: types_demo
  kinds: [runmyjobs]
  description: "[RunMyJobs: Perl_Report, PERL]"
  dry_run: '{{ env.RMJ_DRY_RUN == ''1'' }}'
```

```yaml
# defs/sqlplus_stats/defs.yaml
# RunMyJobs process definition `SqlPlus_Stats` (GLOBAL, application Types_Demo).
#
# SqlPlus_Stats: replaced by `sqlplus_stats`
#
# Decision record:
# - connections: preserved: CONNECT string from RMJ_SQLPLUS_SQLPLUS_STATS (name only)
# - failure semantics: preserved: WHENEVER SQLERROR/OSERROR EXIT FAILURE added
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: sqlplus_stats
  script: |
    sqlplus -s -L /nolog <<SQL
    CONNECT ${RMJ_SQLPLUS_SQLPLUS_STATS:?set RMJ_SQLPLUS_SQLPLUS_STATS}
    WHENEVER SQLERROR EXIT FAILURE
    WHENEVER OSERROR EXIT FAILURE
    SET SERVEROUTPUT ON
    exec dbms_stats.gather_schema_stats('APP');
    SQL
  pool: system
  group_name: types_demo
  kinds: [runmyjobs, oracle]
  description: "[RunMyJobs: SqlPlus_Stats, SQLPLUS]"
  dry_run: '{{ env.RMJ_DRY_RUN == ''1'' }}'
```

```yaml
# defs/jdbc_purge/defs.yaml
# RunMyJobs process definition `Jdbc_Purge` (GLOBAL, application Types_Demo).
#
# Jdbc_Purge: replaced by `jdbc_purge`
#
# Decision record:
# - connections: preserved: SQLAlchemy URL from RMJ_CONN_JDBC_PURGE (the JDBC URL rewritten by the user)
type: dagster_community_components.SqlAssetComponent
attributes:
  asset_key: jdbc_purge
  connection_string_env_var: RMJ_CONN_JDBC_PURGE
  sql: delete from staging_orders where loaded = 1
  pool: system
  group_name: types_demo
  kinds: [runmyjobs]
  description: "[RunMyJobs: Jdbc_Purge, JDBC]"
  dry_run: '{{ env.RMJ_DRY_RUN == ''1'' }}'
```

Tests: the Perl script really runs (a harmless local file write), the database calls run in `dry_run` with no connection set:

```python
import dagster as dg

from tests.helpers import load


def _run(defs, *keys):
    job = defs.resolve_implicit_global_asset_job_def().get_subset(asset_selection={dg.AssetKey(k) for k in keys})
    return job.execute_in_process(instance=dg.DagsterInstance.ephemeral())


def test_perl_report_writes_outfile():
    assert _run(load(dry_run=False), "perl_report").success
    with open("/tmp/rmj_types_demo.txt", encoding="utf-8") as f:
        assert f.read() == "perl ran\n"


def test_database_calls_in_dry_run():
    assert _run(load(dry_run=True), "jdbc_purge", "sqlplus_stats").success
```

## 3. A chain started by an outside event or a file

Source: chain `IS_1A_Read_Bill_Template` waits for event `GLOBAL.Start_ISU_Processing` (`JobDefinitionWaitEvent`), which no definition in the export raises; operators also drop CSV files into `/data/isu/inbox`, which starts the chain (file event, minimum age 60 s). Two calls shown.

The event becomes an external asset (shared, built once), the waiting assets depend on it, and an automation rule starts them once it is reported. The file event becomes a sensor that starts a job over the chain's assets.

```yaml
# defs/shared/rmj_events/defs.yaml
# RunMyJobs events raised outside the export. Whoever raises the event reports a materialization of its asset.
type: dagster_community_components.ExternalAssetCatalogComponent
attributes:
  assets:
    - key: rmj_event/start_isu_processing
      description: "RunMyJobs event GLOBAL.Start_ISU_Processing (raised outside the export): report a materialization when it is raised"
      group_name: rmj_events
```

```yaml
# defs/isu_read_bill/defs.yaml
# RunMyJobs chain `IS_1A_Read_Bill_Template` (two calls shown).
#
# IS_1A_Read_Bill_Template/read: replaced by `isu_read_bill__read`
# IS_1A_Read_Bill_Template/bill: replaced by `isu_read_bill__bill`
# Start_ISU_Processing (wait event): replaced by dependency on `rmj_event/start_isu_processing` + rule `isu_read_bill_on_event`
# INBOX file event: replaced by sensor `isu_read_bill_inbox` starting job `isu_read_bill`
#
# Decision record:
# - events: preserved: the chain starts once the event asset is reported (automation rule all_of_updated_since_last_run)
# - file events: preserved: filesystem_monitor (starts stopped)
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: isu_read_bill__read
  command: echo read
  deps: [rmj_event/start_isu_processing]
  group_name: isu_read_bill
  kinds: [runmyjobs]
  dry_run: '{{ env.RMJ_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.ShellCommandAssetComponent
attributes:
  asset_name: isu_read_bill__bill
  command: echo bill
  deps: [isu_read_bill__read]
  group_name: isu_read_bill
  kinds: [runmyjobs]
  dry_run: '{{ env.RMJ_DRY_RUN == ''1'' }}'
---
type: dagster_community_components.AutomationConditionApplicatorComponent
attributes:
  if_not_applied: error
  rules:
    - name: isu_read_bill_on_event
      selection: 'key:"isu_read_bill__read" or key:"isu_read_bill__bill"'
      preset: all_of_updated_since_last_run
---
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: isu_read_bill
  asset_keys: [isu_read_bill__read, isu_read_bill__bill]
---
type: dagster_community_components.FilesystemMonitorSensorComponent
attributes:
  sensor_name: isu_read_bill_inbox
  directory_path: /data/isu/inbox
  file_pattern: '.*\.csv$'
  min_size_bytes: 1
  min_age_seconds: 60
  require_stable_size: true
  minimum_interval_seconds: 60
  job_name: isu_read_bill
  default_status: STOPPED
```

`definitions.py` becomes `defs = defs_with_automation_rules(__file__)` (see SKILL.md); with `if_not_applied: error`, a project that loads the folder without it fails `dg check defs`. The automation condition sensor must be turned on in the deployment for the rule to act.

```python
import dagster as dg

from tests.helpers import load


def test_event_wiring():
    d = load()
    graph = d.resolve_asset_graph()
    read = graph.get(dg.AssetKey("isu_read_bill__read"))
    assert read.parent_keys == {dg.AssetKey(["rmj_event", "start_isu_processing"])}
    assert read.automation_condition is not None
    assert graph.get(dg.AssetKey("isu_read_bill__bill")).automation_condition is not None
    sensor = d.resolve_sensor_def("isu_read_bill_inbox")
    assert sensor.job_name == "isu_read_bill"
    assert sensor.default_status == dg.DefaultSensorStatus.STOPPED


def test_chain_runs_in_dry_run():
    res = load(dry_run=True).resolve_job_def("isu_read_bill").execute_in_process(instance=dg.DagsterInstance.ephemeral())
    assert res.success
    assert {e.asset_key for e in res.get_asset_materialization_events()} == {
        dg.AssetKey("isu_read_bill__read"), dg.AssetKey("isu_read_bill__bill")}
```

## Equivalence rows for these units

| RunMyJobs | Dagster | Difference |
|---|---|---|
| frame `SF` daily 02:30 (job group `JG`) | `nightly_schedule_1`: `30 2 * * *`, UTC | time zone assumed UTC: confirm with the user |
| precondition `BIZ` on step `load` | none | not enforced until the window's hours are known |
| wait event `Start_ISU_Processing` | dependency on `rmj_event/start_isu_processing` + rule `all_of_updated_since_last_run` | the raiser must report the asset; one run per report |
| file event on `/data/isu/inbox` | sensor `isu_read_bill_inbox` (stopped) starting job `isu_read_bill` | one run per stable file; RunMyJobs raised one event per file too *(inferred)* |
