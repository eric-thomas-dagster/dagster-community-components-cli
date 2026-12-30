"""Which of a pipeline's stages the registry's pipeline components could run instead of the generated record graph.

`polars_pipeline` (in-memory LazyFrame chain: select, drop, rename, cast, filter, with_columns, unique, fill_null, join, union, sort, group_by, sql) and
`warehouse_pipeline` (the same ops compiled to one CTE/CTAS plan, with sink modes replace, incremental, truncate_insert and merge) take an ordered list of operations.
This module maps stages onto those ops and says plainly what has no op yet. `plan` only plans; `sdc_frame` (opt-in `--dataframe-route`) emits the ops for linear pipelines. Expression Evaluator stages whose EL translates column-wise (`el.translate_polars`) map to
`with_columns` `python_expressions`; Stream Selectors to `route` (planned only: nothing emits a fan-out).
"""

import re

from . import el
from .model import Pipeline, Stage

DTYPES = {"BOOLEAN": "Boolean", "BYTE": "Int8", "SHORT": "Int16", "INTEGER": "Int32", "LONG": "Int64", "FLOAT": "Float32", "DOUBLE": "Float64", "STRING": "Utf8"}
_TOP = re.compile(r"^/[A-Za-z0-9_ ]+$")

ORIGINS = {
    "TableJdbcDSource": "SlingReplicationAssetComponent or SQLToDatabaseAssetComponent (lands the tables in the warehouse)",
    "AmazonS3DSource": "ObjectStoreCopyAssetComponent (source_url s3://..., dest_table) with s3_monitor",
    "ForceDSource": "SalesforceIngestionComponent",
    "MultiKafkaDSource": "KafkaToDatabaseAssetComponent with kafka_monitor",
    "KafkaDSource": "KafkaToDatabaseAssetComponent with kafka_monitor",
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
    "CassandraDTarget": "cassandra_writer (null_values: keep)",
}


def _top(paths) -> bool:
    return all(isinstance(p, str) and _TOP.match(p) for p in paths)


def _rows(v) -> list[dict]:
    return [r for r in (v or []) if isinstance(r, dict) and r]


def _expression_ops(s: Stage, consts: dict, attrs: set) -> tuple[list[dict], str]:
    """Expression Evaluator as `with_columns` ops (`python_expressions`: polars source, `pl` only in scope), or ([], why not).

    Order matters and is kept: field expressions run first, one at a time because a later expression may read a field an earlier one just set; header attributes are
    evaluated after them, against the changed record (as in the record graph). Header attributes become `__attr_<name>` string columns (null becomes "")."""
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
        for path, expr in fields:
            ops.append({"op": "with_columns", "python_expressions": {path[1:]: el.translate_polars(expr, consts=consts, attrs=attrs)}})
        for name, expr in heads:
            src, kind = el.translate_polars_kind(expr, consts=consts, attrs=attrs)
            if kind in ("bool", "num", "any"):
                return [], f"header attribute {name!r}: a {kind} value would need Java's string form; only string-typed expressions are carried"
            ops.append({"op": "with_columns", "python_expressions": {el.ATTR_PREFIX + name: f"({src}).cast(pl.Utf8).fill_null('')"}})
            new_attrs.add(name)
    except el.NotColumnwise as e:
        return [], f"Expression Evaluator stays record-wise: {e}"
    attrs |= new_attrs
    return ops, ""


def _selector_ops(s: Stage, consts: dict, attrs: set) -> tuple[list[dict], str]:
    """Stream Selector as a `route` op, or ([], why not).

    polars_pipeline's `route` predicates are polars-SQL, not Python, so each lane's condition is still computed as a boolean column (`__lane_<i>`, python_expressions)
    and the route predicates are those plain columns: no SQL translation of EL, strict semantics, rows matching several lanes go to each (as the record graph does).
    Since 0.10.206 the default lane is `NOT COALESCE((p), FALSE)` for every lane, so a row whose predicate is NULL lands in the default lane (as in the record graph,
    where a null predicate is falsy) and the `.fill_null(False)` this used to add is gone (tests/test_dataframe_wiring.py runs it). A NULL predicate is in no
    other lane (a SQL WHERE on NULL drops the row). The `__lane_<i>` columns stay in every output frame; the consumer of a lane drops them."""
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
            cols[f"__lane_{i}"] = src
            routes.append({"name": r["outputLane"], "predicate": f'"__lane_{i}"'})
    except el.NotColumnwise as e:
        return [], f"Stream Selector stays record-wise: {e}"
    if not routes:
        return [], "Stream Selector with only a default lane"
    op = {"op": "route", "routes": routes, **({"default": default} if default else {})}
    return [{"op": "with_columns", "python_expressions": cols}, op], ""


_STRING_ONLY = re.compile(r"^\$\{\s*f:type\(\)\s*==\s*'STRING'\s*\}$")


class _NoName(Exception):
    pass


def _args(text: str) -> list[str]:
    """Split a call's argument text at top-level commas (quotes and parentheses balanced)."""
    out, depth, q, cur, i = [], 0, "", [], 0
    while i < len(text):
        c = text[i]
        if q:
            cur.append(c)
            if c == "\\" and i + 1 < len(text):
                i += 1
                cur.append(text[i])
            elif c == q:
                q = ""
        elif c in "'\"":
            q = c
            cur.append(c)
        elif c == "(":
            depth += 1
            cur.append(c)
        elif c == ")":
            depth -= 1
            cur.append(c)
        elif c == "," and depth == 0:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur).strip())
    return [a for a in out if a != ""]


def _name_py(e: str) -> str:
    """Python source (`name` = the current column name, a str) for an EL expression of f:name(): the string functions whose Java and Python results agree for any
    string. Anything else raises _NoName (the Field Mapper then stays record-wise)."""
    e = e.strip()
    if e == "f:name()":
        return "name"
    m = re.fullmatch(r"'((?:[^'\\]|\\.)*)'", e) or re.fullmatch(r'"((?:[^"\\]|\\.)*)"', e)
    if m:
        if "\\" in m.group(1):
            raise _NoName(f"an escape sequence in the string literal {e}")
        return repr(m.group(1))
    m = re.fullmatch(r"(str:[A-Za-z]+)\((.*)\)", e, re.S)
    if not m:
        raise _NoName(f"{e!r} is not f:name() or a string function of it")
    fn, a = m.group(1), _args(m.group(2))
    if fn in ("str:toLower", "str:toUpper", "str:trim") and len(a) == 1:
        return f"({_name_py(a[0])}).{ {'str:toLower': 'lower', 'str:toUpper': 'upper', 'str:trim': 'strip'}[fn] }()"
    if fn == "str:concat" and len(a) == 2:
        return f"({_name_py(a[0])} + {_name_py(a[1])})"
    if fn == "str:replace" and len(a) == 3:
        return f"({_name_py(a[0])}).replace({_name_py(a[1])}, {_name_py(a[2])})"
    raise _NoName(f"{fn} is not translated for a column name")


def _mapper_ops(s: Stage, consts: dict, attrs: set) -> tuple[list[dict], str]:
    """Field Mapper as `rename.name_expression` (FIELD_NAMES) or `with_columns.bulk_python_expressions` (FIELD_VALUES), or ([], why not). Both need registry 0.10.206.

    FIELD_NAMES: the mapping expression is an EL string of f:name() (toLower, toUpper, trim, concat, replace), evaluated by the component once per column name.
    FIELD_VALUES: only with the condition `f:type() == 'STRING'` and a string-valued expression of f:value(): it becomes the expression over `pl.col(pl.String)`,
    applied to every string column with each column keeping its name. Without that condition SDC also maps numbers (to strings), and a conditional on the value
    gives one column values of different types, which a DataFrame column cannot hold, so those stay record-wise. Header-attribute columns are never touched."""
    c = s.conf
    if s.preconditions or c.get("stageRequiredFields"):
        return [], "Field Mapper with stage preconditions or required fields: record filtering has no op"
    on = c.get("fieldMapperConfig.operateOn")
    cond = (c.get("fieldMapperConfig.conditionalExpression") or "").strip()
    agg = (c.get("fieldMapperConfig.aggregationExpression") or "").strip()
    expr = c.get("fieldMapperConfig.mappingExpression")
    if agg not in ("", "${fields}") or not isinstance(expr, str):
        return [], "Field Mapper with an aggregation expression: no op"
    if on == "FIELD_NAMES":
        if cond:
            return [], "Field Mapper renaming only the fields a condition selects: `name_expression` renames every column"
        if attrs:
            return [], "Field Mapper renaming every field while header attributes are carried as columns: the attribute columns would be renamed too"
        try:
            parts = []
            for k, text in el._split(expr):
                parts.append(repr(text) if k == "lit" else _name_py(text))
        except _NoName as e:
            return [], f"Field Mapper stays record-wise: {e}"
        return [{"op": "rename", "name_expression": " + ".join(f"({p})" for p in parts) if parts else "name"}], ""
    if on == "FIELD_VALUES":
        if not _STRING_ONLY.match(cond):
            return [], "Field Mapper on values without the condition f:type() == 'STRING': it maps numbers too, and a value-dependent condition gives a column values of two types"
        if attrs:
            return [], "Field Mapper on values while header attributes are carried as string columns: the attribute columns would be mapped too"
        try:
            src, kind = el.translate_polars_kind(expr, field_ctx=True, consts=consts, attrs=attrs)
        except el.NotColumnwise as e:
            return [], f"Field Mapper stays record-wise: {e}"
        if kind not in ("str", "strlit") or "pl.lit(name)" in src or ".alias(" in src or "__attr_" in src:
            return [], "Field Mapper value expression is not a plain string function of f:value()"
        return [{"op": "with_columns", "bulk_python_expressions": [src.replace("pl.col(name)", "pl.col(pl.String)")]}], ""
    return [], f"Field Mapper operating on {on}: no op"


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
            if r.get("targetType") in ("STRING", "BOOLEAN", "FLOAT", "DOUBLE"):
                return [], f"type {r['targetType']}: a DataFrame cast reads and writes such values differently (Java's number text, `1e3` read as 1, only `true` is true)"
            if (r.get("inputFieldEmpty") or "ERROR") != "ERROR":
                return [], "Field Type Converter with an empty-text setting: no cast-with-empty op"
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
        return _mapper_ops(s, consts, attrs)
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
