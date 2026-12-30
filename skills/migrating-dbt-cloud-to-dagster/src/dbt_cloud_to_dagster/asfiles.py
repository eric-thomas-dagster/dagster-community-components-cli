"""Read dbt Cloud jobs kept as code: Terraform (`dbtcloud_*` resources), `terraform show -json`, or dbt-jobs-as-code YAML.

Each reader returns the same raw shape as an Admin API export (see loader.py), plus `questions`: values the files do not give.
Files without job ids get numbers in file order; the job's `address` (Terraform address or YAML key) is what the reports show.
"""

import json
import re
from pathlib import Path
from typing import Any

import yaml

from . import hcl

STATUS_CODE = {"success": 10, "error": 20, "canceled": 30, "cancelled": 30}
CONNECTION_KEYS = ("snowflake", "bigquery", "databricks", "redshift", "postgres", "fabric", "synapse", "starburst", "athena", "apache_spark", "teradata")
JOB_FIELDS = ("name", "description", "execute_steps", "generate_docs", "run_generate_sources", "job_type", "dbt_version", "run_compare_changes", "run_lint",
              "errors_on_lint_failure", "triggers_on_draft_pr", "cost_optimization_features", "force_node_selection", "self_deferring")
ENV_FIELDS = ("name", "type", "deployment_type", "dbt_version", "custom_branch", "use_custom_branch")
# credential settings that are not secrets; everything else in a *_credential resource is left out
CREDENTIAL_FIELDS = {"schema": "schema", "default_schema": "schema", "dataset": "dataset", "num_threads": "threads", "auth_type": "auth_type",
                     "database": "database", "warehouse": "warehouse", "role": "role", "catalog": "catalog", "authentication": "authentication"}
JINJA = re.compile(r"\{\{\s*([A-Za-z_]\w*)\s*\}\}")
SECRET_KEY = re.compile(r"(password|token|secret|private_key|passphrase|keyfile|api_key|access_key)", re.I)


class AsFilesError(ValueError):
    pass


def _raw() -> dict[str, Any]:
    return {"account": {}, "projects": [], "environments": [], "jobs": [], "connections": [], "repositories": [], "environment_variables": {},
            "job_environment_variables": {}, "manifests": {}, "questions": [], "notifications": []}


# ---------------------------------------------------------------------------------------------------------------------
# schedules
# ---------------------------------------------------------------------------------------------------------------------
def terraform_cron(a: dict[str, Any]) -> tuple[str | None, bool, str | None]:
    """(cron, whether dbt Cloud chose the minute, a note) from schedule_type / schedule_hours / schedule_interval / schedule_days / schedule_cron."""
    kind = a.get("schedule_type") or ("custom_cron" if a.get("schedule_cron") else "every_day")
    if kind == "custom_cron":
        return a.get("schedule_cron"), False, None
    days, hours, every = a.get("schedule_days"), a.get("schedule_hours"), a.get("schedule_interval")
    note = None
    if days and 7 in days:
        note = "schedule_days has a 7; 0 is Sunday, and the provider's docs are not clear about 7 (read as Sunday)"
    dow = "*" if not days or kind == "every_day" or sorted(set(days)) == list(range(7)) else ",".join(str(d) for d in days)
    if hours:
        hour = ",".join(str(h) for h in hours)
    else:
        n = int(every or 1)
        hour = "*" if n == 1 else "0" if n >= 24 else f"*/{n}"
        if n > 1 and 24 % n:
            note = f"every {n} hours starts again at midnight, so the last gap of the day is shorter: compare with the job's run history"
    return f"0 {hour} * * {dow}", True, note


# ---------------------------------------------------------------------------------------------------------------------
# Terraform
# ---------------------------------------------------------------------------------------------------------------------
class _Terraform:
    def __init__(self, resources: list[hcl.Resource]):
        self.raw = _raw()
        self.res = {r.address: r for r in resources}
        self.ids: dict[str, int] = {}
        self.next = 1
        self.taken = {r.attrs.get("id") for r in resources if isinstance(r.attrs.get("id"), int)}
        self.placeholders: dict[tuple[str, int], dict[str, Any]] = {}

    def of(self, *types: str) -> list[hcl.Resource]:
        return [r for r in self.res.values() if r.type in types]

    def ask(self, where: str, what: str) -> None:
        q = f"{where}: {what}"
        if q not in self.raw["questions"]:
            self.raw["questions"].append(q)

    def number(self, r: hcl.Resource) -> int:
        """The real id when the files have it (a data source, or state), else a number in file order."""
        if r.address not in self.ids:
            own = [r.attrs.get(k) for k in (r.type.removeprefix("dbtcloud_") + "_id", "id")]
            real = next((int(v) for v in own if isinstance(v, int) and not isinstance(v, bool) or isinstance(v, str) and v.isdigit()), None)
            if real is None:
                while self.next in self.taken:
                    self.next += 1
                real, self.next = self.next, self.next + 1
            self.ids[r.address] = real
        return self.ids[r.address]

    def val(self, r: hcl.Resource, key: str, default: Any = None) -> Any:
        """A plain value, or `default` with a question when the files do not give it."""
        v = r.attrs.get(key, default)
        bad = self._unknown(v)
        if bad:
            self.ask(f"{r.address}.{key}", f"depends on {bad}, which has no value in the files")
            return default
        return v

    def _unknown(self, v: Any) -> str | None:
        if isinstance(v, hcl.Unknown):
            return v.text
        if isinstance(v, (hcl.Ref, hcl._Named)):
            return repr(v) if isinstance(v, hcl.Ref) else v.name
        if isinstance(v, dict):
            return next((u for x in v.values() for u in [self._unknown(x)] if u), None)
        if isinstance(v, list):
            return next((u for x in v for u in [self._unknown(x)] if u), None)
        return None

    def link(self, r: hcl.Resource, key: str) -> int | None:
        v = r.attrs.get(key)
        if isinstance(v, hcl.Ref):
            target = self.res.get(v.address)
            if target:
                return self.number(target)
            self.ask(f"{r.address}.{key}", f"points at {v.address}, which is not created with these values")
            return None
        if isinstance(v, str) and ":" in v and v.split(":")[-1].isdigit():
            v = v.split(":")[-1]
        if isinstance(v, str) and v.isdigit():
            return int(v)
        if isinstance(v, (hcl.Unknown, hcl._Named)):
            text = v.text if isinstance(v, hcl.Unknown) else repr(v)
            m = re.match(r"(?:data\.)?dbtcloud_(project|environment)\.([\w-]+)", text)
            if m:                                            # defined in a file that is not here: keep its name, so jobs still group
                return self.absent(m.group(1), m.group(2), r)
            self.ask(f"{r.address}.{key}", f"depends on {text}, which has no value in the files")
            return None
        return v if isinstance(v, int) else None

    def absent(self, kind: str, label: str, r: hcl.Resource) -> int:
        """A project or environment the files refer to and do not define."""
        address = f"dbtcloud_{kind}.{label}"
        if address not in self.ids:
            while self.next in self.taken:
                self.next += 1
            n = self.ids[address] = self.next
            self.next += 1
            if kind == "project":
                self.placeholders[(kind, n)] = {"id": n, "address": address, "name": label}
            else:
                self.placeholders[(kind, n)] = {**_placeholder_env(n, None), "address": address, "name": label}
            self.ask(address, "it is not defined in the files" + ("" if kind == "project" else ": its type, dbt version and connection are unknown"))
        return self.ids[address]

    def one(self, v: Any) -> dict[str, Any]:
        """A nested object: Terraform writes it as an attribute (`triggers = {}`) or a block (`triggers {}`)."""
        if isinstance(v, list):
            v = v[0] if v else {}
        return v if isinstance(v, dict) else {}

    def build(self) -> dict[str, Any]:
        raw = self.raw
        for r in self.res.values():
            if r.attrs.get("_question") and r.type in ("dbtcloud_job", "dbtcloud_environment", "dbtcloud_project"):
                self.ask(r.address, r.attrs["_question"])
        repos = {}
        for r in self.of("dbtcloud_repository"):
            repos[self.number(r)] = {"remote_url": self.val(r, "remote_url"), "git_clone_strategy": self.val(r, "git_clone_strategy"), "project": self.link(r, "project_id")}
        for r in self.of("dbtcloud_project"):
            pid = self.number(r)
            linked = next((self.link(x, "repository_id") for x in self.of("dbtcloud_project_repository") if self.link(x, "project_id") == pid), None)
            repo = repos.get(linked) or next((x for x in repos.values() if x["project"] == pid), {})
            raw["projects"].append({"id": pid, "address": r.address, "name": self.val(r, "name") or _label(r.address), "dbt_project_subdirectory": self.val(r, "dbt_project_subdirectory"),
                                    "repository": {k: v for k, v in repo.items() if k != "project"},
                                    "semantic_layer_config": any(self.link(x, "project_id") == pid for x in self.of("dbtcloud_semantic_layer_configuration"))})
        conns = {self.number(r): self.connection(r) for r in self.of("dbtcloud_global_connection", "dbtcloud_connection", "dbtcloud_bigquery_connection", "dbtcloud_fabric_connection")}
        creds = {self.number(r): self.credential(r) for r in self.res.values() if r.type.endswith("_credential") and "semantic_layer" not in r.type}
        ext = {self.number(r): self.extended(r) for r in self.of("dbtcloud_extended_attributes")}
        project_conn = {self.link(r, "project_id"): self.link(r, "connection_id") for r in self.of("dbtcloud_project_connection")}
        for r in self.of("dbtcloud_environment"):
            pid = self.project(r)
            e: dict[str, Any] = {"id": self.number(r), "address": r.address, "project_id": pid, **{k: self.val(r, k) for k in ENV_FIELDS}}
            e["name"] = e["name"] or r.address.split(".")[-1]
            conn = self.link(r, "connection_id") or project_conn.get(pid)
            e["connection"] = conns.get(conn) or {}
            e["credentials"] = dict(creds.get(self.link(r, "credential_id")) or {})
            e["extended_attributes"] = ext.get(self.link(r, "extended_attributes_id")) or {}
            if not e["connection"]:
                self.ask(r.address, "its connection is not in the files")
            raw["environments"].append(e)
        for r in self.of("dbtcloud_job"):
            if not r.is_data:
                raw["jobs"].append(self.job(r))
        for r in self.of("dbtcloud_environment_variable"):
            name, vals = self.val(r, "name"), self.one(r.attrs.get("environment_values"))
            if name:
                raw["environment_variables"].setdefault(str(self.link(r, "project_id")), {})[name] = {
                    k: None if isinstance(v, (hcl.Unknown, hcl.Ref)) else v for k, v in vals.items() if isinstance(k, str)}
        for r in self.of("dbtcloud_environment_variable_job_override"):
            name, job = self.val(r, "name"), self.link(r, "job_definition_id")
            if name and job:
                v = r.attrs.get("raw_value")
                raw["job_environment_variables"].setdefault(str(job), {})[name] = {"job": None if isinstance(v, (hcl.Unknown, hcl.Ref)) else v}
        for r in self.of("dbtcloud_notification", "dbtcloud_partial_notification", "dbtcloud_webhook"):
            who = next((self.val(r, k) for k in ("external_email", "slack_channel_name", "client_url") if r.attrs.get(k)), None)
            raw["notifications"].append({"address": r.address, "kind": r.type.removeprefix("dbtcloud_"), "to": who if r.type != "dbtcloud_webhook" else "a webhook",
                                         "when": self.val(r, "event_types") or [k for k in ("on_success", "on_warning", "on_failure", "on_cancel") if r.attrs.get(k)]})
        raw["projects"] += [p for (kind, _), p in self.placeholders.items() if kind == "project"]
        raw["environments"] += [e for (kind, _), e in self.placeholders.items() if kind == "environment"]
        _name_targets(raw)
        return raw

    def project(self, r: hcl.Resource) -> int | None:
        pid = self.link(r, "project_id")
        known = [self.number(p) for p in self.of("dbtcloud_project")]
        if pid is None and len(known) == 1:
            return known[0]
        if pid is None:
            return self.absent("project", "unknown_project", r)
        if pid is not None and pid not in known and ("project", pid) not in self.placeholders:
            self.placeholders[("project", pid)] = {"id": pid, "name": f"project_{pid}"}
            self.ask(f"project {pid}", "its name, repository and subdirectory are not in the files")
        return pid

    def connection(self, r: hcl.Resource) -> dict[str, Any]:
        a = {k: v for k, v in r.attrs.items() if not SECRET_KEY.search(k)}
        if r.type == "dbtcloud_global_connection":
            kind = next((k for k in CONNECTION_KEYS if self.one(a.get(k))), None)
            details = self.one(a.get(kind)) if kind else {}
        else:
            kind = {"dbtcloud_bigquery_connection": "bigquery", "dbtcloud_fabric_connection": "fabric"}.get(r.type) or a.get("type")
            details = a
        known = {}
        for k, v in details.items():
            if SECRET_KEY.search(k) or k in ("id", "name", "type", "project_id", "is_active"):
                continue
            bad = self._unknown(v)
            if bad:
                self.ask(f"{r.address}.{k}", f"depends on {bad}, which has no value in the files")
            elif v is not None:
                known["project_id" if k == "gcp_project_id" else k] = v
        return {"id": self.number(r), "name": self.val(r, "name"), "type": {"adapter": "databricks"}.get(kind, kind), "details": known}

    def credential(self, r: hcl.Resource) -> dict[str, Any]:
        out = {new: self.val(r, old) for old, new in CREDENTIAL_FIELDS.items() if old in r.attrs}
        out["type"] = self.val(r, "adapter_type") if r.type == "dbtcloud_databricks_credential" and r.attrs.get("adapter_type") else r.type.removeprefix("dbtcloud_").removesuffix("_credential")
        if r.type == "dbtcloud_postgres_credential" and r.attrs.get("type") == "redshift":
            out["type"] = "redshift"
        return {k: v for k, v in out.items() if v is not None}

    def extended(self, r: hcl.Resource) -> dict[str, Any]:
        v = self.val(r, "extended_attributes")
        try:
            v = json.loads(v) if isinstance(v, str) else v
        except ValueError:
            v = None
        return v if isinstance(v, dict) else {}

    def job(self, r: hcl.Resource) -> dict[str, Any]:
        a = r.attrs
        j: dict[str, Any] = {"id": self.number(r), "address": r.address, "project_id": self.project(r), "environment_id": self.link(r, "environment_id")}
        j.update({k: self.val(r, k) for k in JOB_FIELDS if k in a})
        j["name"] = j.get("name") or r.address.split(".")[-1]
        j["state"] = 2 if self.val(r, "is_active", True) is False else 1
        trig = self.one(a.get("triggers"))
        if self._unknown(trig):
            self.ask(f"{r.address}.triggers", f"depends on {self._unknown(trig)}, which has no value in the files")
        j["triggers"] = {k: v is True or v == "true" for k, v in trig.items()}
        j["settings"] = {"threads": self.val(r, "num_threads"), "target_name": self.val(r, "target_name")}
        ex = self.one(a.get("execution"))
        t = ex.get("timeout_seconds", a.get("timeout_seconds"))
        j["execution"] = {"timeout_seconds": t if isinstance(t, int) else 0}
        if j["triggers"].get("schedule"):
            s = {k: self.val(r, k) for k in ("schedule_type", "schedule_hours", "schedule_interval", "schedule_days", "schedule_cron")}
            lost = [k for k in s if self._unknown(a.get(k))]
            cron, minute, note = (None, False, None) if lost else terraform_cron(s)
            j["schedule"] = {"cron": cron, "minute_unknown": minute}
            if note:
                self.ask(f"{r.address}.schedule", note)
        cond = a.get("job_completion_trigger_condition")
        if isinstance(cond, list) and cond and isinstance(cond[0], hcl.Unknown):
            self.ask(f"{r.address}.job_completion_trigger_condition", f"depends on {cond[0].text}, which has no value in the files")
        c = self.one(cond)
        if c:
            holder = hcl.Resource(f"{r.address}.job_completion_trigger_condition", "", c)
            words = self.val(holder, "statuses") or ["success"]
            j["job_completion_trigger_condition"] = {"condition": {"job_id": self.link(holder, "job_id"), "project_id": self.link(holder, "project_id"),
                                                                   "statuses": [STATUS_CODE.get(str(w).lower(), w) for w in words]}}
        env = self.link(r, "deferring_environment_id")
        j["deferring_environment_id"] = env
        j["deferring_job_definition_id"] = self.link(r, "deferring_job_id") or (j["id"] if j.get("self_deferring") else None)
        eid = j["environment_id"]
        if ("environment", eid) in self.placeholders and self.placeholders[("environment", eid)]["project_id"] is None:
            self.placeholders[("environment", eid)]["project_id"] = j["project_id"]
        if eid is not None and eid not in [self.number(e) for e in self.of("dbtcloud_environment")] and ("environment", eid) not in self.placeholders:
            self.placeholders[("environment", eid)] = _placeholder_env(eid, j["project_id"])
            self.ask(f"environment {eid}", "its name, type, dbt version and connection are not in the files")
        j["questions"] = [q.removeprefix(r.address + ".") for q in self.raw["questions"] if q.startswith((r.address + ".", r.address + ":"))]
        return j


def _label(address: str) -> str:
    """A readable name from an address: `module.sales.dbtcloud_project.this` is `sales`."""
    parts = [re.sub(r"\[.*?\]$", "", p) for p in address.split(".")]
    return parts[1] if parts[-1] in ("this", "main", "project") and parts[0] == "module" else parts[-1] if parts[-1] != "this" else "dbt_project"


def _placeholder_env(eid: int, pid: int | None) -> dict[str, Any]:
    return {"id": eid, "project_id": pid, "name": f"environment_{eid}", "type": "deployment", "deployment_type": None, "dbt_version": None,
            "connection": {}, "credentials": {}, "placeholder": True}


def _name_targets(raw: dict[str, Any]) -> None:
    """Job files put the target name on the job, not on the environment. Name each environment's output after the target most of its
    jobs use, so `target.name` stays what it was."""
    for e in raw["environments"]:
        cr = e.setdefault("credentials", {})
        names = [(j.get("settings") or {}).get("target_name") for j in raw["jobs"] if j.get("environment_id") == e["id"] and j.get("state", 1) == 1]
        names = [n for n in names if n]
        if names and not cr.get("target_name"):
            cr["target_name"] = max(dict.fromkeys(names), key=names.count)


def from_terraform(folder: Path, var_files: list[str] | None = None) -> dict[str, Any]:
    try:
        resources, missing = hcl.load_folder(folder, [Path(f) for f in var_files or []])
    except hcl.HclError as exc:
        raise AsFilesError(str(exc)) from exc
    if not any(r.type == "dbtcloud_job" for r in resources):
        raise AsFilesError(f"{folder}: no dbtcloud_job resource in its .tf files")
    t = _Terraform(resources)
    for m in missing:
        t.ask(m.split(" ")[0], f"{m}: its jobs, if any, are missing here")
    raw = t.build()
    raw["source"] = str(folder)
    return raw


def from_terraform_json(doc: dict[str, Any], source: str) -> dict[str, Any]:
    """`terraform show -json` of a state or a plan."""
    found: list[hcl.Resource] = []
    def walk(m: dict[str, Any]) -> None:
        for r in m.get("resources") or []:
            if str(r.get("type", "")).startswith("dbtcloud_"):
                found.append(hcl.Resource(r["address"], r["type"], {k: v for k, v in (r.get("values") or {}).items() if v is not None}, r.get("mode") == "data"))
        for c in m.get("child_modules") or []:
            walk(c)
    walk(((doc.get("values") or doc.get("planned_values") or {}).get("root_module")) or {})
    if not any(r.type == "dbtcloud_job" for r in found):
        raise AsFilesError(f"{source}: no dbtcloud_job resource")
    raw = _Terraform(found).build()
    raw["source"] = source
    return raw


# ---------------------------------------------------------------------------------------------------------------------
# dbt-jobs-as-code
# ---------------------------------------------------------------------------------------------------------------------
def from_yaml(files: list[Path], vars_files: list[str] | None = None) -> dict[str, Any]:
    raw = _raw()
    values: dict[str, Any] = {}
    for f in vars_files or []:
        values.update(yaml.safe_load(Path(f).read_text(encoding="utf-8-sig")) or {})
    found: list[tuple[str, dict[str, Any]]] = []
    for f in files:
        text = f.read_text(encoding="utf-8-sig")
        if "{%" in text:
            raise AsFilesError(f"{f}: it has Jinja blocks ({{% ... %}}); render it with dbt-jobs-as-code first and pass the result")
        # only names given in --vars-yml are filled in; other braces (a step's own Jinja) must be in quotes and stay
        text = JINJA.sub(lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), text)
        left = sorted(set(re.findall(r"^\s*[\w-]+:\s*\{\{\s*(\w+)\s*\}\}", text, re.M)))
        if left:
            raise AsFilesError(f"{f}: {', '.join(left)} have no value; pass the variables file with --vars-yml")
        try:
            doc = yaml.safe_load(text) or {}
        except yaml.YAMLError as exc:
            raise AsFilesError(f"{f}: not valid YAML ({exc})") from exc
        jobs = doc.get("jobs") if isinstance(doc, dict) else None
        if isinstance(jobs, dict):
            found += [(k, j) for k, j in jobs.items() if isinstance(j, dict)]
    if not found:
        raise AsFilesError(f"{', '.join(str(f) for f in files)}: no `jobs:` mapping")
    taken = {j["linked_id"] for _, j in found if isinstance(j.get("linked_id"), int)}
    n = 1
    for key, src in found:
        j = {k: v for k, v in src.items() if k not in ("linked_id", "custom_environment_variables")}
        if isinstance(src.get("linked_id"), int):
            j["id"] = src["linked_id"]
        else:
            while n in taken:
                n += 1
            j["id"], j["address"], n = n, key, n + 1
        j["name"] = src.get("name") or key
        j.setdefault("state", 1)
        cond = j.get("job_completion_trigger_condition")
        if isinstance(cond, dict):
            c = cond.get("condition") or cond
            c = {**c, "statuses": [STATUS_CODE.get(str(s).lower(), s) for s in c.get("statuses") or [10]]}
            j["job_completion_trigger_condition"] = {"condition": c}
        env = {k: {"job": v} for entry in src.get("custom_environment_variables") or [] if isinstance(entry, dict) for k, v in entry.items()}
        if env:
            raw["job_environment_variables"][str(j["id"])] = env
        if src.get("account_id"):
            raw["account"] = {"id": src["account_id"]}
        pid, eid = j.get("project_id"), j.get("environment_id")
        if pid is None or eid is None:
            raw["questions"].append(f"job {key}: the file gives no {'project_id' if pid is None else 'environment_id'}")
            pid, eid = j["project_id"], j["environment_id"] = pid or 0, eid or 0
        if pid not in {p["id"] for p in raw["projects"]}:
            raw["projects"].append({"id": pid, "name": f"project_{pid}"})
            raw["questions"].append(f"project {pid}: its name and repository are not in the files")
        if eid not in {e["id"] for e in raw["environments"]}:
            raw["environments"].append(_placeholder_env(eid, pid))
            raw["questions"].append(f"environment {eid} (project {pid}): its name, type, dbt version, connection, credentials and variables are not in the files")
        raw["jobs"].append(j)
    _name_targets(raw)
    raw["source"] = ", ".join(str(f) for f in files)
    return raw


def read(path: Path, var_files: list[str] | None = None, vars_yml: list[str] | None = None) -> dict[str, Any] | None:
    """The raw export when `path` holds jobs as code, else None (an Admin API export)."""
    if path.is_dir():
        if (path / "projects.json").is_file():
            return None
        if any(path.glob("*.tf")):
            return from_terraform(path, var_files)
        yamls = [f for f in sorted([*path.glob("*.yml"), *path.glob("*.yaml")]) if re.search(r"^jobs:", f.read_text(encoding="utf-8-sig"), re.M)]
        return from_yaml(yamls, vars_yml) if yamls else None
    if path.suffix == ".tf":
        return from_terraform(path.parent, var_files)
    if path.suffix in (".yml", ".yaml"):
        return from_yaml([path], vars_yml)
    if path.suffix == ".json":
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(doc, dict) and ("planned_values" in doc or isinstance(doc.get("values"), dict) and "root_module" in doc["values"]):
            return from_terraform_json(doc, str(path))
    return None
