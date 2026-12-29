# Reading SnapLogic exports

A pipeline export (`.slp`) is JSON, and so is a task export (`.slt`, [below](#task-exports)). Read them with any JSON reader; never run anything from them. What follows was observed in about 330 public exports and SnapLogic's public Snap documentation. A key marked *unconfirmed* was not seen in any public export: if a snap holds a value under a key you cannot place, do not guess what it does; make the snap a loud stub that names the key and ask the pipeline's owner.

## Contents

- [Top level](#top-level)
- [Snaps, settings, views, links](#snaps-settings-views-links)
- [Accounts](#accounts)
- [Pipeline parameters, error pipeline](#pipeline-parameters-error-pipeline)
- [Settings by snap](#settings-by-snap)
- [Task exports](#task-exports)
- [What the export does not hold](#what-the-export-does-not-hold)

## Top level

| Key | What |
|---|---|
| `snap_map` | instance id -> snap. A file without it is not a pipeline export: report it |
| `link_map` | link id -> link |
| `property_map` | the pipeline's own `info` (`label`, `author`), `error`, `input` / `output` (open views), `settings` |
| `render_map` | canvas layout: ignore |
| `class_id` + `class_version` (classic) or `class_fqid` (`com-snaplogic-pipeline_9`), `snode_id`, `path_id`, `target_runtime` (newer) | `path_id` holds the project path (`/org/space/project`) when present |
| `ai_map`, `flow_map` | ignore |

The pipeline's name is usually `property_map.info.label.value`, sometimes empty: then use the file name.

## Snaps, settings, views, links

A snap: `class_id` (`com-snaplogic-snaps-<family>-<snap>`, for example `com-snaplogic-snaps-transform-datatransform` is the Mapper), `class_version`, `instance_id`, and `property_map`:

- `info.label.value`: the label the developer gave it (use it in names and the header).
- `settings`: each leaf is `{"value": ..., "expression": true|false}`. `expression: true` means the value is a SnapLogic expression ([expressions.md](expressions.md)); otherwise it is a literal, even when it looks like `$x`. Tables (lists of rows) hold rows whose cells are again `{value, expression}`.
- `input`, `output`, `error`: the views, keyed by view id (`input0`, `output0`, `output1`, `error0`), each with a `label` and `view_type` (`document` or `binary`).
- `error.error_behavior.value`: `fail` (stop the pipeline), `continue` (send the document to the error view and go on) or `ignore` (discard it and go on). Record it per snap: it decides the failure semantics.
- `settings.execution_mode`: `Validate & Execute` and `Execute only` both run in a real run. **`Disabled` does not run, and neither does any snap downstream of it** (documented). List a disabled snap and everything only it feeds as `dropped: disabled in SnapLogic`; do not convert it. A snap with no links at all is a leftover on the canvas: drop it the same way, unless it is the pipeline's only snap.
- `account.account_ref.value`: the account (below).

View ids are not always numbered in order: a view added later is `output101`, `input101`; database snaps use `inputRows` / `outputRows`, some HTTP Client versions `outputResponse`. Always follow the link's view ids, and read a view's `label` for the name other settings use for it.

A link: `src_id`, `src_view_id`, `dst_id`, `dst_view_id`, optional `isGoto` and `link_label`. Streams are documents (JSON objects) on document views and binary blobs (content plus headers) on binary views. A view with no link is open: on a pipeline called by Pipeline Execute, an open input view takes documents from the parent and an open output view returns them. Goto links can form cycles: a cycle is a finding.

Order of a stream is the order documents arrive. SnapLogic does not document the order Union or a multi-input snap produces across inputs: do not rely on one.

## Accounts

`account.account_ref.value` holds `label` (the account's name in SnapLogic) and `ref_class_id` (its kind, for example `com-snaplogic-snaps-redshift-redshiftdatabaseaccount`, `...-apisuite-headerauth`, `...-salesforce-salesforceoauth2account`). **An account's credentials are never in the export**, and none should end up in the migration. Other settings can hold one all the same: a header value, a JSON Generator's text, a Script body, a parameter default, the `llfeed_token` of a task export. Treat each as a secret: `<redacted>` in the spec, an environment variable name in the code. Some snaps name their account by an expression (`account_ref` is a plain string such as `_ORACLE_ACCT`, a pipeline parameter): the kind then comes from the snap's family (oracle, jdbc, mysql, postgres, databricks, sqlserver, redshift, snowflake, email, s3).

## Pipeline parameters, error pipeline

`property_map.settings`:

- `param_table`: rows of `key`, `value` (the default), `data_type`, `required`, `capture`, `description`. An expression reads parameter `limit` as `_limit`. **Parameter values are always strings** (documented): `$price >= _min` compares text when `$price` is text too, so `"5.95" >= "40"` is true. Keep that result and report it as a likely bug; do not turn it into numbers silently.
- `error_pipeline`: the pipeline that runs when a snap fails (by name or path), and `error_param_table`: what it is passed.
- `imports`: expression libraries (`.expr` files) the expressions call as `lib.<name>.<fn>`: ask for those files.
- `suspendable`, `cache_pipelines`, `test_pipeline`, `tags`: record, usually no counterpart.

## Settings by snap

Class suffix after `com-snaplogic-snaps-`. Keys confirmed from public exports unless marked.

| Snap | Class | Settings |
|---|---|---|
| File Reader | `binary-simpleread` | `filePath` (URL: `s3://`, `sftp://`, `http(s)://`, `file:///`; no scheme, `sldb:///` or `plexfs:/` = SnapLogic's own file store). Binary output |
| File Writer | `binary-write` | `filename`, `fileAction` (`OVERWRITE`, `APPEND`, `IGNORE`, `ERROR`), `createDir`, `writeEmptyFile` (off: a zero-byte file is not written), `writeHeader` (a second file, `<name>.header`). Binary input |
| S3 File Reader / Writer | `binary-s3filereader`, `binary-s3filewriter` | as File Reader / Writer on an `s3://` path (SnapLogic also writes `s3:///bucket@endpoint/key`) |
| S3 Upload / Download | `s3-s3upload`, `s3-s3download` | `bucket`, `objectKey`; `acl`, `cannedACL`, `userDefinedMetadata`, `objectTags`, `versionId` |
| File Delete, Directory Browser | `binary-delete`, `binary-directorybrowser` | `deleteAction`; `Directory`, `Filter` |
| CSV Parser | `transform-csvparser` | `delimiter`, `quoteCharacter`, `containsHeader`, `skipLines`, `columnList` (rows `columns`), `ignoreEmptyData`. Every value comes out as a string |
| CSV Formatter | `transform-csvformatter` | `delimiter`, `quoteCharacter`, `quoteMode` (`ALL`, `MINIMAL`), `writeHeader`, `useDefinedHeader`, `writeBOM`, `newlineCharacter`. The header is the first document's keys |
| JSON Parser / Formatter | `transform-jsonparser`, `transform-jsonformatter` | `arrayElementsAsDocuments`, `jsonFilterPath`, `jsonLines`; `contentPath`, `formatSingleDocument`, `jsonLines`, `prettyPrint` |
| JSON Generator | `transform-jsongenerator` | `editable_content` (JSON text, treated as a Velocity template: lines starting `##` are comments), `arrayElementsAsDocuments`, `passThroughProp` (input document under `original`) |
| JSON Splitter | `transform-jsonsplitter` | `path` (`$.a[*]`, `$a[*]`, `jsonPath($, "a[*]")`), `includePaths` (rows `includePath`), `includeParents`, `excludeList`, `showNullValues`, `nullSafeAccess` |
| XML Parser / Formatter | `transform-xmlparser`, `transform-xmlformatter` | `SplitterExpression` (an element name or `/path`) |
| Excel Parser / Formatter | `transform-excelparser`, `transform-excelformatter` | sheet by index or name, header row; `convertNumericString` |
| Mapper | `transform-datatransform` | `transformations` (an object, sometimes a JSON string) with `mappingRoot` (`$` usually) and `mappingTable` rows `{expression: {value, expression}, targetPath: {value}}`; `passThrough` (copy the input document first); `nullSafeAccess` (a missing field reads as null) |
| Structural Transform | `transform-structuraltransform` | `mappingTable` move / copy rows; `passThrough` |
| Conditional | `transform-conditional` | `conditionalTable` rows `conditionalExpression`, `returnValue`, `targetPath`; `evaluateAll`; `defaultValueTable` (one object, not rows: `defaultValue`, `defaultValuePath`) |
| Filter | `flow-filter` | `filterExpression`, `nullSafeAccess` |
| Router, Binary Router | `flow-router`, `flow-binaryrouter` | `routes` rows `expression`, `outputViewName`; `firstMatch`. **`outputViewName` is the label of the output view**: find the view with that `label` in `property_map.output`, then the link whose `src_view_id` is that view's id (the third route is often `output101`, not `output2`). Two names can differ from every label (a renamed view): then match them in order and declare it. What happens to a document no route matches is not documented: treat it as a decision |
| HTTP Router | `flow-httprouter` | `routes` rows `requestMethod`, `outputViewName`: the request's method picks the view. Belongs to a triggered or Ultra API pipeline |
| Copy | `flow-copy` | none: every output view gets the same documents |
| Union | `flow-union` | none: all inputs concatenated, order across inputs undocumented |
| Gate | `flow-gate` | `outputDocContent` (`All input documents`: one document keyed by input view label; `Document count and first document for each input`; `Document count and final document for each input`), `ignoreEmptyStream` |
| Head, Tail | `flow-head`, `flow-tail` | `numberOfDocs`, `offset`; Tail `numOfDocs`, `offset` |
| Sequence | `transform-sequence` | `initialValueProp`, `stepValueProp`, `numberOfDocumentsProp`, pass through |
| Exit | `flow-exit` | `KeyThresholdLimit`, `KeyErrorMsg`: fail when more documents than the limit arrive |
| Document consumer | `com-snaplogic-docconsumer` | none: swallows its input |
| Data Validator | `flow-datavalidator` | `constraintMappings` rows `sourcePath` (a path, sometimes `jsonPath($, "a[*].b")`), `constraint` (`Required`, `Type`, `Pattern`, `Minimum`, `Maximum`, `MinLength`, `MaxLength`), `constraintValue`; `standardizeErrorOutput`, `validateJsonPath`. Invalid documents go to the error view |
| Sort | `transform-sort` | `sortPaths` rows `sortPath`, `sortOrderInd` (`ascending`, `descending`, or `global` = use the snap's `sortOrder`); `sortOrder`; `nullGreater`, `nullSafeAccess` |
| Aggregate | `transform-aggregate` | `groupByFields` rows `fieldPath`, `fieldName`; `aggregateFields` rows `function` (SUM, COUNT, MIN, MAX, AVG, FIRST, LAST, CONCAT, COUNT_DISTINCT, UNIQUE_CONCAT), `field`, `resultField`; `integerMode` |
| Group By Fields | `transform-groupbyfields` | `fields` rows `field`, `targetField` |
| Group By N | `transform-groupbyn`, `grouper` | `groupSize` (0 = all), `minGroupSize`, `targetField` |
| Multi Join (Join) | `transform-multijoin` | `joinType` (Inner, Left outer, Outer, Merge), `joinPaths` rows `leftPath`, `rightPath`, `rightInputView` (the input view's *label*), `sortedStreams` (`Ascending`, `Descending`, `Unsorted`), `nullSafeAccess`, `noMatchData`. With `Merge` the join paths are ignored |
| Binary to Document / Document to Binary | `transform-binarytodocument`, `transform-documenttobinary` | `codec` (`NONE`, `ENCODE_BASE64`, `DECODE_BASE64`, `BYTE_ARRAY`, `DOCUMENT`), `binaryHeaderProps` rows `expression`, `targetPath` |
| HTTP Client | `apisuite-httpclient` | `httpMethod`, `uri`, `header` rows (`headerNameProp`, `headerValProp`), `queryParam` rows (`paramKeyProp`, `paramValProp`), `httpEntity.entityType` (`none`, `raw`, others) and `rawEntity`, `clientProperties.connection.readTimeout`, `clientProperties.outputProps.errorRespToErrorview` (default off), `clientProperties.outputProps.extractEntity` and `extractEntityPath` (what the output document is: [snap-rules.md](snap-rules.md#http-output)), `clientProperties.outputProps.responseType` (`JSON`, ...), `clientProperties.retry` (`maxRetry` 5, `retryInterval` 3, `retryCondition`, `autoRetry429`), `pagination.hasNext`, `pagination.nextUrl`, `pagination.maxPage`, `pagination.reuseParamsForPagination`, override headers / params / URI |
| REST Get / Post / Put / Patch / Delete | `rest-get`, `rest-post`, `rest-put`, `rest-patch`, `rest-delete` | `serviceUrl`, `header` rows (`headerKey`, `headerValue`), `queryParams` rows (`queryParam`, `queryParamValue`), `entity`, `timeout`, `hasNext`, `nextUrl`, `processArray`, `rawData`, `responseEntityType` (`DEFAULT`, `TEXT`, `BINARY`), `showAllHeaders`; uploads `uploadFile`, `uploadFiles`, `uploadBodyType` |
| Salesforce Read | `salesforce-read` | `objectType`, `salesforceApi` (REST or Bulk), `passThrough`, `ignoreEmptyResult`, `includeDeleted`, `processDateTime`, `batchSize`, `serviceVersion`, `whereClause`, `orderbyClause`, `limitClause`, `matchDataType`, `usePkChunking`, `columnLimit`, `columnOffset`. The output fields key is *unconfirmed* |
| Salesforce SOQL | `salesforce-query` | the query (key *unconfirmed*: the one setting holding `SELECT ... FROM`), `includeDeleted` |
| Salesforce Create | `salesforce-create` | `objectType`, `salesforceApi` (Bulk is the documented default), `passThrough` |
| `<db>` Select (Redshift, SQL Server, PostgreSQL, MySQL, Oracle, JDBC) | `<db>-select` | `schemaName`, `tableName` (SQL text, often already quoted and qualified: `"public"."employees"`), `whereClause`, `limitRows`, `limitOffset`, `matchDataTypes`, `passThrough`, `ignoreEmptyResult`, `fetchOutputFieldsInSchema`; `outputFields`, `orderBy` rows *unconfirmed* |
| Redshift / SQL Server / Oracle / JDBC / MySQL / PostgreSQL / Databricks / Snowflake Execute | `<db>-execute` | `sqlStatement` (Databricks Multi Execute: `sqlStatements`), `queryType` (`Auto`, `Read`, `Write`), `autoCommit`, `passThrough`, `ignoreEmptyResult` |
| SQL Server Delete | `sqlserver-delete` | `deleteCondition` |
| Redshift Delete | `redshift-delete` | table; the condition key *unconfirmed* |
| `<db>` Insert | `<db>-insert` | `schemaName`, `tableName`, `createTable`, `preserveCaseSensistiveness` (Preserve case sensitivity, spelled so), Snowflake `isIcebergTable` |
| Email Sender | `email-emailsender` | `to`, `cc`, `bcc`, `from`, `subject`, `body`, `emailType` (HTML or text), `attachments`, `tableDataPath`, `batchSize`, `passThrough` |
| Pipeline Execute | `flow-pipeexec` | `pipeline` (a path `/org/space/project/name`, a bare name, or an expression), `params` rows `paramName`, `paramValue`, `reuse`, `batchSize`, `poolSize` |
| Pipeline Loop | `flow-pipeloop` | `pipeline` (the child), `params` rows, `loopOptions` holding `iterationLimit`, `stopCondition`, `debugIterationOutput` (no public export: keys from the full edition's converter, treat as *unconfirmed* if they differ) |
| ELT Select | `elt-eltselect` | `databaseName`, `schemaName`, `tableName`, or `enableSqlQuery` with `sqlQuery` |
| ELT Load | `elt-eltload` | `databaseName`, `schemaName`, `tableName`, `loadAction` (`Drop and Create table`, `Overwrite existing table`, `Append rows to existing table`), `columnList` rows (`columns`, `dataType`, `alterColumnModifier`), `fileFormatType`, `fileFormatOptionList` rows (`fileFormatOption`, such as `SKIP_HEADER = 1`), `fileList` rows (`file`), `filePattern`, `cloudStoragePath`, `validationMode`. `encryptType` / `kmsKey` can hold a key: a secret |
| ELT SCD2 | `elt-eltscd2` | `databaseName`, `schemaName`, `tableName`, `naturalKeysProp` rows, `causeHistorizationFieldsProp` rows (the tracked columns), `scdFieldsProp` rows (`meaningProp` such as `Current row`, `Start date of current row`; `fieldProp`; `valueProp`), `scdAutoHistorizeFieldsProp` rows (order), `nullHandlingProp`, `invalidRowHandlingProp`, `scdTableActionProp` |
| ELT Transform and other ELT snaps | `elt-*` | build or run SQL in a warehouse |
| Script | `script-*` | `language`, `execution_mode`, `script` / `editable_content` (the body). A ScriptHook (`input.hasNext()`, `output.write`, `error.write`) can run unchanged through `run_script_hook` (mapping.md); anything else: read it, reimplement it |

Not listed: read the snap's page in SnapLogic's documentation (docs-snaplogic.atlassian.net) and a real export of it before converting it.

## Task exports

A project exported to Git also holds one `.slt` file per task (JSON). Look for them before asking for a schedule.

| Key | What |
|---|---|
| `job_name`, `note` | the task's name |
| `parameters.pipeline_path` | the pipeline it runs (a name or path) |
| `parameters.pipeline_parameters` | values that override the pipeline's defaults: they go in the job's or schedule's run config. Several tasks on one pipeline: the job named after the pipeline keeps the export's defaults, and each task with its own values is a schedule (or, when triggered, a second job named after the task) that passes them |
| `parameters.enabled`, `parameters.snaplex_path`, `parameters.notification` (`recipients`, `states`), `max_in_flight`, `execution_timeout` | record; notifications become alerts |
| `schedule.repeat` | `by: cron` with `cron` (`minute`, `hour`, `day`, `month`, `day_of_week`): write `"<minute> <hour> <day> <month> <day_of_week>"`. `blackout_dates`, `ends` (`end_date`, `occurrences`), `every`: Dagster schedules have none of these: declare each, or skip the tick in the schedule function |
| `schedule` with `start_date` / `start_time` and no `repeat` | runs **once**, in the past: no schedule, a finding |
| `schedule: {}` | not scheduled: a triggered (or Ultra) task. `trigger_type` says `ScheduleTrigger` for these too, so do not rely on it |
| `schedule.time_zone` | the schedule's timezone; old names such as `US/Eastern` become `America/New_York` |
| `parameters.llfeed_token` | the **bearer token** that lets anyone run the task: a secret. Never copy it into the spec, code or report; tell the owner it is in the repository so they can replace it |

## What the export does not hold

The `.slp` alone does not say which task (triggered, scheduled or Ultra) runs the pipeline or when (see [Task exports](#task-exports)); no export holds the invocation URL, account credentials and which system each account points at; the Snaplex a pipeline runs on; run history. Ask for them (SKILL.md, step 1).
