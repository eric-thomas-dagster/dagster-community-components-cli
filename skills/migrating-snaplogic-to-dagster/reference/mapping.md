# SnapLogic to Dagster mapping: what the converter does

Scope: the snap classes in the corpus (`snap-frequency.md`: 487 snaps, 89 classes, public demo data) and what `snaplogic-to-dagster convert` does with each. Everything below is **converted and tested against documented behavior only**: no SnapLogic engine was available (it needs a control-plane org), so nothing here claims equivalence. Snap names come from the labels users left in the samples and from setting names; no SnapLogic documentation page was consulted for runtime behavior, which is why many rows carry a stated assumption (status `native-with-todo`).

## Legend

- Snap status in the generated project: **native** (plain Python and/or a registry resource component, nothing left to decide), **native-with-todo** (converted, but carrying an unverified assumption or an expression that raises `SNAPLOGIC-CAVEAT` when evaluated), **stub** (a known class with no converter: the op fails loudly), **unsupported** (no mapping at all: the op fails loudly). Each pipeline's coverage is written to `coverage.json` and `CUTOVER.md` and printed by the CLI.
- Tier: **observe** and **bridge** use the registry `SnapLogicProjectComponent` (SnapLogic still executes); **native** is what the converter emits.
- Registry check: **run** = the class was imported from `dagster-community-components` 0.10.206 and its `model_fields` read (the HTTP resource's `oauth2_refresh_token` and `paginate()` and the Redshift resource's `execute_query` were also executed: `tests/test_registry_adoption.py`), and the emitted `defs.yaml` was loaded by Dagster (`dg list defs`); **read** = taken from source or README only.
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
| `binary-simpleread` (File Reader) | 18 | `sl.read_url`: `s3://` (boto3, or an S3 resource's client), `http(s)://` (requests, or an HTTP resource's session), `file:///` local. A path with no scheme, `sldb:///` or `plexfs:/` is SnapLogic's own file store: mapped to the directory in `SNAPLOGIC_FILE_ROOT` and flagged as a migration decision | other schemes (sftp, azure, hdfs) raise; `SFTPResourceComponent` exists (run) |
| `binary-write` (File Writer) | 21 | `sl.write_url`: local and `s3://`; `fileAction` OVERWRITE only; `createDir` | the writer's result view (for example `output101`) raises; other schemes raise |

### Services (resource-first)

| Class | Snaps | Account class | Registry resource (run) | What is emitted |
|---|---:|---|---|---|
| `apisuite-httpclient` (HTTP Client) | 21 | headerauth, httpoauth2, basicauth, restbasicauth | `HTTPResourceComponent` (no `base_url`: optional since 0.10.206; `auth_type` basic, `oauth2_refresh_token` for an OAuth2 account, or `auth_header_env_var`) | session from the resource, one call per input document, output `{entity, original, statusCode}` (inferred from how the corpus uses `$entity` and `$original`); only bodyless requests; `pagination` with `$entity.<dotted path>` nextUrl and hasNext expressions goes through the resource's `paginate()` (one output document per page; run against a local server), other pagination expressions and entity bodies raise; non-2xx fails the op |
| `sqlserver-insert` | 6 | sqlserverdatabaseaccount | `MssqlResourceComponent` | `sl.insert_rows` through SQLAlchemy into an existing table; `createTable` is a TODO (6 of 6 snaps set it) |
| `redshift-insert` | 2 | redshiftdatabaseaccount | `RedshiftResourceComponent` (builds without dagster-aws and psycopg2 since 0.10.206; a real call needs both) | one parameterized `INSERT` through the resource's `execute_query(sql, params)` (psycopg2 binds the values; SQL and parameters run against a faked client, no cluster); the table must exist |
| `rest-get` | 3 | restbasicauthaccount | `HTTPResourceComponent` | stub (pagination semantics not verified) |
| ELT snaps, Salesforce, MongoDB, Slack, SMTP, LLM snaps | see `snap-frequency.md` | listed in `CONNECTIONS.md` | `SnowflakeResourceComponent`, `SalesforceResourceComponent`, `SlackResourceComponent`, `SMTPResourceComponent`, `OpenAIResourceComponent`, `AzureOpenAIResourceComponent` import (fields run); `MongoDBResourceComponent` exists but is a placeholder without pymongo (read only) | stub or unsupported: the Account row is documented in `CONNECTIONS.md`, the snap is not converted. A resource component is emitted only when a converted snap uses it |

### Orchestration inside SnapLogic

| Class | Snaps | Status |
|---|---:|---|
| `flow-pipeexec` (Pipeline Execute) | 22 | stub: calling a sibling pipeline needs the pipeline graph across files |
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
