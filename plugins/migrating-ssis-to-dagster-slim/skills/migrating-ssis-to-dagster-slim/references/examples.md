# Worked examples

Two packages from a sample SSIS project, rewritten by following this skill and tested with `dg check defs` and pytest (Dagster 1.13, `dagster-community-components` 0.10.280). The shapes carry over to real projects. Verify every Dagster name with `dagster-expert` for your version.

## Contents

- [Project and test helpers](#project-and-test-helpers)
- [1. Staging load and merge](#1-staging-load-and-merge)
- [2. Script Task, Failure constraint and OnError handler (a job of ops)](#2-script-task-failure-constraint-and-onerror-handler-a-job-of-ops)
- [Testing notes](#testing-notes)

## Project and test helpers

Layout (`dg` loads every folder under `defs/`):

```
src/<pkg>/definitions.py              load_from_defs_folder
src/<pkg>/defs/shared/ssis_flow.py    the task runner from control-flow.md
src/<pkg>/defs/stg_customers/         __init__.py (header, job), python/stg_customer.py, components/dim_customer/defs.yaml
src/<pkg>/defs/validate_files/        __init__.py
tests/conftest.py, tests/test_<package>.py
```

`tests/conftest.py`:

```python
import pytest


@pytest.fixture
def sqlite_url(tmp_path):
    """A SQLite file standing in for a connection manager."""
    return f"sqlite:///{tmp_path / 'db.sqlite'}"


def step_failure_metadata(result) -> dict:
    ev = result.get_step_failure_events()[0]
    return {k: v.value for k, v in ev.step_failure_data.user_failure_data.metadata.items()}


def output_metadata(result, step: str) -> dict:
    for ev in result.all_events:
        if ev.is_successful_output and ev.step_key == step:
            return {k: v.value for k, v in ev.event_specific_data.metadata.items()}
    return {}
```

## 1. Staging load and merge

SSIS `StgCustomers`: `Truncate StgCustomer` (Execute SQL `DELETE FROM StgCustomer` on `cmgr_DW`) →(Success) `Copy Customers to Staging` (Data Flow: OLE DB source table `[Customer]` on `cmgr_Source` into OLE DB destination `[StgCustomer]`, fast load with `TABLOCK`; input `CustomerID` mapped to external column `CustomerKey`; the destination's `LoadDate` column has no input) →(Success) `Merge DimCustomer` (Execute SQL, an `INSERT ... WHERE NOT EXISTS` and an `UPDATE`, separated by `GO`). No package event handlers, only Success constraints, no variables: each task can be its own asset. A table-to-table data flow has no component, so the truncate and the copy are one short hand-written asset; the merge is a component.

Expected behaviour: all three Success; package Success. If the copy fails, Merge is NotRun and the package fails.

`defs/stg_customers/python/stg_customer.py` (with an empty `python/__init__.py`):

```python
"""SSIS package StgCustomers, tasks Truncate StgCustomer and Copy Customers to Staging: see stg_customers/__init__.py for the header."""
import dagster as dg
import pandas as pd
import sqlalchemy as sa

TRUNCATE_SQL = "DELETE FROM StgCustomer"                      # Truncate StgCustomer, verbatim
SOURCE_TABLE = "[Customer]"                                   # Customer: OLE DB source, OpenRowset
DESTINATION_TABLE = "StgCustomer"                             # StgCustomer: OLE DB destination, OpenRowset [StgCustomer]
COLUMN_MAPPING = {"CustomerID": "CustomerKey", "CompanyName": "CompanyName", "City": "City"}   # input column -> external column


def _engine(env_var: str) -> sa.Engine:
    url = dg.EnvVar(env_var).get_value()
    if not url:
        raise dg.Failure(f"set {env_var} to a SQLAlchemy URL")
    return sa.create_engine(url)


@dg.asset(key="stg_customer", group_name="stg_customers", kinds={"sqlserver"},
          description="Customers copied from cmgr_Source [Customer] into cmgr_DW StgCustomer (SSIS data flow Copy Customers to Staging).")
def stg_customer(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    with _engine("SSIS_CONN_CMGR_SOURCE").connect() as src:
        df = pd.read_sql(sa.text(f"SELECT * FROM {SOURCE_TABLE}"), src)
    df = df[list(COLUMN_MAPPING)].rename(columns=COLUMN_MAPPING)
    with _engine("SSIS_CONN_CMGR_DW").begin() as dw:
        dw.execute(sa.text(TRUNCATE_SQL))
        df.to_sql(DESTINATION_TABLE, dw, if_exists="append", index=False, chunksize=10_000)
    return dg.MaterializeResult(metadata={"dagster/row_count": len(df)})
```

`defs/stg_customers/components/dim_customer/defs.yaml`:

```yaml
# SSIS package StgCustomers, task Merge DimCustomer: see stg_customers/__init__.py for the header.
type: dagster_community_components.SqlAssetComponent
attributes:
  asset_key: dim_customer
  connection_string_env_var: SSIS_CONN_CMGR_DW
  sql_statements:
    - |-
      INSERT INTO DimCustomer (CustomerKey, CompanyName, City)
      SELECT s.CustomerKey, s.CompanyName, s.City FROM StgCustomer s
      WHERE NOT EXISTS (SELECT 1 FROM DimCustomer d WHERE d.CustomerKey = s.CustomerKey)
    - |-
      UPDATE DimCustomer SET City = (SELECT s.City FROM StgCustomer s WHERE s.CustomerKey = DimCustomer.CustomerKey)
      WHERE EXISTS (SELECT 1 FROM StgCustomer s WHERE s.CustomerKey = DimCustomer.CustomerKey AND s.City <> DimCustomer.City)
  commit_per_statement: true
  deps: [stg_customer]
  group_name: stg_customers
  kinds: [sqlserver]
```

`defs/stg_customers/__init__.py`:

```python
"""SSIS package `StgCustomers` (project SSISCookbook, format 8, MaxErrorCount 1). No SQL Agent schedule was supplied, so there is no schedule.

- `Truncate StgCustomer`: folded into `stg_customer` (DELETE FROM StgCustomer verbatim, run first in the copy's transaction)
- `Copy Customers to Staging`: replaced by asset `stg_customer` (pandas + SQLAlchemy in python/stg_customer.py)
- `Copy Customers to Staging/Customer`: folded into `stg_customer` (OLE DB source, table [Customer] on cmgr_Source)
- `Copy Customers to Staging/StgCustomer`: folded into `stg_customer` (OLE DB destination [StgCustomer] on cmgr_DW, fast load TABLOCK; CustomerID mapped to CustomerKey)
- `Merge DimCustomer`: replaced by asset `dim_customer` (component sql_asset; the two GO batches verbatim as sql_statements)
- `cmgr_Source`: replaced by env var `SSIS_CONN_CMGR_SOURCE` (SQLAlchemy URL)
- `cmgr_DW`: replaced by env var `SSIS_CONN_CMGR_DW` (SQLAlchemy URL; the project parameter Cmgr_DW set its connection string)

Components: sql_asset (asset_key, connection_string_env_var, sql_statements, commit_per_statement, deps). The table-to-table copy is hand-written
(no component covers a SQL source into a SQL table).

Decision record:
- precedence: preserved (Truncate -> Copy -> Merge are Success constraints: the delete runs first inside stg_customer, and dim_customer deps stg_customer)
- package outcome: preserved (any failure fails the run; dim_customer does not run after a failed copy, as SSIS leaves Merge NotRun)
- column mapping: preserved (only the mapped columns, CustomerID renamed to CustomerKey; LoadDate is not fed, as in SSIS, so it gets its default)
- fast load: not preserved: rows are inserted by pandas in chunks of 10,000, not the bulk-load API; TABLOCK is not applied
- transactions: preserved (no TransactionOption in the package: each GO batch commits on its own, as commit_per_statement does); the delete and the insert share one transaction where SSIS committed the delete first: a failed copy now leaves StgCustomer as it was
- connections: preserved (by name; URLs from the environment)
- parameters: preserved (Cmgr_DW is replaced by SSIS_CONN_CMGR_DW)
"""
import dagster as dg

stg_customers = dg.define_asset_job("StgCustomers", selection=dg.AssetSelection.assets("stg_customer", "dim_customer"))
```

`tests/test_stg_customers.py`:

```python
import sqlalchemy as sa

import dagster as dg
from ssis_dry.definitions import defs


def test_job_and_dependencies():
    d = defs()
    assert d.resolve_job_def("StgCustomers")
    graph = d.resolve_asset_graph()
    assert dg.AssetKey("stg_customer") in graph.get(dg.AssetKey("dim_customer")).parent_keys


def _setup(tmp_path, monkeypatch):
    src, dw = f"sqlite:///{tmp_path / 'src.sqlite'}", f"sqlite:///{tmp_path / 'dw.sqlite'}"
    with sa.create_engine(src).begin() as c:
        c.execute(sa.text("create table Customer (CustomerID int, CompanyName text, City text)"))
        c.execute(sa.text("insert into Customer values (1, 'Contoso', 'Oslo'), (2, 'Fabrikam', 'Rome')"))
    with sa.create_engine(dw).begin() as c:
        c.execute(sa.text("create table StgCustomer (CustomerKey int, CompanyName text, City text, LoadDate text default 'd')"))
        c.execute(sa.text("insert into StgCustomer values (9, 'Old', 'X', 'd')"))
        c.execute(sa.text("create table DimCustomer (CustomerKey int, CompanyName text, City text)"))
        c.execute(sa.text("insert into DimCustomer values (1, 'Contoso', 'Bergen')"))
    monkeypatch.setenv("SSIS_CONN_CMGR_SOURCE", src)
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", dw)
    return dw


def test_staging_load_then_merge(tmp_path, monkeypatch):
    dw = _setup(tmp_path, monkeypatch)
    d = defs()
    result = dg.materialize([d.get_assets_def(dg.AssetKey("stg_customer")), d.get_assets_def(dg.AssetKey("dim_customer"))])
    assert result.success
    with sa.create_engine(dw).connect() as c:
        stg = c.execute(sa.text("select CustomerKey, CompanyName, City, LoadDate from StgCustomer order by CustomerKey")).all()
        dim = c.execute(sa.text("select CustomerKey, CompanyName, City from DimCustomer order by CustomerKey")).all()
    assert stg == [(1, "Contoso", "Oslo", "d"), (2, "Fabrikam", "Rome", "d")]   # delete ran first; CustomerID -> CustomerKey; LoadDate default
    assert dim == [(1, "Contoso", "Oslo"), (2, "Fabrikam", "Rome")]            # batch 1 inserted 2, batch 2 updated 1's city


def test_failed_copy_leaves_merge_not_run(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    monkeypatch.setenv("SSIS_CONN_CMGR_SOURCE", f"sqlite:///{tmp_path / 'missing' / 'x.sqlite'}")
    d = defs()
    result = dg.materialize([d.get_assets_def(dg.AssetKey("stg_customer")), d.get_assets_def(dg.AssetKey("dim_customer"))],
                            raise_on_error=False)
    assert not result.success
    assert [e.step_key for e in result.get_step_failure_events()] == ["stg_customer"]
    assert "dim_customer" not in {e.step_key for e in result.get_step_success_events()}
```

## 2. Script Task, Failure constraint and OnError handler (a job of ops)

SSIS `ValidateFiles`: `Check File Header` (Script Task, C#: reads the first line of `User::FilePath`, sets `User::HeaderOk`, fails when the header differs) →(**Failure**) `Mail Operator` (Send Mail, priority High, subject from a property expression using `System::StartTime`); a package-level **OnError** handler runs `Log Error` (`INSERT INTO EtlError (Source, Message) VALUES (?, ?)` bound to `System::SourceName`, `System::ErrorDescription`). MaxErrorCount 1.

It persists no data product, so it is a job of ops; the Failure constraint and the handler keep it in one op run through the task runner.

Expected behaviour: good header: Check File Header Success, Mail Operator NotRun, no handler, package Success. Bad header: Check File Header Failure, Mail Operator Success, Log Error runs once with SourceName `Check File Header`, package **Failure** (the handled failure still reaches MaxErrorCount 1).

`defs/validate_files/__init__.py`:

```python
"""SSIS package `ValidateFiles` (project SSISCookbook, format 8, MaxErrorCount 1). It persists no data product (a header check, a mail, an
error-log row), so it is a job of ops: one op runs the tasks through the task runner, which keeps SSIS's constraint, handler and outcome rules.
No SQL Agent schedule was supplied, so there is no schedule.

- `Check File Header`: replaced by op `validate_files` in job `ValidateFiles` (Script Task ported from C#: compares the first line of User::FilePath with the expected header, sets User::HeaderOk, fails when it differs)
- `Mail Operator`: folded into `validate_files` (Send Mail to dataops@example.com, subject from its property expression "File check failed at " + (DT_WSTR, 30) @[System::StartTime], priority High: runs when Check File Header fails)
- `OnError/Log Error`: folded into `validate_files` (OnError handler: INSERT INTO EtlError (Source, Message) VALUES (?, ?) with System::SourceName and System::ErrorDescription; reimplemented: ? markers as :p0, :p1)
- `SMTP`: replaced by env var `SMTP_HOST` (and `SMTP_PORT`, default 25)
- `cmgr_DW`: replaced by env var `SSIS_CONN_CMGR_DW` (SQLAlchemy URL; Log Error's connection)

Decision record:
- precedence: preserved (Check File Header -> Mail Operator on Failure, through the task runner)
- package outcome: preserved (MaxErrorCount 1: a bad header fails the package even though Mail Operator runs; a good header succeeds and Mail Operator is NotRun)
- event handlers: preserved (OnError on the package runs Log Error once per failing task, with SourceName and ErrorDescription)
- script task: preserved (ported from C#; File.ReadLines(path).First() is the first line without its line break; a missing file fails the task, as the C# throws)
- variables: preserved (FilePath default C:\\SSIS2016Cookbook\\Inbound\\Products.csv as config file_path; HeaderOk recorded as metadata)
- expressions: preserved (System::StartTime is the op's start time, taken once; (DT_WSTR, 30) of a DT_DBTIMESTAMP is yyyy-mm-dd hh:mm:ss with milliseconds when present)
- connections: preserved (by name; URL and SMTP host from the environment)
- logging: not preserved: SSIS's log providers and SSISDB reports are replaced by the run's events and the op's metadata
"""
import datetime as dt
import os
import smtplib
from email.message import EmailMessage

import dagster as dg
import sqlalchemy as sa

from ..shared.ssis_flow import FAILURE, constraint, run_tasks

EXPECTED_HEADER = "ProductNumber,Name,Color,ListPrice,CategoryCode,SellStartDate"


class ValidateFilesConfig(dg.Config):
    file_path: str = r"C:\SSIS2016Cookbook\Inbound\Products.csv"     # User::FilePath


def dt_wstr(d: dt.datetime) -> str:
    """(DT_WSTR, n) of a DT_DBTIMESTAMP: yyyy-mm-dd hh:mm:ss, plus fractional seconds when present."""
    s = d.strftime("%Y-%m-%d %H:%M:%S")
    return s + (f".{d.microsecond:06d}".rstrip("0") if d.microsecond else "")


def check_file_header(v: dict) -> None:
    """Check File Header (Script Task, ported from C#)."""
    with open(v["User::FilePath"], encoding="utf-8") as f:   # File.ReadLines reads UTF-8 by default
        header = f.readline().rstrip("\r\n")
    ok = header == EXPECTED_HEADER
    v["User::HeaderOk"] = ok
    if not ok:                                                # Dts.TaskResult = ScriptResults.Failure
        raise dg.Failure(description="Check File Header: the header does not match")


def mail_operator(v: dict) -> None:
    """Mail Operator (Send Mail over the SMTP connection manager)."""
    msg = EmailMessage()
    msg["From"] = "etl@example.com"
    msg["To"] = "dataops@example.com"
    msg["Subject"] = "File check failed at " + dt_wstr(v["System::StartTime"])
    msg["X-Priority"] = "1"                                   # Priority High
    msg.set_content("The inbound product file failed its header check.")
    with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.environ.get("SMTP_PORT", "25"))) as s:
        s.send_message(msg)


def log_error(source: str, error: Exception, v: dict) -> None:
    """OnError/Log Error (Execute SQL on cmgr_DW)."""
    eng = sa.create_engine(dg.EnvVar("SSIS_CONN_CMGR_DW").get_value())
    with eng.begin() as con:
        con.execute(sa.text("INSERT INTO EtlError (Source, Message) VALUES (:p0, :p1)"), {"p0": source, "p1": str(error)})


@dg.op
def validate_files(context: dg.OpExecutionContext, config: ValidateFilesConfig) -> dict:
    v = {"User::FilePath": config.file_path, "User::HeaderOk": False, "System::StartTime": dt.datetime.now()}
    statuses = {}
    try:
        run_tasks([("Check File Header", check_file_header), ("Mail Operator", mail_operator)],
                  [constraint("Check File Header", "Mail Operator", FAILURE)], v,
                  max_errors=1, handlers=[{"OnError": log_error}], log=context.log.info, status=statuses)
    except Exception as e:
        raise dg.Failure(description=f"package ValidateFiles failed: {e}",
                         metadata={"tasks": dg.MetadataValue.json(statuses), "User::HeaderOk": v["User::HeaderOk"]}) from e
    context.add_output_metadata({"tasks": dg.MetadataValue.json(statuses), "User::HeaderOk": v["User::HeaderOk"]})
    return statuses


@dg.job(name="ValidateFiles")
def validate_files_job():
    validate_files()
```

`tests/test_validate_files.py`:

```python
import sqlalchemy as sa

from ssis_dry.definitions import defs

from .conftest import output_metadata, step_failure_metadata

GOOD = "ProductNumber,Name,Color,ListPrice,CategoryCode,SellStartDate\r\nFR-1,Frame,Red,10,F,2024-01-01\r\n"


class FakeSMTP:
    sent = []

    def __init__(self, host, port):
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


def _run(tmp_path, monkeypatch, sqlite_url, content):
    import ssis_dry.defs.validate_files as vf
    f = tmp_path / "Products.csv"
    f.write_text(content, encoding="utf-8", newline="")
    with sa.create_engine(sqlite_url).begin() as c:
        c.execute(sa.text("create table EtlError (Source text, Message text)"))
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", sqlite_url)
    monkeypatch.setenv("SMTP_HOST", "smtp.invalid")
    FakeSMTP.sent = []
    monkeypatch.setattr(vf.smtplib, "SMTP", FakeSMTP)
    result = defs().get_job_def("ValidateFiles").execute_in_process(
        run_config={"ops": {"validate_files": {"config": {"file_path": str(f)}}}}, raise_on_error=False)
    with sa.create_engine(sqlite_url).connect() as c:
        errors = c.execute(sa.text("select Source, Message from EtlError")).all()
    return result, errors


def test_good_header_succeeds_and_mail_is_not_run(tmp_path, monkeypatch, sqlite_url):
    result, errors = _run(tmp_path, monkeypatch, sqlite_url, GOOD)
    assert result.success
    meta = output_metadata(result, "validate_files")
    assert meta["tasks"] == {"Check File Header": "Success", "Mail Operator": "NotRun"}
    assert meta["User::HeaderOk"] is True
    assert FakeSMTP.sent == [] and errors == []


def test_bad_header_mails_logs_and_fails_the_package(tmp_path, monkeypatch, sqlite_url):
    result, errors = _run(tmp_path, monkeypatch, sqlite_url, "Wrong,Header\r\n")
    assert not result.success                                          # MaxErrorCount 1: the handled failure still counts
    meta = step_failure_metadata(result)
    assert meta["tasks"] == {"Check File Header": "Failure", "Mail Operator": "Success"}
    assert meta["User::HeaderOk"] is False
    assert len(FakeSMTP.sent) == 1
    assert FakeSMTP.sent[0]["Subject"].startswith("File check failed at ")
    assert FakeSMTP.sent[0]["To"] == "dataops@example.com" and FakeSMTP.sent[0]["X-Priority"] == "1"
    assert errors == [("Check File Header", "Check File Header: the header does not match")]   # OnError, once
```

## Testing notes

- Run tests with a throwaway `DAGSTER_HOME` (`DAGSTER_HOME=tmp/<package>/dagster_home`) and `PYTHONPATH=src` (or the project installed in the environment).
- An asset (component or hand-written) is materialized with `dg.materialize([defs().get_assets_def(dg.AssetKey("..."))])`; set the `SSIS_CONN_*` variables with `monkeypatch.setenv` to SQLite URLs first. Pass `raise_on_error=False` to test a failure, and check which steps failed and which never succeeded.
- The metadata a `dg.Failure` carried is on the step failure event (`step_failure_data.user_failure_data.metadata`), which is how a test asserts the task statuses of a failed package.
- Fake SMTP and FTP in the module under test (`monkeypatch.setattr(module.smtplib, "SMTP", FakeSMTP)`), never globally.
- T-SQL that SQLite cannot run (`MERGE`, `OUTPUT`, `TOP`, stored procedures): intercept it in the test, or run that test against a dev SQL Server the user supplies; say which in the migration log. The sample's `[Customer]` table name works on SQLite, which accepts bracket quoting.
