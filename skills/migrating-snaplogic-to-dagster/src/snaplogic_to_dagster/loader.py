"""Parse a .slp file (JSON) into `model.Pipeline`.

Two top-level shapes occur in real exports: the classic one (`class_id`, `class_version`) and a newer one with `class_fqid` ("com-snaplogic-pipeline_9"), `snode_id`, `path_id`.
Both are accepted. A file that is not valid JSON or has no `snap_map` raises `SlpError`; unexpected shapes inside become warnings on the pipeline, never silent drops.
"""

import json
from pathlib import Path
from typing import Any

from .model import AccountRef, Link, Parameter, Pipeline, Setting, Snap, Task


class SlpError(ValueError):
    pass


def _val(node: Any, default: Any = None) -> Any:
    """Unwrap a `{"value": x}` leaf."""
    if isinstance(node, dict):
        return node.get("value", default)
    return default


def _setting(node: Any) -> Setting:
    if isinstance(node, dict) and "value" in node:
        return Setting(value=node["value"], expression=bool(node.get("expression", False)))
    return Setting(value=node, expression=False)


def _split_fqid(fqid: str) -> tuple[str, int | None]:
    base, _, ver = fqid.rpartition("_")
    if base and ver.isdigit():
        return base, int(ver)
    return fqid, None


def _snap(iid: str, raw: dict, warnings: list[str]) -> Snap:
    pm = raw.get("property_map") or {}
    class_id = raw.get("class_id")
    version = raw.get("class_version")
    if class_id is None and raw.get("class_fqid"):
        class_id, version = _split_fqid(raw["class_fqid"])
    if class_id is None:
        warnings.append(f"snap {iid}: no class_id or class_fqid")
        class_id = "<unknown>"
    acct = None
    ref = _val(((pm.get("account") or {}).get("account_ref")) or {})
    if isinstance(ref, dict):
        acct = AccountRef(label=_val(ref.get("label")), ref_class_id=_val(ref.get("ref_class_id")))
    elif isinstance(ref, str) and ref.strip():
        acct = AccountRef(label=ref.strip(), ref_class_id=None, expression=True)
    return Snap(
        instance_id=raw.get("instance_id", iid),
        class_id=class_id,
        class_version=version,
        label=_val((pm.get("info") or {}).get("label")),
        settings={k: _setting(v) for k, v in (pm.get("settings") or {}).items()},
        account=acct,
        input_views=tuple((pm.get("input") or {}).keys()),
        output_views=tuple((pm.get("output") or {}).keys()),
        error_behavior=_val((pm.get("error") or {}).get("error_behavior")),
        view_labels=tuple((vid, _val((v or {}).get("label"))) for kind in ("input", "output") for vid, v in (pm.get(kind) or {}).items()
                          if isinstance(v, dict) and _val(v.get("label")) not in (None, vid)),
    )


def _params(settings: dict) -> list[Parameter]:
    rows = _val(settings.get("param_table")) or []
    out = []
    for r in rows:
        key = _val(r.get("key"))
        if key is None:
            continue
        out.append(Parameter(key=key, default=_val(r.get("value")), data_type=_val(r.get("data_type")),
                             required=bool(_val(r.get("required"), False)), description=_val(r.get("description"))))
    return out


def parse(doc: dict, source: str | None = None) -> Pipeline:
    if not isinstance(doc, dict) or "snap_map" not in doc:
        raise SlpError("not a SnapLogic pipeline export: no snap_map")
    warnings: list[str] = []
    class_id, version = doc.get("class_id"), doc.get("class_version")
    if class_id is None and doc.get("class_fqid"):
        class_id, version = _split_fqid(doc["class_fqid"])
    pm = doc.get("property_map") or {}
    info = pm.get("info") or {}
    settings = pm.get("settings") or {}
    snaps = [_snap(k, v, warnings) for k, v in (doc.get("snap_map") or {}).items()]
    ids = {s.instance_id for s in snaps}
    links = []
    for lid, l in (doc.get("link_map") or {}).items():
        link = Link(src_id=l["src_id"], src_view=l.get("src_view_id", ""), dst_id=l["dst_id"], dst_view=l.get("dst_view_id", ""),
                    is_goto=bool(l.get("isGoto", False)), label=l.get("link_label"))
        for end in (link.src_id, link.dst_id):
            if end not in ids:
                warnings.append(f"link {lid}: endpoint {end} is not in snap_map")
        links.append(link)
    return Pipeline(
        name=_val(info.get("label")), class_id=class_id or "<unknown>", class_version=version, source_path=source,
        path_id=doc.get("path_id"), author=_val(info.get("author")), parameters=_params(settings), snaps=snaps, links=links,
        error_pipeline=_val(settings.get("error_pipeline")), imports=_val(settings.get("imports")), warnings=warnings)


def load(path: str | Path) -> Pipeline:
    p = Path(path)
    try:
        doc = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise SlpError(f"{p.name}: invalid JSON ({e})") from e
    return parse(doc, source=str(p))


def load_task(path: str | Path) -> Task:
    """A task file (.slt) of a project exported to Git."""
    p = Path(path)
    try:
        doc = json.loads(p.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as e:
        raise SlpError(f"{p.name}: invalid JSON ({e})") from e
    par = doc.get("parameters") if isinstance(doc, dict) else None
    if not isinstance(par, dict) or "pipeline_path" not in par:
        raise SlpError(f"{p.name}: not a SnapLogic task export: no parameters.pipeline_path")
    values, sched, note = par.get("pipeline_parameters"), doc.get("schedule"), par.get("notification")
    note = note if isinstance(note, dict) else {}
    return Task(name=str(doc.get("job_name") or p.stem), source=str(p), pipeline_path=par.get("pipeline_path"), parameters=values if isinstance(values, dict) else {},
                schedule=sched if isinstance(sched, dict) else {}, enabled=par.get("enabled") is not False,
                notifies=tuple(str(s) for s in note.get("states") or ()) if note.get("recipients") else (), has_token=bool(par.get("llfeed_token")))
