# SnapLogic to Dagster mapping

What each SnapLogic construct becomes. Components named here are from Eric's component library (`dagster-community-components`); read each one's schema (`dagster-component schema <id> --format json`, or its README) before using it, and never add a field it does not list. Behaviour notes come from SnapLogic's public Snap documentation and public exports; anything else is marked as an assumption to declare in the decision record.

## Contents

- [Shape of a pipeline in Dagster](#shape-of-a-pipeline-in-dagster)
- [Accounts to resources](#accounts-to-resources)
- [Data shaping snaps](#data-shaping-snaps)
- [Files](#files)
- [Services](#services)
- [Orchestration](#orchestration)
- [Not convertible as is](#not-convertible-as-is)

## Shape of a pipeline in Dagster

| SnapLogic | Dagster |
|---|---|
| Pipeline | a folder `defs/<pipeline>/`; its data products are assets; a job named after the pipeline over them |
| Terminal sink (File Writer, a table insert, Salesforce Create, a non-GET HTTP call) | an asset keyed by its target: `files/out/orders_csv`, `redshift/<schema>/<table>`, `salesforce/<object>`, `s3/<bucket>/<key>`, `http/<host>/<path>`. A target written by an expression is keyed from its template (`'out/' + _day + '.json'` -> `files/out/day_json`) |
| Several sinks in one pipeline | one `@dg.multi_asset` with one output per sink (the transforms run once), or one asset per sink when the branches share nothing |
| Source no pipeline writes (File Reader, GET calls, selects, Salesforce Read) | a `dg.AssetSpec` (in Python, or with the `ExternalAssetCatalogComponent` in YAML) the sink asset depends on: lineage only |
| Source another pipeline writes | a dependency on that pipeline's asset (one producer per key) |
| Transform snaps between source and sink | plain Python over lists of documents (dicts) inside the sink asset, one function per snap or per run of snaps, named after the snap labels |
| A snap that calls an outside system and can fail on its own, or needs its own retries | its own asset (or op in a `@dg.graph_multi_asset`) so the failure is reported there |
| Pipeline parameters (`param_table`) | a `dg.Config` class on the asset (one field per parameter, defaults from the export; `_name` becomes `config.name`) |
| One date parameter (`run_date`, `load_date`, `as_of`, ISO default) | daily partitions (`dg.DailyPartitionsDefinition(start_date=<default>)`); the partition key sets the parameter |
| Pipeline B reads what A writes, run after it by task schedule | B's asset depends on A's; `automation_condition=dg.AutomationCondition.eager()` on B, or one job over both. B gets no schedule of its own |
| Scheduled task | `dg.ScheduleDefinition` with the task's cron and timezone, `default_status=dg.DefaultScheduleStatus.STOPPED`, or the `CronScheduleComponent` in YAML (fields `schedule_name`, `cron_expression`, `asset_keys`, `default_status`, `execution_timezone`) |
| Triggered task (called by URL) | a job launched by whoever called the URL: a sensor, the Dagster API, or keep the SnapLogic task (tier 2) |
| `error_pipeline` | a `@dg.run_failure_sensor` on the pipeline's job, created stopped, that launches the error pipeline's job with the failed run's id as config. `error_param_table` contents are not reproduced: declare it |
| Snap `error_behavior: fail` | the asset raises |
| Snap error view linked or `continue` | the asset keeps the failing documents aside (an `errors` output, a metadata count, or a separate asset); say which in the decision record |
| Data Validator | the validation in the asset, plus a blocking `@dg.asset_check` that fails when any document was rejected |
| Per-snap document counts (SnapLogic run statistics) | `dagster/row_count` and a `documents` count per step as materialization metadata |
| Accounts | one resource per account (below), with a concurrency pool named after it when the target limits connections (`pool=` on the asset) |
| Read snap retries (`retries` / `retryInterval`, `maxRetryProp` / `retryIntervalProp`) | `retry_policy=dg.RetryPolicy(max_retries=..., delay=...)` on the asset that reads. Never on an asset that writes: a retry re-sends every document |

## Accounts to resources

One resource per SnapLogic account, named after the account label, configured from environment variable names only (`SL_<KIND>_<ACCOUNT>_<PART>`), declared once in `defs/resources/<account>/defs.yaml`. Each component's `resource_key` field sets the key the asset asks for (`required_resource_keys={"<key>"}` or a typed parameter).

| Account class contains | Component (defs.yaml `type: dagster_community_components.<Class>`) | Fields to set (names only) | Methods the asset calls |
|---|---|---|---|
| `headerauth`, `basicauth`, `restbasicauth`, `httpoauth2`; none | `HTTPResourceComponent` | `auth_type`, `auth_header_env_var` or `auth_username_env_var` / `auth_password_env_var` or `auth_token_env_var`, `oauth2_*`, `base_url` (optional), `timeout_seconds`, `resource_key` | `request(method, path, headers=, params=, json_body=, body=, timeout_seconds=, raise_on_failure=)` -> result with `status_code`, `json`, `body`, `headers`, `success`; `paginate(method, path, next_url_field=, has_next_field=, items_field=, max_pages=, raise_on_failure=, flatten=)` |
| `salesforceoauth2account`, `salesforceaccount` | `SalesforceResourceComponent` | `auth_mode`, `username`, `password_env_var`, `security_token_env_var`, `consumer_key_env_var`, `consumer_secret_env_var`, `domain`, `api_version`, `resource_key` | `describe_sobject`, `soql(query, include_deleted=)`, `create_record`, `bulk_query(query, include_deleted=)`, `bulk_insert` |
| `redshiftdatabaseaccount` | `RedshiftResourceComponent` | `host`, `database`, `user`, `password_env_var` | `execute_query(query, params, fetch_results=, fetch_dicts=)` |
| `sqlserverdatabaseaccount` | `MssqlResourceComponent` | `host`, `database`, `username`, `password_env_var` | `get_engine()` (SQLAlchemy) |
| PostgreSQL | `PostgresResourceComponent` | `host`, `database`, `username`, `password_env_var` | `execute(sql, params, fetch_dicts=)`, `insert_rows(schema, table, rows, create_table=, quote_identifiers=)` |
| Oracle | `OracleResourceComponent` | `host`, `username`, ... | `get_engine()`, `insert_rows` |
| JDBC, MySQL, other SQL | `SQLUrlResourceComponent` | `connection_url_env_var` (a SQLAlchemy URL), `resource_key` | `execute(query, params, fetch_dicts=)`, `insert_rows(table, rows, ...)`, `get_engine()` |
| Snowflake | `SnowflakeResourceComponent` | `account_env_var`, `user_env_var`, `password_env_var`, `warehouse`, `database`, `schema_name`, `role` | `execute`, `insert_rows`, `get_connection` |
| Databricks | `DatabricksSqlResourceComponent` | `server_hostname`, `http_path`, `access_token_env_var` | `execute(statements, fetch_dicts=)`, `insert_rows` |
| `s3`, `awsaccount` | `S3ResourceComponent` | `aws_access_key_id_env_var`, `aws_secret_access_key_env_var`, `region_name`, `endpoint_url`, `resource_key` | `get_client()` (boto3) |
| `sftp`, `ssh` | `SFTPResourceComponent` | `host`, `username`, `password_env_var` or `private_key_env_var`, `port`, `resource_key` | `get_client()` (paramiko SFTP) |
| `email-smtpaccount` | `SMTPResourceComponent` | `host`, `port`, `username`, `password_env_var`, `use_tls`, `resource_key` | `send_email(to, subject, body=, html_body=, ...)` |
| Slack | `SlackResourceComponent` | `token_env_var` or `webhook_url_env_var` | `post_message(channel, text, ...)` |

Check every method's signature in the installed package before calling it (`python -c "import inspect, dagster_community_components as d; ..."` or the component README). `.env.example` lists every variable name, never a value. An account whose kind has no row: write a small `dg.ConfigurableResource` with `dg.EnvVar` fields, or defer the snaps that use it.

## Data shaping snaps

Plain Python in the asset, over a list of dicts. Use the `sl_ops` helper module ([expressions.md](expressions.md)) for every expression and path.

| Snap | Python | Declare |
|---|---|---|
| Mapper | per document: `out = copy.deepcopy(doc) if pass_through else {}`, then for each `mappingTable` row `sl.set_path(out, target, <translated expression>)` | a constant that is not an expression stays a string (typing of non-expression constants not verified); `mappingRoot` other than `$` is not converted; a Mapper with no input runs once on `{}` (assumption) |
| Filter | `[d for d in docs if sl.b(<expr>)]` | none beyond the expression |
| Router | route *i* -> list *i*; `firstMatch` true: first matching route only, false: every matching route | a document no route matches: the skill raises; ask the owner what SnapLogic did with it |
| Copy | each reader gets `copy.deepcopy(docs)` | none |
| Union | `a + b` in link order | order across inputs undocumented: compare as a multiset |
| CSV Parser | `csv.reader(io.StringIO(data.decode("utf-8-sig")), delimiter=, quotechar=)`, skip `skipLines`, header row or `columnList`, skip empty rows; values stay strings | `ignoreEmptyData: false` not converted |
| CSV Formatter | `csv.writer(..., quoting=csv.QUOTE_ALL` for `ALL`, `QUOTE_MINIMAL` for `MINIMAL`, `lineterminator="\n")`, header = first document's keys; None as empty | `useDefinedHeader`, `writeBOM`, non-LF newline: loud stub |
| JSON Parser / Formatter | `json.loads` (array -> one document per element when `arrayElementsAsDocuments`); `json.dumps` of the list, or one per document (`formatSingleDocument`), or JSON lines | framing not compared with SnapLogic |
| JSON Generator | the literal JSON content as the documents | Velocity template content or an input view: loud stub |
| JSON Splitter | each element of the list at `path` becomes a document, `includePaths` copied in under their last segment | non-object elements, `includeParents` on nested lists, `showNullValues`: declare or stub |
| Sort | stable `sorted` per key from last to first, `reverse` per `sortOrderInd`; nulls first unless `nullGreater` | values of different types in one key: raise |
| Aggregate | one document per group in first-seen order: the group fields then each `resultField`; SUM/MIN/MAX/AVG/COUNT skip nulls; `integerMode` keeps SUM integral | not compared with SnapLogic |
| Group By Fields / Group By N | `{"groupBy": {field: value}, target: [docs]}` per key; chunks of `groupSize` under `targetField`, groups under `minGroupSize` dropped | groupBy shape not compared |
| Multi Join | hash join of the left input with each right input on `leftPath` = `rightPath` (Inner, Left outer, Outer; Merge joins by position); merged document = left fields then right fields, right wins a clash, left order | `noMatchData`: stub; not compared |
| Head / Exit / Document consumer | `docs[offset:offset+n]`; raise `KeyErrorMsg` when `len(docs) > KeyThresholdLimit`; drop the stream | none |
| Data Validator | Required = path present and not null; Type = Python type check; invalid documents `{error, reason, original}` aside | other constraint kinds: stub |
| Conditional, Structural Transform | per row, translated condition and path moves | not compared |
| Binary to Document / Document to Binary | decode as text / base64 / JSON; JSON-encode the document | binary headers not carried |
| Excel Parser / Formatter | `openpyxl` (add it with `uv add openpyxl`) | formatted display strings not reproduced |
| XML Parser / Formatter | `xml.etree.ElementTree`: `@attr` for attributes, `$` for text, repeated elements as lists | namespaces, XSD validation: stub; shape not compared |

Components such as `dataframe_from_csv`, `summarize` or `sort` work on DataFrames with pandas semantics (type inference, NaN): use them only where the pipeline's documents are flat records and the declared differences are accepted, not by default.

## Files

| Path | Read / write |
|---|---|
| no scheme, `sldb:///`, `plexfs:/` (SnapLogic's file store) | under the folder named by `SNAPLOGIC_FILE_ROOT`: `Path(os.environ["SNAPLOGIC_FILE_ROOT"]) / path.lstrip("/")`. A migration decision: say where the files live now |
| `file:///` | local path |
| `s3://bucket/key` (or `s3:///bucket@endpoint/key`) | `S3ResourceComponent` `get_client().get_object` / `put_object` |
| `sftp://host/path` | `SFTPResourceComponent` `get_client().open(path)`; `createDir` -> make parent directories |
| `http(s)://` | `HTTPResourceComponent` `request("GET", url)`, `.content` for bytes |
| other schemes (azure, hdfs, ...) | loud stub until a resource exists |

File Writer `fileAction`: `OVERWRITE` is plain write; `APPEND`, `IGNORE`, `ERROR` are each a few lines (append mode; skip if exists; raise if exists): write them and say so. Record the paths written as metadata.

## Services

| Snap | In the asset | Behaviour to keep |
|---|---|---|
| HTTP Client | `res.request(method, uri, headers=..., params=..., json_body=<raw entity object> or body=<string>, timeout_seconds=readTimeout, raise_on_failure=False)` per input document; output document `{"entity": result.json or result.body, "statusCode": result.status_code, "original": doc}` | output shape inferred from how pipelines use `$entity` / `$original`: declare it. `errorRespToErrorview` off (default): a non-2xx is an output document with its status code; on: raise. Pagination: no Has next = one page. When Has next and Next URL are both `$entity.<path>`, use `paginate(..., has_next_field=, next_url_field=, max_pages=maxPage, raise_on_failure=False, flatten=False)`; otherwise loop `request()` evaluating them per page, capped. Multipart / form / binary entities: keys unconfirmed, stub |
| REST Get / Post | `res.request("GET" or "POST", serviceUrl, headers=..., timeout_seconds=timeout)` | output assumed `{entity, statusLine: {statusCode}, headers, original}`: declare; a non-2xx raises |
| Salesforce Read | `fields = [f["name"] for f in sf.describe_sobject(obj)["fields"]]`, then `sf.soql(f"SELECT {', '.join(fields)} FROM {obj}", include_deleted=...)` per input document (documented: empty output fields selects all); Bulk API -> `bulk_query` (values come back as strings) | `passThrough` puts the input under `original`; `ignoreEmptyResult` as documented. A value in any unconfirmed key (WHERE, ORDER BY, fields, limit): stub naming it. Check the result shape of `describe_sobject` in the installed package |
| Salesforce SOQL | `sf.soql(query, include_deleted=...)` per input document | |
| Salesforce Create | REST: `sf.create_record(obj, doc)` per document, raise on failure; Bulk (default): one `sf.bulk_insert(obj, docs)` job, raise when the job fails or a record fails | Bulk output documents differ from SnapLogic's: a linked output view is a stub |
| Redshift / SQL Server select | `SELECT * FROM <schema.table> [WHERE <whereClause>] [LIMIT/OFFSET]` through `execute_query(sql, None, fetch_results=True, fetch_dicts=True)` / `get_engine()` | the WHERE text is inlined as SnapLogic does; `outputFields` / `orderBy`: stub |
| `<db>` Execute | a `SELECT` / `WITH` statement returns rows as documents; anything else runs and commits | |
| `<db>` Insert | `insert_rows` of the resource (create the table only when `createTable` is set) or one parameterized `INSERT` per document | session parameters not applied |
| SQL Server / Redshift Delete | `DELETE FROM <table> WHERE <deleteCondition>` | Redshift's condition key is unconfirmed: if any other setting holds a value, stub before deleting; never run a DELETE without a condition unless the export is clearly empty-condition and the owner confirms |
| Email Sender | `smtp.send_email(to, subject, body=... or html_body=...)` per input document | attachments, `tableDataPath`: stub |

## Orchestration

| Snap | Dagster |
|---|---|
| Pipeline Execute, child in the export, no input documents, no parameters, nothing returned | the child's assets depend on the parent's and run after it (eager automation condition, or one job) |
| Pipeline Execute, child in the export, per document or with parameters, output returned | call the child's logic as a plain Python function per document, with the parameters as arguments, inside the parent's asset; the child's own assets stay for its standalone runs |
| Pipeline Execute, child named by a parameter (`_kid`) | an explicit dispatch: a dict from parameter value to function, built from the children the owner names; a value not in it raises |
| Pipeline Execute, child **not** in the export | tier 2 bridge: a `SnapLogicProjectComponent` task (fields `org`, `tasks` rows with `name`, `invoke_url` or `project_space` + `project`, `execution_mode`; `demo_mode: false`). The invoke URL comes from the task's details (`SL_TASK_<CHILD>_INVOKE_URL`); credentials `SNAPLOGIC_ORG`, `SNAPLOGIC_EMAIL`, `SNAPLOGIC_PASSWORD` by name. One invocation per input document with that document's parameters (`for_each_upstream_row`, `upstream_asset_key`; check the schema) |
| Pipeline Loop | a loop in the asset: feed each iteration's first output back until `stopCondition` holds or `iterationLimit` is reached | what Pipeline Loop emits is not documented: emit the last iteration and declare it |
| Goto links | ordinary dependencies; a cycle: redesign as a loop inside one asset |
| Task Execute | ask what it runs; usually a bridge task |

## Not convertible as is

Script snaps (reimplement the script body in Python with tests, header says `reimplemented`), ELT Load and ELT SCD2 (write the SQL against the warehouse resource, or the `dbt` route the team prefers), AI and agent snaps (Bedrock, OpenAI, `llmutils-*`: redesign), Record Replay, Ultra tasks (always-on low-latency: not a batch asset; keep in SnapLogic or redesign as a service), Snaplex placement. These stay loud stubs or tier 1/2 until someone owns the redesign.
