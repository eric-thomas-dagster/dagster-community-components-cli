#!/usr/bin/env bash
# Example "dcc_ab_test_context_recipes" from dagster-community-components-cli/examples/dcc_ab_test_context_recipes.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Run two versions of the context engineering pipeline in parallel: recipe A with 500-token chunks
# and recipe B with 250-token chunks plus a dedupe step. Route half of incoming questions to each,
# with receipts recording which recipe served each answer. After 200 questions with feedback,
# produce a comparison asset of positive outcome rate, average chunks used and cost per answer by
# recipe, and recommend which to promote. Promotion requires human approval.
#
# Full scaffold: two context_engineering_pipeline recipes (A: 500-token chunks, B: 250-token
# chunks + dedupe) into separate pgvector tables, a 50/50 router that sends each Slack question to
# one recipe's agent, and receipts in Postgres synced to Snowflake. A comparison asset is gated on
# 200 rated answers, and promotion is a Slack human-approval step.
#
# Before the first run, check these assumptions:
# - Placeholders to replace: you left the document source, Slack channel and approvers blank, so I
# used the docs.dagster.io sitemap, the SLACK_CHANNEL_ID env var, and approver U0123ABCDEF. Set
# SLACK_CHANNEL_ID to the channel ID (C..., not the name) and invite the bot.
# - Routing: ab_router_ticket draws 'a' or 'b' at random, then the gates skip the other arm. Add
# the tiny function ab_project/routing.py `def in_arm(ticket, arm): return ticket == arm` that the
# ConditionalAssets call. Once a recipe is promoted, the ticket reads PROMOTED_RECIPE and sends
# all traffic to the winner. Skipped-arm behaviour is untested, so dry-run it.
# - Receipt table and column names (context_receipt_items.item_id, context_receipt_events.signal
# with thumbs_up/thumbs_down) are best guesses from the store README and are untested. The recipe
# comes from the chunk_id prefix (a_/b_). Check them against the synced Snowflake tables. Rating
# changes via outcome_ref are not de-duplicated in the SQL.
# - SNOWFLAKE_URL is a SQLAlchemy URL for your Snowflake account (needs snowflake-sqlalchemy). You
# said SNOWFLAKE_*, so rename it if yours differs. The same URL is used for sync, transforms,
# checks and the router.
# - Cost per answer is an estimate: chunks used × chunk tokens × $3/M input tokens, in the SQL.
# anthropic_agent has no model field and no per-call token/cost metadata, so only the prompt
# version is tagged on the asset. Exact LLM tokens and cost need a custom wrapper.
# - Cut as optional extras: weekly cron re-crawl/rebuild, a cron for recipe_comparison
# (materialize it manually), the pipelines' receipts: feedback block, and knowledge_base_eval. The
# 200-answer gate is a blocking check on recipe_comparison, so the approval post only happens once
# 200 answers are rated.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-ab_test_context}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anthropic>=0.40.0' 'anyio>=4.9,<4.15' 'beautifulsoup4>=4.12.0' 'chromadb' 'dagster-gcp' 'dlt>=1.0.0' 'duckdb>=0.9.0' 'google-cloud-bigquery' 'jinja2>=3.0' 'mcp>=1.30,<3' 'pandas>=1.5.0' 'pydantic' 'requests>=2.28.0' 'sentence-transformers' 'slack_sdk>=3.0' 'sqlalchemy>=1.4' 'tabulate>=0.9.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/sitemap_crawler_ingestion"
cat > "$DEFS/sitemap_crawler_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SitemapCrawlerIngestionComponent
attributes:
  asset_name: docs_pages
  sitemap_url: https://docs.dagster.io/sitemap.xml
  include_patterns: /guides/
  group_name: ab_corpus
DCC_YAML

mkdir -p "$DEFS/context_engineering_pipeline"
cat > "$DEFS/context_engineering_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: recipe_a_kb
  upstream_asset_key: docs_pages
  id_column: doc_id
  text_column: content
  metadata_columns: [title, url]
  code_version: recipe_a_500tok
  group_name: ab_corpus
  steps:
    - id: chunks
      op: chunk
      chunk_size: 500
      chunk_overlap: 50
      length_unit: tokens
      chunk_id_prefix: a_
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      api_key_env_var: OPENAI_API_KEY
      reuse_from: {provider: pgvector, api_key_env_var: RECEIPTS_DATABASE_URL, collection_name: recipe_a_chunks}
    - id: indexed
      op: write_vector_store
      provider: pgvector
      collection_name: recipe_a_chunks
      api_key_env_var: RECEIPTS_DATABASE_URL
---
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: recipe_b_kb
  upstream_asset_key: docs_pages
  id_column: doc_id
  text_column: content
  metadata_columns: [title, url]
  code_version: recipe_b_250tok_dedupe
  group_name: ab_corpus
  steps:
    - id: chunks
      op: chunk
      chunk_size: 250
      chunk_overlap: 25
      length_unit: tokens
      chunk_id_prefix: b_
    - id: deduped
      op: dedupe
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      api_key_env_var: OPENAI_API_KEY
      reuse_from: {provider: pgvector, api_key_env_var: RECEIPTS_DATABASE_URL, collection_name: recipe_b_chunks}
    - id: indexed
      op: write_vector_store
      provider: pgvector
      collection_name: recipe_b_chunks
      api_key_env_var: RECEIPTS_DATABASE_URL
DCC_YAML

mkdir -p "$DEFS/context_receipt_store"
cat > "$DEFS/context_receipt_store/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_url_env_var: RECEIPTS_DATABASE_URL
  sql_schema: public
  sql_table_prefix: ab_
DCC_YAML

mkdir -p "$DEFS/knowledge_search_server"
cat > "$DEFS/knowledge_search_server/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.KnowledgeSearchServerComponent
attributes:
  resource_key: knowledge_search_a
  mcp_server_resource_key: ks_a_mcp
  inspection_asset_name: knowledge_search_a_tools
  provider: pgvector
  collection_name: recipe_a_chunks
  api_key_env_var: RECEIPTS_DATABASE_URL
  embed_provider: openai
  embed_model: text-embedding-3-small
  embed_api_key_env_var: OPENAI_API_KEY
  receipts_sql_url_env_var: RECEIPTS_DATABASE_URL
  receipts_sql_schema: public
  receipts_sql_table_prefix: ab_
  group_name: ab_chat
---
type: dagster_community_components.KnowledgeSearchServerComponent
attributes:
  resource_key: knowledge_search_b
  mcp_server_resource_key: ks_b_mcp
  inspection_asset_name: knowledge_search_b_tools
  provider: pgvector
  collection_name: recipe_b_chunks
  api_key_env_var: RECEIPTS_DATABASE_URL
  embed_provider: openai
  embed_model: text-embedding-3-small
  embed_api_key_env_var: OPENAI_API_KEY
  receipts_sql_url_env_var: RECEIPTS_DATABASE_URL
  receipts_sql_schema: public
  receipts_sql_table_prefix: ab_
  group_name: ab_chat
DCC_YAML

mkdir -p "$DEFS/slack_chat_tools"
cat > "$DEFS/slack_chat_tools/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackChatToolsComponent
attributes:
  resource_key: slack_chat_tools
  mcp_server_resource_key: slack_chat_mcp
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  channel_template: '{tag.slack/channel}'
  thread_ts_template: '{tag.slack/thread_ts}'
DCC_YAML

mkdir -p "$DEFS/python_asset"
cat > "$DEFS/python_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: ab_router_ticket
  group_name: ab_chat
  timeout_seconds: 60
  code: |
    import os, random
    result = 'a' if random.random() < 0.5 else 'b'
    try:
        import sqlalchemy as sa
        with sa.create_engine(os.environ['SNOWFLAKE_URL']).connect() as c:
            row = c.execute(sa.text('SELECT recipe FROM ANALYTICS.CONTEXT_AB.PROMOTED_RECIPE ORDER BY promoted_at DESC LIMIT 1')).fetchone()
        if row:
            result = 'a' if row[0].startswith('recipe_a') else 'b'
    except Exception:
        pass
DCC_YAML

mkdir -p "$DEFS/conditional_asset"
cat > "$DEFS/conditional_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ConditionalAssetComponent
attributes:
  mode: short_circuit
  callable_path: ab_project.routing:in_arm
  asset_key: ab_router/gate_a
  kwargs: {arm: a}
  inputs: {ticket: ab_router_ticket}
  group_name: ab_chat
---
type: dagster_community_components.ConditionalAssetComponent
attributes:
  mode: short_circuit
  callable_path: ab_project.routing:in_arm
  asset_key: ab_router/gate_b
  kwargs: {arm: b}
  inputs: {ticket: ab_router_ticket}
  group_name: ab_chat
DCC_YAML

mkdir -p "$DEFS/anthropic_agent"
cat > "$DEFS/anthropic_agent/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AnthropicAgentComponent
attributes:
  asset_name: recipe_a_answer
  deps: [ab_router/gate_a]
  group_name: ab_chat
  asset_tags: {prompt_version: v1, recipe: recipe_a_500tok}
  max_iterations: 8
  max_tokens: 2000
  system_prompt: |
    Answer from the knowledge base only. Call get_thread to read the question,
    then search_knowledge. Cite each source URL. If nothing relevant is found, say so.
    Never invent APIs. Write Slack mrkdwn.
  prompt: Answer the latest question in this Slack thread.
  mcp_servers:
    - {server_resource_key: slack_chat_mcp}
    - {server_resource_key: ks_a_mcp}
---
type: dagster_community_components.AnthropicAgentComponent
attributes:
  asset_name: recipe_b_answer
  deps: [ab_router/gate_b]
  group_name: ab_chat
  asset_tags: {prompt_version: v1, recipe: recipe_b_250tok_dedupe}
  max_iterations: 8
  max_tokens: 2000
  system_prompt: |
    Answer from the knowledge base only. Call get_thread to read the question,
    then search_knowledge. Cite each source URL. If nothing relevant is found, say so.
    Never invent APIs. Write Slack mrkdwn.
  prompt: Answer the latest question in this Slack thread.
  mcp_servers:
    - {server_resource_key: slack_chat_mcp}
    - {server_resource_key: ks_b_mcp}
DCC_YAML

mkdir -p "$DEFS/slack_agent_request_sensor"
cat > "$DEFS/slack_agent_request_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackAgentRequestSensorComponent
attributes:
  sensor_name: ab_slack_questions
  slack_channel_id: '{{ env.SLACK_CHANNEL_ID }}'
  asset_selection: 'group:ab_chat'
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  trigger_mode: mention
DCC_YAML

mkdir -p "$DEFS/slack_reply"
cat > "$DEFS/slack_reply/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackReplyComponent
attributes:
  asset_name: recipe_a_reply
  upstream_asset_key: recipe_a_answer
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  group_name: ab_chat
  receipts_sql_url_env_var: RECEIPTS_DATABASE_URL
  receipts_sql_schema: public
  receipts_sql_table_prefix: ab_
  watch_reactions: true
---
type: dagster_community_components.SlackReplyComponent
attributes:
  asset_name: recipe_b_reply
  upstream_asset_key: recipe_b_answer
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  group_name: ab_chat
  receipts_sql_url_env_var: RECEIPTS_DATABASE_URL
  receipts_sql_schema: public
  receipts_sql_table_prefix: ab_
  watch_reactions: true
DCC_YAML

mkdir -p "$DEFS/context_receipt_sync"
cat > "$DEFS/context_receipt_sync/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextReceiptSyncComponent
attributes:
  asset_name: receipts_to_snowflake
  store_resource_key: context_receipts
  backend: sql
  sql_url_env_var: SNOWFLAKE_URL
  sql_dialect: snowflake
  dataset: ANALYTICS.CONTEXT_AB
  cron_schedule: '*/15 * * * *'
  group_name: ab_analysis
DCC_YAML

mkdir -p "$DEFS/sql_transform"
cat > "$DEFS/sql_transform/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SqlTransformComponent
attributes:
  asset_name: recipe_comparison
  deps: [receipts_to_snowflake]
  connection_url_env_var: SNOWFLAKE_URL
  destination_table: ANALYTICS.CONTEXT_AB.RECIPE_COMPARISON
  group_name: ab_analysis
  description: Positive outcome rate, avg chunks used and est. context cost per answer by recipe.
  checks:
    - name: min_200_rated_answers
      blocking: true
      sql: SELECT IFF(COUNT(DISTINCT receipt_id) < 200, 1, 0) FROM ANALYTICS.CONTEXT_AB.CONTEXT_RECEIPT_EVENTS WHERE signal IN ('thumbs_up','thumbs_down')
  sql: |
    WITH used AS (
      SELECT receipt_id, LEFT(MIN(item_id), 2) AS prefix, COUNT(*) AS chunks_used
      FROM ANALYTICS.CONTEXT_AB.CONTEXT_RECEIPT_ITEMS GROUP BY receipt_id
    ), rated AS (
      SELECT receipt_id,
             AVG(IFF(signal = 'thumbs_up', 1, 0)) AS positive
      FROM ANALYTICS.CONTEXT_AB.CONTEXT_RECEIPT_EVENTS
      WHERE signal IN ('thumbs_up','thumbs_down') GROUP BY receipt_id
    ), by_recipe AS (
      SELECT IFF(u.prefix = 'a_', 'recipe_a_500tok', 'recipe_b_250tok_dedupe') AS recipe,
             COUNT(*) AS answers, COUNT(r.receipt_id) AS rated_answers,
             AVG(r.positive) AS positive_rate, AVG(u.chunks_used) AS avg_chunks_used,
             AVG(u.chunks_used * IFF(u.prefix = 'a_', 500, 250)) * 0.000003 AS est_context_cost_per_answer_usd
      FROM used u LEFT JOIN rated r USING (receipt_id)
      WHERE u.prefix IN ('a_', 'b_') GROUP BY 1
    )
    SELECT *, SUM(rated_answers) OVER () AS total_rated,
           CASE WHEN SUM(rated_answers) OVER () < 200 THEN 'insufficient_data'
                WHEN positive_rate = MAX(positive_rate) OVER () THEN 'promote' ELSE 'keep' END AS recommendation
    FROM by_recipe
---
type: dagster_community_components.SqlTransformComponent
attributes:
  asset_name: recipe_recommendation
  upstream_asset_keys: [recipe_comparison]
  connection_url_env_var: SNOWFLAKE_URL
  return_dataframe: true
  group_name: ab_analysis
  sql: SELECT recipe, positive_rate, avg_chunks_used, est_context_cost_per_answer_usd, total_rated FROM ANALYTICS.CONTEXT_AB.RECIPE_COMPARISON WHERE recommendation = 'promote'
---
type: dagster_community_components.SqlTransformComponent
attributes:
  asset_name: promote_winning_recipe
  connection_url_env_var: SNOWFLAKE_URL
  destination_table: ANALYTICS.CONTEXT_AB.PROMOTED_RECIPE
  if_exists: append
  group_name: ab_promotion
  sql: SELECT recipe, CURRENT_TIMESTAMP() AS promoted_at FROM ANALYTICS.CONTEXT_AB.RECIPE_COMPARISON WHERE recommendation = 'promote'
DCC_YAML

mkdir -p "$DEFS/slack_approval_gate"
cat > "$DEFS/slack_approval_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: promotion_approval
  upstream_asset_key: recipe_recommendation
  target: run_request
  slack_channel: '{{ env.SLACK_CHANNEL_ID }}'
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  approver_allowlist: [U0123ABCDEF]
  required_approvers: 1
  run_request_mode: asset_selection
  run_request_asset_selection: [promote_winning_recipe]
  run_request_on_reject: false
  group_name: ab_promotion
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
ask OPENAI_API_KEY 'used by Context Engineering Pipeline' 1
ask RECEIPTS_DATABASE_URL 'used by Context Engineering Pipeline' 1
ask SLACK_BOT_TOKEN 'used by Slack Chat Tools' 1
ask SLACK_CHANNEL_ID 'used by Slack Agent Request Sensor' 0
ask SNOWFLAKE_URL 'used by Context Receipt Sync' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
