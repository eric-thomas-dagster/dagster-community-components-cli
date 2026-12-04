# Component wishlist: open asks (gaps only)

Re-checked against the installed registry **0.10.206** (venv `~/airflow-eval-scratch/venvs/reg206`, which has no `dagster-aws`). Each line says how it was checked: **run** (executed) or **read** (checked in the installed `component.py` or README). Components do not share helpers, so each ask is per component and self-contained. Open source first. Closed items go at the end.

| Component | Ask | Why (from this corpus) | Checked |
|---|---|---|---|
| `SnapLogicProjectComponent` | optional task discovery, or a documented way to derive `invoke_url` | the URL cannot be built from an export; every task needs it typed by hand | **read** (0.10.206): STILL OPEN. The README says SnapLogic publishes no confirmed catalog or listing endpoint and no predictable invocation-URL formula, so `tasks:` with a required `invoke_url` is declared by hand; the model fields are unchanged from 0.10.200. This is a limit the component documents rather than a missing feature, so it only becomes an ask if SnapLogic exposes a listing endpoint |

## Closed in 0.10.206 (re-verified)

| Component | Ask | Verdict and how verified |
|---|---|---|
| `DataframeFromExcelComponent` (new class) | read `.xlsx` into a frame | CLOSED: exists with `file_path`, `sheet_name`, `header_row`, `skiprows`, `usecols`, `dtype`, `parse_dates`, `nrows`; **run**: loads as a component (`file_path: /tmp/x.xlsx`). Reading a real workbook was not run (the venv has no `openpyxl`); the writer `DataframeToExcelComponent` already existed |
| `DataframeToMssqlComponent` (new class) | insert a frame into an existing SQL Server table, with optional create | CLOSED as a component: fields `upstream_asset_key`, `table`, `schema_name`, `if_exists`, `chunksize`, `resource_key` (uses `MssqlResourceComponent`); **run**: loads. Not run against a SQL Server |
| `RedshiftResourceComponent` | build without `dagster-aws` and `psycopg2` at definition-load time | CLOSED: **run**: with `dagster_aws` not importable, `RedshiftResourceComponent` (host, database, user, `password_env_var`, `resource_key`) loaded without error; **read**: the imports are deferred to the first real call (`get_client` and friends) and a missing package raises a clear message there |
| `RedshiftResourceComponent` | expose a parameterized `execute_query` or the raw connection | CLOSED: **read**: `execute_query(query, params=...)` uses `cursor.execute(query, params)` (psycopg2 parameter binding) and a raw-connection accessor exists. Not run (needs `psycopg2` and a cluster) |
| `HTTPResourceComponent` | make `base_url` optional when every call passes an absolute URL | CLOSED: **run**: loads with only `resource_key` (no `base_url`, no `connection_uri_env_var`) |
| `HTTPResourceComponent` | an OAuth2 refresh-token auth type | CLOSED for refresh token: **run**: `auth_type: oauth2_refresh_token` (`oauth2_token_url`, `oauth2_client_id_env_var`, `oauth2_client_secret_env_var`, `oauth2_refresh_token_env_var`) exchanged the refresh token at a local token endpoint and sent `Authorization: Bearer AT123` on later calls. The authorization-code grant itself is documented as not supported (it needs an interactive redirect), so a SnapLogic `httpoauth2account` that has no refresh token still cannot be modeled |
| `HTTPResource` | declarative pagination (next-URL and has-next expressions) | CLOSED: **run**: `paginate("GET", url, next_url_field="next", items_field="data.items")` against a local two-page server returned `[1, 2, 3]`; `has_next_field`, `max_pages` and relative next URLs are also supported (**read**), and the call also worked with the refresh-token auth |
