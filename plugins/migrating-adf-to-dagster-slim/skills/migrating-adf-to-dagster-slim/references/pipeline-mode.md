# Pipeline mode: an ADF pipeline as one component

`pandas_pipeline` (`PandasPipelineComponent`) and `polars_pipeline` (`PolarsPipelineComponent`) run a list of steps with ADF's own semantics: dependency conditions, Skipped, the leaf rule, activity outputs, variables, loops, retries and ADF expressions as written. **Use it before writing Python** whenever a pipeline passes values between activities, has a `Failed` / `Completed` / `Skipped` edge, or has control flow. Needs `dagster-community-components` **0.10.313** or later. Read the component's schema and README for the fields.

## Contents

- [When to use it](#when-to-use-it)
- [Activity to step](#activity-to-step)
- [Rules](#rules)
- [A worked example](#a-worked-example)
- [A watermark load](#a-watermark-load)
- [Testing](#testing)

## When to use it

| The pipeline | Use |
|---|---|
| Only `Succeeded` edges, no value passed between activities, settings are literals or trigger times | One component per data product (SKILL.md, step 5): each table or file is its own asset with its own failures |
| Values passed (`activity('X').output`), variables, a watermark, ForEach, If, Switch, Until, a failure path | **Pipeline mode**: one component, one asset, plus an asset for each table or file a step names in `asset_key` |
| A data flow | The same component's data steps (mapping.md, Mapping Data Flows), in the same `steps:` list when the pipeline has other activities |
| Notebooks, web calls or other services among the activities | Pipeline mode with `call_resource` or `invoke_component` for them |
| One activity that no step covers (`xpath`, time-zone conversion functions, a vendor SDK) | Pipeline mode with `call_python` for **that activity only** |

The steps are not separate Dagster assets: a run can't be resumed from a failed step (ADF's "rerun from failed activity"). Declare it.

## Activity to step

Every step takes `name` (a data step: `id`), `depends_on`, `retry`, `retry_interval_seconds`, `timeout_seconds`, `state: inactive` and `on_inactive_mark_as`.

| ADF activity | Step |
|---|---|
| Copy | `op: copy`: `source`, `operations`, `pre_copy_script`, `sink`, `asset_key`. Output `rowsRead`, `rowsCopied`. One status and one retry, as in ADF. See [Copy](#copy) |
| Lookup | `op: lookup` with `query` + `resource_key`, or `source` (a file); `first_row_only: false` for `value` and `count` |
| GetMetadata | `op: get_metadata` with `path`, `field_list` (`exists`, `itemName`, `itemType`, `size`, `lastModified`, `childItems`) |
| Script, SqlServerStoredProcedure | `op: call_resource`, `method: execute` on a `sql_url_resource`, `kwargs: {query: "EXEC [dbo].[usp_X] @P = :P", params: {P: "@..."}}` |
| ForEach | `op: foreach`: `items`, `steps`, `sequential` (default false, as in ADF), `batch_count` (default 20) |
| IfCondition, Switch | `op: if` (`condition`, `if_true`, `if_false`); `op: switch` (`expression`, `cases`, `default`) |
| Until, Wait | `op: until` (`condition`, `steps`, `timeout_seconds`: set it, the default is 1 hour and ADF's is 7 days); `op: wait` (`seconds`) |
| Filter | `op: filter` (`items`, `condition`) |
| SetVariable, AppendVariable | `op: set_variable`, `op: append_variable`; declare them under `variables:`. `pipelineReturnValue` goes under `outputs:` |
| Fail | `op: fail` (`message`, `error_code`) |
| ExecutePipeline, waits | `op: execute_pipeline` with the child under `pipelines:`; or the child as its own assets upstream (control-flow.md) |
| ExecuteDataFlow | Data steps, `{id, source, operations}`, then `op: write` for each sink. See [One activity, several steps](#one-activity-several-steps) |
| WebActivity, notebooks, other services | `op: call_resource` (`resource_key`, `method`, `args`, `kwargs`), or `op: invoke_component` for a component that does the work |

### Copy

- `source: {kind: sql, resource_key, query}` or `{kind: file, path, format, delimiter, escape_char: "\\", read_as_text: true, null_value: ""}`. For delimited text always set `read_as_text: true` and the dataset's `nullValue`, or `001` becomes 1, and its `escapeChar` as `escape_char` (ADF's default is a backslash), or quoted text with `\"` comes in garbled.
- The mapping is `operations`: `rename`, then `select` of the mapped columns only. `additionalColumns` is `with_columns` before them: `{SourceFile: "@{item().name}"}` (a constant needs a cast, `"'x'::VARCHAR"`).
- Types: a sink table takes text as SQL would convert it. Add a `cast` or `with_columns` `CAST(Amount AS DECIMAL(19,4))` when a bad value must fail the Copy.
- `sink: {kind: table, resource_key, schema, table}` appends, as ADF does. `writeBehavior: upsert` is `mode: upsert_on_match` + `match: [keys]`. Files: `{kind: csv | parquet | ndjson, path}`.
- `pre_copy_script` runs after the read and before the write, so a failed read leaves the target alone.
- What fails a Copy: a source or column that is missing, a row with more values than the header, a value the sink type can't take (*documented*: ADF stops on an incompatible row unless `enableSkipIncompatibleRow`), a failed write. An empty source does not. Rows written before a failure may stay in both tools.

### One activity, several steps

A data flow becomes several steps, so its `retry` and `timeout` go on each of them (a YAML anchor keeps one copy): declare that they apply per step. `retry` on `execute_pipeline` does nothing. Order the writes so a second try does no harm: keyed (row-action or upsert) sinks first, a sink that appends last. A day with no rows writes nothing and succeeds.

**Every step visible.** `step_previews: true` shows, per step, the rows after every operation, the columns added and removed, and a few sample rows, in the asset's `<engine>/step_previews` metadata. The rows are stored in Dagster: set `step_preview_rows: 0` when the data is personal or confidential, and tell the user which you chose. `step_execution: op_per_step` gives every top-level step its own box, log and retries, and re-execution from the one that failed. `step_execution: asset_per_step` goes further: every top-level step is an asset of its own, `<asset_name>_steps/<step>`, so the asset graph shows the whole flow and one step can be materialized again from what the others stored; select it all with `+key:"<asset_name>"`. Leave both out unless the user wants that. It refuses a top-level step that runs when another has `Failed`, `Skipped` or `Completed`: put both inside one `if` or `foreach`, or stay with the default. Name each step after the activity it comes from, and use `label:` on an operation for the same reason. Both options need `dagster-community-components` 0.10.316 in `pandas_pipeline` and `polars_pipeline`, and 0.10.319 in the others.

## Rules

- **Expressions stay as written**: `@activity('X').output.firstRow.Y`, `@{item().name}`, `@pipeline().parameters.P`, `@env('NAME')` for a setting read at run time, `@env('NAME', '<default>')` for a dataset location with an override. They are parsed when definitions load, so `dg check defs` finds a typo. `@pipeline().Pipeline` is the asset name unless you set `pipeline_name: <ADF name>`: set it whenever an expression reads it. Not supported: `trigger().outputs`, time-zone conversions, `xml` / `xpath`. Up to library 0.10.350 these answers differ from ADF's, so rewrite the expression when the pipeline uses one, and say `reimplemented`: a boolean in text is `true` where ADF writes `True` (`@if(x, 'True', 'False')`); `div` and `mod` of negative numbers; one-letter date formats such as `'d'` or `'s'` (spell the pattern out: `'yyyy-MM-ddTHH:mm:ss'`); a date without a zone gets a `Z` by default (give a format without `K`); the seventh fractional digit of a watermark is 0 (compare the raw `activity(...)` text instead).
- **SQL texts stay verbatim**, `'@{...}'` quotes included: the value is escaped inside them. No `reimplemented` line is needed. In a `call_resource` query use bound `:params`, never `@{...}`, and say `reimplemented` only if the source interpolated (a Script activity's own `@name` parameters become `:name`: say `folded`).
- `depends_on: [A, B]` means Succeeded; `{A: Failed}`, `{A: Completed}`, `{A: [Succeeded, Skipped]}` as in ADF. A step names only earlier steps of its own list.
- **Lookup, If, Fail** ("stop when something was wrong"): a `lookup` that counts, an `if` on `@greater(activity('Count').output.firstRow.N, 0)`, and a `fail` in `if_true`. The run fails with that message.
- Table outputs: put `asset_key` on the step so the table is an asset: on `copy`, `write`, `invoke_component`, and on the `call_resource` or `call_python` that fills it. It must differ from `asset_name`, and `asset_name` must differ from the job's name. In a foreach every iteration reports it, and two copies in one foreach that write two tables use two `asset_key`s.
- **Timeouts**: `timeout_seconds` fails the step, and a step that timed out is not retried (its statement can't be stopped and may still finish). Declare it.
- **Exact numbers**: a `copy` step keeps `DECIMAL` and big integers exact. So does a `CAST(... AS DECIMAL)` in `with_columns`. A data step (`{id, source, operations}`) in pandas_pipeline reads them from SQL as float64 unless its SQL source sets `exact_numbers: true`; a `lookup` returns a number as float64 too.
- **Freshness, tags on every asset**: `post_processing` in the same `defs.yaml` ([triggers.md](triggers.md#freshness-from-the-trigger)).
- `parameters:` become run config: `{"ops": {"<asset_name>": {"config": {"Region": "EU"}}}}` in a schedule.
- A SQL Server login goes through one `sql_url_resource` per linked service (`SQLUrlResourceComponent`: `resource_key`, `connection_url_env_var: ADF_CONN_<NAME>`).
- Tumbling window: set the component's `partition_type: cron`, `partition_cron_schedule`, `partition_start`; the key is `@{pipeline().partitionKey}`. `pool: adf_<pipeline>` holds the trigger's `maxConcurrency`. `trigger().outputs.windowStartTime` in an expression becomes that key (or a function of it): `reimplemented`.

In the header, a step's line is `` `CopyOrders`: folded into `load_sales` (step copy, asset `stg_orders`) ``. The decision record needs no `fallback` line for control flow; add one for each `call_python`.

## A worked example

ADF `ExportRegions`: `CheckFolder` (GetMetadata `exists`) → `FolderMissing` (If: Fail) → `GetRegions` (Lookup, all rows) → `EachRegion` (ForEach, batchCount 4: `ExportRegion` Copy to Parquet, retry 1; `LogProblem` on its **Failed**) → `ByMode` (Switch setting a variable). A failed export is caught (`LogProblem` is the leaf), so the ForEach succeeds; a missing folder fails the pipeline and everything after it is Skipped. Tested as written.

`defs/sqlshop/defs.yaml`:

```yaml
type: dagster_community_components.SQLUrlResourceComponent
attributes: {resource_key: sqlshop, connection_url_env_var: ADF_CONN_SQLSHOP}
```

`defs/export_regions/pipeline/defs.yaml`:

```yaml
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: export_regions
  group_name: export_regions
  parameters:
    Mode: {type: string, default: full}
  variables:
    Label: {type: string, default: ""}
  steps:
    - name: CheckFolder                           # GetMetadata, fieldList [exists]
      op: get_metadata
      path: "@{env('ADF_EXPORT_ROOT')}/regions"
      field_list: [exists]
    - name: FolderMissing                         # IfCondition
      op: if
      depends_on: [CheckFolder]
      condition: "@not(activity('CheckFolder').output.exists)"
      if_true:
        - {name: StopNoFolder, op: fail, message: "The export folder does not exist", error_code: "404"}
    - name: GetRegions                            # Lookup, firstRowOnly false
      op: lookup
      depends_on: [FolderMissing]
      resource_key: sqlshop
      query: "SELECT Code, MinTotal FROM Regions WHERE Active = 1 ORDER BY Code"
      first_row_only: false
    - name: EachRegion                            # ForEach, batchCount 4
      op: foreach
      depends_on: [GetRegions]
      items: "@activity('GetRegions').output.value"
      batch_count: 4
      steps:
        - name: ExportRegion                      # Copy, SQL to Parquet
          op: copy
          retry: 1
          retry_interval_seconds: 1
          source:
            kind: sql
            resource_key: sqlshop
            query: "SELECT InvoiceId, Region, Total FROM Invoices WHERE Region = '@{item().Code}' AND Total >= @{item().MinTotal}"
          operations:
            - {op: rename, mapping: {Total: InvoiceTotal}}
            - {op: select, columns: [InvoiceId, InvoiceTotal]}
          sink: {kind: parquet, path: "@{env('ADF_EXPORT_ROOT')}/regions/@{item().Code}.parquet"}
          asset_key: region_files
        - name: LogProblem                        # Script on ExportRegion Failed: a try-catch
          op: call_resource
          depends_on: {ExportRegion: Failed}
          resource_key: sqlshop
          method: execute
          kwargs:
            query: "INSERT INTO Problems (Region, Message) VALUES (:region, :message)"
            params: {region: "@item().Code", message: "@activity('ExportRegion').error.message"}
    - name: ByMode                                # Switch
      op: switch
      depends_on: [EachRegion]
      expression: "@pipeline().parameters.Mode"
      cases:
        - value: full
          steps:
            - {name: SetFull, op: set_variable, variable: Label, value: "@concat('full, ', string(length(activity('GetRegions').output.value)), ' regions')"}
      default:
        - {name: SetOther, op: set_variable, variable: Label, value: "@pipeline().parameters.Mode"}
  outputs:
    Label: "@variables('Label')"
```

`defs/export_regions/python/job.py` (the header docstring goes in `defs/export_regions/__init__.py`):

```python
import dagster as dg

ExportRegions = dg.define_asset_job("ExportRegions", selection=["export_regions", "region_files"])
Mornings = dg.ScheduleDefinition(name="Mornings", job=ExportRegions, cron_schedule="0 7 * * *", execution_timezone="Europe/London",
                                 run_config={"ops": {"export_regions": {"config": {"Mode": "full"}}}},
                                 default_status=dg.DefaultScheduleStatus.STOPPED)
```

## A watermark load

Two lookups, a copy between them, then the procedures. The SQL is ADF's text unchanged:

```yaml
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: load_meter_readings
  pipeline_name: LoadMeterReadings
  steps:
    - {name: LastLoad, op: lookup, resource_key: warehouse, query: "SELECT LoadedTo FROM etl.LoadState WHERE Source = 'Meters'"}
    - {name: Latest, op: lookup, resource_key: meters, query: "SELECT MAX(ReadAt) AS ReadAt FROM dbo.Readings"}
    - name: CopyReadings
      op: copy
      depends_on: [LastLoad, Latest]
      source:
        kind: sql
        resource_key: meters
        query: >-
          SELECT MeterId, ReadAt, Kwh FROM dbo.Readings
          WHERE ReadAt > '@{activity('LastLoad').output.firstRow.LoadedTo}' AND ReadAt <= '@{activity('Latest').output.firstRow.ReadAt}'
      operations:
        - {op: rename, mapping: {Kwh: Consumption}}
        - {op: select, columns: [MeterId, ReadAt, Consumption]}
      pre_copy_script: TRUNCATE TABLE stg.Readings
      sink: {kind: table, resource_key: warehouse, schema: stg, table: Readings}
      asset_key: stg_readings
    - name: SaveLoad
      op: call_resource
      depends_on: [CopyReadings]
      resource_key: warehouse
      method: execute
      kwargs:
        query: "EXEC [etl].[usp_SaveLoad] @Pipeline = :pipeline, @LoadedTo = :to, @Rows = :rows"
        params: {pipeline: "@pipeline().Pipeline", to: "@activity('Latest').output.firstRow.ReadAt", rows: "@activity('CopyReadings').output.rowsCopied"}
```

## Testing

Run the job in-process with the settings pointed at SQLite and a temporary folder. `execute_in_process` accepts `raise_on_error=False`; get the job with `defs().resolve_job_def(...)`. The status of every step is in the metadata `pandas/step_log`, a Markdown table, on the materialization or on the failure. SQLite has no `dbo.`, `TRUNCATE` or `EXEC`. Two SQLAlchemy listeners cover all three; make the test's `EXEC` do what the procedure is documented to do, and say in the migration log that the real procedures were not run:

```python
def on_connect(con, _):                                   # one file per schema; pick by the database file for two servers
    for schema in ("dbo", "stg"):
        con.execute(f"ATTACH DATABASE '{(folder / schema).as_posix()}.db' AS {schema}")

def on_execute(conn, cursor, statement, params, context, many):
    if statement.startswith("TRUNCATE TABLE"):
        statement = statement.replace("TRUNCATE TABLE", "DELETE FROM")
    elif statement.startswith("EXEC"):
        calls.append((statement, params)); statement, params = "SELECT 1", ()
    return statement, params

sqlalchemy.event.listen(sqlalchemy.engine.Engine, "connect", on_connect)
sqlalchemy.event.listen(sqlalchemy.engine.Engine, "before_cursor_execute", on_execute, retval=True)   # remove both after the test
```

The example's test:

```python
import sqlite3

import dagster as dg
import pandas as pd
import pytest

from shop.definitions import defs


@pytest.fixture()
def shop(tmp_path, monkeypatch):
    db = tmp_path / "shop.db"
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE Regions (Code TEXT, MinTotal INT, Active INT);
            INSERT INTO Regions VALUES ('N', 10, 1), ('S', 0, 1), ('W', 0, 0);
            CREATE TABLE Invoices (InvoiceId INT, Region TEXT, Total INT);
            INSERT INTO Invoices VALUES (1, 'N', 5), (2, 'N', 50), (3, 'S', 7), (4, 'W', 9);
            CREATE TABLE Problems (Region TEXT, Message TEXT);""")
    (tmp_path / "regions").mkdir()
    monkeypatch.setenv("ADF_CONN_SQLSHOP", f"sqlite:///{db.as_posix()}")
    monkeypatch.setenv("ADF_EXPORT_ROOT", tmp_path.as_posix())
    return tmp_path


def _run(**config):
    job = defs().resolve_job_def("ExportRegions")
    with dg.DagsterInstance.ephemeral() as instance:
        result = job.execute_in_process(instance=instance, raise_on_error=False, run_config={"ops": {"export_regions": {"config": config}}})
    for event in result.all_events:                       # the step log is on the materialization, or on the failure
        if event.is_step_failure:
            return result, event.step_failure_data.user_failure_data.metadata
    (event,) = [e for e in result.get_asset_materialization_events() if e.asset_key == dg.AssetKey("export_regions")]
    return result, event.materialization.metadata


def _statuses(metadata):
    """{step: status} from pandas/step_log, a Markdown table: | step | op | status | ... |"""
    rows = [line.split(" | ") for line in metadata["pandas/step_log"].value.splitlines()[2:]]
    return {r[0].lstrip("| "): r[2] for r in rows}


def test_default_run(shop):
    result, metadata = _run()
    assert result.success
    assert pd.read_parquet(shop / "regions/N.parquet").to_dict("records") == [{"InvoiceId": 2, "InvoiceTotal": 50}]
    assert sorted(p.name for p in (shop / "regions").iterdir()) == ["N.parquet", "S.parquet"]
    assert metadata["pandas/outputs"].value == {"Label": "full, 2 regions"}


def test_a_failed_export_is_caught_and_the_pipeline_succeeds(shop):
    (shop / "regions/S.parquet").mkdir()                  # the file can't be written
    result, _ = _run(Mode="retry")
    assert result.success and (shop / "regions/N.parquet").is_file()
    with sqlite3.connect(shop / "shop.db") as con:
        assert [r[0] for r in con.execute("SELECT Region FROM Problems")] == ["S"]


def test_a_missing_folder_fails_the_pipeline_and_skips_the_rest(shop):
    (shop / "regions").rmdir()
    result, metadata = _run()
    assert not result.success
    status = _statuses(metadata)
    assert status["FolderMissing"] == "Failed" and status["GetRegions"] == status["EachRegion"] == status["ByMode"] == "Skipped"


def test_schedule_matches_the_trigger():
    schedule = defs().get_schedule_def("Mornings")
    assert (schedule.cron_schedule, schedule.execution_timezone) == ("0 7 * * *", "Europe/London")
```
