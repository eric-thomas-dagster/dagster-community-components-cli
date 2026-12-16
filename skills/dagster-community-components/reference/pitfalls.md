# Pitfalls, and the self-check before you finish

Each item is a mistake agents really made building projects from this registry: from the checks the hosted DCC agent's server runs on every answer, and from running 50+ agent-built projects end to end. Most fail `uv run dg check defs`; some pass it and fail at run time, which is worse.

## YAML that Dagster's loader reads differently

- **Boolean keys.** Dagster loads YAML with PyYAML (YAML 1.1), which reads the bare keys `on`, `off`, `yes`, `no`, `y`, `n` (and `true`/`false`) as booleans: `on:` becomes `True:`. Quote them: `'on': [id]` or `"on": [id]` (dataframe_join, lookup, document_merger use `on`; a bare `on:` in dataframe_join is the usual cause of an error under key `True`).
- **Numeric strings.** Dagster's template resolution turns a quoted `"1"` into the number `1`, so a string-only field (e.g. `code_version`) fails. Use a non-numeric value: `"v1"`.
- **Commas inside `{ }`.** In a flow mapping an unquoted comma splits the value into stray keys: `{name: x, label: Project (zip, up to 4 MB)}` breaks. Quote any value inside `{ }` that contains a comma, colon, `?` or `#`: `label: 'Project (zip, up to 4 MB)'`.
- **Values with `: ` or a leading special character** (`*`, `&`, `!`, `%`, `@`, a backtick, `{`, `[`) must be quoted, or the YAML doesn't parse.
- **Placeholders.** The only placeholder allowed in a defs.yaml is an `__ASK_<NAME>__` token for a value only the user knows (SKILL.md hard rule 6), listed under **Fill in before running** in your report (and in SETUP_TODO.md when the project has one). No other `__SOMETHING__`, `<placeholder>`, `TODO` or `CHANGEME`: use a real value or a sensible default. Credentials are env var names, which are fine.
- **Jinja in string fields.** Dagster renders every string field (including `python_asset` `code:`) with Jinja, so `{{`, `{%` or `{#` in it fails with `TemplateSyntaxError` (an f-string building GraphQL, a dict literal `{{...}}`). Wrap the code in `{% raw %}` ... `{% endraw %}`, or write each literal `{{` as `{{ '{{' }}`. A single `{` is fine.

## Fields that don't match the schema

- **Required fields.** Read `dagster-component schema <id>` and fill every field marked required with no default: `budget_asset` requires `compute`; `approve` steps require `approval_dir`; `mcp_call` steps require `server` and `mcp_tool_name`. Some fields aren't schema-required but the component does nothing useful without them (`google_drive_documents` without `drive_folder_ids`).
- **Unknown fields.** Components reject keys their schema doesn't have. Exception: `schema.json` leaves out a few pydantic aliases that are real fields (`model`, `schema`, `workspace`, `project`, `exclude`, `on_materialize`); `dg check defs` is the judge. Don't use a second spelling a description mentions ("also accepts `asset_selection`"): those aliases were removed from the registry because `dg check defs` rejected them anyway. Use the field name itself (`asset_keys`, `monitored_selection`, `key_pattern`, `table`).
- **Enums.** Use only the listed values. `approve` `on_reject` is `stop` or `continue`, nothing else; `mode` is `wait` or `park`.
- **Union-typed fields** are where most errors are. agentic_pipeline `steps` is a list whose item shape is picked by `op` (`approve`, `map`, `extract`, `mcp_call`, `tool_use_loop`, ...): each op has its own fields. Read the shape for each op you use from `library_snapshot.json` (`writing-yaml.md` § Union-typed fields).
- **Step guards are objects.** A step's `when` is `{source: <step id>, field?: <result key>, equals|contains|regex|in|gt|gte|lt|lte|truthy|falsy: ..., not?: true}`, not a string expression like `"review.verdict == 'yes'"`. `conditional_route` conditions are `{when: {regex|contains|equals|jsonpath: ...}, then: <specialist>}`.
- **Map steps read `{item}`.** In an agentic_pipeline `map` step, the current item is `{item}` (also `{index}`, `{n}`); `{text}` is the whole raw source, so a prompt with `{text}` sends every item the full list.

## Wiring between components

- **Every asset a component reads must be produced in the project**: `upstream_asset_key`, `deps`, `content_asset_key`, `audio_asset_key`, a check's `asset_key`, a sensor's or schedule's `asset_selection` / `asset_keys`. When you drop a "producer" to keep the plan small, its readers break. If the asset already exists in the user's project, say so.
- **Every resource a component uses must be defined**: a `server_resource_key` in an agent's `mcp_servers` must match some component's `resource_key` / `mcp_server_resource_key` (an MCP server component, `slack_chat_tools`, a search server...).
- **Two checks on one asset need distinct names** (`check_name` or `name`). Two instances of the same check component on one asset collide otherwise.
- **`*_module` fields** (`entry_module`, `definitions_module`, ...) must point at code that exists. A fresh project has none, so either use a registry component for that step or write the module yourself (and say so).
- **Partitioned approvals.** In a partitioned pipeline, an `approve` step's `key` must include `{partition_key}`, or be left out (it defaults to the partition key). A fixed key means one approval clears every partition.
- **Approval gates outside agentic_pipeline**: an unpartitioned `slack_approval_gate` reuses its first message unless `approval_key_tag` is set; set `run_request_on_reject: false` so a rejection launches nothing (`playbooks.md` § Approval and remediation).

- **Automation conditions and freshness in YAML.** Set them with Dagster's own `post_processing` block in defs.yaml (`post_processing: {assets: [{target: "*", attributes: {automation_condition: "{{ dg.AutomationCondition.eager() }}"}}]}`), not `automation_condition_applicator` (which needs an edit to definitions.py). Jinja has no `&` / `|`: combine conditions with `.__and__(...)` / `.__or__(...)`, e.g. `"{{ dg.AutomationCondition.eager().__and__(dg.AutomationCondition.all_deps_blocking_checks_passed()) }}"`. The automation condition sensor must be running.
- **"Checks pass, then the next step runs."** Make the checks `blocking: true` with severity ERROR (WARN, the usual default, doesn't block), keep the downstream asset out of the scheduled job, and give it the eager-AND-blocking-checks condition above.
- **After a parked approval or a checkpoint.** Assets outside the agentic_pipeline that come after a parked `approve` gate or a checkpoint's sensor are never triggered by them. Add `event_automation` (or `asset_to_job_trigger_sensor` with an explicit list in `monitored_selection`) to start them.
- **Loops in the graph.** "Review, then apply the reviewed items" often creates a cycle (apply → review queue → gate → decisions → apply). Split the apply step into two assets (auto-apply and apply-reviewed) instead.
- **Checkpoints and partitions.** A checkpoint's artifact/accepted assets are dynamically partitioned (one per artifact). Its `upstream_asset_key` can't be a time- or static-partitioned agent asset (no partition mapping): point it at an unpartitioned asset (the questions or definitions table) and keep anything that depends on `*_accepted` unpartitioned. Use gate mode `always_require_artifact` for agentic_pipeline step assets (they carry no tool_calls metadata). A number written in the answer text but left out of `numbers_cited` passes the deterministic checks; only a judge verifier catches it.

## Things `dg check defs` won't catch

- **dlt verified sources not initialized.** Components built on dlt verified sources (zendesk, stripe, hubspot, github, jira, slack, asana, salesforce, shopify, notion, ...) load fine and then fail at run time until you run `uv run dlt init <source> duckdb` in the project root and `uv add -r <source>/requirements.txt` (`demo-workflow.md`).
- **Secrets inlined.** A literal key in YAML loads fine and leaks. Use `*_env_var` / `*_env` fields or `'{{ env.VAR }}'`.
- **Local files between steps.** A step that reads a file another step wrote works locally and breaks on Dagster+ Serverless. Use asset values or a hosted database (`design-rules.md` § Storage).
- **Retired LLM model ids** return 404 at run time (`design-rules.md` § LLM model ids).
- **Strict extract steps with a required boolean**, and extract steps with too small `max_tokens` (`design-rules.md` § agentic_pipeline steps).
- **dlt rest_api snapshots that append** every run, single-object endpoints without `data_selector: "$"`, nested APIs into Postgres without `max_table_nesting: 0` (`design-rules.md` § dlt rest_api details).
- **`python_asset` runs in a subprocess** with no Dagster context, instance or partition key. Code that needs run history or must launch runs has to call Dagster's GraphQL API with a token (`DAGSTER_CLOUD_API_TOKEN`); say so in the report.
- **Hidden dependencies.** `cloud_documents` needs `dlt` even without a destination; dbt components need `dbt-core` plus an adapter and a dbt project (`uv add dbt-<adapter>`).
- **psycopg v3 URLs.** A database URL with `postgresql+psycopg://` needs `psycopg[binary]>=3.1` in the project's dependencies (`uv add 'psycopg[binary]>=3.1'`); `psycopg2` doesn't satisfy it.
- **dataframe_to_table upsert on an empty frame** fails on older registry versions. Use `operation: insert` with `if_exists: append`, or check the installed version has the fix.
- **sql_monitor's first tick** only sets its watermark: rows already in the table are skipped, so a demo shows nothing until a new row arrives. Insert a row after the sensor's first tick, or set a start option if the installed version has one.
- **sql_monitor `dynamic_partition_keep_days`** keeps its state in a local file (`dynamic_partition_state_path`), which doesn't survive between ticks on Serverless; don't rely on it there.
- **static_site_publish `create_repo: true`** (the default for github_pages) needs a token that can create repositories; fine-grained bot tokens usually can't, so create the Pages repo first. The repo it creates is **public**; say so, and create a private one by hand if that matters (GitHub Pages on a private repo needs a paid plan).
- **Snowflake DDL commits.** In `snowflake_sql_asset`, `CREATE`/`ALTER`/`DROP` inside `BEGIN ... COMMIT` commit the open transaction. Run DDL before `BEGIN`.
- **Scheduling one dbt model per partition.** Partitioned dbt models need `translation.partitions_def` and `cli_args: [build, --vars, '{run_date: "{{ partition_key }}"}']`; map a dbt source to an upstream Dagster asset with `meta: {dagster: {asset_key: [...]}}` in sources.yml, and use `asset_overrides.depends_on` to add a direct dep (so its blocking checks gate the model).

## Reading `dg check defs` errors

Exact wording varies by Dagster and pydantic version; these are the usual shapes.

- The error names the defs folder and the attribute path (e.g. `attributes.steps.3.when`). Open that component's schema at that path; for a step list, the shape for that step's `op`.
- "Extra inputs are not permitted" / additional properties: a field name that isn't in the schema (typo, wrong component, or a field from a different step op).
- "Input should be a valid string" on a value that looks like a string: the numeric-string trap above.
- An error under a key `True`: the boolean-key trap above.
- An import error for a module: missing pip dep (`uv add <dep>`, or `dagster-component sync-deps`) or a `*_module` pointing at code that doesn't exist.
- Missing environment variable: add it to `.env` (placeholder value is fine for loading).

## Self-check before you finish

Run through this list before reporting:

1. `uv run dg check defs` passes. (If it couldn't be run, say why and what you checked instead.)
2. `uv run dg list defs` shows every asset, check, schedule and sensor the plan describes, with the intended dependencies.
3. Every component id came from search; every field from its schema; every required field is set.
4. No bare `on:`/`yes:`/`no:`/`off:` keys; no numeric strings in string fields; flow mappings quoted; no unescaped `{{` / `{%` in code or strings.
5. Every read asset is produced and every referenced resource is defined in the project.
6. agentic_pipeline: map prompts use `{item}`; `when` guards are objects; `approve` has `approval_dir`, `on_reject` in `stop|continue`, and `{partition_key}` in `key` (or no key) when partitioned; `mcp_call` has `server` + `mcp_tool_name`; boolean fields on strict extract steps handled; `max_tokens` generous.
7. Checks on the same asset have distinct names.
8. No `*_module` field points at code that doesn't exist.
9. No secret values in YAML; every env var the YAML names is in `.env` and in your report.
10. dlt verified sources initialized (`dlt init` + requirements) for the components that need them.
11. Nothing depends on a local file written by another step, unless the user only wants a local demo and you said so.
12. LLM model ids are current.
13. Everything the user chose in their answers is still in the plan.
14. Deploying to Serverless: `protobuf>=6,<7` pinned; `psycopg[binary]>=3.1` added when a URL uses `postgresql+psycopg://`.

Then report: what was built, the defaults you chose, every placeholder and credential left to fill (and where: `.env` locally, Deployment → Environment variables in Dagster+), and exactly what was not run live.

## What a passing `dg check defs` doesn't prove

- **Free-form dict fields pass any shape.** Fields typed as an open dict (agentic_pipeline step `source`, checkpoint `reproduction_source` / `context_sha_source` / `ledger_options`, many `*_options`) validate whatever you write. Read the component README's description of the shape and match it exactly; say in the report which of these you couldn't confirm.
- **Lazy imports and lazy lookups.** Python modules named in `callable_path` / `*_module`, dlt verified sources and monitored asset keys on sensors are only resolved when the asset runs. The project loads, then fails on the first run.
- **Assets downstream of a sensor-launched component may never run.** A component whose own sensor selects a fixed set of assets (checkpoint's sensor selects only its artifact and accepted assets) won't trigger what you hang after them. Give those downstream assets an automation condition (e.g. eager), or put them in a job the sensor/schedule targets, and say how they get triggered.
- **Partition keys in SQL:** `database_query` binds `:partition_key` (any key, as a string; registry main after 0.10.238) and `:partition_date` (YYYY-MM-DD keys only). Older versions bind only `:partition_date` and run the query unfiltered for a dynamic or static key, so check the installed version before relying on `:partition_key`.
- **dbt:** `dagster-dbt` alone doesn't run dbt; add the warehouse's adapter (`dbt-snowflake`, `dbt-bigquery`, `dbt-postgres`, `dbt-duckdb`), and `project:` must point at an existing dbt project (`playbooks.md` § dbt). Without the adapter, older registry versions report a misleading "requires dagster-dbt".
- **Required string fields templated from env vars** (`'{{ env.X }}'`) resolve to null when X is unset and fail the whole load. Prefer a `*_env_var` field; otherwise make sure X is in `.env` before `dg check defs`.
- **Jira assignee:** `jira_issue_upsert` takes `assignee_column` (+ `assignee_lookup: account_id|search`); search assigns only on an exact single match and records the rest in `assignee_unresolved` metadata.

