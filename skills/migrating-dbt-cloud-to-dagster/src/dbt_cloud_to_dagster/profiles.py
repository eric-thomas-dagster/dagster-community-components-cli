"""Build a dbt Core `profiles.yml` from dbt Cloud deployment environments.

One profile per dbt project; one output (target) per deployment environment, named by the environment's `target_name` (what
`{{ target.name }}` rendered in dbt Cloud), plus one more output for every other target name a job of that environment sets.
Connection settings (account, host, database, warehouse, role, schema, threads, ...) are written as literals; every credential
(user, password, token, private key, keyfile) is an `env_var()` with a generated NAME and no default. Values never come from the
export (dbt Cloud does not return them, and the loader drops any that slip through). Extended attributes are merged on top, as
dbt Cloud does.
"""

import re
from typing import Any

import yaml

# dbt Cloud connection type -> (dbt Core adapter type, pip package)
ADAPTERS = {
    "snowflake": ("snowflake", "dbt-snowflake"), "bigquery": ("bigquery", "dbt-bigquery"), "postgres": ("postgres", "dbt-postgres"),
    "alloydb": ("postgres", "dbt-postgres"), "redshift": ("redshift", "dbt-redshift"), "databricks": ("databricks", "dbt-databricks"),
    "spark": ("spark", "dbt-spark"), "apache_spark": ("spark", "dbt-spark"), "athena": ("athena", "dbt-athena-community"),
    "trino": ("trino", "dbt-trino"), "starburst": ("trino", "dbt-trino"), "synapse": ("synapse", "dbt-synapse"),
    "azure_synapse": ("synapse", "dbt-synapse"), "fabric": ("fabric", "dbt-fabric"), "microsoft_fabric": ("fabric", "dbt-fabric"),
    "teradata": ("teradata", "dbt-teradata"), "sqlserver": ("sqlserver", "dbt-sqlserver"), "duckdb": ("duckdb", "dbt-duckdb"),
}
LOCAL_TARGET = "local_duckdb"


def slug(s: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", (s or "").lower())).strip("_") or "x"


def connection_type(env: dict[str, Any]) -> str:
    c = env.get("connection") or {}
    t = (c.get("type") or (env.get("credentials") or {}).get("type") or c.get("adapter_version") or "").lower()
    t = re.sub(r"_v\d+$", "", t)
    return t


def _details(env: dict[str, Any]) -> dict[str, Any]:
    c = env.get("connection") or {}
    d = c.get("details") or {}
    if not d and isinstance(c.get("connection_details"), dict):        # older export shape the original assistant handled
        d = {k: (v or {}).get("value") for k, v in (c["connection_details"].get("fields") or {}).items() if isinstance(v, dict)}
    if not d:
        d = {k: v for k, v in c.items() if k not in ("id", "account_id", "name", "type", "adapter_version", "state", "created_at", "updated_at")}
    return {k: v for k, v in d.items() if v not in (None, "")}


def env_var(name: str) -> str:
    return "{{ env_var('" + name + "') }}"


def build_output(env: dict[str, Any], names: dict[str, str], notes: list[str]) -> dict[str, Any]:
    """One profiles.yml output for a deployment environment. `names` collects credential env var NAME -> description."""
    ctype = connection_type(env)
    d, cr = _details(env), env.get("credentials") or {}
    pre = f"DBT_{slug(env['name']).upper()}"

    def cred(field: str, desc: str) -> str:
        n = f"{pre}_{field.upper()}"
        names[n] = f"{desc} ({env['name']} environment)"
        return env_var(n)

    adapter, _pkg = ADAPTERS.get(ctype, (ctype or "unknown", None))
    out: dict[str, Any] = {"type": adapter}
    auth = (cr.get("auth_type") or "").lower()
    if adapter == "snowflake":
        out.update({k: d[k] for k in ("account", "database", "warehouse", "role") if k in d})
        out.update({k: cr[k] for k in ("database", "warehouse", "role") if cr.get(k)})
        out["user"] = cred("user", "Snowflake user")
        if auth in ("keypair", "key_pair"):
            out["private_key"] = cred("private_key", "Snowflake private key (PEM text)")
            out["private_key_passphrase"] = "{{ env_var('" + pre + "_PRIVATE_KEY_PASSPHRASE', '') }}"
            names[f"{pre}_PRIVATE_KEY_PASSPHRASE"] = f"Snowflake private key passphrase, empty if none ({env['name']} environment)"
        elif auth in ("oauth", "sso", "externalbrowser"):
            out["authenticator"] = "oauth"
            out["token"] = cred("oauth_token", "Snowflake OAuth access token")
            notes.append(f"{env['name']}: dbt Cloud used Snowflake {auth or 'OAuth'}; dbt Core needs a non-interactive login for scheduled runs (key pair recommended)")
        else:
            out["password"] = cred("password", "Snowflake password")
        if d.get("client_session_keep_alive") is not None:
            out["client_session_keep_alive"] = bool(d["client_session_keep_alive"])
    elif adapter == "bigquery":
        out["method"] = "service-account"
        out["project"] = d.get("project_id") or d.get("project") or cr.get("project_id")
        out["keyfile"] = cred("bigquery_keyfile", "path to the BigQuery service-account JSON key file")
        for src, dst in (("location", "location"), ("priority", "priority"), ("timeout_seconds", "job_execution_timeout_seconds"),
                         ("retries", "job_retries"), ("maximum_bytes_billed", "maximum_bytes_billed"), ("execution_project", "execution_project"),
                         ("impersonate_service_account", "impersonate_service_account")):
            if d.get(src) is not None:
                out[dst] = d[src]
        if d.get("type") not in (None, "service_account"):
            notes.append(f"{env['name']}: BigQuery auth type {d.get('type')!r} kept as service-account; change `method` if you use OAuth or ADC")
    elif adapter in ("postgres", "redshift"):
        out.update({"host": d.get("hostname") or d.get("host"), "port": int(d.get("port") or (5439 if adapter == "redshift" else 5432)),
                    "dbname": d.get("dbname") or d.get("database")})
        out["user"] = cred("user", f"{adapter} user")
        out["password"] = cred("password", f"{adapter} password")
        if d.get("sslmode"):
            out["sslmode"] = d["sslmode"]
    elif adapter == "databricks":
        out.update({k: d[k] for k in ("host", "http_path", "catalog") if d.get(k)})
        if cr.get("catalog"):
            out["catalog"] = cr["catalog"]
        out["token"] = cred("token", "Databricks personal access token or service principal token")
    elif adapter == "spark":
        out.update({"method": d.get("method", "http"), "host": d.get("host"), "port": int(d.get("port") or 443)})
        if d.get("cluster"):
            out["cluster"] = d["cluster"]
        out["token"] = cred("token", "Spark token")
    elif adapter == "athena":
        out.update({k: d[k] for k in ("s3_staging_dir", "region_name", "database", "work_group", "s3_data_dir") if d.get(k)})
        out["aws_access_key_id"] = cred("aws_access_key_id", "AWS access key id")
        out["aws_secret_access_key"] = cred("aws_secret_access_key", "AWS secret access key")
    elif adapter == "trino":
        out.update({"method": d.get("method", "ldap"), "host": d.get("host"), "port": int(d.get("port") or 443),
                    "database": d.get("database") or d.get("catalog")})
        out["user"] = cred("user", "Trino user")
        out["password"] = cred("password", "Trino password")
    elif adapter in ("synapse", "fabric", "sqlserver"):
        out.update({"driver": d.get("driver", "ODBC Driver 18 for SQL Server"), "server": d.get("server") or d.get("host"),
                    "port": int(d.get("port") or 1433), "database": d.get("database")})
        if auth in ("serviceprincipal", "service_principal") or d.get("authentication", "").lower() == "serviceprincipal":
            out["authentication"] = "ServicePrincipal"
            out["tenant_id"] = cred("tenant_id", "Entra tenant id")
            out["client_id"] = cred("client_id", "service principal client id")
            out["client_secret"] = cred("client_secret", "service principal secret")
        else:
            out["user"] = cred("user", f"{adapter} user")
            out["password"] = cred("password", f"{adapter} password")
    elif adapter == "teradata":
        out["host"] = d.get("host")
        out["user"] = cred("user", "Teradata user")
        out["password"] = cred("password", "Teradata password")
    else:
        out.update({k: v for k, v in d.items() if isinstance(v, (str, int, float, bool))})
        out["user"] = cred("user", "warehouse user")
        out["password"] = cred("password", "warehouse password")
        notes.append(f"{env['name']}: connection type {ctype or '(none)'} is not mapped; the output copies its non-secret settings and needs review")
    schema = cr.get("schema") or cr.get("dataset") or d.get("schema")
    if schema:
        out["dataset" if adapter == "bigquery" else "schema"] = schema
    out["threads"] = int(cr.get("threads") or 4)
    for k, v in (env.get("extended_attributes") or {}).items():          # dbt Cloud applies extended attributes over the connection
        if k.lower() in ("password", "token", "private_key", "client_secret", "keyfile_json") and not (isinstance(v, str) and "env_var" in v):
            continue
        out[k] = v
    return {k: v for k, v in out.items() if v is not None}


def build_profiles(project: dict[str, Any], envs: list[dict[str, Any]], extra_targets: dict[int, set[str]], primary_env_id: int | None,
                   profile_name: str, local_duckdb: bool, local_schema: str = "main") -> dict[str, Any]:
    """{"yaml": text, "outputs": {target: env_id}, "env_names": {...}, "notes": [...], "default_target": str, "packages": [...]}"""
    names: dict[str, str] = {}
    notes: list[str] = []
    outputs: dict[str, dict[str, Any]] = {}
    owner: dict[str, int] = {}
    target_of: dict[int, str] = {}
    packages: set[str] = set()
    for env in envs:
        base = build_output(env, names, notes)
        tname = (env.get("credentials") or {}).get("target_name") or "default"
        key = tname if tname not in outputs else f"{tname}_{slug(env['name'])}"
        if key != tname:
            notes.append(f"{env['name']}: target name {tname!r} is already used by another environment, so its output is {key!r} "
                         f"(`target.name` renders {key!r} instead of {tname!r} in this environment)")
        outputs[key], owner[key], target_of[env["id"]] = base, env["id"], key
        pkg = ADAPTERS.get(connection_type(env), (None, None))[1]
        if pkg:
            packages.add(pkg)
        for extra in sorted(extra_targets.get(env["id"], set())):
            if extra and extra not in outputs:
                outputs[extra], owner[extra] = dict(base), env["id"]
    default = target_of.get(primary_env_id) or next(iter(outputs), LOCAL_TARGET)
    if local_duckdb:
        outputs[LOCAL_TARGET] = {"type": "duckdb", "path": "{{ env_var('DBT_DUCKDB_PATH', 'local_dev.duckdb') }}", "schema": local_schema, "threads": 4}
        packages.add("dbt-duckdb")
    prof = {profile_name: {"target": "{{ env_var('DBT_TARGET', '" + default + "') }}", "outputs": outputs}}
    header = ("# dbt Core profiles generated from dbt Cloud environments by dbt-cloud-to-dagster.\n"
              "# Outputs = dbt Cloud deployment environments (named by their target name) plus extra target names their jobs set.\n"
              "# Credentials are env_var() NAMES only: set them in your deployment's secret store (see .env.example).\n"
              "# Pick the output per Dagster deployment with DBT_TARGET (default below = the primary environment).\n")
    text = header + yaml.safe_dump(prof, sort_keys=False, width=200, allow_unicode=True)
    return {"yaml": text, "outputs": owner, "env_names": names, "notes": notes, "default_target": default, "target_of": target_of,
            "packages": sorted(packages)}


def is_fusion(dbt_version: str | None) -> bool:
    v = (dbt_version or "").lower()
    m = re.match(r"^(\d+)\.", v)
    return "fusion" in v or bool(m and int(m.group(1)) >= 2)


def installed_dbt() -> str | None:
    """The dbt Core minor installed here: the one that parsed the projects."""
    from importlib import metadata
    try:
        return ".".join(metadata.version("dbt-core").split(".")[:2])
    except metadata.PackageNotFoundError:
        return None


def dbt_pins(dbt_version: str | None, packages: list[str]) -> tuple[list[str], str]:
    """pip requirements for one dbt Core minor, and a note. A release track or Fusion names no dbt Core version: the pin is then
    the minor installed here, which is the one the project was parsed with. Never an open range."""
    m = re.match(r"^(\d+)\.(\d+)", (dbt_version or "").lower())
    if m and not is_fusion(dbt_version):
        mm = f"{m.group(1)}.{m.group(2)}"
        return [f"dbt-core~={mm}.0"] + [f"{p}~={mm}.0" if p != "dbt-athena-community" else p for p in packages], f"dbt Cloud ran dbt {dbt_version}; pinned to the same minor version"
    mm = installed_dbt() or "1.10"
    return ([f"dbt-core~={mm}.0"] + [f"{p}>=1.8,<2" if p != "dbt-athena-community" else p for p in packages],
            f"dbt Cloud ran {dbt_version or 'a version the files do not name'}; pinned to dbt Core {mm}, the version these projects were parsed with")
