#!/usr/bin/env bash
# Example "dcc_quarantine_bad_chunks" from dagster-community-components-cli/examples/dcc_quarantine_bad_chunks.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Using the receipts learning loop over our product docs, have the context engineering pipeline
# quarantine any chunk with at least 5 outcomes where more than 60% are negative, so it's excluded
# from retrieval on the next rebuild. Produce an asset listing quarantined chunks, their source
# page, their feedback counts, and a rewrite_candidates list for the docs team. Post the weekly
# list to #docs.
#
# Weekly Dagster pipeline: crawl the docs sitemap, rebuild a pgvector knowledge base that flags
# chunks with at least 5 outcomes and a mostly negative mean as quarantined, then publish the
# quarantine report and rewrite_candidates assets and post the report to #docs on Mondays at 09:00
# UTC. The pipeline's quarantine rule is a mean-outcome threshold, so "more than 60% negative" is
# approximated as mean below -0.2 (see assumptions).
#
# Before the first run, check these assumptions:
# - Placeholders to replace: sitemap_url (https://docs.example.com/sitemap.xml) and the #docs
# channel ID (C0123ABCDEF). You gave neither. The channel ID is at the bottom of the channel's
# details; click the channel name.
# - The quarantine block only supports a mean-outcome threshold, not a negative-share one. If
# outcomes are ±1 thumbs, a share above 60% negative gives a mean below -0.2, so
# mean_outcome_below: -0.2 with min_outcomes: 5 and min_retrievals: 5 matches your rule. Edits and
# escalations carry other weights, so the match is only approximate.
# - mode: flag on pgvector stamps feedback_quarantined, and the search servers drop those chunks,
# so they stop being served from the rebuild that flags them. This is the playbook default for
# pgvector. I assumed the pipeline's output DataFrame keeps the stamped feedback_* columns and the
# source_id column. If your version doesn't, check the column names with a first run.
# - Receipts and outcomes only exist if the serving side writes them. Set the same receipts_sql_*
# values (DOCS_PG_URL, schema public, prefix docs_) on your knowledge_search_server and on
# slack_reply's watch_reactions. Ratings take effect on the next weekly rebuild, not instantly.
# - Postgres is used for pgvector and receipts, so Snowflake isn't involved. S3 isn't used either;
# every step passes data as asset values, which suits Dagster+ Serverless. Secrets come from env
# vars (DOCS_PG_URL, OPENAI_API_KEY, SLACK_BOT_TOKEN).
# - No generative LLM step is included. The only model call is the embedding, which records
# embedding_model per chunk, and the embed step's reuse_from keeps weekly rebuilds cheap. If you
# later add an LLM step to draft rewrites, use agentic_pipeline; it logs model, tokens, cost and
# prompt version as asset metadata. No human approval step was requested.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-quarantine_bad_chunks}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'beautifulsoup4>=4.12.0' 'dagster-slack' 'dlt>=1.0.0' 'duckdb>=0.9.0' 'pandas' 'pandas>=1.5.0' 'requests>=2.28.0' 'tabulate>=0.9.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/sitemap_crawler_ingestion"
cat > "$DEFS/sitemap_crawler_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SitemapCrawlerIngestionComponent
attributes:
  asset_name: docs_pages
  sitemap_url: https://docs.example.com/sitemap.xml   # PLACEHOLDER: your docs sitemap
  group_name: docs_kb
  write_disposition: replace
  skip_unchanged: true
DCC_YAML

mkdir -p "$DEFS/context_receipt_store"
cat > "$DEFS/context_receipt_store/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_url_env_var: DOCS_PG_URL
  sql_schema: public
  sql_table_prefix: docs_
DCC_YAML

mkdir -p "$DEFS/context_engineering_pipeline"
cat > "$DEFS/context_engineering_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: docs_kb
  upstream_asset_key: docs_pages
  id_column: doc_id
  text_column: content
  metadata_columns: [url, title]
  group_name: docs_kb
  description: Product-docs knowledge base (pgvector) with receipt-driven quarantine
  steps:
    - id: chunks
      op: chunk
      chunk_size: 800
      chunk_overlap: 100
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      reuse_from:
        provider: pgvector
        api_key_env_var: DOCS_PG_URL
        collection_name: docs_kb
    - id: indexed
      op: write_vector_store
      provider: pgvector
      api_key_env_var: DOCS_PG_URL
      collection_name: docs_kb
  receipts:
    resource_key: context_receipts
    window_days: 90
    min_retrievals: 5
    min_outcomes: 5
    rewrite_below: -0.2
    quarantine:
      mean_outcome_below: -0.2
      mode: flag
DCC_YAML

mkdir -p "$DEFS/filter"
cat > "$DEFS/filter/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FilterComponent
attributes:
  asset_name: docs_quarantined_chunks
  upstream_asset_key: docs_kb
  condition: feedback_quarantined == True
  group_name: docs_kb
DCC_YAML

mkdir -p "$DEFS/select_columns"
cat > "$DEFS/select_columns/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SelectColumnsComponent
attributes:
  asset_name: docs_quarantine_report
  upstream_asset_key: docs_quarantined_chunks
  columns: [chunk_id, source_id, title, feedback_retrievals, feedback_rated, feedback_mean_outcome]
  rename:
    source_id: source_page
  group_name: docs_kb
DCC_YAML

mkdir -p "$DEFS/select_columns_2"
cat > "$DEFS/select_columns_2/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SelectColumnsComponent
attributes:
  asset_name: docs_rewrite_candidates
  upstream_asset_key: docs_quarantine_report
  columns: [source_page, title, chunk_id, feedback_rated, feedback_mean_outcome]
  group_name: docs_kb
DCC_YAML

mkdir -p "$DEFS/slack_message_send"
cat > "$DEFS/slack_message_send/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: docs_quarantine_slack_post
  upstream_asset_key: docs_quarantine_report
  token_env_var: SLACK_BOT_TOKEN
  mode: summary
  channel_template: C0123ABCDEF   # PLACEHOLDER: channel ID of #docs
  summary_template: |
    *Weekly docs quarantine report*: {row_count} chunk(s) quarantined (at least 5 outcomes, mostly negative). They are excluded from retrieval on the next rebuild. Docs team: see docs_rewrite_candidates.
    {table_md}
  group_name: docs_kb
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: docs_quarantine_weekly
  cron_expression: "0 9 * * 1"
  execution_timezone: UTC
  default_status: RUNNING
  asset_keys:
    - docs_pages
    - docs_kb
    - docs_quarantined_chunks
    - docs_quarantine_report
    - docs_rewrite_candidates
    - docs_quarantine_slack_post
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
ask DOCS_PG_URL 'used by Context Receipt Store' 1
ask SLACK_BOT_TOKEN 'used by Slack Message Send' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
