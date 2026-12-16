#!/usr/bin/env bash
# Example "dcc_receipts_plus_checkpoint" from dagster-community-components-cli/examples/dcc_receipts_plus_checkpoint.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Combine context receipts with the checkpoint gate for a data-answering agent. Every answer gets
# a receipt showing what context it used, and every data-backed answer must pass checkpoint before
# it's accepted. Feed checkpoint rejections back into the receipt store as negative outcomes on
# the context items that were used. Show over two weeks whether checkpoint rejection rate drops as
# the context pipeline learns.
#
# The pipeline is a pgvector knowledge base built from ANALYTICS.CONTEXT.DOCS, and a daily Claude
# agent that has to pass Checkpoint before any answer is accepted. The agent's searches write
# receipts to Snowflake. Each checkpoint verdict from the S3 ledger is turned into an outcome on
# the receipts of that run, so rejected answers record a negative outcome on the context chunks
# they used. A daily rejection-rate table is posted to Slack, so you can see over two weeks
# whether rejections fall as the knowledge base drops badly-rated chunks. I haven't run it, so I
# can't say yet whether the rate drops.
#
# Before the first run, check these assumptions:
# - Placeholders to replace: Slack channel `C0123ABCDEF` (the ID is at the bottom of the channel
# details; then set `dry_run: false`), warehouse `COMPUTE_WH`, `partition_start` (use your go-live
# date), and the metric table. I assumed `ANALYTICS.MARTS.DAILY_REVENUE(order_date, revenue)` and
# a definition file named `metrics/daily_revenue.sql` inside your docs.
# - I could not see the Checkpoint ledger's exact file layout. I assumed flat JSON/JSONL entries
# with `run_id`, `artifact_id`, `flavor` and `created_at`, and no non-entry files under
# `answers/`. Open one object in `s3://dcc-checkpoint-ledger/answers/` and adjust the two
# Snowflake queries (outcome ingestion and rejection rate) if the names differ.
# `SNOWFLAKE_SQLALCHEMY_URL` should default to `ANALYTICS.CONTEXT`, because the verdicts table is
# created there, and needs `snowflake-sqlalchemy` installed.
# - LLM logging: the agent step emits prompt version and hash (`version: v1`, bump it when you
# edit the prompt), cost, tokens and LLM calls as asset metadata, plus the model. I set
# `judge_enabled: false` because Checkpoint's judge LLM calls don't log tokens or cost as
# metadata; rejections come from the 5 deterministic verifiers (number reproduction, definition
# file match, and so on). Embeddings are not an LLM step.
# - How the loop learns: rejections write `thumbs_down` and acceptances write `accepted` on the
# receipts of the same run. The 05:00 rebuild flags chunks whose 14-day mean outcome is below
# -0.3. A rejection only reaches the KB after the next 09:00 ingestion and 05:00 rebuild, so
# improvement lags by about a day. `mode: flag` is used because pgvector doesn't support exclude.
# - One question per day (one partition) gives a noisy 0/1 daily rate, so use the 3-day average
# column. Backfill the last 14 daily partitions or add more questions per day for a fair read.
# Checkpoint itself is automated, so there is no human approval step; I left one out rather than
# invent a reviewer.
# - Written from schemas and READMEs, without running it. Step field names in `tool_use_loop`
# (`mcp_servers`, `required_tool_calls`, `max_iterations`) and `write_vector_store` come from
# README wording, not the full per-op JSON schema. Run `dg check defs` and, if it complains,
# `agentic_pipeline_authoring_tools.validate_pipeline`. Then confirm `search_knowledge` returns
# chunk text (the search server's `text_metadata_key`) before trusting the first scores.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-receipts_plus_checkpoint}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'chromadb' 'dagster-slack' 'dagster-snowflake' 'fsspec' 'fsspec>=2024.0.0' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'pydantic' 'requests' 'sentence-transformers' 'sqlalchemy' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/snowflake_resource"
cat > "$DEFS/snowflake_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse: COMPUTE_WH
  database: ANALYTICS
  schema_name: CONTEXT
DCC_YAML

mkdir -p "$DEFS/context_receipt_store"
cat > "$DEFS/context_receipt_store/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/context_engineering_pipeline"
cat > "$DEFS/context_engineering_pipeline/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/knowledge_search_server"
cat > "$DEFS/knowledge_search_server/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/checkpoint"
cat > "$DEFS/checkpoint/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/file_lister"
cat > "$DEFS/file_lister/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FileListerComponent
attributes:
  asset_name: checkpoint_ledger_files
  path: s3://dcc-checkpoint-ledger/answers/*
  recursive: true
  download: false
  group_name: feedback
DCC_YAML

mkdir -p "$DEFS/dataframe_from_file_list"
cat > "$DEFS/dataframe_from_file_list/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeFromFileListComponent
attributes:
  asset_name: checkpoint_verdict_rows
  upstream_asset_key: checkpoint_ledger_files
  path_column: path
  on_missing_file: skip
  group_name: feedback
DCC_YAML

mkdir -p "$DEFS/dataframe_to_table"
cat > "$DEFS/dataframe_to_table/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToTableComponent
attributes:
  asset_name: checkpoint_verdicts_table
  upstream_asset_key: checkpoint_verdict_rows
  table: checkpoint_verdicts
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  if_exists: replace
  group_name: feedback
DCC_YAML

mkdir -p "$DEFS/receipt_outcome_ingestion"
cat > "$DEFS/receipt_outcome_ingestion/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/slack_message_send"
cat > "$DEFS/slack_message_send/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

# Env vars the YAML reads. Each one not already set in your shell or .env is asked for once and
# saved to .env (keep .env out of git). In Dagster+, set them under Deployment -> Environment variables.
touch .env
ask() {
  local name=$1 what=$2 secret=$3 v=""
  if [ -n "${!name:-}" ] || grep -q "^$name=" .env; then return; fi
  if [ -n "${DCC_NO_PROMPT:-}" ] || [ ! -r /dev/tty ]; then echo "  - set $name in .env ($what)"; return; fi
  if [ "$secret" = 1 ]; then read -rsp "$name ($what, input hidden, Enter to skip): " v </dev/tty; echo; else read -rp "$name ($what, Enter to skip): " v </dev/tty; fi
  [ -n "$v" ] && printf '%s=%s\n' "$name" "$v" >> .env || true
}
ask SNOWFLAKE_ACCOUNT 'used by Snowflake Resource' 0
ask SNOWFLAKE_USER 'used by Snowflake Resource' 0
ask SNOWFLAKE_PASSWORD 'used by Snowflake Resource' 1
ask SNOWFLAKE_SQLALCHEMY_URL 'used by Context Receipt Store' 1
ask OPENAI_API_KEY 'used by Context Engineering Pipeline' 1
ask PGVECTOR_URL 'used by Context Engineering Pipeline' 1
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1
ask SLACK_BOT_TOKEN 'used by Slack Message Send' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
