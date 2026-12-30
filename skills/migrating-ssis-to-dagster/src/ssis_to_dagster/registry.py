"""Registry component mappings for top-level tasks of a split package (see `convert.component_for`).

Each mapping returns a list of `Part`s: one defs.yaml each. A task becomes one part (an Execute SQL on `sql_asset`, a File System task on
`object_store_copy_asset`, `fsspec_delete_asset`) or, for a data flow, a small pipeline of DataFrame assets (a `dataframe_from_sql` source, a `dataframe_transform_chain`,
`dataframe_to_table` / `dataframe_to_excel` sinks; or one `pivot`, `lookup` or `scd_type_2` asset). A mapping that does not fit returns
(None, reason) and the task stays generated Python (or a stub), never a guess.

Placeholders filled in later: `@K@` the task's asset key (convert_package), `@SLUG@` the package folder (convert_package), `@PKG@` the Python
package (write_project).

Every part with a connection gets `dry_run: "{{ env.SSIS_DRY_RUN == '1' }}"` (registry 0.10.235 added it to dataframe_from_sql, dataframe_to_table,
lookup, pivot and scd_type_2: no connection opened, no env var read). dataframe_transform_chain needs none: it only reads its upstream assets.
"""

import re
from dataclasses import dataclass, field

HAS_DRY_RUN = {"SqlAssetComponent", "SQLToDatabaseAssetComponent", "EmailSendAssetComponent", "ShellCommandAssetComponent", "FileToDatabaseAssetComponent",
               "FtpTransferAssetComponent", "ObjectStoreCopyAssetComponent", "FsspecDeleteAssetComponent", "DataframeToExcelComponent", "DataframeFromSqlComponent",
               "DataframeToTableComponent", "LookupComponent", "PivotComponent", "ScdType2Component"}
KEY_FIELD = {"SqlAssetComponent": "asset_key", "EmailSendAssetComponent": "asset_key"}
RID = {"SqlAssetComponent": "sql_asset", "SQLToDatabaseAssetComponent": "sql_to_database_asset", "EmailSendAssetComponent": "email_send_asset",
       "ShellCommandAssetComponent": "shell_command_asset", "FileToDatabaseAssetComponent": "file_to_database_asset",
       "FtpTransferAssetComponent": "ftp_transfer_asset", "ObjectStoreCopyAssetComponent": "object_store_copy_asset",
       "FsspecDeleteAssetComponent": "fsspec_delete_asset",
       "DataframeFromSqlComponent": "dataframe_from_sql", "DataframeTransformChainComponent": "dataframe_transform_chain",
       "DataframeToTableComponent": "dataframe_to_table", "DataframeToExcelComponent": "dataframe_to_excel", "PivotComponent": "pivot",
       "LookupComponent": "lookup", "ScdType2Component": "scd_type_2"}


@dataclass
class Part:
    suffix: str                  # asset key = task key + suffix ("" for the task's main asset)
    type: str                    # registry component class
    attrs: dict
    reads: list = field(default_factory=list)      # suffixes of parts whose asset value this part loads
    extra: list = field(default_factory=list)      # suffixes of further assets the part emits (named outputs, no-match rows)
    terminal: bool = False       # downstream tasks depend on it
    resource: str = ""           # a resource component: its folder name (shared by the tasks on the same connection)
    code: str = ""               # Python appended to the package module (the chain's callables)

    @property
    def dry(self) -> bool:
        return self.type in HAS_DRY_RUN


def _lit(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def path_tpl(c, suffix: str = "") -> str:
    """A file connection's path as the Python runtime resolves it: SSIS_FILE_<CM> when set, else the stored path."""
    p = c.conn_str
    if c.kind == "EXCEL":
        m = re.search(r"data source=([^;]+)", p, re.I)
        p = m.group(1) if m else p
    env = "SSIS_FILE_" + re.sub(r"\W", "_", c.name).upper()
    out = f"(env.{env} or {_lit(p)})"
    if suffix:
        out += f" ~ {_lit(suffix)}"
    return "{{ " + out + " }}"


def _literal_file_conn(proj, pkg, ref):
    c = proj.conn(ref, pkg)
    if c is None or c.kind not in ("FILE", "FLATFILE", "EXCEL") or c.expressions:
        return None
    return c


def _is_folder(c) -> bool:
    return str(c.props.get("FileUsageType", "0")) in ("2", "3")


def _basename(p: str) -> str:
    return re.split(r"[\\/]", p.rstrip("\\/"))[-1]


# ======================================================================= control flow tasks

def ftp_task(proj, pkg, e):
    """FTP Task with literal paths (no variables, no connection expressions) -> ftp_transfer_asset on ftp_resource."""
    from .convert import slug
    pr = e.props
    c = proj.conn(pr.get("ConnectionName", ""), pkg)
    if c is None or c.kind != "FTP" or c.expressions:
        return None, "the FTP connection has expressions or is not an FTP connection manager"
    if pr.get("TaskIsLocalPathVar") == "True" or pr.get("TaskIsRemotePathVar") == "True":
        return None, "a local or remote path comes from a variable"
    op = pr.get("TaskOperationType", "Send")
    remote = pr.get("TaskRemotePath", "")
    attrs = {"resource_key": "ssis_ftp_" + slug(c.name), "overwrite": pr.get("TaskOverwriteDest") == "True"}
    if op in ("Send", "Receive"):
        lc = _literal_file_conn(proj, pkg, pr.get("TaskLocalPath", ""))
        if lc is None:
            return None, "the local path is not a file connection without expressions"
        if op == "Send":
            attrs.update({"operation": "send", "local_path": path_tpl(lc), "remote_dir": remote})
        else:
            attrs.update({"operation": "receive", "remote_path": remote, "local_dir": path_tpl(lc)})
    elif op == "DeleteRemote":
        attrs.update({"operation": "delete_remote", "remote_path": remote})
        attrs.pop("overwrite")
    else:
        return None, f"operation {op} has no ftp_transfer_asset operation (send / receive / delete_remote only)"
    notes = [f"runs on ftp_transfer_asset ({attrs['operation']}) through ftp_resource `ssis_ftp_{slug(c.name)}`; password from "
             f"SSIS_FTP_{re.sub(chr(92) + 'W', '_', c.name).upper()}_PASSWORD"]
    if pr.get("TaskTransferAscii") == "True":
        attrs["transfer_mode"] = "ascii"
        if op == "Receive":
            attrs["newline"] = "crlf"
        notes.append("ASCII transfer mode (received files get CRLF line endings, as on Windows)")
    res = Part("", "FTPResourceComponent", {"resource_key": "ssis_ftp_" + slug(c.name), "host": c.props.get("server", ""),
                                             "port": int(c.props.get("port") or 21), "username": c.props.get("user") or "anonymous",
                                             "password_env_var": "SSIS_FTP_" + re.sub(r"\W", "_", c.name).upper() + "_PASSWORD",
                                             "passive_mode": str(c.props.get("passive", "False")).lower() == "true"},
               resource="ftp_" + slug(c.name))
    return [Part("", "FtpTransferAssetComponent", attrs, terminal=True), res], notes


def fs_task(proj, pkg, e):
    """File System Task on literal file connections -> object_store_copy_asset (copy, move, create a folder) or fsspec_delete_asset
    (delete a file, or a folder's files)."""
    pr = e.props
    op = pr.get("TaskOperationType", "CopyFile")
    if pr.get("TaskIsSourceVariable") == "True" or pr.get("TaskIsDestinationVariable") == "True":
        return None, "a path comes from a variable"
    src = _literal_file_conn(proj, pkg, pr.get("TaskSourcePath", ""))
    if src is None:
        return None, "the source is not a file connection without expressions"
    ow = pr.get("TaskOverwriteDestFile", pr.get("TaskOverwriteDestination", "False")) == "True"
    if op == "CreateDirectory":
        attrs = {"operation": "create_directory", "dest_url": path_tpl(src), **({} if ow else {"fail_if_directory_exists": True})}
        return [Part("", "ObjectStoreCopyAssetComponent", attrs, terminal=True)], ["runs on object_store_copy_asset (operation create_directory)"]
    if op == "DeleteFile":
        return ([Part("", "FsspecDeleteAssetComponent", {"path": path_tpl(src), "fail_if_missing": "{{ env.SSIS_DRY_RUN != '1' }}"}, terminal=True)],
                ["runs on fsspec_delete_asset; a missing file fails the task, as in SSIS"])
    if op == "DeleteDirectoryContent":
        attrs = {"path": path_tpl(src), "recursive": True, "remove_empty_folders": True}
        return ([Part("", "FsspecDeleteAssetComponent", attrs, terminal=True)],
                ["runs on fsspec_delete_asset: every file in the folder and the subfolders that become empty. A subfolder that was empty before stays (SSIS removes it)"])
    if op not in ("CopyFile", "MoveFile"):
        return None, f"{op} has no component that does all of it (object_store_copy_asset copies, moves and creates folders; fsspec_delete_asset deletes files)"
    dst = _literal_file_conn(proj, pkg, pr.get("TaskDestinationPath", ""))
    if dst is None:
        return None, "the destination is not a file connection without expressions"
    sink = path_tpl(dst, "/" + _basename(src.conn_str)) if _is_folder(dst) else path_tpl(dst)   # "/" joins on Linux and on Windows (UNC included); "\\" names a file "folder\\x" on Linux
    attrs = {"source_url": path_tpl(src), "dest_url": sink}
    notes = ["runs on object_store_copy_asset: a byte copy" + (", then the source is deleted (after_transfer delete)" if op == "MoveFile" else "")]
    if op == "MoveFile":
        attrs["after_transfer"] = "delete"
    if not ow:                                          # checked before a byte is read; a move keeps its source
        attrs["overwrite"] = False
        notes.append("OverwriteDestination false: overwrite false (an existing destination fails the task and nothing is copied or deleted)")
    if _is_folder(dst):
        notes.append(f"into the folder {dst.name!r} under the source's stored file name {_basename(src.conn_str)!r}")
    if src.conn_str.startswith("\\\\") or dst.conn_str.startswith("\\\\"):
        notes.append("UNC path: read and written through the OS (the share must be reachable from the Dagster process)")
    return [Part("", "ObjectStoreCopyAssetComponent", attrs, terminal=True)], notes


# ======================================================================= data flows

def _consumers(df):
    out = {}
    for s_, t in df.paths:
        out[s_] = t
    return out


def _gen(proj, pkg):
    from .convert import PackageGen
    return PackageGen(proj, pkg, {pkg.file: "pkg"}, {})


def flat_to_table(proj, pkg, e):
    """Flat File Source -> OLE DB / ADO.NET Destination (two components) -> file_to_database_asset."""
    from .convert import env_conn, _ext, _table
    comps = list(e.dataflow.components.values())
    src = next((x for x in comps if x.cls == "FlatFileSource"), None)
    dst = next((x for x in comps if x.cls in ("OleDbDestination", "AdoNetDestination")), None)
    if len(comps) != 2 or src is None or dst is None:
        return None, "not a flat file source feeding one SQL destination"
    fc = _literal_file_conn(proj, pkg, next(iter(src.connections.values()), ""))
    dc = proj.conn(next(iter(dst.connections.values()), ""), pkg)
    if fc is None or fc.kind != "FLATFILE" or dc is None:
        return None, "the flat file connection has expressions, or a connection is missing"
    p = fc.props
    if p.get("Format", "Delimited") != "Delimited" or src.props.get("FileNameColumnName"):
        return None, "a fixed-width / ragged-right file or a file name column"
    cols = p.get("columns", [])
    delims = {x["delimiter"] for x in cols[:-1]}
    if len(delims) > 1:
        return None, "columns with different delimiters"
    dp = dst.props
    if dst.cls == "OleDbDestination" and int(dp.get("AccessMode", "3") or 3) not in (0, 3):
        return None, "the destination table comes from a variable or a SQL command"
    out = next(o for o in src.outputs if not o.is_error)
    by_lineage = {col.lineage: (_ext(out, col.external) if col.external else col.name) for col in out.columns}
    mapping = {}
    for col in dst.inputs[0].columns:
        mapping[by_lineage.get(col.upstream, col.name)] = _ext(dst.inputs[0], col.external) if col.external else col.name
    schema, table = _table(dp.get("TableOrViewName", "") if dst.cls == "AdoNetDestination" else dp.get("OpenRowset", ""))
    header = p.get("ColumnNamesInFirstDataRow") == "True"
    qual = p.get("TextQualifier", "<none>")
    attrs = {"file_path": path_tpl(fc), "file_format": "delimited", "delimiter": next(iter(delims)) if delims else ",",
             "text_qualifier": None if qual in ("<none>", "") else qual, "code_page": 1200 if p.get("Unicode") == "True" else int(p.get("CodePage", "1252") or 1252),
             "header_row": header, "header_rows_to_skip": int(p.get("HeaderRowsToSkip", "0") or 0), "data_rows_to_skip": int(p.get("DataRowsToSkip", "0") or 0),
             "dtype": {x["name"]: "str" for x in cols}, "destination_url_env_var": env_conn(dc.name), "destination_table": table,
             **({"destination_schema": schema} if schema else {}), "if_exists": "append", "column_mapping": mapping, "column_mapping_mode": "mapped_only"}
    if not header:
        attrs["column_names"] = [x["name"] for x in cols]
    attrs["null_values"] = [""] if src.props.get("RetainNulls", "false").lower() == "true" else []
    notes = ["runs on file_to_database_asset: the file's columns are read as text and the mapped ones appended to the table"]
    if src.props.get("RetainNulls", "false").lower() != "true":
        notes.append("RetainNulls is false: an empty field is written as an empty string (SSIS writes the column type's default, '' for text)")
    return [Part("", "FileToDatabaseAssetComponent", attrs, terminal=True)], notes


FAST_LOAD_HINTS = ("ROWS_PER_BATCH", "KILOBYTES_PER_BATCH", "ORDER", "FIRE_TRIGGERS")


def destination_options(dst) -> tuple[dict, list]:
    """SSIS OLE DB fast load (AccessMode 3 / 4) -> sql_to_database_asset destination_options; a non-fast-load destination gets none."""
    pr = dst.props
    if dst.cls != "OleDbDestination" or int(pr.get("AccessMode", "3") or 3) not in (3, 4):
        return {}, []
    opts = [o.strip() for o in (pr.get("FastLoadOptions") or "").split(",") if o.strip()]
    names = {o.split("=")[0].split("(")[0].strip().upper() for o in opts}
    out = {"keep_nulls": pr.get("FastLoadKeepNulls", "false").lower() == "true"}
    if pr.get("FastLoadKeepIdentity", "false").lower() == "true":
        out["keep_identity"] = True
    if "TABLOCK" in names:
        out["table_lock"] = True
    if "CHECK_CONSTRAINTS" not in names:
        out["check_constraints"] = False
    batch = int(pr.get("FastLoadMaxInsertCommitSize", "0") or 0)
    if batch and batch != 2147483647:
        out["batch_size"] = batch
    notes = ["fast load: " + ", ".join(f"{k}={v}" for k, v in out.items()) + " (destination_options)"]
    hints = sorted(names & set(FAST_LOAD_HINTS))
    if hints:
        notes.append(f"FastLoadOptions {', '.join(hints)} are not applied")
    return out, notes


def source_parameters(pkg, src) -> tuple[str | None, dict | None, str]:
    """An OLE DB source's `?` markers bound (ParameterMapping) to variables no task writes -> (query with :p0.., {p0: value}, note); else a reason."""
    from .convert import _norm, _reads_writes
    from .runtime import _qmark_to_named
    pm = src.props.get("ParameterMapping", "") or ""
    guids = [m.group(1) for m in re.finditer(r'"[^"]*"\s*,\s*(\{[0-9A-Fa-f-]+\})', pm)]
    byid = {v.id: v for v in pkg.variables}
    vs = [byid.get(g) for g in guids]
    if not guids or any(v is None or v.expression or not isinstance(v.value, (str, int, float, bool)) for v in vs):
        return None, None, "a parameter is bound to a variable that is not a package variable with a plain design-time value"
    _, written = _reads_writes(pkg.root)
    if any(_norm(v.qname) in {_norm(w) for w in written} for v in vs):
        return None, None, "a parameter is bound to a variable a task writes (its value is only known during the package run)"
    if int(src.props.get("AccessMode", "0") or 0) != 2:
        return None, None, "parameters on a source that is not a SQL command"
    sql, n = _qmark_to_named(src.props.get("SqlCommand", ""))
    if n != len(vs) or ":" in re.sub(r":p\d+", "", sql):
        return None, None, "the query has a colon of its own or a marker count that differs from its parameter mapping"
    note = "source_parameters: " + ", ".join(f"? {i} = {v.qname} ({v.value!r}, its design-time value; no task writes it)" for i, v in enumerate(vs))
    return sql, {f"p{i}": v.value for i, v in enumerate(vs)}, note


# ---------------------------------------------------------------- pivot

def pivot_flow(proj, pkg, e):
    """SQL source -> Pivot (output unconnected) -> one `pivot` asset reading the source query."""
    from .convert import env_conn, _ext
    comps = list(e.dataflow.components.values())
    pv = next((x for x in comps if x.cls == "Pivot"), None)
    if pv is None:
        return None, "no Pivot"
    src = next((x for x in comps if x.cls in ("OleDbSource", "AdoNetSource")), None)
    if len(comps) != 2 or src is None:
        return None, "the Pivot is not fed by one SQL source with nothing after it"
    cons = _consumers(e.dataflow)
    if any(o.ref in cons for o in pv.outputs):
        return None, "the Pivot's output feeds further components"
    sql = _source_sql(src)
    if sql is None or src.props.get("ParameterMapping"):
        return None, "the source table or query comes from a variable or has parameters"
    out = next(o for o in src.outputs if not o.is_error)
    if any(col.external and _ext(out, col.external) != col.name for col in out.columns):
        return None, "the source renames columns (the pivot reads the query's own column names)"
    lineage = {col.lineage: col.name for col in out.columns}
    usage = {}
    for col in pv.inputs[0].columns:
        usage.setdefault(int(col.props.get("PivotUsage", "0") or 0), []).append(lineage.get(col.upstream, col.name))
    if usage.get(0):
        return None, f"pass-through columns {usage[0]} (the pivot component keeps set keys and pivoted values only)"
    if len(usage.get(2, [])) != 1 or len(usage.get(3, [])) != 1 or not usage.get(1):
        return None, "not one pivot key, one pivot value and at least one set key column"
    po = next(o for o in pv.outputs if not o.is_error)
    keys, names = [], []
    for col in po.columns:
        kv = col.props.get("PivotKeyValue")
        if kv is None:
            src_ref = col.props.get("SourceColumn", "").strip()
            src_ref = src_ref[2:-1] if src_ref.startswith("#{") else src_ref
            if lineage.get(src_ref, col.name) != col.name:
                return None, f"set key output {col.name} is renamed"
            continue
        keys.append(kv)
        names.append(col.name)
    if not keys:
        return None, "no pivoted output column names a PivotKeyValue"
    pattern = _naming(keys, names)
    if pattern is None:
        return None, "the pivoted column names are not the pivot key values with one common prefix / suffix"
    if str(pv.props.get("PassThroughUnmatchedPivotKeys", "false")).lower() == "true":
        return None, "PassThroughUnmatchedPivotKeys is true (the pivot component can drop or fail on an unlisted key, not pass it through)"
    c = proj.conn(next(iter(src.connections.values()), ""), pkg)
    attrs = {"source": {"kind": "warehouse_query", "database_url_env_var": env_conn(c.name), "sql": sql},
             "index_columns": usage[1], "pivot_column": usage[2][0], "value_column": usage[3][0], "agg_func": "first",
             "pivot_values": keys, "on_unlisted": "fail", "on_duplicate": "fail"}
    if pattern != "$N":
        attrs["column_naming_pattern"] = pattern
    notes = ["runs on pivot (source query read on the source connection): pivot_values " + ", ".join(keys) + "; on_unlisted fail "
             "(PassThroughUnmatchedPivotKeys false); on_duplicate fail (SSIS rejects a repeated set key + pivot key)",
             "the pivoted rows are the asset's value (the Pivot's output is not connected in SSIS)"]
    return [Part("", "PivotComponent", attrs, terminal=True)], notes


def _naming(keys, names):
    for k, n in zip(keys, names):
        if k not in n:
            return None
    pre, suf = names[0].split(keys[0], 1)
    if all(n == pre + k + suf for k, n in zip(keys, names)):
        return pre + "$N" + suf
    return None


def _source_sql(src):
    pr = src.props
    mode = int(pr.get("AccessMode", "0") or 0)
    if src.cls == "AdoNetSource":
        return pr.get("SqlCommand", "") if mode == 2 else f"SELECT * FROM {pr.get('TableOrViewName', '').strip(chr(34))}"
    if mode == 0:
        return f"SELECT * FROM {pr.get('OpenRowset', '')}"
    if mode == 2:
        return pr.get("SqlCommand", "")
    return None


# ---------------------------------------------------------------- SCD wizard

def scd_flow(proj, pkg, e):
    """SQL source -> Slowly Changing Dimension -> the wizard's outputs (start / end date mode) -> one scd_type_2 asset (warehouse_merge)."""
    from .convert import env_conn, _ext, _table
    comps = list(e.dataflow.components.values())
    scd = next((x for x in comps if x.cls == "SCD"), None)
    if scd is None:
        return None, "no SCD"
    srcs = [x for x in comps if x.cls in ("OleDbSource", "AdoNetSource")]
    others = [x for x in comps if x is not scd and x not in srcs]
    if len(srcs) != 1 or any(x.cls not in ("OleDbDestination", "OleDbCommand", "DerivedColumn", "UnionAll") for x in others):
        return None, "not one SQL source feeding the SCD with only the wizard's destinations, OLE DB commands, derived columns and union after it"
    src = srcs[0]
    pr = scd.props
    if pr.get("EnableInferredMember", "false").lower() == "true":
        return None, "inferred member support"
    m = re.fullmatch(r"\s*\[?(\w+)\]?\s+IS\s+NULL\s*", pr.get("CurrentRowWhere", "") or "", re.I)
    if not m:
        return None, f"CurrentRowWhere {pr.get('CurrentRowWhere')!r} is not '<end date> IS NULL' (only the start / end date mode is mapped)"
    end_col = m.group(1)
    tm = re.search(r"\bFROM\s+((?:\[[^\]]+\]|\w+)(?:\.(?:\[[^\]]+\]|\w+))?)", pr.get("SqlCommand", ""), re.I)
    if not tm:
        return None, "the SCD's SqlCommand names no dimension table"
    schema, dim = _table(tm.group(1))
    groups = {1: [], 2: [], 3: [], 4: []}
    inp = scd.inputs[0]
    sout = next(o for o in src.outputs if not o.is_error)
    src_ext = {col.lineage: (_ext(sout, col.external) if col.external else col.name) for col in sout.columns}
    sel = []
    for col in inp.columns:
        dcol = _ext(inp, col.external) if col.external else col.name
        t = int(col.props.get("ColumnType", "0") or 0)
        if t in groups:
            groups[t].append(dcol)
        sel.append((src_ext.get(col.upstream, col.name), dcol))
    if not groups[1]:
        return None, "no business key column"
    cons = _consumers(e.dataflow)
    outs = {o.name.lower(): o for o in scd.outputs}
    if groups[4] and pr.get("FailOnFixedAttributeChange", "true").lower() != "true":
        return None, "fixed attribute changes are redirected (FailOnFixedAttributeChange false)"
    for nm in ("fixed attribute output", "inferred member updates output"):
        if nm in outs and outs[nm].ref in cons:
            return None, f"the {nm} is connected"
    dests = [x for x in others if x.cls == "OleDbDestination"]
    starts = set()
    for d in dests:
        _, dt = _table(d.props.get("OpenRowset", ""))
        if dt.lower() != dim.lower():
            return None, f"destination {d.name} writes {dt}, not the dimension {dim}"
        ext = {x["name"] for x in d.inputs[0].external} | {(_ext(d.inputs[0], c.external) if c.external else c.name) for c in d.inputs[0].columns}
        starts |= {x for x in ext if x not in {b for _, b in sel} and x.lower() != end_col.lower()}
    if len(starts) > 1:
        return None, f"more than one extra column is inserted ({sorted(starts)})"
    sc = proj.conn(next(iter(src.connections.values()), ""), pkg)
    ssql = _source_sql(src)
    if ssql is None or src.props.get("ParameterMapping"):
        return None, "the source table or query comes from a variable or has parameters"
    body = ssql if int(src.props.get("AccessMode", "0") or 0) == 2 else None
    cols = ", ".join(f"[{a}] AS [{b}]" if a != b else f"[{a}]" for a, b in sel)
    sql = f"SELECT {cols} FROM ({body}) AS q" if body else f"SELECT {cols} FROM {ssql[len('SELECT * FROM '):]}"
    attrs = {"mode": "warehouse_merge", "merge_syntax": "update",
             "source": {"kind": "warehouse_query", "database_url_env_var": env_conn(sc.name), "sql": sql},
             "target_table": f"{schema}.{dim}" if schema else dim, "business_key_columns": groups[1],
             "effective_from_column": next(iter(starts)) if starts else None, "effective_to_column": end_col, "is_current_column": None,
             "current_row_where": "{t}." + end_col + " IS NULL"}
    if groups[2]:
        attrs["type1_columns"] = groups[2]
        attrs["type1_update_scope"] = "all" if pr.get("UpdateChangingAttributeHistory", "false").lower() == "true" else "current"
    if groups[3]:
        attrs["type2_columns"] = groups[3]
    if groups[4]:
        attrs["fixed_columns"] = groups[4]
    if not (groups[2] or groups[3] or groups[4]):
        return None, "no changing, historical or fixed attribute"
    if sc.name != proj.conn(next(iter(scd.connections.values()), ""), pkg).name:
        return None, "the source and the dimension are on different connections (the merge runs in one database)"
    notes = [f"runs on scd_type_2 (warehouse_merge into {attrs['target_table']}): keys {groups[1]}, changing {groups[2]}, historical {groups[3]}, fixed {groups[4]}; "
             f"current row: {end_col} IS NULL; "
             + (f"new versions get {attrs['effective_from_column']} = CURRENT_TIMESTAMP (the wizard's derived column used System::StartTime) and "
                if starts else "end-date-only dimension (effective_from_column null, registry 0.10.235): ")
             + "expired rows get " + end_col + " = CURRENT_TIMESTAMP",
             "the wizard's downstream components (OLE DB commands, derived columns, destinations) are replaced by the component's UPDATE / INSERT statements; "
             "a row with both changing and historical changes also updates the changing columns of the row it expires"]
    return [Part("", "ScdType2Component", attrs, terminal=True)], notes


# ---------------------------------------------------------------- generic data flow on dataframe_transform_chain

CHAIN_KINDS = {"derived", "convert", "aggregate", "split", "multicast", "rowcount", "sort", "lookup"}
DEST_KINDS = {"sql_dest", "excel_dest"}


def chain_flow(proj, pkg, e):
    """One SQL source, single-input transforms the chain covers, SQL table / Excel sheet destinations -> dataframe_from_sql + dataframe_transform_chain
    (+ one dataframe_from_sql per lookup reference) + dataframe_to_table / dataframe_to_excel sinks. Derived Column, Data Conversion, Aggregate and
    Conditional Split conditions run the converter's translated expressions as callables in the generated package module."""
    from .convert import DataFlowGen, Stub, code_repr, env_conn, slug
    g = _gen(proj, pkg)
    try:
        specs, _ = DataFlowGen(g, e, e.dataflow).build()
    except Stub as s:
        return None, str(s)
    bad = [f"{s['name']} ({s['kind']})" for s in specs if s["kind"] not in CHAIN_KINDS | DEST_KINDS | {"sql_source"}]
    if bad:
        return None, f"{', '.join(bad)} have no chain step"
    srcs = [s for s in specs if s["kind"] == "sql_source"]
    if len(srcs) != 1:
        return None, "not exactly one SQL source"
    src = srcs[0]
    if src["mode"] not in ("table", "sql") or src.get("params"):
        return None, "the source table or query comes from a variable or has parameters"
    err = _split_err(e)
    if err:
        return None, err
    if any(s["kind"] == "sql_dest" and not s.get("table") for s in specs):
        return None, "a destination table comes from a variable"
    if any(s["kind"] == "lookup" and "?" in s["sql"] for s in specs):
        return None, "a lookup's reference query has parameters"
    from .convert import _norm, _reads_writes
    reads, _ = _reads_writes(e)
    counted = {_norm(s["variable"]) for s in specs if s["kind"] == "rowcount"}
    if counted & {_norm(r) for r in reads}:
        return None, "an expression in the flow reads a variable a Row Count in the same flow sets"
    consumer = {}
    for s in specs:
        for i in s.get("inputs", []):
            consumer[tuple(i["from"])] = s
    task = e.name
    code, parts, notes = [], [], []
    outputs, branches, sinks, refs = {}, {}, [], {}
    n = [0]

    def fn_name(label):
        n[0] += 1
        return f"_cx_{slug(task)[:30]}_{n[0]}_{slug(label)[:30]}"

    def callable_ref(fn):
        return f"@PKG@.defs.@SLUG@.package:{fn}"

    def uniq(comp, port):
        return f"{comp}: {port}"

    pending = []

    def walk(stream, steps):
        while True:
            c = consumer.get(stream)
            if c is None:
                return
            k = c["kind"]
            if k in DEST_KINDS:
                oname = uniq(c["name"], "rows")
                sel = {"type": "select", "name": f"{c['name']} input columns", "columns": [a for a, _ in c["map"]], "output_as": oname}
                ren = {a: b for a, b in c["map"] if a != b}
                if ren:
                    sel["rename"] = ren
                steps.append(sel)
                outputs[oname] = f"__{slug(c['name'])}_rows"
                sinks.append((c, oname))
                return
            spec = {kk: v for kk, v in c.items() if kk != "inputs"}
            if k in ("derived", "convert", "aggregate"):
                fn = fn_name(c["name"])
                code.append(f"def {fn}(df):\n    \"\"\"{c['name']} ({k}) for dataframe_transform_chain: the translated SSIS component on the chain's frame.\"\"\"\n"
                            f"    return chain_frame(_chain_ctx(), {task!r}, {code_repr(spec)}, df)\n")
                steps.append({"type": "derived_column", "name": c["name"], "callable": callable_ref(fn)})
                stream = (c["name"], c["output"])
            elif k == "rowcount":
                steps.append({"type": "row_count", "name": c["name"], "variable": c["variable"].split("::")[-1]})
                stream = (c["name"], c["output"])
            elif k == "sort":
                keys = sorted(c["keys"], key=lambda x: x[2])
                st = {"type": "sort", "name": c["name"], "by": [x[0] for x in keys], "ascending": [x[1] for x in keys], "na_position": "first"}
                if c.get("dedupe"):
                    st["drop_duplicates"] = True
                steps.append(st)
                if c.get("columns"):
                    steps.append({"type": "select", "name": f"{c['name']} output columns", "columns": list(c["columns"])})
                stream = (c["name"], c["output"])
            elif k == "lookup":
                alias = c["name"]
                refs[alias] = f"__{slug(c['name'])}_ref"
                parts.append(Part(refs[alias], "DataframeFromSqlComponent", {"query": c["sql"], "database_url_env_var": env_conn(c["conn"]),
                                                                           "column_lineage": _cols([b for _, b in c["joins"]] + [r for r, _ in c["copies"]])}))
                st = {"type": "lookup", "name": c["name"], "reference": alias, "left_on": [a for a, _ in c["joins"]], "right_on": [b for _, b in c["joins"]],
                      "columns": [r for r, _ in c["copies"]], "multiple_match": "first"}
                ren = {r: o for r, o in c["copies"] if r != o}
                if ren:
                    st["rename"] = ren
                mode = {"nomatch": "output", "ignore": "ignore", "fail": "fail"}[c["no_match"]]
                st["no_match"] = mode
                if mode == "output":
                    nm = uniq(c["name"], c.get("nomatch_output") or "no match")
                    st["no_match_output"] = nm
                    if c.get("nomatch_output"):
                        pending.append((nm, (c["name"], c["nomatch_output"])))
                steps.append(st)
                stream = (c["name"], c["match_output"])
            elif k == "split":
                cases = []
                for cond in c["conditions"]:
                    fn = fn_name(f"{c['name']} {cond['name']}")
                    code.append(f"def {fn}(df):\n    \"\"\"{c['name']}: the condition of output {cond['name']!r} (a NULL result fails, as in SSIS).\"\"\"\n"
                                f"    return chain_mask(_chain_ctx(), {task!r}, {c['name']!r}, {cond['name']!r}, {cond['fn'].src}, df)\n")
                    cases.append({"output": uniq(c["name"], cond["name"]), "callable": callable_ref(fn)})
                    pending.append((uniq(c["name"], cond["name"]), (c["name"], cond["name"])))
                steps.append({"type": "conditional_split", "name": c["name"], "cases": cases, "default_output": uniq(c["name"], c["default"])})
                pending.append((uniq(c["name"], c["default"]), (c["name"], c["default"])))
                return
            elif k == "multicast":
                names = [uniq(c["name"], o) for o in c["outputs"]]
                steps.append({"type": "multicast", "name": c["name"], "outputs": names})
                pending.extend((uniq(c["name"], o), (c["name"], o)) for o in c["outputs"])
                return

    srcx = f"__{slug(src['name'])}"
    main = [{"type": "select", "name": f"{src['name']} columns", "columns": [a for a, _, *_ in src["columns"]]}]
    ren = {a: b for a, b, *_ in src["columns"] if a != b}
    if ren:
        main[0]["rename"] = ren
    walk((src["name"], src["output"]), main)
    while pending:
        name, stream = pending.pop(0)
        steps = []
        walk(stream, steps)
        if steps:
            branches[name] = steps
    query = f"SELECT * FROM {src['table']}" if src["mode"] == "table" else src["sql"]
    parts.insert(0, Part(srcx, "DataframeFromSqlComponent", {"query": query, "database_url_env_var": env_conn(src["conn"]),
                                                          "column_lineage": _cols([a for a, _, *_ in src["columns"]])}))
    direct = (len(specs) == 2 and specs[1]["kind"] == "excel_dest" and not ren and all(a == b for a, b in specs[1]["map"]) and src["mode"] == "sql")
    if direct:
        d = specs[1]
        parts.append(_excel_sink(proj, pkg, d, "", srcx, [a for a, _ in d["map"]]))
        notes.append(f"runs on dataframe_from_sql ({src['name']}) and dataframe_to_excel ({d['name']}, if_sheet_exists append: rows go under the sheet's last row)")
        return parts, notes
    chain = {"upstream_asset_key": "@K@" + srcx, "steps": main}
    if branches:
        chain["branches"] = branches
    if outputs:
        chain["outputs"] = {k: "@K@" + v for k, v in outputs.items()}
    if refs:
        chain["reference_asset_keys"] = {k: "@K@" + v for k, v in refs.items()}
    parts.insert(1, Part("", "DataframeTransformChainComponent", chain, reads=[srcx] + list(refs.values()), extra=list(outputs.values()),
                         terminal=not sinks))
    for d, oname in sinks:
        if d["kind"] == "excel_dest":
            parts.append(_excel_sink(proj, pkg, d, f"__{slug(d['name'])}", outputs[oname], None))
        else:
            from .convert import _table
            schema, table = _table(d["table"])
            a = {"upstream_asset_key": "@K@" + outputs[oname], "table": table, "database_url_env_var": env_conn(d["conn"]), "if_exists": "append"}
            if schema:
                a["schema"] = schema
            parts.append(Part(f"__{slug(d['name'])}", "DataframeToTableComponent", a, reads=[outputs[oname]], terminal=True))
    kinds = sorted({s["kind"] for s in specs if s["kind"] in CHAIN_KINDS})
    notes.append(f"runs on dataframe_from_sql ({src['name']}) -> dataframe_transform_chain ({', '.join(kinds) or 'column selection'}) -> "
                 + ", ".join(f"{'dataframe_to_excel' if d['kind'] == 'excel_dest' else 'dataframe_to_table'} ({d['name']})" for d, _ in sinks))
    if code:
        notes.append("Derived Column / Data Conversion / Aggregate and the split conditions are the converter's translated expressions, called from the chain "
                     "(`" + "`, `".join(re.findall(r"def (\w+)\(", "".join(code))) + "` in package.py)")
    if any(s["kind"] == "lookup" for s in specs):
        notes.append("lookups match on the reference query's rows read once per run (first row per key; a NULL key matches a NULL reference key, which SSIS never matches)")
    if any(s["kind"] == "rowcount" for s in specs):
        notes.append("Row Count: the count is the chain's metadata row_count/<variable>, not an SSIS variable")
    if any(s["kind"] == "split" for s in specs):
        notes.append("split conditions are evaluated on every row (a NULL result fails even for a row an earlier condition took)")
    notes.append("each destination is its own asset written after the chain; rows are appended with pandas to_sql (no fast load)")
    parts[1].code = "\n".join(code)
    return parts, notes


def _cols(names) -> dict:
    """dataframe_from_sql column_lineage {column: [column]}: also the columns of the empty frame its dry run returns, so the chain's steps find them."""
    return {n: [n] for n in dict.fromkeys(names)}


def _split_err(e) -> str:
    """A connected error output (other than a Lookup's) is a redirect the components do not reproduce."""
    cons = _consumers(e.dataflow)
    for c in e.dataflow.components.values():
        for o in c.outputs:
            if o.is_error and o.ref in cons and c.cls != "Lookup":
                return f"{c.name}: error output {o.name!r} is connected (rows that fail a conversion are redirected in SSIS)"
    return ""


def _excel_sink(proj, pkg, d, suffix, upstream, columns):
    c = proj.conn(d["conn"], pkg)
    a = {"upstream_asset_key": "@K@" + upstream, "file_path": path_tpl(c), "sheet_name": d["sheet"].rstrip("$").strip("'[]"), "if_sheet_exists": "append"}
    if columns:
        a["columns"] = columns
    return Part(suffix, "DataframeToExcelComponent", a, reads=[upstream], terminal=True)


# ---------------------------------------------------------------- SQL lookup on the lookup component

def lookup_flow(proj, pkg, e):
    """SQL source -> Lookup (SQL reference query) -> SQL destinations taking the columns as they are -> one `lookup` asset (+ no-match asset) and sinks."""
    from .convert import DataFlowGen, Stub, env_conn, slug, _table
    g = _gen(proj, pkg)
    try:
        specs, _ = DataFlowGen(g, e, e.dataflow).build()
    except Stub as s:
        return None, str(s)
    kinds = [s["kind"] for s in specs]
    if kinds[:2] != ["sql_source", "lookup"] or any(k != "sql_dest" for k in kinds[2:]) or len(kinds) < 3:
        return None, "not a SQL source -> Lookup -> SQL destination(s) flow"
    src, lk = specs[0], specs[1]
    if src["mode"] != "sql" or src.get("params") or any(a != b for a, b, *_ in src["columns"]) or "?" in lk["sql"]:
        return None, "the source is not a plain query returning its own column names, or the reference query has parameters"
    if _split_err(e):
        return None, _split_err(e)
    cols = [b for _, b, *_ in src["columns"]]
    by_in = {tuple(s["inputs"][0]["from"]): s for s in specs[2:]}
    match_dest = by_in.get((lk["name"], lk["match_output"]))
    nm_dest = by_in.get((lk["name"], lk.get("nomatch_output"))) if lk.get("nomatch_output") else None
    if match_dest is None or len(by_in) != len(specs) - 2:
        return None, "the lookup's match output does not feed a destination"
    want = {"match": cols + [o for _, o in lk["copies"]], "nomatch": cols}
    for d, k in ((match_dest, "match"), (nm_dest, "nomatch")):
        if d is not None and (any(a != b for a, b in d["map"]) or sorted(a for a, _ in d["map"]) != sorted(want[k]) or not d.get("table")):
            return None, f"destination {d['name']} renames or drops columns (the lookup component's frame is written as it is)"
    mode = {"nomatch": "output", "ignore": "ignore", "fail": "fail"}[lk["no_match"]]
    attrs = {"source": {"kind": "warehouse_query", "database_url_env_var": env_conn(src["conn"]), "sql": src["sql"]},
             "reference_query": lk["sql"], "database_url_env_var": env_conn(lk["conn"]),
             "left_on": [a for a, _ in lk["joins"]], "right_on": [b for _, b in lk["joins"]], "columns_to_add": [r for r, _ in lk["copies"]],
             "multiple_match": "first", "no_match": mode}
    ren = {r: o for r, o in lk["copies"] if r != o}
    if ren:
        attrs["rename"] = ren
    parts = []
    extra = []
    if mode == "output":
        attrs["no_match_asset_name"] = "@K@__no_match"
        extra = ["__no_match"]
    parts.append(Part("", "LookupComponent", attrs, extra=extra, terminal=False))
    for d, up in ((match_dest, ""), (nm_dest, "__no_match")):
        if d is None:
            continue
        schema, table = _table(d["table"])
        a = {"upstream_asset_key": "@K@" + up, "table": table, "database_url_env_var": env_conn(d["conn"]), "if_exists": "append",
             "match_table_columns": True}
        if schema:
            a["schema"] = schema
        parts.append(Part(f"__{slug(d['name'])}", "DataframeToTableComponent", a, reads=[up], terminal=True))
    notes = [f"runs on lookup (source query and reference query read once per run; no_match {mode}"
             + (f", unmatched rows are the asset `<task>__no_match`" if mode == "output" else "") + ") and dataframe_to_table for "
             + ", ".join(d["name"] for d in (match_dest, nm_dest) if d),
             "first reference row per key"]
    return parts, notes
