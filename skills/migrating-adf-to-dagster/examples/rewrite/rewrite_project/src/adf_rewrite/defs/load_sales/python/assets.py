"""Hand-written steps of the rewritten Fabric pipeline `Load Sales` (see the unit's __init__.py for the accounting)."""
import datetime as dt
import os
import smtplib
from email.message import EmailMessage

import dagster as dg
import requests
import sqlalchemy as sa

from adf_rewrite.azure_runs import _credential, required_env, run_fabric_item

GROUP = "load_sales"


def trigger_date(context) -> str:
    """pipeline().TriggerTime formatted yyyy-MM-dd: the schedule's tick time (UTC, as TriggerTime is), else now."""
    tick = context.run.tags.get("dagster/scheduled_execution_time")
    t = dt.datetime.fromisoformat(tick) if tick else dt.datetime.now(dt.timezone.utc)
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%d")


@dg.asset(group_name=GROUP, kinds={"http", "onelake"}, description="RAW-Product.csv from the products site, as SalesLH.Lakehouse/Files/raw/product.csv")
def load_sales_raw_products(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    import fsspec
    url = required_env("ADF_CONN_CONNECTION_E18DA205").rstrip("/") + "/RAW-Product.csv"
    body = requests.get(url, timeout=300)
    body.raise_for_status()
    ws = required_env("FABRIC_WORKSPACE_NAME")
    fs = fsspec.filesystem("abfss", account_name="onelake", account_host="onelake.blob.fabric.microsoft.com", credential=_credential())
    path = f"{ws}/SalesLH.Lakehouse/Files/raw/product.csv"
    with fs.open(path, "wb") as f:
        f.write(body.content)
    return dg.MaterializeResult(metadata={"bytes": len(body.content), "path": path})


@dg.asset(group_name=GROUP, kinds={"fabric", "notebook"}, deps=[load_sales_raw_products], description="Fabric notebook 'Clean Sales'")
def load_sales_clean_sales(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    out = run_fabric_item(context, required_env("FABRIC_WORKSPACE_ID"), "Clean Sales", "Notebook",
                          {"run_date": {"value": trigger_date(context), "type": "string"}})
    return dg.MaterializeResult(metadata=out)


@dg.asset(group_name=GROUP, kinds={"fabric", "dataflow"}, deps=[load_sales_clean_sales], description="Fabric Dataflow Gen2 'Sales Prep'")
def load_sales_sales_prep(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    out = run_fabric_item(context, required_env("FABRIC_WORKSPACE_ID"), "Sales Prep", "Dataflow")
    return dg.MaterializeResult(metadata=out)


@dg.asset(group_name=GROUP, kinds={"fabric", "warehouse"}, deps=["load_sales_product"], description="dbo.fact_sales loaded by [dbo].[load_fact_sales]")
def load_sales_fact_sales(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    run_date = trigger_date(context)
    with sa.create_engine(required_env("ADF_CONN_SALESWH")).begin() as con:
        con.execute(sa.text("EXEC [dbo].[load_fact_sales] @run_date = :run_date"), {"run_date": run_date})
    return dg.MaterializeResult(metadata={"run_date": run_date})


@dg.asset(group_name=GROUP, kinds={"teams"}, deps=["load_sales_semantic_model"], ins={"load_sales_row_count": dg.AssetIn()},
          description="What pipeline Notify Team does: the row count posted to the team's channel")
def load_sales_notify(context: dg.AssetExecutionContext, load_sales_row_count) -> dg.MaterializeResult:
    rows = load_sales_row_count[0]["n"] if load_sales_row_count else 0
    msg = f"Sales load finished: {rows} rows"
    r = requests.post(required_env("NOTIFY_TEAM_TEAMS_WEBHOOK"), json={"text": f"<p>{msg}</p>"}, timeout=60)
    r.raise_for_status()
    return dg.MaterializeResult(metadata={"message": msg})


load_sales = dg.define_asset_job("load_sales_assets", selection=dg.AssetSelection.groups(GROUP))


@dg.run_failure_sensor(name="load_sales_mail_on_failure", default_status=dg.DefaultSensorStatus.STOPPED)
def load_sales_mail_on_failure(context: dg.RunFailureSensorContext):
    if context.dagster_run.job_name not in ("load_sales", "load_sales_assets"):
        return
    failed = [e for e in context.get_step_failure_events() if e.step_key == "load_sales_fact_sales"]
    if not failed:
        return
    err = failed[0].event_specific_data.error.message if failed[0].event_specific_data and failed[0].event_specific_data.error else context.failure_event.message
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["Importance"] = required_env("SMTP_FROM"), "data-team@contoso.com", "Load Sales failed", "High"
    m.set_content(f"<p>Run {context.dagster_run.run_id} failed: {err}</p>", subtype="html")
    with smtplib.SMTP(os.environ.get("SMTP_HOST", "smtp.office365.com"), int(os.environ.get("SMTP_PORT", "587"))) as s:
        s.starttls()
        s.login(required_env("SMTP_USER"), required_env("SMTP_PASSWORD"))
        s.send_message(m)
