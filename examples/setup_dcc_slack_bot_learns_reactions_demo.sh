#!/usr/bin/env bash
# Example "dcc_slack_bot_learns_reactions" from dagster-community-components-cli/examples/dcc_slack_bot_learns_reactions.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build a Slack Q&A bot in #ask-support: questions are answered by the RAG pipeline with receipts,
# replies are posted with slack_reply linked to their receipts, and a reaction watcher records
# thumbs-up and thumbs-down reactions as outcomes against the receipt for that reply. After a week
# of test traffic, show per-chunk feedback, which chunks the bot now prefers, and answer quality
# trend by day.
#
# Here is the full project for the #ask-support bot. It crawls your docs into a pgvector knowledge
# base, and Claude answers with cited chunks. Every reply is linked to its receipt in Postgres,
# and 👍/👎 reactions are recorded as outcomes on that receipt. A daily dashboard shows per-chunk
# feedback, which chunks the bot now prefers, and quality by day. The channel ID and sitemap URL
# were left blank, so the snippets carry placeholders (`C0123ABCDEF`,
# `https://docs.example.com/sitemap.xml`) that you must replace.
#
# Before the first run, check these assumptions:
# - PLACEHOLDERS to replace: the Slack channel ID `C0123ABCDEF` (sensor), the sitemap URL
# `https://docs.example.com/sitemap.xml`, and the two golden-set questions in the eval. Also
# confirm the column names in the three report SQL queries (e.g. `prior`, `occurred_at`) against
# your receipt tables in `public`, since I inferred them from the docs.
# - Postgres (pgvector) holds the knowledge base and receipts, as you chose, so Snowflake is not
# used. The Postgres user needs to create the `vector` extension, and the `public` schema must
# exist.
# - The bot answers when @-mentioned, plus follow-ups in threads it has answered. Set
# `trigger_mode: all` for a dedicated channel where every message is a question. The Slack app
# needs scopes channels:history (or groups:history), chat:write, reactions:read, reactions:write,
# users:read.email. The bot polls the channel, so no Events API or public URL is needed.
# - Ratings take effect on the next weekly rebuild (chunks with mean outcome below -0.3 are
# flagged). Reaction names: 👍 is `+1`, but YAML turns a bare `-1` into a number, so
# `negative_reaction` is `thumbsdown`. Slack records a 👎 click as `-1`, so check that it
# registers, or switch to another emoji such as `disappointed`.
# - LLM logging: the agent has no model field, so the model is Anthropic's default. The agent
# output records model and iterations, and prompt_version is an asset tag. I did not confirm
# per-run token and cost metadata for this component, so that part may need a small addition.
# - Left out: the knowledge graph and hybrid search (optional for a docs-sized corpus), and
# `static_site_publish` (the dashboard writes to /tmp). On Dagster+ Serverless, publish it, e.g.
# with `static_site_publish`. The preview shows the Slack thread only.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-slack_bot_learns}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anthropic>=0.40.0' 'anyio>=4.9,<4.15' 'beautifulsoup4>=4.12.0' 'chromadb' 'dlt>=1.0.0' 'duckdb>=0.9.0' 'jinja2' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'pydantic' 'requests>=2.28.0' 'sentence-transformers' 'slack_sdk>=3.0' 'sqlalchemy>=2.0.0' 'tabulate>=0.9.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/sitemap_crawler_ingestion"
cat > "$DEFS/sitemap_crawler_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SitemapCrawlerIngestionComponent
attributes:
  asset_name: docs_pages
  sitemap_url: https://docs.example.com/sitemap.xml   # PLACEHOLDER: replace
  destination: postgres
  destination_credentials_env_var: DATABASE_URL
  dataset_name: docs_crawl
  write_disposition: replace
  strip_boilerplate: true
  group_name: ask_support_kb
DCC_YAML

mkdir -p "$DEFS/context_engineering_pipeline"
cat > "$DEFS/context_engineering_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: docs_kb
  upstream_asset_key: docs_pages
  id_column: url
  text_column: content
  metadata_columns: [title, url]
  per_step_ops: true
  group_name: ask_support_kb
  receipts:
    resource_key: context_receipts
    window_days: 30
    min_retrievals: 2
    min_outcomes: 2
    quarantine:
      mean_outcome_below: -0.3
      mode: flag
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
        api_key_env_var: DATABASE_URL
        collection_name: docs_chunks
    - id: indexed
      op: write_vector_store
      provider: pgvector
      collection_name: docs_chunks
      api_key_env_var: DATABASE_URL
DCC_YAML

mkdir -p "$DEFS/context_receipt_store"
cat > "$DEFS/context_receipt_store/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_url_env_var: DATABASE_URL
  sql_schema: public
  usage_sensor_enabled: true
  usage_sensor_interval_seconds: 600
  maintenance_check_asset_keys: [docs_kb]
DCC_YAML

mkdir -p "$DEFS/knowledge_search_server"
cat > "$DEFS/knowledge_search_server/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.KnowledgeSearchServerComponent
attributes:
  resource_key: docs_search
  mcp_server_resource_key: docs_search_mcp
  inspection_asset_name: docs_search_tools
  knowledge_base: docs_kb
  provider: pgvector
  collection_name: docs_chunks
  api_key_env_var: DATABASE_URL
  embed_provider: openai
  embed_model: text-embedding-3-small
  embed_api_key_env_var: OPENAI_API_KEY
  receipts_sql_url_env_var: DATABASE_URL
  receipts_sql_schema: public
DCC_YAML

mkdir -p "$DEFS/slack_chat_tools"
cat > "$DEFS/slack_chat_tools/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackChatToolsComponent
attributes:
  resource_key: slack_chat_tools
  mcp_server_resource_key: slack_chat_mcp
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  channel_template: "{tag.slack/channel}"
  thread_ts_template: "{tag.slack/thread_ts}"
DCC_YAML

mkdir -p "$DEFS/anthropic_agent"
cat > "$DEFS/anthropic_agent/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AnthropicAgentComponent
attributes:
  asset_name: ask_support_agent
  group_name: ask_support_bot
  api_key_env_var: ANTHROPIC_API_KEY
  max_iterations: 8
  max_tokens: 2000
  asset_tags:
    prompt_version: v1
  system_prompt: |
    You answer support questions in Slack using ONLY the docs knowledge base.
    Call get_thread first to read the conversation, then search_knowledge (try 2 phrasings if needed).
    Cite every claim with the source URL from the search results. Use Slack mrkdwn.
    If nothing relevant is found, say so and suggest a human; never invent features or APIs.
    Keep answers under 200 words.
  prompt: "Answer the latest question in Slack channel {tag.slack/channel}, thread {tag.slack/thread_ts}."
  mcp_servers:
    - server_resource_key: slack_chat_mcp
    - server_resource_key: docs_search_mcp
DCC_YAML

mkdir -p "$DEFS/slack_agent_request_sensor"
cat > "$DEFS/slack_agent_request_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackAgentRequestSensorComponent
attributes:
  sensor_name: ask_support_sensor
  slack_channel_id: C0123ABCDEF   # PLACEHOLDER: replace with the #ask-support channel ID
  asset_selection: "ask_support_agent,ask_support_reply"
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  trigger_mode: mention
  follow_up_threads: true
  post_acknowledgement: true
  acknowledgement_reaction: eyes
  placeholder_text: "Looking into it…"
  set_isolation_disabled_tag: true
  use_in_process_executor: true
  minimum_interval_seconds: 15
  default_status: RUNNING
DCC_YAML

mkdir -p "$DEFS/slack_reply"
cat > "$DEFS/slack_reply/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackReplyComponent
attributes:
  asset_name: ask_support_reply
  upstream_asset_key: ask_support_agent
  group_name: ask_support_bot
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  receipts_sql_url_env_var: DATABASE_URL
  receipts_sql_schema: public
  watch_reactions: true
  positive_reaction: "+1"
  negative_reaction: thumbsdown
  rating_poll_interval_seconds: 60
  update_reaction_on_completion: true
  ack_reaction: eyes
  done_reaction: white_check_mark
  error_reaction: warning
  log_answers: true
DCC_YAML

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: chunk_feedback
  group_name: ask_support_report
  database_url_env_var: DATABASE_URL
  query: |
    SELECT i.item_id AS chunk_id,
           COUNT(DISTINCT i.receipt_id) AS retrievals,
           COUNT(*) FILTER (WHERE e.signal = 'thumbs_up') AS thumbs_up,
           COUNT(*) FILTER (WHERE e.signal = 'thumbs_down') AS thumbs_down,
           ROUND(AVG(e.value)::numeric, 3) AS mean_outcome
    FROM public.context_receipt_items i
    LEFT JOIN public.context_receipt_events e ON e.receipt_id = i.receipt_id
    GROUP BY i.item_id
    ORDER BY mean_outcome ASC NULLS LAST, retrievals DESC
    LIMIT 100
---
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: preferred_chunks
  group_name: ask_support_report
  database_url_env_var: DATABASE_URL
  query: |
    SELECT * FROM public.context_item_scores
    ORDER BY prior DESC NULLS LAST
    LIMIT 25
---
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: daily_quality
  group_name: ask_support_report
  database_url_env_var: DATABASE_URL
  query: |
    SELECT e.occurred_at::timestamptz::date AS day,
           COUNT(*) AS ratings,
           COUNT(*) FILTER (WHERE e.signal = 'thumbs_up') AS thumbs_up,
           COUNT(*) FILTER (WHERE e.signal = 'thumbs_down') AS thumbs_down,
           ROUND(AVG(e.value)::numeric, 3) AS mean_outcome
    FROM public.context_receipt_events e
    WHERE e.signal IN ('thumbs_up', 'thumbs_down')
    GROUP BY 1
    ORDER BY 1
DCC_YAML

mkdir -p "$DEFS/html_dashboard"
cat > "$DEFS/html_dashboard/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.HtmlDashboardComponent
attributes:
  asset_name: support_bot_report
  group_name: ask_support_report
  output_dir: /tmp/support_bot_report
  title: Ask-Support bot feedback
  subtitle: Per-chunk ratings, preferred chunks and quality trend
  theme: auto
  theme_toggle: true
  accent: "#4f8cff"
  tables:
    - upstream_asset_key: daily_quality
      title: Answer quality by day
    - upstream_asset_key: chunk_feedback
      title: Per-chunk feedback (worst first)
      max_rows: 50
    - upstream_asset_key: preferred_chunks
      title: Chunks the bot now prefers (learned priors)
      max_rows: 25
DCC_YAML

mkdir -p "$DEFS/knowledge_base_eval"
cat > "$DEFS/knowledge_base_eval/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.KnowledgeBaseEvalComponent
attributes:
  asset_name: ask_support_kb_eval
  group_name: ask_support_kb
  search_resource_key: docs_search
  upstream_asset_key: docs_kb
  k: 5
  min_score: 0.5
  expected_sources_match_mode: contains
  golden_set:   # PLACEHOLDER: replace with real questions from your docs
    - question: How do I get started?
      expected_terms: [install]
    - question: How do I configure authentication?
      expected_terms: [auth]
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: weekly_docs_refresh
  cron_expression: "0 6 * * 1"
  default_status: RUNNING
  asset_keys: [docs_pages, docs_kb_chunks, docs_kb_embedded, docs_kb, ask_support_kb_eval]
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: daily_support_report
  cron_expression: "0 7 * * *"
  default_status: RUNNING
  asset_keys: [chunk_feedback, preferred_chunks, daily_quality, support_bot_report]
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
ask DATABASE_URL 'used by Sitemap Crawler Ingestion' 1
ask OPENAI_API_KEY 'used by Context Engineering Pipeline' 1
ask SLACK_BOT_TOKEN 'used by Slack Chat Tools' 1
ask ANTHROPIC_API_KEY 'used by Anthropic Agent' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
