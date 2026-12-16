# KPI pack that blocks until all numbers pass: a pipeline built from one prompt

**Built by:** Claude Code with the [dagster-community-components skill](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills/dagster-community-components), from the prompt below, taking sensible defaults instead of asking.  
**Tier:** Checkpoint gate (prompt 38 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_kpi_pack_blocking_demo.sh`](./setup_dcc_kpi_pack_blocking_demo.sh)  
**Components:** `document_corpus`, `context_sql_tool_server`, `agentic_pipeline`, `checkpoint`, `python_asset`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build a monthly board KPI pack asset with 12 KPIs, each answered by the agent as its own checkpoint artifact. The board_pack asset depends on all 12 accepted artifacts and must not materialize until every one passes. Show in the Dagster UI which KPIs are accepted, rejected or pending for the current month. Re-running a single KPI should not re-run the other 11.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

Twelve separate monthly-partitioned agent assets (kpi_<name>_answer) each compute one board KPI from Snowflake through a governed SQL tool server and must submit it as an artifact to their own checkpoint. Each checkpoint re-verifies the artifact (numbers re-queried from Snowflake, definition file, context commit), materializes kpi_<name>_accepted only on a pass, and puts a blocking gate check on its agent asset. kpi_acceptance_status shows accepted / rejected / pending for the reporting month, and board_pack depends on all 12 accepted assets, waits for all of them each month, and refuses to materialize unless every KPI is accepted. Because every KPI is its own agent, checkpoint, ledger and sensor, re-running one KPI runs nothing else.

| Component | Why |
|---|---|
| `document_corpus` | Loads the 12 written KPI definitions from S3 as one unpartitioned asset that every KPI agent reads and every checkpoint artifact is gated on. |
| `context_sql_tool_server` | Gives the agents governed, read-only Snowflake access (run_metric/run_query against the canonical metric YAML in the context repo), shared as one MCP resource. |
| `agentic_pipeline` | The 'arr' KPI agent: a monthly-partitioned tool_use_loop asset (kpi_arr_answer) that must call submit_artifact on its own checkpoint, so it can be re-run alone without touching the other 11 KPIs. |
| `checkpoint` | The 'arr' checkpoint gate: its own ledger, kpi_arr_artifact / kpi_arr_accepted assets, the 5 verifiers (numbers reproduced against Snowflake, definition file, context commit) and a blocking gate check on kpi_arr_answer that shows accepted or rejected in the UI. |
| `python_asset` | kpi_acceptance_status: reads the 12 ledgers and shows each KPI's accepted / rejected / pending status for the reporting month as a markdown table and counts in the asset's metadata (eager after any artifact). Possible component gap: no registry component builds a status board across several checkpoints. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Warehouse is Snowflake: database ANALYTICS, schema FINANCE, virtual warehouse REPORTING_WH. Replace these with your own.
- The 12 KPIs are placeholders: arr, new_bookings, net_revenue_retention, gross_margin, operating_expenses, cash_balance, burn_multiple, cac_payback_months, customer_count, logo_churn_rate, pipeline_coverage, headcount. Swap in your own; each one is an agent folder plus a checkpoint folder.
- The context repo your-org/board-kpi-context is a placeholder. It must hold context/tables/*.yaml and context/metrics/<kpi>.yaml for context_sql_tool_server; checkpoint metric_definitions expects definition_from 'metrics/<kpi>.yaml'.
- numbers_reproduce re-queries a placeholder canonical view, ANALYTICS.FINANCE.BOARD_KPI_MONTHLY (kpi, month, value), through SNOWFLAKE_SQLALCHEMY_URL. The {month} in that SQL comes from the artifact's group_by_filters, which the agent prompt tells it to set to {"month": "YYYY-MM-01"}. Point it at your real canonical source. dg check doesn't validate reproduction_source / context_sha_source shapes (they're free-form dicts); I matched them to the checkpoint README and source code.
- S3 bucket s3://board-kpi-pack is a placeholder: kpi-definitions/ holds one markdown definition per KPI (document_corpus min_doc_count 12), and checkpoints/<kpi>/ holds one checkpoint ledger per KPI.
- 'Current month' means the latest closed month. The agents are monthly-partitioned from 2026-01-01 with the default partition_end_offset 0, and kpi_acceptance_status defaults to the previous calendar month (override with params.reporting_month).
- Accepted / rejected / pending in the UI: each kpi_<name>_answer has a blocking kpi_<name>_checkpoint_gate check (pass = accepted, fail = rejected, not run = pending), each artifact asset shows per-verifier checks, and kpi_acceptance_status gathers all 12 into a markdown table plus accepted/rejected/pending counts in its metadata. That table uses each KPI's latest ledger entry for the month and the verdict at submission time; the artifact asset re-verifies when it materializes.
- Blocking: kpi_<name>_accepted materializes only when the artifact's blocking verifier checks pass (Dagster's blocking-check semantics). board_pack has AutomationCondition.on_cron('0 6 1 * *'), set through defs.yaml post_processing, so it waits until all 12 accepted assets and the status asset have updated since the 1st of the month. Its code also raises unless all 12 statuses are 'accepted', so a later rejected resubmission blocks it too. If a KPI is fixed after the pack has run, re-materialize board_pack by hand: on_cron fires once per tick.
- kpi_acceptance_status runs eagerly (post_processing). Eager has a NOT any_deps_missing guard, so if a sensor run fails before an artifact partition materializes, the status asset waits until that partition is re-run.
- Re-running one KPI: materialize the kpi_<name>_answer partition. Only that KPI's checkpoint sensor picks up the new ledger entry. No other KPI's assets are in the run.
- Model anthropic/claude-sonnet-5-5 through litellm, with ANTHROPIC_API_KEY. Each tool_use_loop step sets version board-kpi-v1 (agentic_prompt_version metadata); agentic_pipeline records model, tokens and cost per step.
- No judge_verifiers are configured. Only the 5 deterministic verifiers run, so no extra LLM cost in the checkpoint.
- Env vars to set (.env locally, Deployment > Environment variables in Dagster+): ANTHROPIC_API_KEY, SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, SNOWFLAKE_SQLALCHEMY_URL, GITHUB_TOKEN (reads the context repo for the SQL tools and context_is_current), AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY. The checkpoint ledgers use ambient AWS credentials through s3fs.
- Pip deps: dagster-community-components==0.10.239, fsspec, s3fs, mcp, anyio<4.15, litellm, requests, sqlalchemy, pandas, jsonschema, pyyaml, sqlglot, duckdb, snowflake-connector-python, snowflake-sqlalchemy.
- Not run live: nothing was materialized, and no LLM, Snowflake, GitHub or S3 call was made. Only 'dg check defs' and 'dg list defs' were run (39 assets, 73 checks including 12 gate checks, 12 checkpoint sensors plus the automation sensor, 14 resources).
- Possible component gaps: kpi_acceptance_status and board_pack are python_asset with inline code. No registry component gives an all-of-N checkpoint status board or an asset gated on N accepted checkpoints.
- The checkpoint gate check reads the gated asset's latest materialization regardless of partition, so it reflects the most recent run of that KPI, not a specific month.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_kpi_pack_blocking_demo.sh -o setup_dcc_kpi_pack_blocking_demo.sh
bash setup_dcc_kpi_pack_blocking_demo.sh            # or: bash setup_dcc_kpi_pack_blocking_demo.sh my_project_name
cd kpi_pack_blocking && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `GITHUB_TOKEN` | Context SQL Tool Server | yes |
| `SNOWFLAKE_ACCOUNT` | Context SQL Tool Server |  |
| `SNOWFLAKE_USER` | Context SQL Tool Server |  |
| `SNOWFLAKE_PASSWORD` | Context SQL Tool Server | yes |
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |
| `SNOWFLAKE_SQLALCHEMY_URL` | Checkpoint | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Document Corpus** (`document_corpus`)

```yaml
type: dagster_community_components.DocumentCorpusComponent
attributes:
  asset_name: board_kpi_definitions
  source_dir: s3://board-kpi-pack/kpi-definitions
  file_glob: "**/*.md"
  min_doc_count: 12
  storage_options_env_vars:
    key: AWS_ACCESS_KEY_ID
    secret: AWS_SECRET_ACCESS_KEY
  group_name: board_kpi_pack
  description: Written definitions of the 12 board KPIs (one markdown file per KPI), the corpus every KPI answer and checkpoint artifact is gated on.
```

**Context SQL Tool Server** (`context_sql_tool_server`)

```yaml
type: dagster_community_components.ContextSqlToolServerComponent
attributes:
  resource_key: board_kpi_sql_tools
  context_repo: your-org/board-kpi-context
  context_ref: main
  context_path: context
  context_github_token_env_var: GITHUB_TOKEN
  warehouse: snowflake
  snowflake_account_env_var: SNOWFLAKE_ACCOUNT
  snowflake_user_env_var: SNOWFLAKE_USER
  snowflake_password_env_var: SNOWFLAKE_PASSWORD
  snowflake_database: ANALYTICS
  snowflake_schema: FINANCE
  snowflake_warehouse: REPORTING_WH
  allow: [context_status, list_metrics, list_tables, describe_table, run_metric, run_query]
  mcp_server_resource_key: board_kpi_sql_tools_mcp
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_arr
  group_name: board_kpi_pack
  description: "Board KPI 'arr' for one month, answered by an agent and gated by the kpi_arr checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_arr_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'arr' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'arr', definition_from 'metrics/arr.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: Annual recurring revenue (USD, end of month) (USD).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_arr
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_arr_answer]
  gate_mode_overrides:
    kpi_arr_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/arr
  metric_definitions:
    arr: metrics/arr.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'arr' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_arr_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'arr': every submitted artifact is re-verified; kpi_arr_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_new_bookings
  group_name: board_kpi_pack
  description: "Board KPI 'new_bookings' for one month, answered by an agent and gated by the kpi_new_bookings checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_new_bookings_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'new_bookings' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'new_bookings', definition_from 'metrics/new_bookings.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: New bookings in the month (USD) (USD).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_new_bookings
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_new_bookings_answer]
  gate_mode_overrides:
    kpi_new_bookings_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/new_bookings
  metric_definitions:
    new_bookings: metrics/new_bookings.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'new_bookings' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_new_bookings_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'new_bookings': every submitted artifact is re-verified; kpi_new_bookings_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_net_revenue_retention
  group_name: board_kpi_pack
  description: "Board KPI 'net_revenue_retention' for one month, answered by an agent and gated by the kpi_net_revenue_retention checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_net_revenue_retention_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'net_revenue_retention' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'net_revenue_retention', definition_from 'metrics/net_revenue_retention.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: Net revenue retention, trailing 12 months (%) (percent).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_net_revenue_retention
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_net_revenue_retention_answer]
  gate_mode_overrides:
    kpi_net_revenue_retention_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/net_revenue_retention
  metric_definitions:
    net_revenue_retention: metrics/net_revenue_retention.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'net_revenue_retention' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_net_revenue_retention_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'net_revenue_retention': every submitted artifact is re-verified; kpi_net_revenue_retention_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_gross_margin
  group_name: board_kpi_pack
  description: "Board KPI 'gross_margin' for one month, answered by an agent and gated by the kpi_gross_margin checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_gross_margin_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'gross_margin' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'gross_margin', definition_from 'metrics/gross_margin.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: Gross margin for the month (%) (percent).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_gross_margin
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_gross_margin_answer]
  gate_mode_overrides:
    kpi_gross_margin_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/gross_margin
  metric_definitions:
    gross_margin: metrics/gross_margin.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'gross_margin' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_gross_margin_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'gross_margin': every submitted artifact is re-verified; kpi_gross_margin_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_operating_expenses
  group_name: board_kpi_pack
  description: "Board KPI 'operating_expenses' for one month, answered by an agent and gated by the kpi_operating_expenses checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_operating_expenses_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'operating_expenses' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'operating_expenses', definition_from 'metrics/operating_expenses.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: Total operating expenses for the month (USD) (USD).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_operating_expenses
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_operating_expenses_answer]
  gate_mode_overrides:
    kpi_operating_expenses_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/operating_expenses
  metric_definitions:
    operating_expenses: metrics/operating_expenses.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'operating_expenses' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_operating_expenses_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'operating_expenses': every submitted artifact is re-verified; kpi_operating_expenses_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_cash_balance
  group_name: board_kpi_pack
  description: "Board KPI 'cash_balance' for one month, answered by an agent and gated by the kpi_cash_balance checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_cash_balance_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'cash_balance' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'cash_balance', definition_from 'metrics/cash_balance.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: Cash and equivalents at month end (USD) (USD).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_cash_balance
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_cash_balance_answer]
  gate_mode_overrides:
    kpi_cash_balance_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/cash_balance
  metric_definitions:
    cash_balance: metrics/cash_balance.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'cash_balance' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_cash_balance_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'cash_balance': every submitted artifact is re-verified; kpi_cash_balance_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_burn_multiple
  group_name: board_kpi_pack
  description: "Board KPI 'burn_multiple' for one month, answered by an agent and gated by the kpi_burn_multiple checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_burn_multiple_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'burn_multiple' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'burn_multiple', definition_from 'metrics/burn_multiple.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: Burn multiple (net burn / net new ARR) (ratio).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_burn_multiple
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_burn_multiple_answer]
  gate_mode_overrides:
    kpi_burn_multiple_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/burn_multiple
  metric_definitions:
    burn_multiple: metrics/burn_multiple.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'burn_multiple' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_burn_multiple_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'burn_multiple': every submitted artifact is re-verified; kpi_burn_multiple_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_cac_payback_months
  group_name: board_kpi_pack
  description: "Board KPI 'cac_payback_months' for one month, answered by an agent and gated by the kpi_cac_payback_months checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_cac_payback_months_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'cac_payback_months' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'cac_payback_months', definition_from 'metrics/cac_payback_months.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: CAC payback period (months) (months).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_cac_payback_months
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_cac_payback_months_answer]
  gate_mode_overrides:
    kpi_cac_payback_months_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/cac_payback_months
  metric_definitions:
    cac_payback_months: metrics/cac_payback_months.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'cac_payback_months' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_cac_payback_months_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'cac_payback_months': every submitted artifact is re-verified; kpi_cac_payback_months_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_customer_count
  group_name: board_kpi_pack
  description: "Board KPI 'customer_count' for one month, answered by an agent and gated by the kpi_customer_count checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_customer_count_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'customer_count' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'customer_count', definition_from 'metrics/customer_count.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: Paying customers at month end (count).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_customer_count
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_customer_count_answer]
  gate_mode_overrides:
    kpi_customer_count_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/customer_count
  metric_definitions:
    customer_count: metrics/customer_count.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'customer_count' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_customer_count_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'customer_count': every submitted artifact is re-verified; kpi_customer_count_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_logo_churn_rate
  group_name: board_kpi_pack
  description: "Board KPI 'logo_churn_rate' for one month, answered by an agent and gated by the kpi_logo_churn_rate checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_logo_churn_rate_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'logo_churn_rate' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'logo_churn_rate', definition_from 'metrics/logo_churn_rate.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: Logo churn rate for the month (%) (percent).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_logo_churn_rate
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_logo_churn_rate_answer]
  gate_mode_overrides:
    kpi_logo_churn_rate_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/logo_churn_rate
  metric_definitions:
    logo_churn_rate: metrics/logo_churn_rate.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'logo_churn_rate' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_logo_churn_rate_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'logo_churn_rate': every submitted artifact is re-verified; kpi_logo_churn_rate_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_pipeline_coverage
  group_name: board_kpi_pack
  description: "Board KPI 'pipeline_coverage' for one month, answered by an agent and gated by the kpi_pipeline_coverage checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_pipeline_coverage_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'pipeline_coverage' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'pipeline_coverage', definition_from 'metrics/pipeline_coverage.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: Next-quarter pipeline coverage (x quota) (ratio).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_pipeline_coverage
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_pipeline_coverage_answer]
  gate_mode_overrides:
    kpi_pipeline_coverage_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/pipeline_coverage
  metric_definitions:
    pipeline_coverage: metrics/pipeline_coverage.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'pipeline_coverage' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_pipeline_coverage_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'pipeline_coverage': every submitted artifact is re-verified; kpi_pipeline_coverage_accepted materializes only when it passes."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: kpi_headcount
  group_name: board_kpi_pack
  description: "Board KPI 'headcount' for one month, answered by an agent and gated by the kpi_headcount checkpoint."
  partition_type: monthly
  partition_start: "2026-01-01"
  source:
    kind: upstream_asset
    upstream_asset_key: board_kpi_definitions
  steps:
    - id: answer
      op: tool_use_loop
      version: board-kpi-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 12
      max_tokens: 8000
      mcp_servers:
        - server_resource_key: board_kpi_sql_tools_mcp
        - server_resource_key: kpi_headcount_checkpoint_tools
      allowed_tools: [context_status, list_metrics, describe_table, run_metric, run_query, submit_artifact]
      required_tool_calls: ["*submit_artifact"]
      system_prompt: |
        You answer exactly one board KPI for one month, from the governed warehouse tools only.
        Use the canonical metric 'headcount' (run_metric) rather than ad-hoc SQL whenever it exists.
        Then call submit_artifact once with: question, answer (state every number you cite),
        metric 'headcount', definition_from 'metrics/headcount.yaml', numbers_cited, context_commit
        (from context_status), and group_by_filters {"month": "<the month, YYYY-MM-01>"}.
        If submit_artifact rejects the artifact, read its feedback, fix the answer and resubmit.
        Never invent a number. Call finalize when done.
      prompt_template: |
        KPI: Full-time headcount at month end (count).
        Reporting month: {partition_key}.
        KPI definitions:
        {text}
  outputs:
    assets: [answer]
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: kpi_headcount
  upstream_asset_key: board_kpi_definitions
  gated_asset_keys: [kpi_headcount_answer]
  gate_mode_overrides:
    kpi_headcount_answer: always_require_artifact
  ledger: s3://board-kpi-pack/checkpoints/headcount
  metric_definitions:
    headcount: metrics/headcount.yaml
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "select value from ANALYTICS.FINANCE.BOARD_KPI_MONTHLY where kpi = 'headcount' and month = '{month}'"
  context_sha_source:
    kind: github
    repo: your-org/board-kpi-context
    ref: main
    token_env_var: GITHUB_TOKEN
  mcp_server_resource_key: kpi_headcount_checkpoint_tools
  group_name: board_kpi_pack
  description: "Checkpoint for board KPI 'headcount': every submitted artifact is re-verified; kpi_headcount_accepted materializes only when it passes."
```

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: kpi_acceptance_status
  group_name: board_kpi_pack
  description: "Accepted / rejected / pending status of each of the 12 board KPIs for the reporting month (latest checkpoint artifact per KPI), shown as a table in the asset's metadata."
  deps:
    - kpi_arr_artifact
    - kpi_new_bookings_artifact
    - kpi_net_revenue_retention_artifact
    - kpi_gross_margin_artifact
    - kpi_operating_expenses_artifact
    - kpi_cash_balance_artifact
    - kpi_burn_multiple_artifact
    - kpi_cac_payback_months_artifact
    - kpi_customer_count_artifact
    - kpi_logo_churn_rate_artifact
    - kpi_pipeline_coverage_artifact
    - kpi_headcount_artifact
  params:
    ledger_root: s3://board-kpi-pack/checkpoints
    reporting_month: ""
    kpis: [arr, new_bookings, net_revenue_retention, gross_margin, operating_expenses, cash_balance, burn_multiple, cac_payback_months, customer_count, logo_churn_rate, pipeline_coverage, headcount]
  timeout_seconds: 120
  code: |
    import datetime as _dt
    import json
    import fsspec
    import pandas as pd
    import dagster as dg

    month = params.get("reporting_month") or ""
    if not month:
        first = _dt.date.today().replace(day=1)
        month = (first - _dt.timedelta(days=1)).replace(day=1).isoformat()

    rows = []
    for kpi in params["kpis"]:
        fs, root = fsspec.core.url_to_fs(params["ledger_root"] + "/" + kpi)
        entries = []
        for path in fs.glob(root + "/*.json"):
            with fs.open(path, "r") as f:
                e = json.loads(f.read())
            if ((e.get("artifact") or {}).get("group_by_filters") or {}).get("month") == month:
                entries.append(e)
        if not entries:
            rows.append({"kpi": kpi, "status": "pending", "artifact_id": None, "submitted_at": None, "answer": None, "numbers_cited": None})
            continue
        latest = max(entries, key=lambda e: e.get("submitted_at") or "")
        art = latest.get("artifact") or {}
        rows.append({
            "kpi": kpi,
            "status": "rejected" if latest.get("flavor") == "failure" else "accepted",
            "artifact_id": latest.get("artifact_id"),
            "submitted_at": latest.get("submitted_at"),
            "answer": art.get("answer"),
            "numbers_cited": json.dumps(art.get("numbers_cited")),
        })
    df = pd.DataFrame(rows)

    counts = df["status"].value_counts().to_dict()
    metadata = {
        "reporting_month": month,
        "accepted": int(counts.get("accepted", 0)),
        "rejected": int(counts.get("rejected", 0)),
        "pending": int(counts.get("pending", 0)),
        "kpi_status": dg.MetadataValue.md(
            "| KPI | Status | Artifact | Submitted |\n|---|---|---|---|\n"
            + "\n".join(f"| {r.kpi} | {r.status} | {r.artifact_id or ''} | {r.submitted_at or ''} |" for r in df.itertuples())
        ),
    }
    result = df
post_processing:
  assets:
    - target: "*"
      attributes:
        automation_condition: "{{ automation_condition.eager() }}"
```

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: board_pack
  group_name: board_kpi_pack
  description: "Monthly board KPI pack. Depends on all 12 kpi_*_accepted assets and refuses to materialize unless every KPI's latest artifact for the month is accepted."
  inputs:
    status: kpi_acceptance_status
  deps:
    - kpi_arr_accepted
    - kpi_new_bookings_accepted
    - kpi_net_revenue_retention_accepted
    - kpi_gross_margin_accepted
    - kpi_operating_expenses_accepted
    - kpi_cash_balance_accepted
    - kpi_burn_multiple_accepted
    - kpi_cac_payback_months_accepted
    - kpi_customer_count_accepted
    - kpi_logo_churn_rate_accepted
    - kpi_pipeline_coverage_accepted
    - kpi_headcount_accepted
  params:
    expected_kpis: 12
  code: |
    import dagster as dg
    not_accepted = status[status["status"] != "accepted"]
    if len(status) != params["expected_kpis"] or len(not_accepted):
        raise RuntimeError(
            "board_pack blocked: not every KPI is accepted -> "
            + ", ".join(f"{r.kpi}={r.status}" for r in not_accepted.itertuples())
        )
    lines = ["# Board KPI pack", ""]
    for r in status.itertuples():
        lines += [f"## {r.kpi}", "", str(r.answer), "", f"_artifact {r.artifact_id}, submitted {r.submitted_at}_", ""]
    pack = "\n".join(lines)
    metadata = {"kpis_accepted": len(status), "board_pack": dg.MetadataValue.md(pack)}
    result = {"markdown": pack, "kpis": status.to_dict(orient="records")}
post_processing:
  assets:
    - target: "*"
      attributes:
        automation_condition: "{{ automation_condition.on_cron('0 6 1 * *') }}"
```

</details>

## How it was tested

- Build time: 722s (Claude Code + skill, including its own `dg check defs` loop).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 86s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
