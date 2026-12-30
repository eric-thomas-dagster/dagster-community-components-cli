"""Read a dbt Cloud account export into one normalized dict.

Two input shapes are accepted (both are what the Admin API returns; `fetch` writes the directory form):

* a directory holding `projects.json`, `environments.json`, `jobs.json` and optionally `account.json`, `connections.json`,
  `repositories.json`, `environment_variables/<project_id>.json`, `job_environment_variables/<job_id>.json`;
* one JSON bundle `{"account": ..., "projects": [...], "environments": [...], "jobs": [...], "connections": [...],
  "environment_variables": {"<project_id>": {...}}, "job_environment_variables": {"<job_id>": {...}}}`.

Jobs kept as code are read too (asfiles.py): a Terraform folder with `dbtcloud_*` resources, the JSON of `terraform show -json`, or
dbt-jobs-as-code YAML.

Every list may be the raw API body (`{"status": ..., "data": [...]}`) or the bare list. The loader never keeps a secret value:
environment variables named `DBT_ENV_SECRET_*` or with a credential-like name keep their NAME only, masked values are dropped,
and connection / credential fields that hold secrets (passwords, tokens, private keys) are removed before anything else reads them.
"""

import json
import re
from pathlib import Path
from typing import Any

from . import asfiles

SECRET_PREFIX = "DBT_ENV_SECRET"
# names that look like credentials even without the DBT_ENV_SECRET prefix (dbt Cloud would show their values in clear text)
CREDENTIAL_NAME = re.compile(r"(PASSWORD|PASSWD|PASSPHRASE|SECRET|TOKEN|PRIVATE_KEY|API_KEY|APIKEY|ACCESS_KEY|CLIENT_SECRET|CREDENTIAL|KEYFILE)", re.I)
# connection / credential fields never copied (dbt Cloud masks most of them anyway)
SECRET_FIELDS = {"password", "token", "private_key", "private_key_passphrase", "private_key_path", "keyfile_json", "client_secret",
                 "oauth_client_secret", "refresh_token", "access_token", "secret", "api_key", "aws_secret_access_key", "auth_token",
                 "personal_access_token", "client_cert_key", "keyfile"}
MASK = re.compile(r"^\*+$")

RUN_STATUS = {1: "QUEUED", 2: "STARTING", 3: "RUNNING", 10: "SUCCESS", 20: "ERROR", 30: "CANCELLED"}


class ExportError(ValueError):
    pass


def _data(body: Any) -> Any:
    if isinstance(body, dict) and "data" in body and ("status" in body or len(body) <= 3):
        return body["data"]
    return body


def _read(p: Path) -> Any:
    try:
        return _data(json.loads(p.read_text(encoding="utf-8-sig")))
    except ValueError as exc:
        raise ExportError(f"{p}: not valid JSON ({exc})") from exc


def is_secret_name(name: str) -> bool:
    return name.upper().startswith(SECRET_PREFIX) or bool(CREDENTIAL_NAME.search(name))


def _scrub(obj: Any) -> Any:
    """Drop secret-holding fields at any depth."""
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in obj.items() if k.lower() not in SECRET_FIELDS}
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    return obj


def _env_vars(raw: Any) -> dict[str, dict[str, Any]]:
    """v3 environment-variables body -> {NAME: {"secret": bool, "values": {scope: value-or-None}}}.

    Scopes are "project" (the project default), environment names, and "job" (job override). Values of secret names are None."""
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(raw, dict):
        return out
    for name, scopes in raw.items():
        secret = is_secret_name(name)
        vals: dict[str, Any] = {}
        for scope, v in (scopes or {}).items():
            value = v.get("value") if isinstance(v, dict) else v
            if secret or value is None or (isinstance(value, str) and MASK.match(value)):
                value = None
            vals[scope] = value
        out[name] = {"secret": secret, "values": vals}
    return out


def load(path: str | Path, *, var_files: list[str] | None = None, vars_yml: list[str] | None = None) -> dict[str, Any]:
    p = Path(path)
    if p.exists():
        try:
            coded = asfiles.read(p, var_files, vars_yml)
        except (asfiles.AsFilesError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ExportError(str(exc)) from exc
        if coded is not None:
            return normalize(coded)
    if p.is_dir():
        def opt(name: str, default: Any) -> Any:
            f = p / name
            return _read(f) if f.is_file() else default
        for req in ("projects.json", "environments.json", "jobs.json"):
            if not (p / req).is_file():
                raise ExportError(f"{p}: missing {req} (see docs/migration-intake.md)")
        raw = {"account": opt("account.json", {}), "projects": opt("projects.json", []), "environments": opt("environments.json", []),
               "jobs": opt("jobs.json", []), "connections": opt("connections.json", []), "repositories": opt("repositories.json", []),
               "environment_variables": {f.stem: _read(f) for f in sorted((p / "environment_variables").glob("*.json"))} if (p / "environment_variables").is_dir() else {},
               "job_environment_variables": {f.stem: _read(f) for f in sorted((p / "job_environment_variables").glob("*.json"))} if (p / "job_environment_variables").is_dir() else {},
               "manifests": {f.stem: str(f) for f in sorted((p / "manifests").glob("*.json"))} if (p / "manifests").is_dir() else {},
               "source": str(p)}
    elif p.is_file():
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict) or "jobs" not in raw:
            raise ExportError(f"{p}: expected a bundle with 'projects', 'environments' and 'jobs'")
        raw = {k: (_data(v) if k not in ("environment_variables", "job_environment_variables", "manifests") else
                   {kk: _data(vv) for kk, vv in (v or {}).items()}) for k, v in raw.items()}
        raw["manifests"] = {k: str((p.parent / v).resolve()) for k, v in (raw.get("manifests") or {}).items()}
        raw["source"] = str(p)
    else:
        raise ExportError(f"{p}: no such file or directory")
    return normalize(raw)


def normalize(raw: dict[str, Any]) -> dict[str, Any]:
    raw = _scrub(raw)
    conns = {c["id"]: c for c in raw.get("connections") or [] if isinstance(c, dict) and "id" in c}
    repos = {r["id"]: r for r in raw.get("repositories") or [] if isinstance(r, dict) and "id" in r}
    projects: dict[int, dict[str, Any]] = {}
    for pr in raw.get("projects") or []:
        if pr.get("state", 1) != 1:
            continue
        repo = pr.get("repository") or repos.get(pr.get("repository_id")) or {}
        projects[pr["id"]] = {"id": pr["id"], "address": pr.get("address"), "name": pr.get("name") or f"project_{pr['id']}", "subdirectory": pr.get("dbt_project_subdirectory") or "",
                              "repository": {"remote_url": repo.get("remote_url") or repo.get("git_url") or repo.get("url"),
                                             "remote_backend": repo.get("remote_backend"), "git_clone_strategy": repo.get("git_clone_strategy")},
                              "semantic_layer": bool(pr.get("semantic_layer_config_id") or pr.get("semantic_layer_config")),
                              "connection_id": pr.get("connection_id"), "raw": pr}
    envs: dict[int, dict[str, Any]] = {}
    for e in raw.get("environments") or []:
        if e.get("state", 1) != 1:
            continue
        conn = e.get("connection") or conns.get(e.get("connection_id")) or conns.get((projects.get(e.get("project_id")) or {}).get("connection_id")) or {}
        ext = e.get("extended_attributes") or {}
        if isinstance(ext, dict) and isinstance(ext.get("extended_attributes"), dict):
            ext = ext["extended_attributes"]
        kind = e.get("type") or ("deployment" if e.get("deployment_type") else "development")
        envs[e["id"]] = {"id": e["id"], "address": e.get("address"), "placeholder": bool(e.get("placeholder")), "project_id": e.get("project_id"), "name": e.get("name") or f"env_{e['id']}", "type": kind,
                         "deployment_type": e.get("deployment_type"), "dbt_version": e.get("dbt_version"),
                         "custom_branch": e.get("custom_branch") if e.get("use_custom_branch") else None,
                         "credentials": e.get("credentials") or {}, "connection": conn, "extended_attributes": ext if isinstance(ext, dict) else {}}
    jobs: dict[int, dict[str, Any]] = {}
    for j in raw.get("jobs") or []:
        jobs[j["id"]] = j
    env_vars = {int(k): _env_vars(v) for k, v in (raw.get("environment_variables") or {}).items() if str(k).isdigit()}
    job_env = {int(k): _env_vars(v) for k, v in (raw.get("job_environment_variables") or {}).items()}
    acct = raw.get("account") or {}
    return {"account": {"id": acct.get("id"), "name": acct.get("name")}, "projects": projects, "environments": envs, "jobs": jobs,
            "env_vars": env_vars, "job_env_vars": job_env, "manifests": {int(k): v for k, v in (raw.get("manifests") or {}).items()},
            "source": raw.get("source"), "questions": raw.get("questions") or [], "notifications": raw.get("notifications") or []}
