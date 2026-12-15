"""Write src/controlm_to_dagster/registry_fields.json: the attribute names of every registry component the converter
emits, read from the installed dagster-community-components wheel (schema.json next to each component.py).

The converter filters what it writes through this file, so a field the installed registry does not have is never
written; it becomes a named caveat instead (and a row in reference/component-wishlist-open.md).
Run after upgrading the registry:  uv run python tools/snapshot_registry_fields.py
"""
import importlib.metadata as md
import json
from pathlib import Path

import dagster_community_components as dcc

WANT = {
    "ShellCommandAssetComponent", "SqlAssetComponent", "WaitUntilAssetComponent", "ObjectStoreCopyAssetComponent",
    "SparkSubmitAssetComponent", "ControlMIntegrationComponent", "CronScheduleComponent", "IntervalScheduleComponent",
    "AutomationConditionApplicatorComponent", "ExternalAssetCatalogComponent", "EventAutomationComponent",
    "EmailSendAssetComponent", "SSHAssetComponent", "HumanApprovalGateComponent",
    "SapJobTriggerAssetComponent", "SapRFCResourceComponent", "ResourceGateResourceComponent",
}
root = Path(dcc.__file__).parent
out = {"_registry_version": md.version("dagster-community-components")}
for schema in root.rglob("schema.json"):
    try:
        s = json.loads(schema.read_text(encoding="utf-8"))
    except Exception:
        continue
    t = str(s.get("component_type", "")).rsplit(".", 1)[-1]
    if t in WANT:
        fields = set(s.get("attributes", {}).keys())
        # schema.json can lag the component's model (0.10.234 shipped sap_job_trigger_asset's job_count_selector and steps
        # only in component.py; fixed in 0.10.235), so the pydantic model's own fields are added as a guard
        cls = getattr(dcc, t, None)
        fields |= set(getattr(cls, "model_fields", {}) or {})
        out[t] = sorted(fields)
missing = WANT - set(out)
assert not missing, f"not found in the installed registry: {missing}"
dest = Path(__file__).parent.parent / "src/controlm_to_dagster/registry_fields.json"
dest.write_text(json.dumps(out, indent=1, sort_keys=True) + "\n", encoding="utf-8")
print(f"wrote {dest} ({out['_registry_version']})")
