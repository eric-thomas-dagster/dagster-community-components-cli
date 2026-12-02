"""Which of a pipeline's stages the registry's pipeline components could run instead of the generated record graph.

`polars_pipeline` (in-memory LazyFrame chain: select, drop, rename, cast, filter, with_columns, unique, fill_null, join, union, sort, group_by, sql) and
`warehouse_pipeline` (the same ops compiled to one CTE/CTAS plan, with sink modes replace, incremental, truncate_insert and merge) take an ordered list of operations.
This module maps stages onto those ops and says plainly what has no op yet. `plan` only plans; `sdc_frame` (opt-in `--dataframe-route`) emits the ops for linear pipelines. Expression Evaluator stages whose EL translates column-wise (`el.translate_polars`) map to
`with_columns` `python_expressions`; Stream Selectors to `route` (planned only: nothing emits a fan-out).
"""
from __future__ import annotations

import re

from . import el
from .model import Pipeline, Stage

DTYPES = {"BOOLEAN": "Boolean", "BYTE": "Int8", "SHORT": "Int16", "INTEGER": "Int32", "LONG": "Int64", "FLOAT": "Float32", "DOUBLE": "Float64", "STRING": "Utf8"}
_TOP = re.compile(r"^/[A-Za-z0-9_ ]+$")

ORIGINS = {
    "TableJdbcDSource": "SlingReplicationAssetComponent or SQLToDatabaseAssetComponent (lands the tables in the warehouse)",
    "AmazonS3DSource": "S3ToDatabaseAssetComponent with s3_monitor",
    "ForceDSource": "SalesforceIngestionComponent",
    "MultiKafkaDSource": "KafkaToDatabaseAssetComponent with kafka_monitor",
    "MongoDBDSource": "mongodb_reader",
    "ElasticsearchDSource": "elasticsearch_reader",
    "HttpClientDSource": "rest_api_ingestion / rest_api_fetcher",
    "SpoolDirDSource": "polars_pipeline `source: {kind: file}`",
}
DESTINATIONS = {
    "JdbcDTarget": "warehouse_pipeline sink (mode: incremental, truncate_insert or merge) or SQLToDatabaseAssetComponent",
    "DatabricksDeltaLakeDTarget": "warehouse_pipeline sink on the databricks dialect (mode: merge with merge_keys for CDC) ",
    "LocalFileSystemDTarget": "polars_pipeline `sinks: [{kind: parquet|csv}]`",
    "ElasticSearchDTarget": "elasticsearch_asset",
}


def _top(paths) -> bool:
    return all(isinstance(p, str) and _TOP.match(p) for p in paths)


def _rows(v) -> list[dict]:
    return [r for r in (v or []) if isinstance(r, dict) and r]


def _expression_ops(s: Stage, consts: dict, attrs: set) -> tuple[list[dict], str]:
    """Expression Evaluator as `with_columns` ops (`python_expressions`: polars source, `pl` only in scope), or ([], why not).

    Order matters and is kept: header attributes are evaluated first, against the record as it entered the stage (as in the record graph); field expressions then
    run one at a time because a later expression may read a field an earlier one just set. Header attributes become `__attr_<name>` string columns (null stays null)."""
    c = s.conf
    if s.preconditions or c.get("stageRequiredFields"):
        return [], "Expression Evaluator with stage preconditions or required fields: record filtering has no op"
    if any(r.get("attributeToSet") or r.get("fieldToSet") not in (None, "/") for r in _rows(c.get("fieldAttributeConfigs"))):          # {'fieldToSet': '/'} alone is the exported default
        return [], "Expression Evaluator with field attributes: no column representation"
    fields = [(r["fieldToSet"], r["expression"]) for r in _rows(c.get("expressionProcessorConfigs")) if r.get("fieldToSet")]
    heads = [(r["attributeToSet"], r["headerAttributeExpression"]) for r in _rows(c.get("headerAttributeConfigs")) if r.get("attributeToSet")]
    if not fields and not heads:
        return [], "Expression Evaluator with no expressions"
    if not _top([p for p, _ in fields]):
        return [], "Expression Evaluator writing a nested field path: no struct-path ops"
    ops, new_attrs = [], set()
    try:
        for name, expr in heads:
            src, kind = el.translate_polars_kind(expr, consts=consts, attrs=attrs)
            if kind in ("bool", "num", "any"):
                return [], f"header attribute {name!r}: a {kind} value would need Java's string form (record-wise code uses Python's); only string-typed expressions are carried"
            ops.append({"op": "with_columns", "python_expressions": {el.ATTR_PREFIX + name: f"({src}).cast(pl.Utf8)"}})
            new_attrs.add(name)
        for path, expr in fields:
            ops.append({"op": "with_columns", "python_expressions": {path[1:]: el.translate_polars(expr, consts=consts, attrs=attrs | new_attrs)}})
    except el.NotColumnwise as e:
        return [], f"Expression Evaluator stays record-wise: {e}"
    attrs |= new_attrs
    return ops, ""


def _selector_ops(s: Stage, consts: dict, attrs: set) -> tuple[list[dict], str]:
    """Stream Selector as a `route` op, or ([], why not).

    polars_pipeline's `route` predicates are polars-SQL, and a NULL predicate drops the row from every lane, the default lane included (it is NOT (p)), where the
    record graph sends it to the default lane. So each lane's condition is first computed as a boolean column with null -> false (`__lane_<i>`, python_expressions),
    and the route predicates are those plain columns: no SQL translation of EL, strict semantics, rows matching several lanes go to each (as the record graph does).
    The `__lane_<i>` columns stay in every output frame; the consumer of a lane drops them."""
    c = s.conf
    if s.preconditions or c.get("stageRequiredFields"):
        return [], "Stream Selector with stage preconditions or required fields: record filtering has no op"
    preds = _rows(c.get("lanePredicates"))
    if not preds or any(not r.get("outputLane") for r in preds):
        return [], "Stream Selector with no lane predicates"
    cols, routes, default = {}, [], None
    try:
        for i, r in enumerate(preds):
            if r.get("predicate") == "default":
                default = r["outputLane"]
                continue
            src, kind = el.translate_polars_kind(r.get("predicate"), consts=consts, attrs=attrs)
            if kind != "bool":
                return [], f"Stream Selector stays record-wise: lane predicate is not a boolean expression ({r.get('predicate')!r})"
            cols[f"__lane_{i}"] = f"({src}).fill_null(False)"
            routes.append({"name": r["outputLane"], "predicate": f'"__lane_{i}"'})
    except el.NotColumnwise as e:
        return [], f"Stream Selector stays record-wise: {e}"
    if not routes:
        return [], "Stream Selector with only a default lane"
    op = {"op": "route", "routes": routes, **({"default": default} if default else {})}
    return [{"op": "with_columns", "python_expressions": cols}, op], ""


def stage_ops(s: Stage, consts: dict | None = None, attrs: set | None = None) -> tuple[list[dict], str]:
    """(ops in polars_pipeline's vocabulary, "") for a stage that maps, or ([], why not).

    consts: the pipeline's runtime parameters (non-secret); without them an expression that reads a parameter does not map. attrs: the header attributes carried so far as
    `__attr_<name>` columns (updated in place by an Expression Evaluator that writes one); None means attributes are not carried, so any stage that touches one stays record-wise."""
    c, cls = s.conf, s.cls
    consts = {} if consts is None else consts
    attrs = set() if attrs is None else attrs
    if cls == "FieldFilterDProcessor":
        op = c.get("filterOperation")
        paths = list(c.get("fields") or [])
        if op not in ("KEEP", "REMOVE") or not _top(paths):
            return [], "Field Remover with nested paths or other operations: no struct-path ops"
        keep = [p[1:] for p in paths] + ([el.ATTR_PREFIX + a for a in sorted(attrs)] if op == "KEEP" else [])        # a header attribute rides on the record, so a KEEP must not drop it
        return [{"op": "select" if op == "KEEP" else "drop", "columns": keep}], ""
    if cls == "FieldRenamerDProcessor":
        rows = [r for r in (c.get("renameMapping") or []) if isinstance(r, dict) and r]
        if not rows or not all(_top([r.get("fromFieldExpression", "")]) and _top([r.get("toFieldExpression", "")]) for r in rows):
            return [], "Field Renamer with nested paths or expressions: no struct-path ops"
        return [{"op": "rename", "mapping": {r["fromFieldExpression"][1:]: r["toFieldExpression"][1:] for r in rows}}], ""
    if cls == "FieldTypeConverterDProcessor":
        m = {}
        for r in c.get("fieldTypeConverterConfigs") or []:
            if not isinstance(r, dict) or not r:
                continue
            if r.get("targetType") not in DTYPES or not _top(r.get("fields") or []):
                return [], f"type {r.get('targetType')} (dates, decimals) or nested field: no cast-with-format op"
            for f in r.get("fields") or []:
                m[f[1:]] = DTYPES[r["targetType"]]
        return ([{"op": "cast", "mapping": m}], "") if m else ([], "no conversions configured")
    if cls == "FieldValueReplacerDProcessor":
        if c.get("fieldsToNull") or c.get("fieldsToConditionallyReplace"):
            return [], "replace-with-null / conditional replace: no op"
        ex = {f[1:]: f"COALESCE({f[1:]}, '{r.get('newValue')}')" for r in (c.get("fieldsToReplaceIfNull") or []) if isinstance(r, dict) for f in (r.get("fields") or []) if _top([f])}
        return ([{"op": "with_columns", "expressions": ex}], "") if ex else ([], "no replacement rules")
    if cls == "DeDupDProcessor":
        cmp = c.get("fieldsToCompare") if c.get("compareFields") == "SPECIFIED_FIELDS" else None
        if attrs and not cmp:
            return [], "Dedup over all fields while header attributes are carried as columns: the attribute columns would count as fields"
        return [{"op": "unique", **({"subset": [f[1:] for f in cmp]} if cmp else {}), "keep": "first"}], ""
    if cls in ("LocalLookupDProcessor", "JdbcLookupDProcessor"):
        return [], "lookup: a `join` against a reference step, once the reference table is a step"
    if cls == "SelectorDProcessor":
        return _selector_ops(s, consts, attrs)
    if cls == "ExpressionDProcessor":
        return _expression_ops(s, consts, attrs)
    if cls == "FieldMapperDProcessor":
        return [], "Field Mapper: applies to every field, and the column names are not known when converting; with_columns/rename take explicit column names, so there is no op for 'every column' or 'rename by expression'"
    if cls in ("FieldHasherDProcessor",):
        return [], "hash: no `hash` op (the per-asset `hash` component exists)"
    if cls in ("Base64EncodingDProcessor", "Base64DecodingDProcessor"):
        return [], "base64: no op, no component"
    if cls == "ListPivotDProcessor":
        return [], "list pivot: needs an `explode` op (the per-asset array_exploder component exists)"
    if cls in ("FieldFlattenerDProcessor", "SplitterDProcessor", "XMLFlatteningDProcessor", "LogParserDProcessor", "JsonParserDProcessor", "DataParserDProcessor"):
        return [], f"{cls.replace('DProcessor', '')}: needs string, split, flatten or parse ops"
    if cls in ("JavaScriptDProcessor", "JythonDProcessor", "GroovyDProcessor"):
        return [], "script evaluator: record-level code, no DataFrame op"
    if cls in ("NullDTarget", "PipelineFinisherDExecutor"):
        return [], ""
    return [], f"{cls}: no op"


def plan(p: Pipeline) -> dict:
    """{"origin": suggestion, "destinations": [...], "ops": [...], "gaps": [...], "ready": bool} for the pipeline, walked in stage order."""
    ops, gaps, origin, dests = [], [], "", []
    consts = {k: v for k, v in p.constants.items() if k not in p.secret_constants}
    attrs: set = set()
    for s in p.topo():
        if s.role == "origin":
            origin = ORIGINS.get(s.cls, f"{s.cls}: no registry component identified")
        elif s.role == "destination" and s.cls in DESTINATIONS:
            dests.append(f"{s.instance}: {DESTINATIONS[s.cls]}")
        elif s.role == "destination" and s.cls not in ("NullDTarget", "ToErrorNullDTarget", "TrashDTarget"):
            gaps.append(f"{s.instance}: {s.cls} has no registry sink identified")
        elif s.role in ("processor", "executor"):
            o, why = stage_ops(s, consts, attrs)
            ops += [{"stage": s.instance, **x} for x in o]
            if why:
                gaps.append(f"{s.instance}: {why}")
        if s.role == "origin" and s.events:
            pass
    routed = any(len(s.outputs) > 1 for s in p.stages if s.role == "processor")
    if attrs:
        ops.append({"stage": "(before any sink)", "op": "drop", "columns": [el.ATTR_PREFIX + a for a in sorted(attrs)]})
    return {"origin": origin, "destinations": dests, "ops": ops, "gaps": gaps, "ready": not gaps and not routed and bool(origin)}
