#!/usr/bin/env bash
# Example "dcc_multi_turn_chat_memory" from dagster-community-components-cli/examples/dcc_multi_turn_chat_memory.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build a chat agent pipeline where each user message is written to Snowflake table chat.messages.
# When a new message arrives, run the agent with the last 20 turns of that conversation as context
# plus retrieval from the docs index, and write its reply back to chat.messages. Every turn should
# be a recorded materialization so we can audit what context the agent had at any turn. Handle two
# messages arriving within one second in the same conversation without replying out of order.
# Report latency per turn launched by API versus by sensor.
#
# I've scaffolded a Snowflake-backed chat loop. A sensor watches a head-of-line queue view of
# chat.messages, so only the oldest unanswered message in each conversation can run. Each turn is
# a dynamic partition: it loads the last 20 turns, runs a Claude tool-use agent over a pgvector
# docs index, commits the reply to chat.messages, and logs latency by launch path (sensor or API).
#
# Before the first run, check these assumptions:
# - You left the docs location blank and it has no default, so I used placeholders: sitemap_url
# https://docs.example.com/sitemap.xml and the Dagster+ endpoint
# https://your-org.dagster.cloud/prod/graphql. Replace both before running.
# - Create this Snowflake DDL once. SEQUENCE CHAT.CHAT.SEQ_MESSAGE. Table MESSAGES in this column
# order: message_seq NUMBER DEFAULT SEQ_MESSAGE.NEXTVAL, message_id, conversation_id, role,
# content, created_at TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP(), reply_to_message_id, run_id. View
# TURN_QUEUE (message_id, conversation_id, message_seq, ready_at): per conversation, the
# lowest-message_seq user message that has no reply (QUALIFY ROW_NUMBER() OVER (PARTITION BY
# conversation_id ORDER BY message_seq)=1); ready_at = GREATEST(created_at, latest assistant
# created_at in that conversation).
# - Ordering: only the oldest unanswered message per conversation is in TURN_QUEUE, so two
# messages in the same second run strictly in order. The context query only reads turns up to the
# triggering message, and the reply commit is idempotent per message. API launches should target
# the same head-of-line message: register its dynamic partition in chat_turns, then launch
# chat_turn_by_api with that partition key.
# - Per-turn audit: every turn is a chat_turns partition on chat_turn_context, chat_turn_answer,
# chat_reply_df, chat_reply_staged and chat_reply_committed. chat_turn_context holds the exact
# 20-turn transcript; chat_turn_answer records the docs searches, model, tokens, cost, latency and
# prompt version v1 (bump `version` when the prompt changes).
# - I used Agentic Pipeline instead of Anthropic Agent, because the agent needs each turn's
# transcript from an upstream asset. Alerts are skipped as you asked, so Failure Alert Sensor is
# left out. SNOWFLAKE_URL is a SQLAlchemy URL built from your SNOWFLAKE_* values
# (snowflake://USER:PASS@ACCOUNT/CHAT/chat?warehouse=WH), and it needs snowflake-sqlalchemy.
# - Unverified: the Agentic Pipeline source accepts the upstream DataFrame as text, and the
# run-events columns are named jobName and runId. If either name differs, adjust the Summarize
# snippet. Staging columns are assumed uppercased by the Snowflake sink, as Snowflake does by
# default. All jobs are summarized, so read the chat_turn_by_sensor and chat_turn_by_api rows.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-multi_turn_chat}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'beautifulsoup4>=4.12.0' 'chromadb' 'dagster-snowflake' 'dlt>=1.0.0' 'duckdb>=0.9.0' 'jinja2>=3.0' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pydantic' 'requests' 'requests>=2.28.0' 'sentence-transformers' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0.0' 'tabulate>=0.9.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/snowflake_resource"
cat > "$DEFS/snowflake_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  database: CHAT
  schema_name: chat
  warehouse: "{{ env.SNOWFLAKE_WAREHOUSE }}"
DCC_YAML

mkdir -p "$DEFS/sql_monitor"
cat > "$DEFS/sql_monitor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SQLMonitorSensorComponent
attributes:
  sensor_name: chat_turn_sensor
  connection_string_env_var: SNOWFLAKE_URL
  table_name: CHAT.CHAT.TURN_QUEUE
  watermark_column: ready_at
  id_column: message_id
  job_name: chat_turn_by_sensor
  batch_size: 50
  minimum_interval_seconds: 5
  partition_mode: dynamic_partition
  dynamic_partitions_name: chat_turns
DCC_YAML

mkdir -p "$DEFS/sql_transform"
cat > "$DEFS/sql_transform/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SqlTransformComponent
attributes:
  connection_url_env_var: SNOWFLAKE_URL
  group_name: chat
  partition_dimensions:
    - {name: turn, type: dynamic, dynamic_partition_name: chat_turns}
  transforms:
    - asset_name: chat_turn_context
      return_dataframe: true
      sql: |
        {% raw %}
        WITH target AS (
          SELECT conversation_id, message_seq FROM CHAT.CHAT.MESSAGES
          WHERE message_id = '{{ partition_key }}'
        ),
        turns AS (
          SELECT m.message_seq, m.role, m.content
          FROM CHAT.CHAT.MESSAGES m JOIN target t
            ON m.conversation_id = t.conversation_id AND m.message_seq <= t.message_seq
          QUALIFY ROW_NUMBER() OVER (ORDER BY m.message_seq DESC) <= 20
        )
        SELECT LISTAGG(role || ': ' || content, '\n') WITHIN GROUP (ORDER BY message_seq) AS transcript
        FROM turns
        {% endraw %}
    - asset_name: chat_reply_committed
      destination_table: CHAT.CHAT.MESSAGES
      if_exists: overwrite_partition
      partition_columns: {turn: reply_to_message_id}
      upstream_asset_keys: [chat_reply_staged]
      sql: |
        {% raw %}
        SELECT CHAT.CHAT.SEQ_MESSAGE.NEXTVAL AS message_seq,
               r.partition_key || '_reply' AS message_id,
               m.conversation_id AS conversation_id,
               'assistant' AS role,
               r.text AS content,
               CURRENT_TIMESTAMP()::TIMESTAMP_NTZ AS created_at,
               r.partition_key AS reply_to_message_id,
               r.run_id AS run_id
        FROM CHAT.CHAT.AGENT_REPLIES r
        JOIN CHAT.CHAT.MESSAGES m ON m.message_id = r.partition_key
        WHERE r.partition_key = '{{ partition_key }}'
        QUALIFY ROW_NUMBER() OVER (ORDER BY r.materialized_at DESC) = 1
        {% endraw %}
DCC_YAML

mkdir -p "$DEFS/sitemap_crawler_ingestion"
cat > "$DEFS/sitemap_crawler_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SitemapCrawlerIngestionComponent
attributes:
  asset_name: docs_pages
  sitemap_url: https://docs.example.com/sitemap.xml
  group_name: docs
DCC_YAML

mkdir -p "$DEFS/context_engineering_pipeline"
cat > "$DEFS/context_engineering_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: docs_kb
  upstream_asset_key: docs_pages
  id_column: url
  text_column: content
  metadata_columns: [title]
  per_step_ops: true
  group_name: docs
  steps:
    - id: chunks
      op: chunk
      chunk_size: 800
      chunk_overlap: 100
      chunk_id_prefix: docs_
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      api_key_env_var: OPENAI_API_KEY
      reuse_from:
        provider: pgvector
        api_key_env_var: DOCS_DATABASE_URL
        collection_name: docs_chunks
    - id: indexed
      op: write_vector_store
      provider: pgvector
      collection_name: docs_chunks
      api_key_env_var: DOCS_DATABASE_URL
      metadata_columns: [chunk_text, title]
DCC_YAML

mkdir -p "$DEFS/knowledge_search_server"
cat > "$DEFS/knowledge_search_server/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.KnowledgeSearchServerComponent
attributes:
  resource_key: docs_search
  mcp_server_resource_key: docs_search_mcp
  provider: pgvector
  collection_name: docs_chunks
  api_key_env_var: DOCS_DATABASE_URL
  embed_provider: openai
  embed_model: text-embedding-3-small
  embed_api_key_env_var: OPENAI_API_KEY
  group_name: docs
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: chat_turn
  group_name: chat
  partition_type: dynamic
  dynamic_partition_name: chat_turns
  source:
    kind: upstream_asset
    upstream_asset_key: chat_turn_context
  steps:
    - id: answer
      op: tool_use_loop
      version: v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      system_prompt: |
        You are a documentation assistant in an ongoing chat.
        Use the conversation turns for context; the last line is the message to answer.
        Search the docs with search_knowledge before answering product questions.
        Cite the source page URL for every claim; if the docs don't cover it, say so.
        Never invent APIs or settings. Keep replies concise.
      prompt_template: |
        Conversation (oldest first):
        {text}
      mcp_servers:
        - server_resource_key: docs_search_mcp
      max_iterations: 6
      max_tokens: 2000
  outputs:
    assets: [answer]
  policy:
    budget: {max_cost_usd: 0.25, max_seconds: 120}
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: chat_reply_df
  upstream_asset_key: chat_turn_answer
  mode: one_row
  include_columns: [text, model, cost_usd, tokens_total, latency_ms]
  partition_type: dynamic
  dynamic_partition_name: chat_turns
  group_name: chat
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: chat_reply_staged
  upstream_asset_key: chat_reply_df
  table: AGENT_REPLIES
  resource_key: snowflake_resource
  if_exists: append
  partition_type: dynamic
  dynamic_partition_name: chat_turns
  group_name: chat
---
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: chat_turn_latency_table
  upstream_asset_key: chat_turn_latency_by_launch
  table: TURN_LATENCY
  resource_key: snowflake_resource
  if_exists: replace
  group_name: chat_monitoring
DCC_YAML

mkdir -p "$DEFS/asset_job"
cat > "$DEFS/asset_job/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: chat_turn_by_sensor
  asset_keys: [chat_turn_context, chat_turn_answer, chat_reply_df, chat_reply_staged, chat_reply_committed]
  tags: {launch_source: sensor}
---
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: chat_turn_by_api
  asset_keys: [chat_turn_context, chat_turn_answer, chat_reply_df, chat_reply_staged, chat_reply_committed]
  tags: {launch_source: api}
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: refresh_docs_kb
  cron_expression: "0 3 * * 1"
  asset_keys: [docs_pages, docs_kb_chunks, docs_kb_embedded, docs_kb]
  default_status: RUNNING
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: refresh_chat_latency
  cron_expression: "5 * * * *"
  asset_keys: [dagster_runs, chat_turn_latency_by_launch, chat_turn_latency_table]
  default_status: RUNNING
DCC_YAML

mkdir -p "$DEFS/dagster_plus_run_events_ingestion"
cat > "$DEFS/dagster_plus_run_events_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DagsterPlusRunEventsIngestionComponent
attributes:
  asset_name: dagster_runs
  endpoint_url: https://your-org.dagster.cloud/prod/graphql
  lookback_minutes: 1440
  derived_columns: true
  max_records: 5000
  group_name: chat_monitoring
DCC_YAML

mkdir -p "$DEFS/summarize"
cat > "$DEFS/summarize/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SummarizeComponent
attributes:
  asset_name: chat_turn_latency_by_launch
  upstream_asset_key: dagster_runs
  group_by: [jobName]
  aggregations:
    turns: {col: runId, agg: count}
    avg_seconds: {col: duration_seconds, agg: mean}
    max_seconds: {col: duration_seconds, agg: max}
  group_name: chat_monitoring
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
ask SNOWFLAKE_WAREHOUSE 'used by Snowflake Resource' 0
ask SNOWFLAKE_URL 'used by SQL Monitor' 1
ask OPENAI_API_KEY 'used by Context Engineering Pipeline' 1
ask DOCS_DATABASE_URL 'used by Context Engineering Pipeline' 1
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
