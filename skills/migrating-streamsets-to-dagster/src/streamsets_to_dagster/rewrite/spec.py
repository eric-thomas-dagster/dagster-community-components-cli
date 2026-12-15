"""Deterministic, facts-only specification of each StreamSets pipeline: the input of the rewrite route.

`build_specs(estate)` returns one spec dict per pipeline and an estate dict. Everything in a spec is read from the loaded pipeline (what StreamSets holds) and from what
the converter does with it today (each stage translated or stubbed, the caveats, the trigger, the lineage it declares). Purpose is stated only as what the facts show
and is marked inferred. The same export gives the same output (no timestamps, sorted where order carries no meaning). No secret value is written: the loader already
drops credential literals, and a configuration or parameter whose name looks like a credential is replaced here too; connections are environment variable NAMES only.

Format, aligned with the Airflow and RunMyJobs skills' rewrite routes: `rewrite/<unit>.spec.json` (this dict) and `rewrite/<unit>.spec.md` (the same facts as markdown),
`ESTATE.md` / `estate.json`, then `<unit>.prompt.md` and `<unit>.gates.json` from the later steps. The unit is a pipeline; `unit_id` is its slug.
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..convert import convert
from ..cutover import pipeline_env
from ..manifest import build_manifest
from ..model import Estate, Pipeline, Stage, slug

SPEC_VERSION = 1
PLACEHOLDER = "<redacted>"
SECRET_NAME = re.compile(r"pass(word|wd)?\b|password|secret|token|api_?key|credential|private_?key|\bauth\b", re.I)
# configuration keys whose value is code or a query the rewrite must keep verbatim (or say `reimplemented`)
TEXT_KEY = re.compile(r"(?i)(^|\.)(query|sqlQuery|soqlQuery|sql|queries|script|initScript|destroyScript|scriptConf\.script|preconditions?|hql|hiveQueries)$")
ERROR_DEST = {"ToErrorNullDTarget": "discards error records (they are counted, written nowhere)", "ToErrorLocalFSDTarget": "writes error records to files on the Data Collector host",
              "ToErrorKafkaDTarget": "writes error records to a Kafka topic", "ToErrorS3DTarget": "writes error records to S3", "ToErrorSdcRpcDTarget": "sends error records to another pipeline",
              "ToErrorElasticSearchDTarget": "writes error records to Elasticsearch", "ToErrorAmazonS3DTarget": "writes error records to S3"}
# configuration keys the spec states elsewhere (record handling) or that carry no behaviour
NOISE_KEY = {"stageOnRecordError", "stageRequiredFields", "stageRecordPreconditions"}


ENV_RULES = [
    "a credential-like runtime parameter `X` is read from `SDC_SECRET_X` (the export never carries its value)",
    "any other runtime parameter `X` takes its exported default unless `SDC_PARAM_X` is set",
    "a credential removed from a stage's configuration is read from `SDC_SECRET_<STAGE>_<NAME>` (stage instance upper-cased, e.g. `SDC_SECRET_JDBCPRODUCER_01_PASSWORD`)",
    "`SDC_SQLALCHEMY_URL_<STAGE>` (when set) overrides the URL the converter builds from the stage's JDBC URL, user and password",
    "`SDC_CONN_<RESOURCE>_*` names belong to the shared resources the converter writes in `defs/resources.py` (one per connection several stages share)",
    "read the same names with the same precedence, so one deployment environment serves the converter's output and the rewrite during cutover; do not invent new names",
]
DEFAULT_ON_ERROR = "TO_ERROR"     # Data Collector's default for On Record Error when the export leaves it unset
PARAM_REF = re.compile(r"\$\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}")


def _params_used(conf: dict, names: set[str]) -> list[str]:
    """Runtime parameters a stage's configuration references as `${NAME}`."""
    found = set()
    for v in conf.values():
        found |= {m for m in PARAM_REF.findall(json.dumps(v, default=str)) if m in names}
    return sorted(found)


def _secret(name: str) -> bool:
    return bool(SECRET_NAME.search(name))


def _empty(v: Any) -> bool:
    return v in (None, "", [], {})


FORMAT_PREFIX = {"DELIMITED": ("csv",), "JSON": ("json",), "XML": ("xml",), "TEXT": ("text", "useCustomDelimiter", "customDelimiter", "includeCustomDelimiter"),
                 "AVRO": ("avro", "schema"), "PROTOBUF": ("protobuf", "messageType", "isDelimited"), "LOG": ("log", "grok", "regex", "apache", "cef", "enableLog4j"),
                 "WHOLE_FILE": ("wholeFile", "verifyChecksum"), "EXCEL": ("excel",), "DATAGRAM": ("datagram", "netflow", "typesDb", "authFile", "maxTemplate", "templateCache"),
                 "BINARY": ("binary",), "SDC_JSON": (), "PARQUET": ("parquet",)}
COMMON_FORMAT = ("charset", "compression", "filePatternInArchive", "removeCtrlChars", "onParseError")


def _format_key_relevant(k: str, conf: dict) -> bool:
    """A data-format setting is kept only when it belongs to the stage's selected data format (the export carries every format's defaults)."""
    head, _, leaf = k.rpartition(".")
    if not head.endswith("dataFormatConfig") and not head.endswith("dataGeneratorFormatConfig"):
        return True
    fmt = next((v for kk, v in conf.items() if kk.rpartition(".")[2] == "dataFormat" and isinstance(v, str)), None)
    if fmt not in FORMAT_PREFIX:
        return True
    if leaf.startswith("csvCustom") and next((v for kk, v in conf.items() if kk.rpartition(".")[2] == "csvFileFormat"), None) != "CUSTOM":
        return False                                  # custom delimiter/escape/quote apply only to the CUSTOM csv format
    return leaf.startswith(FORMAT_PREFIX[fmt] + COMMON_FORMAT)


def _clean_conf(conf: dict) -> dict:
    out = {}
    for k in sorted(conf):
        v = conf[k]
        if k in NOISE_KEY or (_empty(v) and v != []) or not _format_key_relevant(k, conf):      # an empty list is a fact (no partitions, all tables)
            continue
        out[k] = PLACEHOLDER if _secret(k.rsplit(".", 1)[-1]) and isinstance(v, str) and not v.startswith("${") else v
    return out


def _texts(s: Stage) -> list[dict]:
    """Queries and scripts in a stage's configuration, verbatim."""
    out = []
    for k in sorted(s.conf):
        if not TEXT_KEY.search(k):
            continue
        vals = s.conf[k] if isinstance(s.conf[k], list) else [s.conf[k]]
        for i, v in enumerate(vals):
            if isinstance(v, dict):
                v = next((x for x in v.values() if isinstance(x, str)), "")
            if isinstance(v, str) and len(v.strip()) >= 8 and (" " in v.strip() or "\n" in v):
                out.append({"id": f"{s.instance}:{k}" + (f"[{i}]" if len(vals) > 1 else ""), "stage": s.instance, "key": k, "text": v})
    return out


def norm_text(text: str) -> str:
    """Comparison form of a query or script: whitespace collapsed and parameter references (${X}, {X}, :x) written as <x>."""
    t = re.sub(r"\$\{\s*([\w.:'()/ -]+?)\s*\}|\{(\w+)\}", lambda m: f"<{(m.group(1) or m.group(2)).strip().lower()}>", text or "")
    return " ".join(t.split())


def _lane_table(p: Pipeline, s: Stage) -> list[dict]:
    """For a stage with several output lanes (a Stream Selector): each lane, its predicate when it has one, and the stages that read it."""
    if len(s.outputs) < 2:
        return []
    preds = {}
    for k, v in s.conf.items():
        if k.rpartition(".")[2] == "lanePredicates" and isinstance(v, list):
            preds = {d.get("outputLane"): d.get("predicate") for d in v if isinstance(d, dict)}
    readers = {lane: [t.instance for t in p.stages if lane in t.inputs] for lane in s.outputs}
    return [{"lane": lane, "predicate": preds.get(lane), "consumers": readers[lane]} for lane in s.outputs]


def _lanes(p: Pipeline) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """(data consumers, event consumers) of each stage."""
    data: dict[str, list[str]] = {s.instance: [] for s in p.stages}
    events: dict[str, list[str]] = {s.instance: [] for s in p.stages}
    for s in p.stages:
        for ln in s.inputs:
            for t in p.stages:
                if ln in t.outputs and s.instance not in data[t.instance]:
                    data[t.instance].append(s.instance)
                if ln in t.events and s.instance not in events[t.instance]:
                    events[t.instance].append(s.instance)
    return data, events


def _stage_note(instance: str, meta: dict) -> tuple[str, list[str]]:
    stub = next((w for i, w in meta.get("stubs", []) if i == instance), None)
    notes = [c.split(": ", 1)[1] for c in meta.get("caveats", []) if isinstance(c, str) and c.startswith(instance + ": ")]
    return ("stub" if stub else "translated"), ([stub] if stub else []) + notes


def _purpose(p: Pipeline, stages: list[dict], meta: dict) -> list[dict]:
    """What the facts show the pipeline does; every line is marked as fact or inferred."""
    origins = [s for s in stages if s["role"] == "origin"]
    dests = [s for s in stages if s["role"] == "destination"]
    out = []
    if p.description.strip():
        out.append({"text": f"Pipeline description: {p.description.strip()}", "basis": "fact"})
    if origins or dests:
        out.append({"text": f"Reads from {', '.join(s['class'] for s in origins) or 'no origin'} and writes to {', '.join(s['class'] for s in dests) or 'no destination'}.", "basis": "fact"})
    procs = [s["class"] for s in stages if s["role"] == "processor"]
    if procs:
        out.append({"text": f"Transforms records with {len(procs)} processor(s): {', '.join(procs)}.", "basis": "fact"})
    if meta.get("lineage", {}).get("sources"):
        out.append({"text": f"Likely moves data from {', '.join(meta['lineage']['sources'])} into its destination(s).", "basis": "inferred"})
    return out


def build_unit(p: Pipeline, meta: dict, manifest: dict, by_asset: dict[str, str]) -> dict:
    data, events = _lanes(p)
    stages, texts, pairs = [], [], []
    for s in p.topo():
        emitted, notes = _stage_note(s.instance, meta)
        ups = p.upstream(s)
        pairs += [[u, s.instance] for u in ups]
        stages.append({
            "instance": s.instance, "class": s.cls, "stage_name": s.stage_name, "library": s.library, "role": s.role,
            "upstream": ups, "consumers": data[s.instance], "event_consumers": events[s.instance],
            "on_record_error": s.on_error or f"{DEFAULT_ON_ERROR} (not set in the export: the Data Collector default)", "lanes": _lane_table(p, s),
            "params_used": _params_used(s.conf, set(p.constants)), "preconditions": list(s.preconditions), "required_fields": s.conf.get("stageRequiredFields") or [],
            "conf": _clean_conf(s.conf), "converter": emitted, "converter_notes": notes,
        })
        texts += _texts(s)
    params = {k: (PLACEHOLDER if k in p.secret_constants or _secret(k) else v) for k, v in sorted(p.constants.items())}
    asset = meta.get("asset") or f"ss_{slug(p.title)}"
    ups = [{"pipeline": by_asset.get(a, a), "asset": a} for a in meta.get("upstream_pipelines", [])]
    sources = [x for x in meta.get("lineage", {}).get("sources", []) if x not in {u["asset"] for u in ups}]
    units = [u for u in manifest["units"] if u["source"] == p.title or u["source"].startswith(p.title + " / ")]
    trigger = meta.get("trigger", "")
    schedules = [{"cron": meta["schedule"][0], "basis": meta["schedule"][1] if len(meta["schedule"]) > 1 else ""}] if meta.get("schedule") else []
    events = {k: v for k, v in (("start_event", p.start_event_stage), ("stop_event", p.stop_event_stage)) if v and "Null" not in v}
    accounting = [s["instance"] for s in stages]
    accounting += ["error_handling"] + (["trigger"] if trigger else []) + (["retry"] if p.should_retry else []) + sorted(events)
    retries = (None if p.retry_attempts < 0 else p.retry_attempts) if p.should_retry else 0
    must = [
        "every record path: which stage feeds which (data and event lanes), what each processor does to a record, which records each destination receives",
        "record error handling per stage (On Record Error: TO_ERROR / DISCARD / STOP_PIPELINE) and the pipeline error destination: a record sent to error must not reach a destination",
        "stage preconditions and required fields (a record failing them is handled per the stage's On Record Error)",
        "queries and scripts verbatim (or reimplemented with the reason stated)",
        "incremental state: where a run starts (offset, last object, last modified) so a second run does not re-read or re-write what the first did",
        f"lineage: the pipeline output asset `{asset}` and its inputs ({', '.join(f'`{x}`' for x in [*sources, *(u['asset'] for u in ups)]) or 'none declared'})",
        "connections and secrets by environment variable name, never a value",
    ]
    if trigger:
        must.append({"automation": "runs after its upstream pipeline asset(s) materialize", "sensor": "starts when the origin has new input (a sensor)",
                     "schedule": "runs on a schedule (the cron is not in the export; keep it stopped by default)"}.get(trigger, trigger))
    return {
        "spec_version": SPEC_VERSION, "unit": p.title, "unit_id": slug(p.title), "product": p.product, "execution_mode": p.execution_mode,
        "description": p.description, "labels": list(p.labels), "creator": p.creator,
        "workload": {"shape": meta.get("shape", ""), "streaming": [list(x) if isinstance(x, (list, tuple)) else x for x in meta.get("streaming", [])], "trigger": trigger},
        "parameters": params, "secret_parameters": sorted(p.secret_constants),
        "connections": _connections(manifest.get("connections", {}).get(p.title, []), stages, p),
        "environment": {"names": pipeline_env(p.title, manifest.get("connections", {}), meta), "rules": ENV_RULES},
        "stages": stages, "error_destination": {"class": p.error_stage, "meaning": ERROR_DEST.get(p.error_stage, "writes error records to the system this stage names; keep them there or in an equivalent store")},
        "event_stages": events,
        "texts": texts, "purpose": _purpose(p, stages, meta),
        "converter": {"asset": asset, "status": meta.get("status", ""), "module": meta.get("module", ""), "stubs": [list(x) for x in meta.get("stubs", [])],
                      "caveats": list(meta.get("caveats", [])), "coverage": meta.get("coverage", {}), "kinds": list(meta.get("kinds", [])),
                      "component_plan": meta.get("component_plan", {})},
        "expected": {"asset": asset, "order_pairs": pairs, "upstream_assets": [u["asset"] for u in ups], "lineage_sources": sources,
                     "upstream_pipelines": ups, "schedules": schedules, "retries": retries, "pool": meta.get("pool", ""), "trigger": trigger},
        "accounting": accounting, "must_preserve": must,
        "acceptable_differences": [
            "asset boundaries inside the pipeline (one asset, or one per data product), as long as the output asset key and its inputs are kept",
            "records as DataFrames instead of one record at a time, when every record keeps its path and error handling",
            "a registry component in place of hand-written code for a stage",
            "Dagster-native error reporting (asset checks, run failure) in place of the error destination, when records sent to error are still counted and kept out of destinations",
        ],
        "manifest_units": [u["id"] for u in units],
    }


def _connections(rows: list[dict], stages: list[dict], p: Pipeline) -> list[dict]:
    by = {s["instance"]: s for s in stages}
    out = []
    for r in rows:
        used = by.get(r["stage"], {}).get("params_used", [])
        out.append({**r, "secret_params": [f"SDC_SECRET_{k}" for k in used if k in p.secret_constants or _secret(k)],
                    "params": [f"SDC_PARAM_{k}" for k in used if not (k in p.secret_constants or _secret(k))]})
    return out


def build_estate(specs: dict[str, dict]) -> dict:
    ups = {t: [u["pipeline"] for u in s["expected"]["upstream_pipelines"]] for t, s in specs.items()}
    conns: dict[str, list[str]] = {}
    for t, s in specs.items():
        for c in s["connections"]:
            for e in c.get("env", []):
                if not e.startswith("SDC_SECRET_"):
                    conns.setdefault(e, []).append(t)
    return {"spec_version": SPEC_VERSION, "units": sorted(specs), "upstream": ups,
            "shared_connections": {k: sorted(set(v)) for k, v in sorted(conns.items()) if len(set(v)) > 1},
            "unit_ids": {t: s["unit_id"] for t, s in specs.items()}}


def build_specs(est: Estate, pkg: str = "streamsets_migrated") -> tuple[dict[str, dict], dict, dict]:
    result = convert(est, pkg)
    manifest = build_manifest(result)
    metas = result.meta.get("pipelines", {})
    by_asset = {m.get("asset"): t for t, m in metas.items()}
    specs = {t: build_unit(p, metas.get(t, {}), manifest, by_asset) for t, p in est.pipelines.items()}
    return specs, build_estate(specs), manifest


def _j(v: Any) -> str:
    s = json.dumps(v, ensure_ascii=False, default=str)
    return s if len(s) <= 4000 else s[:4000] + f" ... ({len(s) - 4000} more characters in the .spec.json)"


def render_spec_md(s: dict) -> str:
    ex = s["expected"]
    L = [f"# Spec: StreamSets pipeline `{s['unit']}` (unit `{s['unit_id']}`)", "",
         f"- Product: {s['product']}; execution mode: {s['execution_mode'] or 'not set'}; workload: {s['workload']['shape'] or 'unknown'}"
         + (f"; continuous origins: {_j(s['workload']['streaming'])}" if s["workload"]["streaming"] else ""),
         f"- Output asset (keep this key): `{ex['asset']}`; inputs: {', '.join(f'`{x}`' for x in [*ex['lineage_sources'], *ex['upstream_assets']]) or 'none declared'}",
         f"- Trigger: {ex['trigger'] or 'none (manual)'}" + (f"; upstream pipelines: {', '.join(u['pipeline'] for u in ex['upstream_pipelines'])}" if ex["upstream_pipelines"] else "")
         + (f"; schedule: `{ex['schedules'][0]['cron']}` (the converter's default cron: the export carries none; {ex['schedules'][0]['basis']})" if ex["schedules"] else ""),
         f"- Retry on error: {'no' if ex['retries'] == 0 else 'forever' if ex['retries'] is None else str(ex['retries']) + ' attempt(s)'}; pool: {ex['pool'] or 'none'}",
         f"- Error destination: {s['error_destination']['class'] or 'not set'} ({s['error_destination']['meaning']})",
         f"- Pipeline event stages: {', '.join(f'{k}: {v}' for k, v in s['event_stages'].items()) or 'none'}",
         f"- Labels: {', '.join(s['labels']) or 'none'}; creator: {s['creator'] or 'unknown'}", ""]
    L += ["## Purpose (facts, and inferences marked)", ""] + [f"- ({p['basis']}) {p['text']}" for p in s["purpose"]] + [""]
    L += ["## Runtime parameters", ""] + ([f"- `{k}` = {_j(v)}" for k, v in s["parameters"].items()] or ["- none"])
    L += ["", "Secret parameters (values not in the export): " + (", ".join(f"`{x}` (`SDC_SECRET_{x}`)" for x in s["secret_parameters"]) or "none"), ""]
    L += ["## Connections and environment variables (names only)", ""]
    for c in s["connections"]:
        names = [*c.get("env", []), *c.get("secret_params", []), *c.get("params", [])]
        L.append(f"- `{c['stage']}` ({c['kind']}): {', '.join(f'`{e}`' for e in names) or 'none'}" + (f"; suggested registry resource id `{c['resource']}`" if c.get("resource") else ""))
    if not s["connections"]:
        L.append("- no stage talks to a service the converter recognises")
    env = s.get("environment") or {}
    L += ["", "Every name the converter's output reads for this pipeline (its `.env.example`): " + (", ".join(f"`{n}`" for n in env.get("names", [])) or "none"), "", "Naming rules:"]
    L += [f"- {r}" for r in env.get("rules", [])]
    L += ["", "## Record graph (stages in dependency order)", ""]
    for st in s["stages"]:
        L += [f"### `{st['instance']}`: {st['class']} ({st['role']})", "",
              f"- Upstream: {', '.join(f'`{u}`' for u in st['upstream']) or 'none'}; feeds: {', '.join(f'`{u}`' for u in st['consumers']) or 'none'}"
              + (f"; events go to: {', '.join(f'`{u}`' for u in st['event_consumers'])}" if st["event_consumers"] else ""),
              f"- On record error: {st['on_record_error']}" + (f"; preconditions: {_j(st['preconditions'])}" if st["preconditions"] else "")
              + (f"; required fields: {_j(st['required_fields'])}" if st["required_fields"] else ""),
              f"- Converter today: {st['converter']}" + (f" ({'; '.join(st['converter_notes'])})" if st["converter_notes"] else ""),
              "- Configuration:"]
        if st.get("lanes"):
            L[-1:-1] = ["- Output lanes (lane: predicate -> stages that read it):"] + [f"  - `{x['lane']}`: {_j(x['predicate']) if x['predicate'] else '(no predicate)'} -> "
                                                                                       + (", ".join(f"`{c}`" for c in x["consumers"]) or "nothing") for x in st["lanes"]]
        L += [f"  - `{k}`: {_j(v)}" for k, v in st["conf"].items() if not any(t["key"] == k and t["stage"] == st["instance"] for t in s["texts"])] or ["  - (defaults only)"]
        L += [""]
    L += ["## Queries and scripts (verbatim; keep them, or say `reimplemented` in the header)", ""]
    for t in s["texts"]:
        L += [f"### `{t['id']}`", "", "```", t["text"], "```", ""]
    if not s["texts"]:
        L += ["- none", ""]
    L += ["## What the converter does today (its stubs and caveats are gaps for the rewrite to close, not behavior to copy)", "",
          f"- Status: {s['converter']['status']}; module: `{s['converter']['module']}`; coverage: {_j(s['converter']['coverage'])}",
          f"- Stubs: {'; '.join(f'`{i}`: {w}' for i, w in s['converter']['stubs']) or 'none'}"]
    L += [f"- Caveat: {c}" for c in s["converter"]["caveats"]]
    gaps = (s["converter"].get("component_plan") or {}).get("gaps") or []
    L += [f"- Component gap: {g}" for g in gaps] + [""]
    L += ["## Must be preserved", ""] + [f"- {m}" for m in s["must_preserve"]]
    L += ["", "## Acceptable differences", ""] + [f"- {m}" for m in s["acceptable_differences"]]
    L += ["", "## Objects the header docstring must account for", ""] + [f"- `{a}`" for a in s["accounting"]]
    L += ["", f"Order pairs the gates check (earlier stage, later stage): {', '.join(f'{a} -> {b}' for a, b in ex['order_pairs']) or 'none'}", ""]
    return "\n".join(L)


def render_estate_md(e: dict, specs: dict[str, dict]) -> str:
    L = ["# StreamSets estate: rewrite view", "", f"{len(e['units'])} pipeline(s).", "", "| Pipeline | Unit id | Stages | Converter | Trigger | Upstream pipelines |", "|---|---|---|---|---|---|"]
    for t in e["units"]:
        s = specs[t]
        L.append(f"| {t} | `{s['unit_id']}` | {len(s['stages'])} | {s['converter']['status']} ({len(s['converter']['stubs'])} stub(s)) | {s['expected']['trigger'] or 'manual'} | {', '.join(e['upstream'][t]) or '-'} |")
    if e["shared_connections"]:
        L += ["", "## Environment variables several pipelines use (the converter names them by stage instance, so check each is really the same system before sharing a resource)", ""] + [f"- `{k}`: {', '.join(v)}" for k, v in e["shared_connections"].items()]
    return "\n".join(L) + "\n"
