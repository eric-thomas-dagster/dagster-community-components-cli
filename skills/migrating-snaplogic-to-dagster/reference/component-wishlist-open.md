# Component wishlist: open asks (gaps only)

Each line says how it was checked against the installed registry 0.10.200. Components do not share helpers, so each ask is per component and self-contained. Open source first. Closed items go at the end.

| Component | Ask | Why (from this corpus) | Checked |
|---|---|---|---|
| `SnapLogicProjectComponent` | optional task discovery, or a documented way to derive `invoke_url` | the URL cannot be built from an export; every task needs it typed by hand | read (README says no documented formula) |
| An Excel reader (`DataframeFromExcelComponent`) | read `.xlsx` into a frame | Excel Parser in 3 pipelines, File Reader of `.xlsx` in 4; only a writer exists | run (searched exported names, none matches) |
| SQL Server table writer asset | insert a frame into an existing table, with optional create | `sqlserver-insert` is the most frequent database snap (6 snaps); `MssqlResourceComponent` exposes `get_engine()` but nothing inserts | run (only `MssqlResourceComponent` and `SqlAssetComponent` found) |
| `RedshiftResourceComponent` | build without `dagster-aws` and `psycopg2` at definition-load time, or declare them as component requirements | building it raised `ModuleNotFoundError` in the stock reg200 venv (no dagster-aws) and then for `psycopg2`, which took the whole project's definitions down | run |
| `RedshiftResourceComponent` | expose a parameterized `execute_query` or the raw connection | `RedshiftClient.execute_query` takes no bind parameters, so inserts must inline escaped literals | read (`dagster_aws.redshift`) |
| `HTTPResourceComponent` | make `base_url` optional when every call passes an absolute URL | `build_defs` raises without `base_url` or `connection_uri_env_var`; the generated config supplies a placeholder default | run (read `build_defs`) |
| `HTTPResourceComponent` | an OAuth2 authorization-code or refresh-token auth type | SnapLogic `httpoauth2account` is not always client-credentials; only a ready header or client-credentials is available | run (field list) |
| An HTTP pagination helper (next-URL and has-next expressions) | declarative pagination | HTTP Client and REST Get carry `hasNext` and `nextUrl` | read |

Closed: none yet.
