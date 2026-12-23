"""Read-only export of a dbt Cloud account through the Admin API (v2 and v3).

The token is read from the environment variable DBT_CLOUD_API_TOKEN (a service token with read-only "Job Viewer" /
"Account Viewer" access is enough). It is sent only in the Authorization header and never written anywhere.
Writes the directory form `loader.load` reads. Only GET requests are made.

Access URL: multi-tenant accounts use https://cloud.getdbt.com (US), https://emea.dbt.com, https://au.dbt.com; cell-based and
single-tenant accounts use their own access URL (Account settings -> Access URLs), e.g. https://ab123.us1.dbt.com.
"""

import builtins
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

TOKEN_ENV = "DBT_CLOUD_API_TOKEN"
PAGE = 100


class ApiError(RuntimeError):
    pass


class Client:
    def __init__(self, account_id: int, base_url: str = "https://cloud.getdbt.com", token: str | None = None, timeout: float = 60):
        self.account_id = int(account_id)
        self.base = base_url.rstrip("/")
        self._token = token if token is not None else os.environ.get(TOKEN_ENV)
        if not self._token:
            raise ApiError(f"set {TOKEN_ENV} to a dbt Cloud service token (read-only access is enough)")
        self.timeout = timeout

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base}{path}" + (f"?{urllib.parse.urlencode(params)}" if params else "")
        req = urllib.request.Request(url, headers={"Authorization": f"Token {self._token}", "Accept": "application/json"}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:   # noqa: S310 - https URL given by the operator
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise ApiError(f"GET {path} -> HTTP {exc.code}") from None    # never echo headers
        except urllib.error.URLError as exc:
            raise ApiError(f"GET {path} -> {exc.reason}") from None

    def list(self, path: str, params: dict[str, Any] | None = None) -> list[Any]:
        """Paginated GET (offset/limit, v2 and v3)."""
        out: list[Any] = []
        offset = 0
        while True:
            body = self._get(path, {**(params or {}), "limit": PAGE, "offset": offset})
            data = body.get("data") if isinstance(body, dict) else body
            if not isinstance(data, list):
                return data if data is not None else out
            out += data
            total = ((body.get("extra") or {}).get("pagination") or {}).get("total_count") if isinstance(body, dict) else None
            offset += len(data)
            if not data or len(data) < PAGE or (total is not None and offset >= total):
                return out

    def get(self, path: str) -> Any:
        body = self._get(path)
        return body.get("data") if isinstance(body, dict) and "data" in body else body

    # ---- endpoints ------------------------------------------------------------------------------------------------
    def account(self) -> Any:
        return self.get(f"/api/v2/accounts/{self.account_id}/")

    def projects(self) -> builtins.list[Any]:
        return self.list(f"/api/v2/accounts/{self.account_id}/projects/")

    def environments(self) -> builtins.list[Any]:
        return self.list(f"/api/v2/accounts/{self.account_id}/environments/")

    def environment(self, project_id: int, environment_id: int) -> Any:
        """v3 detail: credentials (secret fields masked by dbt Cloud, dropped by the loader), connection, extended attributes."""
        return self.get(f"/api/v3/accounts/{self.account_id}/projects/{project_id}/environments/{environment_id}/?include_related=[credentials,connection,extended_attributes]")

    def jobs(self) -> builtins.list[Any]:
        return self.list(f"/api/v2/accounts/{self.account_id}/jobs/")

    def connections(self) -> builtins.list[Any]:
        return self.list(f"/api/v3/accounts/{self.account_id}/connections/")

    def env_vars(self, project_id: int) -> Any:
        return self.get(f"/api/v3/accounts/{self.account_id}/projects/{project_id}/environment-variables/environment/")

    def job_env_vars(self, project_id: int, job_id: int) -> Any:
        return self.get(f"/api/v3/accounts/{self.account_id}/projects/{project_id}/environment-variables/job/?job_definition_id={job_id}")

    def latest_manifest(self, job_id: int) -> Any:
        """manifest.json of the job's latest successful run (artifacts endpoint)."""
        return self._get(f"/api/v2/accounts/{self.account_id}/jobs/{job_id}/artifacts/manifest.json")


def fetch(client: Client, out_dir: str | Path, *, manifests_from_jobs: dict[int, int] | None = None, log: Any = print) -> dict[str, int]:
    """Write the account export. manifests_from_jobs: {project_id: job_id} whose latest manifest.json to download."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    def w(rel: str, data: Any) -> None:
        f = out / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"data": data}, indent=2) + "\n", encoding="utf-8")
    counts: dict[str, int] = {}
    w("account.json", client.account())
    for name, fn in (("projects", client.projects), ("environments", client.environments), ("jobs", client.jobs)):
        data = fn()
        if name == "environments":
            detailed = []
            for e in data:
                try:
                    d = client.environment(e["project_id"], e["id"])
                    detailed.append({**e, **d} if isinstance(d, dict) else e)
                except ApiError as exc:
                    log(f"environment {e.get('id')}: v3 detail skipped ({exc}); using the v2 list entry")
                    detailed.append(e)
            data = detailed
        w(f"{name}.json", data)
        counts[name] = len(data)
        log(f"{name}: {len(data)}")
    try:
        conns = client.connections()
        w("connections.json", conns)
        counts["connections"] = len(conns)
    except ApiError as exc:
        log(f"connections: skipped ({exc}); profiles fall back to the connection details embedded in projects/environments")
    projects = json.loads((out / "projects.json").read_text(encoding="utf-8"))["data"]
    jobs = json.loads((out / "jobs.json").read_text(encoding="utf-8"))["data"]
    for p in projects:
        try:
            w(f"environment_variables/{p['id']}.json", client.env_vars(p["id"]))
        except ApiError as exc:
            log(f"environment variables of project {p['id']}: skipped ({exc})")
    for j in jobs:
        if j.get("state", 1) != 1:
            continue
        try:
            data = client.job_env_vars(j["project_id"], j["id"])
        except ApiError:
            continue
        if data:
            w(f"job_environment_variables/{j['id']}.json", data)
    for pid, jid in (manifests_from_jobs or {}).items():
        try:
            m = client.latest_manifest(jid)
            f = out / "manifests" / f"{pid}.json"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(m), encoding="utf-8")
            log(f"manifest of project {pid} from job {jid}: saved")
        except ApiError as exc:
            log(f"manifest of project {pid} from job {jid}: {exc}")
    return counts
