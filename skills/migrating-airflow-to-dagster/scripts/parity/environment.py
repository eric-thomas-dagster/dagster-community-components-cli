"""The environment both sides of a parity run share: Variables, Connections and data folders, defined once in the config's `environment` and applied the way each side reads them.

    "environment": {"dirs": ["landing", "reports"],
                    "variables": {"landing_dir": "{data}/landing", "export_regions": ["eu", "us"]},
                    "connections": {"landing_fs": {"conn_type": "fs", "extra": {"path": "{data}/landing"}},
                                    "warehouse": {"conn_type": "generic", "host": "{data}/warehouse.duckdb"}}}

`{data}` is a folder of its own per side (state_dir/data_af, state_dir/data_dg), so the two runs never share a file or a database.
  Airflow side:  rows in the (throwaway) METADATA DATABASE, as `airflow variables set` / `airflow connections add` write them, because DAG code that reads the metadata DB (a
                 `@provide_session` operator, `session.query(Variable)`) never sees environment variables. No AIRFLOW_VAR_* / AIRFLOW_CONN_* is set on this side.
  Dagster side:  AIRFLOW_VAR_<KEY> / AIRFLOW_CONN_<ID> (JSON), which is what the converted code reads.
"""
from __future__ import annotations

import json
import os
from typing import Any

ENV_KEY = "PARITY_ENVIRONMENT"


def resolve(env: dict[str, Any], data: str) -> dict[str, Any]:
    """the environment with `{data}` replaced by this side's data folder, in every string value."""
    def sub(v: Any) -> Any:
        if isinstance(v, str):
            return v.replace("{data}", data)
        if isinstance(v, dict):
            return {k: sub(x) for k, x in v.items()}
        if isinstance(v, list):
            return [sub(x) for x in v]
        return v
    out = sub({"variables": env.get("variables") or {}, "connections": env.get("connections") or {}, "dirs": env.get("dirs") or []})
    out["data"] = data
    return out


def check_connections(env: dict[str, Any], eg: Any = None) -> None:
    """Refuse (exec_guard.GuardError; `eg` is the exec_guard module) a connection of the environment whose host is not loopback, an inert `.test` stand-in or named by --allow-network. Both sides call this before they apply the connections,
    so the Airflow side (which writes them to its metadata database, where the environment-variable check never looks) is held to the same rule as the Dagster side."""
    if eg is None:                                           # the caller's own exec_guard module, so the GuardError it catches is the one raised here
        import importlib.util
        spec = importlib.util.spec_from_file_location("_parity_exec_guard_env", os.path.join(os.path.dirname(os.path.abspath(__file__)), "exec_guard.py"))
        eg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(eg)
    allow = {a for a in os.environ.get(eg.ALLOW_ENV, "").split(",") if a}
    for cid, conn in (env.get("connections") or {}).items():
        eg.check_conn_uri("AIRFLOW_CONN_" + str(cid).upper(), conn, allow)


def _var_text(v: Any) -> str:
    return v if isinstance(v, str) else json.dumps(v)


def prepare_dirs(env: dict[str, Any]) -> None:
    os.makedirs(env["data"], exist_ok=True)
    for d in env["dirs"]:
        os.makedirs(os.path.join(env["data"], d), exist_ok=True)


def apply_dagster(env: dict[str, Any]) -> None:
    """environment variables, in this process (the Dagster side)."""
    prepare_dirs(env)
    for k, v in env["variables"].items():
        os.environ["AIRFLOW_VAR_" + k.upper()] = _var_text(v)
    for cid, spec in env["connections"].items():
        os.environ["AIRFLOW_CONN_" + "".join(c if c.isalnum() or c == "_" else "_" for c in cid).upper()] = json.dumps(spec)


def apply_airflow(env: dict[str, Any]) -> None:
    """rows in the metadata database (the Airflow side); call after `initdb()`."""
    prepare_dirs(env)
    from airflow.models import Connection, Variable
    from airflow.utils.session import create_session
    for k, v in env["variables"].items():
        Variable.set(k, _var_text(v))
    with create_session() as session:
        for cid, spec in env["connections"].items():
            spec = dict(spec)
            extra = spec.pop("extra", None)
            session.query(Connection).filter(Connection.conn_id == cid).delete()
            session.add(Connection(conn_id=cid, extra=None if extra is None else (extra if isinstance(extra, str) else json.dumps(extra)), **spec))
