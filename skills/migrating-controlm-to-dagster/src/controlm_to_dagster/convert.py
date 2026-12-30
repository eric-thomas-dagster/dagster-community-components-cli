"""Normalized Control-M model -> a Dagster project made of dagster-community-components registry components.

Output layout (`write_project`):

    pyproject.toml, .env.example, MIGRATION.md, migration_manifest.json
    src/<pkg>/definitions.py                  defs_with_automation_rules(__file__): applies the applicator's rules
    src/<pkg>/defs/<folder>/defs.yaml         one asset component per job, plus the folder's schedules
    src/<pkg>/defs/ctm_conditions/defs.yaml   conditions nothing in the export adds (external assets) + the
                                              AutomationConditionApplicatorComponent rules (cross-folder waits)
    src/<pkg>/defs/ctm_actions/defs.yaml      On-Do actions and notifications (EventAutomationComponent)
    src/<pkg>/defs/controlm_bridge/defs.yaml  plug-in jobs left in Control-M and ordered from Dagster

There is no generated Python step: what no component covers is a loud stub (a shell component that fails with
`CTM-CAVEAT: <reason>`) that keeps its place in the graph, and the report says what is missing.
"""

import copy
import json
import re
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import schedule as sch
from .model import Job, Model
from .variables import render

MIN_REGISTRY = "0.10.328"
DRY = "{{ env.CTM_DRY_RUN == '1' }}"
# notes that describe a faithful conversion (they do not make the job a caveat)
INFO_NOTES = ("runs on the Dagster code location", "ODATE variables", "%%", "runs the SAP job over RFC",
              "the watched path is rendered at run time", "transfer paths are rendered at run time",
              "source credentials are read at run time", "destination credentials are read at run time",
              "SQL script parameters", "On output pattern -> Set-To-OK", "exit codes ", "MinimalAge", "MaximalAge",
              "Control-M resources held through resource_gate", "runs on Control-M agent host", "daily partitions",
              "a rerun limit and no rerun action", "a Rerun action and no rerun limit", "every other run is skipped",
              "exit code triggers", "On ANY:", "file transfer")
SHELL_TYPES = ("command", "script", "embedded", "hdfs")
# every job type whose component has resource_gate: shell_command_asset / sql_asset (0.10.234), ssh_asset, wait_until_asset,
# object_store_copy_asset, spark_submit_asset (0.10.235), and sap_job_trigger_asset (0.10.236, SAP jobs exported as
# Automation API JSON: see _sap_job). The bridge has none (a bridged job runs in Control-M, which still enforces them).
GATE_TYPES = SHELL_TYPES + ("sql_script", "stored_procedure", "embedded_query", "filewatcher_create", "filewatcher_delete",
                            "file_transfer", "spark")
GATE_KEY = "ctm_resource_gate"
FIELDS = json.loads((Path(__file__).parent / "registry_fields.json").read_text(encoding="utf-8"))

# part of a plug-in's job type -> the library component that runs that kind of job without Control-M
PLUGIN_COMPONENTS = [
    ("databricks", "deferred_external_job with backend databricks"), ("dbt", "deferred_external_job with backend dbt_cloud, or dbt_command_asset for dbt Core"),
    ("snowflake", "deferred_external_job with backend snowflake, or sql_asset"), ("stepfunction", "deferred_external_job with backend step_functions"),
    ("glue", "deferred_external_job with backend glue_job"), ("batch", "deferred_external_job with backend aws_batch, or azure_batch_task_asset"),
    ("bigquery", "deferred_external_job with backend bigquery"), ("redshift", "deferred_external_job with backend redshift_data"),
    ("kubernetes", "deferred_external_job with backend kubernetes_job, or k8s_job_asset"), ("lambda", "lambda_invoke_asset"),
    ("informatica", "informatica_workspace or informatica_powercenter_workspace"), ("datafactory", "azure_data_factory"), ("adf", "azure_data_factory"),
    ("synapse", "azure_synapse"), ("dataflow", "google_dataflow"), ("dataproc", "dataproc_job_asset"), ("cloudfunction", "cloud_functions_invoke_asset"),
    ("fivetran", "fivetran_assets"), ("airbyte", "airbyte_assets"), ("talend", "talend_cloud_workspace"), ("tableau", "tableau_assets"),
    ("powerbi", "enriched_powerbi_workspace"), ("matillion", "matillion_run_asset"), ("qlik", "qlik_cloud_app_reload"), ("jenkins", "jenkins_integration"),
    ("airflow", "airflow_trigger_job"), ("uipath", "uipath_orchestrator_integration"), ("terraform", "terraform_asset"), ("webservice", "http_external_asset"),
]

_SMTP = OrderedDict([("smtp_host_env_var", "SMTP_HOST"), ("smtp_port_env_var", "SMTP_PORT"), ("smtp_user_env_var", "SMTP_USER"),
                     ("smtp_password_env_var", "SMTP_PASSWORD"), ("from_addr", "{{ env.CTM_MAIL_FROM or 'dagster@localhost' }}")])

CONVERTED, CAVEAT, STUB, BRIDGED, REMOVED, MANUAL = "converted", "converted with caveats", "stub", "bridged", "removed", "converted (manual)"


def slug(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "_", str(s)).strip("_").lower()
    return ("j_" + s) if (not s or s[0].isdigit()) else s


def jinja_safe(s):
    """Dagster renders component strings through Jinja when the YAML loads; keep shell text such as `${#a}` literal."""
    if isinstance(s, str) and re.search(r"\{\{|\{%|\{#", s):
        return "{% raw %}" + s + "{% endraw %}"
    return s


@dataclass
class Item:
    kind: str                 # job | folder | schedule | condition | resource | calendar | action
    source: str
    artifact: str = ""
    component: str = ""
    status: str = CONVERTED
    notes: list = field(default_factory=list)
    folder: str = ""
    job_type: str = ""

    @property
    def classification(self):
        return {CONVERTED: "MECH", MANUAL: "MECH", REMOVED: "MECH", CAVEAT: "JUDG", BRIDGED: "JUDG"}.get(self.status, "NONE")


@dataclass
class Result:
    files: dict = field(default_factory=dict)
    items: list = field(default_factory=list)
    gaps: list = field(default_factory=list)          # (component, field-or-feature, why) seen on this export
    needs_input: list = field(default_factory=list)
    pools: dict = field(default_factory=dict)          # pool -> limit text
    gate: dict = field(default_factory=dict)           # resource_gate counter -> largest quantity one job asks for
    options: dict = field(default_factory=dict)        # converter options the report mentions
    env: dict = field(default_factory=dict)            # env var -> what it is
    warnings: list = field(default_factory=list)


class _Doc:
    def __init__(self, typ, attrs, comment=""):
        self.typ, self.attrs, self.comment = typ, attrs, comment


def _yaml_docs(docs) -> str:
    import yaml

    class _D(yaml.SafeDumper):
        pass

    _D.add_representer(OrderedDict, lambda d, data: d.represent_dict(data.items()))
    out = []
    for d in docs:
        body = yaml.dump({"type": d.typ, "attributes": d.attrs}, Dumper=_D, sort_keys=False, allow_unicode=True, width=1000)
        out.append(("".join(f"# {ln}\n" for ln in d.comment.splitlines()) if d.comment else "") + body)
    return "---\n".join(out)


class Converter:
    def __init__(self, model: Model, *, pkg="ctm_migrated", timezone="UTC", new_day="0000", partition_start="2026-01-01", run_as="none",
                 remote="none", partitions="none", resource_gate=True):
        self.m, self.pkg, self.tz, self.new_day, self.partition_start = model, pkg, timezone, new_day, partition_start
        self.run_as = run_as
        self.remote = remote                 # ssh: shell jobs with an agent host run there through ssh_asset (opt-in)
        self.partitions = partitions         # daily: scheduled runs are daily-partitioned (ODATE = partition key; opt-in)
        self.resource_gate = resource_gate   # resources a pool cannot express -> resource_gate (every component that has it)
        self.gated = set()                   # resource names held through the gate
        self.gate_counters = OrderedDict()   # counter -> largest quantity one job asks for
        self.part_tz = {}                    # partitioned asset -> its partition time zone
        self.gate_for = {}                   # job key -> its resource_gate attribute
        self.sap_profiles = OrderedDict()   # Control-M SAP connection profile -> resource key
        self.r = Result(warnings=list(model.warnings))
        self.r.options = {"partitions": partitions, "host_mode": "ssh" if remote == "ssh" else ("sudo" if run_as == "sudo" else "none")}
        self.asset = {}            # job key -> asset name (None for removed dummies)
        self.items = {}            # job key -> Item
        self.deps = defaultdict(list)       # job key -> [(upstream job key, condition, date)]
        self.ext_deps = defaultdict(list)   # job key -> [(external asset key, condition, date)]
        self.run_alone = set()               # (started job key, trigger job key): the action names one job, so nothing after it is ordered
        self.fail_paths = defaultdict(list)  # job key -> [(trigger job key, status, what)]
        self.docs = defaultdict(list)       # file -> [_Doc]
        self.rules = []                      # applicator rules
        self.automations = []                # EventAutomation docs
        self.bridge_jobs = []
        self.externals = OrderedDict()       # external asset key -> description
        self.mode = {}                       # job key -> scheduled | automation | manual | cyclic | event | removed
        self.attrs_by_asset = {}
        self.n_cyclic = defaultdict(int)     # asset -> cyclic schedules written
        self.first_step = {}                 # job key -> attributes of its first asset, when it became several (transfers)
        self._bucket = {}
        self.also_fail = defaultdict(list)   # job key -> [(trigger job key, what)]: runs after the adder ends OK (deps) or NOTOK (event)
        self.any_of = set()                  # job keys whose one condition several jobs add: any of them is enough
        self.folder_job = {}                 # folder -> the job names of its schedules
        self.late = []                       # (job, what, seconds, destination, message): run-time notifications
        self.gates = defaultdict(list)       # job key -> time-gate asset names             # asset name -> its component attributes (to add time gates)

    # ---------------------------------------------------------------------------------------------------- helpers
    def gap(self, component, feature, why):
        g = (component, feature, why)
        if g not in self.r.gaps:
            self.r.gaps.append(g)

    def put(self, item: Item, typ: str, attrs: dict, out: list, comment=""):
        """Keep only the attributes the installed registry has; every dropped attribute is a named caveat + gap."""
        known = set(FIELDS.get(typ, []))
        clean = OrderedDict()
        for k, v in attrs.items():
            if v is None or v == [] or v == {}:
                continue
            if known and k not in known:
                why = {"run_window": "the Control-M time window (FromTime/ToTime) or weekday gate is not enforced on this step",
                       "template_vars": "%%ODATE-style variables cannot be rendered at run time",
                       "retry_policy_max_retries": "the Control-M rerun limit is not applied",
                       "pool": "the Control-M resource is not enforced",
                       "freshness_cron": "the late-end notification is not converted",
                       "dry_run": "the dry-run switch is not available (gate refuses to run it)"}.get(k, f"{k} is dropped")
                item.notes.append(f"{typ} has no `{k}` field: {why}")
                self.gap(typ, k, why)
                if k == "template_vars":
                    item.status = STUB if item.status != STUB else item.status
                elif item.status == CONVERTED:
                    item.status = CAVEAT
                continue
            clean[k] = v
        out.append(_Doc(f"dagster_community_components.{typ}", clean, comment))
        name = clean.get("asset_name") or clean.get("asset_key")
        if name:
            self.attrs_by_asset[name] = clean
        return clean

    def job_tz(self, job):
        tz, note = sch.iana(job.timezone, self.tz)
        return tz, note

    # ---------------------------------------------------------------------------------------------------- graph
    def build_graph(self):
        producers = defaultdict(list)       # condition name -> [job key] (added on OK)
        fail_producers = defaultdict(list)  # condition name -> [(job key, status)]
        for j in self.m.jobs:
            for c in j.add_events:
                producers[c.name].append(j.key)
            for st in j.on:
                for a in st.actions:
                    if a.kind == "add_cond" and a.fields.get("Event"):
                        if st.status in ("OK", "ANY"):
                            producers[a.fields["Event"]].append(j.key)
                        if st.status != "OK":
                            fail_producers[a.fields["Event"]].append((j.key, st.status or st.output or "status"))
        by_name = {}
        for j in self.m.jobs:
            by_name.setdefault((j.folder, j.name), j)
        for j in self.m.jobs:
            for up in j.flow_up:
                self.deps[j.key].append((up.key, f"Flow {up.name} -> {j.name}", "ODAT"))
            direct = {u.name for u in j.flow_up}
            for prev in j.flow_after:
                if prev in direct:
                    continue
                f, n = (prev.split(":", 1) if ":" in prev else (j.folder, prev))
                up = by_name.get((f, n))
                if up:
                    self.deps[j.key].append((up.key, f"Flow {n} -> {j.name}", "ODAT"))
            for c in j.wait_for:
                ups = list(dict.fromkeys(k for k in producers.get(c.name, []) if k != j.key))
                for k, st in fail_producers.get(c.name, []):
                    if k in ups and k != j.key:
                        self.also_fail[j.key].append((k, f"condition {c.name}"))
                if ups:
                    for k in ups:
                        self.deps[j.key].append((k, c.name, c.date))
                    if len(ups) > 1 and len(j.wait_for) == 1 and not j.flow_after:
                        self.any_of.add(j.key)
                        self.items_note(j, f"condition {c.name!r} is added by {len(ups)} jobs ({', '.join(ups)}): any one of them starts it, as in Control-M")
                    elif len(ups) > 1:
                        self.items_note(j, f"condition {c.name!r} is added by {len(ups)} jobs ({', '.join(ups)}); Control-M needs any one, Dagster waits for all")
                elif c.name in fail_producers:
                    for k, st in fail_producers[c.name]:
                        self.fail_paths[j.key].append((k, st, f"condition {c.name}"))
                else:
                    key = f"ctm_condition/{slug(c.name)}"
                    self.externals[key] = f"Control-M condition {c.name} (no job in the export adds it)"
                    self.ext_deps[j.key].append((key, c.name, c.date))
        for j in self.m.jobs:
            for st in j.on:
                for a in st.actions:
                    if a.kind != "run":
                        continue
                    folder, jobname = a.fields.get("Folder", ""), a.fields.get("Job", "")
                    targets = [t for t in self.m.jobs if t.folder == folder and (not jobname or t.name == jobname)]
                    if not targets:
                        self.items_note(j, f"{a.fields.get('_type')} orders {folder}/{jobname or '*'}, which is not in the export (not converted)")
                    for t in targets:
                        if not jobname and self._in_folder_dep(t, targets):
                            continue            # forcing a folder: start from its first jobs, the rest follow by dependency
                        if jobname:
                            self.run_alone.add((t.key, j.key))
                        self.fail_paths[t.key].append((j.key, st.status or st.output or "status", f"{a.fields.get('_type')} of {j.name}"))

    def break_loops(self):
        """Conditions and Flow may form a circle (a chain that starts itself again); an asset graph cannot. The wait that
        closes the circle is dropped, so one run is one lap."""
        down = defaultdict(list)
        for k, ups in self.deps.items():
            for up, _, _ in ups:
                down[up].append(k)
        keys = [j.key for j in self.m.jobs]
        state, by_key = {}, {j.key: j for j in self.m.jobs}
        for root in sorted(keys, key=lambda k: (bool(self.deps.get(k)), keys.index(k))):
            if state.get(root):
                continue
            stack = [(root, iter(list(down[root])))]
            state[root] = 1
            while stack:
                k, it = stack[-1]
                nxt = next(it, None)
                if nxt is None:
                    state[k] = 2
                    stack.pop()
                elif state.get(nxt) == 1:
                    self.deps[nxt] = [d for d in self.deps[nxt] if d[0] != k]
                    self.items_note(by_key[nxt], f"{k} starts this job again when it ends, which closes a loop: that wait is dropped, so one run is one lap "
                                                 "and the next lap starts with the schedule, not when the last one ends")
                    self.items[nxt].status = CAVEAT
                elif not state.get(nxt):
                    state[nxt] = 1
                    stack.append((nxt, iter(list(down[nxt]))))

    def _in_folder_dep(self, t, others):
        keys = {o.key for o in others}
        return any(k in keys for k, _, _ in self.deps.get(t.key, []))

    def items_note(self, job, note):
        self.items.setdefault(job.key, Item("job", job.key, folder=job.folder, job_type=job.raw_type)).notes.append(note)

    def resolve_dummies(self):
        """Dummy jobs are join points: no asset; jobs after a dummy depend on the jobs before it."""
        for j in self.m.jobs:
            if j.type == "dummy" or j.run_as_dummy:
                self.asset[j.key] = None
        changed = True
        while changed:
            changed = False
            for k, ups in list(self.deps.items()):
                new = []
                for up, cond, date in ups:
                    if up in self.asset and self.asset[up] is None:
                        new.extend((u2, f"{cond} (via Dummy {up})", d2) for u2, _, d2 in self.deps.get(up, []))
                        for e in self.ext_deps.get(up, []):
                            if e not in self.ext_deps[k]:
                                self.ext_deps[k].append(e)
                        changed = True
                    else:
                        new.append((up, cond, date))
                self.deps[k] = new

    # ---------------------------------------------------------------------------------------------------- jobs
    def name_assets(self):
        same = defaultdict(int)
        for j in self.m.jobs:
            same[f"{slug(j.folder)}__{slug(j.name)}"] += 1
        seen = set()
        for j in self.m.jobs:
            if j.key in self.asset:
                continue
            base = f"{slug(j.folder)}__{slug(j.name)}"
            if same[base] > 1:               # every one of them uses its whole path, so no name depends on the file's order
                base = f"{slug('_'.join(j.path))}__{slug(j.name)}"
            name, n = base, 1
            while name in seen:
                n += 1
                name = f"{base}_{n}"
            seen.add(name)
            self.asset[j.key] = name

    def upstream_assets(self, j):
        ups = []
        for k, _, _ in self.deps.get(j.key, []):
            a = self.asset.get(k)
            if a and a not in ups:
                ups.append(a)
        for key, _, _ in self.ext_deps.get(j.key, []):
            if key not in ups:
                ups.append(key)
        return ups

    def convert_job(self, j: Job, out: list):
        it = self.items.setdefault(j.key, Item("job", j.key, folder=j.folder, job_type=j.raw_type))
        it.folder, it.job_type = j.folder, j.raw_type
        if self.asset.get(j.key) is None:
            it.status, it.artifact = REMOVED, "(none: Dummy job removed; the jobs after it depend on the jobs before it)"
            if j.run_as_dummy and j.type != "dummy":
                it.notes.append("RunAsDummy is set: the job is neutralised in Control-M, so it is removed here too; convert it when it is re-enabled")
            if j.add_events and not self.deps.get(j.key) and not self.ext_deps.get(j.key):
                it.notes.append("a Dummy with no predecessor that only adds conditions: the jobs waiting for them now start with their own schedule")
            return
        name = self.asset[j.key]
        it.artifact = f"asset {name}"
        tz, tz_note = self.job_tz(j)
        if tz_note:
            it.notes.append(tz_note)
        if (j.host or j.run_as) and j.type != "plugin" and not self._ssh(j) and not (self.run_as == "sudo" and j.run_as and j.type in SHELL_TYPES):
            it.notes.append(f"runs on the Dagster code location as its user, not on Control-M agent host {j.host or '?'} as {j.run_as or '?'} "
                            "(convert with --run-as sudo to run shell jobs as the Run-As user through sudo, or --remote ssh to run shell jobs "
                            "with an agent host on that host through ssh_asset)")
        common = OrderedDict()
        common["group_name"] = slug("__".join(j.path))
        desc = (j.description + " " if j.description else "") + f"[Control-M: {'/'.join(j.path)}/{j.name}, {j.raw_type}]"
        common["description"] = desc
        common["deps"] = self.upstream_assets(j) or None
        tags = OrderedDict([("controlm_folder", slug(j.folder)), ("controlm_job", slug(j.name)[:63])])
        if j.application:
            tags["controlm_application"] = slug(j.application)[:63]
        if j.sub_application:
            tags["controlm_sub_application"] = slug(j.sub_application)[:63]
        common["asset_tags"] = tags
        common["kinds"] = ["controlm"]
        pool = self.resources_for(j, it)
        if pool:
            common["pool"] = pool
        if self.gate_for.get(j.key):
            common["resource_gate"] = self.gate_for[j.key]
        retry = self.retry_for(j, it)
        common.update(retry)
        keep = str((j.raw or {}).get("DaysKeepActive") or (j.raw or {}).get("MAXWAIT") or "0")
        if keep.lstrip("0"):
            it.notes.append(f"days kept waiting {keep} (MAXWAIT / DaysKeepActive): Control-M drops the order after that; a wait here does not expire")
        window = self.window_for(j, tz, it)
        common.update(window)
        fresh = self.freshness_for(j, it)
        common.update(fresh)
        common["dry_run"] = DRY

        handler = {
            "command": self.c_shell, "script": self.c_shell, "embedded": self.c_shell, "hdfs": self.c_shell,
            "filewatcher_create": self.c_watch, "filewatcher_delete": self.c_watch,
            "sql_script": self.c_sql, "stored_procedure": self.c_sql, "embedded_query": self.c_sql,
            "file_transfer": self.c_transfer, "spark": self.c_spark, "plugin": self.c_plugin,
        }.get(j.type)
        if handler is None:
            self.stub(j, it, common, out, f"job type {j.raw_type!r} is not recognised")
        else:
            handler(j, it, common, out)
        self.on_do(j, it, name)

    # -- shell -----------------------------------------------------------------------------------------------
    def shell_text(self, j, it):
        f = j.fields
        if j.source == "xml":
            if j.type == "command":
                return f.get("CMDLINE", ""), None
            if j.type == "embedded":
                return None, f.get("INSTREAM", "")
            path = (f.get("MEMLIB", "").rstrip("/") + "/" if f.get("MEMLIB") else "") + f.get("MEMNAME", "")
            parms = [j.variables[k] for k in sorted((k for k in j.variables if re.match(r"^PARM\d+$", k)), key=lambda x: int(x[4:]))]
            return " ".join([path] + [_q(p) for p in parms]), None
        if j.type == "command":
            cmd = f.get("Command", "")
        elif j.type == "script":
            path = (str(f.get("FilePath", "")).rstrip("/\\") + "/" if f.get("FilePath") else "") + str(f.get("FileName", ""))
            args = f.get("Arguments", []) or []
            cmd = " ".join([path] + [_q(str(a)) for a in args])
        elif j.type == "hdfs":
            cmds = []
            for c in f.get("Commands", []) or []:
                for k, v in c.items():
                    cmds.append(f"hdfs dfs -{k} {v}")
            where = f"agent host {j.host}" if self._ssh(j) else "the code location"
            it.notes.append(f"HDFS commands run through the `hdfs dfs` CLI on {where} (needs the Hadoop client and its config)")
            return " && ".join(cmds), None
        else:
            script = str(f.get("Script", "")).replace("\\n", "\n")
            return None, script
        pre, post = f.get("PreCommand"), f.get("PostCommand")
        if pre or post:
            it.notes.append("PreCommand / PostCommand run in the same shell before / after the command; the job's status is the command's")
            cmd = "\n".join(x for x in [str(pre) if pre else "", cmd, "rc=$?" if post else "", str(post) if post else "", "exit $rc" if post else ""] if x)
        return cmd, None

    def _ssh(self, j):
        """--remote ssh: a shell job with a Control-M agent host runs on that host through ssh_asset."""
        return self.remote == "ssh" and bool(j.host) and j.type in SHELL_TYPES

    def c_ssh(self, j, it, common, out):
        """Shell job on agent host j.host as Run-As user j.run_as -> SSHAssetComponent (ssh_asset, 0.10.234 fields:
        template_vars, run_window*, pool, dry_run, success_exit_codes). Connection settings are env var names only."""
        cmd, script = self.shell_text(j, it)
        text = script if script is not None else cmd
        r = render(text, j, shell=True)
        if r.unresolved:
            return self.stub(j, it, common, out, f"variables with no Dagster equivalent: {', '.join(sorted(set(r.unresolved)))}", source_text=text)
        for ev, src in r.env.items():
            self.r.env[ev] = f"value of Control-M variable %%{src} (read by the remote shell on the agent host; the step fails if it is unset there)"
            it.notes.append(f"%%{src} is read from env var {ev} by the shell on agent host {j.host} (unset there: the step fails)")
        it.notes.extend(r.notes)
        if r.odate:
            it.notes.append("ODATE variables use the run's logical date (the schedule tick in the schedule's time zone); a manual run takes today, a run after midnight the new day")
        if script is not None:
            interp, body = _interpreter(script, j.fields.get("FileName") or j.fields.get("SCRIPT_FILE_NAME") or "")
            body = r.text if body is None else render(body, j, shell=True).text
            command = f"{interp or 'sh'} <<'CTM_EOF'\n{body.rstrip(chr(10))}\nCTM_EOF"
            it.component = "SSHAssetComponent (script)"
        else:
            command = r.text
            it.component = "SSHAssetComponent"
        host, user = re.sub(r"[^A-Za-z0-9]", "_", j.host).upper(), re.sub(r"[^A-Za-z0-9]", "_", j.run_as or "default").upper()
        attrs = OrderedDict([("asset_name", self.asset[j.key]), ("commands", [jinja_safe(command)]),
                             ("host_env_var", f"CTM_SSH_HOST_{host}"), ("username_env_var", f"CTM_SSH_USER_{user}"),
                             ("private_key_path_env_var", f"CTM_SSH_KEY_PATH_{user}"), ("known_hosts_check", True),
                             ("timeout_seconds", 86400)])
        if r.template:
            attrs["template_vars"] = True
        self.r.env[f"CTM_SSH_HOST_{host}"] = f"host name of Control-M agent {j.host} (ssh_asset)"
        self.r.env[f"CTM_SSH_USER_{user}"] = f"SSH login for Control-M Run-As user {j.run_as or '(none: the agent default)'}"
        self.r.env[f"CTM_SSH_KEY_PATH_{user}"] = f"path to the SSH private key of that login on the code location"
        it.notes.append(f"runs on Control-M agent host {j.host} as {j.run_as or 'the SSH login'} over SSH (ssh_asset, --remote ssh): host, login and key "
                        f"path come from env vars CTM_SSH_HOST_{host} / CTM_SSH_USER_{user} / CTM_SSH_KEY_PATH_{user}; the host key must be in the "
                        "code location's known_hosts (known_hosts_check); each command times out after 24 h")
        attrs.update(common)
        attrs.update(self.exit_handling(j, it))
        self.put(it, "SSHAssetComponent", attrs, out)
        self.finish(it)

    def c_shell(self, j, it, common, out):
        if self._ssh(j):
            return self.c_ssh(j, it, common, out)
        cmd, script = self.shell_text(j, it)
        attrs = OrderedDict([("asset_name", self.asset[j.key])])
        text = script if script is not None else cmd
        r = render(text, j, shell=True)
        if r.unresolved:
            return self.stub(j, it, common, out, f"variables with no Dagster equivalent: {', '.join(sorted(set(r.unresolved)))}", source_text=text)
        for ev, src in r.env.items():
            self.r.env[ev] = f"value of Control-M variable %%{src} (read at run time; the step fails if it is unset)"
            it.notes.append(f"%%{src} is read from env var {ev} at run time (unset: the step fails)")
        it.notes.extend(r.notes)
        if r.odate:
            it.notes.append("ODATE variables use the run's logical date (the schedule tick in the schedule's time zone); a manual run takes today, a run after midnight the new day")
        if script is not None:
            interp, body = _interpreter(script, j.fields.get("FileName") or j.fields.get("SCRIPT_FILE_NAME") or "")
            attrs["script"] = jinja_safe(r.text if body is None else render(body, j, shell=True).text)
            if interp:
                attrs["interpreter"] = interp
            it.component = "ShellCommandAssetComponent (script)"
        else:
            attrs["command"] = jinja_safe(r.text)
            it.component = "ShellCommandAssetComponent"
        if r.template:
            attrs["template_vars"] = True
        if self.run_as == "sudo" and j.run_as:
            attrs["run_as_user"] = j.run_as
            it.notes.append(f"runs as OS user {j.run_as} through `sudo -n -u` (run_as_user: sudoers must allow it without a password; POSIX only)"
                            + (f"; on the code location, not on agent host {j.host}" if j.host else ""))
        attrs.update(common)
        attrs.update(self.exit_handling(j, it))
        self.put(it, "ShellCommandAssetComponent", attrs, out)
        self.finish(it)

    def exit_handling(self, j, it):
        extra = OrderedDict()
        codes, patterns_fail, patterns_ok = [], [], []
        for st in j.on:
            kinds = {a.kind for a in st.actions}
            if "set_ok" in kinds:
                if st.status == "NOTOK":
                    extra["continue_on_failure"] = True
                    extra["failure_check"] = "warn"
                    it.notes.append("On NOTOK Set-To-OK: the asset still materializes after a failure (continue_on_failure) and a WARN asset check records it")
                elif _codes(st.status):
                    codes.extend(_codes(st.status))
                elif st.output:
                    patterns_ok.append(_glob_to_re(st.output))
                elif st.status:
                    it.notes.append(f"On {st.status} Set-To-OK is not converted")
                    it.status = CAVEAT
            if "set_notok" in kinds:
                if st.output:
                    patterns_fail.append(_glob_to_re(st.output))
                elif st.status == "OK":
                    it.notes.append("On OK Set-To-NOTOK is not converted (the job always fails in Control-M?)")
                    it.status = CAVEAT
        if codes:
            extra["success_exit_codes"] = sorted(set(codes))
            shown = sorted(set(codes)) if len(set(codes)) < 12 else f"{min(codes)}-{max(codes)}"
            it.notes.append(f"exit codes {shown} are a success (On <code> Set-To-OK)")
        if patterns_ok:
            extra["succeed_on_output_pattern"] = "|".join(patterns_ok)
            it.notes.append("On output pattern -> Set-To-OK: succeed_on_output_pattern (a match makes a nonzero exit a success)")
        until = self.until(j)
        if until:
            # a job that repeats until its output says it is done: one start that tries again
            patterns_fail = [r"(?s)\A(?!.*(?:" + until + "))"]
            extra["retry_policy_max_retries"], extra["retry_policy_delay_seconds"] = self._until_tries(j)
            it.notes.append(f"repeats until its output shows {until!r}: one start that fails while the text is missing and tries again "
                            f"{extra['retry_policy_max_retries']} times, {extra['retry_policy_delay_seconds']} s apart; after the last try it fails")
        if patterns_fail:
            extra["fail_on_output_pattern"] = "|".join(patterns_fail)
            it.notes.append("On output pattern -> Set-To-NOTOK: fail_on_output_pattern")
        return extra

    def until(self, j):
        """The output text that ends a cyclic job (`StopCyclicRun`), as a regular expression; "" when there is none."""
        if not j.cyclic or j.type not in SHELL_TYPES or self._ssh(j):
            return ""
        return "|".join(_glob_to_re(st.output).removeprefix(".*").removesuffix(".*") for st in j.on if st.output and any(a.kind == "stop_cyclic" for a in st.actions))

    def _until_tries(self, j):
        c = j.cyclic
        every = int(c["every"]) if str(c.get("every", "")).isdigit() else 5
        secs = every * {"h": 3600, "d": 86400}.get(str(c.get("units", "Minutes")).lower()[:1], 60)
        times = str(c.get("times", "0"))
        if times.isdigit() and int(times) > 0:
            return max(int(times) - 1, 1), secs
        fh, fm = sch.hhmm(j.when.from_time, self.new_day)
        th, tm = sch.hhmm(j.when.to_time) if j.when.to_time and j.when.to_time != ">" else (24, 0)
        span = ((th * 60 + tm) - (fh * 60 + fm)) * 60
        return max((span if span > 0 else span + 86400) // secs, 1), secs

    # -- stubs ------------------------------------------------------------------------------------------------
    def stub(self, j, it, common, out, reason, source_text=None):
        it.status = STUB
        it.component = "ShellCommandAssetComponent (loud stub)"
        msg = f"CTM-CAVEAT: {reason}"
        it.notes.append(f"stub: {reason}")
        attrs = OrderedDict([("asset_name", self.asset[j.key]),
                             ("command", "echo " + _q(msg) + " >&2; exit 1")])
        attrs.update({k: v for k, v in common.items() if k not in ("dry_run", "resource_gate")})
        attrs["description"] = (common.get("description", "") + f" STUB ({reason}). Source: " + (source_text or json.dumps(j.raw, default=str))[:1500])
        self.put(it, "ShellCommandAssetComponent", attrs, out)

    # -- file watcher -----------------------------------------------------------------------------------------
    def c_watch(self, j, it, common, out):
        f = j.fields
        if j.source == "xml":
            parts = f.get("CMDLINE", "").split()
            path = parts[1] if len(parts) > 1 else ""
            fields = {"Path": path}
            it.notes.append("ctmfw command line: only the path and mode are read; check its size, interval and iteration arguments")
        else:
            fields = f
        r = render(str(fields.get("Path", "")), j, shell=False)
        if r.unresolved:
            return self.stub(j, it, common, out, f"file watcher path {fields.get('Path')!r} uses variables with no equivalent: {r.unresolved}")
        attrs = OrderedDict([("asset_name", self.asset[j.key])])
        if r.template:
            attrs["template_vars"] = True
            it.notes.append("the watched path is rendered at run time (template_vars): ODATE is the run's logical date")
        if j.type == "filewatcher_create":
            attrs["condition"] = "file_exists"
            attrs["file_pattern"] = r.text
            size = _size(fields.get("MinimumSize", ""))
            if size:
                attrs["minimum_size"] = size
            it.component = "WaitUntilAssetComponent (file_exists)"
        else:
            attrs["condition"] = "shell_exit_zero"
            attrs["command"] = f"! ls {r.text} >/dev/null 2>&1"
            it.component = "WaitUntilAssetComponent (shell_exit_zero: file gone)"
        interval = str(fields.get("SearchInterval", "") or "")
        attrs["poll_seconds"] = int(interval) if interval.isdigit() else 60
        limit = str(fields.get("TimeLimit", "") or "")
        if limit.isdigit() and int(limit) > 0:
            attrs["timeout_seconds"] = int(limit) * 60
        else:
            attrs["timeout_seconds"] = 86400
            it.notes.append("no TimeLimit: waits up to 24 h (Control-M waits until the job leaves Active Jobs)")
        for k, field_name in (("MinimalAge", "min_age_seconds"), ("MaximalAge", "max_age_seconds")):
            if fields.get(k):
                secs = _age_seconds(str(fields[k]))
                if secs is None:
                    it.notes.append(f"file watcher {k}={fields[k]!r} could not be read (expected forms like 3Min, 2H, 1D): not enforced")
                    it.status = CAVEAT
                elif j.type == "filewatcher_create":
                    attrs[field_name] = secs
                    it.notes.append(f"{k} {fields[k]} -> {field_name}: {secs}")
        for k in ("StartTime", "StopTime"):
            if fields.get(k):
                it.notes.append(f"file watcher {k}={fields[k]!r} is not enforced")
                self.gap("WaitUntilAssetComponent", f"file_exists {k}", f"Control-M file watcher {k}")
                it.status = CAVEAT
        it.notes.append("the watcher holds a run slot while it waits (it is a step of the scheduled run, as in Control-M); "
                        "an event-driven alternative is filesystem_monitor (a sensor), which starts a run per file instead")
        attrs.update(common)
        self.put(it, "WaitUntilAssetComponent", attrs, out)
        self.finish(it)

    # -- SQL ----------------------------------------------------------------------------------------------------
    def c_sql(self, j, it, common, out):
        f = j.fields
        prof = f.get("ConnectionProfile", "")
        env = "CTM_CONN_" + re.sub(r"[^A-Za-z0-9]", "_", prof or "DEFAULT").upper()
        ptype = self.m.profiles.get(prof).type if prof in self.m.profiles else "not in the export"
        self.r.env[env] = f"SQLAlchemy URL for Control-M connection profile {prof or '?'} ({ptype})"
        attrs = OrderedDict([("asset_key", self.asset[j.key]), ("connection_string_env_var", env)])
        if j.type == "sql_script":
            path = render(str(f.get("SQLScript", "")), j, shell=False)
            if path.unresolved or path.template:
                return self.stub(j, it, common, out, f"SQL script path {f.get('SQLScript')!r} needs run-time variables (sql_asset's sql_file has no template_vars)")
            attrs["sql_file"] = path.text
            attrs["split_statements"] = True
            it.notes.append(f"the SQL script is read from {path.text} on the code location (Control-M reads it on the agent); copy it into the project")
            it.component = "SqlAssetComponent (sql_file)"
        elif j.type == "embedded_query":
            q = render(str(f.get("Query", f.get("SQLQuery", ""))), j, shell=False)
            if q.unresolved:
                return self.stub(j, it, common, out, f"query uses variables with no equivalent: {q.unresolved}")
            attrs["sql"] = jinja_safe(q.text)
            if q.template:
                attrs["template_vars"] = True
            it.component = "SqlAssetComponent (sql)"
        else:
            proc = f.get("StoredProcedure") or f.get("Procedure") or f.get("SPName") or ""
            schema = f.get("Schema", "")
            params = f.get("Parameters", []) or []
            names = [list(p.keys())[0] for p in params if isinstance(p, dict) and p]
            attrs["sql"] = f"CALL {schema + '.' if schema else ''}{proc}({', '.join(':' + slug(n) for n in names)})"
            if names:
                attrs["parameters"] = {slug(n): str(list(p.values())[0]) for n, p in zip(names, params)}
                attrs["named_parameters"] = True
            it.notes.append("stored procedure: written as CALL with named parameters; the CALL syntax and OUT parameters differ by database (verify)")
            it.status = CAVEAT
            it.component = "SqlAssetComponent (CALL)"
        if f.get("Parameters") and j.type == "sql_script":
            sv = OrderedDict()
            for p_ in f["Parameters"]:
                for k, v in (p_.items() if isinstance(p_, dict) else []):
                    rv = render(str(v), j, shell=False)
                    if rv.unresolved:
                        return self.stub(j, it, common, out, f"SQL script parameter {k} uses variables with no equivalent: {rv.unresolved}")
                    if rv.template:
                        attrs["template_vars"] = True
                    sv[k] = rv.text
            attrs["script_variables"] = dict(sv)
            it.notes.append(f"SQL script parameters {list(sv)} are substituted into the script text (script_variables: `&name` / `${{name}}`)")
        if str(f.get("Autocommit", "")).upper() in ("Y", "YES", "TRUE"):
            attrs["autocommit"] = True
        if str(f.get("OutputSQLOutput", "")).upper() in ("Y", "YES", "TRUE"):
            attrs["fetch_last_statement_rows"] = True
        attrs.update(common)
        self.put(it, "SqlAssetComponent", attrs, out)
        self.finish(it)

    # -- file transfer -----------------------------------------------------------------------------------------
    def _url(self, prof_name, path, it, side, host=None):
        """-> (url, credential env vars and options, reason it cannot be written)"""
        p = self.m.profiles.get(prof_name)
        envp = "CTM_CP_" + re.sub(r"[^A-Za-z0-9]", "_", prof_name or side).upper()
        if p is None and host is None:
            return None, None, f"connection profile {prof_name!r} is not in the export"
        if p is None:                                    # DEFTABLE: the job names its two hosts itself
            if host.strip("<>").lower() in ("", "local", "localhost"):
                return path, None, None
            t = ":sftp"
            it.notes.append(f"{side} host {host}: the protocol is in connection profile {prof_name!r}, which the export does not hold; SFTP is assumed")
            it.status = CAVEAT
        else:
            t, host = p.type.lower(), p.fields.get("HostName") or p.fields.get("Host") or ""
        if t.endswith(":local"):
            return path, None, None

        def creds(pairs):
            opts = OrderedDict()
            for key, suffix, what in pairs:
                self.r.env[f"{envp}_{suffix}"] = f"{what} for connection profile {prof_name}"
                opts[key] = f"{envp}_{suffix}"
            it.notes.append(f"{side} credentials are read at run time from {' / '.join(opts.values())} (*_storage_options_env_vars)")
            return opts

        if t.endswith((":sftp", ":ftp", ":ftps")):
            scheme = "sftp" if t.endswith(":sftp") else "ftp"
            opts = creds([("username", "USER", "user"), ("password", "PASSWORD", "password")])
            port = str((p.fields.get("Port") if p else "") or "")
            if port.isdigit():
                opts["port"] = int(port)
            if not path.startswith("/"):
                it.notes.append(f"{side} path {path!r} is relative to the login folder in Control-M; here it starts at the root: put the login folder in front of it")
                it.status = CAVEAT
            if t.endswith(":ftps"):
                it.notes.append(f"{side}: FTPS profile; ftp:// copies without TLS: check it before you use it")
                it.status = CAVEAT
            return f"{scheme}://{host}{'' if path.startswith('/') else '/'}{path}", opts, None
        cloud = ("s3", "BucketName", (("key", "KEY", "access key id"), ("secret", "SECRET", "secret access key"))) if (":s3" in t or "amazon" in t) else \
            ("az", "ContainerName", (("account_name", "ACCOUNT", "storage account"), ("account_key", "KEY", "storage account key"))) if "azure" in t else \
            ("gs", "BucketName", (("token", "TOKEN", "service account key file"),)) if (":gcs" in t or "google" in t) else None
        if cloud:
            bucket = p.fields.get(cloud[1]) or p.fields.get("Bucket") or p.fields.get("Container") or self._bucket.get(side, "")
            full = "/".join(x for x in (bucket.strip("/"), path.strip("/")) if x)
            if not bucket:
                it.notes.append(f"{side}: no {cloud[1]} in the export, so the first part of {path!r} is read as the bucket")
                it.status = CAVEAT
            return f"{cloud[0]}://{full}", creds(cloud[2]), None
        return None, None, f"connection profile type {p.type!r} is not converted"

    def c_transfer(self, j, it, common, out):
        """One asset per transfer entry, in entry order: `<asset>__1`, `__2` ... and the job's own asset last."""
        f = j.fields
        transfers = f.get("FileTransfers", []) or []
        if not transfers:
            return self.stub(j, it, common, out, "a file transfer with no FileTransfers entry")
        name, deps, built = self.asset[j.key], common.get("deps"), []
        self._bucket = {"source": str(f.get("S3BucketNameSrc") or f.get("S3BucketName") or f.get("AzureContainerNameSrc") or ""),
                        "destination": str(f.get("S3BucketNameDest") or f.get("S3BucketName") or f.get("AzureContainerNameDest") or "")}
        for i, t in enumerate(transfers, 1):
            last = i == len(transfers)
            own = name if last else f"{name}__{i}"
            docs, err = self._one_transfer(j, it, common, t, own, deps)
            if err:
                return self.stub(j, it, common, out, err if len(transfers) == 1 else f"transfer {i}: {err}")
            built += docs
            if not last:
                deps = [own]
        for typ, attrs in built:
            nm = attrs["asset_name"]
            if nm != name:
                self.gates[j.key].append(nm)
            self.put(it if nm == name else Item("job", nm), typ, attrs, out)
        if len(transfers) > 1:
            it.notes.append(f"file transfer entries: {len(transfers)}, one asset each, in order ({name}__1 ... {name}); a failed one stops the ones after it")
        it.component = "ObjectStoreCopyAssetComponent"
        self.first_step[j.key] = built[0][1]
        self.finish(it)

    def _one_transfer(self, j, it, common, t, name, deps):
        f, docs = j.fields, []
        hosts = f.get("_hosts") or (None, None)
        sides = [(f.get("ConnectionProfileSrc", ""), str(t.get("Src", "")), hosts[0]), (f.get("ConnectionProfileDest", ""), str(t.get("Dest", "")), hosts[1])]
        option = str(t.get("TransferOption", "SrcToDest")).lower()
        if option.startswith("desttosrc"):
            sides.reverse()
        (src_p, src, src_h), (dst_p, dst, dst_h) = sides
        rs, rd = render(src, j, shell=False), render(dst, j, shell=False)
        if rs.unresolved or rd.unresolved:
            return None, f"transfer paths use variables with no equivalent: {sorted(set(rs.unresolved + rd.unresolved))}"
        su, so, err1 = self._url(src_p, rs.text, it, "source", src_h)
        du, do, err2 = self._url(dst_p, rd.text, it, "destination", dst_h)
        if err1 or err2:
            return None, err1 or err2
        if option.endswith("filewatcher"):
            w = self._transfer_wait(j, it, t, name, su, so, rs, common, deps)
            if w is None:
                return None, f"{t.get('TransferOption')} waits for a file on {su.split(':')[0]}, which wait_until_asset cannot watch"
            docs.append(("WaitUntilAssetComponent", w))
            deps = [w["asset_name"]]
        attrs = OrderedDict([("asset_name", name)])
        if any(ch in su for ch in "*?"):
            base, pat = su.rsplit("/", 1)
            attrs["source_url"], attrs["dest_url"], attrs["wildcard"] = base, du.rsplit("/", 1)[0] if any(ch in du for ch in "*?") else du, pat
        else:
            attrs["source_url"], attrs["dest_url"] = su, du
        if rs.template or rd.template:
            attrs["template_vars"] = True
            it.notes.append("transfer paths are rendered at run time (template_vars): ODATE is the run's logical date")
        for side, opts in (("source", so), ("dest", do)):
            if opts:
                attrs[f"{side}_storage_options"] = {k: v for k, v in opts.items() if k == "port"} or None
                attrs[f"{side}_storage_options_env_vars"] = {k: v for k, v in opts.items() if k != "port"}
        if su.startswith("sftp:") or du.startswith("sftp:"):
            attrs["sftp_known_hosts"] = "system"
        if str(t.get("TransferType", "Binary")).lower() == "ascii":
            attrs["text_mode"] = True
            attrs["newline"] = "lf"
            it.notes.append("ASCII transfer: text_mode converts line endings to LF (Control-M converts to the destination host's convention; set newline: crlf for a Windows destination)")
        exist = str(t.get("IfExist", "")).lower()
        if exist and "overwrite" not in exist:
            if "fail" in exist or "abort" in exist:
                attrs["overwrite"] = False
            else:
                it.notes.append(f"IfExist {t['IfExist']}: not available, the file is overwritten")
                it.status = CAVEAT
        local = {"Src": "://" not in (du if option.startswith("desttosrc") else su), "Dest": "://" not in (su if option.startswith("desttosrc") else du)}
        for when in ("Pre", "Post"):
            cmds = []
            for side in ("Src", "Dest"):
                v = t.get(f"{when}Command{side}")
                if not v:
                    continue
                text = _ft_command(v)
                if text is None:
                    it.notes.append(f"{when}Command{side} {v!r}: unrecognised form, not run")
                    it.status = CAVEAT
                    continue
                rc = render(text, j, shell=True)
                if rc.template:
                    attrs["template_vars"] = True
                if when == "Post" and (side == "Dest") == option.startswith("desttosrc") and self._after_transfer(rc.text, rs.text, attrs, it):
                    continue
                cmds.append(rc.text)
                if not local[side]:
                    it.notes.append(f"{when}Command{side} runs on the Dagster code location, not on the {side.lower()} host (Control-M runs it there)")
                    it.status = CAVEAT
            if cmds:
                attrs[f"{when.lower()}_command"] = jinja_safe(" && ".join(cmds))
        attrs.update(common)
        attrs["deps"] = deps
        return docs + [("ObjectStoreCopyAssetComponent", attrs)], None

    @staticmethod
    def _after_transfer(cmd, src, attrs, it):
        """`rm <the source>` after the transfer: the copy component does it itself, on whichever host the source is."""
        m = re.match(r"^\s*(?:rm(?:\s+-f)?|del|delete)\s+(\S+)\s*$", cmd)
        if m and m.group(1) == src:
            attrs["after_transfer"] = "delete"
            it.notes.append("file transfer: the source is deleted once every file is copied (after_transfer)")
            return True
        return False

    def _transfer_wait(self, j, it, t, name, url, opts, r, common, deps):
        fw = t.get("FileWatcherOptions") if isinstance(t.get("FileWatcherOptions"), dict) else {}
        num = lambda k, d: int(fw[k]) if str(fw.get(k, "")).isdigit() else d
        a = OrderedDict([("asset_name", f"{name}__file")])
        if "://" not in url:
            a["condition"], a["file_pattern"] = "file_exists", url
        elif url.startswith("sftp://") and not re.search(r"[*?]", url):
            envp = opts["username"].rsplit("_", 1)[0]
            host, path = url[len("sftp://"):].split("/", 1)
            self.r.env[f"{envp}_HOST"] = f"SFTP host the watcher looks on ({host})"
            a.update(condition="sftp_file_exists", sftp_path="/" + path, sftp_host_env_var=f"{envp}_HOST",
                     sftp_username_env_var=opts["username"], sftp_password_env_var=opts["password"])
            if opts.get("port"):
                a["sftp_port"] = opts["port"]
        elif url.startswith("s3://") and not re.search(r"[*?]", url):
            bucket, key = url[len("s3://"):].split("/", 1)
            a.update(condition="s3_key_exists", s3_bucket=bucket, s3_key=key)
        else:
            return None
        if r.template:
            a["template_vars"] = True
        a["poll_seconds"], a["timeout_seconds"] = num("IntervalBetweenFileSizeChangeMonitoring", 60), num("TimeLimitForFileWatcher", 1440) * 60 or 86400
        a.update({k: common[k] for k in ("group_name", "asset_tags", "kinds", "dry_run", "run_window") if common.get(k)})
        a["description"] = f"Waits for the file of {j.name} (Control-M {t.get('TransferOption')})"
        a["deps"] = deps
        it.notes.append(f"file transfer with a file watcher: waits in asset {name}__file before it copies")
        return a

    # -- spark --------------------------------------------------------------------------------------------------
    def c_spark(self, j, it, common, out):
        f = j.fields
        app = f.get("SparkScript") or f.get("ProgramJar") or ""
        args = [str(a) for a in f.get("Arguments", []) or []]
        rendered = [render(a, j, shell=False) for a in [app] + args]
        if any(r.unresolved for r in rendered):
            return self.stub(j, it, common, out, "spark arguments use variables with no equivalent")
        attrs = OrderedDict([("asset_name", self.asset[j.key]), ("application", rendered[0].text)])
        if rendered[1:]:
            attrs["application_args"] = [r.text for r in rendered[1:]]
        if f.get("MainClass"):
            attrs["class_name"] = f["MainClass"]
        if any(r.template for r in rendered):
            attrs["template_vars"] = True
        attrs["master_env_var"] = "CTM_SPARK_MASTER"
        self.r.env["CTM_SPARK_MASTER"] = "spark-submit --master for jobs from Control-M Hadoop connection profiles"
        for k, field_name in (("PreCommands", "pre_commands"), ("PostCommands", "post_commands")):
            block = f.get(k)
            if not block:
                continue
            cmds = []
            for c in (block.get("Commands", []) if isinstance(block, dict) else block) or []:
                if isinstance(c, dict):
                    cmds += [f"hdfs dfs -{op} {arg}" for op, arg in c.items()]
                else:
                    cmds.append(str(c))
            rr = [render(c, j, shell=True) for c in cmds]
            if any(x.template for x in rr):
                attrs["template_vars"] = True
            attrs[field_name] = [jinja_safe(x.text) for x in rr]
            if isinstance(block, dict) and str(block.get("FailJobOnCommandFailure", "true")).lower() in ("false", "n", "no"):
                it.notes.append(f"{k}: FailJobOnCommandFailure is false in Control-M; here a failing command fails the step")
                it.status = CAVEAT
            it.notes.append(f"Hadoop {k} run through the `hdfs dfs` CLI on the code location ({field_name})")
        it.notes.append(f"Hadoop connection profile {f.get('ConnectionProfile', '?')!r}: set CTM_SPARK_MASTER and HADOOP_CONF_DIR for the code location")
        it.component = "SparkSubmitAssetComponent"
        attrs.update(common)
        self.put(it, "SparkSubmitAssetComponent", attrs, out)
        self.finish(it)

    # -- application plug-ins: convert when a registry component runs the job, else bridge -----------------------
    def c_plugin(self, j, it, common, out):
        if j.raw_type.lower().startswith("job:sap:") and j.source == "json":
            why = self.c_sap(j, it, common, out)
            if why is None:
                return
            it.notes.append(f"not converted to sap_job_trigger_asset: {why}")
            if self.gate_for.get(j.key):
                # planned for the gate as an SAP job, but bridged: the job runs in Control-M, which enforces its resources;
                # Dagster's resource_gate does not see it, so Dagster jobs gated on the same resources do not wait for it
                it.notes[:] = [n for n in it.notes if not n.startswith("Control-M resources held through resource_gate")]
                del self.gate_for[j.key]
                held = sorted({n for n, _ in j.pools + j.locks})
                it.notes.append(f"resources {held} are enforced by Control-M for this bridged job, not by the project's resource_gate: "
                                "Dagster jobs holding them through the gate do not wait for it")
        elif j.source == "xml" and "SAP" in j.raw_type.upper():
            it.notes.append("DEFTABLE SAP job: its %%SAPR3-* parameters are not read yet; export the folder as Automation API JSON "
                            "to convert it to sap_job_trigger_asset")
        self.c_bridge(j, it, common, out)

    def _sap_resource(self, prof_name):
        """Control-M SAP connection profile -> one SapRFCResourceComponent (shared by every job that uses it)."""
        if prof_name in self.sap_profiles:
            return self.sap_profiles[prof_name][0], None
        p = self.m.profiles.get(prof_name)
        if p is None or not p.type.lower().startswith("connectionprofile:sap"):
            return None, f"SAP connection profile {prof_name!r} is not in the export (it holds the host, client and user)"
        f = p.fields
        envp = "CTM_CP_" + re.sub(r"[^A-Za-z0-9]", "_", prof_name).upper()
        key = slug(prof_name) if slug(prof_name).startswith("sap") else "sap_" + slug(prof_name)
        attrs = OrderedDict([("resource_key", key)])
        asl, grp, snc = f.get("ApplicationServerLogon") or {}, f.get("GroupLogon") or {}, f.get("SecuredNetworkConnection") or {}
        if asl.get("Host"):
            attrs["ashost"], attrs["sysnr"] = asl["Host"], str(asl.get("SystemNumber", "00"))
        elif grp.get("MessageServerHostName"):
            attrs["mshost"], attrs["sysid"], attrs["group"] = grp["MessageServerHostName"], grp.get("SystemID"), grp.get("GroupName")
        else:
            return None, f"SAP connection profile {prof_name!r} has neither ApplicationServerLogon nor GroupLogon"
        if not f.get("SapClient") or not f.get("User"):
            return None, f"SAP connection profile {prof_name!r} has no SapClient or User"
        attrs["client"], attrs["user"] = str(f["SapClient"]), f["User"]
        attrs["passwd_env_var"] = f"{envp}_PASSWORD"
        attrs["lang"] = (f.get("Language") or "EN").strip() or "EN"
        for src, dst in (("SncLib", "snc_lib"), ("SncPartnerName", "snc_partnername"), ("SncMyName", "snc_myname"), ("QualityOfProtection", "snc_qop")):
            if str(snc.get(src, "")).strip() and (snc.get("SncPartnerName") or "").strip():
                attrs[dst] = str(snc[src]).strip()
        self.r.env[f"{envp}_PASSWORD"] = f"password of SAP user {f['User']} (Control-M connection profile {prof_name})"
        self.sap_profiles[prof_name] = (key, attrs)
        return key, None

    SAP_SELECTOR = {"FirstScheduled": "first_scheduled", "LastScheduled": "last_scheduled", "First": "first", "Last": "last"}

    @staticmethod
    def _sap_variant(params):
        """Control-M VariantParameters [{Type: Range|Simple, Name, Low, High, Option, Sign, Value}] -> variant_parameters."""
        out = OrderedDict()
        for p_ in params or []:
            if not isinstance(p_, dict) or not p_.get("Name"):
                continue
            if str(p_.get("Type", "")).lower() == "range" or "Low" in p_:
                row = OrderedDict([("low", str(p_.get("Low", "")))])
                if p_.get("High") not in (None, ""):
                    row["high"] = str(p_["High"])
                row["sign"], row["option"], row["kind"] = str(p_.get("Sign") or "I"), str(p_.get("Option") or "EQ"), "S"
                out[str(p_["Name"])] = dict(row)
            else:
                out[str(p_["Name"])] = str(p_.get("Value", ""))
        return dict(out)

    def _sap_steps(self, steps, notes):
        """Control-M R3 CREATE Steps -> sap_job_trigger_asset steps (0.10.234). Returns (steps, reason-to-bridge)."""
        out = []
        for i, st in enumerate(steps):
            kind = str(st.get("StepType", "ABAP")).replace(" ", "").lower()
            if st.get("TemporaryVariantParameters"):
                self.gap("SapJobTriggerAssetComponent", "temporary variant parameters", "Control-M R3 CREATE TemporaryVariantParameters")
                return None, "a step sets TemporaryVariantParameters (no confirmed XBP call for a temporary variant)"
            if kind == "abap":
                if not st.get("ProgramName"):
                    return None, f"ABAP step {i + 1} has no ProgramName"
                row = OrderedDict([("type", "abap"), ("program", st["ProgramName"])])
                if st.get("VariantName"):
                    row["variant"] = st["VariantName"]
                if st.get("VariantParameters"):
                    if not st.get("VariantName"):
                        return None, f"ABAP step {i + 1} sets VariantParameters without a VariantName"
                    row["variant_parameters"] = self._sap_variant(st["VariantParameters"])
                if st.get("UserName"):
                    row["sap_user"] = st["UserName"]
                if st.get("Language"):
                    row["language"] = str(st["Language"])
                extra = sorted(k for k in st if k not in ("StepType", "ProgramName", "VariantName", "VariantParameters", "UserName", "Language"))
                if extra:
                    notes.append(f"step {i + 1} print/archive settings {extra} are not set (SAP uses the user's defaults)")
            elif kind in ("externalcommand", "externalprogram"):
                prog = st.get("ProgramName") or st.get("CommandName") or st.get("Command") or st.get("Program")
                if not prog:
                    return None, f"{st.get('StepType')} step {i + 1} has no ProgramName"
                ext = "external_command" if kind == "externalcommand" else "external_program"
                row = OrderedDict([("type", ext), ("command" if ext == "external_command" else "program", prog)])
                if st.get("Parameters"):
                    row["parameters"] = str(st["Parameters"])
                if st.get("TargetHost"):
                    row["target_host"] = st["TargetHost"]
                if ext == "external_command" and st.get("OperatingSystem"):
                    row["operating_system"] = st["OperatingSystem"]
                if st.get("UserName"):
                    notes.append(f"step {i + 1} user {st['UserName']}: an external step runs as SAP's external user")
            else:
                return None, f"step type {st.get('StepType')!r} is not ABAP, ExternalCommand or ExternalProgram"
            out.append(dict(row))
        return out, None

    def _sap_post(self, f, attrs, notes):
        """PostJobAction / DetectSpawnedJob / SpoolListRecipient -> 0.10.234 fields (job log, spool, child jobs)."""
        pja = f.get("PostJobAction") or {}
        if isinstance(pja, dict) and pja:
            jl, jl_file = pja.get("JobLog") or pja.get("Joblog"), pja.get("JobLogFile") or pja.get("JoblogFile")
            if jl == "CopyToOutput":
                attrs["job_log_to_run_log"] = True
                notes.append("SAP job log copied into the run log (PostJobAction JobLog CopyToOutput -> job_log_to_run_log)")
            elif jl == "CopyToFile" and jl_file:
                attrs["job_log_path"] = str(jl_file)
                notes.append(f"SAP job log written to {jl_file} on the code location (job_log_path)")
            sp, sp_file = pja.get("Spool"), pja.get("SpoolFile")
            if sp == "CopyToFile" and sp_file:
                attrs["spool_path"] = str(sp_file)
                notes.append(f"SAP spool list of step 1 written to {sp_file} on the code location (spool_path)")
            elif sp == "CopyToOutput":
                notes.append("PostJobAction Spool CopyToOutput: the component writes the spool to a file (spool_path), not to the run log; not converted")
            if pja.get("SpoolSaveToPDF"):
                notes.append("SpoolSaveToPDF is not converted (the spool is written as text)")
            if pja.get("JobCompletionStatusWillDependOnApplicationStatus"):
                notes.append("JobCompletionStatusWillDependOnApplicationStatus is not converted (the SAP job status decides)")
        elif pja:
            notes.append(f"PostJobAction {pja!r} is not converted")
        dsj = f.get("DetectSpawnedJob") or {}
        if isinstance(dsj, dict) and dsj and dsj.get("DetectAndCreate") not in (None, "", "Comment"):
            attrs["wait_for_child_jobs"] = True
            notes.append("spawned SAP jobs: the run waits for the children and fails if one fails (wait_for_child_jobs); "
                         "they are not created as separate Dagster assets (Control-M DetectAndCreate)")
        elif dsj and not isinstance(dsj, dict):
            notes.append(f"DetectSpawnedJob {dsj!r} is not converted")
        if f.get("SpoolListRecipient"):
            notes.append("SpoolListRecipient is not converted (spool recipients stay in SAP)")

    def c_sap(self, j, it, common, out):
        """SAP R/3 and BW jobs -> SapJobTriggerAssetComponent (XBP / process chains over RFC). Returns None when converted,
        else the reason the job stays bridged."""
        f, t = j.fields, j.raw_type.lower()
        attrs = OrderedDict([("asset_key", self.asset[j.key])])
        notes = []
        if t == "job:sap:bw:processchain":
            if not f.get("Id"):
                return "the process chain has no Id"
            attrs["target_type"], attrs["process_chain_id"] = "process_chain", str(f["Id"])
            if f.get("RerunOption") and "fail" in str(f["RerunOption"]).lower():
                attrs["restart_failed_chain_attempts"] = 1
                notes.append(f"RerunOption {f['RerunOption']}: a failed chain is restarted once from the failed process "
                             "(restart_failed_chain_attempts: 1); a Dagster retry still starts the chain from the beginning")
            comp = "SapJobTriggerAssetComponent (process_chain)"
        elif t in ("job:sap:r3:copy", "job:sap:r3:monitorsapjob"):
            jc = str(f.get("JobCount", ""))
            if not f.get("SapJobName"):
                return "the job has no SapJobName"
            attrs["job_name"] = f["SapJobName"]
            if jc == "SpecificJob" and f.get("JobCountSpecificName"):
                # Dagster's native Jinja turns '12345678' into an int; sap_job_trigger_asset accepts it since 0.10.235
                # (re-padded to 8 digits), so the quoted-literal workaround of 0.10.234 is gone
                attrs["job_count"] = str(f["JobCountSpecificName"])
            elif jc in self.SAP_SELECTOR:
                attrs["job_count_selector"] = self.SAP_SELECTOR[jc]
                notes.append(f"SAP job count resolved at run time: JobCount {jc} -> job_count_selector {self.SAP_SELECTOR[jc]} (BAPI_XBP_JOB_SELECT)")
            else:
                return f"JobCount {jc or '(unset)'} has no job count to run"
            if t == "job:sap:r3:copy":
                attrs["copy_job"] = True
                if f.get("NewJobName"):
                    attrs["copy_target_job_name"] = f["NewJobName"]
                if f.get("CopyFromStep") and str(f["CopyFromStep"]) not in ("1", ""):
                    return f"CopyFromStep {f['CopyFromStep']}: the component copies the whole job"
                comp = "SapJobTriggerAssetComponent (copy_job)"
            else:
                attrs["operation"] = "monitor"
                comp = "SapJobTriggerAssetComponent (monitor)"
        elif t == "job:sap:r3:create":
            steps = f.get("Steps") or []
            if not steps:
                return "the job has no Steps"
            st = steps[0]
            single = len(steps) == 1 and str(st.get("StepType", "ABAP")).upper() == "ABAP" and not st.get("TemporaryVariantParameters")
            attrs["job_name"] = f.get("SapJobName") or j.name
            if single:
                if not st.get("ProgramName"):
                    return "the ABAP step has no ProgramName"
                attrs["program_name"] = st["ProgramName"]
                if st.get("VariantName"):
                    attrs["variant_name"] = st["VariantName"]
                if st.get("VariantParameters"):
                    if not st.get("VariantName"):
                        return "the ABAP step sets VariantParameters without a VariantName"
                    attrs["variant_parameters"] = self._sap_variant(st["VariantParameters"])
                    notes.append("VariantParameters are set on the variant before the step runs (variant_parameters, BAPI_XBP_VARIANT_CHANGE; "
                                 "check variant_change_function / variant_change_table on your release)")
                print_keys = sorted(k for k in st if k not in ("StepType", "ProgramName", "VariantName", "VariantParameters", "UserName", "Language"))
                if print_keys:
                    notes.append(f"step print/archive settings {print_keys} are not set (SAP uses the user's defaults)")
                if st.get("UserName"):
                    notes.append(f"step user {st['UserName']}: the step runs as the RFC user")
            else:
                conv, why = self._sap_steps(steps, notes)
                if why:
                    return why
                attrs["steps"] = conv
                notes.append(f"{len(conv)} steps created in one SAP job (steps: ABAP / external; check the XBP parameter names on your release)")
            if f.get("JobClass"):
                attrs["job_class"] = str(f["JobClass"])[:1]
            comp = "SapJobTriggerAssetComponent (background_job)"
        elif t in ("job:sap:r3:triggersapevent", "job:sap:r3:watchsapevent"):
            if not f.get("EventId"):
                return "the job has no EventId"
            raise_ = t.endswith("triggersapevent")
            attrs["operation"] = "raise_event" if raise_ else "watch_event"
            attrs["event_id"] = str(f["EventId"])
            if f.get("Parameter"):
                attrs["event_param"] = str(f["Parameter"])
            notes.append(f"SAP event {f['EventId']}: " + ("raised (BAPI_XBP_EVENT_RAISE)" if raise_ else
                         "the step waits until it is raised after the run starts (event history, XBP 3.0)"))
            comp = f"SapJobTriggerAssetComponent ({attrs['operation']})"
        else:
            self.gap("SapJobTriggerAssetComponent", j.raw_type, f"Control-M {j.raw_type} jobs")
            return f"{j.raw_type} has no sap_job_trigger_asset mode"
        if t in ("job:sap:r3:create", "job:sap:r3:copy"):
            if f.get("Target"):
                attrs["target_server"] = f["Target"]
            sc = str(f.get("StartCondition", "Immediate"))
            if sc == "AfterEvent":
                if not f.get("AfterEvent"):
                    return "StartCondition AfterEvent without an AfterEvent"
                attrs["start_condition"], attrs["start_event_id"] = "after_event", str(f["AfterEvent"])
                if f.get("AfterEventParameters"):
                    attrs["start_event_param"] = str(f["AfterEventParameters"])
                notes.append(f"SAP event start: the job is released to start when SAP event {f['AfterEvent']} is raised (start_condition: after_event)")
            elif sc not in ("Immediate", "ASAP", ""):
                return f"StartCondition {sc}: the component starts the job immediately or after an event"
        if t != "job:sap:r3:triggersapevent" and t != "job:sap:r3:watchsapevent":
            self._sap_post(f, attrs, notes)
        key, err = self._sap_resource(f.get("ConnectionProfile", ""))
        if err:
            return err
        attrs["sap_rfc_resource_key"] = key
        it.status, it.component = CONVERTED, comp
        it.notes.extend(notes)
        it.notes.append(f"runs the SAP job over RFC (needs pyrfc and the SAP NW RFC SDK on the code location); connection profile "
                        f"{f.get('ConnectionProfile')} -> resource {key}")
        attrs.update(common)
        self.put(it, "SapJobTriggerAssetComponent", attrs, out)
        self.finish(it)
        return None

    # -- bridge -------------------------------------------------------------------------------------------------
    def c_bridge(self, j, it, common, out):
        it.status = BRIDGED
        it.component = "ControlMIntegrationComponent (bridge)"
        it.artifact = f"asset {self.asset[j.key]} (job stays in Control-M; Dagster orders it and waits)"
        it.notes.append(f"FALLBACK: application plug-in {j.raw_type} is not converted, so the job stays defined in Control-M and "
                        "Dagster orders it through the Automation API (POST /run/order) and waits for it; port it, then retire the Control-M job")
        port = next((v for k, v in PLUGIN_COMPONENTS if k in re.sub(r"[^a-z0-9]", "", j.raw_type.lower())), "")
        if port:
            it.notes.append(f"to port it: {port} (dagster-component info <name> shows the fields)")
        it.notes.append("the bridge asset is unpartitioned (partition_type: none): it orders with the run's logical date as ODATE (YYYYMMDD), "
                        "i.e. the schedule tick, else today when an automation rule or a person starts it")
        spec = OrderedDict([("job_name", j.name), ("asset_name", self.asset[j.key]),
                            ("description", common["description"]), ("folder", "/".join(j.path)),
                            ("application", j.application), ("sub_application", j.sub_application),
                            ("host", j.host or self._ctm_server(j)), ("ctm_server", self._ctm_server(j)), ("run_as", j.run_as or "svc_dagster")])
        if common.get("deps"):
            spec["deps"] = common["deps"]
        self.bridge_jobs.append(spec)

    def _ctm_server(self, j):
        """The bridge sends `host` as the order's `ctm` (the Control-M server), so give it the server, not the agent."""
        f = self.m.folders.get(j.folder)
        server = f.server if f and f.server else ""
        it = self.items[j.key]
        if server:
            it.notes.append(f"the bridge orders it on Control-M server {server} (`ctm_server`, sent as the order's `ctm`); agent {j.host or '?'} is set in Control-M")
        else:
            it.notes.append("no Control-M server in the export: set the bridge job's `ctm_server` to the server name (it is sent as the order's `ctm`)")
            it.status = STUB
        return server or j.host

    def finish(self, it):
        if it.status == CONVERTED and it.notes:
            if any(not n.startswith(INFO_NOTES) for n in it.notes):
                it.status = CAVEAT

    # ---------------------------------------------------------------------------------------------------- common pieces
    # Control-M resources: a Dagster pool (one slot per step, one pool per step) when that is exact; otherwise the
    # project's resource_gate (several units, several resources, shared / exclusive): shell and SQL jobs since 0.10.234,
    # ssh / file watcher / transfer / Spark jobs since 0.10.235, SAP jobs since 0.10.236 (wishlist row 26); bridged jobs
    # keep the pool.
    @staticmethod
    def _sap_job(j):
        return j.type == "plugin" and j.raw_type.lower().startswith("job:sap:") and j.source == "json"

    @staticmethod
    def _needs_gate(j):
        return (any(q > 1 for _, q in j.pools) or any(not t.lower().startswith("excl") for _, t in j.locks)
                or len(j.pools) + len(j.locks) > 1)

    def _gate_capable(self, j):
        return self.resource_gate and (j.type in GATE_TYPES or self._sap_job(j))

    def plan_resources(self):
        """Which resources go through the gate: every resource of a gate-capable job (GATE_TYPES) that needs it. Then every
        gate-capable job touching one of them takes all its resources from the gate too, so holders exclude each other."""
        self.gate_for = {}
        for j in self.m.jobs:
            if self.asset.get(j.key) and self._gate_capable(j) and self._needs_gate(j):
                self.gated.update(n for n, _ in j.pools + j.locks)
        for j in self.m.jobs:
            names = {n for n, _ in j.pools + j.locks}
            if not (self.asset.get(j.key) and self._gate_capable(j) and names & self.gated):
                continue
            g = OrderedDict([("resource_key", GATE_KEY)])
            counters = OrderedDict()
            for n, q in j.pools:
                counters[n] = max(counters.get(n, 0), q)
                self.gate_counters[n] = max(self.gate_counters.get(n, 0), q)
            locks = OrderedDict()
            for n, t in j.locks:
                mode = "exclusive" if t.lower().startswith("excl") else "shared"
                locks[n] = "exclusive" if locks.get(n) == "exclusive" else mode
            if counters:
                g["counters"] = dict(counters)
            if locks:
                g["locks"] = dict(locks)
            self.gate_for[j.key] = g

    def _component_of(self, j):
        if self._ssh(j):
            return "SSHAssetComponent"
        if self._sap_job(j):
            return "SapJobTriggerAssetComponent"
        return {"filewatcher_create": "WaitUntilAssetComponent", "filewatcher_delete": "WaitUntilAssetComponent",
                "file_transfer": "ObjectStoreCopyAssetComponent", "spark": "SparkSubmitAssetComponent",
                "plugin": "SapJobTriggerAssetComponent / ControlMIntegrationComponent"}.get(
                    j.type, "ShellCommandAssetComponent" if j.type in SHELL_TYPES else "SqlAssetComponent")

    def resources_for(self, j, it):
        g = self.gate_for.get(j.key)
        if g:
            parts = [f"{n} x{q}" for n, q in g.get("counters", {}).items()] + [f"{n} ({m})" for n, m in g.get("locks", {}).items()]
            it.notes.append(f"Control-M resources held through resource_gate {GATE_KEY}: {', '.join(parts)} (the step waits until all are free, "
                            "then holds them while it runs; set each counter's capacity in defs/ctm_resources)")
            return None
        comp = self._component_of(j)
        held = sorted({n for n, _ in j.pools + j.locks} & self.gated)
        if held:
            it.notes.append(f"resources {held} are held through the project's resource_gate by other jobs, but {comp} has no resource_gate: "
                            "this job takes a pool slot (if any) and does not wait for the gate's holders")
            self.gap(comp, "resource_gate", "Control-M resources shared with jobs that hold them through resource_gate")
            it.status = CAVEAT if it.status == CONVERTED else it.status
        excl = [n for n, t in j.locks if t.lower().startswith("excl")]
        shared = [n for n, t in j.locks if not t.lower().startswith("excl")]
        pools = list(j.pools)
        chosen = None
        if excl:
            chosen = f"ctm_lock_{slug(excl[0])}"
            self.r.pools[chosen] = "1 (Control-M exclusive control resource)"
        elif pools:
            chosen = f"ctm_{slug(pools[0][0])}"
            self.r.pools.setdefault(chosen, f"the maximum of Control-M quantitative resource {pools[0][0]} (from `ctm run resources::get`)")
            if pools[0][1] > 1:
                it.notes.append(f"resource {pools[0][0]} quantity {pools[0][1]}: a Dagster pool slot is 1 per step; set the pool limit to max/{pools[0][1]} if every user takes {pools[0][1]}")
                it.status = CAVEAT if it.status == CONVERTED else it.status
                if self.resource_gate:
                    self.gap(comp, "resource_gate", "Control-M quantitative resources with Quantity > 1 (bridged plug-ins have no resource_gate)")
        rest = excl[1:] + [n for n, _ in pools[1:] if not excl] + ([pools[0][0]] if excl and pools else [])
        if rest:
            it.notes.append(f"resources {rest} are not enforced (one pool per step)")
            self.gap(comp if self.resource_gate else "(Dagster core)", "resource_gate" if self.resource_gate else "several pools per step",
                     "Control-M jobs that take several resources at once")
        if shared:
            it.notes.append(f"shared control resources {shared} have no Dagster equivalent (a shared lock only excludes exclusive holders); not enforced")
            self.gap(comp if self.resource_gate else "(Dagster core) / rpa_queue_concurrency_lock", "resource_gate" if self.resource_gate else "shared/exclusive lock",
                     "Control-M control resources of type Shared")
        return chosen

    def retry_for(self, j, it):
        out = OrderedDict()
        rl = j.rerun_limit or {}
        rerun = any(a.kind == "rerun" for st in j.on if st.status != "OK" for a in st.actions)
        limit = int(rl["times"]) if str(rl.get("times") or "").isdigit() else 0
        if rerun and limit:
            out["retry_policy_max_retries"] = limit
            every = str(rl.get("every") or "")
            if every.isdigit() and int(every):
                out["retry_policy_delay_seconds"] = int(every) * {"h": 3600, "d": 86400}.get(str(rl.get("units", "Minutes")).lower()[:1], 60)
        elif rerun:
            it.notes.append("a Rerun action and no rerun limit: Control-M does not rerun it, so no retries")
        elif limit:
            it.notes.append(f"a rerun limit and no rerun action (limit {limit}): Control-M does not rerun it by itself, so no retries; set retry_policy_max_retries if you want them now")
        return out

    def window_for(self, j, tz, it):
        out = OrderedDict()
        w = j.when
        to = w.to_time if w.to_time and w.to_time != ">" else ""
        if to:
            fh, fm = sch.hhmm(w.from_time, "0000")
            th, tm = sch.hhmm(to)
            days = ""
            out["run_window"] = f"{fh:02d}:{fm:02d}-{th:02d}:{tm:02d} {tz}{days}"
            if (th, tm) < (fh, fm):
                it.notes.append("time window crosses midnight: check that run_window handles a window that wraps")
            it.notes.append(f"ToTime {to}: after it the step is skipped (and the jobs after it); Control-M keeps the job waiting in Active Jobs until it leaves (DaysKeepActive)")
        return out

    def freshness_for(self, j, it):
        out = OrderedDict()
        for n in j.notify:
            t = str(n.get("type", ""))
            by = n.get("By") or n.get("Time") or ""
            if t in ("DoesNotEnd", "Shout:LATETIME", "Shout:LATESUB", "DoesNotStart") and by:
                h, m = sch.hhmm(by)
                out["freshness_cron"] = f"{m} {h} * * *"
                fh, fm = sch.hhmm(j.when.from_time, self.new_day)
                lag = max(15, (h * 60 + m) - (fh * 60 + fm)) if (h * 60 + m) > (fh * 60 + fm) else 60
                out["freshness_max_lag_minutes"] = lag
                it.notes.append(f"{t} by {by}: a freshness policy (stale if not materialized within {lag} min before {h:02d}:{m:02d}); alerting on it is a Dagster+ alert policy")
        return out

    # ---------------------------------------------------------------------------------------------------- On-Do
    def on_do(self, j, it, name):
        tz = self.job_tz(j)[0]
        done = {id(a) for st in j.on if st.output and self.until(j) for a in st.actions if a.kind == "stop_cyclic"}
        for st in j.on:
            for a in st.actions:
                if a.kind in ("set_ok", "set_notok", "rerun", "add_cond", "del_cond", "run") or id(a) in done:
                    continue            # handled with the step, the graph or the fail paths
                if a.kind in ("set_var", "output", "capture", "stop_cyclic", "other"):
                    trig = []
                else:
                    trig = self._triggers(st, name, it, j)
                    if not trig:
                        continue
                if a.kind == "mail":
                    to = [x.strip() for x in re.split(r"[;,]", str(a.fields.get("To", ""))) if x.strip()]
                    cc = [x.strip() for x in re.split(r"[;,]", str(a.fields.get("CC", ""))) if x.strip()]
                    self.mail_env()
                    # %%JOBNAME -> the event's {asset_key} (0.10.232), so one mail defined in Defaults stays ONE automation over every job
                    mj = copy.copy(j)
                    mj.name = "\x00AK\x00"
                    subj = render(str(a.fields.get("Subject") or f"%%JOBNAME ended {st.status or 'status'}"), mj, shell=False)
                    body = render(str(a.fields.get("Message", "")), mj, shell=False)
                    ak = lambda t: _tokens(t, tz).replace("\x00AK\x00", "{asset_key}")
                    action = OrderedDict([("type", "email"), *_SMTP.items(), ("to", to + cc),
                                          ("subject_template", ak(subj.text)), ("body_template", ak(body.text) + "\n\nRun {run_id}: {url}")])
                    self.automation(f"{name}__mail_{len(self.automations)}", trig, [action], j, it,
                                    f"On {st.status or st.output} mail {', '.join(to)}")
                    if a.fields.get("AttachOutput"):
                        it.notes.append("mail AttachOutput: the job output is not attached (the mail links to the run instead)")
                    if cc:
                        it.notes.append("mail CC recipients are sent as To")
                elif a.kind == "notify":
                    action = OrderedDict([("type", "log"), ("level", "info" if st.status == "OK" else "error"),
                                          ("message", f"[{a.fields.get('Destination', 'shout')}] " + _tokens(render(str(a.fields.get('Message', '')), j, shell=False).text, tz))])
                    self.automation(f"{name}__notify_{len(self.automations)}", trig, [action], j, it,
                                    f"On {st.status} shout to {a.fields.get('Destination', '?')} (logged; route it with a Dagster+ alert policy)")
                elif a.kind == "set_var":
                    it.notes.append(f"On {st.status} set variable {a.fields.get('Variable')}={a.fields.get('Value')}: not converted (no run-to-run variable store)")
                    it.status = CAVEAT if it.status in (CONVERTED,) else it.status
                elif a.kind in ("output", "capture", "stop_cyclic", "other"):
                    it.notes.append(f"On {st.status or st.output} {a.fields.get('_type')}: not converted")
                    it.status = CAVEAT if it.status in (CONVERTED,) else it.status
        for n in j.notify:
            t = str(n.get("type", ""))
            if t in ("NotOK", "Shout:NOTOK"):
                self.automation(f"{name}__notify_{len(self.automations)}", self._not_ok(j, name), [
                    OrderedDict([("type", "log"), ("level", "error"), ("message", f"[{n.get('Destination', 'shout')}] " + _tokens(render(str(n.get('Message', '')), j, shell=False).text, tz))])],
                    j, it, f"{t}: logged")
            elif t in ("OK", "Shout:OK"):
                self.automation(f"{name}__notify_{len(self.automations)}", self._trigger_status("OK", name), [
                    OrderedDict([("type", "log"), ("level", "info"), ("message", _tokens(render(str(n.get('Message', '')), j, shell=False).text, tz))])], j, it, f"{t}: logged")
            elif t in ("ExecutionTime", "Shout:EXECTIME"):
                secs = _exec_seconds(n)
                if secs:
                    self.late.append((j, t, secs, n.get("Destination", "shout"), _tokens(render(str(n.get("Message", "")), j, shell=False).text, tz)))
                else:
                    it.notes.append(f"{t} notification ({n.get('Criteria', '')} {n.get('Value', n.get('Time', ''))}): not converted (compared with past runs); use a Dagster+ alert policy on run duration")
                    it.status = CAVEAT if it.status == CONVERTED else it.status
            elif t in ("DoesNotEnd", "DoesNotStart", "Shout:LATETIME", "Shout:LATESUB"):
                pass   # freshness_for
            else:
                it.notes.append(f"notification {t}: not converted")
                it.status = CAVEAT if it.status == CONVERTED else it.status

    def _trigger_status(self, status, name):
        if status == "OK":
            return OrderedDict([("type", "asset_materialized"), ("asset_keys", [name])])
        return OrderedDict([("type", "step_error"), ("asset_keys", [name]), ("only_final_failures", True), ("skip_past_events", True)])

    def _not_ok(self, j, name):
        """The job's NOTOK end. A job that Control-M sets to OK after a failure does not fail here either: its check does."""
        if any(st.status == "NOTOK" and any(a.kind == "set_ok" for a in st.actions) for st in j.on) and j.type in SHELL_TYPES and not self._ssh(j):
            return OrderedDict([("type", "asset_check_failed"), ("asset_keys", [name]), ("skip_past_events", True)])
        return self._trigger_status("NOTOK", name)

    def _triggers(self, st, name, it, j):
        """The events that stand for an On statement; [] (with a note) when Dagster has none."""
        if st.status == "OK":
            return [self._trigger_status("OK", name)]
        if st.status == "NOTOK":
            return [self._not_ok(j, name)]
        if st.status == "ANY":
            it.notes.append("On ANY: fires when the job ends OK and when it fails")
            return [self._trigger_status("OK", name), self._not_ok(j, name)]
        codes = _codes(st.status)
        if codes and j.type in SHELL_TYPES and not self._ssh(j):
            ok = {c for x in j.on if any(a.kind == "set_ok" for a in x.actions) for c in _codes(x.status)}
            left = [c for c in codes if c not in ok and c]
            if left:
                it.notes.append(f"exit code triggers: On {st.status} fires on a failed step whose exit code matches")
                t = self._trigger_status("NOTOK", name)
                t["exception_pattern"] = r"exited (?:" + "|".join(map(str, left)) + r")\b" if len(left) < 40 else rf"exited (?!(?:{'|'.join(str(c) for c in range(256) if c not in left)})\b)\d+"
                return [t]
        if st.output:
            it.notes.append(f"On output {st.output!r}: the action fires when the text shows in the step's captured output (log_pattern: needs a compute log manager)"
                            " of any step of the same run")
            it.status = CAVEAT if it.status == CONVERTED else it.status
            return [OrderedDict([("type", "log_pattern"), ("pattern", _glob_to_re(st.output)), ("sources", ["stdout", "stderr"])])]
        it.notes.append(f"On {st.status or st.raw_type} actions are not converted")
        it.status = CAVEAT if it.status == CONVERTED else it.status
        return []

    def automation(self, name, trigger, actions, j, it, what):
        self.automations.append(_Doc("dagster_community_components.EventAutomationComponent", OrderedDict([
            ("name", slug(name)), ("description", f"Control-M {'/'.join(j.path)}/{j.name}: {what}"),
            ("default_status", "STOPPED"), ("when", trigger if isinstance(trigger, list) else [trigger]), ("then", actions)])))
        it.notes.append(f"{what}: EventAutomationComponent {slug(name)} (starts stopped)")

    # ---------------------------------------------------------------------------------------------------- scheduling
    def plan_schedules(self):
        """Decide per job how it starts: in a folder's scheduled run, from an automation rule, manually, cyclically,
        or from an event automation (failure paths / forced jobs)."""
        live = [j for j in self.m.jobs if self.asset.get(j.key)]
        down = defaultdict(set)
        for j in live:
            for up, _, _ in self.deps.get(j.key, []):
                down[up].add(j.key)
        jobs = {j.key: j for j in live}
        sched = {}
        for j in live:
            folder = self.m.folders.get(j.folder)
            rbcs = folder.rbcs if folder else {}
            sched[j.key] = sch.specs_for(j.when, calendars=self.m.calendars, rbcs=rbcs, new_day=self.new_day, tz=self.job_tz(j)[0])
        mode = self.mode
        for j in live:
            if j.key in mode:
                continue
            if self.fail_paths.get(j.key):
                mode[j.key] = "event"
            elif j.confirm:
                mode[j.key] = "manual"
            elif (j.order_method or "").lower() == "manual":
                mode[j.key] = "manual_folder"
            elif sched[j.key].manual:
                mode[j.key] = "manual"
            elif j.cyclic and not self.until(j):
                mode[j.key] = "cyclic"
        # anything waiting on a job outside its folder, an external condition, or a non-scheduled job is rule-driven
        changed = True
        while changed:
            changed = False
            for j in live:
                if j.key in mode:
                    continue
                ups = [u for u, _, _ in self.deps.get(j.key, []) if u in jobs]
                cross = any(jobs[u].folder != j.folder for u in ups)
                if self.ext_deps.get(j.key) or j.key in self.any_of or cross or any(mode.get(u) in ("automation", "manual", "cyclic", "event", "manual_folder", "auto_follow") for u in ups):
                    mode[j.key] = "automation"
                    changed = True
        for j in live:
            mode.setdefault(j.key, "scheduled")
        self.sched = sched
        return jobs, down, sched

    def emit_schedules(self, folder_name, jobs, down, sched, docs):
        live = [j for j in self.m.jobs if j.folder == folder_name and self.asset.get(j.key)]
        groups = OrderedDict()   # signature -> [job keys]
        for j in live:
            if self.mode[j.key] != "scheduled":
                continue
            ups_sched = [u for u, _, _ in self.deps.get(j.key, []) if self.mode.get(u) == "scheduled"]
            if ups_sched:
                same = all(_days(sched[u]) == _days(sched[j.key]) for u in ups_sched)
                if same:
                    continue                    # rides in its upstream's run
                self.mode[j.key] = "automation"  # different days than its upstream: waits from its own order time
                continue
            groups.setdefault((sched[j.key].signature(), sch.hhmm(j.when.from_time, self.new_day)), []).append(j.key)
        n = 0
        for sig, roots in groups.items():
            res = sched[roots[0]]
            members = []
            stack = list(roots)
            while stack:
                k = stack.pop()
                if k in members:
                    continue
                members.append(k)
                for d in down.get(k, ()):
                    if self.mode.get(d) == "scheduled" and _days(sched[d]) == _days(res) and all(
                            self.mode.get(u) == "scheduled" for u, _, _ in self.deps.get(d, []) if u in jobs):
                        stack.append(d)
            tz = self.job_tz(jobs[roots[0]])[0]
            start = sch.hhmm(jobs[roots[0]].when.from_time, self.new_day)
            for k in members:
                if k not in roots:
                    self.time_gate(jobs[k], start, tz)
            assets = [self.asset[k] for k in members if self.asset.get(k)] + [g for k in members for g in self.gates.get(k, [])]
            partitioned = self.partitions == "daily" and res.specs and self.partition_group(members, tz, jobs)
            for spec in res.specs:
                n += 1
                sname = f"{slug(folder_name)}_schedule_{n}"
                attrs = OrderedDict([("schedule_name", sname), ("cron_expression", spec.cron), ("asset_keys", sorted(assets)),
                                     ("execution_timezone", tz), ("default_status", "STOPPED")])
                if partitioned:
                    # 0.10.234 (wishlist row 21): a restricted-day cron ('0 18 * * 1-5') with daily partitions; each tick
                    # targets its own day (partition_end_offset: 1), so the partition key is the ODATE
                    del attrs["execution_timezone"]          # the partitioned path evaluates the cron in partition_timezone
                    attrs.update(OrderedDict([("partition_type", "daily"), ("partition_start", self.partition_start),
                                              ("partition_timezone", tz), ("partition_end_offset", 1)]))
                if spec.calendar_condition:
                    attrs["calendar_condition"] = spec.calendar_condition
                if spec.holidays:
                    attrs["holidays"] = spec.holidays
                if spec.end_date:
                    attrs["end_date"] = spec.end_date
                if spec.only_on_dates:
                    attrs["only_on_dates"] = spec.only_on_dates
                if spec.start_date:
                    attrs["start_date"] = spec.start_date
                if spec.skip_dates:
                    attrs["skip_dates"] = spec.skip_dates
                if any(self.until(jobs[k]) for k in members):
                    attrs["if_running"] = "skip"
                folder = self.m.folders[folder_name]
                if folder.on or folder.notify or any(x[0].key in members for x in self.late):
                    attrs["job_name"] = f"{slug(folder_name)}_job" + (f"_{n}" if n > 1 else "")
                    self.folder_job.setdefault(folder_name, []).append((attrs["job_name"], list(members)))
                item = Item("schedule", f"{folder_name} days of {', '.join(jobs[k].name for k in roots)}" + (f" ({spec.label})" if spec.label else ""),
                            artifact=f"schedule {sname}: `{spec.cron}` {tz}" + (f" + calendar_condition {spec.calendar_condition}" if spec.calendar_condition else ""),
                            component="CronScheduleComponent", folder=folder_name)
                item.notes.extend(res.caveats)
                if partitioned:
                    item.notes.append(f"daily partitions (--partitions daily): each tick runs the partition of its own day in {tz}; "
                                      "backfill past ODATEs from the UI")
                if not res.exact:
                    item.status = CAVEAT
                self.put(item, "CronScheduleComponent", attrs, docs)
                self.r.items.append(item)
            if res.gate_weekdays:
                names = [["sun", "mon", "tue", "wed", "thu", "fri", "sat"][d] for d in res.gate_weekdays]
                for k in roots:
                    self.weekday_gate(jobs[k], names, tz)
            for k in members:
                it = self.items.get(k)
                if it:
                    it.notes.append(f"starts in the scheduled run of {', '.join(jobs[r].name for r in roots)} ({'; '.join(s.cron for s in res.specs) or 'no schedule'})")

    def partition_group(self, members, tz, jobs):
        """--partitions daily: give the group's assets daily partitions in the schedule's time zone (components without
        partition fields stay unpartitioned and run once per partition run). False when an asset is already partitioned
        in another time zone (the run's job would hold two partitions definitions)."""
        names = [self.asset[k] for k in members if self.asset.get(k)]
        if any(self.part_tz.get(nm, tz) != tz for nm in names):
            for k in members:
                self.items[k].notes.append("not partitioned: it shares assets with a run in another time zone")
            return False
        for k in members:
            name, it = self.asset.get(k), self.items.get(k)
            attrs = self.attrs_by_asset.get(name)
            typ = it.component.split(" (")[0] if it else ""
            if attrs is None or "partition_type" not in FIELDS.get(typ, []):
                if it:
                    it.notes.append(f"daily partitions: {typ or 'this component'} has no partition fields, so it stays unpartitioned "
                                    "and runs in every partition run (its ODATE is the run's date)")
                continue
            attrs.update(OrderedDict([("partition_type", "daily"), ("partition_start", self.partition_start),
                                      ("partition_timezone", tz), ("partition_end_offset", 1)]))
            self.part_tz[name] = tz
            it.notes.append(f"daily partitions (--partitions daily): the partition key ({tz}) is the ODATE, so template_vars dates "
                            "and reruns keep their day")
        return True

    def emit_rules(self, jobs, sched, down):
        by_cond = defaultdict(list)
        for k, m in self.mode.items():
            j = jobs.get(k)
            if j is None:
                continue
            it = self.items[k]
            if m == "automation":
                res = sched.get(k)
                cron = res.specs[0].cron if res and res.specs else None
                ignore = [key for key, _, date in self.ext_deps.get(k, []) if str(date).upper() not in ("ODAT", "")]
                ignore += [self.asset[u] for u, _, date in self.deps.get(k, []) if str(date).upper() not in ("ODAT", "") and self.asset.get(u)]
                ors = [c for c in j.wait_for if c.op == "OR"]
                pure_or = k in self.any_of or bool(ors) and all(c.op == "OR" for c in j.wait_for[1:]) and not any(c.group for c in j.wait_for)
                tz = self.job_tz(j)[0]
                spec0 = res.specs[0] if res and res.specs else None
                cal = ("holiday", tuple(spec0.only_on_dates)) if spec0 and spec0.only_on_dates else (
                    (spec0.calendar_condition, tuple(spec0.holidays)) if spec0 and spec0.calendar_condition else ("", ()))
                if cron:
                    reset = "" if pure_or else self._reset(j, it, ignore, len(res.specs) > 1 and not cal[0])
                    by_cond[("any" if pure_or else "cron", cron, tuple(sorted(set(ignore))), tz, cal, reset)].append(self.asset[k])
                    it.notes.append(f"waits for its conditions from its order time: automation rule "
                                    + (f"any_deps_updated_since_cron(`{cron}`) (Control-M OR: runs once ANY dependency updated since that tick)" if pure_or
                                       else f"cron_and_all_deps_updated(`{cron}`) (runs once that time has passed and every dependency has updated, in either order)"))
                    if cal[0]:
                        it.notes.append("the rule checks the job's order days too (calendar_condition on the cron tick)")
                    if res and len(res.specs) > 1:
                        it.notes.append("only the first of its schedules is used for the rule (" + "; ".join(s.cron for s in res.specs) + ")")
                        it.status = CAVEAT if it.status == CONVERTED else it.status
                    if res and res.gate_weekdays:
                        it.notes.append("its weekday gate (month days AND weekdays) is not part of the automation rule; the step's run_window_only_on still applies")
                else:
                    by_cond[("any_of" if pure_or else "eager", "", tuple(sorted(set(ignore))), tz, ("", ()), "")].append(self.asset[k])
                    it.notes.append("runs when its dependencies update: automation rule preset " + ("any_of_updated (Control-M OR)" if pure_or else "eager"))
                if ignore:
                    it.notes.append(f"PREV / any-date conditions {sorted(set(ignore))} are not checked (the rule ignores them)")
                    it.status = CAVEAT if it.status == CONVERTED else it.status
                if ors and not pure_or:
                    it.notes.append(f"OR between conditions ({', '.join(c.name for c in j.wait_for)}), mixed with AND or grouped: Dagster waits for all of them")
                    self.gap("AutomationConditionApplicatorComponent", "mixed AND/OR condition groups", "Control-M (A AND B) OR C in-conditions")
                    it.status = CAVEAT if it.status == CONVERTED else it.status
            elif m == "manual":
                if j.confirm:
                    it.notes.append("Confirm: not scheduled; an operator starts it (and the jobs after it follow by their rules), which is the confirmation")
                else:
                    it.notes.append(f"not scheduled: {sched[k].manual or 'no order days'}; run it from the UI or an API call")
                    if not sched[k].exact:
                        it.status = CAVEAT if it.status == CONVERTED else it.status
            elif m == "manual_folder":
                it.notes.append("folder OrderMethod Manual: not scheduled; run it from the UI or an API call (Control-M: ctm run order)")
            elif m == "cyclic":
                self.cyclic_schedule(j, it)
            elif m == "event":
                self.event_start(j, it, down)
        for i, ((kind, cron, ignore, tz, cal, reset), assets) in enumerate(by_cond.items(), 1):
            sel = " or ".join(f'key:"{a}"' for a in sorted(assets))
            rule = OrderedDict([("name", f"controlm_wait_{i}"), ("selection", sel)])
            if kind in ("cron", "any"):
                rule["cron_and_all_deps_updated" if kind == "cron" else "any_deps_updated_since_cron"] = cron
                if reset:
                    rule["updates_reset_cron"] = reset
                rule["cron_timezone"] = tz
                if cal[0]:
                    rule["calendar_condition"] = cal[0]
                    if cal[1]:
                        rule["holidays"] = list(cal[1])
            else:
                rule["preset"] = "any_of_updated" if kind == "any_of" else "eager"
            if ignore:
                rule["ignore_selection"] = " or ".join(f'key:"{a}"' for a in ignore)
            self.rules.append(rule)

    def _reset(self, j, it, ignore, several):
        """When earlier updates of a waiting job's dependencies stop counting: a condition belongs to one order day."""
        if ignore:
            return ""                       # some of its conditions span days
        h, _ = sch.hhmm(j.when.from_time, self.new_day)
        nh, nm = sch.hhmm(self.new_day)
        if (h - nh) % 24 >= 20:
            it.notes.append("its order time is close to New Day, so the wait can cross it: updates_reset_cron is left out (an update from the day before still counts)")
            it.status = CAVEAT if it.status == CONVERTED else it.status
            return ""
        return f"{nm} {nh} * * *"

    def folder_events(self):
        """If / Notify of a whole folder, and run-time limits: events of the run its schedule starts."""
        for fname, f in self.m.folders.items():
            names = [n for n, _ in self.folder_job.get(fname, [])]
            item = Item("action", f"{fname} (folder ended)", component="EventAutomationComponent", folder=fname)
            for st in f.on:
                status = {"OK": ["SUCCESS"], "NOTOK": ["FAILURE"], "ANY": ["SUCCESS", "FAILURE"]}.get(st.status)
                for a in st.actions:
                    self._folder_action(fname, names, status, a, st, item)
            for n in f.notify:
                status = {"OK": ["SUCCESS"], "Shout:OK": ["SUCCESS"], "NotOK": ["FAILURE"], "Shout:NOTOK": ["FAILURE"]}.get(str(n.get("type")))
                self._folder_action(fname, names, status, None, n, item)
            if f.on or f.notify:
                self.r.items.append(item)
        for j, what, secs, dest, msg in self.late:
            it = self.items[j.key]
            job = next((n for n, members in self.folder_job.get(j.folder, []) if j.key in members), None)
            if not job:
                it.notes.append(f"{what} longer than {secs} s: not converted (the job has no scheduled run of its folder); use a Dagster+ alert policy on run duration")
                it.status = CAVEAT if it.status == CONVERTED else it.status
                continue
            self.automation(f"{self.asset[j.key]}__long_run", OrderedDict([("type", "run_stuck"), ("max_running_seconds", secs), ("job_name", job)]),
                            [OrderedDict([("type", "log"), ("level", "error"), ("message", f"[{dest}] {msg}")])], j, it, f"{what} longer than {secs} s: logged")
            it.notes.append("the run-time limit is measured on the whole folder run, not on this job alone")
            it.status = CAVEAT if it.status == CONVERTED else it.status

    def _folder_action(self, fname, names, status, a, src, item):
        kind = a.kind if a else "notify"
        label = f"{kind} on {getattr(src, 'status', '') or (src.get('type') if isinstance(src, dict) else '')}"
        if not names:
            item.notes.append(f"{label}: not converted, because the folder has no scheduled run of its own")
        elif not status or kind not in ("mail", "notify", "run"):
            item.notes.append(f"{label}: not converted")
        else:
            j = next(x for x in self.m.jobs if x.folder == fname)
            who = copy.copy(j)
            who.name = fname
            tz = self.job_tz(j)[0]
            text = lambda t: _tokens(render(str(t or ""), who, shell=False).text, tz)
            if kind == "mail":
                to = [x.strip() for k in ("To", "CC") for x in re.split(r"[;,]", str(a.fields.get(k, "") or "")) if x.strip()]
                act = OrderedDict([("type", "email"), *_SMTP.items(), ("to", to), ("subject_template", text(a.fields.get("Subject")) or f"{fname} ended {src.status}"),
                                   ("body_template", text(a.fields.get("Message")) + "\n\nRun {run_id}: {url}")])
                self.mail_env()
            elif kind == "notify":
                f_ = a.fields if a else src
                act = OrderedDict([("type", "log"), ("level", "info" if status == ["SUCCESS"] else "error"),
                                   ("message", f"[{f_.get('Destination', 'shout')}] " + text(f_.get("Message")))])
            else:
                keys = [self.asset[t.key] for t in self.m.jobs if t.folder == a.fields.get("Folder", "") and a.fields.get("Job", "") in ("", t.name) and self.asset.get(t.key)]
                if not keys:
                    item.notes.append(f"{label}: {a.fields.get('Folder')}/{a.fields.get('Job') or '*'} is not in the export (not converted)")
                    item.status = CAVEAT
                    return
                act = OrderedDict([("type", "materialize"), ("asset_keys", keys)])
            when = [OrderedDict([("type", "run_status"), ("status", st), ("job_name", n)]) for n in names for st in status]
            n = len(self.automations)
            self.automations.append(_Doc("dagster_community_components.EventAutomationComponent", OrderedDict([
                ("name", slug(f"{fname}__folder_{kind}_{n}")), ("description", f"Control-M {fname}: {label} (the folder's scheduled run)"),
                ("default_status", "STOPPED"), ("when", when), ("then", [act])])))
            item.notes.append(f"{label}: EventAutomationComponent on the folder's scheduled run ({', '.join(names)}; starts stopped)")
            item.artifact = f"event automations on {', '.join(names)}"
            return
        item.status = CAVEAT

    def mail_env(self):
        for k in ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD"):
            self.r.env[k] = "SMTP server for Control-M On-Do mail actions"
        self.r.env["CTM_MAIL_FROM"] = "sender address for Control-M On-Do mail actions"

    def weekday_gate(self, j, names, tz):
        """Month days AND weekdays: the cron holds the month days, `run_window_only_on` the weekdays (a closed window
        skips the job and the jobs after it in the run, as Control-M would not order them that day)."""
        it = self.items[j.key]
        attrs = self.attrs_by_asset.get(self.asset[j.key])
        typ = it.component.split(" (")[0]
        if attrs is None or "run_window_only_on" not in FIELDS.get(typ, []):
            it.notes.append(f"weekdays {names} AND month days: {typ or 'this component'} has no run_window_only_on, so the weekdays are not enforced")
            self.gap(typ or "(component)", "run_window_only_on", "Control-M month days AND weekdays on this job type")
            it.status = CAVEAT if it.status == CONVERTED else it.status
            return
        attrs.setdefault("run_window", f"00:00-24:00 {tz}")
        attrs["run_window_only_on"] = names
        it.notes.append(f"weekdays {names} AND month days: the schedule holds the month days, run_window_only_on the weekdays "
                        "(on other days the run starts and this step and its downstream are skipped)")

    def time_gate(self, j, start, tz):
        """A job that rides in its upstream's run but has a later FromTime waits for it in a WaitUntil time_of_day asset."""
        if not j.when.from_time:
            return
        own = sch.hhmm(j.when.from_time)
        it = self.items[j.key]
        if own <= start:
            if own < start:
                it.notes.append(f"FromTime {j.when.from_time} is earlier than the run's start {start[0]:02d}:{start[1]:02d}: "
                                "it starts after its dependencies (if this is the next morning, the gate is not converted)")
                it.status = CAVEAT if it.status == CONVERTED else it.status
            return
        name = self.asset[j.key]
        gate = f"{name}__not_before_{own[0]:02d}{own[1]:02d}"
        attrs = self.first_step.get(j.key) or self.attrs_by_asset.get(name)
        attrs = self.attrs_by_asset.get(attrs["asset_name"], attrs) if attrs and "asset_name" in attrs else attrs
        if attrs is None:
            return
        g = OrderedDict([("asset_name", gate), ("condition", "time_of_day"), ("time_of_day", f"{own[0]:02d}:{own[1]:02d}"),
                         ("timezone", tz), ("poll_seconds", 60), ("timeout_seconds", 86400),
                         ("group_name", attrs.get("group_name")), ("description", f"Control-M FromTime {j.when.from_time} of {j.name}"),
                         ("deps", attrs.get("deps")), ("kinds", ["controlm"])])
        gitem = Item("job", j.key + " (FromTime gate)")
        self.put(gitem, "WaitUntilAssetComponent", g, self.docs[slug(j.folder)])
        attrs["deps"] = [gate]
        self.gates[j.key].append(gate)
        it.notes.append(f"FromTime {j.when.from_time} later than the run's start: waits in asset {gate} (WaitUntilAssetComponent time_of_day)")

    def _cyclic_with(self, j):
        """A cyclic job that follows another one at the same interval, in the same folder and window: one schedule runs both."""
        for up, _, _ in self.deps.get(j.key, []):
            u = next((x for x in self.m.jobs if x.key == up), None)
            if u is not None and u.folder == j.folder and self.mode.get(up) == "cyclic" and u.cyclic == j.cyclic and u.when == j.when:
                return self._cyclic_with(u) or u
        return None

    def cyclic_schedule(self, j, it):
        c = j.cyclic or {}
        tz = self.job_tz(j)[0]
        name = self.asset[j.key]
        lead = self._cyclic_with(j)
        if lead is not None:
            it.notes.append(f"cyclic at the same interval as {lead.name}, which it follows: it runs in that job's schedule, so one run is one cycle of the chain")
            return
        assets = [name] + self.gates.get(j.key, [])
        for o in self.m.jobs:
            if self.asset.get(o.key) and self.mode.get(o.key) == "cyclic" and o.key != j.key and self._cyclic_with(o) is j:
                assets += [self.asset[o.key]] + self.gates.get(o.key, [])
        every, units = c.get("every", ""), str(c.get("units", "Minutes")).lower()
        res = self.sched.get(j.key)
        spec = res.specs[0] if res and res.specs else None
        days = " ".join(spec.cron.split()[2:]) if spec else "* * *"
        if res and (len(res.specs) > 1 or res.gate_weekdays):
            it.notes.append("the cyclic schedule uses the job's first day rule only")
            it.status = CAVEAT if it.status == CONVERTED else it.status
        if res:
            it.notes.extend(n for n in res.caveats if not n.startswith("no FromTime"))
        if c.get("at"):
            times = defaultdict(set)
            for t in c["at"]:
                h, m = sch.hhmm(str(t).lstrip("+"))
                times[m].add(h)
            # one cron per minute value: one cron for all of them would fire on every combination
            by_hours = defaultdict(list)
            for m, hs in times.items():
                by_hours[tuple(sorted(hs))].append(m)
            for hs, ms in sorted(by_hours.items()):
                self._sched_doc(j, it, assets, f"{','.join(map(str, sorted(ms)))} {','.join(map(str, hs))} {days}", tz, "cyclic (specific times)", spec)
            return
        if c.get("intervals"):
            it.notes.append(f"cyclic interval sequence {c['intervals']}: scheduled at the first interval only")
            it.status = CAVEAT if it.status == CONVERTED else it.status
            m = re.match(r"^\+?0*(\d+)([mhd]?)", str(c["intervals"][0]).lower())
            every, units = (m.group(1), {"h": "hours", "d": "days"}.get(m.group(2), "minutes")) if m else ("60", "minutes")
        if not str(every).isdigit() or int(every) == 0:
            it.notes.append("cyclic job without an interval: not scheduled")
            it.status = CAVEAT
            return
        n = int(every)
        windowed = bool(j.when.to_time) and j.when.to_time != ">"
        fh, fm = sch.hhmm(j.when.from_time, "0000")
        th, tm = sch.hhmm(j.when.to_time) if windowed else (23, 59)
        step = n * (60 if units.startswith("hour") else 1)
        wraps = (th, tm) < (fh, fm)
        if units.startswith("day"):
            crons = None
        elif step < 60 and 60 % step == 0:
            minutes = "*" if step == 1 else f"*/{step}" if fm % step == 0 else f"{fm % step}/{step}"
            last = th - 1 if tm == 0 and th != fh else th
            hours = "*" if (fh, th) == (0, 23) else f"{fh}-{last}" if not wraps else f"{fh}-23" + (f",0-{last}" if last >= 0 else "")
            crons = [f"{minutes} {hours} {days}"]
        elif step < 1440 and (windowed or j.when.from_time or 1440 % step == 0):
            # the start times of one day, counted from FromTime
            end = th * 60 + tm + (1440 if wraps else 0) if windowed else 1439 + (0 if 1440 % step else fh * 60 + fm)
            by_min = defaultdict(set)
            for t in range(fh * 60 + fm, end + 1, step):
                if t - (fh * 60 + fm) < 1440:
                    by_min[t % 60].add((t // 60) % 24)
            by_hours = defaultdict(list)
            for m, hs in by_min.items():
                by_hours[tuple(sorted(hs))].append(m)
            crons = [f"{','.join(map(str, sorted(ms)))} {','.join(map(str, hs))} {days}" for hs, ms in sorted(by_hours.items())]
        else:
            crons = None
        if wraps and days != "* * *":
            it.notes.append("the cyclic window crosses midnight: the runs after midnight follow the calendar day they are on, not the order day")
            it.status = CAVEAT if it.status == CONVERTED else it.status
        if crons is None:
            attrs = OrderedDict([("schedule_name", f"{name}_cyclic"), ("every", f"{n}{'m' if units.startswith('min') else 'h' if units.startswith('hour') else 'd'}"),
                                 ("asset_keys", assets), ("execution_timezone", tz), ("default_status", "STOPPED")])
            item = Item("schedule", f"{j.key} cyclic every {n} {units}", artifact=f"schedule {name}_cyclic every {n} {units}", component="IntervalScheduleComponent", folder=j.folder)
            self.put(item, "IntervalScheduleComponent", attrs, self.docs[slug(j.folder)])
            self.r.items.append(item)
            it.notes.append(f"cyclic every {n} {units}: interval schedule (the time window is not part of it)")
            if days != "* * *" or (spec and (spec.calendar_condition or spec.only_on_dates)):
                it.notes.append("the interval schedule does not know the job's order days: it also starts on other days")
                it.status = CAVEAT if it.status == CONVERTED else it.status
        else:
            for cron in crons:
                self._sched_doc(j, it, assets, cron, tz, f"cyclic every {n} {units}", spec)
        if str(c.get("from", "Start")).lower().startswith("e"):
            it.notes.append("cyclic From End (interval counted from the end of the previous run): the schedule counts from the start; a run longer than the interval skips a tick")
            it.status = CAVEAT if it.status == CONVERTED else it.status
        if str(c.get("times", "0")) not in ("", "0"):
            it.notes.append(f"cyclic maximum of {c['times']} runs a day is not enforced")
            it.status = CAVEAT if it.status == CONVERTED else it.status
        it.notes.append("a cyclic run keeps one ODATE across midnight in Control-M; each Dagster tick has its own date")
        if self.deps.get(j.key) or self.ext_deps.get(j.key):
            it.notes.append("the cyclic schedule does not wait for the job's conditions before its first cycle (Control-M does)")
            it.status = CAVEAT if it.status == CONVERTED else it.status

    def _sched_doc(self, j, it, assets, cron, tz, label, spec=None):
        name = self.asset[j.key]
        self.n_cyclic[name] += 1
        sname = f"{name}_cyclic" + (f"_{self.n_cyclic[name]}" if self.n_cyclic[name] > 1 else "")
        attrs = OrderedDict([("schedule_name", sname), ("cron_expression", cron), ("asset_keys", assets),
                             ("execution_timezone", tz), ("default_status", "STOPPED"), ("if_running", "skip")])
        for k in ("calendar_condition", "holidays", "only_on_dates", "skip_dates", "start_date", "end_date"):
            if spec is not None and getattr(spec, k):
                attrs[k] = getattr(spec, k)
        item = Item("schedule", f"{j.key} {label}", artifact=f"schedule {sname}: `{cron}` {tz}", component="CronScheduleComponent", folder=j.folder)
        self.put(item, "CronScheduleComponent", attrs, self.docs[slug(j.folder)])
        self.r.items.append(item)
        it.notes.append(f"{label}: its own schedule `{cron}` (a tick is skipped while the last cycle still runs)")

    def _start_with(self, k, down):
        """The assets one event has to start: the job, and what follows it in the same run. Jobs that a rule, another event,
        their own schedule or an operator starts are left out, or they would run twice."""
        keys, stack = [], [k]
        while stack:
            x = stack.pop(0)
            if self.asset.get(x) and self.asset[x] not in keys and (x == k or self.mode.get(x) in ("scheduled", "manual_folder")):
                keys += [g for g in self.gates.get(x, []) if g not in keys] + [self.asset[x]]
                stack.extend(sorted(down.get(x, ())))
        return keys

    def event_start(self, j, it, down):
        name = self.asset[j.key]
        for trig_key, status, what in self.fail_paths[j.key]:
            src = self.asset.get(trig_key)
            if not src:
                continue
            trig = self._trigger_status("OK" if status == "OK" else "NOTOK", src)
            self.automations.append(_Doc("dagster_community_components.EventAutomationComponent", OrderedDict([
                ("name", slug(f"{name}__after_{src}")), ("description", f"Control-M: {what} when {trig_key} ends {status}"),
                ("default_status", "STOPPED"), ("when", [trig]), ("then", [OrderedDict([("type", "materialize"), ("asset_keys", self._start_with(j.key, {} if (j.key, trig_key) in self.run_alone else down))])])])))
            it.notes.append(f"starts when {trig_key} ends {status} ({what}): EventAutomationComponent materialize (starts stopped)")
            if status == "ANY":
                self.automations[-1].attrs["when"] = [self._trigger_status("OK", src), trig]
            elif status not in ("OK", "NOTOK"):
                it.notes.append(f"trigger status {status!r} is read as NOTOK")
                it.status = CAVEAT if it.status == CONVERTED else it.status

    def after_any_end(self, down):
        """A condition added whatever way the adder ends: the OK half is a dependency; when the adder fails, the jobs its
        run skipped are started by an event."""
        for k, trigs in self.also_fail.items():
            name = self.asset.get(k)
            if not name or self.mode.get(k) == "event":
                continue
            keys = self._start_with(k, down)
            for trig_key, what in trigs:
                src = self.asset.get(trig_key)
                if src:
                    self.automations.append(_Doc("dagster_community_components.EventAutomationComponent", OrderedDict([
                        ("name", slug(f"{name}__after_failed_{src}")), ("description", f"Control-M: {what} is added even when {trig_key} fails"),
                        ("default_status", "STOPPED"), ("when", [self._trigger_status("NOTOK", src)]),
                        ("then", [OrderedDict([("type", "materialize"), ("asset_keys", keys)])])])))
                    self.items[k].notes.append(f"{what} is added when {trig_key} ends OK or NOTOK: a dependency for OK, EventAutomationComponent for NOTOK (starts stopped)")

    # ---------------------------------------------------------------------------------------------------- run
    def run(self) -> Result:
        self.build_graph()
        self.break_loops()
        self.resolve_dummies()
        self.name_assets()
        self.plan_resources()
        for j in self.m.jobs:
            self.convert_job(j, self.docs[slug(j.folder)])
        jobs, down, sched = self.plan_schedules()
        for fname in self.m.folders:
            self.emit_schedules(fname, jobs, down, sched, self.docs[slug(fname)])
        self.emit_rules(jobs, sched, down)
        self.after_any_end(down)
        self.folder_events()
        # follow-on assets of rule-driven ones inside a folder that are still "scheduled" were already promoted
        self.r.items = [self.items[j.key] for j in self.m.jobs if j.key in self.items] + self.r.items
        for fname, f in self.m.folders.items():
            self.r.items.append(Item("folder", fname, artifact=f"group(s) {slug(fname)}*, defs/{slug(fname)}/", component="(folder of components)",
                                     notes=[f"{f.kind}, order method {f.order_method or 'Automatic'}" + (f", sub-folders {['/'.join(p) for p in f.sub_folders]}" if f.sub_folders else "")],
                                     folder=fname))
        self.wire_shared()
        self.r.files.update(self.project_files())
        return self.r

    def wire_shared(self):
        cond_docs = []
        if self.externals:
            assets = [OrderedDict([("key", k), ("description", d + ". Report a materialization when it is added: POST /report_asset_materialization/" + k),
                                   ("group_name", "controlm_conditions")]) for k, d in self.externals.items()]
            cond_docs.append(_Doc("dagster_community_components.ExternalAssetCatalogComponent", OrderedDict([("assets", assets)]),
                                  "Control-M conditions that no job in the export adds (another folder, another tool, an operator, ctmcontb)."))
            for k, d in self.externals.items():
                self.r.items.append(Item("condition", k.split("/", 1)[1], artifact=f"external asset {k}", component="ExternalAssetCatalogComponent",
                                         status=CAVEAT, notes=[d + "; whoever adds it in Control-M must report the asset's materialization to Dagster"]))
        if self.rules:
            cond_docs.append(_Doc("dagster_community_components.AutomationConditionApplicatorComponent",
                                  OrderedDict([("if_not_applied", "error"), ("rules", self.rules)]),
                                  "Jobs that wait for conditions from another folder, an external condition, or a job that does not run on a schedule.\n"
                                  "Applied by defs_with_automation_rules(__file__) in definitions.py; turn on the automation condition sensor."))
        if cond_docs:
            self.docs["ctm_conditions"] = cond_docs
        if self.automations:
            self.docs["ctm_actions"] = _merge_automations(self.automations)
        if self.gate_for:
            attrs = OrderedDict([("resource_key", GATE_KEY)])
            if self.gate_counters:
                attrs["counters"] = dict(self.gate_counters)
            self.r.gate = dict(self.gate_counters)
            self.docs["ctm_resources"] = [_Doc("dagster_community_components.ResourceGateResourceComponent", attrs,
                                               "Control-M quantitative and control resources that a Dagster pool cannot express (several units, several\n"
                                               "resources per job, shared / exclusive). Each counter is written with the largest quantity one job asks for:\n"
                                               "set it to the resource's maximum in Control-M (`ctm run resources::get`). The holds live in SQLite under\n"
                                               "$DAGSTER_HOME; for steps on several hosts add database_url_env_var (a Postgres URL in that env var).")]
            self.r.items.append(Item("resource", ", ".join(sorted(self.gated)), artifact=f"resource {GATE_KEY} (defs/ctm_resources)",
                                     component="ResourceGateResourceComponent", status=CAVEAT,
                                     notes=[f"counter capacities {dict(self.gate_counters)} are the largest quantity one job asks for: set the Control-M maximum"]
                                     if self.gate_counters else ["control resources only (locks need no capacity)"]))
        if self.sap_profiles:
            self.docs["sap_connections"] = [_Doc("dagster_community_components.SapRFCResourceComponent", a,
                                                 f"Control-M SAP connection profile {pn}") for pn, (_, a) in self.sap_profiles.items()]
        if self.bridge_jobs:
            self.docs["controlm_bridge"] = [_Doc("dagster_community_components.ControlMIntegrationComponent", OrderedDict([
                ("demo_mode", DRY), ("verify_ssl", True), ("endpoint", "{{ env.CTM_AAPI_ENDPOINT or '' }}"), ("group_name", "controlm_bridge"),
                ("partition_type", "none"), ("odate_format", "%Y%m%d"),
                ("controlm_user_env", "CTM_AAPI_USER"), ("controlm_password_env", "CTM_AAPI_PASSWORD"),
                ("max_retries", 0), ("partition_start_date", self.partition_start), ("jobs", self.bridge_jobs)]),
                "Application plug-in jobs that stay in Control-M: materializing one orders it (POST /run/order) and waits.")]
            for k in ("CTM_AAPI_ENDPOINT", "CTM_AAPI_USER", "CTM_AAPI_PASSWORD"):
                self.r.env[k] = "Control-M Automation API endpoint and credentials for the bridge"

    def project_files(self):
        files = {}
        pkg = self.pkg
        for d, docs in self.docs.items():
            if docs:
                files[f"src/{pkg}/defs/{d}/defs.yaml"] = _yaml_docs(docs)
        files[f"src/{pkg}/__init__.py"] = ""
        files[f"src/{pkg}/defs/__init__.py"] = ""
        files[f"src/{pkg}/definitions.py"] = (
            '"""Loads every defs.yaml under defs/ and applies the Control-M wait rules (AutomationConditionApplicatorComponent)."""\n'
            "from dagster_community_components import defs_with_automation_rules\n\n"
            "defs = defs_with_automation_rules(__file__)\n")
        files["pyproject.toml"] = f'''[project]
name = "{pkg}"
version = "0.1.0"
requires-python = ">=3.10"
dependencies = ["dagster>=1.11", "dagster-community-components[sql-asset,object-store-copy-asset,sftp]>={MIN_REGISTRY}"]
# SAP jobs (sap_job_trigger_asset) also need pyrfc, which builds against the SAP NW RFC SDK: install both on the code location

[dependency-groups]
dev = ["dagster-webserver", "dagster-dg-cli"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/{pkg}"]

[tool.dg]
directory_type = "project"

[tool.dg.project]
root_module = "{pkg}"
code_location_target_module = "{pkg}.definitions"
'''
        env_lines = ["# Names only, never values. Set these in your deployment's environment or secret store.",
                     "# CTM_DRY_RUN=1 renders commands, SQL and copies without running them (registry dry_run).", "CTM_DRY_RUN="]
        for k in sorted(self.r.env):
            env_lines.append(f"# {self.r.env[k]}\n{k}=")
        files[".env.example"] = "\n".join(env_lines) + "\n"
        return files


# -------------------------------------------------------------------------------------------------------- small helpers

def _q(s: str) -> str:
    if re.match(r"^[A-Za-z0-9_./:=@%+,{}$-]+$", s or ""):
        return s
    return "'" + str(s).replace("'", "'\\''") + "'"


def _interpreter(script: str, file_name: str):
    first = script.lstrip().splitlines()[0] if script.strip() else ""
    ext = Path(file_name).suffix.lower()
    if first.startswith("#!"):
        for name in ("bash", "ksh", "csh", "tcsh", "zsh", "perl", "python", "pwsh", "sh"):
            if re.search(rf"\b{name}\d*\b", first):
                return ("python" if name == "python" else name), None
    return {".sh": "bash", ".ksh": "ksh", ".csh": "csh", ".pl": "perl", ".py": "python", ".ps1": "powershell",
            ".bat": "cmd", ".cmd": "cmd"}.get(ext, "bash"), None


def _age_seconds(v: str):
    """Control-M file watcher age (e.g. 3Min, 2H, 1D, 1Y2M3D4H5Min) -> seconds; None when unreadable."""
    t = v.strip()
    if t.isdigit():
        return int(t) * 60
    units = {"y": 365 * 86400, "m": 30 * 86400, "d": 86400, "h": 3600, "min": 60}
    total, pos = 0, 0
    for mt in re.finditer(r"(\d+)\s*(min|y|m|d|h)", t, re.I):
        if mt.start() != pos:
            return None
        total += int(mt.group(1)) * units[mt.group(2).lower()]
        pos = mt.end()
    return total if pos == len(t) and pos else None


def _ft_command(v):
    """A file transfer pre/post command: a string, or {action, arg1, arg2} (form not seen in a public sample)."""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        act = v.get("action") or v.get("Action")
        if act:
            return " ".join(str(x) for x in [act, v.get("arg1") or v.get("Arg1"), v.get("arg2") or v.get("Arg2")] if x)
    return None


def _size(v: str) -> int:
    m = re.match(r"^\s*(\d+)\s*([KMGT]?B?)\s*$", str(v or "").upper())
    if not m:
        return 0
    return int(m.group(1)) * {"": 1, "B": 1, "K": 1024, "KB": 1024, "M": 1024 ** 2, "MB": 1024 ** 2, "G": 1024 ** 3, "GB": 1024 ** 3}.get(m.group(2), 1)


def _glob_to_re(p: str) -> str:
    return re.escape(p).replace(r"\*", ".*").replace(r"\?", ".")


def _tokens(s: str, tz: str = "UTC") -> str:
    """Event-automation templates have their own placeholders: a date becomes {timestamp@<zone>:<format>} (when the sensor
    looked, seconds after the job ended); {logical_date} is empty for runs an automation rule or a person starts."""
    formats = {"ds": "%Y-%m-%d", "ts": "%Y-%m-%d %H:%M:%S"}

    def one(m):
        name, rest = m.group(1), re.sub(r"^:[+-]\d+d", "", m.group(2) or "").lstrip(":")
        return "{run_id}" if name == "run_id" else "{timestamp@" + tz + ":" + (rest or formats.get(name, "%Y%m%d")) + "}"

    s = re.sub(r"\{(ds|ts|run_id|prev_ds_nodash|next_ds_nodash|ds_nodash)(:[^}]*)?\}", one, s)
    return re.sub(r"\{(try_number|retry_number)\}", "?", s)


def _codes(status):
    """Exit codes of an On statement: "4", ">4", ">=4", "Even", "Odd" -> a list; [] when it is not about exit codes."""
    t = str(status or "").replace(" ", "").upper()
    m = re.match(r"^(<|>|<=|>=|!=|<>)?(\d+)$", t)
    if m:
        n, op = int(m.group(2)), m.group(1)
        test = {None: lambda x: x == n, "<": lambda x: x < n, ">": lambda x: x > n, "<=": lambda x: x <= n, ">=": lambda x: x >= n}.get(op, lambda x: x != n)
        return [x for x in range(256) if test(x)] if op else [n]
    return {"EVEN": list(range(2, 256, 2)), "ODD": list(range(1, 256, 2))}.get(t, [])


def _exec_seconds(n):
    """Seconds of a "runs longer than" notification: XML TIME=">180" (minutes), JSON Criteria LessThan / GreaterThan with Value / HH:MM."""
    raw, crit = str(n.get("Value") or n.get("Time") or "").strip(), str(n.get("Criteria", "")).lower()
    if "%" in raw or raw.startswith(("<", "+", "-")) or crit and "greater" not in crit:
        return 0
    m = re.match(r"^>?\s*(\d{1,3}):(\d{2})$", raw)
    if m:
        return int(m.group(1)) * 3600 + int(m.group(2)) * 60
    m = re.match(r"^>?\s*(\d+)$", raw)
    return int(m.group(1)) * 60 if m else 0


def _days(res):
    """The day part of a job's schedule (cron day fields + calendar), without the time of day."""
    return tuple((tuple(s.cron.split()[2:]), s.calendar_condition, tuple(s.holidays), s.end_date, tuple(s.only_on_dates), s.start_date, tuple(s.skip_dates)) for s in res.specs) + (tuple(res.gate_weekdays), res.manual)


def _merge_automations(docs):
    """One EventAutomation per distinct action: the same On-Do mail on many jobs becomes one automation over all of them."""
    merged = OrderedDict()
    for d in docs:
        a = d.attrs
        kinds = [{k: v for k, v in t.items() if k != "asset_keys"} for t in a["when"]]
        key = json.dumps([kinds, a["then"]], sort_keys=True, default=str)
        merged.setdefault(key, []).append(d)
    out = []
    for same in merged.values():
        d = same[0]
        if len(same) > 1:
            when = [OrderedDict(t) for t in d.attrs["when"]]
            for i, t in enumerate(when):
                if "asset_keys" in t:
                    t["asset_keys"] = sorted({k for x in same for k in x.attrs["when"][i]["asset_keys"]})
            attrs = OrderedDict(d.attrs)
            attrs["name"] = f"controlm_{d.attrs['then'][0]['type']}_on_{when[0]['type']}_{len(out) + 1}"
            attrs["description"] = f"Same On-Do action on {len(same)} jobs: " + " | ".join(x.attrs["description"] for x in same)
            attrs["when"] = when
            d = _Doc(d.typ, attrs, d.comment)
        out.append(d)
    return out


def convert(model: Model, **kw) -> Result:
    return Converter(model, **kw).run()
