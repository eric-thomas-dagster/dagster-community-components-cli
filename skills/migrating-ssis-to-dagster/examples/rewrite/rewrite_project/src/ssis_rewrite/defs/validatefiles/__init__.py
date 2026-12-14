"""SSIS package `ValidateFiles` (SSIS 2016 Cookbook sample), rewritten from its spec (rewrite route).

A Script Task checks the inbound product file's header; on failure the operator is mailed; any error in the package is logged to EtlError by the OnError handler.

- `Check File Header`: replaced by `validatefiles_header_ok` (reimplemented: the C# Main ported to Python: the first line of the file at FilePath must equal the expected header; a mismatch fails the asset as Dts.TaskResult Failure fails the task; HeaderOk is the asset's output)
- `Mail Operator`: replaced by `validatefiles_mail_operator` (run-failure sensor: when a run fails at validatefiles_header_ok, mails dataops@example.com from etl@example.com, priority High, subject "File check failed at <run start time>", body as in the source; the Failure constraint of the source)
- `OnError`: replaced by `validatefiles_log_error` (run-failure sensor on any failure of a validatefiles run: the package's OnError handler)
- `OnError/Log Error`: replaced by `validatefiles_log_error` (runs the INSERT verbatim with SourceName = the failed step and ErrorDescription = its error message, through SSIS_CONN_CMGR_DW)
- `SMTP`: replaced by `SSIS_SMTP_SERVER` (env var, default mail.example.com from the connection; port 25, no SSL, no Windows authentication, as the connection says)
- `cmgr_DW`: replaced by `SSIS_CONN_CMGR_DW` (env var with the SQLAlchemy URL)

Variables: User::FilePath is run config (`HeaderConfig.file_path`, the source's default); User::HeaderOk is the output of validatefiles_header_ok.
Parameters: the project parameters (Cmgr_DW, InboundFolder, ArchiveFolder, SmtpPassword) are not read by this package's tasks, so they are not config here; the SSISDB
environment Dev sets InboundFolder and SmtpPassword for the project, which only matters to the packages that read them.
Outcome paths: in SSIS, OnError runs when a task raises an error event; the Script Task sets TaskResult to Failure without firing an error, so whether OnError logs a bad
header in SSIS was not verified (*inferred*: it may not). Here every failed run is logged, a bad header included: a difference in what EtlError receives.
Not preserved: SSIS's System::SourceName is the task name; here it is the Dagster step name (validatefiles_header_ok). Not verified: nothing here sent mail or ran against SQL
Server; the gate materializes no asset of this package (the header check reads a file on the source machine).
"""
import os
import smtplib
from email.message import EmailMessage

import dagster as dg
import sqlalchemy as sa

EXPECTED_HEADER = "ProductNumber,Name,Color,ListPrice,CategoryCode,SellStartDate"
LOG_ERROR_SQL = "INSERT INTO EtlError (Source, Message) VALUES (?, ?)"
JOB = "validatefiles"


class HeaderConfig(dg.Config):
    file_path: str = "C:\\SSIS2016Cookbook\\Inbound\\Products.csv"


@dg.asset(group_name="validatefiles", kinds={"python"}, description="Whether the inbound product file has the expected header (fails when it does not)")
def validatefiles_header_ok(context: dg.AssetExecutionContext, config: HeaderConfig) -> bool:
    with open(config.file_path, encoding="utf-8-sig") as f:
        header = f.readline().rstrip("\r\n")
    ok = header == EXPECTED_HEADER
    if not ok:
        raise dg.Failure(f"header check failed for {config.file_path}: {header!r}")
    return ok


validatefiles = dg.define_asset_job(JOB, selection=[validatefiles_header_ok])


@dg.run_failure_sensor(name="validatefiles_mail_operator", monitored_jobs=[validatefiles], default_status=dg.DefaultSensorStatus.STOPPED)
def validatefiles_mail_operator(context: dg.RunFailureSensorContext):
    if not any(e.step_key == "validatefiles_header_ok" for e in context.get_step_failure_events()):
        return
    stats = context.instance.get_run_stats(context.dagster_run.run_id)
    started = __import__("datetime").datetime.fromtimestamp(stats.start_time).strftime("%Y-%m-%d %H:%M:%S") if stats and stats.start_time else ""
    m = EmailMessage()
    m["From"], m["To"], m["Subject"], m["X-Priority"] = "etl@example.com", "dataops@example.com", f"File check failed at {started}", "1"
    m.set_content("The inbound product file failed its header check.")
    with smtplib.SMTP(os.environ.get("SSIS_SMTP_SERVER", "mail.example.com"), 25) as s:
        s.send_message(m)


@dg.run_failure_sensor(name="validatefiles_log_error", monitored_jobs=[validatefiles], default_status=dg.DefaultSensorStatus.STOPPED)
def validatefiles_log_error(context: dg.RunFailureSensorContext):
    failed = context.get_step_failure_events()
    rows = [(e.step_key, (e.event_specific_data.error.message if e.event_specific_data and e.event_specific_data.error else context.failure_event.message) or "")
            for e in failed] or [(JOB, context.failure_event.message or "")]
    url = os.environ.get("SSIS_CONN_CMGR_DW", "")
    if not url:
        raise dg.Failure("set SSIS_CONN_CMGR_DW to a SQLAlchemy URL")
    with sa.create_engine(url).begin() as con:
        for row in rows:
            con.exec_driver_sql(LOG_ERROR_SQL, row)
