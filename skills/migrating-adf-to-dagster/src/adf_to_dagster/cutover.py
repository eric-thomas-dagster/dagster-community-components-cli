"""Connections and cutover artifacts, derived from the manifest: a linked-service to Dagster-resource table, a names-only `.env.example`,
a per-pipeline cutover checklist and a deferred list. Nothing here touches ADF or a Dagster deployment, and no value is ever written.

`build` runs in `convert` (it needs the factory) and stores a small `cutover` record in the manifest; the `render_*` functions work from the manifest
alone, so regenerating after `status advance|defer` shows the current dispositions.
"""
from __future__ import annotations

import re

from .families import SQL_LS
from .model import Factory

# linked service type -> (what to use in Dagster, how the generated code is given its credentials). Registry names were checked against
# dagster-community-components 0.10.210 (tests/test_cutover.py re-checks them when the package is installed).
_FS = ("adls_resource (registry) or fsspec with adlfs", "abfs")
RESOURCE_FOR: dict[str, tuple[str, str]] = {
    **{t: ("sql_url_resource (registry; the call is plain SQL in the asset). Dialect-specific: mssql_resource, postgres_resource, mysql_resource, oracle_resource, snowflake_resource", "sql") for t in SQL_LS},
    "AzureBlobStorage": _FS, "AzureBlobFS": _FS, "AzureStorage": _FS,
    "AmazonS3": ("aws_s3_resource (registry) or fsspec with s3fs", "s3"),
    "FileServer": ("none: a path on the machine running Dagster (ADF reached it through an integration runtime)", "file"),
    "AzureFunction": ("http_resource (registry); the function key comes from the environment", "fn"),
    "AzureDatabricks": ("databricks_jobs_resource (registry): notebook, Spark JAR and Spark Python runs are submitted with submit_run_and_wait", "dbx"),
    "AzureSynapseArtifacts": ("azure_synapse component (registry), service principal from the environment", "syn"),
    "Office365": ("smtp_resource (registry): mail is sent over SMTP", "smtp"),
    "RestService": ("http_resource (registry)", "none"), "HttpServer": ("http_resource (registry)", "none"),
    "AzureKeyVault": ("key_vault_resource (registry): read secrets at run time instead of copying them", "none"),
    "Dynamics": ("dynamics_crm_resource (registry)", "none"), "DynamicsCrm": ("dynamics_crm_resource (registry)", "none"),
    "CommonDataServiceForApps": ("dynamics_crm_resource (registry)", "none"),
    "Salesforce": ("salesforce_resource (registry)", "none"), "SalesforceV2": ("salesforce_resource (registry)", "none"),
    "SapTable": ("sap_rfc_resource (registry)", "none"), "SapHana": ("sap_hana_resource (registry)", "none"),
    "Lakehouse": ("fabric_lakehouse_resource (registry)", "none"), "Warehouse": ("fabric_lakehouse_resource or the warehouse's SQL endpoint through sql_url_resource (registry)", "none"),
}
NO_RESOURCE = "none found: write a small resource shim or keep the activity a loud stub (ADF-CAVEAT); do not leave it silent"
_SLUG = re.compile(r"\W")


def _slug(name: str) -> str:
    return _SLUG.sub("_", name).upper()


def _env_for(kind: str, name: str) -> list[str]:
    return {"sql": [f"ADF_CONN_{_slug(name)}"], "abfs": [f"ADF_FS_{_slug(name)}"], "s3": [f"ADF_FS_{_slug(name)}"], "fn": [f"ADF_FUNCTIONKEY_{_slug(name)}"],
            "dbx": ["DATABRICKS_HOST", "DATABRICKS_TOKEN"],
            "syn": ["AZURE_SUBSCRIPTION_ID", "AZURE_RESOURCE_GROUP", "AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"],
            "smtp": ["SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM"]}.get(kind, [])


def build(factory: Factory, result) -> dict:
    """The `cutover` record: connections, extra environment names the generated code reads, and per-pipeline trigger facts."""
    meta = result.meta
    pipes = meta["pipelines"]
    conns = []
    names = list(factory.linked_services) + sorted({n for m in pipes.values() for n in m["used_ls"]} - set(factory.linked_services))
    for name in names:
        ls = factory.linked_services.get(name)
        ltype = ls.type if ls else "(not in the export)"
        users = sorted(p for p, m in pipes.items() if name in m["used_ls"] or name in m["used_fs"] or name in m["used_fn"] or name in m.get("used_dbx", [])
                       or any(c.get("linked_service") == name for c in m["components"]))
        resource, kind = RESOURCE_FOR.get(ltype, (NO_RESOURCE, "sql" if not ls else "none"))
        if not ls:
            resource = "linked service missing from the export: " + RESOURCE_FOR["SqlServer"][0]
        env = _env_for(kind, name) if users else []
        conns.append({"name": name, "type": ltype, "resource": resource, "env": env, "used_by": users, "via_ir": ls.connect_via if ls else "",
                      "secrets_dropped": ls.redacted if ls else 0})
    code = result.code + "\n".join(result.files.values())
    extra = sorted({f"ADF_GLOBAL_{_slug(g)}" for g in re.findall(r"global_param\('([^']+)'\)", code) if g not in factory.global_parameters}   # one the factory defines has its value
                   | set(re.findall(r"fx\.envvar\('([A-Z][A-Z0-9_]*)'\)", code)) | set(re.findall(r"\benv\.([A-Z][A-Z0-9_]{3,})\b", code)) - {"ADF_DRY_RUN"})
    # the component YAML names these in `*_env_var` fields; the generated Python reads them as os.environ names
    extra = sorted(set(extra) | set(re.findall(r"_env_var: ([A-Z][A-Z0-9_]*)", code)) | set(re.findall(r'"(ADF_CONN_[A-Z0-9_]+)"', code))
                   | set(re.findall(r"'((?:ADF_WEB|ADF_DYNAMICS)_[A-Z0-9_]+)'", code)))     # web-call and Dynamics credentials the runtime reads
    known = {e for c in conns for e in c["env"]}
    pipelines = {}
    for p, m in pipes.items():
        trig = []
        for t in m["triggers"]:
            tr = factory.triggers.get(t)
            info = meta["triggers"].get(t, {})
            trig.append({"name": t, "type": tr.type if tr else "", "state": tr.state if tr else "", "dagster": (info.get("name") or "") if info.get("cron") else (info.get("sensor") or "")})
        pipelines[p] = {"asset": m["asset"], "folder": factory.pipelines[p].folder, "triggers": trig, "called": m["called"],
                        "linked_services": sorted(c["name"] for c in conns if p in c["used_by"])}
    return {"connections": conns, "extra_env": [e for e in extra if e not in known], "pipelines": pipelines}


def _co(manifest: dict) -> dict:
    return manifest.get("cutover") or {"connections": [], "extra_env": [], "pipelines": {}}


def render_env_example(manifest: dict) -> str:
    co = _co(manifest)
    lines = ["# Names only. Set real values in your deployment's environment configuration or secret store; never commit them here.",
             "# ADF_DRY_RUN=1 makes the generated code log web calls and SQL instead of sending them (used by `validate --execute`); leave it unset in production.", ""]
    seen: set[str] = set()
    for c in co["connections"]:
        if not c["env"]:
            continue
        new = [e for e in c["env"] if e not in seen]
        seen.update(new)
        lines.append(f"# {c['name']} ({c['type']}) used by: {', '.join(c['used_by'])}" + ("" if new else " (names shared with an entry above)"))
        lines += [f"{e}=" for e in new]
    if co["extra_env"]:
        lines += ["", "# read by the generated code (global parameters, base urls, component settings)"] + [f"{e}=" for e in co["extra_env"]]
    return "\n".join(lines) + "\n"


def render_connections(manifest: dict) -> str:
    co = _co(manifest)
    lines = ["# Connections to resources", "",
             "Every ADF linked service and how it is reached from Dagster. A call to a service is a resource (registry component or integration library) plus plain Python inside the asset; "
             "credentials come from the environment names listed, never from this repository.", "",
             "| Linked service | ADF type | Dagster resource | Environment names | Used by | Notes |", "|---|---|---|---|---|---|"]
    for c in co["connections"]:
        notes = "; ".join(x for x in (f"runs through integration runtime {c['via_ir']}: the code location needs the same network path" if c["via_ir"] else "",
                                      f"{c['secrets_dropped']} secret value(s) dropped on load" if c["secrets_dropped"] else "",
                                      "" if c["used_by"] else "DEFERRED: no generated code uses it") if x)
        lines.append(f"| {c['name']} | {c['type']} | {c['resource']} | {', '.join(c['env']) or '-'} | {', '.join(c['used_by']) or '-'} | {notes} |")
    return "\n".join(lines) + "\n"


def render_cutover(manifest: dict) -> str:
    co = _co(manifest)
    units = {u["source"]: u for u in manifest["units"] if u["kind"] == "pipeline"}
    conns = {c["name"]: c for c in co["connections"]}
    lines = ["# Cutover checklist", "",
             "One pipeline at a time, in the order below, and only with the pipeline owner's explicit approval at each step. Nothing here changes ADF or Dagster by itself: "
             "the schedules the converter writes start stopped.", ""]
    for p in sorted(co["pipelines"], key=lambda n: (co["pipelines"][n]["folder"], n)):
        info, u = co["pipelines"][p], units.get(p, {})
        st = u.get("status", "unknown")
        lines += [f"## {p}" + (f" (ADF folder {info['folder']})" if info["folder"] else ""), "",
                  f"- Disposition: {st} [{u.get('classification', '?')}{'/' + u['caveat'] if u.get('caveat') else ''}]"
                  + (f"; reason: {u['reason']}" if u.get("reason") else "") + ("; cut over only when this is `complete`" if st != "complete" else ""),
                  f"- [ ] Environment names set for: " + (", ".join(sorted({e for n in info["linked_services"] for e in conns[n]["env"]})) or "none needed") + " (see `.env.example`)"]
        lines += [f"- [ ] Dagster can reach {n} ({conns[n]['type']}) over the network path ADF used" + (f" (integration runtime {conns[n]['via_ir']})" if conns[n]["via_ir"] else "") for n in info["linked_services"]]
        for t in info["triggers"]:
            if t["dagster"]:
                lines += [f"- [ ] Parallel run: with approval, start schedule `{t['dagster']}` while ADF trigger {t['name']} ({t['type']}, ADF state {t['state'] or 'unknown'}) stays on; compare outputs and run times for a full cycle (include a month end if monthly)",
                          f"- [ ] With approval, stop ADF trigger {t['name']}; keep it, do not delete it, until the Dagster schedule has run a full cycle cleanly",
                          f"- Rollback: stop schedule `{t['dagster']}` and start ADF trigger {t['name']} again"]
            else:
                lines.append(f"- [ ] Trigger {t['name']} ({t['type']}) has NO Dagster equivalent generated: decide how this pipeline starts before cutover (deferred)")
        if not info["triggers"]:
            lines.append("- [ ] No ADF trigger starts this pipeline" + ("; another pipeline calls it" if info["called"] else "; confirm how it is started today"))
        lines.append("")
    return "\n".join(lines)


def render_deferred(manifest: dict) -> str:
    """Every unit that is not complete: deferred with its reason, pending, or a stub still failing loudly."""
    rows = [u for u in manifest["units"] if u["status"] != "complete" or u["classification"] == "NONE"]
    lines = ["# Deferred and open units", "", "A unit is here because it is deferred (with a reason), still pending, or a stub that fails with `ADF-CAVEAT` when run.", "",
             "| Unit | Kind | Source | Status | Class | Why |", "|---|---|---|---|---|---|"]
    for u in rows:
        why = "; ".join(filter(None, [u["reason"], *u["notes"]])) or "-"
        lines.append(f"| {u['id']} | {u['kind']} | {u['source']} | {u['status']} | {u['classification']} | {why.replace('|', '/')} |")
    if not rows:
        lines.append("| - | - | - | - | - | nothing deferred |")
    return "\n".join(lines) + "\n"


def write_all(manifest: dict, out_dir) -> list[str]:
    from pathlib import Path
    out = Path(out_dir)
    files = {".env.example": render_env_example(manifest), "CONNECTIONS.md": render_connections(manifest),
             "CUTOVER.md": render_cutover(manifest), "DEFERRED.md": render_deferred(manifest)}
    for n, t in files.items():
        (out / n).write_text(t, encoding="utf-8")
    return list(files)
