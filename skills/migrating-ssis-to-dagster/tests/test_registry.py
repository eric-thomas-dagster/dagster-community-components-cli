"""The registry component mappings (reference/component-wishlist-open.md rows 1-9 and 11), materialized against SQLite, local folders (and a UNC path
to this machine where the admin share is reachable) and an in-memory FTP fake. Each test runs the generated defs.yaml components, not the runtime."""
import ftplib
import os
from pathlib import Path

import pandas as pd
import pytest
import sqlalchemy as sa
import yaml


def _defs(fx):
    import dagster as dg
    pkg = next(p for p in (fx["out"] / "src").iterdir() if (p / "defs").is_dir())
    return dg.load_from_defs_folder(path_within_project=pkg)


def _run(fx, *keys):
    import dagster as dg
    return _defs(fx).get_implicit_global_asset_job_def().execute_in_process(asset_selection=[dg.AssetKey(k) for k in keys], raise_on_error=False)


def _error(r):
    for e in r.all_events:
        d = e.event_specific_data
        if e.is_failure and getattr(d, "error", None):
            er = d.error
            while getattr(er, "cause", None):
                er = er.cause
            return er.message
    return ""


def _yaml(fx, pkg, key):
    pkg_dir = next(p for p in (fx["out"] / "src").iterdir() if (p / "defs").is_dir())
    return yaml.safe_load((pkg_dir / "defs" / pkg / key / "defs.yaml").read_text(encoding="utf-8"))


def _rows(url, sql):
    with sa.create_engine(url).connect() as c:
        return [tuple(r) for r in c.execute(sa.text(sql)).fetchall()]


@pytest.fixture()
def db(tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'dw.db').as_posix()}"
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    return url


def _exec(url, *stmts):
    with sa.create_engine(url).begin() as c:
        for s in stmts:
            c.execute(sa.text(s))


def test_registry_shapes_map_to_components(registry):
    cov = registry["manifest"]["coverage"]
    assert cov == {"tasks": 15, "component": 14, "python": 1, "stub": 0, "disabled": 0}
    became = {r.path: r.became for res in registry["results"] for r in res.rows}
    assert became["FileOps\\Remove Marker"].startswith("Python")          # DeleteFile: no cloud_storage_copy_asset operation
    assert became["ShapeOrders\\Shape Orders"] == "component dataframe_from_sql + dataframe_transform_chain + dataframe_to_table"
    assert became["ShapeOrders\\Match Customers"] == "component lookup + dataframe_to_table"
    assert became["DimProductScd\\Load DimProduct"] == "component scd_type_2"
    # registry 0.10.235: the DataFrame components take dry_run too; gate 4 runs a DataFrame reader with the assets it loads
    for pkg, key in (("shapeorders", "shapeorders__shape_orders__orders"), ("shapeorders", "shapeorders__shape_orders__bigorders"),
                     ("shapeorders", "shapeorders__match_customers"), ("dimproductscd", "dimproductscd__load_dimproduct")):
        a = _yaml(registry, pkg, key)["attributes"]
        assert a["dry_run"] == "{{ env.SSIS_DRY_RUN == '1' }}", key
    assert _yaml(registry, "shapeorders", "shapeorders__shape_orders__orders")["attributes"]["database_url_env_var"] == "SSIS_CONN_CMGR_DW"
    w = registry["manifest"]["dry_run_with"]
    assert "shapeorders__shape_orders__orders" in w["shapeorders__shape_orders__bigorders"] and "shapeorders__shape_orders__orders" not in w   # the source loads nothing


# ---------------------------------------------------------------- row 6: literal File System tasks

def _unc(path: Path) -> str | None:
    drive, rest = os.path.splitdrive(str(path))
    if not drive.endswith(":"):
        return None
    unc = "\\\\localhost\\" + drive[0] + "$" + rest
    return unc if os.path.isdir(unc) else None


def test_file_system_tasks_run_on_cloud_storage_copy_with_move_and_directory_operations(registry, tmp_path, monkeypatch):
    landing, scratch, archive, drop = tmp_path / "landing", tmp_path / "scratch", tmp_path / "archive", tmp_path / "drop"
    for d in (scratch, archive, drop):
        d.mkdir()
    (scratch / "old.tmp").write_text("x", encoding="utf-8")
    (scratch / "sub").mkdir()
    (scratch / "sub" / "deep.tmp").write_text("y", encoding="utf-8")
    (drop / "orders.csv").write_bytes(b"OrderNo,Customer\r\n1,a\r\n")
    share = _unc(archive)            # \\localhost\C$\... : the MoveFile target as a UNC path, read and written through the OS
    monkeypatch.setenv("SSIS_FILE_LANDING_FOLDER", str(landing))
    monkeypatch.setenv("SSIS_FILE_ORDERS_FILE", str(drop / "orders.csv"))
    monkeypatch.setenv("SSIS_FILE_ARCHIVE_SHARE", share or str(archive))
    monkeypatch.setenv("SSIS_FILE_SCRATCH_FOLDER", str(scratch))
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    r = _run(registry, "fileops__make_landing", "fileops__copy_orders", "fileops__archive_orders", "fileops__clear_scratch")
    assert r.success, _error(r)
    assert (landing / "orders.csv").read_bytes() == b"OrderNo,Customer\r\n1,a\r\n"      # CreateDirectory, then CopyFile into the folder
    # Copy Orders has OverwriteDestination false: if_exists fail (0.10.235) fails on the existing copy and writes nothing
    (drop / "orders.csv").write_bytes(b"changed")
    r2 = _run(registry, "fileops__copy_orders")
    assert not r2.success and (landing / "orders.csv").read_bytes() == b"OrderNo,Customer\r\n1,a\r\n"
    (drop / "orders.csv").unlink()
    assert _yaml(registry, "fileops", "fileops__copy_orders")["attributes"]["if_exists"] == "fail"
    assert (archive / "orders.csv").exists() and not (drop / "orders.csv").exists()      # MoveFile: copied, then the source deleted
    assert scratch.is_dir() and list(scratch.iterdir()) == []                            # DeleteDirectoryContent keeps the folder
    a = _yaml(registry, "fileops", "fileops__archive_orders")["attributes"]
    assert a["copy_mode"] == "move" and a["sink_path"].endswith("~ '/orders.csv' }}")
    if share is None:
        pytest.skip("\\\\localhost admin share not reachable: the move ran on the local path")


def test_create_directory_fails_if_it_exists_when_overwrite_is_off(registry, tmp_path, monkeypatch):
    a = _yaml(registry, "fileops", "fileops__make_landing")["attributes"]
    assert a["file_operation"] == "create_directory" and a["fail_if_directory_exists"] is True     # TaskOverwriteDestFile False in the fixture
    (tmp_path / "landing").mkdir()
    monkeypatch.setenv("SSIS_FILE_LANDING_FOLDER", str(tmp_path / "landing"))
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    assert not _run(registry, "fileops__make_landing").success


# ---------------------------------------------------------------- row 5: literal FTP tasks

class MemFTP:
    """ftplib.FTP stand-in over a dict of remote files."""
    files: dict = {}
    calls: list = []

    def __init__(self, *a, **k):
        pass

    def connect(self, host, port=21, timeout=None):
        MemFTP.calls.append(("connect", host, port))

    def login(self, user="", passwd=""):
        MemFTP.calls.append(("login", user, passwd))

    def set_pasv(self, v):
        MemFTP.calls.append(("pasv", v))

    def mlsd(self, path=".", facts=None):
        p = path.rstrip("/") + "/"
        return [(k[len(p):], {"type": "file"}) for k in MemFTP.files if k.startswith(p) and "/" not in k[len(p):]]

    def nlst(self, path="."):
        return [n for n, _ in self.mlsd(path)]

    def size(self, path):
        if path not in MemFTP.files:
            raise ftplib.error_perm("550 not found")
        return len(MemFTP.files[path])

    def retrbinary(self, cmd, cb, *a, **k):
        cb(MemFTP.files[cmd.split(" ", 1)[1]])

    def storbinary(self, cmd, fh, *a, **k):
        MemFTP.files[cmd.split(" ", 1)[1]] = fh.read()

    def delete(self, path):
        MemFTP.files.pop(path)

    def quit(self):
        pass

    close = quit


def test_ftp_send_and_receive_run_on_ftp_transfer_asset(registry, tmp_path, monkeypatch):
    out, inbox = tmp_path / "out", tmp_path / "in"
    out.mkdir()
    inbox.mkdir()
    (out / "report.csv").write_bytes(b"a,b\r\n")
    (inbox / "orders_1.csv").write_bytes(b"kept")       # TaskOverwriteDest False: an existing local file fails the task, as in SSIS
    MemFTP.files = {"/outbound/orders_1.csv": b"new 1", "/outbound/orders_2.csv": b"new 2", "/outbound/readme.txt": b"no"}
    MemFTP.calls = []
    monkeypatch.setattr(ftplib, "FTP", MemFTP)
    monkeypatch.setenv("SSIS_FTP_PARTNER_FTP_PASSWORD", "test-password")
    monkeypatch.setenv("SSIS_FILE_OUTBOX_FILE", str(out / "report.csv"))
    monkeypatch.setenv("SSIS_FILE_INBOX_FOLDER", str(inbox))
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    r = _run(registry, "ftpops__send_report", "ftpops__fetch_orders")
    assert not r.success and "already exist" in _error(r)
    assert MemFTP.files["/inbound/report.csv"] == b"a,b\r\n"
    assert (inbox / "orders_1.csv").read_bytes() == b"kept"
    (inbox / "orders_1.csv").unlink()
    r = _run(registry, "ftpops__fetch_orders")
    assert r.success, _error(r)
    assert (inbox / "orders_1.csv").read_bytes() == b"new 1" and (inbox / "orders_2.csv").read_bytes() == b"new 2"
    assert not (inbox / "readme.txt").exists()                     # only the remote wildcard's matches
    assert ("connect", "ftp.partner.example", 21) in MemFTP.calls and ("login", "etl", "test-password") in MemFTP.calls and ("pasv", True) in MemFTP.calls


# ---------------------------------------------------------------- row 4: Execute SQL result sets

def test_execute_sql_result_sets_become_the_asset_value(registry, db):
    _exec(db, "CREATE TABLE DimCustomer (CustomerKey INTEGER)", "INSERT INTO DimCustomer VALUES (1), (2), (3)",
          "CREATE TABLE DimRegion (RegionCode TEXT, RegionName TEXT)", "INSERT INTO DimRegion VALUES ('W', 'West'), ('E', 'East')")
    r = _run(registry, "sqlresults__count_customers", "sqlresults__list_regions")
    assert r.success, _error(r)
    import dagster as dg
    assert r.asset_value(dg.AssetKey("sqlresults__count_customers")) == {"Customers": 3}
    assert r.asset_value(dg.AssetKey("sqlresults__list_regions")) == [{"RegionCode": "E", "RegionName": "East"}, {"RegionCode": "W", "RegionName": "West"}]


# ---------------------------------------------------------------- rows 2 and 3: flat file load, parameterized fast-load copy

def test_flat_file_load_and_parameterized_fast_load_copy(registry, db, tmp_path, monkeypatch):
    csv = tmp_path / "orders.csv"
    csv.write_bytes(b'OrderNo,Customer,Amount,Region,Status\r\n1,"Contoso, Ltd",120,W,PAID\r\n2,Fabrikam,,E,OPEN\r\n3,Tailspin,80,W,PAID\r\n')
    monkeypatch.setenv("SSIS_FILE_ORDERS_CSV", str(csv))
    _exec(db, "CREATE TABLE StageOrders (OrderNumber TEXT, Customer TEXT, Amount TEXT, Region TEXT, Status TEXT)",
          "CREATE TABLE PaidOrders (OrderNumber TEXT, Customer TEXT, Amount TEXT)")
    r = _run(registry, "loadorders__load_orders_file", "loadorders__copy_paid_orders")
    assert r.success, _error(r)
    assert _rows(db, "SELECT * FROM StageOrders ORDER BY 1") == [("1", "Contoso, Ltd", "120", "W", "PAID"), ("2", "Fabrikam", None, "E", "OPEN"),
                                                               ("3", "Tailspin", "80", "W", "PAID")]   # RetainNulls: the empty Amount is NULL
    assert _rows(db, "SELECT * FROM PaidOrders ORDER BY 1") == [("1", "Contoso, Ltd", "120"), ("3", "Tailspin", "80")]   # Status = ? bound to 'PAID'
    a = _yaml(registry, "loadorders", "loadorders__copy_paid_orders")["attributes"]
    assert a["source_parameters"] == {"p0": "PAID"} and ":p0" in a["source_query"]
    assert a["destination_options"] == {"keep_nulls": False, "keep_identity": True, "table_lock": True, "batch_size": 500}


# ---------------------------------------------------------------- rows 1, 8, 9: dataframe_transform_chain, lookup, dataframe_to_excel

SHAPE_DDL = ["CREATE TABLE Orders (OrderNumber TEXT, Customer TEXT, Amount INTEGER, Region TEXT)",
             "INSERT INTO Orders VALUES ('1', ' contoso ', 250, 'W'), ('2', 'fabrikam', 40, 'E'), ('3', 'tailspin', 120, 'W'), ('4', 'wingtip', 10, 'N'), "
             "('5', 'litware', 900, 'E')",
             "CREATE TABLE DimRegion (RegionCode TEXT, RegionName TEXT)", "INSERT INTO DimRegion VALUES ('W', 'West'), ('E', 'East')",
             "CREATE TABLE DimCustomer (CustomerName TEXT, CustomerKey INTEGER)",
             "INSERT INTO DimCustomer VALUES (' contoso ', 11), ('tailspin', 13), ('litware', 15)",
             "CREATE TABLE BigOrders (OrderNumber TEXT, Customer TEXT, Amount INTEGER, RegionName TEXT)",
             "CREATE TABLE SmallOrders (OrderNumber TEXT, Customer TEXT, Amount INTEGER, RegionName TEXT)",
             "CREATE TABLE UnknownRegionOrders (OrderNumber TEXT, Region TEXT)",
             "CREATE TABLE RegionSummary (Region TEXT, Orders INTEGER, Total INTEGER)",
             "CREATE TABLE OrderCustomer (OrderNumber TEXT, Customer TEXT, CustomerKey INTEGER)",
             "CREATE TABLE OrphanOrders (OrderNumber TEXT, Customer TEXT)"]


def _shape_keys(fx):
    return [a["asset"] for res in fx["results"] if res.slug == "shapeorders" for a in res.assets]


def test_data_flows_run_on_transform_chain_lookup_and_excel_sinks(registry, db, tmp_path, monkeypatch):
    _exec(db, *SHAPE_DDL)
    xl = tmp_path / "Regions.xlsx"
    with pd.ExcelWriter(xl) as w:                                   # the sheet exists with a header row, as an SSIS Excel destination needs
        pd.DataFrame({"Region": ["prior"], "Total Amount": [1.0]}).to_excel(w, sheet_name="Regions", index=False)
    monkeypatch.setenv("SSIS_FILE_REGION_WORKBOOK", str(xl))
    r = _run(registry, *_shape_keys(registry))
    assert r.success, _error(r)
    # Shape Orders: derived (UPPER(TRIM)) -> lookup (no match redirected) -> split on the derived band -> sort / row count -> three tables
    assert _rows(db, "SELECT * FROM BigOrders") == [("5", "LITWARE", 900, "East"), ("1", "CONTOSO", 250, "West"), ("3", "TAILSPIN", 120, "West")]
    assert _rows(db, "SELECT * FROM SmallOrders") == [("2", "FABRIKAM", 40, "East")]
    assert _rows(db, "SELECT * FROM UnknownRegionOrders") == [("4", "N")]
    import dagster as dg
    mat = r.asset_materializations_for_node("shapeorders__shape_orders")
    md = {k: v.value for m in mat for k, v in m.metadata.items()}
    assert md["row_count/SmallCount"] == 1
    # Summarize Regions: aggregate -> multicast -> table and Excel sheet (rows appended under the existing ones, Total renamed)
    assert sorted(_rows(db, "SELECT * FROM RegionSummary")) == [("E", 2, 940), ("N", 1, 10), ("W", 2, 370)]
    sheet = pd.read_excel(xl, sheet_name="Regions")
    assert list(sheet.columns) == ["Region", "Total Amount"] and list(sheet.Region)[0] == "prior" and sorted(sheet.Region[1:]) == ["E", "N", "W"]
    # Match Customers: the lookup component (source + reference query), matched rows and the no-match output to their tables
    assert sorted(_rows(db, "SELECT * FROM OrderCustomer")) == [("1", " contoso ", 11), ("3", "tailspin", 13), ("5", "litware", 15)]
    assert sorted(_rows(db, "SELECT * FROM OrphanOrders")) == [("2", "fabrikam"), ("4", "wingtip")]
    _ = dg


def test_data_flow_pipelines_dry_run_end_to_end_without_a_connection(registry, db, tmp_path, monkeypatch):
    _exec(db, *SHAPE_DDL)
    monkeypatch.setenv("SSIS_DRY_RUN", "1")
    monkeypatch.delenv("SSIS_CONN_CMGR_DW")                 # dry_run (0.10.235) reads no connection env var
    monkeypatch.setenv("SSIS_FILE_REGION_WORKBOOK", str(tmp_path / "Regions.xlsx"))
    r = _run(registry, *_shape_keys(registry), "dimproductscd__load_dimproduct")
    assert r.success, _error(r)
    assert _rows(db, "SELECT COUNT(*) FROM BigOrders") == [(0,)] and not (tmp_path / "Regions.xlsx").exists()


# ---------------------------------------------------------------- row 7: SCD wizard on scd_type_2

def test_scd_wizard_flow_runs_on_scd_type_2_warehouse_merge(registry, db):
    _exec(db, "CREATE TABLE StgProduct (ProductCode TEXT, ProductName TEXT, Color TEXT, Category TEXT)",
          "INSERT INTO StgProduct VALUES ('A', 'Alpha 2', 'red', 'tools'), ('B', 'Beta', 'green', 'toys'), ('C', 'Gamma', 'blue', 'toys')",
          "CREATE TABLE DimProduct (ProductCode TEXT, ProductName TEXT, Color TEXT, Category TEXT, StartDate TIMESTAMP, EndDate TIMESTAMP)",
          "INSERT INTO DimProduct VALUES ('A', 'Alpha', 'red', 'tools', '2020-01-01', NULL), ('B', 'Beta', 'blue', 'toys', '2020-01-01', NULL)")
    r = _run(registry, "dimproductscd__load_dimproduct")
    assert r.success, _error(r)
    rows = _rows(db, "SELECT ProductCode, ProductName, Color, EndDate IS NULL FROM DimProduct ORDER BY ProductCode, EndDate IS NULL")
    assert rows == [("A", "Alpha 2", "red", 1),            # changing attribute: updated in place on the current row
                    ("B", "Beta", "blue", 0),             # historical attribute: the current row expired ...
                    ("B", "Beta", "green", 1),            # ... and a new version inserted
                    ("C", "Gamma", "blue", 1)]            # new member
    assert _rows(db, "SELECT COUNT(*) FROM DimProduct WHERE StartDate IS NULL") == [(0,)]


def test_scd_fixed_attribute_change_fails(registry, db):
    _exec(db, "CREATE TABLE StgProduct (ProductCode TEXT, ProductName TEXT, Color TEXT, Category TEXT)",
          "INSERT INTO StgProduct VALUES ('A', 'Alpha', 'red', 'garden')",
          "CREATE TABLE DimProduct (ProductCode TEXT, ProductName TEXT, Color TEXT, Category TEXT, StartDate TIMESTAMP, EndDate TIMESTAMP)",
          "INSERT INTO DimProduct VALUES ('A', 'Alpha', 'red', 'tools', '2020-01-01', NULL)")
    assert not _run(registry, "dimproductscd__load_dimproduct").success      # FailOnFixedAttributeChange


# ---------------------------------------------------------------- rows 9 and 11 on the cookbook's ExportSales

def test_export_sales_runs_on_dataframe_to_excel_and_pivot(cookbook, tmp_path, monkeypatch):
    url = f"sqlite:///{(tmp_path / 'dw.db').as_posix()}"
    _exec(url, "CREATE TABLE CategorySummary (CategoryName TEXT, Products INTEGER, AvgPrice NUMERIC, MaxPrice NUMERIC)",
          "INSERT INTO CategorySummary VALUES ('Bikes', 2, 1500.5, 3000), ('Socks', 1, 9.5, 9.5)",
          "CREATE TABLE MonthlySales (CategoryName TEXT, SalesMonth TEXT, Amount REAL)",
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
    assert list(wide.columns) == ["CategoryName", "Jan", "Feb"]
    assert wide.Jan.tolist() == [10, 1] and wide.Feb.iloc[0] == 20 and pd.isna(wide.Feb.iloc[1])
    # PassThroughUnmatchedPivotKeys false: a month the Pivot does not list fails; a repeated set key + pivot key fails too
    _exec(url, "INSERT INTO MonthlySales VALUES ('Socks', 'Mar', 5)")
    r = _run(cookbook, "exportsales__pivot_monthly_sales")
    assert not r.success and "Mar" in _error(r)
    _exec(url, "DELETE FROM MonthlySales WHERE SalesMonth = 'Mar'", "INSERT INTO MonthlySales VALUES ('Bikes', 'Jan', 3)")
    assert not _run(cookbook, "exportsales__pivot_monthly_sales").success


def test_cookbook_end_date_only_scd_runs_on_scd_type_2(cookbook, tmp_path, monkeypatch):
    """DimCustomerScd's dimension has EndDate and no start date: effective_from_column null (registry 0.10.235)."""
    url = f"sqlite:///{(tmp_path / 'dw.db').as_posix()}"
    _exec(url, "CREATE TABLE StgCustomer (CustomerKey INTEGER, CompanyName TEXT, City TEXT, LoadDate TIMESTAMP)",
          "CREATE TABLE DimCustomerHistory (CustomerKey INTEGER, CompanyName TEXT, City TEXT, EndDate TIMESTAMP)",
          "INSERT INTO DimCustomerHistory VALUES (1, 'Contoso', 'Seattle', NULL), (2, 'Fabrikam', 'Boston', NULL), (3, 'Tailspin', 'Denver', NULL), "
          "(3, 'Tailspin', 'Austin', '2020-01-01')",
          "INSERT INTO StgCustomer VALUES (1, 'Contoso Ltd', 'Seattle', NULL), (2, 'Fabrikam', 'Chicago', NULL), (3, 'Tailspin', 'Denver', NULL), "
          "(4, 'Northwind', 'Portland', NULL)")
    monkeypatch.setenv("SSIS_CONN_CMGR_DW", url)
    monkeypatch.delenv("SSIS_DRY_RUN", raising=False)
    a = _yaml(cookbook, "dimcustomerscd", "dimcustomerscd__load_dimcustomer_scd")["attributes"]
    assert a["effective_from_column"] is None and a["effective_to_column"] == "EndDate"
    r = _run(cookbook, "dimcustomerscd__load_dimcustomer_scd")
    assert r.success, _error(r)
    rows = _rows(url, "SELECT CustomerKey, CompanyName, City, EndDate IS NULL FROM DimCustomerHistory ORDER BY CustomerKey, EndDate IS NULL, City")
    assert rows == [(1, "Contoso Ltd", "Seattle", 1),                         # changing attribute: updated in place
                    (2, "Fabrikam", "Boston", 0), (2, "Fabrikam", "Chicago", 1),   # historical: expired + new row
                    (3, "Tailspin", "Austin", 0), (3, "Tailspin", "Denver", 1),     # unchanged
                    (4, "Northwind", "Portland", 1)]                        # new
