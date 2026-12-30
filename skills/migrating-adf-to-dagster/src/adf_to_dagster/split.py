"""Splitting a pipeline into assets around the activities a registry component runs.

An ADF pipeline is one run with shared state (variables, activity outputs). A registry component is its own asset, so a pipeline holding one is cut
into Python segments and component assets joined by asset dependencies. That only works when nothing needs to cross a cut, so every condition is
checked and, when one fails, the pipeline is NOT split: the component-backed activities become loud stubs that say why.

Component-backed activities (top level of the pipeline only):
  ExecuteSSISPackage        -> SsisWorkspaceComponent (declared package, no catalog needed to load)
  SynapseNotebook, SparkJob -> AzureSynapseComponent (declared notebook or Spark job definition)
  Copy, SQL to SQL          -> SQLToDatabaseAssetComponent
  Copy, delimited text in blob or ADLS Gen2 to SQL -> ObjectStoreCopyAssetComponent with dest_table (one literal file, header row, credentials the component takes)
  Copy, same-format files in blob, ADLS Gen2 or S3 -> ObjectStoreCopyAssetComponent (binary; file, folder, `*` file / folder wildcards, flatten, merge, modified window, delete after copy)
  Copy, SQL table or query to one Parquet file   -> SqlToFileAssetComponent
  Delete (blob or ADLS Gen2)                     -> FsspecDeleteAssetComponent
  Validation (blob or ADLS Gen2)                 -> WaitUntilAssetComponent (adls_path_exists)
  Script whose output nothing reads              -> SqlAssetComponent (sql_statements, named_parameters)
  SqlServerStoredProcedure  -> SqlServerStoredProcedureWorkspaceComponent (declared procedures, no discovery)
"""

import codecs
import json
import re
from dataclasses import dataclass, field

from .expr import is_dynamic
from .families import SQL_LS, SQL_SINKS, SQL_SOURCES, source_query
from .model import Activity, Factory, Pipeline, parse_activities



class NotEligible(Exception):
    pass


@dataclass
class Comp:
    kind: str                     # ssis | synapse_notebook | synapse_spark | sqlcopy | adls_copy | file_copy | sql_file | warehouse_flow | sproc
    activity: str
    key: list[str]                # asset key path (the first one, for a component that makes several)
    spec: dict = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    used_ls: list[str] = field(default_factory=list)
    extra_keys: list[list[str]] = field(default_factory=list)       # the other asset keys of a component that makes several


@dataclass
class Node:
    kind: str                     # segment | component
    acts: list[Activity]
    comp: Comp | None = None
    deps: list[int] = field(default_factory=list)       # indexes of the nodes this one waits for


def _slug(s: str) -> str:
    return re.sub(r"[^0-9a-zA-Z]+", "_", s).strip("_").lower() or "x"


def _literal(v) -> bool:
    return not is_dynamic(v) and not (isinstance(v, str) and v.startswith("["))


def _ref_name(d) -> str:
    n = (d or {}).get("referenceName") if isinstance(d, dict) else None
    return n if isinstance(n, str) and _literal(n) else ""


def _ssis(a: Activity) -> Comp:
    tp = a.props if isinstance(a.props, dict) else {}
    loc = tp.get("packageLocation") or {}
    if loc.get("type") != "SSISDB":
        raise NotEligible(f"package location type {loc.get('type')!r}: only packages deployed to an SSISDB catalog are translated")
    path = loc.get("packagePath")
    if not isinstance(path, str) or not _literal(path):
        raise NotEligible("the package path is an expression")
    parts = [x for x in path.split("/") if x]
    if len(parts) != 3:
        raise NotEligible(f"package path {path!r} is not folder/project/package")
    folder, project, pkg = parts[0], parts[1], re.sub(r"\.dtsx$", "", parts[2], flags=re.I)
    params = {}
    for k, v in (tp.get("packageParameters") or {}).items():
        val = v.get("value") if isinstance(v, dict) and "value" in v else v
        if not _literal(val):
            raise NotEligible(f"package parameter {k!r} is an expression, which a declared package cannot take")
        params[k] = val
    notes = []
    dropped = [k for k in ("projectParameters", "propertyOverrides", "projectConnectionManagers", "packageConnectionManagers", "environmentPath",
                           "executionCredential", "logLocation") if tp.get(k)]
    if dropped:
        notes.append(f"{', '.join(dropped)} are not carried over to the package run")
    return Comp("ssis", a.name, ["ssis", folder, project, pkg],
                {"folder": folder, "project": project, "package": pkg, "params": params}, notes)


def _synapse_ws(f: Factory, a: Activity) -> str:
    ls = f.linked_services.get(a.linked_service)
    ep = (ls.props.get("endpoint") if ls else "") or ""
    m = re.match(r"https?://([^.]+)\.", ep) if isinstance(ep, str) else None
    return m.group(1) if m else (f.workspace if not a.linked_service else "")          # a Synapse workspace pipeline runs in its own workspace


def _synapse(f: Factory, a: Activity) -> Comp:
    tp = a.props if isinstance(a.props, dict) else {}
    if a.type == "SynapseNotebook":
        name, kind, prefix = _ref_name(tp.get("notebook")), "synapse_notebook", "synapse_notebook_"
        params = {}
        for k, v in (tp.get("parameters") or {}).items():
            val, typ = (v.get("value"), str(v.get("type", "string")).lower()) if isinstance(v, dict) and "value" in v else (v, "string")
            if not _literal(val):
                raise NotEligible(f"notebook parameter {k!r} is an expression, which the component's configuration cannot take")
            params[k] = _TYPE_COERCE.get(typ, str)(val) if typ != "string" else str(val)
        extra = [k for k in ("sparkPool", "executorSize", "driverSize", "numExecutors", "conf", "configurationType", "targetSparkConfiguration", "sparkConfig")
                 if tp.get(k)]
    else:
        name, kind, prefix, params = _ref_name(tp.get("sparkJob")), "synapse_spark", "synapse_spark_job_", {}
        params = _spark_job_overrides(tp)
        extra = []
    if not name:
        raise NotEligible("the notebook or job reference is an expression or missing")
    # registry 0.10.232 (templates #195): each declared notebook / job takes an `asset_key`, so a Synapse name with spaces or punctuation
    # ("Transform Sales") gets a valid key; the converter writes the key itself (every other character becomes "_") so it never depends on the
    # component's own sanitizing
    key = prefix + re.sub(r"[^A-Za-z0-9_]", "_", name)
    notes = [f"{', '.join(extra)} are not carried over (the component runs the notebook as saved)"] if extra else []
    if key != prefix + name:
        notes.append(f"asset key {key} ({name!r} is not a valid Dagster name)")
    return Comp(kind, a.name, [key], {"name": name, "asset_key": key, "workspace": _synapse_ws(f, a), "linked_service": a.linked_service,
                                      "params": params}, notes)


_SPARK_SIZES = {"small": "Small", "medium": "Medium", "large": "Large", "xlarge": "XLarge", "xxlarge": "XXLarge"}


def _yaml_text_ok(v: str) -> bool:
    """A string Dagster's template rendering keeps a string, or turns into a number the component's str() gives back unchanged."""
    import ast
    try:
        val = ast.literal_eval(v.strip())
    except (ValueError, SyntaxError):
        return True
    return isinstance(val, (int, float)) and not isinstance(val, bool) and str(val) == v


def _spark_job_overrides(tp: dict) -> dict:
    """A SparkJob activity's literal overrides as AzureSynapseComponent's declared Spark job fields (registry 0.10.234, templates #232: the saved definition is
    changed in memory and submitted with begin_debug_spark_job_definition; the saved definition is not changed). An expression (an argument read from
    @pipeline().parameters, as in the sample `Score with override`) cannot be passed, because the YAML holds no run-time value: not eligible."""
    rest = [k for k in ("targetSparkConfiguration", "scanFolder", "files", "pythonCodeReference", "filesV2", "configurationType", "jars", "pyFiles")
            if tp.get(k) not in (None, "", [], {})]
    if rest:
        raise NotEligible(f"Spark job overrides ({', '.join(rest)}) have no field on AzureSynapseComponent's declared Spark job")
    out: dict = {}
    for adf, fld in (("args", "args"), ("file", "file"), ("className", "class_name"), ("conf", "conf"), ("driverSize", "driver_size"),
                     ("executorSize", "executor_size"), ("numExecutors", "num_executors"), ("targetBigDataPool", "target_big_data_pool")):
        v = tp.get(adf)
        if v in (None, "", [], {}):
            continue
        if is_dynamic(v):
            raise NotEligible(f"Spark job override {adf} is an expression, which the component's configuration cannot take (it holds no run-time value)")
        if adf == "args":
            if not isinstance(v, list) or not all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in v):
                raise NotEligible("Spark job args are not a list of literal values")
            v = [str(x) for x in v]
            if not all(_yaml_text_ok(x) for x in v):
                raise NotEligible("a Spark job argument reads as a Python literal, which Dagster's YAML rendering would change")
        elif adf == "conf":
            if not isinstance(v, dict) or not all(isinstance(x, (str, int, float, bool)) for x in v.values()):
                raise NotEligible("Spark job conf is not a map of literal values")
        elif adf in ("driverSize", "executorSize"):
            if str(v).lower() not in _SPARK_SIZES:
                raise NotEligible(f"{adf} {v!r} is not a Synapse node size (Small to XXLarge)")
            v = _SPARK_SIZES[str(v).lower()]
        elif adf == "numExecutors":
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise NotEligible(f"numExecutors {v!r} is not a number")
        elif adf == "targetBigDataPool":
            v = _ref_name(v)
            if not v:
                raise NotEligible("the target Spark pool is an expression or not a pool reference")
        elif not isinstance(v, str) or not _yaml_text_ok(v):
            raise NotEligible(f"Spark job override {adf} is not a plain literal")
        out[fld] = v
    return out


def _column_mapping(tr) -> dict:
    """{source column: sink column} of a TabularTranslator that maps columns by name, or {} when the Copy has no mapping (the default mapping, by name).
    An explicit ADF mapping copies only the mapped columns, which is `column_mapping_mode: mapped_only`. Anything else (ordinals, paths, expressions, two
    sources into one sink column) is not eligible."""
    if not tr:
        return {}
    if not (isinstance(tr, dict) and tr.get("type") == "TabularTranslator") or is_dynamic(tr):
        raise NotEligible("only a TabularTranslator with literal mappings is translated for this component")
    out: dict = {}
    for m in tr.get("mappings") or []:
        src, snk = (m or {}).get("source") or {}, (m or {}).get("sink") or {}
        if "path" in src or "path" in snk or "ordinal" in src or "ordinal" in snk or not src.get("name") or not snk.get("name"):
            raise NotEligible("a column mapping by ordinal or path (not by name) is not covered by the component")
        out[src["name"]] = snk["name"]
    if len(set(out.values())) != len(out):
        raise NotEligible("two source columns map to one sink column")
    return out


_JSON_KEY = re.compile(r"^[A-Za-z_][\w-]*$")
_JSON_TOKEN = re.compile(r"""\[\s*'([^']*)'\s*\]|\[\s*"([^"]*)"\s*\]|\[\s*(-?\d+)\s*\]|\.?([^.\[\]]+)""")


def _yaml_safe_json_path(path: str) -> str:
    """The path as the component's YAML can carry it. Dagster renders every string attribute as a native Jinja template, which turns a string that reads as a
    Python literal ("['sku']", "1") into that value, so a path relative to the collection element is written dotted ('sku', 'price.amount', 'a[0].b'), which the
    component parses the same way. A key that dotted form cannot spell (a dot, a space, a quote, a leading digit) is written in bracket form ("['unit price']"):
    the template turns it into a list, which the component (registry 0.10.234, templates #228) turns back into the path as written. A key holding both quote
    characters is not eligible."""
    import ast
    p = path.strip()
    if p.startswith("$"):
        out = p
    else:
        tokens, i = [], 0
        while i < len(p):
            m = _JSON_TOKEN.match(p, i)
            if not m or m.end() == i:
                raise NotEligible(f"JSON path {path!r} is not one the component reads")
            tokens.append(int(m.group(3)) if m.group(3) is not None else next(g for g in (m.group(1), m.group(2), m.group(4)) if g is not None))
            i = m.end()
        if not tokens:
            raise NotEligible(f"JSON path {path!r} is empty")
        if isinstance(tokens[0], str) and all(isinstance(t, int) or _JSON_KEY.match(t) for t in tokens):
            out = "".join((f"[{t}]" if isinstance(t, int) else (t if k == 0 else "." + t)) for k, t in enumerate(tokens))
        else:
            if any(isinstance(t, str) and "'" in t and '"' in t for t in tokens):
                raise NotEligible(f"JSON path {path!r} has a key with both quote characters, which the component's path syntax cannot spell")
            return "".join(f"[{t}]" if isinstance(t, int) else (f'["{t}"]' if "'" in t else f"['{t}']") for t in tokens)
    try:
        ast.literal_eval(out)
    except (ValueError, SyntaxError):
        return out
    raise NotEligible(f"JSON path {path!r} reads as a literal when Dagster renders the YAML")


def _json_path_mapping(tr) -> tuple[list, str | None]:
    """([{path, column}], collectionReference) of a TabularTranslator whose every mapping reads a JSON path into a named sink column (registry 0.10.232,
    `json_path_mappings` + `collection_reference`, templates #207). Anything else (names, ordinals, sink types other than the name, expressions) is not eligible."""
    if not (isinstance(tr, dict) and tr.get("type") == "TabularTranslator") or is_dynamic(tr) or set(tr) - {"type", "mappings", "collectionReference", "mapComplexValuesToString"}:
        raise NotEligible("only a TabularTranslator with literal path mappings is translated for this component")
    coll = tr.get("collectionReference")
    if coll is not None and (not isinstance(coll, str) or not coll.strip()):
        raise NotEligible("the collection reference is not a literal path")
    out = []
    for m in tr.get("mappings") or []:
        src, snk = (m or {}).get("source") or {}, (m or {}).get("sink") or {}
        path, col = src.get("path"), snk.get("name")
        if not isinstance(path, str) or not path or not isinstance(col, str) or not col or "ordinal" in snk or "path" in snk:
            raise NotEligible("a JSON mapping that is not a path into a named column is not covered by the component")
        out.append({"path": _yaml_safe_json_path(path), "column": col})
    if not out:
        raise NotEligible("a translator with no mappings")
    if len({m["column"] for m in out}) != len(out):
        raise NotEligible("two paths map to one sink column")
    return out, _yaml_safe_json_path(coll) if coll else None


def _sqlcopy(f: Factory, a: Activity) -> Comp:
    tp = a.props if isinstance(a.props, dict) else {}
    src, snk = tp.get("source"), tp.get("sink")
    if not a.inputs or not a.outputs:
        raise NotEligible("no input or output dataset")
    dsi, dso = f.datasets.get(_ref_name(a.inputs[0])), f.datasets.get(_ref_name(a.outputs[0]))
    if dsi is None or dso is None:
        raise NotEligible("an input or output dataset is not in the export")
    if is_dynamic(a.inputs[0].get("parameters")) or is_dynamic(a.outputs[0].get("parameters")) or is_dynamic(dsi.props) or is_dynamic(dso.props) or is_dynamic(src):
        raise NotEligible("table or query come from expressions, which a component's configuration cannot take")
    behavior = str(snk.get("writeBehavior", "insert")).lower()
    if behavior not in ("insert", "upsert") or snk.get("sqlWriterStoredProcedureName"):
        raise NotEligible("stored-procedure sinks and write behaviors other than insert and upsert are not covered by the component (it appends, replaces, upserts or fails)")
    pre = snk.get("preCopyScript")
    if pre is not None and (not isinstance(pre, str) or not _literal(pre)):
        raise NotEligible("preCopyScript is an expression, which the component's configuration cannot take")
    keys = None
    if behavior == "upsert":
        keys = (snk.get("upsertSettings") or {}).get("keys")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and _literal(k) for k in keys):
            raise NotEligible("an upsert sink needs literal key columns (upsertSettings.keys)")
        if (snk.get("upsertSettings") or {}).get("useTempDB") is False or (snk.get("upsertSettings") or {}).get("interimSchemaName"):
            raise NotEligible("the upsert's interim schema is not configurable in the component (it stages in a table beside the target)")
    mapping = _column_mapping(tp.get("translator"))
    envs = []
    for ds in (dsi, dso):
        ls = f.linked_services.get(ds.linked_service)
        if ls is None or ls.type not in SQL_LS:
            raise NotEligible(f"linked service {ds.linked_service!r} is not a SQL linked service in the export")
        envs.append("ADF_CONN_" + re.sub(r"\W", "_", ls.name).upper())

    def table(ds):
        t = ds.props.get("tableName")
        if isinstance(t, str) and t:
            parts = [x.strip('[]"` ') for x in t.split(".")]
            return (parts[-2] if len(parts) > 1 else None), parts[-1]
        if ds.props.get("table"):
            return ds.props.get("schema"), ds.props["table"]
        return None, None

    ssch, stab = table(dsi)
    dsch, dtab = table(dso)
    if not dtab:
        raise NotEligible("the sink dataset names no table")
    attrs: dict = {"source_url_env_var": envs[0], "destination_url_env_var": envs[1], "destination_table": dtab, "if_exists": "append"}
    if keys:
        attrs.update({"if_exists": "upsert", "upsert_key_columns": keys})
    if dsch:
        attrs["destination_schema"] = dsch
    if pre:
        attrs["pre_copy_script"] = pre
    if mapping:
        attrs.update({"column_mapping": mapping, "column_mapping_mode": "mapped_only"})
    if source_query(src):
        attrs["source_query"] = source_query(src)
    elif src.get("sqlReaderStoredProcedureName"):
        raise NotEligible("a stored-procedure source is not covered by the component")
    elif stab:
        attrs["source_table"] = stab
        if ssch:
            attrs["source_schema"] = ssch
    else:
        raise NotEligible("the source dataset names no table and the Copy has no query")
    return Comp("sqlcopy", a.name, [], {"attrs": attrs}, ["rows are moved through pandas in chunks (the component's own method); column types follow pandas, not the dataset schema"]
                + (["the column mapping lists the columns to copy: only those are written (column_mapping_mode mapped_only), as in ADF"] if mapping else [])
                + (["preCopyScript runs once on the destination before the first write"] if pre else []),
                [ds.linked_service for ds in (dsi, dso)])


_ADLS_LOCATION = {"AzureBlobStorageLocation": "container", "AzureBlobFSLocation": "fileSystem"}
_ADLS_STORE_KEYS_OK = {"type", "recursive", "maxConcurrentConnections", "disableMetricsCollection", "enablePartitionDiscovery"}
_ADLS_CODEC = {None: None, "": None, "none": None, "gzip": "gzip", "bzip2": "bz2"}


def _ds_table(ds):
    t = ds.props.get("tableName")
    if isinstance(t, str) and t:
        parts = [x.strip('[]"` ') for x in t.split(".")]
        return (parts[-2] if len(parts) > 1 else None), parts[-1]
    if ds.props.get("table"):
        return ds.props.get("schema"), ds.props["table"]
    return None, None


_ESCAPE_NOTE = ("a quote inside a quoted value is read as two quotes; ADF's default escape character is a backslash, so for files that write \\\" set csv_escapechar "
                "(it also drops every other backslash)")


def _adls_credentials(ls) -> tuple[dict, str]:
    """(component credential fields, what to set) for a blob or ADLS Gen2 linked service. The export keeps the NAMES of the secret properties (their values are
    dropped), so the kind of credential is known: a SAS token, an account key or a connection string. A service principal or managed identity has no field in
    the component, so those stay on the inline copy (fsspec storage options)."""
    keys = {k.lower() for k in ls.props}
    base = "ADF_ADLS_" + re.sub(r"\W", "_", ls.name).upper()
    if keys & {"serviceprincipalid", "serviceprincipalkey", "serviceprincipalcredential", "tenant"} or str(ls.props.get("authenticationType", "")).lower() not in ("", "accountkey", "sas", "sasuri", "connectionstring"):
        raise NotEligible(f"linked service {ls.name!r} authenticates with a service principal or managed identity, which the component has no field for")
    if keys & {"sasuri", "sastoken"}:
        return ({"azure_account_name_env_var": base + "_ACCOUNT_NAME", "azure_sas_token_env_var": base + "_SAS_TOKEN"},
                f"{base}_ACCOUNT_NAME (the storage account name) and {base}_SAS_TOKEN (the SAS token, without the leading '?'); the linked service uses a SAS")
    if "connectionstring" in keys:
        return {"connection_string_env_var": base + "_CONNECTION_STRING"}, f"{base}_CONNECTION_STRING (the storage account's connection string)"
    if "accountkey" in keys:
        return ({"azure_account_name_env_var": base + "_ACCOUNT_NAME", "azure_account_key_env_var": base + "_ACCOUNT_KEY"},
                f"{base}_ACCOUNT_NAME and {base}_ACCOUNT_KEY (the linked service uses an account key)")
    raise NotEligible(f"linked service {ls.name!r} names no SAS, account key or connection string in the export, so the credential the component needs is unknown")


def _adlscopy(f: Factory, a: Activity) -> Comp:
    """Copy, delimited text in blob or ADLS Gen2 -> SQL table, as ObjectStoreCopyAssetComponent with dest_table. Only what the component's fields reproduce: one literal file with a
    header row, insert (not upsert) into a table, no column mapping (the component renames columns but cannot drop the unmapped ones), no partition columns,
    wildcards or folder filters. Values are read as text with the dataset's null value as NULL (`read_as_text` + `null_value`, registry 0.10.207), as the
    inline copy does. Since 0.10.228 also a JSON file, read with JSON's own types (`json_native_types`; one array or one object per line is detected per file,
    `json_lines: auto`, 0.10.229), and an Excel sheet with a header row, read as text with `NA` kept (`read_as_text`). Anything else stays the
    inline copy."""
    import codecs
    tp = a.props if isinstance(a.props, dict) else {}
    src, snk = tp.get("source"), tp.get("sink")
    if not a.inputs or not a.outputs:
        raise NotEligible("no input or output dataset")
    dsi, dso = f.datasets.get(_ref_name(a.inputs[0])), f.datasets.get(_ref_name(a.outputs[0]))
    if dsi is None or dso is None:
        raise NotEligible("an input or output dataset is not in the export")
    if is_dynamic(a.inputs[0].get("parameters")) or is_dynamic(a.outputs[0].get("parameters")) or is_dynamic(dsi.props) or is_dynamic(dso.props) or is_dynamic(src) or is_dynamic(snk):
        raise NotEligible("file, table or settings come from expressions, which a component's configuration cannot take")
    if dsi.type not in ("DelimitedText", "Json", "Excel"):
        raise NotEligible(f"dataset type {dsi.type} is not DelimitedText, Json or Excel")
    loc = dsi.props.get("location")
    top = _ADLS_LOCATION.get(loc.get("type")) if isinstance(loc, dict) else None
    if top is None:
        raise NotEligible("the source is not an Azure Blob Storage or ADLS Gen2 location")
    container, folder, fname = loc.get(top), (loc.get("folderPath") or ""), loc.get("fileName")
    if not all(isinstance(x, str) and _literal(x) for x in (container, folder)) or not isinstance(fname, str) or not fname or not _literal(fname):
        raise NotEligible("the dataset does not name one literal container, folder and file (wildcards and file lists stay inline)")
    ss = src.get("storeSettings") or {}
    extra = sorted(k for k in ss if k not in _ADLS_STORE_KEYS_OK)
    if extra or ss.get("enablePartitionDiscovery"):
        raise NotEligible(f"store settings {', '.join(extra or ['enablePartitionDiscovery'])} (wildcards, filters, partition columns) are not covered by the component")
    if (src.get("formatSettings") or {}).get("skipLineCount") or src.get("additionalColumns"):
        raise NotEligible("skipLineCount and additional columns are not covered by the component")
    pr = dsi.props
    if dsi.type != "Json" and pr.get("firstRowAsHeader") is not True:
        raise NotEligible("a file without a header row needs a column mapping by ordinal, which the component cannot take")
    json_paths = None
    if tp.get("translator"):
        if dsi.type != "Json":
            raise NotEligible("an explicit column mapping copies only the mapped columns; the component renames columns but cannot drop the others")
        json_paths = _json_path_mapping(tp["translator"])                        # 0.10.232: path mappings over a JSON file, one row per document or element
    if str(snk.get("writeBehavior", "insert")).lower() != "insert" or snk.get("sqlWriterStoredProcedureName"):
        raise NotEligible("only insert into a table is covered (upsert and stored-procedure sinks stay inline)")
    pre = snk.get("preCopyScript")
    if pre is not None and (not isinstance(pre, str) or not _literal(pre)):
        raise NotEligible("preCopyScript is an expression, which the component's configuration cannot take")
    ls = f.linked_services.get(dsi.linked_service)
    if ls is None or ls.type not in ("AzureBlobStorage", "AzureBlobFS"):
        raise NotEligible(f"linked service {dsi.linked_service!r} is not a blob or ADLS Gen2 linked service in the export")
    cred, cred_note = _blob_credentials(ls)
    sls = f.linked_services.get(dso.linked_service)
    if sls is None or sls.type not in SQL_LS:
        raise NotEligible(f"linked service {dso.linked_service!r} is not a SQL linked service in the export")
    dsch, dtab = _ds_table(dso)
    if not dtab:
        raise NotEligible("the sink dataset names no table")
    attrs: dict = {"source_url": "abfs://" + "/".join(x.strip("/") for x in (container, folder, fname) if x), "source_storage_options_env_vars": _storage_env(cred),
                   "source_format": "csv", "table_url_env_var": "ADF_CONN_" + re.sub(r"\W", "_", sls.name).upper(), "dest_table": dtab, "table_if_exists": "append", "header_row": 0,
                   "read_as_text": True, "null_value": pr.get("nullValue", "")}
    if dsch:
        attrs["table_schema"] = dsch
    if pre:
        attrs["table_pre_sql"] = pre
    if dsi.type in ("Json", "Excel"):
        return _adls_json_excel(a, dsi, attrs, cred_note, dso, json_paths)
    delim = pr.get("columnDelimiter", ",")
    if not isinstance(delim, str) or len(delim) != 1:
        raise NotEligible("the column delimiter is not one character")
    if delim != ",":
        attrs["csv_delimiter"] = delim
    quote = pr.get("quoteChar", '"')
    if not isinstance(quote, str) or len(quote) != 1:
        raise NotEligible("a dataset without a quote character is not covered")
    if quote != '"':
        attrs["csv_quotechar"] = quote
    esc = pr.get("escapeChar", "\\")
    if isinstance(esc, str) and len(esc) == 1 and esc not in ("\\", quote):
        attrs["csv_escapechar"] = esc
    elif esc not in ("\\", "", quote):
        raise NotEligible("the escape character is not one character")
    rd = pr.get("rowDelimiter")
    if rd not in (None, "", "\n", "\r\n", "\r"):
        raise NotEligible(f"row delimiter {rd!r} is not covered (the component takes one character)")
    if rd == "\r":
        attrs["row_delimiter"] = "\r"
    codec = pr.get("compressionCodec")
    codec = str(codec).lower() if codec else None
    if codec not in _ADLS_CODEC:
        raise NotEligible(f"compression {pr.get('compressionCodec')!r} is not covered (gzip and bzip2 are)")
    if _ADLS_CODEC[codec]:
        attrs["source_compression"] = _ADLS_CODEC[codec]
    try:
        enc = codecs.lookup(str(pr.get("encodingName") or "UTF-8").strip().lower().replace(" without bom", "")).name
    except LookupError:
        raise NotEligible(f"encoding {pr.get('encodingName')!r} is not known to Python")
    if enc != "utf-8":
        attrs["encoding"] = enc
    notes = ["read by the registry component through fsspec (adlfs), as text with the null value as NULL; pandas writes the table, so a missing table is created with text columns "
             "(ADF converts by the dataset schema) and an existing table's column types are used by the database",
             f"credentials: set {cred_note}",
             _ESCAPE_NOTE]
    return Comp("adls_copy", a.name, [], {"attrs": attrs}, notes, [dso.linked_service])


def _adls_json_excel(a: Activity, dsi, attrs: dict, cred_note: str, dso, json_paths=None) -> Comp:
    """The JSON and Excel cases of _adlscopy (registry 0.10.228; `json_lines: auto` 0.10.229; JSON path mappings 0.10.232)."""
    import codecs
    pr = dsi.props
    attrs = {k: v for k, v in attrs.items() if k not in ("read_as_text", "null_value", "header_row")}
    if dsi.type == "Json":
        codec = pr.get("compressionCodec")
        codec = str(codec).lower() if codec else None
        if codec not in _ADLS_CODEC:
            raise NotEligible(f"compression {pr.get('compressionCodec')!r} is not covered (gzip and bzip2 are)")
        attrs.update({"source_format": "json", "json_lines": "auto", "json_native_types": True})        # auto (0.10.229): a leading [ is one array, else one object per line
        if _ADLS_CODEC[codec]:
            attrs["source_compression"] = _ADLS_CODEC[codec]
        try:
            enc = codecs.lookup(str(pr.get("encodingName") or "UTF-8").strip().lower().replace(" without bom", "")).name
        except LookupError:
            raise NotEligible(f"encoding {pr.get('encodingName')!r} is not known to Python")
        if enc != "utf-8":
            attrs["encoding"] = enc
        what = ("one JSON array or one object per line (detected per file, as ADF does), with JSON's own types (json_native_types: '001' stays text, an integer stays an integer when another row has null); "
                "nested objects become parent.child columns and lists their JSON text")
        if json_paths:
            mappings, coll = json_paths
            attrs["json_path_mappings"] = mappings
            if coll:
                attrs["collection_reference"] = coll
            what = (f"one JSON array, one object or one object per line (detected per file), only the {len(mappings)} mapped paths, "
                    + (f"one row per element of {coll} (a path starting with $ read from the document)" if coll else "one row per document")
                    + ", with JSON's own types; objects and arrays are written as their JSON text and the sink columns' types in the mapping are not applied")
    else:
        if pr.get("range"):
            raise NotEligible("an Excel range is not covered by the component")
        sheet = pr.get("sheetName", pr.get("sheetIndex"))
        if sheet is not None and not isinstance(sheet, (str, int)):
            raise NotEligible("the Excel sheet is not a literal name or index")
        attrs.update({"source_format": "excel", "header_row": 0, "read_as_text": True, "null_value": pr.get("nullValue", "")})
        if sheet is not None:
            attrs["sheet_name"] = sheet
        what = "the sheet as text, with the null value and empty cells as NULL and pandas' missing tokens such as NA kept as text"
    notes = [f"read by the registry component through fsspec (adlfs): {what}; pandas writes the table, so a missing table is created from the frame's types "
             "and an existing table's column types are used by the database",
             f"credentials: set {cred_note}"]
    return Comp("adls_copy", a.name, [], {"attrs": attrs, "excel": dsi.type == "Excel"}, notes, [dso.linked_service])


_FILE_FAMILY = {"Binary", "DelimitedText", "Json", "Parquet", "Avro", "Orc"}
_COPY_SRC_STORE_OK = {"type", "recursive", "maxConcurrentConnections", "disableMetricsCollection", "wildcardFileName", "enablePartitionDiscovery",
                      "wildcardFolderPath", "modifiedDatetimeStart", "modifiedDatetimeEnd", "deleteFilesAfterCompletion"}
_COPY_SNK_STORE_OK = {"type", "copyBehavior", "maxConcurrentConnections", "disableMetricsCollection", "blockSizeInMB"}
_S3_LOCATION = "AmazonS3Location"


def _blob_credentials(ls) -> tuple[dict, str]:
    """object_store_copy_asset / sql_to_file_asset / fsspec_delete_asset credential fields for a blob or ADLS Gen2 linked service (registry 0.10.227): an
    account key, a connection string, a SAS token or a service principal with a secret. A managed identity or a certificate has no field, so those stay inline."""
    keys = {k.lower() for k in ls.props}
    base = "ADF_ADLS_" + re.sub(r"\W", "_", ls.name).upper()
    auth = str(ls.props.get("authenticationType", "")).lower()
    if keys & {"serviceprincipalid", "tenant"} or auth == "serviceprincipal":
        if "serviceprincipalcert" in str(ls.props.get("servicePrincipalCredentialType", "")).lower() or keys & {"serviceprincipalembeddedcert", "serviceprincipalcredential"}:
            raise NotEligible(f"linked service {ls.name!r} authenticates with a service principal certificate, which the components have no field for")
        return ({"azure_account_name_env_var": base + "_ACCOUNT_NAME", "azure_tenant_id_env_var": base + "_TENANT_ID",
                 "azure_client_id_env_var": base + "_CLIENT_ID", "azure_client_secret_env_var": base + "_CLIENT_SECRET"},
                f"{base}_ACCOUNT_NAME, {base}_TENANT_ID, {base}_CLIENT_ID and {base}_CLIENT_SECRET (the linked service uses a service principal with a secret)")
    if auth not in ("", "accountkey", "sas", "sasuri", "connectionstring", "anonymous"):
        raise NotEligible(f"linked service {ls.name!r} authenticates with {ls.props.get('authenticationType')}, which the components have no field for")
    cred, note = _adls_credentials(ls)
    if "connection_string_env_var" in cred:
        cred = {"azure_connection_string_env_var": cred["connection_string_env_var"]}
    return cred, note


def _s3_credentials(ls) -> tuple[dict, str]:
    """object_store_copy_asset S3 credential fields (registry 0.10.227) for an AmazonS3 linked service: an access key and secret, plus a session token for
    temporary security credentials. With no access key in the export, ambient AWS credentials apply."""
    keys = {k.lower() for k in ls.props}
    base = "ADF_S3_" + re.sub(r"\W", "_", ls.name).upper()
    if "accesskeyid" not in keys:
        return {}, "AWS credentials in the environment (the linked service names no access key in the export, so ambient AWS credentials apply)"
    cred = {"s3_access_key_id_env_var": base + "_ACCESS_KEY_ID", "s3_secret_access_key_env_var": base + "_SECRET_ACCESS_KEY"}
    note = f"{base}_ACCESS_KEY_ID and {base}_SECRET_ACCESS_KEY"
    if "sessiontoken" in keys or str(ls.props.get("authenticationType", "")).lower() == "temporarysecuritycredentials":
        cred["s3_session_token_env_var"] = base + "_SESSION_TOKEN"
        note += f" and {base}_SESSION_TOKEN (temporary security credentials)"
    if ls.props.get("serviceUrl") and "amazonaws.com" not in str(ls.props.get("serviceUrl")):
        raise NotEligible(f"linked service {ls.name!r} points at a custom S3 endpoint ({ls.props.get('serviceUrl')}), which the component has no field for")
    return cred, note


def _blob_location(f: Factory, ds, side: str, *, s3_ok: bool = False):
    """(linked service, container, folder, file name or '', scheme) of a dataset in blob or ADLS Gen2 (or S3 when s3_ok), every part literal."""
    loc = ds.props.get("location")
    ltype = loc.get("type") if isinstance(loc, dict) else None
    if s3_ok and ltype == _S3_LOCATION:
        ls = f.linked_services.get(ds.linked_service)
        if ls is None or ls.type != "AmazonS3":
            raise NotEligible(f"linked service {ds.linked_service!r} is not an AmazonS3 linked service in the export")
        bucket, folder, fname = loc.get("bucketName"), loc.get("folderPath") or "", loc.get("fileName") or ""
        if not all(isinstance(x, str) and _literal(x) for x in (bucket, folder, fname)) or not bucket:
            raise NotEligible(f"the {side} dataset does not name a literal bucket, folder and file")
        return ls, bucket, folder.strip("/"), fname, "s3"
    top = _ADLS_LOCATION.get(ltype)
    if top is None:
        raise NotEligible(f"the {side} is not an Azure Blob Storage or ADLS Gen2 location" + ("" if s3_ok else " (S3 and file-server copies stay inline)"))
    ls = f.linked_services.get(ds.linked_service)
    if ls is None or ls.type not in ("AzureBlobStorage", "AzureBlobFS"):
        raise NotEligible(f"linked service {ds.linked_service!r} is not a blob or ADLS Gen2 linked service in the export")
    container, folder, fname = loc.get(top), loc.get("folderPath") or "", loc.get("fileName") or ""
    if not all(isinstance(x, str) and _literal(x) for x in (container, folder, fname)) or not container:
        raise NotEligible(f"the {side} dataset does not name a literal container, folder and file")
    return ls, container, folder.strip("/"), fname, "abfs"


def _copy_credentials(sls, sscheme: str, dls, dscheme: str) -> tuple[dict, list[str]]:
    """({source_storage_options_env_vars, dest_storage_options_env_vars}, what to set): each side has its own credentials."""
    c1, n1 = _store_credentials(sls, sscheme)
    c2, n2 = _store_credentials(dls, dscheme)
    out = {"source_storage_options_env_vars": _storage_env(c1), "dest_storage_options_env_vars": _storage_env(c2)}
    notes = [f"credentials: set {n1}"] + ([f"sink credentials: set {n2}"] if dls.name != sls.name else [])
    return {k: v for k, v in out.items() if v}, notes


def _store_credentials(ls, scheme: str) -> tuple[dict, str]:
    return _s3_credentials(ls) if scheme == "s3" else _blob_credentials(ls)


def _fmt_sig(ds) -> tuple:
    from .convert import _FMT_DEFAULTS
    if ds.type == "DelimitedText":
        return (ds.type,) + tuple(ds.props.get(k, d) for k, d in _FMT_DEFAULTS.items())
    return ds.type, ds.props.get("compressionCodec")


_GLOB_UNSAFE = re.compile(r"[?\^\[\]{}]")
_GLOB_UNSAFE_NO_Q = re.compile(r"[\^\[\]{}]")          # object_store_copy_asset takes ADF's ? (zero or one character) with wildcard_question_mark (0.10.228)


def _iso_literal(v, what: str) -> str:
    from datetime import datetime
    if not isinstance(v, str) or not _literal(v):
        raise NotEligible(f"{what} is an expression, which a component's configuration cannot take")
    try:
        datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        raise NotEligible(f"{what} {v!r} is not an ISO 8601 date-time")
    return v.strip()


def _file_copy(f: Factory, a: Activity) -> Comp:
    """Copy, same-format files between blob, ADLS Gen2 and S3 -> ObjectStoreCopyAssetComponent. Covered: one literal
    file, a literal folder (every file), a file-name wildcard and a folder wildcard using only `*` (fsspec's glob), with or without recursion; PreserveHierarchy,
    FlattenHierarchy and MergeFiles (delimited text and JSON, into a named sink file; a header row is kept once with `merge_skip_header_rows`); a modified-time
    window; deleteFilesAfterCompletion; account key, connection string, SAS or service-principal (secret) credentials on Azure and access-key credentials on S3.
    Prefixes, file lists, managed identity, wildcards with ^ or brackets and merges of other formats stay inline. Since 0.10.228 `?` is ADF's zero-or-one
    (`wildcard_question_mark`) and flattened files sharing a name are renamed (`flatten_name_conflict: rename`)."""
    tp = a.props if isinstance(a.props, dict) else {}
    src, snk = tp.get("source") or {}, tp.get("sink") or {}
    if not a.inputs or not a.outputs:
        raise NotEligible("no input or output dataset")
    dsi, dso = f.datasets.get(_ref_name(a.inputs[0])), f.datasets.get(_ref_name(a.outputs[0]))
    if dsi is None or dso is None:
        raise NotEligible("an input or output dataset is not in the export")
    if is_dynamic(a.inputs[0].get("parameters")) or is_dynamic(a.outputs[0].get("parameters")) or is_dynamic(dsi.props) or is_dynamic(dso.props) or is_dynamic(src) or is_dynamic(snk):
        raise NotEligible("paths or settings come from expressions, which a component's configuration cannot take")
    fam = str(src.get("type"))[:-6]
    if dsi.type != fam or dso.type != fam or str(snk.get("type"))[:-4] != fam:
        raise NotEligible("source and sink are not the same file format")
    if _fmt_sig(dsi) != _fmt_sig(dso):
        if fam == "DelimitedText":
            return _csv_to_parquet(f, a)                                     # ADF rewrites the text: a conversion
        raise NotEligible("the two datasets' format settings differ, so ADF rewrites the data (a format conversion stays inline)")
    if (src.get("formatSettings") or {}).get("skipLineCount") or src.get("additionalColumns"):
        raise NotEligible("skipLineCount and additional columns change the data")
    if tp.get("translator"):
        raise NotEligible("a column mapping is not a byte copy")
    ss, ks = src.get("storeSettings") or {}, snk.get("storeSettings") or {}
    extra = sorted(k for k in ss if k not in _COPY_SRC_STORE_OK) + sorted(k for k in ks if k not in _COPY_SNK_STORE_OK)
    if extra:
        raise NotEligible(f"store settings {', '.join(extra)} (prefixes, file lists, metadata) are not covered by object_store_copy_asset")
    behavior = str(ks.get("copyBehavior", "PreserveHierarchy"))
    if behavior not in ("PreserveHierarchy", "FlattenHierarchy", "MergeFiles"):
        raise NotEligible(f"copyBehavior {behavior} is not covered by object_store_copy_asset")
    if any(k != "type" for k in (snk.get("formatSettings") or {})):
        raise NotEligible("sink format settings (file name prefix, rows per file) change the output files")
    sls, scont, sfold, sfile, sscheme = _blob_location(f, dsi, "source", s3_ok=True)
    dls, dcont, dfold, dfile, dscheme = _blob_location(f, dso, "sink", s3_ok=True)
    creds, notes_cred = _copy_credentials(sls, sscheme, dls, dscheme)
    wild = ss.get("wildcardFileName")
    if wild is not None and (not isinstance(wild, str) or not wild or _GLOB_UNSAFE_NO_Q.search(wild)):
        raise NotEligible("the file-name wildcard uses ^ (ADF's escape) or brackets")
    wfold = ss.get("wildcardFolderPath")
    if wfold is not None and (not isinstance(wfold, str) or not wfold.strip("/") or _GLOB_UNSAFE_NO_Q.search(wfold)):
        raise NotEligible("the folder wildcard uses ^ (ADF's escape) or brackets")
    if "*" in sfile or "?" in sfile:
        raise NotEligible("the dataset's file name is a wildcard")

    def url(scheme, cont, fold, name=""):
        return f"{scheme}://" + "/".join(x for x in (cont, fold, name) if x)

    attrs: dict = {}
    many = bool(wild or wfold or not sfile)
    if behavior != "PreserveHierarchy" and not many:
        behavior = "PreserveHierarchy"                                         # one file: flatten and merge change nothing
    if many:
        # wildcardFolderPath replaces the dataset's folder: the pattern is matched under the container (as the inline copy does)
        attrs.update({"source_url": url(sscheme, scont, "" if wfold else sfold), "wildcard": wild or "*", "recursive": bool(ss.get("recursive", True))})
        if wfold:
            attrs["wildcard_folder"] = wfold.strip("/")
        if "?" in (wild or "") + (wfold or ""):
            attrs["wildcard_question_mark"] = "zero_or_one"                  # ADF's ? is zero or one character
        what = (f"every file matching {wild or '*'}" + (f" in folders matching {wfold.strip('/')}" if wfold else " under the source folder")
                + (" and their subfolders" if attrs["recursive"] else ""))
        if behavior == "MergeFiles":
            if fam not in ("DelimitedText", "Json"):
                raise NotEligible(f"MergeFiles of {fam} files is not a byte concatenation, so it stays inline")
            if not dfile:
                raise NotEligible("MergeFiles into a sink that names no file (ADF generates the name) stays inline")
            attrs.update({"dest_url": url(dscheme, dcont, dfold, dfile), "copy_behavior": "merge"})
            if fam == "DelimitedText" and dsi.props.get("firstRowAsHeader") is True:
                attrs["merge_skip_header_rows"] = True
                what += f", merged in path order into {dfile} with the first file's header row only (merge_skip_header_rows)"
            else:
                what += f", their bytes merged in path order into {dfile}"
        else:
            if dfile:
                raise NotEligible("several files are copied to one named sink file")
            attrs["dest_url"] = url(dscheme, dcont, dfold)
            if behavior == "FlattenHierarchy":
                attrs.update({"copy_behavior": "flatten", "flatten_name_conflict": "rename"})
                what += (", each written at the sink folder's root under its own name; files sharing a name are renamed <stem>_<8 hex><ext> "
                         "(flatten_name_conflict: rename; ADF generates names too, though not these)")
            else:
                what += ", to the same relative path"
    else:
        attrs.update({"source_url": url(sscheme, scont, sfold, sfile), "dest_url": url(dscheme, dcont, dfold, dfile or sfile)})
        what = "one file"
    notes = [f"runs as object_store_copy_asset: {what}, byte for byte through fsspec; ADF's file-level checks, logging and the activity output (filesWritten) are not reproduced"]
    for k, fld in (("modifiedDatetimeStart", "modified_after"), ("modifiedDatetimeEnd", "modified_before")):
        if ss.get(k):
            if not many:
                raise NotEligible("a modified-time filter on one named file stays inline")
            attrs[fld] = _iso_literal(ss[k], k)
    if attrs.get("modified_after") or attrs.get("modified_before"):
        notes.append("only files last modified in [modifiedDatetimeStart, modifiedDatetimeEnd) are copied (UTC; a naive time is UTC)")
    if ss.get("deleteFilesAfterCompletion") is True:
        attrs["after_transfer"] = "delete"
        notes.append("deleteFilesAfterCompletion: the source files are deleted once every file was copied (ADF deletes each file after it is copied, so a failed run "
                     "here deletes nothing, where ADF may already have deleted some)")
    elif ss.get("deleteFilesAfterCompletion") not in (None, False):
        raise NotEligible("deleteFilesAfterCompletion is an expression")
    attrs.update(creds)
    return Comp("file_copy", a.name, [], {"attrs": attrs}, notes + notes_cred, sorted({sls.name, dls.name}))


_DELETE_STORE_OK = {"type", "recursive", "wildcardFileName", "modifiedDatetimeStart", "modifiedDatetimeEnd", "maxConcurrentConnections", "disableMetricsCollection"}


_S3_OPTION = {"s3_access_key_id_env_var": "key", "s3_secret_access_key_env_var": "secret", "s3_session_token_env_var": "token"}


def _storage_env(cred: dict) -> dict:
    """Credential fields as object_store_copy_asset takes them: {fsspec storage option: env var name}."""
    return {{**_ADLFS_OPTION, **_S3_OPTION}[k]: v for k, v in cred.items()}


_ADLFS_OPTION = {"azure_account_name_env_var": "account_name", "azure_account_key_env_var": "account_key", "azure_sas_token_env_var": "sas_token",
                 "azure_connection_string_env_var": "connection_string", "azure_tenant_id_env_var": "tenant_id", "azure_client_id_env_var": "client_id",
                 "azure_client_secret_env_var": "client_secret"}


def _http_download(f: Factory, a: Activity) -> Comp:
    """Copy, a file an HTTP server serves (HttpServerLocation) -> the same format in blob or ADLS Gen2, byte for byte, as HttpFileDownloadAssetComponent (registry
    0.10.232, templates #210). Covered: a literal url (the linked service's url joined with the dataset's relativeUrl), anonymous authentication, the source's
    request method, headers, body and timeout, the server certificate check, and a literal sink folder and file name (the url's last path segment when the sink
    names no file, as the inline copy does). Both datasets must have the same format settings, so ADF copies the bytes unchanged. Parameterized urls,
    authentication, authHeaders, compression changes and reformats stay inline (`adf_http_source`)."""
    import posixpath
    import urllib.parse
    tp = a.props if isinstance(a.props, dict) else {}
    src, snk = tp.get("source") or {}, tp.get("sink") or {}
    if not a.inputs or not a.outputs:
        raise NotEligible("no input or output dataset")
    dsi, dso = f.datasets.get(_ref_name(a.inputs[0])), f.datasets.get(_ref_name(a.outputs[0]))
    if dsi is None or dso is None:
        raise NotEligible("an input or output dataset is not in the export")
    if is_dynamic(a.inputs[0].get("parameters")) or is_dynamic(a.outputs[0].get("parameters")) or is_dynamic(dsi.props) or is_dynamic(dso.props) or is_dynamic(src) or is_dynamic(snk):
        raise NotEligible("the url, path or settings come from expressions, which a component's configuration cannot take")
    fam = str(src.get("type"))[:-6]
    if dsi.type != fam or dso.type != fam or str(snk.get("type"))[:-4] != fam:
        raise NotEligible("an HTTP download that changes format stays inline")
    if _fmt_sig(dsi) != _fmt_sig(dso):
        raise NotEligible("the two datasets' format settings differ, so ADF rewrites the file instead of copying its bytes")
    if src.get("additionalColumns") or (src.get("formatSettings") or {}).get("skipLineCount"):
        raise NotEligible("additional columns and skipLineCount rewrite the file")
    ls = f.linked_services.get(dsi.linked_service)
    if ls is None or ls.type != "HttpServer":
        raise NotEligible(f"linked service {dsi.linked_service!r} is not an HttpServer linked service in the export")
    lp = ls.props
    if str(lp.get("authenticationType", "Anonymous")) != "Anonymous" or lp.get("authHeaders"):
        raise NotEligible("HTTP authentication and authHeaders stay inline")
    base, rel = lp.get("url"), (dsi.props.get("location") or {}).get("relativeUrl") or ""
    if not isinstance(base, str) or not base.startswith(("http://", "https://")) or not isinstance(rel, str) or is_dynamic(lp):
        raise NotEligible("the HTTP linked service's url is not a literal http(s) url")
    url = base + rel
    st = src.get("storeSettings") if isinstance(src.get("storeSettings"), dict) else {}
    extra = sorted(k for k in st if k not in ("type", "requestMethod", "additionalHeaders", "requestBody", "httpRequestTimeout", "requestTimeout", "maxConcurrentConnections"))
    if st.get("type") not in (None, "HttpReadSettings") or extra:
        raise NotEligible(f"HTTP read settings {extra or [st.get('type')]} are not covered")
    ks = snk.get("storeSettings") if isinstance(snk.get("storeSettings"), dict) else {}
    if sorted(k for k in ks if k not in _COPY_SNK_STORE_OK) or str(ks.get("copyBehavior", "PreserveHierarchy")) == "MergeFiles":
        raise NotEligible("sink store settings beyond the copy behavior are not covered")
    dls, container, folder, fname, _ = _blob_location(f, dso, "sink")
    cred, cred_note = _blob_credentials(dls)
    opts = {_ADLFS_OPTION[k]: v for k, v in cred.items()}
    fname = fname or posixpath.basename(urllib.parse.urlsplit(url).path) or "data"
    attrs: dict = {"url": url, "dest_url": "abfs://" + "/".join(x for x in (container, folder, fname) if x), "dest_storage_options_env_vars": opts}
    method = str(st.get("requestMethod") or "GET").upper()
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
        raise NotEligible(f"request method {method!r}")
    if method != "GET":
        attrs["method"] = method
    hdrs = st.get("additionalHeaders")
    if hdrs:
        if isinstance(hdrs, dict):
            pairs = list(hdrs.items())
        elif isinstance(hdrs, str):
            pairs = [ln.split(":", 1) for ln in hdrs.replace("\r", "").split("\n") if ln.strip()]
            if any(len(p) != 2 for p in pairs):
                raise NotEligible("additionalHeaders is not 'Name: value' lines")
        else:
            raise NotEligible("additionalHeaders is not text or a mapping")
        attrs["headers"] = {str(k).strip(): str(v).strip() for k, v in pairs}
    if st.get("requestBody") is not None:
        if not isinstance(st["requestBody"], str):
            raise NotEligible("the request body is not text")
        attrs["body"] = st["requestBody"]
    tmo = st.get("httpRequestTimeout") or st.get("requestTimeout")
    from .convert import _dur_seconds
    attrs["timeout_seconds"] = _dur_seconds(tmo, 100) if isinstance(tmo, str) else 100            # ADF's default HTTP timeout is 100 seconds
    if lp.get("enableServerCertificateValidation", True) in (False, "false", "False"):
        attrs["verify_ssl"] = False
    notes = [f"runs as http_file_download_asset: {method} {url}, the response written byte for byte to {attrs['dest_url']} (both datasets have the same format settings, so ADF copies the bytes); "
             "any 2xx status succeeds and anything else fails the run with nothing written",
             f"credentials: set {cred_note}; an ADLS Gen2 account is reached through its blob endpoint",
             "with ADF_DRY_RUN=1 nothing is requested and nothing is written"]
    if attrs.get("verify_ssl") is False:
        notes.append("the HTTP linked service disables server certificate validation, so the download does too")
    return Comp("http_download", a.name, [], {"attrs": attrs}, notes, [dsi.linked_service, dso.linked_service])


def _storage_dataset(f: Factory, a: Activity):
    tp = a.props if isinstance(a.props, dict) else {}
    ref = tp.get("dataset")
    ds = f.datasets.get(_ref_name(ref))
    if ds is None:
        raise NotEligible("the dataset is not in the export")
    if is_dynamic(ref.get("parameters") if isinstance(ref, dict) else None) or is_dynamic(ds.props) or is_dynamic(tp):
        raise NotEligible("the path or settings come from expressions, which a component's configuration cannot take")
    return tp, ds


def _delete(f: Factory, a: Activity) -> Comp:
    """Delete over a blob, ADLS Gen2 or S3 dataset -> FsspecDeleteAssetComponent (registry 0.10.227; S3 credentials and folder removal 0.10.228). One literal
    file, or the files of a literal folder matching a `*` wildcard, with or without recursion and a modified-time window. A recursive delete of a whole folder
    also removes the folders it emptied and the folder itself (`remove_empty_folders`, `remove_root_folder_if_empty`), as ADF does."""
    tp, ds = _storage_dataset(f, a)
    st = tp.get("storeSettings") if isinstance(tp.get("storeSettings"), dict) else {}
    extra = sorted(k for k in st if k not in _DELETE_STORE_OK)
    if extra:
        raise NotEligible(f"store settings {', '.join(extra)} (prefixes, file lists, folder wildcards) are not covered by fsspec_delete_asset")
    ls, cont, fold, fname, scheme = _blob_location(f, ds, "dataset", s3_ok=True)
    cred, cred_note = _store_credentials(ls, scheme)
    wild = st.get("wildcardFileName")
    if wild is None and fname and ("*" in fname or "?" in fname):
        wild, fname = fname, ""
    if wild is not None and (not isinstance(wild, str) or not wild or _GLOB_UNSAFE.search(wild)):
        raise NotEligible("the file-name wildcard uses ? or ^ (ADF's ? matches zero or one character, glob's exactly one) or brackets")
    recursive = st.get("recursive", False)
    if not isinstance(recursive, bool):
        raise NotEligible("recursive is an expression")
    attrs: dict = {**cred}
    if fname and not wild:
        attrs.update({"path": f"{scheme}://" + "/".join(x for x in (cont, fold, fname) if x), "fail_if_missing": True})
        what = "the one file the dataset names (a missing file fails the run, as on the inline copy)"
    else:
        attrs.update({"path": f"{scheme}://" + "/".join(x for x in (cont, fold) if x), "recursive": recursive})
        if recursive and not wild:
            if not fold:
                raise NotEligible("a recursive delete of a whole container or bucket stays inline")
            attrs.update({"remove_empty_folders": True, "remove_root_folder_if_empty": True})
        if wild:
            attrs["wildcard"] = wild
        what = (f"the files matching {wild or '*'} in the folder" + (" and its subfolders" if recursive else "")
                + ("; the folders it empties and the folder itself are removed too (an empty subfolder that held no file is left)" if attrs.get("remove_empty_folders") else "")
                + "; a folder that does not exist deletes nothing and succeeds (the inline copy fails; check ADF's behaviour for a missing path)")
    for k, fld in (("modifiedDatetimeStart", "modified_after"), ("modifiedDatetimeEnd", "modified_before")):
        if st.get(k):
            attrs[fld] = _iso_literal(st[k], k)
    notes = [f"runs as fsspec_delete_asset: deletes {what}", f"credentials: set {cred_note}"]
    if tp.get("enableLogging"):
        notes.append("Delete logging (enableLogging) is not reproduced; the asset's metadata lists the deleted files")
    return Comp("delete", a.name, [], {"attrs": attrs}, notes, [ls.name])


def _account_name(ls) -> str | None:
    """The storage account name, when the linked service's export names its endpoint."""
    for k in ("url", "serviceEndpoint", "accountName"):
        v = ls.props.get(k)
        if isinstance(v, str) and _literal(v) and v:
            m = re.match(r"https?://([a-z0-9]+)\.(?:blob|dfs)\.", v)
            if m:
                return m.group(1)
            if k == "accountName" and re.fullmatch(r"[a-z0-9]{3,24}", v):
                return v
    return None


def _validation(f: Factory, a: Activity) -> Comp:
    """Validation over a blob or ADLS Gen2 dataset -> WaitUntilAssetComponent condition adls_path_exists (registry 0.10.227): `minimum_size` (minimumSize),
    `child_items` (childItems), `timeout_seconds` (timeout, ADF's default 12 hours) and `poll_seconds` (sleep, default 10). A wildcard dataset stays inline."""
    from .convert import _dur_seconds
    tp, ds = _storage_dataset(f, a)
    ls, cont, fold, fname, _ = _blob_location(f, ds, "dataset")
    if "*" in fname or "?" in fname:
        raise NotEligible("the dataset's file name is a wildcard")
    cred, cred_note = _blob_credentials(ls)
    attrs: dict = {"condition": "adls_path_exists", "azure_container": cont, "azure_path": "/".join(x for x in (fold, fname) if x) or "", "azure_match_mode": "exact"}
    acct_env = cred.pop("azure_account_name_env_var", None)
    attrs.update(cred)
    if "azure_connection_string_env_var" not in cred:
        name = _account_name(ls)
        attrs["azure_account_name"] = name or ("{{ env." + acct_env + " or 'SET_" + acct_env + "' }}")
        if not name:
            cred_note += f" and {acct_env} (the storage account name; the export does not name the endpoint)"
    for k, fld, typ in (("minimumSize", "minimum_size", int), ("childItems", "child_items", bool)):
        v = tp.get(k)
        if v is None:
            continue
        if not isinstance(v, typ) or (typ is int and isinstance(v, bool)):
            raise NotEligible(f"{k} is not a literal {typ.__name__}")
        attrs[fld] = v
    timeout = tp.get("timeout")
    if timeout is not None and (not isinstance(timeout, str) or _dur_seconds(timeout, -1) < 0):
        raise NotEligible("timeout is not a plain timespan")
    sleep = tp.get("sleep", 10)
    if not isinstance(sleep, int) or isinstance(sleep, bool):
        raise NotEligible("sleep is not a literal number of seconds")
    attrs.update({"timeout_seconds": _dur_seconds(timeout, 12 * 3600), "poll_seconds": sleep, "on_timeout": "fail"})
    what = "the file" if fname else "the folder" + ({True: " to have at least one item", False: " to be empty"}.get(attrs.get("child_items"), " to exist"))
    notes = [f"runs as wait_until_asset (adls_path_exists): waits for {what} through the Azure Blob client, polling every {sleep}s for up to {attrs['timeout_seconds']}s, then fails",
             f"credentials: set {cred_note}"]
    return Comp("validate", a.name, [], {"attrs": attrs}, notes, [ls.name])


_SCRIPT_KEYS_OK = {"scripts", "scriptBlockExecutionTimeout", "logSettings"}


def _script(f: Factory, a: Activity) -> Comp:
    """A top-level Script activity whose output nothing reads -> SqlAssetComponent (registry 0.10.227): one statement per script block (`sql_statements`), run in
    one transaction committed at the end like the inline script, with the blocks' input parameters bound as `:name` (`named_parameters`; ADF writes @name).
    Expressions, output parameters and a parameter name bound to two different values stay inline."""
    tp = a.props if isinstance(a.props, dict) else {}
    if is_dynamic(tp):
        raise NotEligible("the script text or a parameter is an expression, which a component's configuration cannot take")
    ls = f.linked_services.get(a.linked_service)
    if ls is None or ls.type not in SQL_LS:
        raise NotEligible(f"linked service {a.linked_service!r} is not a SQL linked service in the export")
    extra = sorted(k for k in tp if k not in _SCRIPT_KEYS_OK)
    if extra:
        raise NotEligible(f"settings {', '.join(extra)} are not covered by sql_asset")
    stmts, params = [], {}
    for sc in tp.get("scripts") or []:
        text = sc.get("text") if isinstance(sc, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise NotEligible("a script block has no literal text")
        for prm in sc.get("parameters") or []:
            if str(prm.get("direction", "Input")).lower() != "input":
                raise NotEligible(f"script parameter {prm.get('name')!r} is an output parameter")
            nm = str(prm.get("name", "")).lstrip("@")
            if not re.fullmatch(r"[A-Za-z_]\w*", nm):
                raise NotEligible(f"script parameter name {prm.get('name')!r} is not a plain identifier")
            v = prm.get("value")
            if isinstance(v, (dict, list)):
                raise NotEligible(f"script parameter {nm!r} has no literal value")
            if nm in params and params[nm] != v:
                raise NotEligible(f"script parameter {nm!r} has two values in different blocks, and sql_asset binds one set of parameters for every statement")
            params[nm] = v
            text = re.sub(r"(?<![@\w])@" + re.escape(nm) + r"\b", ":" + nm, text)
        stmts.append(text)
    if not stmts:
        raise NotEligible("the Script has no blocks")
    attrs: dict = {"connection_string_env_var": "ADF_CONN_" + re.sub(r"\W", "_", ls.name).upper(), "sql_statements": stmts}
    if params:
        attrs.update({"named_parameters": True, "parameters": params})
    notes = ["runs as sql_asset: each script block is one statement, run in order in one transaction committed at the end"
             + (", with the parameters bound as :name (named_parameters; ADF's @name)" if params else ""),
             "nothing reads the activity's output (result sets, recordsAffected), which the asset does not return"]
    if tp.get("scriptBlockExecutionTimeout"):
        notes.append("scriptBlockExecutionTimeout is not enforced")
    if tp.get("logSettings"):
        notes.append("script logging (logSettings) is not reproduced")
    return Comp("script", a.name, [], {"attrs": attrs}, notes, [ls.name])


_HDI_KEYS_OK = {"rootPath", "entryFilePath", "arguments", "sparkJobLinkedService", "className", "sparkConfig", "getDebugInfo", "proxyUser"}


def _hdi_spark(f: Factory, a: Activity) -> Comp:
    """HDInsightSpark on an existing HDInsight cluster -> SparkLivyBatchAssetComponent (registry 0.10.227; `proxy_user` and `dry_run` 0.10.228): the batch goes to the cluster's Livy endpoint
    (clusterUri + /livy) with HTTP basic auth (`auth_username_env_var` / `auth_password_env_var`, the cluster login) and the `X-Requested-By` header HDInsight's
    Livy asks for. The entry file is rootPath/entryFilePath in the Spark job's storage account (wasbs:// for blob, abfss:// for ADLS Gen2); proxyUser is
    `proxy_user`. An on-demand cluster and expressions stay a stub."""
    tp = a.props if isinstance(a.props, dict) else {}
    if is_dynamic(tp):
        raise NotEligible("a Spark setting is an expression, which the component's configuration cannot take")
    ls = f.linked_services.get(a.linked_service)
    if ls is None or ls.type != "HDInsight":
        raise NotEligible(f"linked service {a.linked_service!r} is not an existing HDInsight cluster in the export (an on-demand cluster has no Livy endpoint to call)")
    uri = ls.props.get("clusterUri")
    if not isinstance(uri, str) or not re.match(r"https://[^/]+", uri):
        raise NotEligible("the HDInsight linked service has no literal clusterUri")
    extra = sorted(k for k in tp if k not in _HDI_KEYS_OK)
    if extra:
        raise NotEligible(f"settings {', '.join(extra)} are not covered by spark_livy_batch_asset")
    root, entry = tp.get("rootPath"), tp.get("entryFilePath")
    if not isinstance(root, str) or not isinstance(entry, str) or not root.strip("/") or not entry.strip("/"):
        raise NotEligible("rootPath or entryFilePath is missing")
    sref = _ref_name(tp.get("sparkJobLinkedService")) or _ref_name(ls.props.get("linkedServiceName"))
    sls = f.linked_services.get(sref) if sref else None
    if sls is None or sls.type not in ("AzureBlobStorage", "AzureStorage", "AzureBlobFS"):
        raise NotEligible("the Spark job's storage linked service is not a blob or ADLS Gen2 linked service in the export")
    acct = _account_name(sls)
    if not acct:
        raise NotEligible(f"storage linked service {sls.name!r} does not name its account in the export, so the entry file's URL is not known")
    cont, _, folder = root.strip("/").partition("/")
    path = "/".join(x.strip("/") for x in (folder, entry) if x.strip("/"))
    file = (f"abfss://{cont}@{acct}.dfs.core.windows.net/{path}" if sls.type == "AzureBlobFS" else f"wasbs://{cont}@{acct}.blob.core.windows.net/{path}")
    base = "ADF_HDI_" + re.sub(r"\W", "_", ls.name).upper()
    attrs: dict = {"livy_url": uri.rstrip("/") + "/livy", "file": file, "request_headers": {"X-Requested-By": "admin"},
                   "auth_username_env_var": base + "_USERNAME", "auth_password_env_var": base + "_PASSWORD", "kinds": ["spark", "hdinsight"]}
    args = tp.get("arguments")
    if args:
        if not isinstance(args, list) or not all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in args):
            raise NotEligible("an argument is not a literal")
        attrs["args"] = [str(x) for x in args]
    if tp.get("className"):
        attrs["class_name"] = str(tp["className"])
    if tp.get("proxyUser"):
        attrs["proxy_user"] = str(tp["proxyUser"])
    conf = tp.get("sparkConfig")
    if conf:
        if not isinstance(conf, dict):
            raise NotEligible("sparkConfig is not a map")
        attrs["spark_conf"] = {str(k): str(v) for k, v in conf.items()}
    user = ls.props.get("userName")
    notes = [f"runs as spark_livy_batch_asset: submits {file} to {attrs['livy_url']} and polls the batch until it ends; a dead or killed batch fails the asset",
             f"credentials: set {base}_USERNAME" + (f" (the export names {user!r})" if isinstance(user, str) and user else "") + f" and {base}_PASSWORD to the cluster login",
             f"files in rootPath's jars/, pyFiles/, files/ and archives/ folders, which ADF passes along, are not listed: add them to jars / py_files / files / archives"]
    if tp.get("getDebugInfo") and str(tp["getDebugInfo"]) != "None":
        notes.append("getDebugInfo is not reproduced; the asset's metadata carries the end of the Livy log")
    return Comp("livy", a.name, [], {"attrs": attrs}, notes, [ls.name, sls.name])


_CONVERT_SRC_STORE_OK = {"type", "recursive", "maxConcurrentConnections", "disableMetricsCollection"}


_CONVERT_SINKS = {"Parquet": "parquet", "DelimitedText": "csv", "Json": None}
_ROW_DELIMS = {"\n": "lf", "\r\n": "crlf", "\r": "cr"}


def _csv_to_parquet(f: Factory, a: Activity) -> Comp:
    """Copy, a format conversion between blob, ADLS Gen2 and S3 -> ObjectStoreCopyAssetComponent with dest_format. Sources: delimited text (read as text,
    the dataset's null value as NULL: `read_as_text`, `null_value`; a file without a header row gets ADF's Prop_0, Prop_1, ... names through
    `headerless_column_prefix`) and Parquet. Sinks: Parquet, delimited text (the dataset's delimiter, quote, header, row delimiter, null value and encoding
    through the 0.10.228 `sink_csv_*` options) and JSON (one object per line or an array, written as `adf_copy_convert` writes it). One named file, or every
    file of a folder or `*` wildcard, one output per input named like it with the new extension (0.10.228 dataframe wildcards), as `adf_copy_convert` does.
    JSON and Excel sources, compressed files, mappings, merges and flattening stay inline. Several inputs to JSON Lines are named <stem>.json through
    `sink_file_naming: '.json'` (0.10.229)."""
    import codecs
    tp = a.props if isinstance(a.props, dict) else {}
    src, snk = tp.get("source") or {}, tp.get("sink") or {}
    if not a.inputs or not a.outputs:
        raise NotEligible("no input or output dataset")
    dsi, dso = f.datasets.get(_ref_name(a.inputs[0])), f.datasets.get(_ref_name(a.outputs[0]))
    if dsi is None or dso is None:
        raise NotEligible("an input or output dataset is not in the export")
    if is_dynamic(a.inputs[0].get("parameters")) or is_dynamic(a.outputs[0].get("parameters")) or is_dynamic(dsi.props) or is_dynamic(dso.props) or is_dynamic(src) or is_dynamic(snk):
        raise NotEligible("paths or settings come from expressions, which a component's configuration cannot take")
    if dsi.type not in ("DelimitedText", "Parquet") or dso.type not in _CONVERT_SINKS or (dsi.type == dso.type and (dsi.type != "DelimitedText" or _fmt_sig(dsi) == _fmt_sig(dso))):
        raise NotEligible("only delimited text or Parquet to another of delimited text (or delimited text with other settings), JSON and Parquet is covered")
    if tp.get("translator") or (src.get("formatSettings") or {}).get("skipLineCount") or src.get("additionalColumns"):
        raise NotEligible("a column mapping, skipLineCount or additional columns change the data")
    ss, ks = src.get("storeSettings") or {}, snk.get("storeSettings") or {}
    extra = sorted(k for k in ss if k not in _CONVERT_SRC_STORE_OK | {"wildcardFileName"}) + sorted(k for k in ks if k not in _COPY_SNK_STORE_OK)
    if extra:
        raise NotEligible(f"store settings {', '.join(extra)} (folder wildcards, filters, file lists) are not covered")
    if str(ks.get("copyBehavior", "PreserveHierarchy")) != "PreserveHierarchy":
        raise NotEligible("a conversion that flattens or merges stays inline")
    if any(k not in ("type", "filePattern") for k in (snk.get("formatSettings") or {})):
        raise NotEligible("sink format settings (file name prefix, rows per file) change the output files")
    if tp.get("deleteFilesAfterCompletion") or ss.get("deleteFilesAfterCompletion"):
        raise NotEligible("deleteFilesAfterCompletion on a conversion is not covered")
    sls, scont, sfold, sfile, sscheme = _blob_location(f, dsi, "source", s3_ok=True)
    dls, dcont, dfold, dfile, dscheme = _blob_location(f, dso, "sink", s3_ok=True)
    wild = ss.get("wildcardFileName")
    if wild is None and sfile and ("*" in sfile or "?" in sfile):
        wild, sfile = sfile, ""
    if wild is not None and (not isinstance(wild, str) or not wild or _GLOB_UNSAFE.search(wild)):
        raise NotEligible("the file-name wildcard uses ?, ^ or brackets")
    recursive = ss.get("recursive", True)
    if not isinstance(recursive, bool):
        raise NotEligible("recursive is an expression")
    many = not sfile or wild is not None
    if many and dfile:
        raise NotEligible("several files converted into one named sink file are merged, which stays inline")

    def enc_of(ds):
        try:
            return codecs.lookup(str(ds.props.get("encodingName") or "UTF-8").strip().lower().replace(" without bom", "")).name
        except LookupError:
            raise NotEligible(f"encoding {ds.props.get('encodingName')!r} is not known to Python")

    creds, notes = _copy_credentials(sls, sscheme, dls, dscheme)
    attrs: dict = {}
    pr = dsi.props
    if dsi.type == "DelimitedText":
        if str(pr.get("compressionCodec") or "none").lower() != "none":
            raise NotEligible("a compressed source is not covered")
        delim, quote, esc = pr.get("columnDelimiter", ","), pr.get("quoteChar", '"'), pr.get("escapeChar", "\\")
        if not isinstance(delim, str) or len(delim) != 1:
            raise NotEligible("the column delimiter is not one character")
        if not isinstance(quote, str) or len(quote) != 1:
            raise NotEligible("a dataset without a quote character is not covered")
        if esc not in ("\\", "", quote):
            raise NotEligible("an escape character other than the default is not covered")
        if pr.get("rowDelimiter") not in (None, "", "\n", "\r\n"):
            raise NotEligible(f"row delimiter {pr.get('rowDelimiter')!r} is not covered")
        attrs.update({"source_format": "csv", "read_as_text": True, "null_value": pr.get("nullValue", "")})
        if pr.get("firstRowAsHeader") is not True:
            attrs.update({"header_row": None, "headerless_column_prefix": "Prop_"})
        if delim != ",":
            attrs["csv_delimiter"] = delim
        if quote != '"':
            attrs["csv_quotechar"] = quote
        if enc_of(dsi) != "utf-8":
            attrs["encoding"] = enc_of(dsi)
    else:
        attrs["source_format"] = "parquet"
    po = dso.props
    if dso.type == "Parquet":
        pcodec = str(po.get("compressionCodec") or "snappy").lower()
        if pcodec not in ("snappy", "gzip"):
            raise NotEligible(f"Parquet compression {po.get('compressionCodec')!r} is not covered (snappy and gzip are)")
        attrs.update({"dest_format": "parquet", "compression": pcodec})
    else:
        if str(po.get("compressionCodec") or "none").lower() != "none":
            raise NotEligible("a compressed sink is not covered")
        if dso.type == "Json":
            if enc_of(dso) != "utf-8":
                raise NotEligible("a JSON sink in an encoding other than UTF-8 is not covered (dest_encoding is for CSV)")
            arr = str((snk.get("formatSettings") or {}).get("filePattern", "setOfObjects")).lower() == "arrayofobjects"
            attrs["dest_format"] = "json" if arr else "jsonl"
        else:
            delim, quote = po.get("columnDelimiter", ","), po.get("quoteChar", '"')
            rd = po.get("rowDelimiter") or "\r\n"
            if not isinstance(delim, str) or len(delim) != 1 or not isinstance(quote, str) or len(quote) != 1 or rd not in _ROW_DELIMS:
                raise NotEligible("the sink's delimiter, quote or row delimiter is not one the component's writer takes")
            attrs.update({"dest_format": "csv", "dest_csv_line_terminator": _ROW_DELIMS[rd], "dest_null_value": po.get("nullValue", "")})
            if po.get("firstRowAsHeader") is not True:
                attrs["dest_csv_header"] = False
            if delim != ",":
                attrs["dest_csv_delimiter"] = delim
            if quote != '"':
                attrs["dest_csv_quotechar"] = quote
            if enc_of(dso) != "utf-8":
                attrs["dest_encoding"] = enc_of(dso)
    ext = {"Parquet": ".parquet", "DelimitedText": ".csv", "Json": ".json"}[dso.type]          # runtime._EXT, the inline names
    if many:
        attrs.update({"source_url": f"{sscheme}://" + "/".join(x for x in (scont, sfold) if x), "wildcard": wild or "*", "recursive": recursive,
                      "dest_url": f"{dscheme}://" + "/".join(x for x in (dcont, dfold) if x)})
        if ext != {"parquet": ".parquet", "csv": ".csv", "json": ".json", "jsonl": ".jsonl"}[attrs["dest_format"]]:
            attrs["dest_file_naming"] = ext                                    # 0.10.229: the extension the inline conversion (and the dataset's format) uses
        what = f"every file matching {wild or '*'}" + (" (and in subfolders)" if recursive else "") + f", each written as <stem>{ext} at the same relative path"
    else:
        out = dfile or (sfile.rsplit(".", 1)[0] + ext)
        attrs.update({"source_url": f"{sscheme}://" + "/".join(x for x in (scont, sfold, sfile) if x),
                      "dest_url": f"{dscheme}://" + "/".join(x for x in (dcont, dfold, out) if x)})
        what = f"{sfile}, written as {out}"
    notes.insert(0, f"runs as object_store_copy_asset (dest_format): {what}; delimited text is read as text (the null value as NULL), as the inline conversion reads it")
    if dsi.type == "DelimitedText":
        notes.append(_ESCAPE_NOTE)
    attrs.update(creds)
    return Comp("file_copy", a.name, [], {"attrs": attrs}, notes, sorted({sls.name, dls.name}))


_PARQUET_CODEC = {None: "snappy", "": "snappy", "snappy": "snappy", "gzip": "gzip", "none": None}
_SQLFILE_SRC_OK = {"type", "sqlReaderQuery", "query", "queryTimeout", "partitionOption"}


def _sql_file(f: Factory, a: Activity) -> Comp:
    """Copy, SQL table or query -> one Parquet or delimited text file in blob or ADLS Gen2 -> SqlToFileAssetComponent. CSV since 0.10.230:
    `csv_datetime_format: str` writes each datetime as its str() (pandas would pad a column to its finest precision), and with `nullable_integers`,
    `preserve_decimals`, the dataset's delimiter, quote, header, encoding, row delimiter and null value the bytes are the inline copy's (csv.writer).
    JSON stays inline: the records differ (the inline copy writes decimals as text and datetimes with str()). Query parameters, stored procedures,
    isolation levels, mappings, SAS and service principals stay inline."""
    tp = a.props if isinstance(a.props, dict) else {}
    src, snk = tp.get("source") or {}, tp.get("sink") or {}
    if not a.inputs or not a.outputs:
        raise NotEligible("no input or output dataset")
    dsi, dso = f.datasets.get(_ref_name(a.inputs[0])), f.datasets.get(_ref_name(a.outputs[0]))
    if dsi is None or dso is None:
        raise NotEligible("an input or output dataset is not in the export")
    if is_dynamic(a.inputs[0].get("parameters")) or is_dynamic(a.outputs[0].get("parameters")) or is_dynamic(dsi.props) or is_dynamic(dso.props) or is_dynamic(src) or is_dynamic(snk):
        raise NotEligible("query, table or file come from expressions, which a component's configuration cannot take")
    if dso.type not in ("Parquet", "DelimitedText"):
        raise NotEligible(f"sink dataset type {dso.type} is not Parquet or delimited text")
    extra = sorted(k for k in src if k not in _SQLFILE_SRC_OK)
    if extra or str(src.get("partitionOption", "None")) != "None":
        raise NotEligible(f"source settings {', '.join(extra or ['partitionOption'])} (stored procedure, isolation level, parameters, partitions) are not covered by sql_to_file_asset")
    if tp.get("translator"):
        raise NotEligible("a column mapping is not covered by sql_to_file_asset")
    if any(k not in ("type",) for k in (snk.get("formatSettings") or {})) or any(k not in _COPY_SNK_STORE_OK for k in (snk.get("storeSettings") or {})):
        raise NotEligible("sink settings (rows per file, file name prefix, metadata) are not covered by sql_to_file_asset")
    codec = dso.props.get("compressionCodec")
    codec = str(codec).lower() if codec is not None else None
    csv_attrs: dict = {}
    if dso.type == "DelimitedText":
        po = dso.props
        if codec not in (None, "", "none"):
            raise NotEligible("a compressed delimited text sink is not covered (the inline copy writes it uncompressed too)")
        delim, quote, rd = po.get("columnDelimiter", ","), po.get("quoteChar", '"'), po.get("rowDelimiter") or "\r\n"
        if not isinstance(delim, str) or len(delim) != 1 or not isinstance(quote, str) or len(quote) != 1 or rd not in _ROW_DELIMS:
            raise NotEligible("the sink's delimiter, quote or row delimiter is not one the component's writer takes")
        try:
            enc = codecs.lookup(str(po.get("encodingName") or "UTF-8").strip().lower().replace(" without bom", "")).name
        except LookupError:
            raise NotEligible(f"encoding {po.get('encodingName')!r} is not known to Python")
        csv_attrs = {"sink_format": "csv", "csv_line_terminator": _ROW_DELIMS[rd], "csv_null_value": po.get("nullValue", ""), "csv_datetime_format": "str",
                     "nullable_integers": True, "preserve_decimals": True}
        if po.get("firstRowAsHeader") is not True:
            csv_attrs["csv_header"] = False
        if delim != ",":
            csv_attrs["csv_delimiter"] = delim
        if quote != '"':
            csv_attrs["csv_quotechar"] = quote
        if enc != "utf-8":
            csv_attrs["csv_encoding"] = enc
    elif codec not in _PARQUET_CODEC:
        raise NotEligible(f"Parquet compression {dso.props.get('compressionCodec')!r} is not covered (snappy, gzip and none are)")
    ls = f.linked_services.get(dsi.linked_service)
    if ls is None or ls.type not in SQL_LS:
        raise NotEligible(f"linked service {dsi.linked_service!r} is not a SQL linked service in the export")
    q = source_query(src)
    if not q:
        sch, tab = _ds_table(dsi)
        if not tab:
            raise NotEligible("the source dataset names no table and the Copy has no query")
        q = f"SELECT * FROM {sch + '.' if sch else ''}{tab}"
    if not isinstance(q, str):
        raise NotEligible("the query is not literal text")
    dls, cont, fold, fname, _ = _blob_location(f, dso, "sink")
    if not fname:
        raise NotEligible("the sink names no file (ADF generates a name)")
    cred, cred_note = _blob_credentials(dls)
    attrs: dict = {"database_url_env_var": "ADF_CONN_" + re.sub(r"\W", "_", ls.name).upper(), "query": q,
                   "sink_path": "abfs://" + "/".join(x for x in (cont, fold, fname) if x), "sink_format": "parquet", **cred, **csv_attrs}
    if not csv_attrs and _PARQUET_CODEC[codec]:
        attrs["sink_compression"] = _PARQUET_CODEC[codec]
    notes = ["runs as sql_to_file_asset: the query is read with pandas and written as one Parquet file; column types follow pandas and pyarrow, as on the inline copy" if not csv_attrs else
             "runs as sql_to_file_asset: the query is read with pandas and written as one delimited text file; integers, decimals, NULLs and each datetime's str() are written as the inline copy writes them",
             f"credentials: set {cred_note} and the source's ADF_CONN_* URL"]
    if src.get("queryTimeout"):
        notes.append("queryTimeout is not enforced")
    return Comp("sql_file", a.name, [], {"attrs": attrs}, notes, [dsi.linked_service, dls.name])


_DYNAMICS_SINKS = {"DynamicsSink", "DynamicsCrmSink", "CommonDataServiceForAppsSink"}
_BYPASS_VALUES = {"CustomSync", "CustomAsync", "CustomSync,CustomAsync", "CustomAsync,CustomSync"}


def dynamics_resource_kw(lp: dict, snk: dict, base: str) -> tuple[dict, bool, list[str]]:
    """The registry dynamics_crm_resource's settings for a Dynamics linked service (its typeProperties `lp`) and a Copy's Dynamics sink `snk`: (fields,
    whether a tenant id is needed, notes). Online only. Authentication: a service principal with a client secret (client_secret: <base>_CLIENT_ID,
    <base>_CLIENT_SECRET) or a certificate (certificate: the .pfx or PEM file's path from <base>_CERT_PATH, its password from <base>_CERT_PASSWORD), or a
    managed identity (managed_identity; a user-assigned one, which ADF names by a credential, takes its client id from <base>_MI_CLIENT_ID). The sink's
    bypassBusinessLogicExecution and bypassPowerAutomateFlows become the resource's bypass_business_logic and bypass_power_automate_flows (the
    MSCRM.BypassBusinessLogicExecution and MSCRM.SuppressCallbackRegistrationExpanderJob headers). Raises ValueError naming what is not covered."""
    if str(lp.get("deploymentType", "Online")).lower() != "online":
        raise ValueError(f"deployment type {lp.get('deploymentType')!r}: only Dynamics online is reached by the registry resource")
    at, ct = str(lp.get("authenticationType", "")), str(lp.get("servicePrincipalCredentialType", "ServicePrincipalKey"))
    notes: list[str] = []
    if at == "AADServicePrincipal" and ct == "ServicePrincipalKey":
        kw, tenant = {"client_id_env_var": base + "_CLIENT_ID", "client_secret_env_var": base + "_CLIENT_SECRET"}, True
        notes.append(f"service principal with a secret: set {base}_TENANT_ID, {base}_CLIENT_ID, {base}_CLIENT_SECRET")
    elif at == "AADServicePrincipal" and ct == "ServicePrincipalCert":
        kw = {"auth_type": "certificate", "client_id_env_var": base + "_CLIENT_ID", "certificate_path_env_var": base + "_CERT_PATH",
              "certificate_password_env_var": base + "_CERT_PASSWORD"}
        tenant = True
        notes.append(f"service principal with a certificate (azure-identity CertificateCredential): set {base}_TENANT_ID, {base}_CLIENT_ID, {base}_CERT_PATH "
                     f"(the path of the .pfx or PEM file ADF embeds) and {base}_CERT_PASSWORD")
    elif at == "ManagedIdentity":
        kw, tenant = {"auth_type": "managed_identity"}, False
        if lp.get("credential"):
            kw["client_id_env_var"] = base + "_MI_CLIENT_ID"
            notes.append(f"user-assigned managed identity: set {base}_MI_CLIENT_ID to its client id (the export names the identity's credential, not its client id)")
        else:
            notes.append("system-assigned managed identity (azure-identity ManagedIdentityCredential)")
    else:
        raise ValueError(f"authentication {at!r} ({ct}): Office 365 user authentication is not carried over (a service principal with a secret or certificate, "
                         "and a managed identity, are)")
    bl = snk.get("bypassBusinessLogicExecution")
    if bl:
        v = str(bl).replace(" ", "")
        if is_dynamic(bl) or v not in _BYPASS_VALUES:
            raise ValueError(f"bypassBusinessLogicExecution {bl!r} is not CustomSync, CustomAsync or both")
        kw["bypass_business_logic"] = v
        notes.append(f"custom business logic is bypassed ({v}; the caller needs the prvBypassCustomBusinessLogic privilege)")
    pa = snk.get("bypassPowerAutomateFlows")
    if pa is True or str(pa).lower() == "true":
        kw["bypass_power_automate_flows"] = True
        notes.append("Power Automate flows are not triggered by these writes (bypassPowerAutomateFlows)")
    elif pa not in (None, False) and str(pa).lower() != "false":
        raise ValueError(f"bypassPowerAutomateFlows {pa!r} is not a literal true or false")
    return kw, tenant, notes


def _dynamics(f: Factory, a: Activity) -> Comp:
    """Copy, SQL rows -> a Dynamics 365 / Dataverse table upserted by its alternate key -> DynamicsCrmRecordUpsertComponent with a
    DynamicsCrmResourceComponent per linked service (registry 0.10.230: the component converts datetimes, decimals, GUIDs and bytes as the Web API takes
    them, as adf_copy_to_dynamics does). ADF names the table's logical name and the key's name, so both are looked up in the Dataverse metadata at run
    time (`entity_logical_name`, `alternate_key_name`). Every row is sent (`page_batches`), a null key or a failed row fails the copy, and null values clear
    the field unless ignoreNullValues. Authentication and bypass settings: see dynamics_resource_kw. Query parameters and isolation levels stay inline; lookup
    (@EntityReference) mappings and Office 365 authentication stay stubs, as on the inline path."""
    tp = a.props if isinstance(a.props, dict) else {}
    src, snk = tp.get("source") or {}, tp.get("sink") or {}
    if not a.inputs or not a.outputs:
        raise NotEligible("no input or output dataset")
    dsi, dso = f.datasets.get(_ref_name(a.inputs[0])), f.datasets.get(_ref_name(a.outputs[0]))
    if dsi is None or dso is None:
        raise NotEligible("an input or output dataset is not in the export")
    if is_dynamic(a.inputs[0].get("parameters")) or is_dynamic(a.outputs[0].get("parameters")) or is_dynamic(dsi.props) or is_dynamic(dso.props) or is_dynamic(src) or is_dynamic(snk):
        raise NotEligible("query, table or key come from expressions, which a component's configuration cannot take")
    extra = sorted(k for k in src if k not in _SQLFILE_SRC_OK)
    if extra or str(src.get("partitionOption", "None")) != "None":
        raise NotEligible(f"source settings {', '.join(extra or ['partitionOption'])} (stored procedure, isolation level, parameters, partitions) are not covered")
    if str(snk.get("writeBehavior", "")).lower() != "upsert" or not isinstance(snk.get("alternateKeyName"), str) or not snk.get("alternateKeyName"):
        raise NotEligible("only an upsert by a named alternate key is covered")
    if dso.type not in ("DynamicsEntity", "DynamicsCrmEntity", "CommonDataServiceForAppsEntity") or not isinstance(dso.props.get("entityName"), str):
        raise NotEligible("the sink dataset is not a Dynamics entity with a literal entityName")
    sls, dls = f.linked_services.get(dsi.linked_service), f.linked_services.get(dso.linked_service)
    if sls is None or sls.type not in SQL_LS:
        raise NotEligible(f"linked service {dsi.linked_service!r} is not a SQL linked service in the export")
    if dls is None or dls.type not in ("Dynamics", "DynamicsCrm", "CommonDataServiceForApps"):
        raise NotEligible(f"linked service {dso.linked_service!r} is not a Dynamics linked service in the export")
    lp = dls.props
    base = "ADF_DYNAMICS_" + re.sub(r"\W", "_", dls.name).upper()
    try:
        res_kw, need_tenant, auth_notes = dynamics_resource_kw(lp, snk, base)
    except ValueError as e:
        raise NotEligible(str(e))
    mapping = _column_mapping(tp.get("translator"))
    if any("@" in v for v in mapping.values()):
        raise NotEligible("a mapping to a lookup's @EntityReference column is not covered")
    q = source_query(src)
    if not q:
        sch, tab = _ds_table(dsi)
        if not tab:
            raise NotEligible("the source dataset names no table and the Copy has no query")
        q = f"SELECT * FROM {sch + '.' if sch else ''}{tab}"
    if not isinstance(q, str):
        raise NotEligible("the query is not literal text")
    uri = lp.get("serviceUri")
    org = uri if isinstance(uri, str) and uri.startswith("https://") else "{{ env." + base + "_URL or 'SET_" + base + "_URL' }}"
    rk = "adf_dynamics_" + _slug(dls.name)
    if res_kw.get("bypass_business_logic") or res_kw.get("bypass_power_automate_flows"):
        # the bypass headers go on every request of a resource, and they are a sink setting: copies that differ get resources of their own
        rk += "_bypass_" + _slug((res_kw.get("bypass_business_logic") or "").replace(",", "_") + ("_flows" if res_kw.get("bypass_power_automate_flows") else "")).strip("_")
    ignore = snk.get("ignoreNullValues") is True or str(snk.get("ignoreNullValues")).lower() == "true"
    # the component's dry run reads nothing and connects to nothing (0.10.232, templates #184); dry_run follows ADF_DRY_RUN
    attrs: dict = {"source": {"kind": "sql", "database_url_env_var": "ADF_CONN_" + re.sub(r"\W", "_", sls.name).upper(), "query": q},
                   "resource_key": rk, "entity_logical_name": dso.props["entityName"], "alternate_key_name": snk["alternateKeyName"],
                   "send_nulls": not ignore, "fail_on_row_error": True, "page_batches": True}
    if mapping:
        attrs["fields_map"] = mapping
    resource = {"resource_key": rk, "org_url": org, **({"tenant_id": "{{ env." + base + "_TENANT_ID or 'SET_" + base + "_TENANT_ID' }}"} if need_tenant else {}), **res_kw}
    notes = [f"runs as dynamics_crm_record_upsert through resource {rk} (dynamics_crm_resource): rows are upserted one by one, every row is sent (page_batches); "
             "the table's entity set and the alternate key's columns are read from the Dataverse metadata at run time (the key name is matched without regard to case, as ADF does); "
             + ("null values are left unchanged (ignoreNullValues)" if ignore else "null values clear the field (ignoreNullValues false, the default)")
             + "; a null key or a failed row fails the copy",
             *auth_notes, "set " + ("" if org.startswith("https://") else f"{base}_URL and ") + "the source's ADF_CONN_* URL"]
    if src.get("queryTimeout"):
        notes.append("queryTimeout is not enforced")
    return Comp("dynamics", a.name, [], {"attrs": attrs, "resource": resource}, notes, [sls.name, dls.name])


_SPROC_NAME = re.compile(r"^(?:\[?(\w+)\]?\.)?\[?(\w+)\]?$")
_MSSQL_LS = {"AzureSqlDatabase", "SqlServer", "AzureSqlMI", "AzureSqlDW", "AzureSynapseAnalytics"}


def _sproc(f: Factory, a: Activity, shared: dict) -> Comp:
    """SqlServerStoredProcedure -> SqlServerStoredProcedureWorkspaceComponent with the procedure declared (`procedures:`), so nothing is discovered at load time.
    The component's asset is named `sproc/<schema>/<procedure>`, one per procedure. Since registry 0.10.207 the multi-asset's node name (and since 0.10.209 the defs-state key) carries the component's
    `asset_key_prefix`, so each linked service gets its own component instance with its own prefix (`adf_sproc/<linked service>`); two instances with the
    same prefix would collide. A procedure that is called from two places must use the same parameters, and a procedure name used on two linked services
    would be one asset key twice, so that stays inline."""
    tp = a.props if isinstance(a.props, dict) else {}
    ls = f.linked_services.get(a.linked_service)
    if ls is None or ls.type not in _MSSQL_LS:
        raise NotEligible(f"linked service {a.linked_service!r} is not a SQL Server family linked service in the export")
    m = _SPROC_NAME.match(tp.get("storedProcedureName") if isinstance(tp.get("storedProcedureName"), str) else "")
    if not m or not _literal(tp.get("storedProcedureName")):
        raise NotEligible("the stored procedure name is an expression or not a plain schema.name")
    schema, proc = m.group(1) or "dbo", m.group(2)
    params = {}
    for k, v in (tp.get("storedProcedureParameters") or {}).items():
        val, typ = (v.get("value"), str(v.get("type", "")).lower()) if isinstance(v, dict) and "value" in v else (v, "")
        if not re.fullmatch(r"\w+", k) or not _literal(val) or val is None or isinstance(val, (dict, list)):
            raise NotEligible(f"parameter {k!r} is an expression, null or not a plain value, which the component's configuration cannot take")
        if "{partition_key}" in str(val) or "{run_id}" in str(val):
            raise NotEligible(f"parameter {k!r} contains a placeholder the component substitutes")
        params[k] = _sproc_value(val, typ)
    env = "ADF_CONN_" + re.sub(r"\W", "_", ls.name).upper()
    qn = f"{schema}.{proc}"
    if shared.setdefault("sprocs", {}).get(qn, (ls.name, params)) != (ls.name, params):
        raise NotEligible(f"{qn} is also run elsewhere with different parameters or on another linked service, and one asset stands for one procedure")
    return Comp("sproc", a.name, ["sproc", schema, proc], {"schema": schema, "procedure": proc, "params": params, "env": env, "ls": ls.name},
                ["the component binds each parameter by name and keeps its type (an integer stays an integer; only text goes through SQL Server's own conversion); the activity "
                 "returns no result set in ADF and none is read here (capture_result_set would return only the first one)"],
                [a.linked_service])


_SPROC_INT = {"int16", "int32", "int64"}


def _sproc_value(val, typ: str):
    """A stored procedure parameter value in the type ADF declares, when the export gives that type and the value is plain: integers and booleans stay typed
    (registry 0.10.207 binds them as such); everything else (strings, decimals, dates, GUIDs) stays text for SQL Server to convert."""
    if isinstance(val, bool) or (isinstance(val, int) and typ in ("", *_SPROC_INT, "boolean")):
        return val
    if typ in _SPROC_INT and isinstance(val, str) and re.fullmatch(r"-?\d+", val.strip()):
        return int(val)
    if typ == "boolean" and isinstance(val, str) and val.strip().lower() in ("true", "false"):
        return val.strip().lower() == "true"
    return val if isinstance(val, str) else str(val)


_GUID = re.compile(r"^[0-9a-fA-F-]{32,40}$")
_TYPE_COERCE = {"int": int, "integer": int, "float": float, "double": float, "bool": lambda v: str(v).lower() == "true", "boolean": lambda v: str(v).lower() == "true"}
OPTIONAL = {"TridentNotebook", "SynapseNotebook", "Copy", "ExecuteDataFlow", "SqlServerStoredProcedure", "Delete", "Validation", "Script"}          # have an inline translation too, so a failed or blocked split is not a stub


def _fabric_notebook(a: Activity, pipe_slug: str) -> Comp:
    tp = a.props if isinstance(a.props, dict) else {}
    nid = tp.get("notebookId")
    if not isinstance(nid, str) or not _GUID.match(nid):
        raise NotEligible("the notebook id is an expression or not a GUID")
    if tp.get("itemName"):
        raise NotEligible(f"the notebook id is a git logicalId (notebook {tp['itemName']!r} in the export), not a deployed item id: it runs inline, looked up by name")
    ws = tp.get("workspaceId")
    here = (isinstance(ws, dict) and str(ws.get("value", "")).replace(" ", "").lower() == "@pipeline().datafactory") or ws == "00000000-0000-0000-0000-000000000000"
    if not here and not (isinstance(ws, str) and _GUID.match(ws)):
        if ws is not None:
            raise NotEligible("the workspace id is an expression other than the current workspace")
        here = True
    params = {}
    for k, v in (tp.get("parameters") or {}).items():
        val, typ = (v.get("value"), str(v.get("type", "string")).lower()) if isinstance(v, dict) and "value" in v else (v, "string")
        if not _literal(val):
            raise NotEligible(f"notebook parameter {k!r} is an expression, which the component's configuration cannot take")
        params[k] = _TYPE_COERCE.get(typ, str)(val) if typ not in ("string",) else str(val)
    name = f"{pipe_slug}_{_slug(a.name)}"
    return Comp("fabric_notebook", a.name, [f"fabric_notebook_{name}"], {"workspace": "" if here else ws, "id": nid, "name": name, "params": params},
                ["the notebook is named after this activity because the pipeline holds only its id; the run goes through fabric_workspace, which can read the notebook's exit value from OneLake (exit_value_file)"])


_PBI_KNOWN = {"method", "waitOnCompletion", "operationType", "commitMode", "refreshType", "maxParallelism", "retryCount", "applyRefreshPolicy", "effectiveDate", "objects",
              "groupId", "workspaceId", "datasetId", "itemName", "itemType", "sameWorkspace"}
_ZERO = "00000000-0000-0000-0000-000000000000"
_PBI_COMMIT = {"transactional": "transactional", "partialbatch": "partialBatch"}
_PBI_TYPE = {"full": "Full", "clearvalues": "ClearValues", "calculate": "Calculate", "dataonly": "DataOnly", "automatic": "Automatic", "defragment": "Defragment"}


def _pbi(a: Activity, pipe_slug: str) -> Comp:
    """PBISemanticModelRefresh -> SemanticModelRefreshAssetComponent. A literal workspace (groupId) and semantic model (datasetId) GUID are written as the
    component's `workspace_id` / `dataset_id` (registry 0.10.232 documents and tests literal ids). An id the export does not hold (ADF keeps them in the
    activity's connection), the current workspace, or a model that is in a Fabric git export (whose id there is a logicalId, not the deployed id) is read at
    run time from the environment variable named by `workspace_id_env_var` / `dataset_id_env_var` (0.10.234, templates #232: `dg check defs` loads with
    them unset and a dry run needs neither). Every other property that has a field is carried over."""
    tp = a.props if isinstance(a.props, dict) else {}
    if str(tp.get("operationType", "SemanticModelRefresh")) != "SemanticModelRefresh":
        raise NotEligible(f"operation type {tp.get('operationType')!r} is not a semantic model refresh")
    attrs: dict = {}
    for adf, field, conv in (("waitOnCompletion", "wait_for_completion", None), ("commitMode", "commit_mode", _PBI_COMMIT), ("refreshType", "refresh_type", _PBI_TYPE),
                             ("maxParallelism", "max_parallelism", None), ("retryCount", "retry_count", None), ("applyRefreshPolicy", "apply_refresh_policy", None),
                             ("effectiveDate", "effective_date", None), ("objects", "objects", None)):
        if adf not in tp:
            continue
        v = tp[adf]
        if is_dynamic(v):
            raise NotEligible(f"{adf} is an expression, which the component's configuration cannot take")
        if conv is not None:
            if str(v).lower() not in conv:
                raise NotEligible(f"{adf} {v!r} is not one the component accepts")
            v = conv[str(v).lower()]
        attrs[field] = v
    extra = sorted(k for k in tp if k not in _PBI_KNOWN)
    slug = f"{pipe_slug}_{_slug(a.name)}"
    ws, ds = tp.get("groupId", tp.get("workspaceId")), tp.get("datasetId")
    ws_lit = ws if isinstance(ws, str) and _GUID.match(ws) and ws != _ZERO else None
    ds_lit = ds if isinstance(ds, str) and _GUID.match(ds) and not tp.get("itemName") else None
    missing = [w for w, lit in (("workspace", ws_lit), ("semantic model", ds_lit)) if not lit]
    notes = []
    if missing:
        notes.append(f"the export does not give the {' or the '.join(missing)} as a deployed id (ADF keeps them in the activity's connection; the current workspace "
                     "or a model in a Fabric git export is not one): set the environment variable(s) its defs.yaml names (workspace_id_env_var / dataset_id_env_var, "
                     "read when the refresh runs)")
    notes.append("the refresh runs through the Power BI REST API with a service principal that is a member of the workspace")
    if extra:
        notes.append(f"{', '.join(extra)} are not carried over")
    return Comp("pbi_refresh", a.name, [f"pbi_refresh_{slug}"], {"attrs": attrs, "slug": slug, "workspace_id": ws_lit, "dataset_id": ds_lit}, notes)

_REST_SRC_OK = {"type", "httpRequestTimeout", "requestInterval", "requestMethod", "additionalHeaders", "requestBody", "paginationRules"}
_REST_RULE = re.compile(r"AbsoluteUrl(\.\{\w+\})?|QueryParameters\.(\{\w+\}|[\w-]+)|EndCondition:\$(\.\w+)+|MaxRequestNumber")


def _rest(f: Factory, a: Activity) -> Comp:
    """Copy, REST (anonymous, literal url) -> a JSON file on a file server, blob, ADLS Gen2 or S3 -> RestApiIngestionComponent (registry 0.10.229: dry_run,
    request_interval_seconds and ADF's `<target>.{variable}` rule keys; 0.10.230: the file sink's `azure_*_env_var` / `s3_*_env_var` keys, so the sink
    linked service's own credentials reach it). The records (the items at the collection reference, else each page) are written one object per line as the
    API returned them (`as_received: records`), as the inline copy writes them. Only the keys of the path's scheme are emitted (a wrong-scheme key fails the
    run). Authentication, path mappings, a response written as received (no pagination and no collection reference) and header rules stay inline."""
    from .convert import _dur_seconds
    tp = a.props if isinstance(a.props, dict) else {}
    src, snk = tp.get("source") or {}, tp.get("sink") or {}
    if not a.inputs or not a.outputs:
        raise NotEligible("no input or output dataset")
    dsi, dso = f.datasets.get(_ref_name(a.inputs[0])), f.datasets.get(_ref_name(a.outputs[0]))
    if dsi is None or dso is None:
        raise NotEligible("an input or output dataset is not in the export")
    if is_dynamic(a.inputs[0].get("parameters")) or is_dynamic(a.outputs[0].get("parameters")) or is_dynamic(dsi.props) or is_dynamic(dso.props) or is_dynamic(src) or is_dynamic(snk):
        raise NotEligible("url, headers or file come from expressions, which a component's configuration cannot take")
    extra = sorted(k for k in src if k not in _REST_SRC_OK)
    if extra:
        raise NotEligible(f"source settings {', '.join(extra)} are not covered")
    ls = f.linked_services.get(dsi.linked_service)
    if ls is None or ls.type != "RestService" or not isinstance(ls.props.get("url"), str) or not _literal(ls.props["url"]):
        raise NotEligible("the REST linked service or its url is not a literal in the export")
    if str(ls.props.get("authenticationType", "Anonymous")) != "Anonymous":
        raise NotEligible("REST authentication is not carried over")
    tr = tp.get("translator")
    coll = None
    if tr:
        if not isinstance(tr, dict) or tr.get("mappings") or set(tr) - {"type", "collectionReference"}:
            raise NotEligible("path mappings stay inline")
        coll = tr.get("collectionReference")
    if coll is not None and not (isinstance(coll, str) and re.fullmatch(r"\$(\.\w+)+", coll)):
        raise NotEligible(f"collection reference {coll!r} is not a plain $.a.b path")
    rules = src.get("paginationRules")
    if rules is not None and not (isinstance(rules, dict) and rules and all(_REST_RULE.fullmatch(k) and isinstance(v, (str, int)) for k, v in rules.items())):
        raise NotEligible("the pagination rules use forms not covered here (AbsoluteUrl, QueryParameters, their {variable} RANGE forms, EndCondition:$.x, MaxRequestNumber are)")
    if not rules and not coll:
        raise NotEligible("with no pagination and no collection reference the inline copy writes the body byte for byte; the component re-serialises it")
    if dso.type != "Json" or any(dso.props.get(k) for k in ("compressionCodec", "compression")) or str(dso.props.get("encodingName") or "UTF-8").upper() != "UTF-8":
        raise NotEligible("the sink is not an uncompressed UTF-8 JSON dataset")
    loc = dso.props.get("location") or {}
    lso = f.linked_services.get(dso.linked_service)
    cred: dict = {}
    cred_note = ""
    if loc.get("type") == "FileServerLocation" and lso is not None and lso.type == "FileServer":
        path = "/".join(x for x in (str(loc.get("folderPath") or "").rstrip("/\\"), str(loc.get("fileName") or "")) if x)
    elif loc.get("type") == "FileServerLocation":
        raise NotEligible("the sink's linked service is not a file server in the export")
    else:
        dls, cont, fold, fname, scheme = _blob_location(f, dso, "sink", s3_ok=True)
        cred, cred_note = _store_credentials(dls, scheme)
        path = f"{scheme}://" + "/".join(x for x in (cont, fold, fname) if x)
    if not loc.get("fileName"):
        raise NotEligible("the sink names no file (the inline copy generates data_<guid>.json)")
    if any(k not in ("type",) for k in (snk.get("formatSettings") or {})) or any(k not in _COPY_SNK_STORE_OK for k in (snk.get("storeSettings") or {})):
        raise NotEligible("sink settings are not covered")
    method = str(src.get("requestMethod", "GET")).upper()
    url = ls.props["url"] + str(dsi.props.get("relativeUrl") or "")
    attrs: dict = {"api_url": url, "method": method,
                   "sinks": [{"kind": "file", "path": path, "format": "jsonl", "as_received": "records", **cred}]}
    hdrs = src.get("additionalHeaders")
    if hdrs:
        if not isinstance(hdrs, dict) or not all(isinstance(v, str) for v in hdrs.values()):
            raise NotEligible("the additional headers are not literal text")
        attrs["headers"] = {str(k): v for k, v in hdrs.items()}
    if src.get("requestBody") is not None and method != "GET":
        attrs["body"] = src["requestBody"]
    if coll:
        attrs["json_path"] = coll[2:]
    if rules:
        attrs["pagination"] = {"rules": dict(rules)}
        ri = src.get("requestInterval", "00:00:01")                    # the documented default; the inline copy waits it between pages too
        if not isinstance(ri, str) or _dur_seconds(ri, -1) < 0:
            raise NotEligible("the request interval is not a plain timespan")
        if _dur_seconds(ri):
            attrs["request_interval_seconds"] = _dur_seconds(ri)
    if src.get("httpRequestTimeout"):
        attrs["timeout"] = int(_dur_seconds(src["httpRequestTimeout"], 100))
    notes = [f"run by the registry component: {method} {url}" + (", following the pagination rules" if rules else "")
             + (f", the items at {coll}" if coll else ", each page") + " written one JSON object per line as received; with ADF_DRY_RUN=1 nothing is sent"]
    if cred_note:
        notes.append(f"sink credentials: set {cred_note}")
    return Comp("rest", a.name, [], {"attrs": attrs}, notes, [dsi.linked_service] + ([dso.linked_service] if cred_note else []))


# ---- registry 0.10.232 / 0.10.234 components emitted through one generic kind ("registry") ----------------------------------------------------------
# spec: {"type": component class, "folder": defs folder prefix, "key_field": asset key attribute, "attrs": {...}, "resources": {key: (class, attrs)},
#        "deps": [python requirements], "question": text for questions.py}

_SECRET_HEADER = re.compile(r"(?i)auth|key|token|secret|signature|password|cookie|credential")
_TIMESPAN = re.compile(r"^(?:\d+\.)?\d{1,2}:\d{2}:\d{2}$")


def _env_part(s: str) -> str:
    return re.sub(r"\W", "_", s).upper()


def _keep_str(o):
    """Strings in a YAML value Dagster's template rendering would turn into numbers, booleans or lists (it literal_evals every rendered string): written
    as their Python literal ('5' -> "'5'"), which renders back to the same string."""
    import ast
    if isinstance(o, dict):
        return {k: _keep_str(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_keep_str(v) for v in o]
    if isinstance(o, str):
        try:
            val = ast.literal_eval(o.strip())
        except (ValueError, SyntaxError, MemoryError, RecursionError):
            return o
        return o if isinstance(val, str) and val == o else repr(o)
    return o


def _webhook(f: Factory, a: Activity, pipe_slug: str) -> Comp:
    """WebHook -> WebhookCallbackAssetComponent (registry 0.10.234, templates #237): POST with callBackUri in the body, wait up to `timeout` for the callback,
    reportStatusOnCallBack fails on a callback StatusCode >= 400 or Error. The callback reaches the asset directly (listen mode); the deployment gives it a
    reachable route (ADF_WEBHOOK_<PIPELINE>_<ACTIVITY>_CALLBACK_BASE_URL, _LISTEN_PORT). A header whose name reads like a secret comes from an environment
    variable (header_env_vars). `authentication` (registry 0.10.235, templates #270) is an http_resource of the activity's own, named in resource_key
    (see _webhook_auth)."""
    tp = a.props if isinstance(a.props, dict) else {}
    extra = sorted(k for k in tp if k not in {"url", "method", "headers", "body", "timeout", "reportStatusOnCallBack", "disableCertValidation", "authentication"})
    if extra:
        raise NotEligible(f"{', '.join(extra)} have no field on webhook_callback_asset")
    url = tp.get("url")
    if not isinstance(url, str) or not url or not _literal(url) or not url.lower().startswith(("http://", "https://")):
        raise NotEligible("the url is an expression or not an http(s) url, which the component's configuration cannot take")
    method = str(tp.get("method", "POST")).upper()
    if method not in ("POST", "PUT", "PATCH"):
        raise NotEligible(f"method {method} is not one the component sends (POST, PUT, PATCH)")
    body = tp.get("body")
    if is_dynamic(body):
        raise NotEligible("the body is an expression, which the component's configuration cannot take")
    if isinstance(body, str):
        try:
            body = json.loads(body) if body.strip() else None
        except ValueError:
            raise NotEligible("the body is not a JSON object")
    if body is not None and not isinstance(body, dict):
        raise NotEligible("the body is not a JSON object (the callback URL is added to an object)")
    base = f"ADF_WEBHOOK_{_env_part(pipe_slug)}_{_env_part(a.name)}"
    headers, header_env = {}, {}
    for k, v in (tp.get("headers") or {}).items():
        if is_dynamic(v):
            raise NotEligible(f"header {k!r} is an expression, which the component's configuration cannot take")
        if _SECRET_HEADER.search(k) or not isinstance(v, str):
            header_env[k] = f"{base}_{_env_part(k)}"
        else:
            headers[k] = v
    attrs: dict = {"url": url, "method": method, "callback_mode": "listen",
                   "callback_base_url": "{{ env." + base + "_CALLBACK_BASE_URL or '' }}", "listen_port": "{{ env." + base + "_LISTEN_PORT or 0 }}"}
    if body:
        attrs["body"] = _keep_str(body)
    if headers:
        attrs["headers"] = _keep_str(headers)
    if header_env:
        attrs["header_env_vars"] = header_env
    t = tp.get("timeout", "00:10:00")
    if not isinstance(t, str) or not _TIMESPAN.match(t.strip()):
        raise NotEligible(f"timeout {t!r} is not a literal timespan")
    attrs["timeout"] = t.strip()
    rs = tp.get("reportStatusOnCallBack", False)
    if is_dynamic(rs):
        raise NotEligible("reportStatusOnCallBack is an expression")
    if str(rs).lower() == "true":
        attrs["report_status_on_callback"] = True
    notes = [f"runs as webhook_callback_asset: {method} {url} with callBackUri in the body, then waits up to {attrs['timeout']} for the callback"
             + (" and fails on a callback StatusCode >= 400 or Error" if attrs.get("report_status_on_callback") else ""),
             f"the asset listens for the callback itself: set {base}_CALLBACK_BASE_URL to the public URL that reaches its port and {base}_LISTEN_PORT to that port "
             "(unset: any free port on 127.0.0.1, reachable from this machine only); the callback's Output is the asset's metadata, not an activity output"]
    if header_env:
        notes.append(f"header(s) {', '.join(header_env)} are read from {', '.join(header_env.values())} (never written to YAML)")
    if tp.get("disableCertValidation"):
        notes.append("disableCertValidation is not carried over: the certificate is checked")
    resources, auth_envs, deps = {}, [], ["requests"]
    if tp.get("authentication"):
        rk = f"webhook_{_slug(pipe_slug)}_{_slug(a.name)}"
        res, auth_envs, auth_note = _webhook_auth(tp["authentication"], base)
        resources[rk] = ("HTTPResourceComponent", {"resource_key": rk, **res})
        attrs["resource_key"] = rk
        notes.append(f"authentication: {auth_note}, on http_resource {rk} (resource_key); " + (f"set {', '.join(auth_envs)} (never copied from ADF)" if auth_envs else "no secret"))
        if res.get("auth_type") in ("azure_managed_identity", "azure_client_certificate"):
            deps.append("azure-identity")
    q = (f"WebHook {a.name}: which public URL can {url} call back on? Set {base}_CALLBACK_BASE_URL to a route (load balancer, ingress or tunnel) to this run's "
         f"listener and {base}_LISTEN_PORT to the port behind it; or run a webhook_inbox_receiver and switch callback_mode to inbox"
         + (f". Set {', '.join([*header_env.values(), *auth_envs])}" if header_env or auth_envs else ""))
    return Comp("registry", a.name, [], {"type": "WebhookCallbackAssetComponent", "folder": "adf_webhook", "key_field": "asset_name", "attrs": attrs,
                                         "resources": resources, "deps": deps, "question": q}, notes)


def _webhook_auth(auth, base: str) -> tuple[dict, list, str]:
    """A WebHook's `authentication` as http_resource settings (the mapping in webhook_callback_asset's README, registry 0.10.235): (attrs, env vars to set,
    what it is). Every secret is an environment variable named after the activity; the tenant, client id and resource are literal, as in the export."""
    if not isinstance(auth, dict) or is_dynamic({k: v for k, v in auth.items() if k not in ("password", "pfx")}):
        raise NotEligible("the WebHook's authentication is an expression, which a component's configuration cannot take")
    typ = str(auth.get("type", ""))
    resource = auth.get("resource")
    scope = (str(resource).rstrip("/") + "/.default") if isinstance(resource, str) and resource else None
    if auth.get("credential"):
        if typ.lower() != "msi":
            raise NotEligible(f"authentication {typ} through a credential reference: the export holds no client id or secret for it")
    if typ.lower() == "msi":
        if not scope:
            raise NotEligible("MSI authentication names no resource")
        attrs = {"auth_type": "azure_managed_identity", "azure_scope": scope}
        envs = []
        if auth.get("credential"):                                  # a user-assigned identity: the export holds a credential reference, not its client id
            attrs["azure_managed_identity_client_id"] = "{{ env." + base + "_MI_CLIENT_ID or '' }}"
            envs.append(base + "_MI_CLIENT_ID")
        return attrs, envs, f"managed identity for {resource}" + (" (user-assigned: its client id from " + base + "_MI_CLIENT_ID)" if envs else "")
    if typ == "ServicePrincipal":
        tenant = auth.get("userTenant") or auth.get("tenant")
        cid = auth.get("username") or auth.get("servicePrincipalId")
        if not all(isinstance(x, str) and x for x in (tenant, cid)) or not scope:
            raise NotEligible("the service principal authentication names no literal tenant, client id or resource")
        if auth.get("pfx") or str(auth.get("servicePrincipalCredentialType", "")).lower() == "serviceprincipalcert":
            return ({"auth_type": "azure_client_certificate", "azure_tenant_id": tenant, "azure_client_id": cid, "azure_scope": scope,
                     "azure_client_certificate_env_var": base + "_PFX", "azure_client_certificate_password_env_var": base + "_PFX_PASSWORD"},
                    [base + "_PFX", base + "_PFX_PASSWORD"], f"service principal {cid} with a certificate (azure_client_certificate) for {resource}")
        return ({"auth_type": "oauth2_client_credentials", "oauth2_token_url": "{{ env.AZURE_AUTHORITY_HOST or 'https://login.microsoftonline.com' }}/" + tenant + "/oauth2/v2.0/token",
                 "oauth2_client_id": cid, "oauth2_client_secret_env_var": base + "_CLIENT_SECRET", "oauth2_scope": scope},
                [base + "_CLIENT_SECRET"], f"service principal {cid} with a secret (oauth2_client_credentials) for {resource}")
    if typ == "Basic":
        return ({"auth_type": "basic", "auth_username_env_var": base + "_USERNAME", "auth_password_env_var": base + "_PASSWORD"},
                [base + "_USERNAME", base + "_PASSWORD"], "basic authentication" + (f" (user {auth['username']} in the export)" if isinstance(auth.get("username"), str) else ""))
    if typ == "ClientCertificate":
        return ({"client_cert_pfx_env_var": base + "_PFX", "client_cert_password_env_var": base + "_PFX_PASSWORD"}, [base + "_PFX", base + "_PFX_PASSWORD"],
                "a client certificate (mutual TLS)")
    raise NotEligible(f"authentication type {typ!r} has no http_resource mapping")


def _azureml(f: Factory, a: Activity, pipe_slug: str) -> Comp:
    """AzureMLExecutePipeline -> AzureMLPipelineJobAssetComponent (registry 0.10.234, templates #244). The export names the workspace (linked service) and
    the published pipeline or pipeline endpoint id but not its REST endpoint URL, so the URL is derived from the region (an environment variable) and the
    id; a question asks to check it against the endpoint Azure ML studio shows."""
    tp = a.props if isinstance(a.props, dict) else {}
    ls = f.linked_services.get(a.linked_service)
    if ls is None or ls.type != "AzureMLService":
        raise NotEligible(f"linked service {a.linked_service!r} is not an AzureMLService linked service in the export")
    lp = ls.props
    sub, rg, ws = lp.get("subscriptionId"), lp.get("resourceGroupName"), lp.get("mlWorkspaceName")
    if not all(isinstance(x, str) and x and _literal(x) for x in (sub, rg, ws)):
        raise NotEligible("the linked service's subscription, resource group or workspace is not literal")
    extra = sorted(k for k in tp if k not in {"mlPipelineId", "mlPipelineEndpointId", "version", "experimentName", "mlPipelineParameters", "dataPathAssignments",
                                              "mlParentRunId", "continueOnStepFailure"})
    if extra:
        raise NotEligible(f"{', '.join(extra)} have no field on azure_ml_pipeline_job_asset")
    if is_dynamic(tp):
        raise NotEligible("an id, the experiment or a parameter is an expression, which the component's configuration cannot take")
    if tp.get("mlParentRunId") not in (None, ""):
        raise NotEligible("mlParentRunId (a child run of an existing Azure ML run) has no field on azure_ml_pipeline_job_asset")
    if tp.get("continueOnStepFailure") not in (None, False, "false"):
        raise NotEligible("continueOnStepFailure has no field on azure_ml_pipeline_job_asset")
    pid, eid = tp.get("mlPipelineId"), tp.get("mlPipelineEndpointId")
    if not (isinstance(pid, str) and pid) and not (isinstance(eid, str) and eid):
        raise NotEligible("neither mlPipelineId nor mlPipelineEndpointId is set")
    exp = tp.get("experimentName")
    if not isinstance(exp, str) or not exp:
        raise NotEligible("no experimentName (the component needs the experiment the run is recorded under)")
    base = f"ADF_AZUREML_{_env_part(ls.name)}"
    attrs: dict = {"subscription_id": sub, "resource_group": rg, "workspace_name": ws,
                   "region": "{{ env." + base + "_REGION or 'SET_" + base + "_REGION' }}", "experiment_name": exp}
    if isinstance(pid, str) and pid:
        attrs["published_pipeline_id"] = pid
    else:
        attrs["pipeline_endpoint_id"] = eid
        if tp.get("version") not in (None, ""):
            attrs["pipeline_version"] = str(tp["version"])
    params = tp.get("mlPipelineParameters") or {}
    if params:
        if not isinstance(params, dict):
            raise NotEligible("mlPipelineParameters is not a map")
        attrs["parameters"] = _keep_str({k: (v if isinstance(v, str) else json.dumps(v)) for k, v in params.items()})
    if tp.get("dataPathAssignments"):
        attrs["data_path_assignments"] = _keep_str(tp["dataPathAssignments"])
    auth = str(lp.get("authentication", "")).lower()
    notes = [f"runs as azure_ml_pipeline_job_asset: the pipeline run is submitted to the Azure ML REST endpoint derived from {base}_REGION and the "
             f"{'published pipeline' if pid else 'pipeline endpoint'} id, then polled with azure-ai-ml until it ends"]
    if auth == "msi" or not (lp.get("servicePrincipalId") or lp.get("tenant")):
        notes.append("the linked service uses a managed identity (or names no service principal): the run authenticates with azure-identity's DefaultAzureCredential")
    else:
        attrs.update({"tenant_id_env_var": base + "_TENANT_ID", "client_id_env_var": base + "_CLIENT_ID", "client_secret_env_var": base + "_CLIENT_SECRET"})
        notes.append(f"service principal: set {base}_TENANT_ID, {base}_CLIENT_ID and {base}_CLIENT_SECRET (never copied from ADF)")
    q = (f"Azure ML pipeline {a.name}: which region is workspace {ws} in (set {base}_REGION)? ADF does not keep the pipeline's REST endpoint: compare the URL "
         "the component derives with the REST endpoint Azure ML studio shows for the published pipeline / pipeline endpoint, and if they differ set "
         "pipeline_rest_endpoint in its defs.yaml to the studio URL")
    return Comp("registry", a.name, [], {"type": "AzureMLPipelineJobAssetComponent", "folder": "adf_azureml", "key_field": "asset_name", "attrs": attrs,
                                         "deps": ["requests", "azure-identity", "azure-ai-ml"], "question": q}, notes, [])


def _batch(f: Factory, a: Activity, pipe_slug: str) -> Comp:
    """Custom -> AzureBatchTaskAssetComponent (registry 0.10.234, templates #244): the command as a Batch task on the linked service's pool (a job made per
    run), the resource folder as a resource file (a container SAS URL from an environment variable plus the folder as blob_prefix), extendedProperties as
    JSON in ACTIVITY_EXTENDED_PROPERTIES, retentionTimeInDays. ADF also writes activity.json / linkedServices.json / datasets.json, which the component does
    not: referenceObjects are not eligible."""
    tp = a.props if isinstance(a.props, dict) else {}
    ls = f.linked_services.get(a.linked_service)
    if ls is None or ls.type != "AzureBatch":
        raise NotEligible(f"linked service {a.linked_service!r} is not an AzureBatch linked service in the export")
    lp = ls.props
    url, acct, pool = lp.get("batchUri"), lp.get("accountName"), lp.get("poolName")
    if not all(isinstance(x, str) and x and _literal(x) for x in (url, acct, pool)):
        raise NotEligible("the Batch linked service's batchUri, accountName or poolName is not literal")
    extra = sorted(k for k in tp if k not in {"command", "resourceLinkedService", "folderPath", "referenceObjects", "extendedProperties", "retentionTimeInDays",
                                              "autoUserSpecification"})
    if extra:
        raise NotEligible(f"{', '.join(extra)} have no field on azure_batch_task_asset")
    if is_dynamic(tp):
        raise NotEligible("the command or a setting is an expression, which the component's configuration cannot take")
    ref = tp.get("referenceObjects") or {}
    cmd = tp.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        raise NotEligible("no command")
    base = f"ADF_BATCH_{_env_part(ls.name)}"
    attrs: dict = {"batch_account_url": url, "batch_account_name": acct, "batch_account_key_env_var": base + "_ACCESS_KEY", "pool_id": pool, "command_line": cmd}
    notes = [f"runs as azure_batch_task_asset: the command is a task on pool {pool} in a job made for the run (deleted after); a non-zero exit fails the asset",
             f"set {base}_ACCESS_KEY to the Batch account key (never copied from ADF)"]
    envs = [base + "_ACCESS_KEY"]
    if tp.get("folderPath"):
        rls = f.linked_services.get(_ref_name(tp.get("resourceLinkedService")))
        if rls is None or rls.type not in ("AzureBlobStorage", "AzureStorage"):
            raise NotEligible("the resource linked service is not a blob storage linked service in the export")
        cont, _, prefix = str(tp["folderPath"]).strip("/").partition("/")
        cenv = f"ADF_BATCH_{_env_part(rls.name)}_{_env_part(cont)}_CONTAINER_URL"
        attrs["resource_files"] = [{"storage_container_url_env_var": cenv, **({"blob_prefix": prefix.rstrip("/") + "/"} if prefix else {})}]
        envs.append(cenv)
        notes.append(f"the resource folder is downloaded from container {cont!r}" + (f" (blob_prefix {prefix.rstrip('/')}/)" if prefix else "")
                     + f": set {cenv} to the container's URL with a SAS token (read and list); Batch keeps each blob's path under the task's working directory")
    ep = tp.get("extendedProperties")
    if ep:
        if not isinstance(ep, dict) or any(isinstance(v, dict) and (v.get("type") == "SecureString" or "redacted" in v) for v in ep.values()):
            raise NotEligible("a secure extendedProperty would be written to YAML: not carried over (no secrets in the generated project)")
        attrs["extended_properties"] = _keep_str(ep)
    if ep or any(ref.get(k) for k in ("linkedServices", "datasets")):
        # registry 0.10.235 (templates #270): ADF's activity.json / linkedServices.json / datasets.json, written into the task's working directory by
        # wrapping the command line (the pool's OS picks the shell); a literal credential in them is refused at load, so secrets are dropped here first.
        # os: auto (registry 0.10.236, templates #274): the component reads the pool's node agent SKU from Batch when the task is added (an ADF export
        # does not record the OS). It is read only for command-line delivery, which is what this converter emits (no upload_container_url_env_var).
        lss, dss, dropped = _batch_reference_objects(f, ref)
        rf: dict = {"activity": True, "activity_name": a.name, "os": "auto"}
        if ref.get("linkedServices"):
            rf["linked_services"] = lss
        if ref.get("datasets"):
            rf["datasets"] = dss
        attrs["reference_files"] = rf
        notes.append("ADF's reference files are written into the task's working directory before the command runs (reference_files): activity.json"
                     + (", linkedServices.json" if lss else "") + (", datasets.json" if dss else "") + f"; the command is wrapped for the pool's OS (os: auto, read "
                     f"from pool {pool}'s node agent SKU when the task is added; if Batch reports none, set reference_files.os to windows or linux)" + ("; extendedProperties are also in ACTIVITY_EXTENDED_PROPERTIES" if ep else ""))
        if dropped:
            notes.append(f"secret values are not written to linkedServices.json ({', '.join(dropped)}): the program must read them from the task's environment "
                         "or Key Vault (a Key Vault reference is kept)")
    if tp.get("retentionTimeInDays") not in (None, ""):
        attrs["retention_days"] = float(tp["retentionTimeInDays"])
    au = tp.get("autoUserSpecification") or {}
    if str(au.get("elevationLevel", "")).lower() == "admin":
        if str(au.get("scope", "Pool")).lower() != "pool":
            raise NotEligible("an admin auto-user with task scope: the component's run_elevated is pool scope")
        attrs["run_elevated"] = True
    q = (f"Custom activity {a.name}: set {' and '.join(envs)}." + ("" if attrs.get("reference_files") else " Does the program read activity.json? ADF writes it on every run; "
         "here it is written only when the activity has extendedProperties or referenceObjects")
         + (" Secret values were left out of linkedServices.json: how does the program get them?" if any("secret values" in n for n in notes) else ""))
    return Comp("registry", a.name, [], {"type": "AzureBatchTaskAssetComponent", "folder": "adf_batch", "key_field": "asset_name", "attrs": attrs,
                                         "deps": ["azure-batch~=14.2"], "question": q}, notes, [])


_BATCH_SECRET_KEYS = {"password", "secret", "clientsecret", "accountkey", "connectionstring", "sastoken", "sasuri", "serviceprincipalkey", "apikey",
                      "accesstoken", "token", "encryptedcredential", "privatekey"}       # azure_batch_task_asset's _SECRET_KEYS (0.10.235): refused as literal strings


def _batch_reference_objects(f: Factory, ref: dict) -> tuple[list, list, list]:
    """(linked service objects, dataset objects, dropped secret paths) for reference_files, in ADF's {name, properties} shape. The export's values are already
    redacted (loader.redact); every redacted value and every literal string under a credential-looking key is dropped, a Key Vault reference is restored as one."""
    dropped: list[str] = []

    def clean(o, path):
        if isinstance(o, dict):
            if "redacted" in o:
                if o["redacted"] == "AzureKeyVaultSecret":
                    return {"type": "AzureKeyVaultSecret", "secretName": o.get("secretName"), "store": {"referenceName": o.get("store"), "type": "LinkedServiceReference"}}
                dropped.append(path)
                return None
            out = {}
            for k, v in o.items():
                if isinstance(v, str) and (v == "<redacted>" or k.lower() in _BATCH_SECRET_KEYS):
                    dropped.append(f"{path}.{k}")
                    continue
                c = clean(v, f"{path}.{k}")
                if c is not None:
                    out[k] = c
            return out
        if isinstance(o, list):
            return [x for x in (clean(v, f"{path}[{i}]") for i, v in enumerate(o)) if x is not None]
        return o
    lss, dss = [], []
    for r in ref.get("linkedServices") or []:
        ls = f.linked_services.get(_ref_name(r))
        if ls is None:
            raise NotEligible(f"referenceObjects names linked service {_ref_name(r)!r}, which is not in the export")
        lss.append({"name": ls.name, "properties": {"type": ls.type, "typeProperties": clean(ls.props, ls.name)}})
    for r in ref.get("datasets") or []:
        ds = f.datasets.get(_ref_name(r))
        if ds is None:
            raise NotEligible(f"referenceObjects names dataset {_ref_name(r)!r}, which is not in the export")
        dss.append({"name": ds.name, "properties": {"type": ds.type, "linkedServiceName": {"referenceName": ds.linked_service, "type": "LinkedServiceReference"},
                                                    "typeProperties": clean(ds.props, ds.name)}})
    return _keep_str(lss), _keep_str(dss), dropped


def _kusto(f: Factory, a: Activity, pipe_slug: str) -> Comp:
    """KustoQueryLanguage (Fabric KQL activity) or AzureDataExplorerCommand -> KustoCommandAssetComponent (registry 0.10.232, templates #207): a control
    command run with execute_mgmt, commandTimeout as its server timeout. A query (not starting with '.') is not a control command: not eligible."""
    tp = a.props if isinstance(a.props, dict) else {}
    ls = f.linked_services.get(a.linked_service)
    if ls is None:
        raise NotEligible(f"linked service {a.linked_service!r} is not in the export")
    lp = ls.props
    cluster, db = lp.get("endpoint"), lp.get("database")
    if not all(isinstance(x, str) and x and _literal(x) for x in (cluster, db)):
        raise NotEligible("the linked service's endpoint or database is not literal")
    if not cluster.lower().startswith("https://"):
        cluster = "https://" + cluster
    cmd = tp.get("command")
    if not isinstance(cmd, str) or not _literal(cmd):
        raise NotEligible("the command is an expression, which the component's configuration cannot take")
    if not cmd.strip().startswith("."):
        raise NotEligible("the command is a query, not a control command ('.'): kusto_command_asset runs control commands (dataframe_from_kusto reads a query)")
    extra = sorted(k for k in tp if k not in {"command", "commandTimeout"})
    if extra:
        raise NotEligible(f"{', '.join(extra)} have no field on kusto_command_asset")
    fabric = bool(lp.get("fabric"))
    base = "AZURE" if fabric else f"ADF_KUSTO_{_env_part(ls.name)}"
    attrs: dict = {"cluster_url": cluster, "database": db, "command": cmd.strip(), "tenant_id_env_var": base + "_TENANT_ID",
                   "client_id_env_var": base + "_CLIENT_ID", "client_secret_env_var": base + "_CLIENT_SECRET"}
    t = tp.get("commandTimeout")
    if t not in (None, ""):
        if not isinstance(t, str) or not _TIMESPAN.match(t.strip()):
            raise NotEligible(f"commandTimeout {t!r} is not a literal timespan")
        attrs["command_timeout"] = t.strip()
    notes = [f"runs as kusto_command_asset: the control command runs on {cluster}, database {db}, with azure-kusto-data's execute_mgmt",
             f"service principal from {base}_TENANT_ID, {base}_CLIENT_ID and {base}_CLIENT_SECRET (unset: the az CLI login)"]
    q = f"KQL command {a.name}: set {base}_TENANT_ID, {base}_CLIENT_ID and {base}_CLIENT_SECRET for a principal allowed to run it on database {db}"
    if _GUID.match(db):
        notes.append(f"the database is written as the export names it ({db}); if that is the KQL database's item id rather than its name, set its name in defs.yaml")
        q += f"; {db} looks like an item id: is it the KQL database's name? If not, write the name in defs.yaml"
    return Comp("registry", a.name, [], {"type": "KustoCommandAssetComponent", "folder": "adf_kusto", "key_field": "asset_name", "attrs": attrs,
                                         "deps": ["azure-kusto-data"], "question": q}, notes, [])


def _sf_domain(env_url) -> str:
    u = str(env_url or "https://login.salesforce.com").strip().rstrip("/").lower()
    host = re.sub(r"^https?://", "", u).split("/")[0]
    if host in ("login.salesforce.com", ""):
        return "login"
    if host == "test.salesforce.com":
        return "test"
    m = re.fullmatch(r"(.+)\.salesforce\.com", host)
    if not m:
        raise NotEligible(f"environmentUrl {env_url!r} is not a salesforce.com login host the resource's domain field can name")
    return m.group(1)


def _salesforce(f: Factory, a: Activity) -> Comp:
    """Copy, Salesforce (SOQL) -> one delimited text file in blob or ADLS Gen2 -> SalesforceToFileAssetComponent with a SalesforceResourceComponent per linked
    service (registry 0.10.234, templates #237). The linked service's user name / password / security token is the resource's SOAP login (auth_mode: soap).
    SalesforceV2's OAuth 2.0 client-credentials authentication has no auth mode on salesforce_resource (password, jwt_bearer, soap): not eligible."""
    tp = a.props if isinstance(a.props, dict) else {}
    src, snk = tp.get("source") or {}, tp.get("sink") or {}
    if not a.inputs or not a.outputs:
        raise NotEligible("no input or output dataset")
    dsi, dso = f.datasets.get(_ref_name(a.inputs[0])), f.datasets.get(_ref_name(a.outputs[0]))
    if dsi is None or dso is None:
        raise NotEligible("an input or output dataset is not in the export")
    if is_dynamic(a.inputs[0].get("parameters")) or is_dynamic(a.outputs[0].get("parameters")) or is_dynamic(dsi.props) or is_dynamic(dso.props) or is_dynamic(src) or is_dynamic(snk):
        raise NotEligible("the query, object or file come from expressions, which a component's configuration cannot take")
    ls = f.linked_services.get(dsi.linked_service)
    if ls is None or ls.type not in ("Salesforce", "SalesforceV2"):
        raise NotEligible(f"linked service {dsi.linked_service!r} is not a Salesforce linked service in the export")
    lp = ls.props
    v2 = ls.type == "SalesforceV2" or str(lp.get("authenticationType", "")).lower().startswith("oauth2")
    user = lp.get("username")
    if v2:
        if str(lp.get("authenticationType", "OAuth2ClientCredential")) != "OAuth2ClientCredential":
            raise NotEligible(f"SalesforceV2 authentication {lp.get('authenticationType')!r} has no salesforce_resource auth mode (client_credentials covers OAuth2ClientCredential)")
        domain = _sf_domain(lp.get("environmentUrl"))
        if not (domain.endswith(".my") or ".my." in domain + "."):
            raise NotEligible(f"environmentUrl {lp.get('environmentUrl')!r} is not a My Domain host: salesforce_resource's client_credentials login needs the org's "
                              "My Domain (Salesforce serves that grant only there)")
    elif not isinstance(user, str) or not user or not _literal(user):
        raise NotEligible("the linked service names no literal username")
    extra = sorted(k for k in src if k not in {"type", "query", "readBehavior", "includeDeletedObjects"})
    if extra:
        raise NotEligible(f"source settings {', '.join(extra)} have no field on salesforce_to_file_asset")
    q = src.get("query")
    if not q:
        raise NotEligible(f"no SOQL query: ADF reads every field of object {dsi.props.get('objectApiName')!r}; salesforce_to_file_asset needs the query with its fields")
    if not isinstance(q, str):
        raise NotEligible("the query is not literal SOQL")
    include_deleted = str(src.get("readBehavior", "")).lower() == "queryall" or str(src.get("includeDeletedObjects", "")).lower() == "true"
    if dso.type != "DelimitedText":
        raise NotEligible(f"sink dataset type {dso.type} is not delimited text")
    if tp.get("translator"):
        raise NotEligible("a column mapping is not translated for salesforce_to_file_asset")
    if any(k not in ("type",) for k in (snk.get("formatSettings") or {})) or any(k not in _COPY_SNK_STORE_OK for k in (snk.get("storeSettings") or {})):
        raise NotEligible("sink settings (rows per file, file name prefix, metadata) are not covered by salesforce_to_file_asset")
    po = dso.props
    if str(po.get("compressionCodec") or "none").lower() != "none":
        raise NotEligible("a compressed delimited text sink is not covered")
    delim, quote, rd = po.get("columnDelimiter", ","), po.get("quoteChar", '"'), po.get("rowDelimiter") or "\r\n"
    if not isinstance(delim, str) or len(delim) != 1 or not isinstance(quote, str) or len(quote) != 1 or rd not in _ROW_DELIMS:
        raise NotEligible("the sink's delimiter, quote or row delimiter is not one the component's writer takes")
    try:
        enc = codecs.lookup(str(po.get("encodingName") or "UTF-8").strip().lower().replace(" without bom", "")).name
    except LookupError:
        raise NotEligible(f"encoding {po.get('encodingName')!r} is not known to Python")
    dls, cont, fold, fname, _ = _blob_location(f, dso, "sink")
    if not fname:
        raise NotEligible("the sink names no file (ADF generates a name)")
    cred, cred_note = _blob_credentials(dls)
    rk = "salesforce_" + _slug(ls.name)
    base = f"ADF_SALESFORCE_{_env_part(ls.name)}"
    attrs: dict = {"resource_key": rk, "soql_query": q.strip(), "sink_path": "abfs://" + "/".join(x for x in (cont, fold, fname) if x), "sink_format": "csv",
                   "csv_line_terminator": _ROW_DELIMS[rd], "csv_null_value": po.get("nullValue", ""), **cred}
    if include_deleted:
        attrs["include_deleted"] = True
    if po.get("firstRowAsHeader") is not True:
        attrs["csv_header"] = False
    if delim != ",":
        attrs["csv_delimiter"] = delim
    if quote != '"':
        attrs["csv_quotechar"] = quote
    if enc != "utf-8":
        attrs["csv_encoding"] = enc
    if v2:
        # registry 0.10.235 (templates #270): auth_mode client_credentials, the Connected App's consumer key and secret, on the org's My Domain
        res = {"resource_key": rk, "auth_mode": "client_credentials", "consumer_key_env_var": base + "_CLIENT_ID", "consumer_secret_env_var": base + "_CLIENT_SECRET",
               "domain": _sf_domain(lp.get("environmentUrl"))}
        cid = lp.get("clientId")
        login = (f"Salesforce login: OAuth 2.0 client credentials on My Domain {res['domain']}, consumer key from {base}_CLIENT_ID"
                 + (f" (the export names {cid})" if isinstance(cid, str) and cid and _literal(cid) else "") + f" and secret from {base}_CLIENT_SECRET; the Connected "
                 "App's Run As user reads the records")
        ask = f"set {base}_CLIENT_ID and {base}_CLIENT_SECRET (the Connected App's consumer key and secret)"
    else:
        res = {"resource_key": rk, "username": user, "auth_mode": "soap", "password_env_var": base + "_PASSWORD", "security_token_env_var": base + "_SECURITY_TOKEN",
               "domain": _sf_domain(lp.get("environmentUrl"))}
        login = (f"Salesforce login: user {user}, password from {base}_PASSWORD and security token from {base}_SECURITY_TOKEN (SOAP login, as the Salesforce linked "
                 "service's basic authentication)")
        ask = f"set {base}_PASSWORD and {base}_SECURITY_TOKEN for {user}"
    if lp.get("apiVersion"):
        res["api_version"] = str(lp["apiVersion"])
    notes = ["runs as salesforce_to_file_asset on a salesforce_resource: the SOQL query's records (relationship fields as dotted columns, Salesforce's attributes "
             "dropped) are written as one delimited text file" + (" including deleted records (queryAll)" if include_deleted else ""),
             f"{login}; sink credentials: set {cred_note}"]
    q_ = (f"Salesforce copy {a.name}: {ask}, and {cred_note}. Compare the file with one ADF wrote: values are written as Salesforce's JSON returns them")
    return Comp("registry", a.name, [], {"type": "SalesforceToFileAssetComponent", "folder": "adf_salesforce", "key_field": "asset_key", "attrs": attrs,
                                         "resources": {rk: ("SalesforceResourceComponent", res)}, "deps": ["requests", "pandas", "fsspec", "adlfs"], "question": q_},
                notes, [])


def _lakehouse_copy(f: Factory, a: Activity) -> Comp:
    """Copy, Fabric Lakehouse table -> Warehouse / SQL table (or the reverse) -> FabricLakehouseWarehouseCopyComponent (registry 0.10.232, templates #216):
    the Delta table through deltalake (OneLake, service principal AZURE_TENANT_ID / AZURE_CLIENT_ID / AZURE_CLIENT_SECRET), the SQL side through the
    converter's ADF_CONN_<LS> SQLAlchemy URL. preCopyScript, tableOption autoCreate and the Lakehouse sink's Append / Overwrite carry over."""
    tp = a.props if isinstance(a.props, dict) else {}
    src, snk = tp.get("source") or {}, tp.get("sink") or {}
    if not a.inputs or not a.outputs:
        raise NotEligible("no input or output dataset")
    dsi, dso = f.datasets.get(_ref_name(a.inputs[0])), f.datasets.get(_ref_name(a.outputs[0]))
    if dsi is None or dso is None:
        raise NotEligible("an input or output dataset is not in the export")
    if is_dynamic(dsi.props) or is_dynamic(dso.props) or is_dynamic(src) or is_dynamic(snk):
        raise NotEligible("a table, query or setting is an expression, which the component's configuration cannot take")
    to_sql = str(src.get("type")) == "LakehouseTableSource"
    lh_ds, sql_ds = (dsi, dso) if to_sql else (dso, dsi)
    lh_ls, sql_ls = f.linked_services.get(lh_ds.linked_service), f.linked_services.get(sql_ds.linked_service)
    if lh_ls is None or lh_ls.props.get("fabric") != "Lakehouse":
        raise NotEligible("the Lakehouse side's linked service is not a Fabric Lakehouse in the export")
    if sql_ls is None or sql_ls.type not in SQL_LS:
        raise NotEligible(f"linked service {sql_ds.linked_service!r} is not a SQL linked service in the export")
    table = lh_ds.props.get("table")
    if not isinstance(table, str) or not table:
        raise NotEligible("the Lakehouse dataset names no table")
    ws = lh_ls.props.get("workspaceId")
    here = not ws or ws == "00000000-0000-0000-0000-000000000000"
    attrs: dict = {"direction": "lakehouse_to_sql" if to_sql else "sql_to_lakehouse",
                   "workspace": "{{ env.FABRIC_WORKSPACE_ID or 'SET_FABRIC_WORKSPACE_ID' }}" if here else ws,
                   "lakehouse": lh_ls.props.get("lakehouse"),                   # the display name: a git export's artifactId is a logicalId, not a deployed id
                   "lakehouse_table": table, "database_url_env_var": "ADF_CONN_" + _env_part(sql_ls.name),
                   "tenant_id_env_var": "AZURE_TENANT_ID", "client_id_env_var": "AZURE_CLIENT_ID", "client_secret_env_var": "AZURE_CLIENT_SECRET"}
    if lh_ds.props.get("schema"):
        attrs["lakehouse_schema"] = lh_ds.props["schema"]
    sch, tab = _ds_table(sql_ds)
    notes = []
    if to_sql:
        if not tab:
            raise NotEligible("the SQL sink dataset names no table")
        ok = {"type", "fabricType", "datasetSettings", "preCopyScript", "tableOption", "allowCopyCommand", "writeBehavior", "copyCommandSettings", "maxConcurrentConnections",
              "disableMetricsCollection"}
        extra = sorted(k for k in snk if k not in ok) + sorted(k for k in src if k not in ("type", "datasetSettings") and src.get(k))
        if extra:
            raise NotEligible(f"settings {', '.join(extra)} have no field on fabric_lakehouse_warehouse_copy")
        if str(snk.get("writeBehavior", "insert")).lower() != "insert":
            raise NotEligible(f"writeBehavior {snk.get('writeBehavior')!r}: the component appends (insert) or overwrites")
        attrs["sql_table"] = tab
        if sch:
            attrs["sql_schema"] = sch
        if snk.get("preCopyScript"):
            attrs["pre_copy_script"] = snk["preCopyScript"]
        attrs["table_option"] = "auto_create" if str(snk.get("tableOption", "")).lower() == "autocreate" else "none"
        if snk.get("allowCopyCommand"):
            notes.append("allowCopyCommand is not carried over: rows are inserted through SQLAlchemy (pandas to_sql), not with COPY INTO")
    else:
        q = source_query(src)
        if q and not isinstance(q, str):
            raise NotEligible("the query is not literal text")
        extra = sorted(k for k in src if k not in ("type", "fabricType", "datasetSettings", "sqlReaderQuery", "query", "queryTimeout", "partitionOption"))
        extra += sorted(k for k in snk if k not in ("type", "datasetSettings", "tableActionOption"))
        if extra or str(src.get("partitionOption", "None")) != "None":
            raise NotEligible(f"settings {', '.join(extra or ['partitionOption'])} have no field on fabric_lakehouse_warehouse_copy")
        if q:
            attrs["sql_query"] = q
        elif tab:
            attrs["sql_table"] = tab
            if sch:
                attrs["sql_schema"] = sch
        else:
            raise NotEligible("the SQL source names no table and the Copy has no query")
        attrs["write_mode"] = "overwrite" if str(snk.get("tableActionOption", "Append")).lower() == "overwrite" else "append"
    tr = tp.get("translator") or {}
    if tr.get("mappings"):
        raise NotEligible("a column mapping is not covered by fabric_lakehouse_warehouse_copy")
    if tr.get("typeConversionSettings"):
        notes.append("the translator's type conversion settings are not carried over: pandas and the database convert the types")
    notes.insert(0, f"runs as fabric_lakehouse_warehouse_copy ({attrs['direction']}): the Delta table {lh_ls.props.get('lakehouse')}.Lakehouse/Tables/{table} "
                    f"through deltalake (OneLake), the SQL side through ADF_CONN_{_env_part(sql_ls.name)}; set AZURE_TENANT_ID, AZURE_CLIENT_ID and "
                    "AZURE_CLIENT_SECRET for OneLake" + (" and FABRIC_WORKSPACE_ID" if here else ""))
    q_ = (f"Lakehouse copy {a.name}: set ADF_CONN_{_env_part(sql_ls.name)} to a SQLAlchemy URL for the Warehouse's SQL endpoint (mssql+pyodbc) and a service "
          "principal (AZURE_*) with access to the Lakehouse; the rows go through pandas, so check column types on the target")
    return Comp("registry", a.name, [], {"type": "FabricLakehouseWarehouseCopyComponent", "folder": "adf_lakehouse", "key_field": "asset_key", "attrs": attrs,
                                         "deps": ["deltalake", "pandas", "sqlalchemy"], "question": q_}, notes, [sql_ls.name])


def candidate(a: Activity) -> bool:
    if a.inactive:
        return False                                                               # deactivated in ADF: run_activities skips it
    if a.type in ("ExecuteSSISPackage", "SynapseNotebook", "SparkJob", "TridentNotebook", "ExecuteDataFlow", "PBISemanticModelRefresh", "SqlServerStoredProcedure",
                  "Delete", "Validation", "Script", "HDInsightSpark", "WebHook", "AzureMLExecutePipeline", "Custom", "KustoQueryLanguage", "AzureDataExplorerCommand"):
        return True
    if a.type == "Copy" and isinstance(a.props, dict):
        s, k = a.props.get("source"), a.props.get("sink")
        if not (isinstance(s, dict) and isinstance(k, dict)):
            return False
        st, kt = str(s.get("type")), str(k.get("type"))
        if st.endswith("Source") and kt.endswith("Sink") and st[:-6] in _FILE_FAMILY and st[:-6] == kt[:-4]:
            return True                                                            # same-format file copy
        if st in SQL_SOURCES and kt in ("ParquetSink", "DelimitedTextSink"):
            return True
        if st in ("DelimitedTextSource", "ParquetSource") and kt in ("ParquetSink", "DelimitedTextSink", "JsonSink") and st[:-6] != kt[:-4]:
            return True                                                            # a format conversion
        if st == "RestSource" and kt == "JsonSink":
            return True                                                            # REST to a JSON file (0.10.229)
        if st in SQL_SOURCES and kt in _DYNAMICS_SINKS:
            return True                                                            # SQL to Dynamics / Dataverse (0.10.230)
        if st in ("SalesforceSource", "SalesforceV2Source") and kt == "DelimitedTextSink":
            return True                                                            # Salesforce to a delimited text file (0.10.234)
        if (st == "LakehouseTableSource" and kt in SQL_SINKS) or (st in SQL_SOURCES and kt == "LakehouseTableSink"):
            return True                                                            # Fabric Lakehouse table <-> SQL (0.10.232)
        return (st in SQL_SOURCES or st in ("DelimitedTextSource", "JsonSource", "ExcelSource")) and kt in SQL_SINKS
    return False


def component_for(f: Factory, a: Activity, pipe_slug: str, shared: dict) -> Comp:
    if a.type == "ExecuteSSISPackage":
        return _ssis(a)
    if a.type in ("SynapseNotebook", "SparkJob"):
        return _synapse(f, a)
    if a.type == "TridentNotebook":
        return _fabric_notebook(a, pipe_slug)
    if a.type == "PBISemanticModelRefresh":
        return _pbi(a, pipe_slug)
    if a.type == "SqlServerStoredProcedure":
        return _sproc(f, a, shared)
    if a.type == "ExecuteDataFlow":
        return _dataflow(f, a, pipe_slug)
    if a.type in ("WebHook", "AzureMLExecutePipeline", "Custom", "KustoQueryLanguage", "AzureDataExplorerCommand"):
        c = {"WebHook": _webhook, "AzureMLExecutePipeline": _azureml, "Custom": _batch, "KustoQueryLanguage": _kusto, "AzureDataExplorerCommand": _kusto}[a.type](f, a, pipe_slug)
        c.key = [f"{pipe_slug}_{_slug(a.name)}"]
        return c
    if a.type in ("Delete", "Validation", "Script", "HDInsightSpark"):
        c = {"Delete": _delete, "Validation": _validation, "Script": _script, "HDInsightSpark": _hdi_spark}[a.type](f, a)
        c.key = [f"{pipe_slug}_{_slug(a.name)}"]
        c.spec["attrs"]["asset_key" if a.type == "Script" else "asset_name"] = c.key[0]
        return c
    st, kt = str((a.props.get("source") or {}).get("type")), str((a.props.get("sink") or {}).get("type"))
    if st in ("SalesforceSource", "SalesforceV2Source") or st == "LakehouseTableSource" or kt == "LakehouseTableSink":
        c = _salesforce(f, a) if st.startswith("Salesforce") else _lakehouse_copy(f, a)
        c.key = [f"{pipe_slug}_{_slug(a.name)}"]
        return c
    if st == "RestSource":
        c = _rest(f, a)
    elif kt in ("ParquetSink", "DelimitedTextSink") and st in SQL_SOURCES:
        c = _sql_file(f, a)
    elif st in ("DelimitedTextSource", "ParquetSource") and kt in ("ParquetSink", "DelimitedTextSink", "JsonSink") and st[:-6] != kt[:-4]:
        c = _csv_to_parquet(f, a)
    elif kt in _DYNAMICS_SINKS and st in SQL_SOURCES:
        c = _dynamics(f, a)
    elif kt not in SQL_SINKS and str(((a.props.get("source") or {}).get("storeSettings") or {}).get("type")) == "HttpReadSettings":
        c = _http_download(f, a)
    elif kt not in SQL_SINKS:
        c = _file_copy(f, a)
    else:
        c = _adlscopy(f, a) if st in ("DelimitedTextSource", "JsonSource", "ExcelSource") else _sqlcopy(f, a)
    c.key = [f"{pipe_slug}_{_slug(a.name)}"]
    c.spec["attrs"]["asset_key" if c.kind == "sql_file" else "asset_name"] = c.key[0]
    return c


def _walk_nested(acts: list[Activity]):
    for a in acts:
        tp = a.props if isinstance(a.props, dict) else {}
        for k in ("activities", "ifTrueActivities", "ifFalseActivities", "defaultActivities"):
            sub = parse_activities(tp.get(k))
            yield from sub
            yield from _walk_nested(sub)
        for c in tp.get("cases") or []:
            if isinstance(c, dict):
                sub = parse_activities(c.get("activities"))
                yield from sub
                yield from _walk_nested(sub)


def _sets_vars(a: Activity) -> set[str]:
    out = set()
    for x in [a, *_walk_nested([a])]:
        if x.type in ("SetVariable", "AppendVariable") and isinstance(x.props, dict) and x.props.get("variableName"):
            out.add(x.props["variableName"])
    return out


def _text(a: Activity) -> str:
    return json.dumps(a.props, default=str)


def _registry_only(a: Activity) -> bool:
    """A Copy only a registry component covers (Salesforce source, Fabric Lakehouse table): the inline copy has no translation, so a reason it is not eligible
    is the stub's reason."""
    if a.type != "Copy" or not isinstance(a.props, dict):
        return False
    st, kt = str((a.props.get("source") or {}).get("type")), str((a.props.get("sink") or {}).get("type"))
    return st in ("SalesforceSource", "SalesforceV2Source", "LakehouseTableSource") or kt == "LakehouseTableSink"


def plan(f: Factory, p: Pipeline, order: list[Activity], pipe_slug: str, *, called: bool, partitioned: bool, shared: dict):
    """(nodes or None, hints {activity name: reason it stays a stub}, components by activity name)."""
    top = {a.name for a in p.activities}
    hints: dict[str, str] = {}
    comps: dict[str, Comp] = {}
    for a in p.activities:
        if candidate(a):
            try:
                if a.type == "Script" and any(f"activity('{a.name}')" in _text(x) for x in p.activities if x.name != a.name):
                    raise NotEligible("another activity reads the Script's output, which sql_asset does not return")
                comps[a.name] = component_for(f, a, pipe_slug, shared)
                mine = comps[a.name]
                if mine.kind == "sproc" and any(x.kind == "sproc" and x.key == mine.key for n, x in comps.items() if n != a.name):
                    del comps[a.name]
                    raise NotEligible("the same procedure is called twice in this pipeline: one asset stands for one procedure")
            except NotEligible as e:
                if a.type not in OPTIONAL or _registry_only(a):
                    hints[a.name] = str(e)
    for a in _walk_nested(p.activities):
        if candidate(a) and a.name not in top and a.type not in OPTIONAL:
            hints[a.name] = "it is inside another activity (a loop, condition or switch): only top-level activities can be their own assets"
    if not comps:
        return None, hints, {}

    def blocked(why: str):
        for n, c in comps.items():
            if not (c.kind.startswith("fabric_") or c.kind in ("sqlcopy", "adls_copy", "file_copy", "sql_file", "warehouse_flow", "sproc", "delete", "validate", "script")):
                hints[n] = f"the pipeline is not split into assets because {why}"
        return None, hints, {}

    if called:
        return blocked("it is also run by another pipeline's ExecutePipeline, which calls it inline")
    if partitioned:
        return blocked("a tumbling window trigger partitions it")
    for a in p.activities:
        for d, conds in a.depends_on:
            if conds != ["Succeeded"]:
                return blocked(f"{a.name} depends on {d} with {'/'.join(conds)} (only Succeeded dependencies survive a split)")

    nodes: list[Node] = []
    seg: list[Activity] = []
    for a in order:
        if a.name in comps:
            if seg:
                nodes.append(Node("segment", seg))
                seg = []
            nodes.append(Node("component", [a], comps[a.name]))
        else:
            seg.append(a)
    if seg:
        nodes.append(Node("segment", seg))
    node_of = {a.name: i for i, n in enumerate(nodes) for a in n.acts}

    # nothing may cross a cut: activity outputs, or variables set in one node and read in another
    setters: dict[str, set[int]] = {}
    for i, n in enumerate(nodes):
        for a in n.acts:
            for v in _sets_vars(a):
                setters.setdefault(v, set()).add(i)
    for i, n in enumerate(nodes):
        for a in n.acts:
            t = _text(a)
            for ref in set(re.findall(r"activity\('([^']+)'\)", t)):
                if ref in node_of and node_of[ref] != i:
                    return blocked(f"{a.name} reads the output of {ref}, which would run in a different asset")
            for v in set(re.findall(r"variables\('([^']+)'\)", t)):
                if any(j != i for j in setters.get(v, ())):
                    return blocked(f"{a.name} reads variable {v!r}, which another asset sets")
    for i, n in enumerate(nodes):
        deps: list[int] = []
        for a in n.acts:
            for d, _ in a.depends_on:
                j = node_of.get(d)
                if j is not None and j != i and j not in deps:
                    deps.append(j)
        n.deps = sorted(deps)
    return nodes, hints, comps


_DIALECT = {"AzureSqlDatabase": "mssql", "SqlServer": "mssql", "AzureSqlMI": "mssql", "AzureSqlDW": "mssql", "AzureSynapseAnalytics": "mssql",
            "AzurePostgreSql": "postgres", "PostgreSql": "postgres", "PostgreSqlV2": "postgres", "AzureMySql": "mysql", "MySql": "mysql",
            "Snowflake": "snowflake", "SnowflakeV2": "snowflake"}


def _table_of(ds) -> str | None:
    """'schema.table' from a SQL dataset's properties, or None."""
    t = ds.props.get("tableName")
    if isinstance(t, str) and t:
        return ".".join(x.strip('[]"` ') for x in t.split("."))
    if ds.props.get("table"):
        return f"{ds.props['schema']}.{ds.props['table']}" if ds.props.get("schema") else str(ds.props["table"])
    return None


def _dataflow(f: Factory, a: Activity, pipe_slug: str) -> Comp:
    """A Mapping Data Flow over SQL tables in one database becomes the registry's warehouse_pipeline: one step per transformation, one asset per sink.

    The SQL is compiled by dflow_sql (checked against the inline executor); anything it cannot translate faithfully is NotEligible and the flow runs inline."""
    from . import dflow, dflow_sql
    tp = a.props if isinstance(a.props, dict) else {}
    ref = tp.get("dataflow") or {}
    name = ref.get("referenceName")
    d = f.data_flow_defs.get(name)
    if d is None:
        raise NotEligible(f"data flow {name!r} is not in the export")
    script = d.get("script") or "\n".join(d.get("scriptLines") or [])
    try:
        declared, nodes = dflow.parse_script(script)
        why = dflow.check_flow(nodes)
    except dflow.Unsupported as e:
        raise NotEligible(str(e))
    if why:
        raise NotEligible("; ".join(sorted(dict.fromkeys(why))[:2]))
    if any(isinstance(v.get("value") if isinstance(v, dict) else v, str) and (v.get("value") if isinstance(v, dict) else v).startswith("@") for v in (ref.get("parameters") or {}).values()):
        raise NotEligible("a data flow parameter comes from a pipeline expression, which a component's configuration cannot take")
    # parameters: the declared defaults, then the activity's literal values
    values: dict = {}
    try:
        for pn, (_, default) in declared.items():
            if default is not None:
                values[pn] = dflow.compile_expr(default)({}, values)
        for pn, v in (ref.get("parameters") or {}).items():
            val = v.get("value") if isinstance(v, dict) and "value" in v else v
            values[pn] = dflow.compile_expr(val)({}, values) if isinstance(val, str) else val
    except (dflow.Unsupported, KeyError, ValueError) as e:
        raise NotEligible(f"a parameter value cannot be computed here: {e}")
    sources_by = {x.get("name"): x for x in d.get("sources") or []}
    sinks_by = {x.get("name"): x for x in d.get("sinks") or []}
    envs, ls_names, dialects = set(), [], set()
    src_spec: dict = {}
    sink_tables: dict = {}
    for n in nodes:
        if n.kind not in ("source", "sink"):
            continue
        entry = (sources_by if n.kind == "source" else sinks_by).get(n.name) or {}
        dref = (entry.get("dataset") or {}).get("referenceName")
        if dref:
            ds = f.datasets.get(dref)
            if ds is None:
                raise NotEligible(f"dataset {dref!r} is not in the export")
            if is_dynamic(ds.props) or is_dynamic((entry.get("dataset") or {}).get("parameters")):
                raise NotEligible("a dataset takes expressions or parameters, which a component's configuration cannot")
            lsname, table = ds.linked_service, _table_of(ds)
        else:
            if dflow.dfs_string(n.opts.get("store", "''")) != "sqlserver":
                raise NotEligible(f"{n.kind} {n.name} is not a SQL table")
            lsname = (entry.get("linkedService") or {}).get("referenceName")
            tbl = dflow.dfs_string(n.opts.get("tableName", "''")) or ""
            sch = dflow.dfs_string(n.opts.get("schemaName", "''")) or ""
            table = f"{sch}.{tbl}" if sch and tbl and "." not in tbl else tbl
        ls = f.linked_services.get(lsname)
        if ls is None or ls.type not in _DIALECT:
            raise NotEligible(f"{n.kind} {n.name}: linked service {lsname!r} is not a SQL database the warehouse component supports")
        dialects.add(_DIALECT[ls.type])
        envs.add("ADF_CONN_" + re.sub(r"\W", "_", ls.name).upper())
        ls_names.append(ls.name)
        fmt = dflow.dfs_string(n.opts.get("format", "'table'")) or "table"
        if n.kind == "source":
            if fmt == "query":
                q = dflow.dfs_string(n.opts.get("query", ""))
                if q is None:
                    raise NotEligible(f"source {n.name}: the query is not a plain literal")
                src_spec[n.name] = {"sql": q}
            elif fmt == "table" and table:
                src_spec[n.name] = {"table": table}
            else:
                raise NotEligible(f"source {n.name}: format {fmt!r} is not a table or a query")
        else:
            if not table:
                raise NotEligible(f"sink {n.name} names no table")
            if dflow.string_list(n.opts.get("preSQLs", "[]")):
                raise NotEligible(f"sink {n.name}: preSQLs have no place in a CTAS")
            sink_tables[n.name] = table
    if len(envs) != 1 or len(dialects) != 1:
        raise NotEligible("the flow reads and writes more than one database, which one warehouse connection cannot reach")
    try:
        plan_ = dflow_sql.compile_flow(nodes, src_spec, sink_tables, next(iter(dialects)), values)
    except dflow.Unsupported as e:
        raise NotEligible(f"no faithful SQL: {e}")
    base = f"{pipe_slug}_{_slug(a.name)}"
    for sk in plan_["sinks"]:
        sk["asset_name"] = _slug(sk["table"])
    keys = [[sk["asset_name"]] for sk in plan_["sinks"]]
    attrs = {"asset_name": base, "dialect": plan_["dialect"], "database_url_env_var": next(iter(envs)), "steps": plan_["steps"], "sinks": plan_["sinks"]}
    notes = ["each transformation is a SQL step and each sink one table, rebuilt with CREATE OR REPLACE (ADF truncated and loaded the existing table, so grants, indexes and other columns do not survive)",
             "the SQL was checked against the inline executor on sample data, not against ADF or your database; null ordering, integer division and text conversion follow the generated SQL"]
    return Comp("warehouse_flow", a.name, keys[0], {"attrs": attrs, "flow": name}, notes, ls_names, extra_keys=keys[1:])
