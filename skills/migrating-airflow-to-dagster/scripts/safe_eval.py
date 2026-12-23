#!/usr/bin/env python3
"""Safe evaluation: run a CONVERTED project (the output of convert_ir.py) against local stand-ins only, and say plainly what each task ran against.

    python3 safe_eval.py --ir ir.json --report conversion_report.json --src <converted src dir> --dag-id <id> --execute [--pkg pkg] [--seed-dir DIR]

Nothing here touches real data: the run happens in the parity sandbox (scratch working directory; seeded SQLite file; fake HTTP that answers 200 and records the request; recorded SMTP; moto S3;
connection stubs with no service behind them) inside the execution guard (parity/exec_guard.py: non-loopback network blocked, credentials and AIRFLOW_CONN_/AIRFLOW_VAR_ variables removed from the environment).

The report is the point. For every task of the DAG it says
  ran-on-stand-in    the task needs a connection and ran against the stand-in named (SQLite, fake HTTP, recorded SMTP, moto S3)
  ran-local          the task needs no connection; its own Python/bash ran in the scratch directory
  no-stand-in        the task needs a system the sandbox cannot fake (a warehouse, a database server, Spark, Kafka, ...): it was SKIPPED or failed for lack of one and is NOT verified
  failed             the task had a stand-in (or needed none) and failed: a real signal
  not-run            a step upstream failed, or the task was folded into another asset
A green result is a FAKE RUN. A fake HTTP endpoint answers 200 to everything; a SQLite file is not your warehouse; a task `ran-local` may still write files. It is not equivalent to a production run.
"""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "parity"))
import exec_guard as EG  # noqa: E402
from harness_cfg import conn_uri  # noqa: E402

FAKE_RUN_BANNER = ("FAKE RUN: every task ran against local stand-ins (or locally), inside a scratch sandbox with the network blocked. A pass shows the converted code runs and wires up; it does NOT show "
                   "that it matches production (a fake HTTP endpoint answers 200 to anything, SQLite is not your warehouse, nothing real was read or written).")
NO_STAND_IN_OPS = re.compile(r"Snowflake|BigQuery|Redshift|Teradata|Databricks|Dataproc|Spark|Kafka|Athena|Glue|EMR|Hive|Presto|Trino|Mssql|Oracle|Vertica|Kubernetes|Docker|Ssh|SFTP|Ecs|Lambda|Batch|Dataflow|Sagemaker", re.I)
CONN_ARG = re.compile(r"conn(ection)?_id$|^(conn_id|postgres_conn_id|mysql_conn_id|aws_conn_id|gcp_conn_id|snowflake_conn_id|http_conn_id|ssh_conn_id)$")
NET_IN_COMMAND = re.compile(r"\b(curl|wget|ssh|scp|rsync|psql|mysql|aws|gsutil|gcloud|az|bq|snowsql|sqlcmd|nc|telnet|kubectl|docker)\b")


def stand_in_for(conn_id: str, op_type: str) -> tuple[str, str | None]:
    """(kind, description). kind: 'stand_in' when the sandbox can answer it, 'none' otherwise. Same rule the parity sandbox uses to build its connection URIs (harness_cfg.conn_uri)."""
    uri = conn_uri(conn_id, Path("<sandbox>"))
    if NO_STAND_IN_OPS.search(op_type):
        return "none", f"{op_type} needs a real service; the sandbox has no stand-in for it"
    if uri.startswith("sqlite"):
        return "stand_in", "SQLite file in the sandbox"
    if uri.startswith("http"):
        return "stand_in", "fake HTTP (200 {\"ok\": true}, recorded)"
    if uri.startswith("smtp"):
        return "stand_in", "recorded SMTP (nothing sent)"
    if uri.startswith("aws"):
        return "stand_in", "moto S3 stand-in"
    return "none", f"connection {conn_id!r}: a recorded stub with no service behind it"


def plan_task(t: dict[str, Any]) -> dict[str, Any]:
    """What the task touches, from the IR (static): connections it names, and whether the sandbox can answer them."""
    conns = sorted({str(v) for k, v in (t.get("args") or {}).items() if CONN_ARG.search(k) and isinstance(v, str)})
    src = " ".join(str(x) for x in [(t.get("callable") or {}).get("source"), (t.get("template_fields") or {}).get("bash_command")] if x)
    conns += sorted(set(re.findall(r"""conn(?:ection)?_id\s*=\s*['"]([\w\-.]+)['"]""", src)) - set(conns))
    out: dict[str, Any] = {"task": t["task_id"], "operator": t["type"], "connections": conns, "stand_ins": {}, "no_stand_in": []}
    for c in conns:
        kind, why = stand_in_for(c, t["type"])
        (out["stand_ins"].__setitem__(c, why) if kind == "stand_in" else out["no_stand_in"].append(why))
    if not conns and NO_STAND_IN_OPS.search(t["type"]):
        out["no_stand_in"].append(f"{t['type']} needs a real service; the sandbox has no stand-in for it")
    if NET_IN_COMMAND.search(src):
        out["note"] = "its command or code names a network tool: the guard blocks the network, so it fails here rather than reaching anything"
    return out


def classify(plan: dict[str, Any], state: str | None) -> str:
    if plan["no_stand_in"]:
        return "no-stand-in"
    if state in ("failed",):
        return "failed"
    if state in (None, "not_run", "skipped", "upstream_failed"):
        return "not-run"
    return "ran-on-stand-in" if plan["stand_ins"] else "ran-local"


def run(src: Path, pkg: str, dag_id: str, conns: dict[str, str], seed: dict[str, str], timeout: int, env: dict[str, str] | None = None) -> tuple[Path, dict[str, Any]]:
    root = Path(tempfile.mkdtemp(prefix="safe_eval_"))
    conns = {k: v.replace("{root}", str(root)) for k, v in conns.items()}
    sb = {"root": str(root), "connections": conns, "variables": {}, "seed": seed, "env": env or {}}
    cfg = {"kind": "converter", "dag_id": dag_id, "repo_root": None, "out": str(root / "result.json"), "timeout_s": timeout, "sandbox": sb, "converter": {"src": str(src.resolve()), "pkg": pkg}}
    (root / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    subprocess.run([sys.executable, "-W", "ignore", str(HERE / "parity" / "run_dagster.py"), str(root / "config.json")], capture_output=True, text=True, env=EG.child_env(), timeout=timeout + 60, encoding="utf-8", errors="replace")
    if not (root / "result.json").exists():
        return root, {"error": "the run left no result", "state": None, "assets": {}}
    return root, json.loads((root / "result.json").read_text(encoding="utf-8"))


PLACEHOLDER = (("_URL", None), ("_HOST", "eval-host.test"), ("_PORT", "1"), ("_USER", "eval"), ("_LOGIN", "eval"), ("_PASSWORD", "eval-placeholder"), ("_TOKEN", "eval-placeholder"),
               ("_PROJECT", "eval-project"), ("_REGION", "us-east-1"), ("_FROM", "eval@eval-smtp.test"), ("_MASTER", "local"), ("_ACCOUNT", "eval"), ("_DATABASE", "eval"), ("_SCHEMA", "eval"), ("_WAREHOUSE", "eval"))


def yaml_env_names(defs_dir: Path) -> list[tuple[str, str]]:
    """(variable, component type) for every variable the project's YAML components read: `{{ env.X }}` templates and `*_env_var: "X"` fields."""
    out: list[tuple[str, str]] = []
    for f in sorted(Path(defs_dir).rglob("defs.yaml")):
        for doc in f.read_text(encoding="utf-8", errors="replace").split("\n---"):
            typ = (re.search(r"^type:\s*(\S+)", doc, re.M) or [None, ""])[1]
            names = re.findall(r"\{\{\s*env\.([A-Za-z_][A-Za-z0-9_]*)\s*\}\}", doc) + re.findall(r"^\s*\w+_env_var:\s*[\"']?([A-Za-z_][A-Za-z0-9_]*)", doc, re.M)
            out += [(n, typ) for n in names]
    return out


def placeholder_env(connections: dict[str, Any], defs_dir: Path | None = None) -> dict[str, str]:
    """Placeholder values for the environment variables a converted project's connections read (the conversion report's `connections`, and every variable its YAML
    components name), so its resources can be built in the sandbox: a SQL URL points at an unreachable host, a base URL at the fake HTTP endpoint. Credentials get an
    obvious placeholder, never a real value; names the report marks optional are left unset."""
    env: dict[str, str] = {}
    pairs = [(e.split(" ", 1)[0], c.get("kind", "")) for c in connections.values() for e in (c.get("environment") or []) if "optional" not in e]
    pairs += [(n, "sqlite" if "sqlite" in t.lower() else t) for n, t in (yaml_env_names(defs_dir) if defs_dir else [])]
    for name, kind in pairs:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", name) or name == "GOOGLE_APPLICATION_CREDENTIALS":
            continue
        if name.endswith("BASE_URL"):
            env[name] = "http://eval-http.test"
        elif name.endswith("_URL"):
            env[name] = "sqlite:///{root}/data/app.db" if "sqlite" in kind else "postgresql://eval:eval@eval-host.test:1/eval"
        elif name.startswith("AWS_"):
            env[name] = "us-east-1" if "REGION" in name else "testing"
        else:
            env[name] = next((v for suf, v in PLACEHOLDER if v and name.endswith(suf)), "eval-placeholder")
    return env


def evaluate(ir_dag: dict[str, Any], conv_report: dict[str, Any], res: dict[str, Any]) -> dict[str, Any]:
    keys = conv_report.get("task_keys") or {}
    rows = []
    for t in ir_dag["tasks"]:
        plan = plan_task(t)
        k = keys.get(t["task_id"])
        a = (res.get("assets") or {}).get(k) if k else None
        state = a["state"] if a else ("not_run" if k is None else None)
        rows.append({**plan, "asset": k, "state": state, "verdict": classify(plan, state), **({"errors": a["errors"][:1]} if a and a.get("errors") else {})})
    from collections import Counter
    c = Counter(r["verdict"] for r in rows)
    return {"banner": FAKE_RUN_BANNER, "fake_run": True, "dag_id": ir_dag["dag_id"], "run_state": res.get("state"), "error": res.get("error"), "counts": dict(c), "tasks": rows,
            "stand_ins": (res.get("stand_ins") or {}).get("connections", {}), "network_blocked": (res.get("stand_ins") or {}).get("network_blocked", []),
            "verified_against_production": False}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ir", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True, help="conversion_report.json from convert_ir.py")
    ap.add_argument("--src", type=Path, required=True, help="the converted project's src directory (holds the package)")
    ap.add_argument("--pkg", default="pkg")
    ap.add_argument("--dag-id", required=True)
    ap.add_argument("--seed-dir", type=Path, help="files copied into the sandbox working directory (the project's include/ or data/)")
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--out", type=Path, help="write the evaluation as JSON")
    EG.add_args(ap)
    a = ap.parse_args(argv)
    rc = EG.activate(a, "safe_eval.py", "runs the converted project's code (in the stand-in sandbox)")
    if rc is not None:
        return rc
    ir = json.loads(a.ir.read_text(encoding="utf-8"))
    dag = next((d for d in ir["dags"] if d["dag_id"] == a.dag_id), None)
    rep = json.loads(a.report.read_text(encoding="utf-8"))["dags"].get(a.dag_id)
    if dag is None or rep is None or rep.get("status") != "converted":
        print(f"{a.dag_id}: not in the IR or not converted; nothing to run")
        return 2
    conns = {}
    for p in (plan_task(t) for t in dag["tasks"]):
        for c in p["connections"]:
            conns[c] = conn_uri(c, Path("{root}"))
    seed = {str(f.relative_to(a.seed_dir)): str(f) for f in sorted(a.seed_dir.rglob("*")) if f.is_file()} if a.seed_dir else {}
    root, res = run(a.src, a.pkg, a.dag_id, conns, seed, a.timeout)
    ev = evaluate(dag, rep, res)
    print(FAKE_RUN_BANNER)
    print(f"run state: {ev['run_state']}; {ev['counts']}")
    for r in ev["tasks"]:
        against = ", ".join(f"{c}: {w}" for c, w in r["stand_ins"].items()) or ("; ".join(r["no_stand_in"]) if r["no_stand_in"] else "no connection (local code)")
        print(f"  {r['verdict']:16s} {r['task']} [{r['operator']}] -> {against}" + (f"  ERROR: {r['errors'][0][:100]}" if r.get("errors") else ""))
    if ev["network_blocked"]:
        print("network attempts blocked by the guard:", ev["network_blocked"])
    print(f"(sandbox kept at {root})")
    if a.out:
        a.out.write_text(json.dumps(ev, indent=1) + "\n", encoding="utf-8")
    return 0 if ev["run_state"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
