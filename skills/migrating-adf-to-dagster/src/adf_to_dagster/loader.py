"""Read a folder of ADF JSON into a Factory.

Two layouts, mixed freely in one folder:
  * git-integration files: one JSON per object (pipeline/, trigger/, dataset/, linkedService/, dataflow/)
  * ARM export (ARMTemplateForFactory.json): resources[] of type Microsoft.DataFactory/factories/<kind>
  * a Synapse workspace (its git repo, or TemplateForWorkspace.json: Microsoft.Synapse/workspaces/<kind>) and Fabric git-integration item folders
    (`<name>.DataPipeline/pipeline-content.json` beside a `.platform` file): see platforms.py

Secrets never reach the model: SecureString values, Key Vault secret references' values and any key that looks like a credential are
dropped here (the Key Vault secret *name* is kept so the report can say what to set).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import platforms
from .model import Dataset, Factory, LinkedService, Pipeline, Trigger, parse_activities

_SECRET_KEY = re.compile(r"(password|pwd|secret|accountkey|sastoken|sasuri|connectionstring|serviceprincipalkey|apikey|api_key|credential|encryptedcredential)", re.I)
_CRED_KIND = {"ServicePrincipalKey", "ServicePrincipalCert"}      # values of *CredentialType: the kind of credential, never the credential itself
_PARAM = re.compile(r"^\[parameters\('([^']+)'\)\]$")


def redact(o, counter: list[int]):
    """Copy of o with secrets removed; counter[0] counts the drops."""
    if isinstance(o, dict):
        t = o.get("type")
        if t == "SecureString":
            counter[0] += 1
            return {"redacted": "SecureString"}
        if t == "AzureKeyVaultSecret":
            counter[0] += 1
            return {"redacted": "AzureKeyVaultSecret", "secretName": o.get("secretName"), "store": (o.get("store") or {}).get("referenceName")}
        out = {}
        for k, v in o.items():
            if k.lower().endswith("credentialtype") and v in _CRED_KIND:
                out[k] = v
            elif _SECRET_KEY.search(k) and isinstance(v, str) and v:
                counter[0] += 1
                out[k] = "<redacted>"
            else:
                out[k] = redact(v, counter)
        return out
    if isinstance(o, list):
        return [redact(v, counter) for v in o]
    return o


class _Arm:
    """Resolve [parameters('x')] strings from the template's own default values."""

    def __init__(self, template: dict, factory: Factory, source: str):
        self.params = {k: (v or {}).get("defaultValue") for k, v in (template.get("parameters") or {}).items()}
        self.has_default = {k for k, v in (template.get("parameters") or {}).items() if isinstance(v, dict) and "defaultValue" in v}
        self.factory, self.source, self.unresolved = factory, source, set()

    def resolve(self, o):
        if isinstance(o, str):
            m = _PARAM.match(o)
            if m:
                p = m.group(1)
                if p in self.has_default:
                    return self.resolve(self.params[p])
                self.unresolved.add(p)
                return o
            if o.startswith("[") and o.endswith("]") and not o.startswith("[["):
                self.unresolved.add(o)
            return o
        if isinstance(o, dict):
            return {k: self.resolve(v) for k, v in o.items()}
        if isinstance(o, list):
            return [self.resolve(v) for v in o]
        return o


def _object_name(raw) -> str:
    raw = str(raw or "")
    m = re.search(r"'/([^']+)'\)\]$", raw)
    if m:
        return m.group(1)
    return raw.rsplit("/", 1)[-1]


def _add_pipeline(f: Factory, name: str, props: dict, source: str) -> None:
    notes = []
    if "synapse" in f.platforms and isinstance(props.get("activities"), list):
        props = platforms.normalize_synapse_pipeline(f, props)
    params, variables = props.get("parameters"), props.get("variables")
    if isinstance(params, str):
        notes.append(f"pipeline parameters are the deploy-time value {params} and could not be resolved")
        params = {}
    if isinstance(variables, str):
        notes.append(f"pipeline variables are the deploy-time value {variables} and could not be resolved")
        variables = {}
    acts = props.get("activities")
    if isinstance(acts, str):
        notes.append(f"activities are the deploy-time value {acts} and could not be resolved")
    folder = (props.get("folder") or {}).get("name", "") if isinstance(props.get("folder"), dict) else ""
    f.pipelines[name] = Pipeline(
        name=name, parameters=params or {}, variables=variables or {}, activities=parse_activities(acts),
        folder=folder, description=props.get("description", "") or "", concurrency=props.get("concurrency"), notes=notes,
        annotations=[str(a) for a in props.get("annotations") or [] if isinstance(a, (str, int, float))] if isinstance(props.get("annotations"), list) else [])


def _add_trigger(f: Factory, name: str, props: dict) -> None:
    refs = []
    for p in (props.get("pipelines") or ([props["pipeline"]] if isinstance(props.get("pipeline"), dict) else [])):
        if isinstance(p, dict):
            ref = (p.get("pipelineReference") or {}).get("referenceName")
            if ref:
                refs.append({"name": ref, "parameters": p.get("parameters") or {}})
    f.triggers[name] = Trigger(name=name, type=props.get("type", ""), state=props.get("runtimeState", ""),
                               pipelines=refs, props=props.get("typeProperties") or {})


def _add_linked_service(f: Factory, name: str, props: dict) -> None:
    n = [0]
    tp = redact(props.get("typeProperties") if isinstance(props.get("typeProperties"), dict) else {}, n)
    via = (props.get("connectVia") or {}).get("referenceName", "") if isinstance(props.get("connectVia"), dict) else ""
    f.linked_services[name] = LinkedService(name=name, type=props.get("type", ""), props=tp, connect_via=via, redacted=n[0],
                                            parameters=props.get("parameters") if isinstance(props.get("parameters"), dict) else {})


def _add_dataset(f: Factory, name: str, props: dict) -> None:
    ls = (props.get("linkedServiceName") or {}).get("referenceName", "") if isinstance(props.get("linkedServiceName"), dict) else ""
    n = [0]
    tp = redact(props.get("typeProperties") if isinstance(props.get("typeProperties"), dict) else {}, n)
    lsref = props.get("linkedServiceName") if isinstance(props.get("linkedServiceName"), dict) else {}
    f.datasets[name] = Dataset(name=name, type=props.get("type", ""), linked_service=ls, props=tp, parameters=props.get("parameters") or {},
                               ls_parameters=lsref.get("parameters") if isinstance(lsref.get("parameters"), dict) else {})


def _add_globals(f: Factory, props: dict) -> None:
    """The factory's global parameters (properties.globalParameters): name -> {type, value}. A value still written as a deploy-time expression is left out."""
    for name, spec in (props.get("globalParameters") or {}).items() if isinstance(props.get("globalParameters"), dict) else []:
        if not isinstance(spec, dict) or "value" not in spec:
            continue
        v = spec["value"]
        if isinstance(v, str) and v.startswith("[") and v.endswith("]") and not v.startswith("[["):
            f.warnings.append(f"global parameter {name}: its value is the deploy-time expression {v} and was left out")
            continue
        f.global_parameters[str(name)] = {"type": str(spec.get("type") or "String"), "value": v}


def _native(f: Factory, d: dict, hint: str, source: str) -> bool:
    props, name = d.get("properties"), d.get("name")
    if not isinstance(props, dict) or not name:
        return False
    ptype = str(props.get("type", ""))
    if hint == "pipeline" or ("activities" in props and not hint):
        _add_pipeline(f, name, props, source)
    elif hint == "trigger" or ptype.endswith("Trigger"):
        _add_trigger(f, name, props)
    elif hint == "dataflow" or ptype in ("MappingDataFlow", "WranglingDataFlow", "Flowlet"):
        f.data_flows[name] = ptype
        f.data_flow_defs[name] = props.get("typeProperties") or {}
    elif hint in platforms.SYNAPSE_ARTIFACT_DIRS:
        platforms.synapse_artifact(f, platforms.SYNAPSE_ARTIFACT_DIRS[hint], name, props, source)
    elif hint == "factory" or (not hint and "globalParameters" in props):
        _add_globals(f, props)
    elif hint == "dataset" or (not hint and "linkedServiceName" in props and "activities" not in props):
        _add_dataset(f, name, props)
    elif hint == "linkedservice" or (not hint and "typeProperties" in props):
        _add_linked_service(f, name, props)
    else:
        return False
    return True


def _synapse_hints(root: Path, files: list[Path], f: Factory) -> None:
    """A Synapse workspace is recognized by its artifact folders, publish_config.json, its default linked services or a workspace template."""
    if root.is_dir() and ((root / "publish_config.json").exists() or any(p.parent.name.lower() in platforms.SYNAPSE_ARTIFACT_DIRS for p in files)
                          or any(p.parent.name.lower() == "linkedservice" and "-WorkspaceDefault" in p.name for p in files)):
        f.mark_platform("synapse")
    for p in files:
        if p.name.lower() in ("templateforworkspace.json",):
            f.mark_platform("synapse")


def load(path: str | Path) -> Factory:
    root = Path(path)
    files = [root] if root.is_file() else sorted(root.rglob("*.json"))
    f = Factory()
    fabric_dirs = platforms.load_fabric(root, f) if root.is_dir() else set()
    _synapse_hints(root, files, f)
    if "synapse" in f.platforms:
        # the default linked services name the workspace; read linked services first so pipelines can use the name
        for p in files:
            if p.parent.name.lower() == "linkedservice":
                m = re.match(r"^(.+)-WorkspaceDefault(Storage|SqlServer)\.json$", p.name)
                if m:
                    f.workspace = m.group(1)
                    break
    for p in files:
        if p.name in ("manifest.json", "publish_config.json", "template-parameters-definition.json") or "node_modules" in p.parts:
            continue
        if any(d in p.parents for d in fabric_dirs):
            continue
        if p.parent.name.lower() in ("integrationruntime", "credential", "managedvirtualnetwork", "managedprivateendpoint"):
            continue                                                     # not linked services: the network path and identities are CUTOVER.md questions
        try:
            d = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            f.warnings.append(f"{p}: not readable as JSON ({e})")
            continue
        if not isinstance(d, dict):
            continue
        if isinstance(d.get("resources"), list):
            if any(isinstance(r, dict) and str(r.get("type", "")).startswith("Microsoft.Synapse/") for r in d["resources"]):
                f.mark_platform("synapse")
            arm = _Arm(d, f, str(p))
            if "synapse" in f.platforms and not f.workspace and isinstance(arm.params.get("workspaceName"), str):
                f.workspace = arm.params["workspaceName"]
            for r in d["resources"]:
                if not isinstance(r, dict):
                    continue
                kind = str(r.get("type", "")).rsplit("/", 1)[-1].lower()
                name, props = _object_name(r.get("name")), arm.resolve(r.get("properties") or {})
                if not isinstance(props, dict):
                    continue
                if kind == "pipelines":
                    _add_pipeline(f, name, props, str(p))
                elif kind == "triggers":
                    _add_trigger(f, name, props)
                elif kind == "datasets":
                    _add_dataset(f, name, props)
                elif kind == "linkedservices":
                    _add_linked_service(f, name, props)
                elif kind == "factories":
                    _add_globals(f, props)
                elif kind in platforms.SYNAPSE_ARM_KINDS:
                    platforms.synapse_artifact(f, platforms.SYNAPSE_ARM_KINDS[kind], name, props, str(p))
                elif kind == "dataflows":
                    f.data_flows[name] = str(props.get("type", ""))
                    f.data_flow_defs[name] = props.get("typeProperties") or {}
            if arm.unresolved:
                f.warnings.append(f"{p.name}: {len(arm.unresolved)} deploy-time value(s) have no default in the template and were left as written: {', '.join(sorted(arm.unresolved)[:8])}")
            continue
        hint = {"pipeline": "pipeline", "trigger": "trigger", "dataset": "dataset", "linkedservice": "linkedservice", "dataflow": "dataflow", "factory": "factory",
                **{k: k for k in platforms.SYNAPSE_ARTIFACT_DIRS}}.get(p.parent.name.lower(), "")
        _native(f, d, hint, str(p))
    if "synapse" in f.platforms and not f.workspace:
        f.workspace = platforms.synapse_workspace_name(f)
    for name, props in f.fabric_pipelines.items():
        _add_pipeline(f, name, platforms.normalize_fabric_pipeline(f, name, props), "fabric")
        f.pipelines[name].description = f.pipelines[name].description or ""
    for name, sch in f.fabric_schedules.items():
        platforms.fabric_schedule_triggers(f, name, sch)
    return f
