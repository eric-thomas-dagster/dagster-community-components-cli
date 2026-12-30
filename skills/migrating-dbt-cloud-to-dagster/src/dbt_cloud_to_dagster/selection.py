"""Resolve dbt selection syntax against a dbt manifest into the Dagster asset keys and asset check keys that
`dagster_dbt.DbtProjectComponent` defines for the same project.

Selection is evaluated by dbt itself (dagster-dbt's `select_unique_ids`, which runs dbt-core's selector on the manifest), so
graph operators, `tag:`, `path:`, `config.*:`, `fqn` wildcards, `@` and `n+` mean exactly what they meant in dbt Cloud.
Keys come from dagster-dbt's own `build_dbt_specs`, so they match the component's keys (no prefix: see convert.py for the
multi-project prefix). State-based methods (`state:`, `result:`, `source_status:`) need run artifacts and are refused.
"""

import contextlib
import json
import os
from pathlib import Path
from typing import Any

from .steps import Step

ASSET_TYPES = {"model", "seed", "snapshot"}
COMMAND_TYPES = {"build": {"model", "seed", "snapshot", "test"}, "run": {"model"}, "seed": {"seed"}, "snapshot": {"snapshot"}, "test": {"test"}}
PERIOD_MINUTES = {"minute": 1, "hour": 60, "day": 1440}


@contextlib.contextmanager
def _cwd(path: str | None):
    if not path:
        yield
        return
    old = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(old)


# One key rule for every project when two of them have a model of the same name, or one reads another's models: `package/alias`
# for nodes. Sources keep their own `source/table` key: they have no alias, so without the condition they would all share one key.
KEY_RULE = "{{ (node.source_name ~ '/' ~ node.name) if node.resource_type == 'source' else (node.package_name ~ '/' ~ node.alias) }}"


class Resolver:
    """Selection over one dbt project's manifest. `upstream`: dbt projects whose models are in the manifest (through dbt-loom) but
    belong to another component. `key_rule`: keys as KEY_RULE writes them, instead of dagster-dbt's default."""

    def __init__(self, manifest_path: str | Path, project_dir: str | Path | None = None, *, upstream: list[str] | None = None, key_rule: bool = False):
        from dagster import AssetKey
        from dagster_dbt import DagsterDbtTranslator, DagsterDbtTranslatorSettings
        from dagster_dbt.asset_utils import build_dbt_specs

        self.manifest_path = str(manifest_path)
        self.manifest: dict[str, Any] = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.project_dir = str(project_dir) if project_dir else None
        self.upstream = list(upstream or [])

        class PackageKeys(DagsterDbtTranslator):
            def get_asset_key(self, props):
                if props["resource_type"] == "source":
                    return AssetKey([props["source_name"], props["name"]])
                return AssetKey([props["package_name"], props["alias"]])

        translator = (PackageKeys if key_rule else DagsterDbtTranslator)(DagsterDbtTranslatorSettings(enable_source_tests_as_checks=False))
        assets, checks = build_dbt_specs(translator=translator, manifest=self.manifest, select="fqn:*", exclude=" ".join(f"package:{u}" for u in self.upstream), selector="",
                                         project=None, io_manager_key=None)
        self.asset_key = {s.metadata["dagster_dbt/unique_id"]: s.key.to_user_string() for s in assets}
        self.check_key = {c.metadata["dagster_dbt/unique_id"]: f"{c.key.asset_key.to_user_string()}:{c.key.name}" for c in checks}
        self.source_key = {uid: translator.get_asset_key(node).to_user_string() for uid, node in self.manifest.get("sources", {}).items()}

    def node(self, uid: str) -> dict[str, Any]:
        return self.manifest.get("nodes", {}).get(uid) or self.manifest.get("sources", {}).get(uid) or {}

    def unique_ids(self, select: list[str], exclude: list[str], selector: str | None) -> set[str]:
        from dagster_dbt.utils import select_unique_ids

        with _cwd(self.project_dir):
            uids = set(select_unique_ids(" ".join(select) if select else ("" if selector else "fqn:*"), " ".join(exclude), selector or "",
                                         None, self.manifest))
            if exclude:
                # dbt also drops tests that have an excluded parent (indirect exclusion); select_unique_ids keeps them
                excluded = {u for u in select_unique_ids(" ".join(exclude), "", "", None, self.manifest) if not u.startswith("test.")}
                uids = {u for u in uids if not (u.startswith("test.") and excluded & set(self.node(u).get("depends_on", {}).get("nodes", [])))}
            return uids

    def resolve_step(self, step: Step) -> dict[str, Any]:
        """Asset keys, check keys and the tests dagster-dbt cannot map to a check, for one node-selecting step."""
        if step.uses_state:
            raise ValueError("selection uses run state (state:/result:/source_status: or --defer/--state)")
        uids = self.unique_ids(step.select, step.exclude, step.selector)
        types = set(COMMAND_TYPES.get(step.command, set()))
        if step.resource_types:
            types &= set(step.resource_types) | ({"test"} if "test" in step.resource_types else set())
        assets, checks, unmapped = [], [], []
        for uid in sorted(uids):
            rtype = uid.split(".", 1)[0]
            if rtype == "unit_test" and step.command in ("build", "test") and (not step.resource_types or "unit_test" in step.resource_types):
                unmapped.append(uid)
                continue
            if rtype not in types:
                continue
            if rtype in ASSET_TYPES:
                if uid in self.asset_key:
                    assets.append(self.asset_key[uid])
            elif rtype == "test":
                (checks.append(self.check_key[uid]) if uid in self.check_key else unmapped.append(uid))
        return {"assets": assets, "checks": checks, "unmapped_tests": unmapped}

    def resolve_selection(self, select: list[str], exclude: list[str], selector: str | None) -> dict[str, Any]:
        """Asset and check keys of one dbt selection over every resource type (what `dbt build` would select), the way the
        registry's `asset_job` `dbt_selection` resolves it: dbt's selector, plus dbt's indirect exclusion of tests."""
        uids = self.unique_ids(select, exclude, selector)
        return {"assets": sorted(self.asset_key[u] for u in uids if u in self.asset_key),
                "checks": sorted(self.check_key[u] for u in uids if u in self.check_key)}

    def dbt_selection_for(self, steps: list[Step], assets: list[str], checks: list[str]) -> tuple[dict[str, str] | None, str]:
        """(`{select, exclude, selector}`, "") for one dbt selection that selects exactly `assets` + `checks` (the union of the steps,
        resolved per step), or (None, why) when the steps cannot be written as one dbt selection the registry evaluates the same way
        (the field takes a single selection, with one global exclude and no resource-type filter of its own)."""
        if not steps or any(s.error or s.uses_state for s in steps):
            return None, "a step could not be read or uses run state"
        selectors = {s.selector for s in steps if s.selector}
        if selectors:
            if len(steps) != 1 or steps[0].select:
                return None, "several steps, one of them with --selector"
            candidates = [{"selector": steps[0].selector}]
        else:
            exclude = [x for s in steps for x in s.exclude]
            exclude = list(dict.fromkeys(exclude))
            plain = list(dict.fromkeys(t for s in steps for t in (s.select or ["fqn:*"])))
            typed: list[str] = []
            for s in steps:
                types = set(COMMAND_TYPES.get(s.command, set()))
                if s.resource_types:
                    types &= set(s.resource_types) | ({"test"} if "test" in s.resource_types else set())
                terms = s.select or ["fqn:*"]
                if types >= COMMAND_TYPES["build"]:
                    typed += terms
                else:
                    typed += [f"{t},resource_type:{rt}" if t != "fqn:*" else f"resource_type:{rt}" for t in terms for rt in sorted(types)]
            typed = list(dict.fromkeys(typed))
            candidates = [{"select": " ".join(c), **({"exclude": " ".join(exclude)} if exclude else {})}
                          for c in (plain, typed) if c]
        want = {"assets": sorted(set(assets)), "checks": sorted(set(checks))}
        for cand in candidates:
            sel = cand.get("select", "").split()
            exc = cand.get("exclude", "").split()
            try:
                got = self.resolve_selection(sel, exc, cand.get("selector"))
            except Exception:                    # noqa: BLE001 - a candidate dbt cannot evaluate is just not used
                continue
            if got == want:
                return cand, ""
        return None, ("the steps cannot be written as one dbt selection (one global --exclude, no per-step resource type) that selects "
                      "exactly what they did")

    def project_name(self) -> str | None:
        return (self.manifest.get("metadata") or {}).get("project_name")

    def freshness_sources(self, select: list[str] | None = None, exclude: list[str] | None = None) -> list[dict[str, Any]]:
        """Sources with a freshness rule (what `dbt source freshness` checks), optionally narrowed by a selection."""
        wanted = None
        if select or exclude:
            wanted = {u for u in self.unique_ids(select or ["source:*"], exclude or [], None) if u.startswith("source.")}
        out = []
        for uid, src in sorted(self.manifest.get("sources", {}).items()):
            if wanted is not None and uid not in wanted:
                continue
            fr = src.get("freshness") or (src.get("config") or {}).get("freshness") or {}
            rules = {lvl: fr.get(lvl) for lvl in ("warn_after", "error_after") if (fr.get(lvl) or {}).get("count") and (fr.get(lvl) or {}).get("period")}
            if not rules:
                continue
            item = {"unique_id": uid, "asset_key": self.source_key[uid], "name": f"{src.get('source_name')}.{src.get('name')}",
                    "relation_name": src.get("relation_name"), "loaded_at_field": src.get("loaded_at_field"),
                    "loaded_at_query": src.get("loaded_at_query"), "filter": fr.get("filter"),
                    "rules": {lvl: r["count"] * PERIOD_MINUTES.get(r["period"], 0) for lvl, r in rules.items()}}
            out.append(item)
        return out

    def all_asset_keys(self) -> list[str]:
        return sorted(self.asset_key.values())

    def has_semantic_layer(self) -> bool:
        return bool(self.manifest.get("semantic_models") or self.manifest.get("metrics") or self.manifest.get("saved_queries"))
