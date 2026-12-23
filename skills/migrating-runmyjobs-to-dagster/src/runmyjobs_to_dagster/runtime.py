"""Runtime helpers copied into every generated project (src/<pkg>/runtime.py).

Kept dependency-light: shell steps use subprocess; SQL steps use SQLAlchemy only if
the project installs it and the connection env var is set.
"""
RUNTIME_SOURCE = '''\
"""Helpers used by the generated RunMyJobs assets."""
import os
import string
import subprocess
import sys
import tempfile
import time
from typing import Any

import dagster as dg


def rmj_caveat(reason: str) -> None:
    """A part of the RunMyJobs definition the converter did not translate. Fails loudly, with the reason."""
    raise dg.Failure(description=f"RMJ-CAVEAT: {reason}")


def _dry() -> bool:
    """RMJ_DRY_RUN=1 (set by `validate --execute`): render and log the work, do not run it."""
    return os.environ.get("RMJ_DRY_RUN") == "1"


def _with_partition(context: dg.AssetExecutionContext, params: dict[str, Any]) -> dict[str, Any]:
    """A run-date parameter written as {partition_key} (a partitioned chain) takes the run's partition key."""
    if not any(v == "{partition_key}" for v in params.values()):
        return params
    key = context.partition_key if context.has_partition_key else ""
    return {k: (key if v == "{partition_key}" else v) for k, v in params.items()}


def _render(text: str, params: dict[str, Any]) -> str:
    return string.Template(text).safe_substitute({k: v for k, v in params.items()})


def _run_metadata(context: dg.AssetExecutionContext, command: str, started: float, proc: Any = None, **extra: Any) -> dict[str, Any]:
    """What every materialization records: the rendered command or SQL, how long it took, its exit code and the tail of its output."""
    md: dict[str, Any] = {"command": dg.MetadataValue.md(f"```\\n{command[:4000]}\\n```"), "duration_seconds": round(time.monotonic() - started, 3)}
    if context.has_partition_key:
        md["partition_key"] = context.partition_key
    if proc is not None:
        md["exit_code"] = proc.returncode
        if proc.stdout:
            md["stdout_tail"] = dg.MetadataValue.text(proc.stdout[-2000:])
    return {**md, **extra}


def rmj_tolerated_failure_check(asset: str) -> dg.AssetChecksDefinition:
    """A WARN asset check for a step RunMyJobs marks completed on error: the run carries on, and the check fails when the asset's latest
    materialization recorded a failure (`failed` from run_shell/run_python). Generated Python only: the registry shell and task chain components
    declare the same check themselves (failure_check: warn, 0.10.230)."""
    key = dg.AssetKey.from_user_string(asset)

    @dg.asset_check(asset=key, name="tolerated_failure",   # the name the registry's failure_check: warn uses
                    description="RunMyJobs marked this step completed on error, so a failure does not stop the run: this check shows it (WARN)")
    def _check(context: dg.AssetCheckExecutionContext) -> dg.AssetCheckResult:
        ev = context.instance.get_latest_materialization_event(key)
        md = (ev.asset_materialization.metadata if ev and ev.asset_materialization else None) or {}
        val = lambda k: getattr(md.get(k), "value", md.get(k))
        failed, steps = bool(val("failed")), list(val("failed_steps") or [])
        return dg.AssetCheckResult(passed=not failed and not steps, severity=dg.AssetCheckSeverity.WARN,
                                   metadata={"failed": failed, "failed_steps": dg.MetadataValue.json(steps),
                                             "failure_reason": str(val("failure_reason") or "")})
    return _check


def run_shell(context: dg.AssetExecutionContext, command: str, params: dict[str, Any],
              timeout: int | None = None, run_as: str = "", ok_codes: tuple[int, ...] = (), ignore_failure: bool = False) -> dg.MaterializeResult:
    """Run an OS process definition. Parameters become $name substitutions and RMJ_PARAM_* env vars."""
    params = _with_partition(context, params)
    env = {**os.environ, **{f"RMJ_PARAM_{k.upper()}": str(v) for k, v in params.items()}}
    rendered = _render(command, params)
    if run_as:
        context.log.info(f"(RunMyJobs ran this as OS user {run_as!r}; Dagster runs it as the code-location user)")
    context.log.info(f"$ {rendered}")
    started = time.monotonic()
    if _dry():
        context.log.info("DRY RUN: command not executed")
        return dg.MaterializeResult(metadata=_run_metadata(context, rendered, started, dry_run=True))
    proc = subprocess.run(rendered, shell=True, capture_output=True, text=True, encoding="utf-8", env=env, timeout=timeout)
    if proc.stdout:
        context.log.info(proc.stdout)
    if proc.returncode != 0 and proc.returncode not in ok_codes and ignore_failure:
        context.log.warning(f"command exited {proc.returncode}; ignored (RunMyJobs marks this step completed on error)\\n{proc.stderr[-2000:]}")
        return dg.MaterializeResult(metadata=_run_metadata(context, rendered, started, proc, failed=True, failure_reason=f"command exited {proc.returncode}",
                                                           stderr_tail=dg.MetadataValue.text(proc.stderr[-2000:])))
    if proc.returncode != 0 and proc.returncode not in ok_codes:
        raise dg.Failure(
            description=f"command exited {proc.returncode}",
            metadata={"stderr": proc.stderr[-4000:], "command": rendered},
        )
    return dg.MaterializeResult(metadata=_run_metadata(context, rendered, started, proc))


def run_python(context: dg.AssetExecutionContext, source: str, params: dict[str, Any],
               timeout: int | None = None, ignore_failure: bool = False) -> "dg.MaterializeResult | None":
    """Run a Python process definition's source as a script, in a Dagster Pipes session. Parameters become RMJ_PARAM_* env vars.
    The script runs as it did in RunMyJobs; it MAY also report back to Dagster: `from dagster_pipes import open_dagster_pipes`, then
    `with open_dagster_pipes() as pipes: pipes.log.info(...); pipes.report_asset_materialization(metadata={"rows": n})` (the metadata lands on this asset).
    Returns what the script reported (the generated asset returns it), or None."""
    params = _with_partition(context, params)
    env = {**os.environ, **{f"RMJ_PARAM_{k.upper()}": str(v) for k, v in params.items()}}
    source = _render(source, params)
    compile(source, "<process>", "exec")                            # a syntax error fails here, in a dry run too
    started = time.monotonic()
    if _dry():
        context.log.info("DRY RUN: script compiled, not executed")
        return dg.MaterializeResult(metadata=_run_metadata(context, "<python script>", started, dry_run=True))
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as f:
        f.write(source)
        path = f.name
    try:
        with dg.open_pipes_session(context=context, context_injector=dg.PipesEnvContextInjector(),
                                   message_reader=dg.PipesTempFileMessageReader()) as session:
            proc = subprocess.run([sys.executable, path], capture_output=True, text=True, encoding="utf-8",
                                  env={**env, **session.get_bootstrap_env_vars()}, timeout=timeout)
    finally:
        os.unlink(path)
    if proc.stdout:
        context.log.info(proc.stdout)
    reported = [r for r in session.get_results() if isinstance(r, dg.MaterializeResult)]   # what the script reported through Pipes, if it opened it
    extra: dict[str, Any] = {}
    if proc.returncode != 0 and ignore_failure:
        context.log.warning(f"script exited {proc.returncode}; ignored (RunMyJobs marks this step completed on error)\\n{proc.stderr[-2000:]}")
        extra = {"failed": True, "failure_reason": f"script exited {proc.returncode}", "stderr_tail": dg.MetadataValue.text(proc.stderr[-2000:])}
    elif proc.returncode != 0:
        raise dg.Failure(description=f"script exited {proc.returncode}", metadata={"stderr": proc.stderr[-4000:]})
    md = _run_metadata(context, "<python script>", started, proc, **extra)
    if reported:                                       # the script's own metadata wins over the run's
        r = reported[-1]
        return dg.MaterializeResult(asset_key=r.asset_key, metadata={**md, **(r.metadata or {})}, data_version=r.data_version, tags=r.tags)
    return dg.MaterializeResult(metadata=md)


class RmjSqlConnection(dg.ConfigurableResource):
    """A database a SQL step runs against: a SQLAlchemy URL, given as dg.EnvVar("RMJ_CONN_<NAME>") in defs/rmj_connections.py (read at run time,
    never written to the run's config)."""
    url: str = ""


def run_sql(context: dg.AssetExecutionContext, sql: str, params: dict[str, Any], connection: "RmjSqlConnection | str") -> dg.MaterializeResult:
    """Run a SQL process definition against `connection`: an RmjSqlConnection resource, or the name of an env var holding a SQLAlchemy URL."""
    params = _with_partition(context, params)
    started = time.monotonic()
    if _dry():
        context.log.info(_render(sql, params))
        context.log.info("DRY RUN: SQL not executed")
        return dg.MaterializeResult(metadata=_run_metadata(context, _render(sql, params), started, dry_run=True))
    url = os.environ.get(connection) if isinstance(connection, str) else connection.url
    if not url:
        raise dg.Failure(description=f"set the SQLAlchemy URL for this SQL step ({connection if isinstance(connection, str) else 'the env var named in defs/rmj_connections.py'})")
    from sqlalchemy import create_engine, text  # imported lazily: only SQL steps need it

    rendered = _render(sql, params)
    context.log.info(rendered)
    with create_engine(url).begin() as conn:
        res = conn.execute(text(rendered))
    rows = res.rowcount if res.rowcount is not None and res.rowcount >= 0 else None
    return dg.MaterializeResult(metadata=_run_metadata(context, rendered, started, **({"rows_affected": rows} if rows is not None else {})))

def rmj_config(params: dict[str, Any], config: Any) -> dict[str, Any]:
    """Defaults from the export, overridden by any non-empty run config value."""
    given = config.model_dump() if hasattr(config, "model_dump") else config.dict()
    return {**params, **{k: v for k, v in given.items() if v != ""}}


def run_mail(context: dg.AssetExecutionContext, params: dict[str, Any]) -> None:
    """Send an email (RunMyJobs System_Mail_Send). Parameters To, Subject, Text (HTML when it starts with <html>), optional Cc and Bcc.
    Env: SMTP_HOST (required), SMTP_PORT (587), SMTP_USER and SMTP_PASSWORD (optional login), SMTP_FROM, SMTP_STARTTLS (1). Attachments are not sent."""
    import smtplib
    from email.message import EmailMessage
    p = {k.lower(): ("" if v is None else str(v)) for k, v in params.items()}
    to = [a.strip() for a in p.get("to", "").replace(";", ",").split(",") if a.strip()]
    if _dry():
        context.log.info(f"DRY RUN: email not sent. To={to} Subject={p.get('subject', '')!r}")
        return
    if not to:
        raise dg.Failure(description="System_Mail_Send has no recipient: set the To parameter (the export has none when the chain supplies it at run time)")
    host = os.environ.get("SMTP_HOST")
    if not host:
        raise dg.Failure(description="set SMTP_HOST (and SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM) to send this email")
    msg = EmailMessage()
    msg["From"] = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER") or "dagster@localhost"
    msg["To"] = ", ".join(to)
    for h in ("cc", "bcc"):
        if p.get(h):
            msg[h.capitalize()] = p[h]
    msg["Subject"] = p.get("subject", "")
    body = p.get("text", "")
    if body.lstrip().lower().startswith("<html"):
        msg.set_content("This message is HTML.")
        msg.add_alternative(body, subtype="html")
    else:
        msg.set_content(body)
    with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "587")), timeout=60) as s:
        if os.environ.get("SMTP_STARTTLS", "1") == "1":
            s.starttls()
        if os.environ.get("SMTP_USER"):
            s.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASSWORD", ""))
        s.send_message(msg)
    context.log.info(f"email sent to {to}")


def run_dbt_cloud(context: dg.AssetExecutionContext, job_id: int, params: dict[str, Any],
                  timeout: int | None = None, cause: str = "Triggered by Dagster (migrated from RunMyJobs)") -> None:
    """Trigger a dbt Cloud job by id and wait for it. Env: DBT_CLOUD_TOKEN (or DBT_CLOUD_API_TOKEN), DBT_CLOUD_ACCOUNT_ID, optional DBT_CLOUD_HOST."""
    import json
    import time
    import urllib.request
    host = os.environ.get("DBT_CLOUD_HOST", "cloud.getdbt.com")
    acct = os.environ.get("DBT_CLOUD_ACCOUNT_ID", "")
    context.log.info(f"dbt Cloud job {job_id} on {host}")
    if _dry():
        context.log.info("DRY RUN: dbt Cloud job not triggered")
        return
    token = os.environ.get("DBT_CLOUD_TOKEN") or os.environ.get("DBT_CLOUD_API_TOKEN")
    if not acct or not token:
        raise dg.Failure(description="set DBT_CLOUD_ACCOUNT_ID and DBT_CLOUD_TOKEN")
    headers = {"Authorization": "Token " + token, "Content-Type": "application/json"}
    base = f"https://{host}/api/v2/accounts/{acct}"

    def call(url: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())["data"]

    run = call(f"{base}/jobs/{job_id}/run/", {"cause": cause})
    deadline = time.time() + timeout if timeout else None
    while True:
        run = call(f"{base}/runs/{run['id']}/")
        if run["status"] in (10, 20, 30):          # 10 success, 20 error, 30 cancelled
            break
        if deadline and time.time() > deadline:
            raise dg.Failure(description=f"dbt Cloud run {run['id']} still running after {timeout}s")
        time.sleep(10)
    if run["status"] != 10:
        raise dg.Failure(description=f"dbt Cloud run {run['id']} ended with status {run['status']}",
                         metadata={"run_url": run.get("href", ""), "job_id": job_id})
    context.add_output_metadata({"dbt_cloud_run_id": run["id"], "run_url": run.get("href", "")})

'''
