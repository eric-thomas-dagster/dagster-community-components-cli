"""The generated cookbook and registry packages against a real SQL Server and a real SMTP server (smtp4dev), where the other tests use SQLite and
recording fakes. CI runs these in the `ssis-containers` job of migration-skills-tests.yml, which starts mcr.microsoft.com/mssql/server:2022-latest and
rnwood/smtp4dev. Locally they skip unless SSIS_TEST_MSSQL_URL is set:

- SSIS_TEST_MSSQL_URL: a SQLAlchemy URL to the server's master database (each test creates and drops its own database)
- SSIS_TEST_SMTP_HOST / SSIS_TEST_SMTP_PORT / SSIS_TEST_SMTP_API: smtp4dev's SMTP host and port and its web API (http://host:port); the mail tests skip
  without them

The SQL in the fixtures is what the packages carry, unchanged; only the tests' own DDL is T-SQL here."""
import json
import os
import urllib.request
import uuid

import pandas as pd
import pytest
import sqlalchemy as sa

from test_materialize import PRODUCTS

MSSQL = os.environ.get("SSIS_TEST_MSSQL_URL", "")
SMTP_HOST, SMTP_PORT, SMTP_API = (os.environ.get(k, "") for k in ("SSIS_TEST_SMTP_HOST", "SSIS_TEST_SMTP_PORT", "SSIS_TEST_SMTP_API"))
pytestmark = pytest.mark.skipif(not MSSQL, reason="no SQL Server: set SSIS_TEST_MSSQL_URL (CI starts one in the ssis-containers job)")
needs_smtp = pytest.mark.skipif(not (SMTP_HOST and SMTP_API), reason="no smtp4dev: set SSIS_TEST_SMTP_HOST, SSIS_TEST_SMTP_PORT and SSIS_TEST_SMTP_API")


def _new_db():
    name = "ssis_" + uuid.uuid4().hex[:12]
    admin = sa.create_engine(MSSQL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(sa.text(f"CREATE DATABASE [{name}]"))
    admin.dispose()
    return name, sa.engine.make_url(MSSQL).set(database=name).render_as_string(hide_password=False)


def _drop_db(name):
    admin = sa.create_engine(MSSQL, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(sa.text(f"ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE"))
        c.execute(sa.text(f"DROP DATABASE [{name}]"))
    admin.dispose()


@pytest.fixture()
def mssql():
    """A fresh database: (url, exec, rows)."""
    made = []

    def make():
        name, url = _new_db()
        made.append(name)
        return url

    yield make
    for n in made:
        _drop_db(n)


def _exec(url, *stmts):
    e = sa.create_engine(url)
    with e.begin() as c:
        for s in stmts:
            c.execute(sa.text(s))
    e.dispose()


def _rows(url, sql):
    e = sa.create_engine(url)
    with e.connect() as c:
        out = [tuple(r) for r in c.execute(sa.text(sql)).fetchall()]
    e.dispose()
    return out


def _run(fx, *keys):
    from test_registry import _run as run
    return run(fx, *keys)


def _error(r):
    from test_registry import _error as err
    return err(r)


DW_DDL = ["CREATE TABLE DimProductCategory (CategoryCode NVARCHAR(20), ProductCategoryKey INT, CategoryName NVARCHAR(50))",
          "CREATE TABLE DimProduct (ProductAlternateKey NVARCHAR(25), EnglishProductName NVARCHAR(50), Color NVARCHAR(15), ListPrice DECIMAL(19, 4), "
          "StartDate DATE, ProductCategoryKey INT, LoadDate DATETIME2, BatchId INT)",
          "CREATE TABLE CategorySummary (CategoryName NVARCHAR(50), Products INT, AvgPrice DECIMAL(19, 4), MaxPrice DECIMAL(19, 4))",
          "CREATE TABLE EtlLog (BatchId INT, Step NVARCHAR(50), RowsAffected INT, DaysOld INT)",
          "CREATE TABLE EtlError (Source NVARCHAR(200), Message NVARCHAR(MAX))",
          "CREATE TABLE StgCustomer (CustomerKey INT, CompanyName NVARCHAR(50), City NVARCHAR(50), LoadDate DATETIME2)",
          "CREATE TABLE DimCustomer (CustomerKey INT, CompanyName NVARCHAR(50), City NVARCHAR(50))",
          "CREATE TABLE DimCustomerHistory (CustomerKey INT, CompanyName NVARCHAR(50), City NVARCHAR(50), EndDate DATETIME2)",
          "INSERT INTO DimProductCategory VALUES ('FRAME', 1, 'Frames'), ('BIKE', 2, 'Bikes'), ('SOCK', 3, 'Socks')"]


@pytest.fixture()
def dw(mssql, monkeypatch):
    url = mssql()
    _exec(url, *DW_DDL)
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.setenv("SSIS_CONN_DW_ADO_NET", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    return url


# ---------------------------------------------------------------- the runtime (generated package.py)

def test_load_products_on_sql_server(cookbook, dw, tmp_path, monkeypatch):
    f = tmp_path / "Products.csv"
    f.write_text(PRODUCTS, encoding="cp1252")
    monkeypatch.setenv("SSIS_FILE_PRODUCTSFILE", str(f))
    monkeypatch.setenv("SSIS_FILE_REJECTSFILE", str(tmp_path / "rejects.csv"))
    ctx = cookbook["pkg"]("loadproducts").run_package_loadproducts({"$Package::BatchId": 20261214}, log=lambda *a: None)
    dim = _rows(dw, "SELECT ProductAlternateKey, EnglishProductName, Color, ProductCategoryKey, BatchId FROM DimProduct ORDER BY ProductAlternateKey")
    assert dim == [("BK-M82S-38", "Mountain-100 Silver", "N/A", 2, 20261214), ("FR-R92B-58", "HL Road Frame", "Black", 1, 20261214),
                   ("SO-B909-M", "Mountain Bike Socks", "White", 3, 20261214)]
    assert ctx.v("User::RowsLoaded") == 3 and ctx.v("User::CategoryCount") == 3
    assert [r[0] for r in _rows(dw, "SELECT CategoryName FROM CategorySummary ORDER BY CategoryName")] == ["Bikes", "Frames", "Socks"]
    assert _rows(dw, "SELECT BatchId, RowsAffected FROM EtlLog") == [(20261214, 3)]      # Execute SQL with ? markers bound to variables


def test_validate_files_on_error_handler_logs_to_sql_server(cookbook, dw):
    from cookbook_demo.runtime import SsisCaveat
    with pytest.raises(SsisCaveat, match="Script Task"):
        cookbook["pkg"]("validatefiles").run_package_validatefiles(log=lambda *a: None)
    err = _rows(dw, "SELECT Source, Message FROM EtlError")
    assert [s for s, _ in err] == ["Check File Header", "ValidateFiles"] and all("SSIS-CAVEAT" in m for _, m in err)


def test_runtime_scd_on_sql_server(cookbook, dw):
    _exec(dw, "INSERT INTO DimCustomerHistory VALUES (1, 'Contoso', 'Seattle', NULL), (2, 'Fabrikam', 'Boston', NULL), "
              "(3, 'Tailspin', 'Denver', NULL), (3, 'Tailspin', 'Austin', '2020-01-01')",
          "INSERT INTO StgCustomer VALUES (1, 'Contoso Ltd', 'Seattle', NULL), (2, 'Fabrikam', 'Chicago', NULL), "
              "(3, 'Tailspin', 'Denver', NULL), (4, 'Northwind', 'Portland', NULL)")
    cookbook["pkg"]("dimcustomerscd").run_package_dimcustomerscd(log=lambda *a: None)
    rows = _rows(dw, "SELECT CustomerKey, CompanyName, City, CASE WHEN EndDate IS NULL THEN 1 ELSE 0 END FROM DimCustomerHistory "
                     "ORDER BY CustomerKey, CASE WHEN EndDate IS NULL THEN 1 ELSE 0 END, City")
    assert rows == [(1, "Contoso Ltd", "Seattle", 1), (2, "Fabrikam", "Boston", 0), (2, "Fabrikam", "Chicago", 1),
                    (3, "Tailspin", "Austin", 0), (3, "Tailspin", "Denver", 1), (4, "Northwind", "Portland", 1)]


# ---------------------------------------------------------------- registry components (generated defs.yaml)

def test_stg_customers_registry_components_across_two_databases(cookbook, mssql, monkeypatch):
    src, dwu = mssql(), mssql()
    _exec(src, "CREATE TABLE Customer (CustomerID INT, CompanyName NVARCHAR(50), City NVARCHAR(50), Phone NVARCHAR(20))",
          "INSERT INTO Customer VALUES (1, 'Contoso', 'Seattle', 'x'), (2, 'Fabrikam', 'Chicago', 'y')")
    _exec(dwu, "CREATE TABLE StgCustomer (CustomerKey INT, CompanyName NVARCHAR(50), City NVARCHAR(50), LoadDate DATETIME2)",
          "CREATE TABLE DimCustomer (CustomerKey INT, CompanyName NVARCHAR(50), City NVARCHAR(50))",
          "INSERT INTO StgCustomer VALUES (9, 'stale', 'x', NULL)", "INSERT INTO DimCustomer VALUES (2, 'Fabrikam', 'Boston')")
    monkeypatch.setenv("SSIS_CONN_CMGR_SOURCE", src)
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", dwu)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    r = _run(cookbook, "stgcustomers__truncate_stgcustomer", "stgcustomers__copy_customers_to_staging", "stgcustomers__merge_dimcustomer")
    assert r.success, _error(r)
    assert _rows(dwu, "SELECT CustomerKey, CompanyName, City FROM StgCustomer ORDER BY 1") == [(1, "Contoso", "Seattle"), (2, "Fabrikam", "Chicago")]
    assert _rows(dwu, "SELECT CustomerKey, City FROM DimCustomer ORDER BY 1") == [(1, "Seattle"), (2, "Chicago")]   # both GO batches ran


def test_execute_sql_result_sets_on_sql_server(registry, mssql, monkeypatch):
    url = mssql()
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    _exec(url, "CREATE TABLE DimCustomer (CustomerKey INT)", "INSERT INTO DimCustomer VALUES (1), (2), (3)",
          "CREATE TABLE DimRegion (RegionCode NVARCHAR(5), RegionName NVARCHAR(20))", "INSERT INTO DimRegion VALUES ('W', 'West'), ('E', 'East')")
    r = _run(registry, "sqlresults__count_customers", "sqlresults__list_regions")
    assert r.success, _error(r)
    import dagster as dg
    assert r.asset_value(dg.AssetKey("sqlresults__count_customers")) == {"Customers": 3}
    assert r.asset_value(dg.AssetKey("sqlresults__list_regions")) == [{"RegionCode": "E", "RegionName": "East"}, {"RegionCode": "W", "RegionName": "West"}]


@pytest.mark.xfail(strict=True, reason="component-wishlist-open.md row 14: sql_to_database_asset sets IDENTITY_INSERT on a table without an identity "
                                      "column (SQL Server error 8106) where SSIS's KEEPIDENTITY is harmless; remove once the registry fixes it")
def test_flat_file_load_and_parameterized_fast_load_copy_on_sql_server(registry, mssql, tmp_path, monkeypatch):
    url = mssql()
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    csv = tmp_path / "orders.csv"
    csv.write_bytes(b'OrderNo,Customer,Amount,Region,Status\r\n1,"Contoso, Ltd",120,W,PAID\r\n2,Fabrikam,,E,OPEN\r\n3,Tailspin,80,W,PAID\r\n')
    monkeypatch.setenv("SSIS_FILE_ORDERS_CSV", str(csv))
    _exec(url, "CREATE TABLE StageOrders (OrderNumber NVARCHAR(10), Customer NVARCHAR(50), Amount NVARCHAR(10), Region NVARCHAR(5), Status NVARCHAR(10))",
          "CREATE TABLE PaidOrders (OrderNumber NVARCHAR(10), Customer NVARCHAR(50), Amount NVARCHAR(10))")
    r = _run(registry, "loadorders__load_orders_file", "loadorders__copy_paid_orders")
    assert r.success, _error(r)
    assert _rows(url, "SELECT * FROM StageOrders ORDER BY 1") == [("1", "Contoso, Ltd", "120", "W", "PAID"), ("2", "Fabrikam", None, "E", "OPEN"),
                                                                ("3", "Tailspin", "80", "W", "PAID")]
    assert _rows(url, "SELECT * FROM PaidOrders ORDER BY 1") == [("1", "Contoso, Ltd", "120"), ("3", "Tailspin", "80")]


SHAPE_DDL = ["CREATE TABLE Orders (OrderNumber NVARCHAR(10), Customer NVARCHAR(50), Amount INT, Region NVARCHAR(5))",
             "INSERT INTO Orders VALUES ('1', ' contoso ', 250, 'W'), ('2', 'fabrikam', 40, 'E'), ('3', 'tailspin', 120, 'W'), ('4', 'wingtip', 10, 'N'), "
             "('5', 'litware', 900, 'E')",
             "CREATE TABLE DimRegion (RegionCode NVARCHAR(5), RegionName NVARCHAR(20))", "INSERT INTO DimRegion VALUES ('W', 'West'), ('E', 'East')",
             "CREATE TABLE DimCustomer (CustomerName NVARCHAR(50), CustomerKey INT)",
             "INSERT INTO DimCustomer VALUES (' contoso ', 11), ('tailspin', 13), ('litware', 15)",
             "CREATE TABLE BigOrders (OrderNumber NVARCHAR(10), Customer NVARCHAR(50), Amount INT, RegionName NVARCHAR(20))",
             "CREATE TABLE SmallOrders (OrderNumber NVARCHAR(10), Customer NVARCHAR(50), Amount INT, RegionName NVARCHAR(20))",
             "CREATE TABLE UnknownRegionOrders (OrderNumber NVARCHAR(10), Region NVARCHAR(5))",
             "CREATE TABLE RegionSummary (Region NVARCHAR(5), Orders INT, Total INT)",
             "CREATE TABLE OrderCustomer (OrderNumber NVARCHAR(10), Customer NVARCHAR(50), CustomerKey INT)",
             "CREATE TABLE OrphanOrders (OrderNumber NVARCHAR(10), Customer NVARCHAR(50))"]


def test_data_flows_on_transform_chain_and_lookup_on_sql_server(registry, mssql, tmp_path, monkeypatch):
    from test_registry import _shape_keys
    url = mssql()
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    _exec(url, *SHAPE_DDL)
    xl = tmp_path / "Regions.xlsx"
    with pd.ExcelWriter(xl) as w:
        pd.DataFrame({"Region": ["prior"], "Total Amount": [1.0]}).to_excel(w, sheet_name="Regions", index=False)
    monkeypatch.setenv("SSIS_FILE_REGION_WORKBOOK", str(xl))
    r = _run(registry, *_shape_keys(registry))
    assert r.success, _error(r)
    assert sorted(_rows(url, "SELECT * FROM BigOrders")) == [("1", "CONTOSO", 250, "West"), ("3", "TAILSPIN", 120, "West"), ("5", "LITWARE", 900, "East")]
    assert _rows(url, "SELECT * FROM SmallOrders") == [("2", "FABRIKAM", 40, "East")]
    assert _rows(url, "SELECT * FROM UnknownRegionOrders") == [("4", "N")]
    assert sorted(_rows(url, "SELECT * FROM RegionSummary")) == [("E", 2, 940), ("N", 1, 10), ("W", 2, 370)]
    assert sorted(_rows(url, "SELECT * FROM OrderCustomer")) == [("1", " contoso ", 11), ("3", "tailspin", 13), ("5", "litware", 15)]
    assert sorted(_rows(url, "SELECT * FROM OrphanOrders")) == [("2", "fabrikam"), ("4", "wingtip")]


def test_scd_type_2_warehouse_merge_on_sql_server(registry, mssql, monkeypatch):
    url = mssql()
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    _exec(url, "CREATE TABLE StgProduct (ProductCode NVARCHAR(10), ProductName NVARCHAR(50), Color NVARCHAR(15), Category NVARCHAR(20))",
          "INSERT INTO StgProduct VALUES ('A', 'Alpha 2', 'red', 'tools'), ('B', 'Beta', 'green', 'toys'), ('C', 'Gamma', 'blue', 'toys')",
          "CREATE TABLE DimProduct (ProductCode NVARCHAR(10), ProductName NVARCHAR(50), Color NVARCHAR(15), Category NVARCHAR(20), "
          "StartDate DATETIME2, EndDate DATETIME2)",
          "INSERT INTO DimProduct VALUES ('A', 'Alpha', 'red', 'tools', '2020-01-01', NULL), ('B', 'Beta', 'blue', 'toys', '2020-01-01', NULL)")
    r = _run(registry, "dimproductscd__load_dimproduct")
    assert r.success, _error(r)
    cur = "CASE WHEN EndDate IS NULL THEN 1 ELSE 0 END"
    assert _rows(url, f"SELECT ProductCode, ProductName, Color, {cur} FROM DimProduct ORDER BY ProductCode, {cur}") == [
        ("A", "Alpha 2", "red", 1), ("B", "Beta", "blue", 0), ("B", "Beta", "green", 1), ("C", "Gamma", "blue", 1)]
    assert _rows(url, "SELECT COUNT(*) FROM DimProduct WHERE StartDate IS NULL") == [(0,)]


def test_export_sales_excel_and_pivot_on_sql_server(cookbook, mssql, tmp_path, monkeypatch):
    url = mssql()
    _exec(url, "CREATE TABLE CategorySummary (CategoryName NVARCHAR(50), Products INT, AvgPrice DECIMAL(19, 4), MaxPrice DECIMAL(19, 4))",
          "INSERT INTO CategorySummary VALUES ('Bikes', 2, 1500.5, 3000), ('Socks', 1, 9.5, 9.5)",
          "CREATE TABLE MonthlySales (CategoryName NVARCHAR(50), SalesMonth NVARCHAR(10), Amount FLOAT)",
          "INSERT INTO MonthlySales VALUES ('Bikes', 'Jan', 10), ('Bikes', 'Feb', 20), ('Socks', 'Jan', 1)")
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.setenv("SSIS_CONN_DW_ADO_NET", url)
    monkeypatch.setenv("SSIS_FILE_REPORT_WORKBOOK", str(tmp_path / "summary.xlsx"))
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    import dagster as dg
    keys = [a["asset"] for res in cookbook["results"] if res.slug == "exportsales" for a in res.assets]
    r = _run(cookbook, *keys)
    assert r.success, _error(r)
    sheet = pd.read_excel(tmp_path / "summary.xlsx", sheet_name="Summary")
    assert list(sheet.CategoryName) == ["Bikes", "Socks"] and list(sheet.Products) == [2, 1]
    wide = r.asset_value(dg.AssetKey("exportsales__pivot_monthly_sales")).sort_values("CategoryName").reset_index(drop=True)
    assert list(wide.columns) == ["CategoryName", "Jan", "Feb"] and wide.Jan.tolist() == [10, 1]


# ---------------------------------------------------------------- mail through smtp4dev

def _smtp4dev(path, method="GET"):
    req = urllib.request.Request(SMTP_API.rstrip("/") + path, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        body = resp.read()
    return json.loads(body) if body.strip() else None


def _raw(mid):
    """The message as received (headers included): smtp4dev's /raw; /source is the body."""
    return urllib.request.urlopen(SMTP_API.rstrip("/") + f"/api/messages/{mid}/raw", timeout=10).read().decode("utf-8", "replace")


def _messages():
    out = _smtp4dev("/api/messages")
    return out.get("results", out) if isinstance(out, dict) else out


@needs_smtp
def test_notify_load_sends_real_mail_through_smtp4dev(cookbook, mssql, monkeypatch):
    url = mssql()
    _exec(url, "CREATE TABLE StageSales (Region NVARCHAR(10), Amount INT)", "INSERT INTO StageSales VALUES ('West', 1), ('East', 2), ('West', 3)")
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.setenv("SMTP_HOST", SMTP_HOST)
    monkeypatch.setenv("SMTP_PORT", SMTP_PORT or "25")
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    _smtp4dev("/api/messages/*", method="DELETE")
    r = _run(cookbook, "notifyload__purge_region_stage", "notifyload__tell_data_ops")
    assert r.success, _error(r)
    assert _rows(url, "SELECT Region FROM StageSales") == [("East",)]          # DELETE ... WHERE Region = ? bound to User::Region
    msgs = _messages()
    assert len(msgs) == 1, msgs
    m = msgs[0]
    assert "Region stage purged" in m["subject"]
    assert "X-Priority: 1" in _raw(m["id"])                                  # Priority High through email_send_asset


@needs_smtp
def test_runtime_send_mail_reaches_smtp4dev(cookbook, monkeypatch):
    from cookbook_demo import runtime as rt
    monkeypatch.setenv("SMTP_HOST", SMTP_HOST)
    monkeypatch.setenv("SMTP_PORT", SMTP_PORT or "25")
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    _smtp4dev("/api/messages/*", method="DELETE")
    ctx = rt.Ctx("Probe", {}, {}, {"SMTP": {"kind": "SMTP", "server": "mail.example.com"}}, log=lambda *a: None)
    rt.send_mail(ctx, "Mail Operator", "SMTP", "etl@example.com", "ops@example.com; dba@example.com", subject="probe", body="hello", priority="High")
    msgs = _messages()
    assert len(msgs) == 1 and msgs[0]["subject"] == "probe"
    assert sorted(a.lower() for a in msgs[0].get("to", [])) == ["dba@example.com", "ops@example.com"]
    raw = _raw(msgs[0]["id"])
    assert "X-Priority: 1" in raw and "From: etl@example.com" in raw
