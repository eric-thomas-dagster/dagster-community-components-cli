"""Data Collector pipelines as one `polars_pipeline` (opt-in: `convert --dataframe-route`).

Only a linear pipeline whose every stage the component can express: a raw-data or Directory origin with a header, processors that `components_plan.stage_ops` maps (Field Remover,
Field Renamer, basic Field Type Converter, Dedup, replace-if-null, Expression Evaluator whose expressions translate column-wise), and a Local FS destination in CSV, JSON or Parquet. Anything else raises `Gap` and the pipeline stays a record
graph. Unlike the record graph this has NOT been compared with a real Data Collector: error records, header attributes and record order are not reproduced.
Delimited files are read and written by polars: a row shorter than the header gives nulls instead of missing fields, a longer one fails the asset, a byte-order mark is
dropped, and quoting, line ends and number text are polars' own (each is a note on the pipeline).
"""

import yaml

from .components_plan import stage_ops
from .el import ATTR_PREFIX
from .model import Pipeline, slug


class Gap(Exception):
    pass


def build(p: Pipeline, consts: dict) -> dict:
    """{"name": asset, "yamls": [text, ...], "notes": [...]} or raise Gap."""
    order = p.topo()
    if any(s.events or len(s.outputs) > 1 or len(s.inputs) > 1 for s in order):
        raise Gap("event lanes or branching")
    origins = [s for s in order if s.role == "origin"]
    if len(origins) != 1 or order[0] is not origins[0]:
        raise Gap("needs exactly one origin")
    o, notes = origins[0], []
    if "${" in str(o.conf):
        raise Gap(f"{o.instance}: expression in the origin's settings")
    if o.cls == "RawDataDSource":
        fmt = o.conf.get("dataFormat") or "JSON"
        if fmt not in ("JSON", "DELIMITED"):
            raise Gap(f"raw data format {fmt}")
        if fmt == "DELIMITED" and (o.conf.get("csvHeader") or "NO_HEADER") != "WITH_HEADER":
            raise Gap("delimited data without a header row (StreamSets names the fields 0, 1, ...)")
        src = {"kind": "inline", "text": str(o.conf.get("rawData") or ""), "format": "ndjson" if fmt == "JSON" else "csv"}
    elif o.cls == "SpoolDirDSource":
        c = o.conf
        fmt = c.get("conf.dataFormat") or c.get("dataFormat") or "DELIMITED"
        header = (c.get("conf.dataFormatConfig.csvHeader") or c.get("csvHeader") or "NO_HEADER") == "WITH_HEADER"
        if fmt not in ("DELIMITED", "JSON") or (fmt == "DELIMITED" and not header) or (c.get("conf.pathMatcherMode") or "GLOB") != "GLOB":
            raise Gap(f"Directory origin with format {fmt}{' and no header row' if fmt == 'DELIMITED' and not header else ''}")
        src = {"kind": "file", "path": f"{str(c.get('conf.spoolDir')).rstrip('/')}/{c.get('conf.filePattern') or '*'}", "format": "ndjson" if fmt == "JSON" else "csv"}
        notes.append("a Directory origin keeps its place between runs; this reads every matching file on every run")
    else:
        raise Gap(f"origin {o.cls}")
    if src["format"] == "csv":
        notes.append("delimited data is read by polars: a row shorter than the header gives nulls (StreamSets leaves the fields missing), a longer one fails the asset (an error record there), "
                     "and a byte-order mark is dropped (it stays in the first field's name there)")
    ops, attrs = [], set()
    dests = [s for s in order if s.role == "destination"]
    if len(dests) != 1 or dests[0].cls not in ("LocalFileSystemDTarget", "JdbcDTarget") or order[-1] is not dests[0]:
        raise Gap("needs one Local FS or JDBC Producer destination at the end")
    for s in order[1:-1]:
        if s.role != "processor":
            raise Gap(f"{s.instance}: {s.cls}")
        o2, why = stage_ops(s, consts, attrs)
        if why or not o2:
            raise Gap(f"{s.instance}: {why or 'no op'}")
        if any(x["op"] == "route" for x in o2):
            raise Gap(f"{s.instance}: a Stream Selector fans out; this route builds one linear step")
        ops += o2
    if attrs:                                                    # header attributes were carried as columns; no destination here reads them, so drop them before the sink
        ops.append({"op": "drop", "columns": [ATTR_PREFIX + a for a in sorted(attrs)]})
        notes.append(f"header attribute(s) {sorted(attrs)} were carried as {ATTR_PREFIX}* columns and dropped before the sink")
    d = dests[0].conf
    if dests[0].cls == "JdbcDTarget":
        return _jdbc_destination(p, dests[0], src, ops, notes)
    fmt = d.get("configs.dataFormat")
    if "${" in str(d.get("configs.dirPathTemplate")) or (d.get("configs.compression") or "NONE") != "NONE":
        raise Gap("destination path template or compression")
    kind = {"JSON": "ndjson", "DELIMITED": "csv"}.get(fmt)
    if kind is None:
        raise Gap(f"destination format {fmt}")
    if kind == "csv" and ((d.get("csvFileFormat") or "CSV") != "CSV" or (d.get("csvHeader") or "NO_HEADER") != "WITH_HEADER"):
        raise Gap("destination CSV without header or with another delimiter")
    name = "df_" + slug(p.title)
    path = f"{str(d['configs.dirPathTemplate']).rstrip('/')}/{d.get('configs.uniquePrefix') or 'sdc'}.{'jsonl' if kind == 'ndjson' else kind}"
    attrs = {"asset_name": name, "group_name": "streamsets", "steps": [{"id": "main", "source": src, "operations": ops}], "primary_step": "main"}
    docs = []
    if kind == "csv":
        notes.append("the CSV is written by polars: LF line ends, its own quoting and number text (StreamSets writes CRLF, quotes a few more values and writes 1.0E10)")
        docs.append({"type": "dagster_community_components.PolarsPipelineComponent", "attributes": {**attrs, "sinks": [{"from": "main", "kind": "csv", "path": path}]}})
    else:                                                        # polars sinks write csv/parquet/avro; JSON Lines goes through dataframe_to_json
        docs.append({"type": "dagster_community_components.PolarsPipelineComponent", "attributes": {**attrs, "asset_name": name + "_frame", "output_type": "pandas"}})
        docs.append({"type": "dagster_community_components.DataframeToJsonComponent", "attributes": {"asset_name": name, "upstream_asset_key": name + "_frame", "file_path": path, "lines": True, "group_name": "streamsets"}})
    notes += ["not compared with a real Data Collector: error records, record header attributes and output file rolling are not reproduced; one file per run"]
    return {"name": name, "yamls": [yaml.safe_dump(d, sort_keys=False, width=140) for d in docs], "notes": notes}


def _jdbc_destination(p: Pipeline, dest, src: dict, ops: list, notes: list) -> dict:
    """JDBC Producer (INSERT) as `dataframe_to_table` with `match_table_columns: true` (registry 0.10.206): a DataFrame column with no column in the destination table
    is dropped and logged, as the JDBC Producer does with a field that has no column. The connection is an environment variable holding a SQLAlchemy URL (the
    stage's JDBC URL, user and password are not copied). A table that does not exist yet is created by the component, where the JDBC Producer fails."""
    c = dest.conf
    pick = lambda k: c.get(k) if c.get(k) is not None else c.get(f"conf.{k}")           # noqa: E731
    table = pick("tableNameTemplate")
    if (pick("changeLogFormat") or "NONE") != "NONE" or (pick("defaultOperation") or "INSERT") != "INSERT":
        raise Gap(f"{dest.instance}: change-log format or a default operation other than INSERT")
    if not isinstance(table, str) or not table or "${" in table:
        raise Gap(f"{dest.instance}: table name template is an expression")
    if any(r.get("columnName") for r in (pick("columnNames") or []) if isinstance(r, dict)) or c.get("fieldToColumnMapping"):
        raise Gap(f"{dest.instance}: explicit field-to-column mappings")
    schema, _, tbl = table.rpartition(".")
    name = "df_" + slug(p.title)
    env = "SDC_JDBC_URL_" + slug(dest.instance).upper()
    base = {"steps": [{"id": "main", "source": src, "operations": ops}], "primary_step": "main", "group_name": "streamsets"}
    docs = [{"type": "dagster_community_components.PolarsPipelineComponent", "attributes": {"asset_name": name + "_frame", **base, "output_type": "pandas"}},
            {"type": "dagster_community_components.DataframeToTableComponent",
             "attributes": {"asset_name": name, "upstream_asset_key": name + "_frame", "table": tbl, **({"schema_name": schema} if schema else {}), "database_url_env_var": env,
                            "if_exists": "append", "match_table_columns": True, "group_name": "streamsets"}}]
    notes += [f"{dest.instance}: set {env} to a SQLAlchemy URL for the database (the JDBC URL, user and password were not copied); frame columns with no column in the table are dropped and logged, "
              "as the JDBC Producer drops fields with no column; a table that does not exist yet is created, where the JDBC Producer would fail",
              "not compared with a real Data Collector: error records, record header attributes and batch commits are not reproduced"]
    return {"name": name, "yamls": [yaml.safe_dump(d, sort_keys=False, width=140) for d in docs], "notes": notes}
