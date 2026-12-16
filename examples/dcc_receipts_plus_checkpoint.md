# Receipts plus checkpoint: the trust layer: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Context receipts (prompt 52 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_receipts_plus_checkpoint_demo.sh`](./setup_dcc_receipts_plus_checkpoint_demo.sh)  
**Components:** `snowflake_resource`, `context_receipt_store`, `context_engineering_pipeline`, `knowledge_search_server`, `checkpoint`, `agentic_pipeline`, `file_lister`, `dataframe_from_file_list`, `dataframe_to_table`, `receipt_outcome_ingestion`, `database_query`, `slack_message_send`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Combine context receipts with the checkpoint gate for a data-answering agent. Every answer gets a receipt showing what context it used, and every data-backed answer must pass checkpoint before it's accepted. Feed checkpoint rejections back into the receipt store as negative outcomes on the context items that were used. Show over two weeks whether checkpoint rejection rate drops as the context pipeline learns.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Where does the knowledge base (vector store) live? → **pgvector**
- Which Snowflake table holds the raw documents/definitions to index (database.schema.table, id column, text column)? → **ANALYTICS.CONTEXT.DOCS (doc_id, body)**
- Where do receipts live, and which env var holds the Postgres/Snowflake URL? → **Snowflake, SNOWFLAKE_SQLALCHEMY_URL**
- Which Snowflake table/metric should the agent answer questions from, and which S3 bucket/prefix is the checkpoint ledger? → **s3://dcc-checkpoint-ledger/answers, a daily-revenue metric**
- Slack channel ID for rejection-rate alerts (starts with C...)?

## What the agent built

The pipeline is a pgvector knowledge base built from ANALYTICS.CONTEXT.DOCS, and a daily Claude agent that has to pass Checkpoint before any answer is accepted. The agent's searches write receipts to Snowflake. Each checkpoint verdict from the S3 ledger is turned into an outcome on the receipts of that run, so rejected answers record a negative outcome on the context chunks they used. A daily rejection-rate table is posted to Slack, so you can see over two weeks whether rejections fall as the knowledge base drops badly-rated chunks. I haven't run it, so I can't say yet whether the rate drops.

| Component | Why |
|---|---|
| `snowflake_resource` | One Snowflake connection, shared by the KB source query and the receipt-outcome ingestion. |
| `context_receipt_store` | Receipts and outcomes live in Snowflake, so the agent run, the sensors and the KB rebuild all see the same rows. |
| `context_engineering_pipeline` | Builds the pgvector KB from the Snowflake docs. Its receipts block quarantines chunks that keep earning negative outcomes, which is where the learning happens. |
| `knowledge_search_server` | Gives the agent a search_knowledge tool. It records a receipt for every search, stamped with the Dagster run id. |
| `checkpoint` | The gate. An answer is accepted only if its submitted artifact passes verification, and a blocking check fails any agent run with no accepted artifact. |
| `agentic_pipeline` | The data-answering agent. It writes one generation receipt per run, and emits prompt version, model, token and cost metadata per step. |
| `file_lister` | Lists the checkpoint ledger entries in S3. It lists metadata only, with no download. |
| `dataframe_from_file_list` | Reads every ledger entry into one DataFrame of verdicts, one row per submitted artifact. |
| `dataframe_to_table` | Lands the verdicts in Snowflake so SQL can join them to receipts by run id. |
| `receipt_outcome_ingestion` | Turns each checkpoint verdict into an outcome on the receipts of the same run: a rejection becomes thumbs_down, an acceptance becomes accepted. |
| `database_query` | Computes the daily checkpoint rejection rate and a 3-day average, which is the number to watch over the two weeks. |
| `slack_message_send` | Posts the rejection-rate table to Slack each morning. It is a dry run until you set the real channel ID. |
| `cron_schedule` | Three daily steps in order: rebuild the KB at 05:00 (applying yesterday's quarantines), run the agent at 07:00, ingest verdicts and report at 09:00. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: Slack channel `C0123ABCDEF` (the ID is at the bottom of the channel details; then set `dry_run: false`), warehouse `COMPUTE_WH`, `partition_start` (use your go-live date), and the metric table. I assumed `ANALYTICS.MARTS.DAILY_REVENUE(order_date, revenue)` and a definition file named `metrics/daily_revenue.sql` inside your docs.
- I could not see the Checkpoint ledger's exact file layout. I assumed flat JSON/JSONL entries with `run_id`, `artifact_id`, `flavor` and `created_at`, and no non-entry files under `answers/`. Open one object in `s3://dcc-checkpoint-ledger/answers/` and adjust the two Snowflake queries (outcome ingestion and rejection rate) if the names differ. `SNOWFLAKE_SQLALCHEMY_URL` should default to `ANALYTICS.CONTEXT`, because the verdicts table is created there, and needs `snowflake-sqlalchemy` installed.
- LLM logging: the agent step emits prompt version and hash (`version: v1`, bump it when you edit the prompt), cost, tokens and LLM calls as asset metadata, plus the model. I set `judge_enabled: false` because Checkpoint's judge LLM calls don't log tokens or cost as metadata; rejections come from the 5 deterministic verifiers (number reproduction, definition file match, and so on). Embeddings are not an LLM step.
- How the loop learns: rejections write `thumbs_down` and acceptances write `accepted` on the receipts of the same run. The 05:00 rebuild flags chunks whose 14-day mean outcome is below -0.3. A rejection only reaches the KB after the next 09:00 ingestion and 05:00 rebuild, so improvement lags by about a day. `mode: flag` is used because pgvector doesn't support exclude.
- One question per day (one partition) gives a noisy 0/1 daily rate, so use the 3-day average column. Backfill the last 14 daily partitions or add more questions per day for a fair read. Checkpoint itself is automated, so there is no human approval step; I left one out rather than invent a reviewer.
- Written from schemas and READMEs, without running it. Step field names in `tool_use_loop` (`mcp_servers`, `required_tool_calls`, `max_iterations`) and `write_vector_store` come from README wording, not the full per-op JSON schema. Run `dg check defs` and, if it complains, `agentic_pipeline_authoring_tools.validate_pipeline`. Then confirm `search_knowledge` returns chunk text (the search server's `text_metadata_key`) before trusting the first scores.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_receipts_plus_checkpoint_demo.sh -o setup_dcc_receipts_plus_checkpoint_demo.sh
bash setup_dcc_receipts_plus_checkpoint_demo.sh            # or: bash setup_dcc_receipts_plus_checkpoint_demo.sh my_project_name
cd receipts_plus_checkpoint && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Snowflake Resource |  |
| `SNOWFLAKE_USER` | Snowflake Resource |  |
| `SNOWFLAKE_PASSWORD` | Snowflake Resource | yes |
| `SNOWFLAKE_SQLALCHEMY_URL` | Context Receipt Store | yes |
| `OPENAI_API_KEY` | Context Engineering Pipeline | yes |
| `PGVECTOR_URL` | Context Engineering Pipeline | yes |
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |
| `SLACK_BOT_TOKEN` | Slack Message Send | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Snowflake Resource** (`snowflake_resource`)

```yaml
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse: COMPUTE_WH
  database: ANALYTICS
  schema_name: CONTEXT
```

**Context Receipt Store** (`context_receipt_store`)

```yaml
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  sql_schema: ANALYTICS.CONTEXT
  usage_sensor_enabled: true
  check_asset_keys: [analytics_kb]
  rebuild_asset_keys: [analytics_kb]
  selftest_asset: true
```

**Context Engineering Pipeline** (`context_engineering_pipeline`)

```yaml
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: analytics_kb
  source:
    kind: warehouse_query
    resource_key: snowflake_resource
    sql: SELECT doc_id, body FROM ANALYTICS.CONTEXT.DOCS
  id_column: doc_id
  text_column: body
  per_step_ops: true
  group_name: context
  steps:
    - id: chunks
      op: chunk
      chunk_size: 800
      chunk_overlap: 100
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      api_key_env_var: OPENAI_API_KEY
      reuse_from:
        provider: pgvector
        api_key_env_var: PGVECTOR_URL
        collection_name: analytics_kb
    - id: indexed
      op: write_vector_store
      provider: pgvector
      collection_name: analytics_kb
      api_key_env_var: PGVECTOR_URL
  receipts:
    resource_key: context_receipts
    window_days: 14
    min_retrievals: 2
    min_outcomes: 2
    quarantine:
      mean_outcome_below: -0.3
      mode: flag
```

**Knowledge Search Server** (`knowledge_search_server`)

```yaml
type: dagster_community_components.KnowledgeSearchServerComponent
attributes:
  resource_key: knowledge_search
  mcp_server_resource_key: analytics_kb_mcp
  provider: pgvector
  collection_name: analytics_kb
  api_key_env_var: PGVECTOR_URL
  embed_provider: openai
  embed_model: text-embedding-3-small
  embed_api_key_env_var: OPENAI_API_KEY
  receipts_sql_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  receipts_sql_schema: ANALYTICS.CONTEXT
  group_name: context
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: daily_answers
  upstream_asset_key: analytics_kb
  gated_asset_keys: [daily_answers_answer]
  gate_mode_overrides:
    daily_answers_answer: always_require_artifact
  ledger: s3://dcc-checkpoint-ledger/answers
  metric_definitions:
    daily_revenue: metrics/daily_revenue.sql
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "SELECT revenue FROM ANALYTICS.MARTS.DAILY_REVENUE WHERE order_date = '{date}'"
  judge_enabled: false
  mcp_server_resource_key: checkpoint_tools
  group_name: checkpoint
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: daily_answers
  group_name: agent
  partition_type: daily
  partition_start: "2026-09-01"
  source:
    kind: literal
    text: "Report total revenue for {partition_key} using the daily_revenue metric."
  steps:
    - id: answer
      op: tool_use_loop
      version: v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_iterations: 8
      max_tokens: 4000
      required_tool_calls: [submit_artifact]
      mcp_servers:
        - server_resource_key: analytics_kb_mcp
        - server_resource_key: checkpoint_tools
      system_prompt: |
        You answer revenue questions for finance.
        1. Call search_knowledge to find the metric definition. Never invent a definition.
        2. State the number you cite in your answer text.
        3. Call submit_artifact with metric=daily_revenue, definition_from=<the definition file you used>,
           numbers_cited, and group_by_filters={"date": "<YYYY-MM-DD>"}.
        4. If it is rejected, read the feedback, search again, and resubmit.
      prompt_template: "{text}"
  outputs:
    assets: [answer]
  receipts:
    resource_key: context_receipts
    caller_id: daily_answers_agent
  policy:
    budget:
      max_cost_usd: 0.50
```

**File Lister** (`file_lister`)

```yaml
type: dagster_community_components.FileListerComponent
attributes:
  asset_name: checkpoint_ledger_files
  path: s3://dcc-checkpoint-ledger/answers/*
  recursive: true
  download: false
  group_name: feedback
```

**Dataframe From File List** (`dataframe_from_file_list`)

```yaml
type: dagster_community_components.DataframeFromFileListComponent
attributes:
  asset_name: checkpoint_verdict_rows
  upstream_asset_key: checkpoint_ledger_files
  path_column: path
  on_missing_file: skip
  group_name: feedback
```

**DataFrame to Table** (`dataframe_to_table`)

```yaml
type: dagster_community_components.DataframeToTableComponent
attributes:
  asset_name: checkpoint_verdicts_table
  upstream_asset_key: checkpoint_verdict_rows
  table: checkpoint_verdicts
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  if_exists: replace
  group_name: feedback
```

**Receipt Outcome Ingestion** (`receipt_outcome_ingestion`)

```yaml
type: dagster_community_components.ReceiptOutcomeIngestionComponent
attributes:
  asset_name: checkpoint_receipt_outcomes
  store_resource_key: context_receipts
  deps: [checkpoint_verdicts_table]
  group_name: feedback
  initial_since: "1970-01-01"
  source:
    kind: sql
    resource_key: snowflake_resource
    query: |
      SELECT r.receipt_id AS receipt_id,
             v.artifact_id AS artifact_id,
             CASE WHEN LOWER(v.flavor) = 'failure' THEN 'thumbs_down' ELSE 'accepted' END AS signal,
             v.created_at AS occurred_at
      FROM ANALYTICS.CONTEXT.CHECKPOINT_VERDICTS v
      JOIN ANALYTICS.CONTEXT.CONTEXT_RECEIPTS r ON r.dagster_run_id = v.run_id
      WHERE v.created_at >= {since}
  mapping:
    receipt_id: receipt_id
    signal: signal
    outcome_ref: artifact_id
    occurred_at: occurred_at
    source: checkpoint
```

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: checkpoint_rejection_rate
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  deps: [checkpoint_verdicts_table, checkpoint_receipt_outcomes]
  group_name: feedback
  query: |
    WITH d AS (
      SELECT DATE_TRUNC('day', created_at)::DATE AS day,
             COUNT(*) AS artifacts,
             SUM(IFF(LOWER(flavor) = 'failure', 1, 0)) AS rejected
      FROM CHECKPOINT_VERDICTS GROUP BY 1
    )
    SELECT day, artifacts, rejected,
           ROUND(rejected / artifacts, 3) AS rejection_rate,
           ROUND(AVG(rejected / artifacts) OVER (ORDER BY day ROWS BETWEEN 2 PRECEDING AND CURRENT ROW), 3) AS rejection_rate_3d_avg
    FROM d ORDER BY day
```

**Slack Message Send** (`slack_message_send`)

```yaml
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: rejection_rate_slack
  upstream_asset_key: checkpoint_rejection_rate
  token_env_var: SLACK_BOT_TOKEN
  mode: summary
  channel_template: C0123ABCDEF
  summary_template: "*Checkpoint rejection rate by day*\n{table_md}"
  dry_run: true
  group_name: feedback
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: kb_rebuild_daily
  cron_expression: "0 5 * * *"
  asset_keys: [analytics_kb_chunks, analytics_kb_embedded, analytics_kb]
  default_status: RUNNING
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: agent_answers_daily
  cron_expression: "0 7 * * *"
  asset_keys: [daily_answers_answer]
  partition_type: daily
  partition_start: "2026-09-01"
  default_status: RUNNING
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: checkpoint_feedback_daily
  cron_expression: "0 9 * * *"
  asset_keys: [checkpoint_ledger_files, checkpoint_verdict_rows, checkpoint_verdicts_table, checkpoint_receipt_outcomes, checkpoint_rejection_rate, rejection_rate_slack]
  default_status: RUNNING
```

</details>

## How it was tested

- Agent time: 191s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 66s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
