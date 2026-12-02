# SnapLogic to Dagster mapping (foundation)

Scope: the most frequent snap classes in the corpus (`snap-frequency.md`, 487 snaps, 89 classes, public samples only). Snap names come from the default labels users left on snaps in those samples (for example class `...transform-datatransform` is labelled "Mapper" in 43 snaps); no SnapLogic documentation page was consulted for behavior, so the Dagster targets below are **proposals based on the setting names seen in samples**, not verified equivalences.

Legend.
- Tier: **observe** (registry `SnapLogicProjectComponent` watches runs; SnapLogic still executes), **bridge** (Dagster invokes the SnapLogic task, SnapLogic still executes), **native** (Dagster executes; needs a converter, which does not exist yet).
- Verdict: **MECH** (a converter could do it deterministically from the settings), **JUDG** (needs a person or model to decide), **manual** (no automatic route; rewrite by hand).
- Registry check: **run** = the class was imported from the installed `dagster-community-components` 0.10.200 (`~/airflow-eval-scratch/venvs/reg200/bin/python`) and its declared fields read from `model_fields`; **read** = taken from a README, schema.json or source only. Neither means the component's behavior was exercised against a SnapLogic estate. Nothing in this table has been executed end to end.

## Tier 1 (observe and bridge): what exists today

| SnapLogic construct | Dagster target | Tier | Verdict | Registry check |
|---|---|---|---|---|
| Triggered Task (invoked by URL) | `SnapLogicProjectComponent` `tasks[]` (`name`, `invoke_url`, `project_path`, `execution_mode` sync or poll) | bridge | MECH (needs the task URL from the customer, which cannot be derived from the export) | run: component imports, a one-task config validates (demo_mode defaults true, execution mode sync); read: README, schema.json, component.py. Not run against a live org |
| Run history of any pipeline | same component, `polling_sensor: true` (runtime API, `AssetObservation` per completed run) | observe | MECH | read (component README says the runtime API shape is documented but should be verified against the tenant) |
| Account (connection) | no Dagster object; credentials are not in the `.slp`. The component takes `email_env_var`, `password_env_var` or `jwt_token_env_var` | observe, bridge | MECH | run (field names) |

The `.slp` file is not needed for tier 1; only the task list and URLs are.

## Tier 2 (native): per snap class

Dagster targets follow the resource-first rule: a snap that CALLS a service gets a `*_resource` component for its Account, and the call is plain Python in an asset. Pure data-shaping snaps become plain Python (pandas or similar) inside the asset, not separate assets, unless lineage needs them.

### Data shaping (no external service)

| Class (suffix after `com-snaplogic-snaps-`) | Snaps | What the samples show (settings) | Dagster target | Tier | Verdict | Registry check |
|---|---:|---|---|---|---|---|
| `transform-datatransform` (Mapper) | 88 | `transformations`, `passThrough`, `nullSafeAccess`; per-field expressions (31% of snaps carry at least one expression setting) | Python in the asset body; the expression language is SnapLogic's own and needs a translator | native | JUDG (MECH only for pure field renames and copies) | `FieldMapperComponent` fields run; its behavior vs Mapper not compared |
| `flow-router` (Router) | 21 | `routes`, `firstMatch`, `filterExpression` | branching in Python, or `RouterComponent` | native | JUDG | `RouterComponent` fields run (`routes`, `exclusive`) |
| `flow-filter` (Filter) | 15 | `filterExpression` | Python filter, or `FilterComponent` (`condition`) | native | JUDG (expression translation) | `FilterComponent` fields run |
| `flow-copy` (Copy) | 16 | none beyond execution_mode | fan-out of one result to several consumers: Dagster dependencies | native | MECH | n/a |
| `flow-union` (Union) | 15 | none | concatenation in Python, or `DataframeUnion` | native | MECH | `DataframeUnion` fields run |
| `transform-multijoin` (Join) | 11 | `joinPaths`, `joinType`, `noMatchData` | merge in Python, or `DataframeJoin` (`how`, `left_on`, `right_on`) | native | JUDG (join path syntax) | `DataframeJoin` fields run |
| `transform-jsongenerator` | 18 | `editable_content` (a literal document) | a literal in code | native | MECH | n/a |
| `transform-jsonsplitter` | 18 | `path`, `includeParents`, `includePaths` | explode a list at a path in Python | native | JUDG | `JsonFlattenComponent` exists (fields run); semantic match not checked |
| `transform-jsonformatter`, `transform-jsonparser` | 11, 6 | `prettyPrint`, `jsonLines`, `jsonFilterPath` | `json` module | native | MECH | n/a |
| `transform-csvparser`, `transform-csvformatter` | 6, 3 | `delimiter`, `quoteCharacter`, `containsHeader`, `skipLines` | pandas, or `DataframeFromCsvComponent` / `DataframeToCsvComponent` | native | MECH | both fields run |
| `transform-excelparser`, `transform-excelformatter` | 3, 6 | `sheetIndexOrNameProp`, `headerRowProp`; `sheetNameProp`, `writeHeaderProp` | pandas; `DataframeToExcelComponent` for writing | native | JUDG | write component fields run; no read component identified |
| `transform-structuraltransform`, `transform-groupbyn`, `transform-conditional`, `transform-documenttobinary`, `transform-recordreplay`, `flow-head`, `flow-gate` | 3 to 7 each | see snap-frequency | Python | native | JUDG | n/a |

### Files

| Class | Snaps | Settings seen | Dagster target | Tier | Verdict | Registry check |
|---|---:|---|---|---|---|---|
| `binary-simpleread` (File Reader) | 18 | `filePath` (a URL: the scheme decides local, cloud storage or HTTP) | `FileIngestionComponent` (`file_path`, cloud and HTTP auth env vars) or an asset with an S3 or SFTP resource | native | JUDG (depends on the URL scheme) | `FileIngestionComponent` fields run; `S3ResourceComponent` and `SFTPResourceComponent` exist |
| `binary-write` (File Writer) | 21 | `filename`, `fileAction`, `createDir`, `retries` | `DataframeToCsvComponent`, `DataframeToJsonComponent`, `DataframeToS3Component`, or Python | native | JUDG | fields run |

### Services (resource-first)

| Class | Snaps | Account class seen | Dagster target | Tier | Verdict | Registry check |
|---|---:|---|---|---|---|---|
| `apisuite-httpclient` (HTTP Client), `rest-get` (REST Get) | 21, 3 | `headerauthaccount`, `httpoauth2account`, `basicauthaccount`, `restbasicauthaccount` | `HTTPResourceComponent` (base_url, auth_type, OAuth2 fields) + `requests` call in the asset; `RestApiIngestionComponent` / `OAuthRestIngestionComponent` when the call is a plain read | native | JUDG (pagination and URL expressions) | resource and both ingestion components: fields run |
| `sqlserver-insert` | 6 | `sqlserverdatabaseaccount` | `MssqlResourceComponent` + insert in the asset | native | JUDG | fields run |
| `redshift-insert` | 2 | `redshiftdatabaseaccount` | `RedshiftResourceComponent` | native | JUDG | fields run |
| `elt-eltload`, `elt-eltscd2` (ELT snaps) | 3, 1 | `elt-eltdatabaseaccount` (Snowflake in the committed samples) | `SnowflakeResourceComponent` + SQL generated from settings; `SnowflakeCopyIntoAssetComponent` for loads from a stage | native | manual for SCD2 (history logic), JUDG for load | both fields run; semantic match not checked |
| `salesforce-read`, `salesforce-create` | 4, 2 | `salesforceoauth2account`, `salesforceaccount` | `SalesforceResourceComponent`; write via `SalesforceRecordUpsertComponent` (upsert, not create: a difference) | native | JUDG | fields run (the `SalesforceIngestionComponent` model exposes no fields to this introspection: read only) |
| MongoDB snaps | not in top 60 | `replicasetmongoaccount` (3 snaps) | `MongoDBResourceComponent` | native | JUDG | exists (run); fields not listed by introspection (read only) |
| `slack` accounts, `smtpaccount` | 1 each | | `SlackResourceComponent`, `SMTPResourceComponent`, `SmtpSendAssetComponent` | native | JUDG | fields run |

### Orchestration inside SnapLogic

| Class | Snaps | Settings seen | Dagster target | Tier | Verdict | Registry check |
|---|---:|---|---|---|---|---|
| `flow-pipeexec` (Pipeline Execute) | 22 | `pipeline`, `params`, `poolSize`, `reuse`, `retryLimit`, `snaplex` | one asset per called pipeline with a dependency, or a call inside the asset; pooled or looped execution maps to Dagster concurrency or dynamic partitions | native | JUDG | n/a |
| `flow-pipeloop` (PipeLoop) | 4 | `loopOptions`, `executionOptions`, `params` | loop in Python, or dynamic partitions | native | manual | n/a |
| Pipeline parameters (`param_table`) | 69 in 29 pipelines | key, default, data_type, required | run config or asset config; defaults preserved | native | MECH | n/a |
| Goto link (`isGoto`) | 17 links | | none identified | native | manual | n/a |
| `error_pipeline`, per-snap `error_behavior` | | | retries, failure sensors; semantics not verified | native | JUDG | n/a |

### AI and agent snaps (a large share of recent public samples)

| Class | Snaps | Dagster target | Tier | Verdict | Registry check |
|---|---:|---|---|---|---|
| `awsbedrock-awsconversefunctiongenerator`, `awsbedrock-*promptgenerator`, `azureopenai-azureopenaipromptgenerator`, `openai-openaipromptgenerator`, `llmutils-*` | 11, 3, 10, 3, 5+3 | LLM call in Python behind `OpenAIResourceComponent` / `AzureOpenAIResourceComponent`; `BedrockConverseAssetComponent` for Bedrock converse | native | manual (tool-use agent graphs are SnapLogic-specific) | fields run |

## Not covered

Every class outside the table above (80+ in the long tail of `snap-frequency.md`), SnapLogic expression-language translation, Snaplex and task scheduling (Scheduled and Triggered Tasks live outside the `.slp`), account credential handling, and any claim about runtime semantics (batching, ordering, error views, memory limits). A converter must not guess these: check a primary source or a real export first and record the result here.
