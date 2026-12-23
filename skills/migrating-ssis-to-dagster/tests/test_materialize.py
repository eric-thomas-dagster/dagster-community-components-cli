"""Run the generated cookbook packages with stand-ins: SQLite databases for the OLE DB / ADO.NET connections, local folders and files for the file
connections, and recording fakes for FTP and SMTP. Each test checks the rows and files SSIS would have produced."""
import ftplib
import smtplib

import pandas as pd
import pytest
import sqlalchemy as sa

PRODUCTS = """ProductNumber,Name,Color,ListPrice,CategoryCode,SellStartDate
FR-R92B-58,  HL Road Frame ,black,1431.50,FRAME,2008-04-30
BK-M82S-38,Mountain-100 Silver, ,3399.99,BIKE,2008-04-30
HL-U509,Sport-100 Helmet,red,0,HELM,2008-04-30
SO-B909-M,Mountain Bike Socks,white,9.50,SOCK,2008-04-30
"""


@pytest.fixture()
def dw(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'dw.db').as_posix()}"
    e = sa.create_engine(url)
    with e.begin() as c:
        for ddl in ["CREATE TABLE DimProductCategory (CategoryCode TEXT, ProductCategoryKey INTEGER, CategoryName TEXT)",
                    "CREATE TABLE DimProduct (ProductAlternateKey TEXT, EnglishProductName TEXT, Color TEXT, ListPrice NUMERIC, StartDate DATE, "
                    "ProductCategoryKey INTEGER, LoadDate TIMESTAMP, BatchId INTEGER)",
                    "CREATE TABLE CategorySummary (CategoryName TEXT, Products INTEGER, AvgPrice NUMERIC, MaxPrice NUMERIC)",
                    "CREATE TABLE EtlLog (BatchId INTEGER, Step TEXT, RowsAffected INTEGER, DaysOld INTEGER)",
                    "CREATE TABLE EtlError (Source TEXT, Message TEXT)",
                    "CREATE TABLE StgCustomer (CustomerKey INTEGER, CompanyName TEXT, City TEXT, LoadDate TIMESTAMP)",
                    "CREATE TABLE DimCustomer (CustomerKey INTEGER, CompanyName TEXT, City TEXT)",
                    "CREATE TABLE DimCustomerHistory (CustomerKey INTEGER, CompanyName TEXT, City TEXT, EndDate TIMESTAMP)"]:
            c.execute(sa.text(ddl))
        c.execute(sa.text("INSERT INTO DimProductCategory VALUES ('FRAME', 1, 'Frames'), ('BIKE', 2, 'Bikes'), ('SOCK', 3, 'Socks')"))
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.setenv("SSIS_CONN_DW_ADO_NET", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    return e


def test_load_products_runs_every_transformation(cookbook, dw, tmp_path, monkeypatch):
    f = tmp_path / "Products.csv"
    f.write_text(PRODUCTS, encoding="cp1252")
    monkeypatch.setenv("SSIS_FILE_PRODUCTSFILE", str(f))
    monkeypatch.setenv("SSIS_FILE_REJECTSFILE", str(tmp_path / "rejects.csv"))
    ctx = cookbook["pkg"]("loadproducts").run_package_loadproducts({"$Package::BatchId": 20261214}, log=lambda *a: None)
    with dw.connect() as c:
        dim = pd.read_sql("SELECT * FROM DimProduct ORDER BY ProductAlternateKey", c)
        summ = pd.read_sql("SELECT * FROM CategorySummary", c)
        log = pd.read_sql("SELECT * FROM EtlLog", c)
    # helmet: price 0 -> No Price; socks / frame / bike priced and categorized
    assert list(dim.ProductAlternateKey) == ["BK-M82S-38", "FR-R92B-58", "SO-B909-M"]
    assert list(dim.EnglishProductName) == ["Mountain-100 Silver", "HL Road Frame", "Mountain Bike Socks"]   # TRIM
    assert list(dim.Color) == ["N/A", "Black", "White"]                                                       # derived column
    assert set(dim.BatchId) == {20261214} and list(dim.ProductCategoryKey) == [2, 1, 3]
    assert ctx.v("User::RowsLoaded") == 3
    rejects = (tmp_path / "rejects.csv").read_text(encoding="cp1252").splitlines()
    assert rejects[0] == '"ProductNumber","Name","Reason"'                    # the connection's text qualifier wraps every field
    assert rejects[1:] == ['"HL-U509","Sport-100 Helmet","no list price or unknown category"']
    # summary data flow: merge join + aggregate + sort (Products desc, then name) + multicast + row count
    assert list(summ.CategoryName) == ["Bikes", "Frames", "Socks"] and list(summ.Products) == [1, 1, 1]
    assert ctx.v("User::CategoryCount") == 3
    assert list(log.RowsAffected) == [3] and list(log.BatchId) == [20261214]


class FakeFTP:
    """Records the FTP conversation; serves `files` for NLST / RETR."""
    calls, files = [], {}

    def connect(self, host, port):
        self.calls.append(("connect", host, port))

    def login(self, user, password):
        self.calls.append(("login", user, bool(password)))

    def set_pasv(self, v):
        pass

    def nlst(self, folder):
        return [f"{folder}/{n}" for n in self.files]

    def retrbinary(self, cmd, write):
        self.calls.append(("retr", cmd))
        write(self.files[cmd.rsplit("/", 1)[-1]])

    def quit(self):
        self.calls.append(("quit",))


def test_master_runs_ftp_child_packages_loops_and_file_moves(cookbook, dw, tmp_path, monkeypatch):
    inbound, archive = tmp_path / "in", tmp_path / "archive"
    inbound.mkdir(), archive.mkdir()
    FakeFTP.calls, FakeFTP.files = [], {"Products_20261214.csv": PRODUCTS.encode("cp1252"), "readme.txt": b"x"}
    monkeypatch.setattr(ftplib, "FTP", FakeFTP)
    monkeypatch.setenv("SSIS_PARAM_INBOUNDFOLDER", str(inbound))
    monkeypatch.setenv("SSIS_PARAM_ARCHIVEFOLDER", str(archive))
    monkeypatch.setenv("SSIS_FTP_VENDOR_FTP_PASSWORD", "test-only")
    monkeypatch.setenv("SSIS_FILE_PRODUCTSFILE", str(inbound / "Products_20261214.csv"))
    monkeypatch.setenv("SSIS_FILE_REJECTSFILE", str(tmp_path / "rejects.csv"))
    with dw.begin() as c:
        c.execute(sa.text("INSERT INTO EtlLog VALUES (1, 'old', 0, 1), (1, 'old', 0, 2), (1, 'old', 0, 5)"))
    logs = []
    ctx = cookbook["pkg"]("master").run_package_master(log=logs.append)
    # FTP Receive of /outbound/Products*.csv into the Inbound connection's folder (its expression reads $Project::InboundFolder)
    assert ("connect", "ftp.example.com", 21) in FakeFTP.calls and ("login", "vendor_etl", True) in FakeFTP.calls
    assert [c for c in FakeFTP.calls if c[0] == "retr"] == [("retr", "RETR /outbound/Products_20261214.csv")]
    # the batch id expression feeds the child's $Package::BatchId through the Execute Package parameter assignment
    batch = ctx.v("User::BatchId")
    assert isinstance(batch, int) and batch > 20260000
    with dw.connect() as c:
        assert set(pd.read_sql("SELECT BatchId FROM DimProduct", c).BatchId) == {batch}
        log = pd.read_sql("SELECT * FROM EtlLog ORDER BY Step", c)
    # ArchiveFiles: the Foreach loop moved the one CSV, the For Loop purged days 1-3, the expression constraint (FileCount > 0) ran the record
    assert sorted(p.name for p in archive.iterdir()) == ["Products_20261214.csv"] and not list(inbound.glob("*.csv"))
    assert list(log[log.Step == "old"].DaysOld) == [5]
    assert list(log[log.Step == "ArchiveFiles"].RowsAffected) == [1]
    # the disabled Execute Process task was skipped
    assert any("Compress Archive: disabled" in str(m) for m in logs)


def test_validate_files_stub_fires_the_package_on_error_handler(cookbook, dw):
    from cookbook_demo.runtime import SsisCaveat
    with pytest.raises(SsisCaveat, match="Script Task"):
        cookbook["pkg"]("validatefiles").run_package_validatefiles(log=lambda *a: None)
    with dw.connect() as c:
        err = pd.read_sql("SELECT * FROM EtlError", c)
    # as in SSIS, OnError fires for the task, then for the package when its errors reach MaximumErrorCount (both bubble to the package handler)
    assert list(err.Source) == ["Check File Header", "ValidateFiles"] and all("SSIS-CAVEAT" in m for m in err.Message)
    assert (cookbook["out"] / "scripts" / "validatefiles__check_file_header.cs").read_text(encoding="utf-8").count("public void Main()") == 1


def test_scd_splits_new_changing_and_historical_rows(cookbook, dw):
    with dw.begin() as c:
        c.execute(sa.text("INSERT INTO DimCustomerHistory VALUES (1, 'Contoso', 'Seattle', NULL), (2, 'Fabrikam', 'Boston', NULL), "
                          "(3, 'Tailspin', 'Denver', NULL), (3, 'Tailspin', 'Austin', '2020-01-01')"))
        c.execute(sa.text("INSERT INTO StgCustomer VALUES (1, 'Contoso Ltd', 'Seattle', NULL), (2, 'Fabrikam', 'Chicago', NULL), "
                          "(3, 'Tailspin', 'Denver', NULL), (4, 'Northwind', 'Portland', NULL)"))
    cookbook["pkg"]("dimcustomerscd").run_package_dimcustomerscd(log=lambda *a: None)
    with dw.connect() as c:
        h = pd.read_sql("SELECT CustomerKey, CompanyName, City, EndDate IS NULL AS cur FROM DimCustomerHistory ORDER BY CustomerKey, cur", c)
    rows = [tuple(r) for r in h.itertuples(index=False)]
    assert (1, "Contoso Ltd", "Seattle", 1) in rows                     # changing attribute: updated in place
    assert (2, "Fabrikam", "Boston", 0) in rows and (2, "Fabrikam", "Chicago", 1) in rows   # historical: expired + new row
    assert (3, "Tailspin", "Denver", 1) in rows                         # unchanged
    assert (4, "Northwind", "Portland", 1) in rows                      # new
    assert len(rows) == 6                                               # 4 kept + Chicago + Northwind


def test_stg_customers_runs_on_registry_components(cookbook, tmp_path, monkeypatch):
    import dagster as dg
    src = f"sqlite:///{(tmp_path / 'src.db').as_posix()}"
    dwu = f"sqlite:///{(tmp_path / 'dw2.db').as_posix()}"
    with sa.create_engine(src).begin() as c:
        c.execute(sa.text("CREATE TABLE Customer (CustomerID INTEGER, CompanyName TEXT, City TEXT, Phone TEXT)"))
        c.execute(sa.text("INSERT INTO Customer VALUES (1, 'Contoso', 'Seattle', 'x'), (2, 'Fabrikam', 'Chicago', 'y')"))
    with sa.create_engine(dwu).begin() as c:
        c.execute(sa.text("CREATE TABLE StgCustomer (CustomerKey INTEGER, CompanyName TEXT, City TEXT, LoadDate TIMESTAMP)"))
        c.execute(sa.text("CREATE TABLE DimCustomer (CustomerKey INTEGER, CompanyName TEXT, City TEXT)"))
        c.execute(sa.text("INSERT INTO StgCustomer VALUES (9, 'stale', 'x', NULL)"))
        c.execute(sa.text("INSERT INTO DimCustomer VALUES (2, 'Fabrikam', 'Boston')"))
    monkeypatch.setenv("SSIS_CONN_CMGR_SOURCE", src)
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", dwu)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    defs = dg.load_from_defs_folder(path_within_project=cookbook["out"] / "src" / "cookbook_demo")
    keys = [dg.AssetKey(k) for k in ("stgcustomers__truncate_stgcustomer", "stgcustomers__copy_customers_to_staging", "stgcustomers__merge_dimcustomer")]
    r = defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=keys)
    assert r.success
    with sa.create_engine(dwu).connect() as c:
        stg = c.execute(sa.text("SELECT CustomerKey, CompanyName, City FROM StgCustomer ORDER BY 1")).fetchall()
        dim = c.execute(sa.text("SELECT CustomerKey, City FROM DimCustomer ORDER BY 1")).fetchall()
    assert [tuple(x) for x in stg] == [(1, "Contoso", "Seattle"), (2, "Fabrikam", "Chicago")]   # truncated, then CustomerID -> CustomerKey
    assert [tuple(x) for x in dim] == [(1, "Seattle"), (2, "Chicago")]                         # both GO batches of the merge ran


def test_export_sales_writes_the_sheet_then_stops_at_the_pivot_stub(cookbook, dw, tmp_path, monkeypatch):
    from cookbook_demo.runtime import SsisCaveat
    with dw.begin() as c:
        c.execute(sa.text("INSERT INTO CategorySummary VALUES ('Bikes', 2, 1500.5, 3000), ('Socks', 1, 9.5, 9.5)"))
    xl = tmp_path / "summary.xlsx"
    monkeypatch.setenv("SSIS_FILE_REPORT_WORKBOOK", str(xl))
    with pytest.raises(SsisCaveat, match="Pivot"):
        cookbook["pkg"]("exportsales").run_package_exportsales(log=lambda *a: None)
    df = pd.read_excel(xl, sheet_name="Summary")
    assert list(df.CategoryName) == ["Bikes", "Socks"] and list(df.Products) == [2, 1]


class Recorder:
    def __init__(self):
        self.sql, self.flows = [], []


def test_wwi_daily_etl_runs_its_containers_in_order_with_recording_fakes(wwi, monkeypatch):
    """WWI's procedures (Integration.GetLineageKey, ...) exist only in SQL Server: record the calls instead and answer the single-row results."""
    pkg = wwi["pkg"]("dailyetlmain")
    rec = Recorder()

    def fake_sql(ctx, task, conn, sql, params=(), result_type="None", results=(), timeout=0):
        rec.sql.append((task, conn, [ctx.v(v) for _, v in params]))
        for name, var in results:
            ctx.set(var, {"LineageKey": 7, "CutoffTime": ctx.v("User::TargetETLCutoffTime")}[name])

    monkeypatch.setattr(pkg, "exec_sql", fake_sql)
    monkeypatch.setattr(pkg, "run_dataflow", lambda ctx, task, comps: rec.flows.append((task, ctx.v("User::TableName"), [c["kind"] for c in comps])))
    ctx = pkg.run_package_dailyetlmain(log=lambda *a: None)
    tasks = [t for t, _, _ in rec.sql]
    assert tasks[0] == "Ensure Date Dimension includes current year"
    assert tasks[1:5] == ["Get Lineage Key", "Truncate City_Staging", "Get Last City ETL Cutoff Time", "Migrate Staged City Data"]
    assert tasks[5:] == ["Get Lineage Key", "Truncate Customer_Staging", "Get Last Customer ETL Cutoff Time", "Migrate Staged Customer Data"]
    # Set TableName (Expression task) feeds the lineage-key call; the cutoff expression trimmed the milliseconds
    assert rec.sql[1][2][0] == "City" and rec.sql[5][2][0] == "Customer"
    assert ctx.v("User::TargetETLCutoffTime").microsecond == 0 and ctx.v("User::LineageKey") == 7
    assert rec.flows == [("Extract Updated City Data to Staging", "City", ["sql_source", "sql_dest"]),
                         ("Extract Updated Customer Data to Staging", "Customer", ["sql_source", "sql_dest"])]


class FakeSMTP:
    sent = []

    def __init__(self, host=None, port=None, *a, **k):
        self.host, self.port = host, port

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def ehlo(self, *a, **k):
        pass

    def starttls(self, *a, **k):
        pass

    def login(self, *a, **k):
        pass

    def send_message(self, msg, *a, **k):
        FakeSMTP.sent.append((self.host, msg))

    def sendmail(self, frm, to, msg, *a, **k):
        FakeSMTP.sent.append((self.host, msg))

    def quit(self):
        pass

    def close(self):
        pass


def test_notify_load_runs_parameterized_sql_and_send_mail_on_registry_components(cookbook, tmp_path, monkeypatch):
    import dagster as dg
    url = f"sqlite:///{(tmp_path / 'dw3.db').as_posix()}"
    with sa.create_engine(url).begin() as c:
        c.execute(sa.text("CREATE TABLE StageSales (Region TEXT, Amount INTEGER)"))
        c.execute(sa.text("INSERT INTO StageSales VALUES ('West', 1), ('East', 2), ('West', 3)"))
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    FakeSMTP.sent = []
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)
    defs = dg.load_from_defs_folder(path_within_project=cookbook["out"] / "src" / "cookbook_demo")
    keys = [dg.AssetKey("notifyload__purge_region_stage"), dg.AssetKey("notifyload__tell_data_ops")]
    assert defs.get_implicit_global_asset_job_def().execute_in_process(asset_selection=keys).success
    with sa.create_engine(url).connect() as c:
        assert [r[0] for r in c.execute(sa.text("SELECT Region FROM StageSales"))] == ["East"]     # ? bound to User::Region = 'West'
    assert len(FakeSMTP.sent) == 1 and FakeSMTP.sent[0][0] == "smtp.example.com"
    assert "Region stage purged" in str(FakeSMTP.sent[0][1])
    assert "X-Priority: 1 (Highest)" in str(FakeSMTP.sent[0][1])          # Priority High, on email_send_asset's priority (registry 0.10.232)
