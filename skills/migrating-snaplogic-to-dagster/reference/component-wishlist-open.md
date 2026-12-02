# Component wishlist: open asks (gaps only)

Each line says how it was checked against the installed registry 0.10.200. Components do not share helpers, so each ask is per component. Closed items go at the end.

| Ask | Why (from this corpus) | Checked |
|---|---|---|
| `SnapLogicProjectComponent`: optional task discovery or at least a way to derive `invoke_url` | the URL cannot be built from an export; every task needs it typed by hand | read (README says no documented formula) |
| An Excel reader component (`DataframeFromExcelComponent`) | Excel Parser appears in 3 pipelines, Excel Formatter in 3; only a writer was found | run (searched exported names, none matches) |
| A SQL-server (MSSQL) table writer asset | `sqlserver-insert` is the most frequent database snap (6 snaps) | run (searched exported names; only `MssqlResourceComponent` and `SqlAssetComponent` found, so writes need hand-written SQL) |

Closed: none yet.
