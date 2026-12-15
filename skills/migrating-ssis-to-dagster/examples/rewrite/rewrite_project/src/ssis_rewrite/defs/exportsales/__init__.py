"""SSIS package `ExportSales` (SSIS 2016 Cookbook sample), rewritten from its spec (rewrite route).

Two data flows in sequence: the category summary goes to an Excel sheet, then monthly sales are pivoted to one row per category. Each data flow is one asset.

- `Export Category Summary`: replaced by `exportsales_category_summary` (reads CategorySummary, writes the Summary sheet of the workbook)
- `Export Category Summary/Summary`: folded into `exportsales_category_summary` (the source query verbatim, through SSIS_CONN_DW_ADO_NET)
- `Export Category Summary/Summary Sheet`: folded into `exportsales_category_summary` (sheet Summary$ of C:\\SSIS2016Cookbook\\Files\\CategorySummary.xlsx, replaced as the Excel destination's table load does)
- `Pivot Monthly Sales`: replaced by `exportsales_monthly_pivot` (depends on exportsales_category_summary, as the Success constraint orders them)
- `Pivot Monthly Sales/Monthly`: folded into `exportsales_monthly_pivot` (the source query verbatim, through SSIS_CONN_CMGR_DW)
- `Pivot Monthly Sales/Pivot`: folded into `exportsales_monthly_pivot` (pandas: CategoryName is the set key, SalesMonth the pivot key, Amount the value; output columns CategoryName, Jan, Feb)
- `DW ADO.NET`: replaced by `SSIS_CONN_DW_ADO_NET` (env var with the SQLAlchemy URL; the source uses Integrated Security, which goes in the URL)
- `cmgr_DW`: replaced by `SSIS_CONN_CMGR_DW` (env var with the SQLAlchemy URL)
- `Report Workbook`: replaced by `ExportConfig.workbook` (run config, default the source's path C:\\SSIS2016Cookbook\\Files\\CategorySummary.xlsx)

Pivot keys (*inferred*, written before the fixture carried PivotKeyValue): the package's Pivot output has the columns Jan and Feb; this example reads SalesMonth 1 as Jan and 2 as Feb (its seed stores month numbers). The fixture now stores 'Jan' / 'Feb' and the converter maps the Pivot to the `pivot` component.
PassThroughUnmatchedPivotKeys is false: as in SSIS, a row whose SalesMonth is neither fails the asset, and so does a second row for the same category and month.
Not preserved: the Pivot output goes to no destination in the source (its rows are discarded); here they are the asset's output, stored by the IO manager. SSIS needs the
Pivot input sorted by the set key; pandas does not, so an unsorted input that SSIS would split into extra rows gives one row per category here.
Registry: considered, not used. dataframe_to_excel (live) writes one sheet into an existing workbook (if_sheet_exists: replace) but from an upstream DataFrame asset, which
would split this data flow into a read asset and a write asset. pivot (live) takes listed pivot values (pivot_values) but aggregates colliding keys (agg_func) and has no
option to fail on an unlisted pivot value or a duplicate key, which is what SSIS does here. Not verified: the Excel write did not run (the gate does not reach files on
the source machine); the pivot ran against SQLite with a seed table.
"""
import dagster as dg
import pandas as pd
import sqlalchemy as sa

SUMMARY_SQL = "SELECT CategoryName, Products, AvgPrice FROM CategorySummary"
MONTHLY_SQL = "SELECT CategoryName, SalesMonth, Amount FROM MonthlySales"
PIVOT_KEYS = {1: "Jan", 2: "Feb"}


class ExportConfig(dg.Config):
    workbook: str = "C:\\SSIS2016Cookbook\\Files\\CategorySummary.xlsx"


def _engine(env: str):
    url = dg.EnvVar(env).get_value()
    if not url:
        raise dg.Failure(f"set {env} to a SQLAlchemy URL")
    return sa.create_engine(url)


@dg.asset(group_name="exportsales", kinds={"sql", "excel"}, description="CategorySummary as the Summary sheet of the category workbook")
def exportsales_category_summary(context: dg.AssetExecutionContext, config: ExportConfig) -> dg.MaterializeResult:
    with _engine("SSIS_CONN_DW_ADO_NET").connect() as con:
        df = pd.read_sql(sa.text(SUMMARY_SQL), con)
    mode = "a" if __import__("os").path.exists(config.workbook) else "w"
    with pd.ExcelWriter(config.workbook, engine="openpyxl", mode=mode, **({"if_sheet_exists": "replace"} if mode == "a" else {})) as xl:
        df.to_excel(xl, sheet_name="Summary", index=False)
    return dg.MaterializeResult(metadata={"rows": len(df), "workbook": config.workbook})


@dg.asset(group_name="exportsales", kinds={"sql", "pandas"}, deps=[exportsales_category_summary], description="Monthly sales, one row per category, a column per month")
def exportsales_monthly_pivot(context: dg.AssetExecutionContext) -> pd.DataFrame:
    with _engine("SSIS_CONN_CMGR_DW").connect() as con:
        df = pd.read_sql(sa.text(MONTHLY_SQL), con)
    unmatched = sorted(set(df["SalesMonth"]) - set(PIVOT_KEYS))
    if unmatched:
        raise dg.Failure(f"pivot key value(s) {unmatched} match no output column (PassThroughUnmatchedPivotKeys is false)")
    dup = df.duplicated(["CategoryName", "SalesMonth"])
    if dup.any():
        raise dg.Failure(f"duplicate pivot key for {df.loc[dup, ['CategoryName', 'SalesMonth']].values.tolist()[:5]}")
    out = df.assign(month=df["SalesMonth"].map(PIVOT_KEYS)).pivot(index="CategoryName", columns="month", values="Amount").reindex(columns=list(PIVOT_KEYS.values()))
    out = out.reset_index()
    out.columns.name = None
    context.add_output_metadata({"rows": len(out)})
    return out
