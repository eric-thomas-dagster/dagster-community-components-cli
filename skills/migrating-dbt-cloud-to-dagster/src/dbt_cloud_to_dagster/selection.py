"""Resolve dbt selection syntax against a dbt manifest into the Dagster asset keys and asset check keys that
`dagster_dbt.DbtProjectComponent` defines for the same project.

Selection is evaluated by dbt itself (dagster-dbt's `select_unique_ids`, which runs dbt-core's selector on the manifest), so
graph operators, `tag:`, `path:`, `config.*:`, `fqn` wildcards, `@` and `n+` mean exactly what they meant in dbt Cloud.
Keys come from dagster-dbt's own `build_dbt_specs`, so they match the component's keys (no prefix: see convert.py for the
multi-project prefix). State-based methods (`state:`, `result:`, `source_status:`) need run artifacts and are refused.
"""
from __future__ import annotations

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


class Resolver:
    """Selection over one dbt project's manifest."""

    def __init__(self, manifest_path: str | Path, project_dir: str | Path | None = None):
        from dagster_dbt import DagsterDbtTranslator, DagsterDbtTranslatorSettings
        from dagster_dbt.asset_utils import build_dbt_specs

        self.manifest_path = str(manifest_path)
        self.manifest: dict[str, Any] = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        self.project_dir = str(project_dir) if project_dir else None
        translator = DagsterDbtTranslator(DagsterDbtTranslatorSettings(enable_source_tests_as_checks=False))
        assets, checks = build_dbt_specs(translator=translator, manifest=self.manifest, select="fqn:*", exclude="", selector="",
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
            if rtype not in types:
                continue
            if rtype in ASSET_TYPES:
                if uid in self.asset_key:
                    assets.append(self.asset_key[uid])
            elif rtype == "test":
                (checks.append(self.check_key[uid]) if uid in self.check_key else unmapped.append(uid))
        return {"assets": assets, "checks": checks, "unmapped_tests": unmapped}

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
