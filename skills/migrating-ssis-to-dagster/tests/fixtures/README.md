# Sample SSIS projects

These are written by `tools/make_samples.py` for the tests (`uv run python tools/make_samples.py` regenerates them). None is copied from a proprietary source. The XML follows the documented package format ([MS-DTSX2](https://learn.microsoft.com/openspecs/sql_data_portability/ms-dtsx2/)) and the element and attribute layout of the public, MIT-licensed sample files named below.

| Folder / file | Shape taken from | License |
|---|---|---|
| `wwi_daily_etl/`, `Daily ETL.ispac` | microsoft/sql-server-samples, `samples/databases/wide-world-importers/wwi-ssis` (`DailyETLMain.dtsx`). It has the same task names, SQL and six-step container pattern (set table name, lineage key, truncate staging, cutoff time, extract data flow, migrate). Two of its thirteen dimension and fact containers are kept | MIT |
| `cookbook/` | PacktPublishing/SQL-Server-2017-Integration-Services-Cookbook: the shapes of its tasks and data flow transformations (Execute Package with parameter assignment, Foreach file loops, Derived Column / Conditional Split / Lookup / Merge Join / Aggregate / Sort / SCD, event handlers, project parameters bound to connection managers). The AdventureWorksLT table names come from Microsoft's sample database | MIT |
| `cookbook/Environments.sql` | The script SSMS writes for an SSISDB environment (`catalog.create_environment`, `create_environment_variable`, `set_object_parameter_value`), as documented on learn.microsoft.com. The values are samples | — |
| `cookbook/Legacy2012.dtsx` | PackageFormatVersion 6 (SQL Server 2012): GUID component class ids and assembly-qualified task names, as in the format 6 packages of the same repos | MIT |
| `registry/` | Written for the registry component tests: one small split package per shape the converter maps to a component (File System and FTP tasks on literal connections, Execute SQL result sets, a flat file load and a parameterized fast-load copy, data flows for `dataframe_transform_chain` and `lookup`, the SCD wizard's start / end date flow). Same element layout as `cookbook/` | MIT |

Passwords in the samples (`not-a-real-secret`, the encrypted FTP password blob) are placeholders. They exist so the tests can check that they never reach the model or the generated project.
