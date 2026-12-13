"""Secrets and cutover helpers: a names-only `.env.example`, a connection -> resource table, and one cutover checklist per chain.

Nothing here changes RunMyJobs or Dagster: it reads the model, the manifest and the generated project, and writes text. Values are never read or written.
"""
from __future__ import annotations

import re
from pathlib import Path

from .convert import slug
from .cron import calendar_condition, element_to_cron
from .model import Model

_ENV_PATTERNS = [
    re.compile(r"\b(RMJ_CONN_[A-Z0-9_]+)\b"),
    re.compile(r"\b(RMJ_SQLPLUS_[A-Z0-9_]+)\b"),
    re.compile(r"\benv\.([A-Z][A-Z0-9_]+)"),
    re.compile(r"(?:password_env_var|passwd_env_var|connection(?:_string)?_env(?:_var)?|token_env\w*|api_key_env\w*|to_env_var|cc_env_var|bcc_env_var|subject_env_var)[\"']?\s*[:=]\s*[\"']?([A-Z][A-Z0-9_]+)"),
    re.compile(r"os\.environ(?:\.get)?[\[(]\s*[\"']([A-Z][A-Z0-9_]+)[\"']"),
    re.compile(r"os\.getenv\(\s*[\"']([A-Z][A-Z0-9_]+)[\"']"),
]
# (name prefix or exact) -> (what it is for, the Dagster resource that carries it)
_RESOURCES = [
    ("RMJ_CONN_", "database URL (SQLAlchemy) for the SQL steps of one RunMyJobs connection", "the SQL component's `connection_string_env_var` (no resource; 0.10.216 renamed it from `connection_env_var`, and the old names `connection_env_var` and `connection_env` still work as aliases), or `sql_url_resource` when several assets share it"),
    ("RMJ_SQLPLUS_", "SQL*Plus connect string (user/password@service) for the SQLPLUS definitions of one connection; sent to sqlplus on stdin", "none: the shell component's environment (a secret in your deployment's environment configuration)"),
    ("RMJ_MAIL_", "recipient, cc, bcc or subject of a System_Mail_Send whose caller supplied it in RunMyJobs (run config `ops.<asset>.config.*` overrides it)", "`email_send_asset` field `to_env_var` / `cc_env_var` / `bcc_env_var` / `subject_env_var`"),
    ("SMTP_", "SMTP server settings for System_Mail_Send", "`smtp_resource` (SMTPResourceComponent)"),
    ("SAP_", "SAP RFC login for SAP_AbapRun / SAP_BW_ProcessChain", "`sap_rfc_resource` (SapRFCResourceComponent)"),
    ("DBT_CLOUD_", "dbt Cloud account, environment and token for dbt Cloud steps", "`dbt_cloud_resource`, or the dbt Cloud workspace component"),
    ("RMJ_DRY_RUN", "set to 1 to render commands and SQL without executing them (gate 4); leave unset in production", "the `dry_run` field of each registry component (read from this variable when the definitions load)"),
]
_HELPER_ENV = {"run_mail(context": ["SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM", "SMTP_STARTTLS"],
               "run_dbt_cloud(context": ["DBT_CLOUD_ACCOUNT_ID", "DBT_CLOUD_TOKEN", "DBT_CLOUD_HOST"]}
_SOURCE_SIDE = {"RMJ_API_KEY": "Inbound REST Extension key, used by `fetch-ext` only", "RMJ_PASSWORD": "on-premises REST password, used by `fetch` only"}


def env_names(project: str | Path, model: Model | None = None) -> list[str]:
    """Environment variable names a generated project reads (scanned from its text files), plus RMJ_CONN_<NAME> for every connection the model names."""
    found: set[str] = set()
    for p in Path(project).rglob("*"):
        if p.is_file() and p.suffix in (".yaml", ".yml", ".py") and ".venv" not in p.parts and "__pycache__" not in p.parts:
            if p.name == "runtime.py":
                continue                                    # a fixed helper library: it names every variable it could read, used or not
            text = p.read_text(errors="ignore", encoding="utf-8-sig")
            for rx in _ENV_PATTERNS:
                found.update(rx.findall(text))
            for call, vars_ in _HELPER_ENV.items():          # a generated step that calls a helper reads that helper's variables
                if call in text:
                    found.update(vars_)
    if model:
        for proc in model.processes.values():
            if proc.type.lower() in ("sql", "jdbc"):
                found.add("RMJ_CONN_" + slug(proc.connection or proc.queue or "default").upper())
    return sorted(found)


def describe(name: str) -> tuple[str, str]:
    if name in _SOURCE_SIDE:
        return _SOURCE_SIDE[name], "none (used while extracting, not at run time)"
    for prefix, what, res in _RESOURCES:
        if name == prefix or name.startswith(prefix):
            return what, res
    return "read by the generated project; check where it is used", "check the component that reads it"


def render_env_example(names: list[str]) -> str:
    lines = ["# Names only. Never put values in this file: set them in your deployment's environment configuration or secret store.", ""]
    for n in names:
        lines += [f"# {describe(n)[0]}", f"{n}="]
    return "\n".join(lines) + "\n"


def render_resource_table(names: list[str]) -> str:
    rows = ["| Variable | What it is | Dagster resource or component field |", "|---|---|---|"]
    rows += [f"| `{n}` | {describe(n)[0]} | {describe(n)[1]} |" for n in names]
    return "\n".join(rows) + "\n"


def _chain_units(manifest: dict, chain: str) -> list[dict]:
    return [u for u in manifest["units"] if u["source"] == chain or u["source"].startswith(chain + "/")]


def render_cutover(model: Model, manifest: dict, names: list[str], rmj_cmd: str = "your RunMyJobs administration (UI or API)") -> dict[str, str]:
    """One checklist per top-level chain (file name -> text) plus `cutover-index.md`. It prints actions for a person to take in a change window, one chain at a time."""
    out: dict[str, str] = {}
    pending_q = manifest.get("questions") or {}
    index = ["# Cutover index", "", "One checklist per chain. Cut over one chain at a time, only with the owner's explicit approval; nothing here pauses, enables or changes anything.", "",
             "| Chain | Blockers | Schedules | File events |", "|---|---|---|---|"]
    for chain in (c for c in model.chains.values() if not c.inline):
        units = _chain_units(manifest, chain.name)
        blockers = [f"{u['id']} ({u['kind']} {u['source']}): " + (u["reason"] or ("stub: fails with RMJ-CAVEAT until ported" if u.get("caveat") == "stub" else f"status {u['status']}: run validate --advance or resolve it")) for u in units
                    if u["status"] != "complete" or u.get("caveat") == "stub"]
        scheds = [s for s in model.schedules if s.target == chain.name]
        events = [f for f in model.file_events if f.target == chain.name]
        degraded = [f"{u['id']}: " + "; ".join(u["notes"][:2]) for u in units if u.get("caveat") == "degraded"]
        pools = sorted({n.split("'")[1] for u in units for n in u["notes"] if n.startswith("configure Dagster pool")})
        L = [f"# Cutover: {chain.name}", "", f"Application: {chain.application or '(none)'}. Units: {len(units)}.", ""]
        L += ["## Blockers (resolve first)", ""] + ([f"- {b}" for b in blockers] or ["- none: every unit of this chain is complete"]) + [""]
        L += ["## Before the window", "",
              "- [ ] Owner approval for this chain, with the change window and who is on call.",
              "- [ ] `status summary` passes and `validate` is green for the project.",
              "- [ ] Secrets set (names in `.env.example`; values live in your deployment's environment configuration or secret store):"]
        L += [f"  - [ ] `{n}`" for n in names] or ["  - [ ] none detected"]
        if pools:
            L += ["- [ ] Pool limits applied and run monitoring enabled (a pool has no limit until one is set): " + ", ".join(f"`{p}`" for p in pools)]
        L += ["- [ ] A side-by-side window with matching results (row counts, files, durations). A pass shows only what was compared; say what was not observed.", ""]
        L += ["## Schedule check", ""]
        for s in scheds:
            crons = [(element_to_cron(el)[0] or "(no cron: see report)") + (f" + calendar_condition {calendar_condition(el)}" if calendar_condition(el) else "")
                     for el in s.elements]
            L += [f"- [ ] `{s.name}` ({s.time_zone}{', ends ' + s.end if s.end else ''}) -> cron {', '.join(f'`{c}`' for c in crons)}"]
        L += [f"- [ ] `{e.name}`: sensor on `{e.directory}` `{e.pattern}` (starts stopped; turn it on only when the parallel run starts)" for e in events]
        if not scheds and not events:
            L += ["- no schedule or event in the model for this chain: confirm how it is started today"]
        L += ["", "## Behavior that changed (not enforced or approximated)", ""] + ([f"- {d}" for d in degraded] or ["- none recorded"]) + [""]
        L += ["## Cutover (one chain, with the owner's approval)", "",
              f"1. [ ] Hold or pause the RunMyJobs submit frame through {rmj_cmd}. Do this only with explicit approval.",
              "2. [ ] Turn on the Dagster schedule or sensor for this chain.",
              "3. [ ] Watch the first runs against the source's expected outputs.", "",
              "## Rollback", "", "- [ ] Turn the Dagster schedule or sensor off, then release the RunMyJobs submit frame.", "",
              "## Open questions for the customer", ""] + [f"- {q}" for q in pending_q.get(chain.name, [])] + ["", "## After", "",
              "- [ ] On-call handoff, then decommission the RunMyJobs definition only after an agreed period of clean runs.", ""]
        out[f"cutover-{slug(chain.name)}.md"] = "\n".join(L)
        index.append(f"| {chain.name} | {len(blockers)} | {len(scheds)} | {len(events)} |")
    out["cutover-index.md"] = "\n".join(index) + "\n"
    return out
