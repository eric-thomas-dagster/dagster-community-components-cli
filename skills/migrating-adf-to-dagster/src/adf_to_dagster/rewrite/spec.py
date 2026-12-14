"""The platform-neutral spec of one rewrite unit (an ADF / Synapse / Fabric pipeline, an SSIS package), and its markdown form.

A spec holds facts read from the source, never values of secrets. Everything a platform builder fills in:

  unit, unit_id, kind, source            the unit's name, its id (a Python identifier: the defs folder name), "pipeline" | "package", where it was read from
  platform                               {name, cli, caveat, caveat_fn, conn_prefix, object_word}: how the gates name things for this platform
  steps                                  every activity / task / data flow component, nested ones with a path id (`Outer/inner`): {id, type, parent, connection, retries,
                                         timeout, inactive, external, why_external, facts}
  order_pairs                            [earlier, later, condition]: the later step runs only after the earlier one (any outcome named in condition)
  schedules                              [{name, cron, time_zone, untranslatable, state}]
  events                                 [{id, type, facts}]: event triggers (a sensor in Dagster)
  texts                                  [{id, step, kind, text, normalized}]: SQL, commands, URLs and paths that must be kept verbatim (one SQL batch per text)
  connections                            [{name, type, env}]: by name; env is the environment variable the rewrite reads it from
  parameters, variables                  [{name, type, default}] (defaults of secure or sensitive ones are never present)
  accounting                             [{id, kind, what}]: every object the header docstring must account for
  must_mention                           [{what, pattern}]: behaviors the header must state how it kept (a regex over the header)
  must_preserve, acceptable, inferred    sentences
  converter                              {disposition, stubbed, degraded, call_assets, assets}: what the converter does with the unit today
  manifest_units                         the converter manifest's unit ids this unit covers
"""
from __future__ import annotations

import json
import re

from .introspect import norm_text

SQL_BATCH = re.compile(r"(?im)^\s*GO\s*(?:\d+)?\s*;?\s*$")


def new_spec(unit: str, unit_id: str, kind: str, source: str, platform: dict) -> dict:
    return {"unit": unit, "unit_id": unit_id, "kind": kind, "source": source, "platform": platform, "steps": [], "order_pairs": [], "schedules": [], "events": [],
            "texts": [], "connections": [], "parameters": [], "variables": [], "accounting": [], "must_mention": [], "must_preserve": [], "acceptable": [], "inferred": [],
            "converter": {"disposition": "", "stubbed": [], "degraded": [], "call_assets": {}, "assets": []}, "manifest_units": []}


def add_text(spec: dict, step: str, kind: str, text: str) -> None:
    """A text the rewrite must keep verbatim. SQL is split on `GO` lines: a rewrite may run the batches separately, so each is compared on its own."""
    if not isinstance(text, str) or not text.strip():
        return
    parts = [p for p in SQL_BATCH.split(text) if p.strip()] if kind == "sql" else [text]
    for n, p in enumerate(parts, 1):
        tid = f"{step}#{kind}" + (f"{n}" if len(parts) > 1 else "")
        if any(t["id"] == tid for t in spec["texts"]):
            tid += f"_{len(spec['texts'])}"
        spec["texts"].append({"id": tid, "step": step, "kind": kind, "text": p.strip(), "normalized": norm_text(p)})


def account(spec: dict, oid: str, kind: str, what: str) -> None:
    if not any(a["id"] == oid for a in spec["accounting"]):
        spec["accounting"].append({"id": oid, "kind": kind, "what": what})


def dump(spec: dict) -> str:
    return json.dumps(spec, indent=1, sort_keys=False, default=str) + "\n"


def _fence(s: str) -> str:
    return "```\n" + s.replace("```", "'''") + "\n```"


def render_md(spec: dict) -> str:
    p = spec["platform"]
    w = p["object_word"]
    L = [f"# {p['name']} {spec['kind']} `{spec['unit']}`: rewrite spec", "",
         f"Source: `{spec['source']}`. Facts read from the source; a sentence marked *inferred* is not a fact. No secret value is in this file.", ""]
    if spec["parameters"]:
        L += ["## Parameters", "", "| Name | Type | Default |", "|---|---|---|"]
        L += [f"| `{x['name']}` | {x.get('type', '')} | {json.dumps(x.get('default'), default=str) if x.get('default') is not None else ''} |" for x in spec["parameters"]] + [""]
    if spec["variables"]:
        L += ["## Variables", "", "| Name | Type | Default | Expression |", "|---|---|---|---|"]
        L += [f"| `{x['name']}` | {x.get('type', '')} | {json.dumps(x.get('default'), default=str) if x.get('default') is not None else ''} | {('`' + x['expression'] + '`') if x.get('expression') else ''} |" for x in spec["variables"]] + [""]
    L += [f"## {p.get('object_plural', w + 's').capitalize()} ({len(spec['steps'])})", "", f"| Id | Type | Inside | Connection | Retries | Timeout | Notes |", "|---|---|---|---|---|---|---|"]
    for s in spec["steps"]:
        notes = []
        if s.get("inactive"):
            notes.append(f"inactive ({s['inactive']})")
        if s.get("external"):
            notes.append("external: " + s.get("why_external", ""))
        L.append(f"| `{s['id']}` | {s['type']} | {('`' + s['parent'] + '`') if s.get('parent') else ''} | {s.get('connection', '')} | {s.get('retries') or ''} | {s.get('timeout') or ''} | {'; '.join(notes)} |")
    L.append("")
    for s in spec["steps"]:
        if s.get("facts"):
            L += [f"### `{s['id']}` ({s['type']})", "", _fence(json.dumps(s["facts"], indent=1, default=str)), ""]
    L += ["## Order", ""]
    L += [f"- `{b}` runs after `{a}` ({c})" for a, b, c in spec["order_pairs"]] or ["- no ordering between steps"]
    L.append("")
    if spec["schedules"] or spec["events"]:
        L += ["## Triggers", ""]
        for sc in spec["schedules"]:
            L.append(f"- schedule `{sc['name']}`: cron `{sc['cron']}` in {sc['time_zone']}" + (f", state {sc['state']}" if sc.get("state") else "") +
                     (f"; elements with no cron form: {sc['untranslatable']}" if sc.get("untranslatable") else ""))
        for e in spec["events"]:
            L.append(f"- event trigger `{e['id']}` ({e['type']}): {json.dumps(e['facts'], default=str)}")
        L.append("")
    if spec["texts"]:
        L += ["## Texts to keep verbatim", ""]
        for t in spec["texts"]:
            L += [f"`{t['id']}` ({t['kind']}):", "", _fence(t["text"]), ""]
    if spec["connections"]:
        L += ["## Connections (names only)", "", "| Name | Type | Read from |", "|---|---|---|"]
        L += [f"| `{c['name']}` | {c['type']} | `{c['env']}` |" for c in spec["connections"]] + [""]
    L += ["## Objects the header docstring must account for", ""]
    L += [f"- `{a['id']}` ({a['kind']}): {a['what']}" for a in spec["accounting"]] + [""]
    for title, key in (("Must be preserved", "must_preserve"), ("Acceptable differences", "acceptable")):
        if spec[key]:
            L += [f"## {title}", ""] + [f"- {x}" for x in spec[key]] + [""]
    if spec["must_mention"]:
        L += ["## The header must also say how it kept", ""] + [f"- {m['what']}" for m in spec["must_mention"]] + [""]
    if spec["inferred"]:
        L += ["## Inferred (not facts)", ""] + [f"- *inferred*: {x}" for x in spec["inferred"]] + [""]
    cv = spec["converter"]
    L += ["## What the converter does with this unit today", "",
          f"Disposition `{cv['disposition']}`; stubbed: {', '.join(cv['stubbed']) or 'none'}; degraded: {', '.join(cv['degraded']) or 'none'}; assets: {', '.join('`' + a + '`' for a in cv['assets']) or 'none'}.", ""]
    return "\n".join(L)
