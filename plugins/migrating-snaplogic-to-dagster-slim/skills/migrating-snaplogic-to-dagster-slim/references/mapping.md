# SnapLogic to Dagster mapping

What each SnapLogic construct becomes. Components named here are from Eric's component library (`dagster-community-components`); read each one's schema (`dagster-component schema <id> --format json`, or its README) before using it, and never add a field it does not list. Behaviour notes come from SnapLogic's public Snap documentation and public exports; anything else is marked as an assumption to declare in the decision record.

## Contents

- [Shape of a pipeline in Dagster](#shape-of-a-pipeline-in-dagster)
- [Asset keys](#asset-keys)
- [Accounts to resources](#accounts-to-resources)
- [Data shaping snaps](#data-shaping-snaps)
- [Flat records: the pipeline components](#flat-records-the-pipeline-components)
- [Files](#files)
- [Services](#services)
- [Orchestration](#orchestration)
- [Not convertible as is](#not-convertible-as-is)

## Shape of a pipeline in Dagster

| SnapLogic | Dagster |
|---|---|
| Pipeline | a folder `defs/<pipeline>/`; its data products are assets; a job named after the pipeline over them |
| Terminal sink (File Writer, a table insert, Salesforce Create, a non-GET HTTP call) | an asset keyed by its target: `files/out/orders_csv`, `redshift/<schema>/<table>`, `salesforce/<object>`, `s3/<bucket>/<key>`, `sftp/<host>/<path>`, `http/<host>/<path>`. A target written by an expression is keyed from its template ([Asset keys](#asset-keys)) |
| Several sinks in one pipeline | one `@dg.multi_asset` with one output per sink (the transforms run once), or one asset per sink when the branches share nothing |
| Source no pipeline writes (File Reader, GET calls, selects, Salesforce Read) | a `dg.AssetSpec` (in Python, or with the `ExternalAssetCatalogComponent` in YAML) the sink asset depends on: lineage only |
| Source another pipeline writes | a dependency on that pipeline's asset (one producer per key) |
| Transform snaps between source and sink | plain Python over lists of documents (dicts) inside the sink asset, one function per snap or per run of snaps, named after the snap labels |
| A snap that calls an outside system and can fail on its own, or needs its own retries | its own asset (or op in a `@dg.graph_multi_asset`) so the failure is reported there |
| Pipeline parameters (`param_table`) | a `dg.Config` class on the asset (one field per parameter, defaults from the export; `_name` becomes `config.name`) |
| One date parameter | daily partitions (`dg.DailyPartitionsDefinition(start_date=<default>)`); the partition key sets the parameter. Only when **exactly one** parameter has a date-like name (`date`, `day`, `dt`, `as_of`, `run_date`, `load_date`, `business_date`, `batch_date`, or starting `date_` / `run_` / `load_` / `as_of_` / `batch_` / `business_`) **and** an ISO default (`2024-01-31`); the default is the first partition. Its schedule is partitioned too (`CronScheduleComponent` `partition_type: daily`) |
| Pipeline B reads what A writes, run after it by task schedule | B's asset depends on A's (not on the location between them) and runs when A updates; B gets no schedule of its own. Use `dg.AutomationCondition.eager().allow(<selection of A's assets>)`, not a bare `eager()`: B also depends on sources no pipeline writes (never-materialized `AssetSpec`s), and a bare `eager()` waits on those forever. In YAML: `AutomationConditionApplicatorComponent` with one rule per downstream pipeline (`selection`: B's assets, `preset: eager`, `allow_selection`: A's assets) |
| A pipeline-to-pipeline cycle (A reads B, B reads A) | Dagster cannot load a cyclic asset graph: drop one edge with the owner (that location stays a terminal asset of its writer; the reader gets a schedule) and say so in both decision records |
| Scheduled task | `dg.ScheduleDefinition` with the task's cron and timezone, `default_status=dg.DefaultScheduleStatus.STOPPED`, or the `CronScheduleComponent` in YAML (fields `schedule_name`, `cron_expression`, `asset_keys`, `default_status`, `execution_timezone`, `partition_type`). No cron in the intake: a placeholder cron, still stopped, named as a finding. No `FreshnessPolicy` until the real schedule is known |
| Triggered task (called by URL) | a job launched by whoever called the URL: a sensor, the Dagster API, or keep the SnapLogic task (tier 2) |
| `error_pipeline` in the export | a `@dg.run_failure_sensor` on the pipeline's job, created stopped, that launches the error pipeline's job with the failed run's id as a tag; or, in YAML, `event_automation` with `when: [{type: run_status, status: FAILURE, job_name: <pipeline>}]`, `then: [{type: launch_job, job_name: <error pipeline job>}]`, `default_status` stopped. The error pipeline gets no schedule. `error_param_table` contents are not reproduced: declare it |
| `error_pipeline` not in the export | report it; ask for its export or keep it on SnapLogic (a finding, never silently dropped) |
| Snap `error_behavior: fail` | the asset raises |
| Snap error view linked or `continue` | the asset keeps the failing documents aside (an `errors` output, a metadata count, or a separate asset); say which in the decision record |
| Data Validator | the validation in the asset, plus a blocking `@dg.asset_check` that fails when any document was rejected. Error behaviour `fail` (or unset): the asset raises on the first run with an invalid document, as SnapLogic stops |
| Per-snap document counts (SnapLogic run statistics) | `dagster/row_count` and a `documents` count per step as materialization metadata |
| Accounts | one resource per account (below), with a concurrency pool named after it when the target limits connections (`pool=` on the asset) |
| Read snap retries (`retries` / `retryInterval`, `maxRetryProp` / `retryIntervalProp`, seconds) | `retry_policy=dg.RetryPolicy(max_retries=..., delay=...)` on the asset that reads (Dagster retries the whole step; SnapLogic retries the failed request: declare). Never on an asset that writes: a retry re-sends every document |
| Snap settings that change how SnapLogic runs, not what it computes (`execution_mode`, `executeDuringPreview`, `enableStaging`, `validate`, `flushIntervalKb`, `charset`, `escapeChar`, `errorPolicy`, `schema`, `deriveSchemaLimit`, `ignoreEmptyStream`, `sessionParamsProp`, `enableIdentityInsert`, `writeEmptyFile`, `preventURLEncoding`, `advancedProperties`, memory and timeout knobs) | nothing; when one holds a non-default value, list it as `not applied` in the decision record |

## Asset keys

Each path segment: non-alphanumerics to `_`, lower case, a leading digit gets `p_` (`2024 Sales` -> `p_2024_sales`). A file key is `files/<path segments>` (the `file:`, `sldb:`, `plexfs:` prefix dropped), `s3/<bucket>/<key segments>`, `sftp/<host>/...`, `http/<host>/...`. A location built by an expression is keyed from its template: string literals kept, `_param` -> `{param}` (or the parameter's default when that is a base URL such as `s3://bucket`; a lone `_param` with a string default resolves to the default), `$a.b` -> `{b}`, a function call -> `{its first word}`; then keyed as above (`'out/' + _day + '.json'` -> `out/{day}.json` -> `files/out/day_json`). The same template read by another pipeline links the two. An expression with no literal part at all: key `<pipeline>/<snap_label>`. A location two pipelines write: one producer, decided with the owner, or each key prefixed by its pipeline.

## Accounts to resources

One resource per SnapLogic account, named after the account label, configured from environment variable names only (`SL_<KIND>_<ACCOUNT>_<PART>`), declared once in `defs/resources/<account>/defs.yaml`. Each component's `resource_key` field sets the key the asset asks for (`required_resource_keys={"<key>"}` or a typed parameter).

| Account class contains | Component (defs.yaml `type: dagster_community_components.<Class>`) | Fields to set (names only) | Methods the asset calls |
|---|---|---|---|
| `headerauth`, `basicauth`, `restbasicauth` | `HTTPResourceComponent` | header auth: `auth_header_env_var` (the whole `Authorization` value); basic: `auth_type: basic`, `auth_username_env_var`, `auth_password_env_var`; `base_url` optional (leave it out when the snaps' URIs are absolute), `timeout_seconds`, `resource_key` | `request(method, path, headers=, params=, json_body=, body=, timeout_seconds=, raise_on_failure=)` -> result with `status_code`, `json`, `body` (text), `content` (bytes), `headers`, `success`; `paginate(method, path, next_url_field=, has_next_field=, items_field=, max_pages=, raise_on_failure=, flatten=)` -> list with `.pages`, `.status_codes` |
| `httpoauth2account` | `HTTPResourceComponent` | `auth_type: oauth2_refresh_token`, `oauth2_token_url`, `oauth2_client_id_env_var`, `oauth2_client_secret_env_var`, `oauth2_refresh_token_env_var` (the export holds no endpoint or secret: a refresh token is obtained once from the provider's consent flow; the authorization-code grant itself is not supported). A provider on client credentials: `auth_type: oauth2_client_credentials` | as above |
| none (an HTTP snap with no account) | one shared `HTTPResourceComponent` with only `resource_key` (e.g. `sl_http_anonymous`) | none | as above: one call path for every HTTP snap |
| `salesforceoauth2account`, `salesforceaccount` | `SalesforceResourceComponent` | `auth_mode` (`password` default; `jwt_bearer`, `soap`, `client_credentials`), `username`, `password_env_var`, `security_token_env_var`, `consumer_key_env_var`, `consumer_secret_env_var` (required with `password`), `domain` (`login`; `test` for a sandbox), `api_version`, `resource_key` | `describe_sobject`, `soql(query, include_deleted=)`, `create_record`, `bulk_query(query, include_deleted=)`, `bulk_insert` |
| `redshiftdatabaseaccount` | `RedshiftResourceComponent` | `host`, `database`, `user`, `password_env_var` (loads without dagster-aws; a real call needs dagster-aws and psycopg2) | `execute_query(query, params, fetch_results=, fetch_dicts=)` (dicts, `[]` for no rows) |
| `sqlserverdatabaseaccount` | `MssqlResourceComponent` | `host`, `database`, `username`, `password_env_var` (needs sqlalchemy, pymssql) | `get_engine()` (SQLAlchemy) |
| `postgresdatabaseaccount` | `PostgresResourceComponent` | `host`, `database`, `username`, `password_env_var` | `execute(sql, params, fetch_dicts=, none_if_no_result_set=)`, `insert_rows(schema, table, rows, create_table=, quote_identifiers=)` |
| `oraclethindatabaseaccount` | `OracleResourceComponent` | `host`, `service_name` (or `sid`), `port` (1521 default), `username`, `password_env_var` (needs sqlalchemy, oracledb) | `get_engine()`, `insert_rows(schema, table, rows, create_table=, quote_identifiers=)` |
| `jdbcdatabaseaccount`, `mysqldatabaseaccount` | `SQLUrlResourceComponent` | `connection_url_env_var` holding a **SQLAlchemy** URL, not the JDBC one (`mysql+pymysql://...`, `teradatasql://...`, `db2+ibm_db://...`; install that dialect's driver), `no_parameters: true` (SQL text with a literal `%` needs no escaping), `resource_key` | `execute(query, params, fetch_dicts=, none_if_no_result_set=)`, `insert_rows(table, rows, *, schema=, create_table=, quote_identifiers=)` (rows may be dicts), `get_engine()` |
| `snowflakedatabaseaccount`, `eltdatabaseaccount` | `SnowflakeResourceComponent` | `account_env_var`, `user_env_var`, `password_env_var` (or `pat_env_var` / `private_key_path_env_var`), `warehouse`, `database`, `schema_name`, `role` (loads without dagster-snowflake; a call needs it) | `execute(sql, params, fetch_dicts=, none_if_no_result_set=)`, `insert_rows(schema, table, rows, create_table=, quote_identifiers=)`, `get_connection` |
| `databricksdatabaseaccount` | `DatabricksSqlResourceComponent` | `server_hostname`, `http_path`, `access_token_env_var` (needs databricks-sql-connector) | `execute(statements, fetch_dicts=, none_if_no_result_set=)` (`fetch_dicts` defaults to False: pass True), `insert_rows(schema, table, rows, create_table=)` |
| `s3`, `awsaccount` | `S3ResourceComponent` (id `aws_s3_resource`) | `aws_access_key_id_env_var`, `aws_secret_access_key_env_var` (or `role_arn` / `profile_name`), `region_name`, `endpoint_url`, `resource_key` | `get_client()` (boto3; needs dagster-aws) |
| `sftp`, `ssh` | `SFTPResourceComponent` | `host`, `username`, `password_env_var` or `private_key_env_var`, `port`, `known_hosts_path` (unknown host keys are rejected by default; keep it so), `resource_key` | `get_client()` (paramiko SFTP) |
| `email-smtpaccount` | `SMTPResourceComponent` | `host`, `port` (587 + STARTTLS default), `username`, `password_env_var`, `use_tls`, `resource_key` (drop the login fields for an open relay) | `send_email(to, subject, body=, html_body=, from_addr=, cc=, bcc=)` |
| Slack | `SlackResourceComponent` | `token_env_var` or `webhook_url_env_var` | `post_message(channel, text, ...)` |
| MongoDB | `MongoDBResourceComponent` | `connection_string_env_var`, `database` | check the README (needs pymongo) |
| OpenAI / Azure OpenAI (AI snaps) | `OpenAIResourceComponent` / `AzureOpenAIResourceComponent` | `api_key_env_var` | only once the AI snap is redesigned |

Account kind from the class: match these substrings in `ref_class_id`. An account named by an expression (`account_ref` a plain string such as `_ORACLE_ACCT`) gets its kind from the snap family; it becomes one resource for the expression, not one per run-time value: declare it. Host, database, user and every secret are never in the export: each becomes an environment variable the owner sets.

Check every method's signature in the installed package before calling it (`python -c "import inspect, dagster_community_components as d; ..."` or the component README). `.env.example` lists every variable name, never a value. An account whose kind has no row: write a small `dg.ConfigurableResource` with `dg.EnvVar` fields, or defer the snaps that use it.

## Data shaping snaps

Plain Python in the asset, over a list of dicts. Use the `sl_ops` helper module ([expressions.md](expressions.md)) for every expression and path. The exact rule for each snap (defaults, null handling, output shapes, what stays a stub) is in [snap-rules.md](snap-rules.md); this table is the summary. A setting holding an expression where the rule needs a literal (a count, a size, a path) makes that snap a loud stub.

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
| Gate | after every input is complete: one document `{<input view name>: [its documents], ...}` (`All input documents` mode) | other output modes: stub; shape not compared |
| Head / Exit / Document consumer | `docs[offset:offset+n]`; raise `KeyErrorMsg` when `len(docs) > KeyThresholdLimit`; drop the stream | none |
| Data Validator | Required = path present and not null; Type = Python type check; invalid documents `{error, reason, original}` aside | other constraint kinds: stub |
| Conditional, Structural Transform | per row, translated condition and path moves | not compared |
| Binary to Document / Document to Binary | decode as text / base64 / JSON; JSON-encode the document | binary headers not carried |
| Excel Parser / Formatter | `openpyxl` (add it with `uv add openpyxl`) | formatted display strings not reproduced |
| XML Parser / Formatter | `xml.etree.ElementTree`: `@attr` for attributes, `$` for text, repeated elements as lists | namespaces, XSD validation: stub; shape not compared |

A Script snap implementing SnapLogic's ScriptHook (`input.hasNext()` / `next()`, `output.write`, `error.write`, `log`) can run unchanged inside the asset: `output_docs, error_docs = ScriptEvaluatorComponent.run_script_hook("jython" or "javascript", script, docs, user_params=..., on_script_error="fail" or "record_error", log=context.log)` (`from dagster_community_components import ScriptEvaluatorComponent`; check the signature in the installed package). The script runs under CPython 3 (Python 2-only syntax such as `print "x"` must be updated, a change to declare) or QuickJS; `error_docs` feed the snap's error view; Groovy is not supported. Header line: `reimplemented in <key>`; decision record `- script: preserved through run_script_hook` plus anything the script does outside ScriptHook (files, network). A script that is not a ScriptHook: reimplement it in Python with tests.

Components such as `dataframe_from_csv`, `summarize` or `sort` work on DataFrames with pandas semantics (type inference, NaN): use them only where the pipeline's documents are flat records and the declared differences are accepted, not by default.

## Flat records: the pipeline components

When every document between source and sink is a flat record with the same fields (a table, a CSV, a query result), a run of these snaps can be steps of one component instead of Python: `pandas_pipeline`, `polars_pipeline` (large files), or `warehouse_pipeline` when every source and sink is a table in the same SQL database, which suits the ELT snaps. Stay with Python when documents are nested, mix types in one field, or when a missing field must stay different from null: a DataFrame turns it into null. The steps marked * need `dagster-community-components` 0.10.307 or later; read the README for the exact fields.

**Every step visible.** `step_previews: true` shows, per step, the rows after every operation, the columns added and removed, and a few sample rows, in the asset's `<engine>/step_previews` metadata. The rows are stored in Dagster: set `step_preview_rows: 0` when the data is personal or confidential, and tell the user which you chose. `step_execution: op_per_step` gives every top-level step its own box, log and retries, and re-execution from the one that failed. `step_execution: asset_per_step` goes further: every top-level step is an asset of its own, `<asset_name>_steps/<step>`, so the asset graph shows the whole flow and one step can be materialized again from what the others stored; select it all with `+key:"<asset_name>"`. Leave both out unless the user wants that. Name each step after the snap it comes from, and use `label:` on an operation for the same reason. Both options need `dagster-community-components` 0.10.316 in `pandas_pipeline` and `polars_pipeline`, and 0.10.318 in the others. There the data stays in the warehouse or Spark: a step hands on its query, not its rows.

| Snap | Step | Declare |
|---|---|---|
| Mapper (flat targets) | `with_columns`, `rename`, `select` | expressions are SQL, not SnapLogic's: translate null and type rules yourself |
| Filter, Router | `filter`; one step and one sink per route. For `firstMatch`, exclude the earlier routes' conditions, treating null as false: `NOT coalesce(<earlier>, false)` | as in the table above |
| Sort, Aggregate, Union, Multi Join | `sort`, `group_by`, `union`, `join` | null order and group order |
| ELT Window Functions, or a Script that numbers, ranks or compares rows | `window`* (`row_number`, `rank`, `lag`, `lead`, running and trailing totals), `surrogate_key`* for a running number | an aggregate covers the whole partition unless `rows_between` is set; SQL's running default is `[null, 0]` |
| JSON Splitter on a list column | `flatten`* (`column`, `fields: {out: path}`, `keep_empty: false`) | an empty or null list keeps one null row by default: check what the snap did |
| Mapper with `JSON.parse` / `JSON.stringify` on a column | `parse`* (`column`, `fields: {out: path}`), `stringify`* | text that is not JSON gives null, where SnapLogic raises an error |
| Data Validator | `assert`* (`expect: true / unique / exists`): `on_failure: fail` for error behaviour `fail`; `record` flags bad rows (`_is_error`) to send to an `errors` sink | a null condition fails the check unless `ignore_nulls: true` |
| Database Upsert, ELT Merge Into, or a Router into insert, update and delete snaps on one table | `alter_row`* (first matching policy per row), then a `table` sink with `match: [<keys>]` and `row_action_column: _row_action` | an update or delete with no match, or an insert of an existing key, is skipped and not an error |

## Files

| Path | Read / write |
|---|---|
| no scheme, `sldb:///`, `plexfs:/` (SnapLogic's file store) | under the folder named by `SNAPLOGIC_FILE_ROOT`: `Path(os.environ["SNAPLOGIC_FILE_ROOT"]) / path.lstrip("/")`. A migration decision: say where the files live now |
| `file:///` | local path |
| `s3://bucket/key` (or `s3:///bucket@endpoint/key`) | `S3ResourceComponent` `get_client().get_object` / `put_object` |
| `sftp://host/path` | `SFTPResourceComponent` `get_client().open(path)`; `createDir` -> make parent directories |
| `http(s)://` | `HTTPResourceComponent` `request("GET", url)`, `.content` for bytes |
| other schemes (azure, gcs, hdfs, ...) | loud stub until a resource exists; for Azure and GCS a plain file move can be an `object_store_copy_asset` step (below) |

`s3:///bucket@endpoint/key` (SnapLogic's form) is bucket + key; the endpoint or region goes on the S3 account's resource (`endpoint_url`, `region_name`). `sftp://` with no SFTP account on the snap: stub (no credentials to use). A File Writer with an HTTP account: writing over HTTP is not supported, stub.

File Writer `fileAction`: `OVERWRITE` is plain write; `APPEND`, `IGNORE`, `ERROR` are each a few lines (append mode; skip if exists; raise if exists): write them and say so. `createDir` makes parent directories. A linked output view on the writer (its result document, e.g. `output101`): stub, its shape is not documented. Record the paths written as metadata. A writer whose input has no documents writes no file (the formatter produced none): declare it.

| Snap | Class | In the asset | Declare / stub |
|---|---|---|---|
| S3 File Reader / Writer | `binary-s3filereader`, `binary-s3filewriter` | as File Reader / Writer on the `s3://` path | `versionId`, ACLs, tags, metadata: stub |
| S3 Download | `s3-s3download` | `get_object(Bucket=bucket, Key=objectKey.lstrip("/"))` per input document (or once with no input), bytes as a binary stream | `versionId`: stub; object metadata headers not carried |
| S3 Upload | `s3-s3upload` | one `put_object` per binary input; output document `{"bucket": ..., "objectKey": ...}` | output shape assumed; `acl`, `cannedACL` other than None, `userDefinedMetadata`, `objectTags`: stub; no multipart |
| File Delete | `binary-delete` | delete `filePath` per input document (once with no input); `deleteAction` containing `ERROR` raises on a missing file, otherwise a missing file is fine; the input document passes through | SnapLogic's result document not compared; a remote path: through its resource, or `fsspec_delete_asset` when the delete is its own step |
| Directory Browser | `binary-directorybrowser` | glob `Filter` (default `*`) in `Directory`, not recursive; one document per entry `{Path, Name, Type, Size, "Update date"}`; nothing matched and `ignoreEmptyResult` false: raise | Owner and Permissions not produced; remote directories through their resource (`list_objects_v2`, `listdir_attr`) |

**Whole-pipeline shortcut.** A pipeline that only moves files (File Reader -> File Writer with nothing between, S3 Download -> Upload, a Directory Browser feeding read/write pairs), or loads flat CSV / JSON files into a table with no Mapper logic, can be one `object_store_copy_asset` (Eric's component library's general file mover: S3, GCS, Azure, SFTP, local; `wildcard`, `after_transfer: delete | rename | archive`, `operation: create_directory`, `dest_table` with `table_resource_key` naming the pipeline's database resource and `table_load_method` `insert` or `redshift_copy`; credentials through `source_storage_options_env_vars` / `dest_storage_options_env_vars`). Read its schema first. Loading to a table goes through pandas (types inferred): declare `csv parsing: not preserved: values typed by pandas` unless the owner accepts it. Never use the deprecated `cloud_storage_copy_asset` or `*_to_database_asset` components. Header lines still account for every snap (`folded into <asset>`).

## Services

| Snap | In the asset | Behaviour to keep |
|---|---|---|
| HTTP Client | `res.request(method, uri, headers=..., params=..., json_body=<raw entity object> or body=<string>, timeout_seconds=readTimeout, raise_on_failure=False)` per input document; output document `{"entity": result.json or result.body, "statusCode": result.status_code, "original": doc}` | output shape inferred from how pipelines use `$entity` / `$original`: declare it. `errorRespToErrorview` off (default): a non-2xx is an output document with its status code; on: raise. Entity type `raw`: an object or list is sent as JSON, a string as is; `none`: no body; multipart / form / binary: keys unconfirmed, stub. Pagination rules: [snap-rules.md](snap-rules.md#http-pagination) |
| REST Get / Post | `res.request("GET" or "POST", serviceUrl, headers=..., json_body= or body=<entity>, timeout_seconds=timeout)` (timeout default 900 s) | output assumed `{entity, statusLine: {statusCode}, headers, original}`: declare; a non-2xx raises. `hasNext` / `nextUrl` page as the HTTP Client does. Stub: `queryParams` rows (keys unconfirmed: put the query in the URL or confirm), `processArray`, `rawData`, `responseEntityType` other than `DEFAULT`, Post `uploadFile(s)` |
| Salesforce Read | `fields = [f["name"] for f in sf.describe_sobject(obj)["fields"]]`, then `sf.soql(f"SELECT {', '.join(fields)} FROM {obj}", include_deleted=...)` per input document (documented: empty output fields selects all); `salesforceApi` containing `Bulk` -> `bulk_query` | REST records keep Salesforce's `attributes` key; Bulk values come back as strings, no `attributes`: declare. Pass-through and empty results: [snap-rules.md](snap-rules.md#pass-through-and-empty-results). `includeDeleted: true` -> `include_deleted=True` (`/queryAll`); an expression there: stub. A value in any unconfirmed key (WHERE, ORDER BY, output fields, limit, offset): stub naming it. Check the result shape of `describe_sobject` in the installed package |
| Salesforce SOQL | `sf.soql(query, include_deleted=...)` per input document; Bulk -> `bulk_query` | the query key is unconfirmed: use the single setting holding `SELECT ... FROM`; none or several: stub |
| Salesforce Create | REST: `sf.create_record(obj, doc)` per document, output `{id, success, errors}` (plus `original` with pass-through), raise on failure; Bulk (the documented default): one `sf.bulk_insert(obj, docs)` job, raise when the job does not complete or a record fails | Bulk output documents differ from SnapLogic's: a linked output view is a stub |
| Redshift / SQL Server / `<db>` Select | `SELECT * FROM <table> [WHERE <whereClause>]` through `execute_query(sql, None, fetch_results=True, fetch_dicts=True)` (Redshift), `get_engine()` (SQL Server, Oracle) or `execute(sql, fetch_dicts=True)`; rows keyed by the driver's column names | the table setting is SQL text used as given (it may be schema-qualified and quoted); `schemaName.` is prefixed only to a bare table. The WHERE text is inlined as SnapLogic does (no bind parameters). `LIMIT` / `OFFSET` only on Redshift (SQL Server needs an ORDER BY, others are not portable: stub). `outputFields` / `orderBy` rows, `matchDataTypes`: stub |
| `<db>` Execute (`sqlStatement`; Databricks Multi Execute `sqlStatements`) | the statement as SQL text, once per input document, committed: `execute(sql, fetch_dicts=True, none_if_no_result_set=True)` (`None` = no result set, `[]` = a query with no rows), `execute_query` on Redshift, `engine.begin()` + `exec_driver_sql` on SQL Server / Oracle | rows become documents; a statement with no result set and a linked output view: stub (its output is not documented). Send the text untouched: a `:` or `%` in it stays literal (`no_parameters`) |
| `<db>` Insert | `insert_rows(schema, table, rows, create_table=<createTable>, quote_identifiers=...)` of the resource (SQL URL: `insert_rows(table, rows, schema=..., ...)`; Redshift and SQL Server: one parameterized `INSERT` per document through `execute_query(sql, params)` / the engine) | names: PostgreSQL `quote_identifiers=True` (case kept); Snowflake, Oracle, SQL URL follow Preserve case sensitivity (`preserveCaseSensistiveness`, spelled so in exports), bare Snowflake names fold to upper case; Databricks case-insensitive, a `catalog.schema` needs one literal multi-row INSERT. `createTable` -> `create_table=True` (types inferred from the first non-null value; SnapLogic reads them from the input schema: declare); unset: the table must exist. Objects and lists bind as JSON text. Snowflake Iceberg tables, a linked output view, session parameters: stub or not applied |
| SQL Server / Redshift Delete | `DELETE FROM <table> WHERE <deleteCondition>` once per input document | Redshift's condition key is unconfirmed (`whereClause` is read): if any other setting holds a value, stub before deleting; never run a DELETE without a condition unless the export is clearly empty-condition and the owner confirms; a linked output view: stub |
| Email Sender | `smtp.send_email(to=, subject=, body= or html_body= (emailType HTML), from_addr=, cc=[...], bcc=[...])` per input document (comma-separated addresses split; `batchSize` not applied); the input document passes through | no SMTP account on the snap, attachments, `tableDataPath`: stub |
| ELT Select / ELT Transform | build SQL text only, as the document `{"SQL": ...}`: `SELECT * FROM <db.schema.table>` (or the custom `sqlQuery`); Transform wraps it as `SELECT [*,] <expr> AS <name> FROM (<incoming SQL>)` | nothing runs until ELT Load; output shape is SnapLogic's documented ELT output, not compared |
| ELT Load | run the SQL against the warehouse resource; for a file or stage load into Snowflake, `snowflake_copy_into_asset` (`load_action: drop_and_create` with `column_definitions` for SnapLogic's "Drop and Create table", `truncate`, `append`; `from_url` or `stage`; `resource_key`) as its own asset | settings not confirmed from an export: read the snap's settings with the owner before mapping them; ELT SCD2: redesign (SQL `MERGE` or dbt snapshot) |

## Orchestration

| Snap | Dagster |
|---|---|
| Pipeline Execute, child in the export, no input documents, no parameters, nothing returned | the child's assets depend on the parent's and run after it (`eager().allow(...)`, as above, or one job), once, with its own defaults |
| Pipeline Execute, child in the export, per document or with parameters, output returned | call the child's logic as a plain Python function per document, with the parameters as arguments, inside the parent's asset; the child's documents on output views no link takes come back on the snap's output; the child's own assets stay for its standalone runs |
| Pipeline Execute, child with an open input view | each parent document is that child run's input (one document per call); the child run alone sees no input |
| Pipeline Execute, child that cannot run inline | a child that is daily-partitioned, has a goto cycle, or calls itself: stub, with the reason |
| Pipeline Execute, child named by a parameter (`_kid`) | an explicit dispatch: a dict from parameter value to function, built from the children the owner names; a value not in it raises |
| Pipeline Execute, child chosen by another expression | stub (rewrite with the owner: which children, chosen how) |
| Pipeline Execute, child **not** in the export | tier 2 bridge: a `SnapLogicProjectComponent` task (`org`, `demo_mode: false` (it defaults to true), `default_execution_mode: poll`, `tasks` rows). The task asset depends on the parent's asset. URL: when `pipeline` is a full `/org/space/project/name` path, set `project_space`, `project`, `task_type: triggered` and no `invoke_url` (derived as `{base}/api/1/rest/slsched/feed/{org}/{space}/{project}/{name}`; the task is assumed to be named like the pipeline and the triggered pattern is inferred: check it on the org); otherwise `invoke_url` from Task Details (`SL_TASK_<CHILD>_INVOKE_URL`). Credentials by name (`email_env_var` + `password_env_var`, or `jwt_token_env_var`). With an input view or parameters: one row per input document (no input: one row) holding that document's evaluated `params`, as an extra asset of the parent (`<parent>__<snap>_params`); the task row gets `for_each_upstream_row: true`, `upstream_asset_key`, `max_concurrency: 1`, `fail_fast: true`. The input document itself is not sent to the child, and "Reuse executions" becomes one invocation per document: declare both. A linked output view (child documents coming back): stub |
| Pipeline Loop | child in the export with an open input view: per input document, run the child up to `iterationLimit` times (default 10), feeding its first output document back and stopping when `stopCondition` holds on it; emit the last iteration's document (`debugIterationOutput`: add `_iteration_documents` `[{iteration, child_pipeline_output, stop_condition_evaluation}]`); no output from the child raises | what Pipeline Loop emits per iteration is not documented: declare it. Child outside the export, without an open input view, itself, or an expression limit: stub |
| Goto links | ordinary dependencies; a cycle inside a pipeline: redesign as a loop inside one asset, or the pipeline is deferred |
| Task Execute | ask what it runs; usually a bridge task |
| Ultra task | keep it in SnapLogic; Dagster can still call it as a bridge task with `task_type: ultra` (`.../api/1/rest/feed-master/queue/{org}/{space}/{project}/{name}`) |

## Not convertible as is

Script snaps that are not ScriptHooks (reimplement the body in Python with tests; header says `reimplemented`), ELT SCD2, AI and agent snaps (Bedrock, OpenAI, `llmutils-*`: redesign; Eric's component library has LLM components such as `llm_prompt_executor` to search when the owner redesigns), Record Replay (no public export of its settings), Ultra tasks (always-on low-latency: not a batch asset; keep in SnapLogic or redesign as a service), Snaplex placement. These stay loud stubs or tier 1/2 until someone owns the redesign.
