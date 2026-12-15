# Open gaps for the components (handoff, gaps only)

Checked against `dagster-community-components` **0.10.230**; the converter now pins **0.10.232** (rows updated 2026-12-14, see Open). Every row was searched first with `dagster-component search "<terms>" --json`; each row lists the terms. "Run" means executed in the tests (SQLite, local files, recording FTP and SMTP fakes, dry runs; never a live SQL Server, mail server or FTP server). "Read" means checked in the component's schema (`dagster-component schema <id> --format json`) and not run.

What already runs on registry components (adopted; see `mapping.md`):

- `sql_asset`: Execute SQL with direct input, no result bindings, and `?` markers bound to variables no task writes (`named_parameters` + `parameters`). Run.
- `sql_to_database_asset`: a data flow that is exactly one OLE DB / ADO.NET source (a table or literal SQL, no parameters) and one OLE DB / ADO.NET destination table. Run.
- `email_send_asset` + `smtp_resource`: a Send Mail with literal fields and no attachments, Priority High / Low included (0.10.232). Run with a recording SMTP fake.
- `shell_command_asset`: an Execute Process with exit code 0 as success and no standard input / output variables. Read: the schema is validated in the tests; no sample package has such a top-level task, so it was not run.

All four apply only where a package splits into one asset per top-level task (see `mapping.md`, "Splitting a package"). On the samples, 6 of 27 tasks run on components, 18 are generated Python and 2 are stubs.

## Open

**2026-12-14 (registry round for this list): every row is fixed in the registry.** Rows 1-10 were released in 0.10.232 (also in 0.10.233). Row 11 is merged and waits for the next release. What remains is the converter's side: each fix is adopted only after it has run against a released wheel. Row 10 is adopted in this PR, and `REGISTRY_PIN` is now `>=0.10.232`.

| # | Component | Fixed in the registry | Converter today | To adopt |
|---|---|---|---|---|
| 1 | (new) `dataframe_transform_chain` | 0.10.232 (templates #217): ordered steps on one DataFrame in one asset, callable expressions (`module:function`), named outputs as a multi_asset. Not covered: SSIS expression syntax (translate to pandas or a callable), merge join with all matches, pivot | every data flow beyond a SQL-to-SQL copy is generated pandas | emit the chain with the converter's translated expressions as callables |
| 2 | (new) `file_to_database_asset` | 0.10.232 (templates #217): flat file to a SQL table with `dry_run`, text qualifier, code page, header / skip rows, `column_mapping`, `if_exists` | Flat File to OLE DB stays generated Python | map the flat file connection manager |
| 3 | `sql_to_database_asset` | 0.10.232 (templates #193): `source_parameters`, `destination_options` (keep identity, keep nulls, batch size, table lock, check constraints) | WWI's parameterized copies are generated Python; a fast load with TABLOCK runs as a plain append | emit both |
| 4 | `sql_asset` | 0.10.232 (templates #197): `return_rows: none \| single \| all`, and `parameters` from run config | Execute SQL with a result binding stays generated Python | map single row / full result set |
| 5 | (new) `ftp_transfer_asset` | 0.10.232 (templates #210): send / receive / delete remote, wildcard, ASCII, `dry_run` on `ftp_resource` | FTP Task is generated Python | map literal FTP tasks |
| 6 | `cloud_storage_copy_asset` | 0.10.232 (templates #207): `copy_mode: move`, `file_operation` (create / delete directory). UNC paths not tested | File System Task is generated Python | map literal File System tasks; test a UNC path |
| 7 | `scd_type_2` | 0.10.232 (templates #199): `type1_columns` / `type2_columns` / `fixed_columns`, `current_row_where` | generated pandas plus OLE DB Command updates | map the SCD wizard's column types |
| 8 | `lookup` | 0.10.232 (templates #199): `reference_query` + `database_url_env_var`, `no_match: output` (a second asset) | generated pandas | map a SQL reference lookup |
| 9 | `dataframe_to_excel` | 0.10.232 (templates #193): `dry_run`, `if_sheet_exists` | generated Python | map the Excel destination |
| 10 | `email_send_asset` priority | 0.10.232 (templates #197): `priority: high \| normal \| low` (X-Priority, X-MSMail-Priority, Importance) | **ADOPTED** (this PR): `priority` is emitted for High / Low. Run: `tests/test_materialize.py::test_notify_load_...` (NotifyLoad's Send Mail now has Priority High; the recording SMTP fake sees `X-Priority: 1 (Highest)`) | done |
| 11 | `pivot` SSIS rules | merged, **unreleased** (templates #232): `on_unlisted: drop \| fail` (with `pivot_values`), `on_duplicate: aggregate \| fail` | ExportSales `Pivot Monthly Sales` is a stub | after the next release: emit `on_unlisted: fail` when PassThroughUnmatchedPivotKeys is false, and `on_duplicate: fail` |

## Not registry gaps

- **Script Task (C# / VB).** It has no equivalent and stays a stub, kept as a step with the source saved to `scripts/`, its variables listed, and a hand port expected.
- **Execute Package**, precedence constraints with expressions, event handlers, Foreach / For Loop and variables. These are control flow inside one package run. The generated runtime reproduces them; a component per task would lose the shared variable table.
- **Orchestrating packages left in SSISDB.** The registry's `ssis_workspace` (tier 1 in SKILL.md) already covers this.
