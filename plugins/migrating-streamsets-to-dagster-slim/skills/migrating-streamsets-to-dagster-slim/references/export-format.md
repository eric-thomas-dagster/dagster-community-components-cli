# Reading a pipeline export

Verified against 221 public Data Collector exports (created 2015 to 2024) and a Data Collector 6.4.1 trial export. Read the JSON with `python -c "import json; ..."` or `jq`; never execute anything from it.

## Contents

- [The envelope](#the-envelope)
- [Stages and lanes](#stages-and-lanes)
- [Pipeline settings](#pipeline-settings)
- [Property names by generation](#property-names-by-generation)
- [Secrets and parameters](#secrets-and-parameters)
- [Environment variable names](#environment-variable-names)
- [A quick listing](#a-quick-listing)

## The envelope

A Data Collector export is one JSON object; the pipeline is under `pipelineConfig` (older exports, and the `pipeline.json` files from an engine's data folder, put it at the top level; there the title can be missing: use `info.title`, then `info.name`). A folder copied from an engine also holds `info.json`, `uiinfo.json` and `offset.json`: only `pipeline.json` is the pipeline. A Control Hub export is a `.zip` of such files (with or without library definitions; both read the same). The Python SDK's `export_pipelines()` gives the same shape.

| Key | Meaning |
|---|---|
| `pipelineConfig.title`, `pipelineId`, `description` | Name, id (`<slug><uuid>`), description |
| `pipelineConfig.configuration[]` | Pipeline settings as `{name, value}` pairs (below) |
| `pipelineConfig.stages[]` | The stages, each `{instanceName, stageName, library, configuration[], services[], inputLanes, outputLanes, eventLanes, uiInfo}` |
| `pipelineConfig.errorStage`, `startEventStages`, `stopEventStages` | The error destination and the start and stop event stages as stage objects |
| `pipelineConfig.metadata.labels` | Labels |
| `pipelineConfig.info.creator`, `lastModifier` | Creator (owners, when an email address) |
| `libraryDefinitions` (optional) | Stage definitions; ignore |

## Stages and lanes

- **Class**: the last `_`-separated segment of `stageName` (`com_streamsets_pipeline_stage_origin_jdbc_table_TableJdbcDSource` is `TableJdbcDSource`). The library (`streamsets-datacollector-jdbc-lib`) tells you the stage family; Transformer stages come from `streamsets-spark-*` / `streamsets-transformer-*` libraries.
- **Role**: an origin has no `inputLanes`; a destination (`...DTarget`) has no `outputLanes`; an executor (`...DExecutor`) acts once per record it receives (usually events); the rest are processors.
- **Lanes**: a stage reads every lane in its `inputLanes` and writes to its `outputLanes`. A Stream Selector writes each record to every lane whose predicate is true (`lanePredicates: [{outputLane, predicate}]`; `default` takes records no other predicate matched). Two stages that read the same lane each get every record.
- **Event lanes**: `eventLanes` carry event records the stage emits: the S3 origin's `new-file` and `finished-file`, a batch origin's `no-more-data`, a destination's file-closed events, a script's `sdc.toEvent`. Event records have header attributes `sdc.event.type`, `sdc.event.version`, `sdc.event.creation_timestamp` and fields such as `filepath`, `record-count`, `error-count`, `table`.
- **Configuration**: `configuration[]` holds `{name, value}` pairs; data format settings sit in `services[].configuration` (`dataFormat`, `dataFormatConfig.*`). Keep only the selected format's settings in the spec: exports carry every format's defaults.
- **Per-stage error handling**: `stageOnRecordError` (`TO_ERROR` default, `DISCARD`, `STOP_PIPELINE`), `stageRecordPreconditions` (list of EL booleans; a record that fails one is handled by On Record Error), `stageRequiredFields` (field paths that must exist).
- **Values in `${...}`** are EL: runtime parameters (`${mysql_hostname}`), functions, time units (`${10 * SECONDS}`). See el-and-scripting.md.

## Pipeline settings

From `pipelineConfig.configuration[]`:

| Name | Meaning |
|---|---|
| `executionMode` | `STANDALONE` (Data Collector), `CLUSTER_*` (old cluster modes), `BATCH` / `STREAMING` (Transformer) |
| `constants` | Runtime parameters: `[{key, value}]` |
| `badRecordsHandling` | The error destination's stage class (`...ToErrorNullDTarget::1` = Discard; `...ToErrorKafkaDTarget`, `...ToErrorSdcRpcDTarget`, a file or Elasticsearch error target, ...). Only a non-Discard one is a stage to port |
| `errorRecordPolicy` | `ORIGINAL_RECORD` or `STAGE_RECORD`: which form of the record reaches the error destination |
| `statsAggregatorStage` | Where a cluster or Control Hub job sends its metrics; not behaviour |
| `startEventStage`, `stopEventStage` | Stage classes run at pipeline start and stop (Null = none); a real one is a step to account for (`start_event`, `stop_event`) |
| `shouldRetry`, `retryAttempts` | Retry Pipeline on Error; `-1` means forever |
| `memoryLimit`, `rateLimit`, `maxRunners` | Engine tuning; not behaviour |
| `notifyOnStates`, `emailIDs`, `webhookConfigs` | Notifications: Dagster+ alert policies or `event_automation` actions |

## Property names by generation

Data Collector 6.x moved many properties. Read both forms; the first that exists wins.

| Setting | Older (3.x) | 6.x |
|---|---|---|
| JDBC connection string, user, password | `hikariConfigBean.connectionString`, `.username`, `.password` | `hikariConfigBean.connection.connectionString`, `.connection.username`, `.connection.password` |
| JDBC destination, lookup, executor settings | `jdbcTargetConfigBean.*`, `jdbcLookupProcessorConfigBean.*`, `config.*` | same prefixes, with the connection moved as above |
| Multitable origin tables | `tableJdbcConfigBean.tableConfigs` (`tablePattern`, `schema`, `offsetColumns`, `partitioningMode`, `enableNonIncremental`) | `tableJdbcConfigBean.tableConfigs` |
| S3 credentials and endpoint | `s3ConfigBean.s3Config.awsConfig.*` | `s3ConfigBean.s3Config.connection.awsConfig.*`, endpoint `...connection.awsRegionConfig.nonRegionalEndpoint` |
| S3 bucket, prefix, pattern | `s3ConfigBean.s3Config.bucket`, `.commonPrefix`, `s3ConfigBean.s3FileConfig.prefixPattern` | same |
| Databricks Delta Lake | `config.destinationConfig.connectionString`, `.password`, `.table` | `config.destinationConfig.connection.*` |
| Base64 | `fieldPath` | `fieldsToEncode` / `fieldsToDecode` |
| Field Hasher | `fieldHasherConfigs` | `hasherConfig.*` |
| Field Replacer | `fieldsToReplaceIfNull` (Field Value Replacer) | `conf.rules` (Field Replacer) |
| Log parser | `logFormat`, `grokPatternDefinition` | `logParserServiceConfig.*`, `grokPatternList` |

## Secrets and parameters

A name is credential-looking when it matches the `SECRET` expression in [the listing script](#a-quick-listing) (`passw`, `pwd`, `pw`, `secret`, `token`, `user`, `con_string`, `key` at the end, ...). A name is not enough: **a parameter is also secret when any stage's password, user or connection-string setting refers to it**, whatever it is called.

- **Runtime parameters** (`constants`): a credential-looking key is a secret. Never copy its value, even when it looks like a placeholder (`mysql_userpwd_value`): customer exports hold real passwords there.
- **Stage properties**: a credential-looking property whose value is a literal (not `${...}`) is a secret literal. Never copy it.
- **Connection strings** may embed credentials (`jdbc:mysql://user:pass@host/db`, `mongodb://user:pass@...`): treat the whole string as a secret.
- A value that is only a parameter reference (`${mysql_userpwd}`) is not itself secret; it points at the parameter.

In the spec, write secrets as `<removed: secret>` with the environment variable name that will carry them.

## Environment variable names

Use these names so one environment serves the rewrite, the cutover checklist and any other migrated pipeline. `<STAGE>` is the stage instance name upper-cased with every non-alphanumeric character as `_` (`JDBCProducer_01` -> `JDBCPRODUCER_01`); `<NAME>` is the parameter key as written.

| Name | Holds |
|---|---|
| `SDC_SECRET_<NAME>` | A credential-looking runtime parameter |
| `SDC_PARAM_<NAME>` | Overrides a plain runtime parameter (else the exported default). A launchpad `dg.Config` field may override it again per run |
| `SDC_SECRET_<STAGE>_<FIELD>` | A credential literal removed from a stage property (`_PASSWORD`, `_KEY` and `_SECRET` for S3, `_TOKEN`, `_API_KEY`, `_USERNAME`, `_CONNECTION_STRING`) |
| `SDC_SQLALCHEMY_URL_<STAGE>` | A full SQLAlchemy URL for one JDBC, Snowflake or Databricks stage, replacing the URL derived from the stage's JDBC URL and credentials |
| `SDC_CONN_<KEY>_URL` | A full SQLAlchemy URL for every stage on one shared connection (`<KEY>` = the pool / connection name); wins over the derived URL, and `SDC_SQLALCHEMY_URL_<STAGE>` wins over it |
| `SDC_CONN_<KEY>_ACCESS_KEY`, `_SECRET_KEY`, `_ENDPOINT_URL` | S3 credentials and endpoint shared by every S3 stage on one connection |
| `SDC_DATABRICKS_HOST_<STAGE>`, `SDC_DATABRICKS_WAREHOUSE_<STAGE>` | Databricks host and SQL warehouse id for a Delta Lake destination on `dataframe_to_databricks` (token: `SDC_SECRET_<STAGE>_TOKEN`) |
| `SDC_ES_URL` | The Elasticsearch HTTP endpoint (the transport-protocol stage used port 9300) |
| `SDC_SNOWFLAKE_ACCOUNT_<STAGE>`, `SDC_SNOWFLAKE_USER_<STAGE>` | Snowflake account and user for a destination on `dataframe_to_snowflake` (password: `SDC_SECRET_<STAGE>_PASSWORD`) |
| `SDC_GEOIP_DB` | Path of the MaxMind GeoIP2 City database when the Geolocation stage's path does not exist where the code runs |

Deriving a SQLAlchemy URL from a JDBC URL works for `jdbc:mysql:` and `jdbc:mariadb:` (`mysql+pymysql://`), `jdbc:postgresql:` (`postgresql+psycopg2://`) and `jdbc:redshift:` (`redshift+psycopg2://`); user and password come from the stage's credential parameters. For any other driver, require `SDC_SQLALCHEMY_URL_<STAGE>` and say so. List every name in `.env.example` (names only) and in the cutover checklist.

## A quick listing

To start a spec, list stages, lanes and settings. Settings that are off or empty are named too, because an absent or false one often matters (`isIncrementalMode`, `resetOffset`, `csvAllowExtraColumns`); the other data formats' defaults are left out:

```bash
python - "<export>.json" <<'EOF'
import json, re, sys
SECRET = re.compile(r"passw|pwd|secret|token|api_?key|accesskey|privatekey|credential|keystore|passphrase|sas|authorization|conn?(ection)?_?str|(^|[_.])(pw|key|user|username)([_.]|$)", re.I)
PLAIN = re.compile(r"(type|algorithm|path|file)$", re.I)
INLINE = re.compile(r"(://)[^/@\s\"]+@|((?:password|pwd|user|username)=)[^&;\s\"]+", re.I)
FORMATS = {"DELIMITED": "csv", "JSON": "json", "TEXT": "text", "SDC_JSON": "sdc", "XML": "xml", "LOG": "log", "AVRO": "avro", "PROTOBUF": "protobuf", "DATAGRAM": "datagram", "NETFLOW": "netflow", "EXCEL": "excel", "WHOLE_FILE": "wholeFile", "BINARY": "binary"}
d = json.load(open(sys.argv[1], encoding="utf-8"))
pc = d.get("pipelineConfig", d)
conf = {c["name"]: c.get("value") for c in pc["configuration"]}
info = pc.get("info") or {}
def secret(name):
    return bool(SECRET.search(name)) and not PLAIN.search(name)
def settings(s):
    return s["configuration"] + [c for sv in s.get("services") or [] for c in sv.get("configuration", [])]
def clean(name, v):
    if isinstance(v, str):
        if secret(name) and v and not re.fullmatch(r"\s*\$\{[^}]*\}\s*", v):
            return "<removed: secret>"
        return INLINE.sub(lambda m: (m[1] or m[2]) + "<removed>" + ("@" if m[1] else ""), v)
    if isinstance(v, dict):
        return {k: clean("" if k == "key" else str(v.get("key")) if k == "value" and "key" in v else k, x) for k, x in v.items()}
    return [clean(name, x) for x in v] if isinstance(v, list) else v
stages = pc["stages"] + [s for s in [pc.get("errorStage")] if s]
used = " ".join(c["value"] for s in stages for c in settings(s) if isinstance(c.get("value"), str) and secret(c["name"].rsplit(".", 1)[-1]) and "://" not in c["value"])
print(pc.get("title") or info.get("title") or info.get("name"), pc.get("pipelineId") or info.get("pipelineId"), conf.get("executionMode"), "retry:", conf.get("shouldRetry"), conf.get("retryAttempts"))
print("error:", conf.get("badRecordsHandling"), conf.get("errorRecordPolicy"))
for c in conf.get("constants") or []:
    print("param:", c["key"], "(secret)" if secret(c["key"]) or re.search(r"\b%s\b" % re.escape(c["key"]), used) else "")
for s in stages:
    print("---", s["instanceName"], s["stageName"].rsplit("_", 1)[-1], "in", s["inputLanes"], "out", s["outputLanes"], "events", s.get("eventLanes") or [])
    chosen = {FORMATS.get(str(c.get("value"))) for c in settings(s) if c["name"].endswith("dataFormat")}
    off = []
    for c in settings(s):
        last, v = c["name"].rsplit(".", 1)[-1], c.get("value")
        if v is None or v == [] or (chosen - {None} and any(last.startswith(p) for p in set(FORMATS.values()) - chosen)):
            continue
        if v is False or v == "":
            off.append(c["name"] + ("" if v is False else '=""'))
        else:
            print("   ", c["name"], "=", json.dumps(clean(last, v), ensure_ascii=False))
    print("    off or empty:", ", ".join(off))
EOF
```

It prints parameter keys, not values, marks a parameter as secret when a credential property refers to it, and masks credential-looking settings and credentials inside URLs (a `${...}` reference is shown, since it only names a parameter). A script or query can still hold one: look before you quote. Read the values of parameters that are not marked when you need them, and never print the others.
