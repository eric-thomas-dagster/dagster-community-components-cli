# SnapLogic to Dagster mapping: what the converter does

Scope: the snap classes in the corpus (`snap-frequency.md`: 487 snaps, 89 classes, public demo data) and what `snaplogic-to-dagster convert` does with each. Everything below is **converted and tested against documented behavior only**: no SnapLogic engine was available (it needs a control-plane org), so nothing here claims equivalence. Snap names come from the labels users left in the samples and from setting names. For the HTTP Client, REST Get, Salesforce, SQL select/execute and Pipeline Execute rows, setting keys were confirmed from public `.slp` exports on GitHub and behaviour (pass-through, empty results, pagination stop rule, error-view default) from SnapLogic's public Snap docs; each such row says which. Everything else carries a stated assumption (status `native-with-todo`).

## Legend

- Snap status in the generated project: **native** (plain Python and/or a registry resource component, nothing left to decide), **native-with-todo** (converted, but carrying an unverified assumption or an expression that raises `SNAPLOGIC-CAVEAT` when evaluated), **stub** (a known class with no converter: the op fails loudly), **unsupported** (no mapping at all: the op fails loudly). Each pipeline's coverage is written to `coverage.json` and `CUTOVER.md` and printed by the CLI.
- Tier: **observe** and **bridge** use the registry `SnapLogicProjectComponent` (SnapLogic still executes); **native** is what the converter emits.
- Registry check: **run** = the class was imported from `dagster-community-components` (0.10.206 minimum, last run on 0.10.226) and its `model_fields` read, and the emitted `defs.yaml` was loaded by Dagster; resources the generated ops call were also executed in `tests/test_registry_adoption.py` and `tests/test_registry_resources.py` (HTTP `request()`/`paginate()` against a local server; `SalesforceResource.soql()`/`describe_sobject()`/`create_record()` against a local server standing in for the REST API, only the OAuth login replaced; Redshift `get_connection()`/`execute_query()` with dagster-aws faked; `MssqlResource.get_engine()` replaced by SQLite; S3/SFTP resources with dagster-aws and paramiko faked; `SnapLogicProjectComponent` loaded and its task asset materialized until the unset invoke URL failed); **read** = taken from source or README only.
- Counts are corpus snaps. The converter was built from this corpus, so these are training-set numbers, not held-out ones.

## Tier 1 (observe and bridge): no conversion needed

| SnapLogic construct | Dagster target | Check |
|---|---|---|
| Triggered Task (invoked by URL) | `SnapLogicProjectComponent` `tasks[]` (`name`, `invoke_url`, `project_path`, `execution_mode`) | run: imports, one-task config validates (demo_mode defaults true). Not run against a live org. The URL cannot be derived from the export: `CUTOVER.md` flags every pipeline for it |
| Run history of any pipeline | same component, `polling_sensor: true` | read |
| Account | no object; `email_env_var`, `password_env_var` or `jwt_token_env_var` | run (field names) |

## Native tier: what is emitted

Structure: one `graph_asset` per pipeline, one op per snap, one op-to-op dependency per link. Pipeline parameters (`param_table`) become a per-pipeline `ParamsResource` whose defaults come from the export and can be overridden per run. Streams are lists of documents (dicts) or `Blob`s (binary). Statuses below are what the converter produced over the 63 convertible corpus pipelines.

### Data shaping (plain Python in the op)

| Class (suffix after `com-snaplogic-snaps-`) | Snaps | native / todo / stub | What is emitted | Assumption or gap (stated in the op as `TODO(SNAPLOGIC)`) |
|---|---:|---|---|---|
| `flow-copy` | 16 | 16 / 0 / 0 | each output view gets a deep copy of the input | none |
| `flow-union` | 15 | 0 / 15 / 0 | concatenation of all input links | output order is not documented here; link order is used |
| `transform-datatransform` (Mapper) | 88 | 31 / 57 / 0 | one row per `mappingTable` entry: renames, copies, string-literal concatenation and the rest of the translatable subset (below) | constants kept as strings; a no-input Mapper runs once on an empty document; `mappingRoot` other than `$` and path forms other than `$a.b` or `$['k']` not converted; untranslatable expressions raise |
| `flow-filter` | 15 | 11 / 4 / 0 | keep documents whose `filterExpression` is true | an untranslatable expression raises |
| `flow-router` | 21 | 0 / 21 / 0 | route i writes to `output{i}`; first match or all, by `firstMatch` | output-view mapping is by table order; an unmatched document fails |
| `transform-jsongenerator` | 18 | 12 / 6 / 0 | literal content as documents (`arrayElementsAsDocuments`) | with an input view, or with non-JSON template content: raises |
| `transform-jsonformatter` | 11 | 0 / 11 / 0 | `json` module; `formatSingleDocument`, `jsonLines`, `prettyPrint` | the framing follows the setting names, not compared with SnapLogic; `contentPath` other than `$` raises |
| `transform-jsonparser` | 6 | 6 / 0 / 0 | `json` module over binary input | `jsonFilterPath` and `jsonLines` raise |
| `transform-csvparser` | 6 | 6 / 0 / 0 | `csv` module: delimiter, quote, header, skipLines, column list | all values are strings; empty rows skipped |
| `transform-csvformatter` | 3 | 3 / 0 / 0 | `csv` module: delimiter, quote, `quoteMode` ALL or MINIMAL, header | defined headers, BOM, non-LF newline raise |
| Stub: `transform-multijoin`, `transform-jsonsplitter`, `transform-excelparser`, `transform-excelformatter`, `transform-structuraltransform`, `transform-groupbyn`, `transform-conditional`, `transform-documenttobinary`, `transform-recordreplay`, `flow-head`, `flow-gate` | 3 to 18 each | 0 / 0 / all | loud op | registry `DataframeJoin`, `JsonFlattenComponent`, `DataframeToExcelComponent` exist (fields run); semantic match was not compared, so nothing is emitted |

### Files (URL scheme decides)

| Class | Snaps | What is emitted | Gap |
|---|---:|---|---|
| `binary-simpleread` (File Reader) | 18 | `sl.read_url`: `s3://` through `S3ResourceComponent` when the snap has an AWS/S3 account (else boto3's default credentials), `http(s)://` through the HTTP account's resource (else requests), `sftp://` through `SFTPResourceComponent` (`get_client().open(path)`), `file:///` local. A path with no scheme, `sldb:///` or `plexfs:/` is SnapLogic's own file store: mapped to the directory in `SNAPLOGIC_FILE_ROOT` and flagged as a migration decision | `sftp://` without an SFTP account raises; azure, hdfs and other schemes raise. The S3 and SFTP account class names are matched by name (`s3`/`awsaccount`, `sftp`/`ssh`): no corpus sample has one |
| `binary-write` (File Writer) | 21 | `sl.write_url`: local, `s3://` (S3 resource or boto3) and `sftp://` (SFTP resource; `createDir` makes parent directories); `fileAction` OVERWRITE only | the writer's result view (for example `output101`) raises; other schemes raise |

### Services (resource-first)

| Class | Snaps | Account class | Registry resource (run) | What is emitted |
|---|---:|---|---|---|
| `apisuite-httpclient` (HTTP Client) | 21 | headerauth, httpoauth2, basicauth, restbasicauth; none: an unauthenticated `sl_http_anonymous` resource | `HTTPResourceComponent` (no `base_url`: optional since 0.10.206; `auth_type` basic, `oauth2_refresh_token` for an OAuth2 account, or `auth_header_env_var`) | one `request(method, uri, headers, params, body/json_body, raise_on_failure=False, timeout_seconds=readTimeout)` per input document, output `{entity, original, statusCode}` (inferred from how the corpus uses `$entity` and `$original`). Entity type `none` or `raw` (`rawEntity` expression: an object is sent as JSON, documented; a string as is); multipart, form and binary raise. "Write unsuccessful response to Error View" (`errorRespToErrorview`, documented default off): off = a non-2xx becomes an output document with its statusCode; on = the op fails (error views are not converted). Pagination needs Has next (documented: no Has next stops after one page): when Has next and Next URL are both `$entity.<path>` and non-2xx fails, the resource's `paginate()`; any other translatable expressions are evaluated on each page document through `request()` (`sl.http_pages`; Total pages = `maxPage`, otherwise a caveat after 1000 pages); override headers/params/URI raise. Keys confirmed from public exports (`clientProperties.connection.readTimeout`, `outputProps.errorRespToErrorview`, `httpEntity.entityType/rawEntity`, `pagination.*`); the option string `raw` is matched case-insensitively (no sample) |
| `sqlserver-insert` | 6 | sqlserverdatabaseaccount | `MssqlResourceComponent` | `sl.insert_rows` through SQLAlchemy into an existing table; `createTable` is a TODO (6 of 6 snaps set it) |
| `redshift-insert` | 2 | redshiftdatabaseaccount | `RedshiftResourceComponent` (builds without dagster-aws and psycopg2 since 0.10.206; a real call needs both) | one parameterized `INSERT` through the resource's `execute_query(sql, params)` (psycopg2 binds the values; SQL and parameters run against a faked client, no cluster); the table must exist |
| `rest-get` | 3 | restbasicauthaccount; none: `sl_http_anonymous` | `HTTPResourceComponent` | `request("GET", serviceUrl, headers=header[headerKey, headerValue], timeout_seconds=timeout)` per input document; output assumed `{entity, statusLine: {statusCode}, headers, original}` (TODO); a non-2xx fails the op; `hasNext`/`nextUrl` pagination through `sl.http_pages` (same rules as above). Keys confirmed from public exports (`SnapLogic/PetStore`, a HubSpot example); `queryParams` rows (keys unconfirmed), `processArray`, `rawData` and a BINARY response type raise |
| `salesforce-read` | 4 | salesforceoauth2account, salesforceaccount | `SalesforceResourceComponent` | `soql("SELECT <every field from describe_sobject(objectType)> FROM objectType")` once per input document (documented: empty Output Fields selects all fields); pass-through puts the input under `original`, Ignore empty result as documented; records keep Salesforce's `attributes` key. Keys confirmed from a public export: `objectType`, `salesforceApi`, `passThrough`, `ignoreEmptyResult`, `processDateTime`, `batchSize`, `serviceVersion`. **Output fields, WHERE clause, ORDER BY and limit/offset keys are not confirmed**: any other setting with a value makes the op a stub (`SNAPLOGIC-CAVEAT` naming the keys). Bulk API is converted to the REST query (TODO). |
| `salesforce-query` (SOQL) | 2 | same | `SalesforceResourceComponent` | `soql(query)` per input document. The SOQL Query setting's key is not confirmed: the single setting holding `SELECT ... FROM` is used and named in a TODO; none or several = stub. Include deleted records (`queryAll`) is not in the resource |
| `salesforce-create` | 2 | same | `SalesforceResourceComponent` | `create_record(objectType, doc)` per document; output `{id, success, errors}` (+ `original` with pass-through). Bulk API (the documented default) is converted to per-record REST creates (TODO); with Bulk API a linked output view raises (Bulk output is a job/batch document). A failed create fails the op |
| `redshift-select`, `sqlserver-select` | 2, 1 | redshiftdatabaseaccount, sqlserverdatabaseaccount | `RedshiftResourceComponent.get_connection()` (cursor, column names from `description`), `MssqlResourceComponent.get_engine()` (SQLAlchemy) | `SELECT * FROM <tableName as given, or schemaName.tableName> [WHERE whereClause] [LIMIT/OFFSET]` per input document, rows keyed by column name; pass-through and empty results as documented. Keys confirmed from public exports. `outputFields`/`orderBy` rows (keys unconfirmed), SQL Server limit/offset, `matchDataTypes` raise or are TODOs; the WHERE text is inlined as SnapLogic does |
| `redshift-execute` | 1 | redshiftdatabaseaccount | `RedshiftResourceComponent` | a literal `SELECT`/`WITH` statement: rows through `get_connection()`; anything else: `execute_query(sql)` (commits); a linked output for a non-query raises. Key `sqlStatement` confirmed |
| `redshift-delete` | 2 | redshiftdatabaseaccount | `RedshiftResourceComponent.execute_query` | `DELETE FROM <table> [WHERE whereClause]`. The delete-condition key is NOT confirmed (no public export): any other setting with a value makes the op fail before deleting; with none, every row is deleted (documented for an empty condition) |
| ELT snaps, MongoDB, Slack, SMTP, LLM snaps | see `snap-frequency.md` | listed in `CONNECTIONS.md` | `SnowflakeResourceComponent`, `SlackResourceComponent`, `SMTPResourceComponent`, `OpenAIResourceComponent`, `AzureOpenAIResourceComponent` import (fields run); `MongoDBResourceComponent` exists but is a placeholder without pymongo (read only) | stub or unsupported: the Account row is documented in `CONNECTIONS.md`, the snap is not converted. A resource component is emitted only when a converted snap uses it |

### Orchestration inside SnapLogic

| Class | Snaps | Status |
|---|---:|---|
| `flow-pipeexec` (Pipeline Execute) | 22 | literal `pipeline` not in the export: bridged to a `SnapLogicProjectComponent` task (`defs/snaplogic_tasks/defs.yaml`, `demo_mode: false`, `default_execution_mode: poll`, asset `snaplogic/<child>_task` depending on the parent's asset); `invoke_url` is the named variable `SL_TASK_<CHILD>_INVOKE_URL` (not in the export; unset, the task asset fails naming it). The op is native-with-todo when nothing else is lost (no parameters, no linked output, no input), otherwise a stub whose caveat names the task asset and what is lost (per-document runs, parameters, returned documents). Child in the export, or chosen by an expression: stub. Keys `pipeline` and `params[paramName, paramValue]` confirmed from public exports |
| `flow-pipeloop` | 4 | stub |
| Pipeline parameters (`param_table`) | 69 in 29 pipelines | native: `ParamsResource` with the export's defaults; `_name` in an expression reads it |
| Goto links | 17 | treated as ordinary links; a cycle makes every snap of that pipeline `unsupported` (each op raises) |
| `error_pipeline`, per-snap `error_behavior` | | `error_behavior` other than `fail` marks the snap native-with-todo (the op fails where SnapLogic would continue); `error_pipeline` is not converted |
| AI and agent snaps (Bedrock, Azure OpenAI, OpenAI prompt generators, `llmutils-*`) | about 40 | unsupported: tool-use agent graphs are SnapLogic-specific |

## Expression translator

SnapLogic expressions are JavaScript-like. `src/snaplogic_to_dagster/expr.py` translates only constructs whose meaning does not depend on SnapLogic's own coercion rules: literals; `$name`, `$a.b`, `$['k']`, `$`; `_param`; `+` when an operand is a string literal; `== != === !== < > <= >=`; `&& || !`; `c ? a : b`; array literals; `.length`; `toLowerCase`, `toUpperCase`, `trim`, `startsWith`, `endsWith`, `indexOf`, `split(string)`. The generated runtime is strict: a cross-type comparison, a non-boolean condition, a missing field (unless `nullSafeAccess`) or object-to-text concatenation raises `SNAPLOGIC-CAVEAT` instead of coercing. Everything else (`Date.now()`, `lib.*`, `pipe.*`, `JSON.parse`, `jsonPath`, `.get`, `.hasPath`, `.hasOwnProperty`, `sprintf`, `match`, arrow functions, arithmetic, `+` of two non-literals) becomes `sl.todo('<original expression>', '<reason>')`, which raises when evaluated and is listed in `DEFERRED.md`.

The StreamSets skill's `jstopy.py` was read and not reused: it needs `esprima` and a 650-line runtime implementing JavaScript's coercion rules, which this skill cannot show SnapLogic shares. Its design (walk an AST, refuse what is not understood) is the same.

Most common untranslated forms (expression settings in the corpus): `JSON.parse` (26), `.hasPath` (17), `pipe.*` (16), `jsonPath` (8), `lib.*` (4), `Date.now()` (3), `.hasOwnProperty` (3). Next step: read SnapLogic's expression documentation, then add these one at a time with a test.

## Not covered

Snaplex and task scheduling (tasks live outside the `.slp`), account credentials (never in the export), error pipelines, and any claim about runtime semantics (batching, ordering, error views, memory limits). Check a primary source or a real export before adding any of them, and record the finding here.
