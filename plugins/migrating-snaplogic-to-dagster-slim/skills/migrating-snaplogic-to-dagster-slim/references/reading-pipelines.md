# Reading SnapLogic exports

A pipeline export (`.slp`) is JSON. Read it with any JSON reader; never run anything from it. What follows was observed in about 230 public exports and SnapLogic's public Snap documentation. A key marked *unconfirmed* was not seen in any public export: if a snap holds a value under a key you cannot place, do not guess what it does; make the snap a loud stub that names the key and ask the pipeline's owner.

## Contents

- [Top level](#top-level)
- [Snaps, settings, views, links](#snaps-settings-views-links)
- [Accounts](#accounts)
- [Pipeline parameters, error pipeline](#pipeline-parameters-error-pipeline)
- [Settings by snap](#settings-by-snap)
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
- `error.error_behavior.value`: `fail` (stop the pipeline), `continue` (log and go on), or route to the error view. Record it per snap: it decides the failure semantics.
- `account.account_ref.value`: the account (below).

A link: `src_id`, `src_view_id`, `dst_id`, `dst_view_id`, optional `isGoto` and `link_label`. Streams are documents (JSON objects) on document views and binary blobs (content plus headers) on binary views. A view with no link is open: on a pipeline called by Pipeline Execute, an open input view takes documents from the parent and an open output view returns them. Goto links can form cycles: a cycle is a finding.

Order of a stream is the order documents arrive. SnapLogic does not document the order Union or a multi-input snap produces across inputs: do not rely on one.

## Accounts

`account.account_ref.value` holds `label` (the account's name in SnapLogic) and `ref_class_id` (its kind, for example `com-snaplogic-snaps-redshift-redshiftdatabaseaccount`, `...-apisuite-headerauth`, `...-salesforce-salesforceoauth2account`). **No credentials are ever in the export**, and none should end up in the migration. Some snaps name their account by an expression (`account_ref` is a plain string such as `_ORACLE_ACCT`, a pipeline parameter): the kind then comes from the snap's family (oracle, jdbc, mysql, postgres, databricks, sqlserver, redshift, snowflake, email, s3).

## Pipeline parameters, error pipeline

`property_map.settings`:

- `param_table`: rows of `key`, `value` (the default), `data_type`, `required`, `capture`, `description`. An expression reads parameter `limit` as `_limit`.
- `error_pipeline`: the pipeline that runs when a snap fails (by name or path), and `error_param_table`: what it is passed.
- `imports`: expression libraries (`.expr` files) the expressions call as `lib.<name>.<fn>`: ask for those files.
- `suspendable`, `cache_pipelines`, `test_pipeline`, `tags`: record, usually no counterpart.

## Settings by snap

Class suffix after `com-snaplogic-snaps-`. Keys confirmed from public exports unless marked.

| Snap | Class | Settings |
|---|---|---|
| File Reader | `binary-simpleread` | `filePath` (URL: `s3://`, `sftp://`, `http(s)://`, `file:///`; no scheme, `sldb:///` or `plexfs:/` = SnapLogic's own file store). Binary output |
| File Writer | `binary-write` | `filename`, `fileAction` (`OVERWRITE`, `APPEND`, `IGNORE`, `ERROR`), `createDir`, `writeHeader`. Binary input |
| S3 File Reader / Writer | `binary-s3filereader`, `binary-s3filewriter` | as File Reader / Writer on an `s3://` path (SnapLogic also writes `s3:///bucket@endpoint/key`) |
| S3 Upload / Download | `s3-s3upload`, `s3-s3download` | `bucket`, `objectKey`; `acl`, `cannedACL`, `userDefinedMetadata`, `objectTags`, `versionId` |
| File Delete, Directory Browser | `binary-delete`, `binary-directorybrowser` | `deleteAction`; `Directory`, `Filter` |
| CSV Parser | `transform-csvparser` | `delimiter`, `quoteCharacter`, `containsHeader`, `skipLines`, `columnList` (rows `columns`), `ignoreEmptyData`. Every value comes out as a string |
| CSV Formatter | `transform-csvformatter` | `delimiter`, `quoteCharacter`, `quoteMode` (`ALL`, `MINIMAL`), `writeHeader`, `useDefinedHeader`, `writeBOM`, `newlineCharacter`. The header is the first document's keys |
| JSON Parser / Formatter | `transform-jsonparser`, `transform-jsonformatter` | `arrayElementsAsDocuments`, `jsonFilterPath`, `jsonLines`; `contentPath`, `formatSingleDocument`, `jsonLines`, `prettyPrint` |
| JSON Generator | `transform-jsongenerator` | `editable_content` (JSON text, possibly a Velocity template), `arrayElementsAsDocuments` |
| JSON Splitter | `transform-jsonsplitter` | `path` (`$.a[*]`, `$a[*]`, `jsonPath($, "a[*]")`), `includePaths` (rows `includePath`), `includeParents`, `showNullValues`, `nullSafeAccess` |
| XML Parser / Formatter | `transform-xmlparser`, `transform-xmlformatter` | `SplitterExpression` (an element name or `/path`) |
| Excel Parser / Formatter | `transform-excelparser`, `transform-excelformatter` | sheet by index or name, header row; `convertNumericString` |
| Mapper | `transform-datatransform` | `transformations` (an object, sometimes a JSON string) with `mappingRoot` (`$` usually) and `mappingTable` rows `{expression: {value, expression}, targetPath: {value}}`; `passThrough` (copy the input document first); `nullSafeAccess` (a missing field reads as null) |
| Structural Transform | `transform-structuraltransform` | `mappingTable` move / copy rows; `passThrough` |
| Conditional | `transform-conditional` | `conditionalTable` rows (condition, `returnValue`, `targetPath`), `evaluateAll`, `defaultValueTable` |
| Filter | `flow-filter` | `filterExpression`, `nullSafeAccess` |
| Router | `flow-router` | `routes` rows `expression` (and output view), `firstMatch`. Route *i* writes to output view `output<i>` in table order. What happens to a document no route matches is not documented: treat it as a decision |
| Copy | `flow-copy` | none: every output view gets the same documents |
| Union | `flow-union` | none: all inputs concatenated, order across inputs undocumented |
| Gate | `flow-gate` | output mode (all input documents: one document keyed by input view), `ignoreEmptyStream` |
| Head | `flow-head` | `numberOfDocs`, `offset` |
| Exit | `flow-exit` | `KeyThresholdLimit`, `KeyErrorMsg`: fail when more documents than the limit arrive |
| Document consumer | `com-snaplogic-docconsumer` | none: swallows its input |
| Data Validator | `flow-datavalidator` | `constraintMappings` rows `sourcePath`, `constraint` (`Required`, `Type` seen), `constraintValue`. Invalid documents go to the error view |
| Sort | `transform-sort` | `sortPaths` rows `sortPath`, `sortOrderInd`; `nullGreater` |
| Aggregate | `transform-aggregate` | `groupByFields` rows `fieldPath`, `fieldName`; `aggregateFields` rows `function` (SUM, COUNT, MIN, MAX, AVG, FIRST, LAST, CONCAT, COUNT_DISTINCT, UNIQUE_CONCAT), `field`, `resultField`; `integerMode` |
| Group By Fields | `transform-groupbyfields` | `fields` rows `field`, `targetField` |
| Group By N | `transform-groupbyn`, `grouper` | `groupSize` (0 = all), `minGroupSize`, `targetField` |
| Multi Join (Join) | `transform-multijoin` | `joinType` (Inner, Left outer, Outer, Merge), `joinPaths` rows `leftPath`, `rightPath`, `rightInputView` (the input view's *label*), `nullSafeAccess`, `noMatchData` |
| Binary to Document / Document to Binary | `transform-binarytodocument`, `transform-documenttobinary` | codec (`NONE`, `BASE64` / `ENCODE_BASE64`, `BYTE_ARRAY`, `DOCUMENT`), `binaryHeaderProps` |
| HTTP Client | `apisuite-httpclient` | `httpMethod`, `uri`, `header` rows (`headerNameProp`, `headerValProp`), `queryParam` rows (`paramKeyProp`, `paramValProp`), `httpEntity.entityType` (`none`, `raw`, others) and `rawEntity`, `clientProperties.connection.readTimeout`, `clientProperties.outputProps.errorRespToErrorview` (default off), `pagination.hasNext`, `pagination.nextUrl`, `pagination.maxPage`, `pagination.reuseParamsForPagination`, override headers / params / URI |
| REST Get / Post | `rest-get`, `rest-post` | `serviceUrl`, `header` rows (`headerKey`, `headerValue`), `timeout`, `hasNext`, `nextUrl`; `queryParams` rows (*unconfirmed*), `processArray`, `rawData` |
| Salesforce Read | `salesforce-read` | `objectType`, `salesforceApi` (REST or Bulk), `passThrough`, `ignoreEmptyResult`, `includeDeleted`, `processDateTime`, `batchSize`, `serviceVersion`. Output fields, WHERE, ORDER BY, limit and offset keys *unconfirmed* |
| Salesforce SOQL | `salesforce-query` | the query (key *unconfirmed*: the one setting holding `SELECT ... FROM`), `includeDeleted` |
| Salesforce Create | `salesforce-create` | `objectType`, `salesforceApi` (Bulk is the documented default), `passThrough` |
| Redshift / SQL Server Select | `redshift-select`, `sqlserver-select` | `schemaName`, `tableName`, `whereClause`, limit / offset; `outputFields`, `orderBy` rows *unconfirmed* |
| Redshift / SQL Server / Oracle / JDBC / MySQL / PostgreSQL / Databricks / Snowflake Execute | `<db>-execute` | `sqlStatement` (Databricks Multi Execute: `sqlStatements`) |
| SQL Server Delete | `sqlserver-delete` | `deleteCondition` |
| Redshift Delete | `redshift-delete` | table; the condition key *unconfirmed* |
| `<db>` Insert | `<db>-insert` | `schemaName`, `tableName`, `createTable`, `preserveCaseSensistiveness` (Preserve case sensitivity, spelled so), Snowflake `isIcebergTable` |
| Email Sender | `email-emailsender` | `to`, `cc`, `bcc`, `from`, `subject`, `body`, `emailType` (HTML or text), `attachments`, `tableDataPath`, `batchSize`, `passThrough` |
| Pipeline Execute | `flow-pipeexec` | `pipeline` (a path `/org/space/project/name`, a bare name, or an expression), `params` rows `paramName`, `paramValue`, `reuse`, `batchSize`, `poolSize` |
| Pipeline Loop | `flow-pipeloop` | `pipeline` (the child), `params` rows, `loopOptions` holding `iterationLimit`, `stopCondition`, `debugIterationOutput` (no public export: keys from the full edition's converter, treat as *unconfirmed* if they differ) |
| ELT Select / Transform / Load / SCD2 | `elt-*` | build or run SQL in a warehouse |
| Script | `script-*` | `language`, `execution_mode`, `script` / `editable_content` (the body). A ScriptHook (`input.hasNext()`, `output.write`, `error.write`) can run unchanged through `run_script_hook` (mapping.md); anything else: read it, reimplement it |

Not listed: read the snap's page in SnapLogic's documentation (docs-snaplogic.atlassian.net) and a real export of it before converting it.

## What the export does not hold

The task (triggered, scheduled or Ultra) that runs a pipeline, its schedule and its invocation URL; account credentials and which system each account points at; the Snaplex a pipeline runs on; run history. Ask for them (SKILL.md, step 1).
