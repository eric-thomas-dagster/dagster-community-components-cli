# Component coverage: what becomes a registry component, what stays Python

Measured with `dagster-community-components` **0.10.200** (`~/airflow-eval-scratch/venvs/reg200`). Field lists below are `model_fields` read from the installed classes ("read"); nothing here was run against a live Azure service.

## What is measured, and on what

The only corpus in this repository is `tests/fixtures`: 6 factories, 39 pipelines, 111 activities (Microsoft's samples plus the synthetic factory that exercises every translated activity). It is small and was chosen to exercise the converter, so the percentages describe the fixtures, not an estate. The public-repo corpus (584 pipelines, `corpus-results.md`) is not in the repository and was not re-run here; its stub reasons are cited where they matter.

Each activity ends in one of three emissions: a registry-component asset (`defs/<x>/defs.yaml`, loaded by `dg`), generated Python (a call into `runtime.py` inside the pipeline's asset, or control flow), or a loud stub (`ADF-CAVEAT`).

| Emission | Activities | Share |
|---|---|---|
| Registry component | 7 | 6.3% |
| Generated Python | 88 | 79.3% |
| Loud stub | 16 | 14.4% |
| **Total** | **111** | |

Before and after this change: identical, because no emission changed (see "Why nothing was upgraded"). What is new is the per-pipeline score: `migration_manifest.json` units of kind `pipeline` carry `coverage` (`activities`, `component`, `python`, `stub`, `component_share`) and `MIGRATION.md` has a "Component coverage per pipeline" table. `component_share` is components over activities: it measures use of registry components, not how much was translated (a fully translated control-flow pipeline scores 0%).

Why Python is the default: a pipeline is one run with shared state (variables, `activity('x').output`). A component is its own asset, so a pipeline can only be cut around component activities when nothing crosses a cut (`split.py`). That is why control flow and any activity whose output is read later stay in Python regardless of what the registry offers.

## Per-construct table

"Count" is activities in `tests/fixtures`. Emission is today's. The component column names a registry component that could take the construct and says whether it does.

| Construct | Count | Emission today | Registry component (fields read) | Gap |
|---|---|---|---|---|
| SetVariable, AppendVariable, IfCondition, ForEach, Until, Switch, Filter, Wait, Fail, ExecutePipeline | 23, 1, 6, 5, 2, 1, 1, 3, 7, 4 (53) | Python (control flow in `runtime.py`) | none: these are the pipeline, not a service call | not applicable to a component |
| Copy, SQL to SQL (SQL Server family, Postgres, MySQL, Oracle, Snowflake) | 2 of 19 Copy | 1 component (`SQLToDatabaseAssetComponent`), 1 Python (`adf_copy_sql_to_sql`, ineligible) | `sql_to_database_asset`: `source_url_env_var`, `destination_url_env_var`, `source_table`, `source_schema`, `source_query`, `destination_table`, `destination_schema`, `if_exists` (fail, replace, append, upsert), `upsert_key_columns`, `column_mapping`, `chunksize`, `dry_run` | Used when eligible. Stays Python for `preCopyScript` (no such field), a translator (`column_mapping` only renames: ADF copies the mapped columns and drops the rest, the component keeps every column), stored-procedure source or sink, expression-driven tables, and a Copy inside a loop |
| Copy, files to SQL (delimited text, Parquet, JSON, Excel into a table) | 2 | Python (`adf_copy_csv_to_sql`, `adf_copy_frames_to_sql`) | `adls_to_database_asset`: `connection_string_env_var`, `container_name`, `blob_name`, `wildcard`, `recursive`, `table_name`, `schema_name`, `if_exists`, `file_format`, `csv_delimiter`, `header_row`, `csv_quotechar`, `csv_escapechar`, `dtype_mapping`, `pre_copy_script`, `column_mapping`, `dry_run` | Not adopted, because it is not exact: it reads through pandas with default null parsing and type inference (`001` becomes `1`, the text `NA` becomes NULL) where the inline copy reads text and lets the database coerce; no `encoding`, `null_value`, row delimiter or compression; authenticates with a connection string, not the account key, SAS or fsspec options an ADF linked service carries; Azure Blob and ADLS only (S3 and file-server datasets have no equivalent here) |
| Copy, file to file or format conversion; REST to file; SQL to file | 10 (format conversion 4, same-format 3, SQL to JSON 1, SQL to CSV 1, SQL to Parquet 1; REST to file 0) | Python (`adf_copy_files`, `adf_copy_convert`, `adf_copy_sql_to_*`; `adf_copy_rest` not in the fixtures) | none found whose source is configuration: `file_ingestion` reads a file into a DataFrame (`file_path`, `format`, `delimiter`, `azure_*_env_var`), the `dataframe_to_*` sinks take an upstream asset, not a path or a query | A configurable same-format file copy (store, path, wildcard, flatten) |
| Copy, stubs | 5 | stub | none | Dynamics, Salesforce, Jira, SAP, Lakehouse and Warehouse sinks, REST pagination outside the vocabulary (`corpus-results.md`: 11 Dynamics copies in the public corpus) |
| ExecuteSSISPackage | 6 | 1 component, 5 stubs | `ssis_workspace` (`packages`, `assets_by_package`, `package_overrides`, `dry_run`): used | The 5 stubs are packages not deployed to an SSISDB catalog, or called from inside another activity (only top-level activities can be their own assets) |
| SynapseNotebook, SparkJob | 2, 1 | component (`azure_synapse`: `notebooks`, `spark_jobs`, `asset_overrides`) | used | Spark job overrides (arguments, pool sizes) cannot be passed: the SDK call takes a name only |
| TridentNotebook (Fabric notebook) | 2 | 1 component (`fabric_workspace`: `notebooks`, `item_parameters`, `item_deps`), 1 Python (`adf_fabric_run`) | used | The Python one takes its parameters from an earlier activity's output, which run config set before launch cannot carry |
| PBISemanticModelRefresh | 1 | component (`semantic_model_refresh_asset`) | used | Workspace and model ids are not in the export (environment variables to set) |
| ExecuteDataFlow (Mapping Data Flow) | 0 | component (`warehouse_pipeline`: `steps`, `sinks`, `dialect`, `database_url_env_var`) when the flow is SQL tables in one database, otherwise Python (`adf_dataflow`) | used for the SQL case | No `dry_run` on `warehouse_pipeline` (a small generated subclass exists only for that). Flows over files, with parse, call, assert, `byName` or column patterns stay inline or stub (28 of 76 flows with a script are translatable, `corpus-results.md`) |
| SqlServerStoredProcedure | 4 | 2 Python (`adf_sql`), 2 stubs | `sql_server_stored_procedure_workspace`: `connection`, `procedure_selector`, `assets_by_procedure` (params, deps, key), `action` (noop, execute), `demo_mode`, `defs_state`. It runs `EXEC [schema].[proc] @p = :p` through SQLAlchemy `text()`, the same call the inline step makes | Not adopted: assets exist only after discovery writes `defs_state` (`build_defs_from_state` returns empty `Definitions` without it), so a generated project cannot load, be checked or be dry-run offline; no `dry_run` (only `demo_mode`, which fakes a catalog) |
| Script | 1 | Python (`adf_script`) | `sql_asset`: `connection_env`, `sql`, `sql_statements`, `parameters`, `pre_sql`, `commit_per_statement`, `dry_run`, `pool`, `timeout_seconds` | Not adopted: `parameters` use the driver's DBAPI paramstyle, not SQLAlchemy `:name`, so bound values would need rewriting per dialect; a script whose result set is read later cannot be cut |
| Lookup (SQL, file) | 7 (6 SQL/file + 1 stub) | Python (`adf_sql`, `adf_lookup_file`), 1 stub | `sql_asset` (`expose_rows_as_output`) | The rows feed later activities in the same run; the cut would cross them |
| WebActivity, AzureFunctionActivity | 4, 1 | Python (`adf_web`, `adf_function`) | `dataframe_to_http` is a sink for an upstream DataFrame (`url`, `method`, `auth_type`, `headers`, `max_retries`); none whose response feeds later activities | Response is used by following activities (`activity('x').output`) |
| Delete, GetMetadata, Validation | 2, 1, 3 (1 stub) | Python (`adf_delete`, `adf_get_metadata`, `adf_validate`) | `adls_cleanup_job` (`account_url`, `container`, `prefix`, `older_than_days`, `dry_run`) is the nearest for Delete | It is a job, not an asset, and deletes by age under a prefix: no wildcard, no `modifiedDatetimeStart/End`, no recursive switch, no logging; GetMetadata and Validation return values to later activities |
| DatabricksNotebook | 3 (1 stub) | Python (`adf_databricks_notebook`, Databricks SDK) | `databricks_jobs_resource` (run an existing job) | ADF submits a notebook path with parameters and a cluster spec; the resource runs a saved job |
| Office365Outlook (mail) | 1 | Python (`adf_mail`) | `email_send_asset` (`to`, `subject`, `body`, `html_body`, `resource_key`) | Recipients and body are usually expressions; the component takes static values |
| ScheduleTrigger | 1 | Python (`dg.ScheduleDefinition`, stopped) | none needed | n/a |
| TumblingWindowTrigger | 2 | Python (`TimeWindowPartitionsDefinition`) | none needed | n/a |
| BlobEventsTrigger | 1 | not generated | `adls_monitor` (sensor, emits a `RunRequest` with `blob_name`, polls) | Not adopted: polling instead of Event Grid, and the converter generates nothing for event triggers yet |

## Why nothing was upgraded

The task was to move activities from generated Python to a registry component only where the component fits exactly. Reading the 0.10.200 fields and code, no remaining Python activity qualified:

1. **Files to SQL** (`adls_to_database_asset`) gained `wildcard`, `header_row`, quote and escape options, `pre_copy_script` and `dry_run`, but pandas null and type handling still differ from the inline copy and the linked-service authentication does not map (table above). Writing a component for "most files" would silently change values, which a verdict snapshot would not catch.
2. **Stored procedures and scripts** have a component, but one cannot be loaded offline (`sql_server_stored_procedure_workspace`) and the other binds parameters with a different style (`sql_asset`).
3. Everything else either returns a value to a later activity (Lookup, Web, GetMetadata, Validation, Script) or is control flow.

All 7 component emissions that exist were re-read against 0.10.200 and still match the fields the converter writes.

## Asks that came out of this (per component, also in `component-wishlist-open.md`)

- `adls_to_database_asset`: a `read_as_text` option (pandas `dtype=str`, `keep_default_na=False`) plus `null_value` and `encoding`; account-key, SAS or fsspec options in place of a connection string.
- `sql_to_database_asset`: `pre_copy_script`; a column-mapping mode that keeps only the mapped columns.
- `sql_server_stored_procedure_workspace`: declared procedures (like `ssis_workspace` `packages:`) that skip discovery, and a real `dry_run`.
- `warehouse_pipeline`: `dry_run`.
