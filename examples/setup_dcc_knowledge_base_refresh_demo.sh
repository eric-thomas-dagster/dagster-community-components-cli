#!/usr/bin/env bash
# Example "dcc_knowledge_base_refresh" from dagster-community-components-cli/examples/dcc_knowledge_base_refresh.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Keep a vector index of our Confluence space ENG in sync. Detect pages created, updated or
# deleted since the last run. Re-chunk and re-embed only changed pages, delete vectors for removed
# pages, and leave unchanged pages alone. Model each Confluence page as an upstream asset so the
# index has lineage back to its source pages. Add a freshness check that warns if any source page
# changed more than 6 hours ago without being re-embedded.
#
# Hourly pipeline: `confluence_documents` snapshots space ENG into Postgres,
# `context_engineering_pipeline` chunks it and embeds only new or changed chunks into pgvector,
# and removed pages are pruned from the index. A `sql_check` warns when a page changed more than 6
# hours ago without being re-embedded, and `failure_alert_sensor` posts that warning to Slack
# channel C0123ABCDEF. The scaffold script is below. Three names (the sync-mode value, the
# vector-table metadata columns, and the check name) are unconfirmed.
#
# Before the first run, check these assumptions:
# - Pages and the vector index live in the same Postgres (`DATABASE_URL`) so the 6-hour check is
# one SQL query. Pages therefore land in Postgres rather than Snowflake. To keep them in
# Snowflake, set `destination: snowflake`; the check would then have to compare pages against the
# index some other way.
# - Created and updated pages: `replace` re-lists the space every run, and `reuse_from` skips
# re-embedding chunks whose content_hash is unchanged. Unchanged pages are still re-chunked
# (cheap), not skipped. Deleted pages drop out of the snapshot and are removed from pgvector by
# the sync step.
# - UNCONFIRMED: I could not verify the exact value of `sync_mode` on `write_vector_store`.
# `mirror` is my guess, so confirm it with `dagster-component schema
# context_engineering_pipeline`. If it's wrong, use whatever value makes pgvector delete vectors
# for source ids missing from the run.
# - UNCONFIRMED: the check SQL assumes the page table is `eng_docs.eng_confluence_pages` and that
# chunk metadata is a jsonb `metadata` column with `source_id` and `updated_at` keys. The watched
# check name `eng_kb:sql_check` is also a guess. After the first run, inspect `eng_kb_chunks` and
# the check name in the Dagster UI and adjust.
# - Per-page lineage: every chunk is stamped with its page `source_id` and carries the
# `eng_confluence_pages` asset as its source. I did not create a graph node per page, because the
# page set is dynamic. `external_asset_catalog` would only work for a fixed page list.
# - The only model call is OpenAI embeddings. I could not confirm that the embed step logs prompt
# version, model, tokens and cost as asset metadata, so verify that in the run. There are no
# generative LLM steps and no approval step.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-knowledge_base_refresh}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'beautifulsoup4>=4.11.0' 'dlt[duckdb]>=1.0.0' 'pandas>=1.5.0' 'requests' 'requests>=2.28.0' 'sqlalchemy' 'tabulate>=0.9.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/confluence_documents"
cat > "$DEFS/confluence_documents/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ConfluenceDocumentsComponent
attributes:
  asset_name: eng_confluence_pages
  group_name: eng_kb
  base_url: https://YOURSITE.atlassian.net
  email_env_var: CONFLUENCE_EMAIL
  api_token_env_var: CONFLUENCE_API_TOKEN
  space_key: ENG
  body_format: view
  destination: postgres
  destination_credentials_env_var: DATABASE_URL
  dataset_name: eng_docs
  write_disposition: replace
  retry_policy_max_retries: 3
DCC_YAML

mkdir -p "$DEFS/context_engineering_pipeline"
cat > "$DEFS/context_engineering_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: eng_kb
  group_name: eng_kb
  upstream_asset_key: eng_confluence_pages
  id_column: doc_id
  text_column: content
  metadata_columns: [title, url, updated_at]
  steps:
    - id: chunks
      op: chunk
      chunk_size: 800
      chunk_overlap: 80
      chunk_id_prefix: eng_
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      api_key_env_var: OPENAI_API_KEY
      reuse_from:
        provider: pgvector
        api_key_env_var: DATABASE_URL
        collection_name: eng_kb_chunks
    - id: indexed
      op: write_vector_store
      provider: pgvector
      api_key_env_var: DATABASE_URL
      collection_name: eng_kb_chunks
      sync_mode: mirror
DCC_YAML

mkdir -p "$DEFS/sql_check"
cat > "$DEFS/sql_check/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SqlCheckComponent
attributes:
  asset_key: eng_kb
  connection_string_env_var: DATABASE_URL
  severity_override: WARN
  sql: |
    SELECT COUNT(*) = 0 AS all_changed_pages_reembedded
    FROM eng_docs.eng_confluence_pages p
    WHERE p.updated_at < now() - interval '6 hours'
      AND NOT EXISTS (
        SELECT 1 FROM eng_kb_chunks c
        WHERE c.metadata->>'source_id' = p.doc_id::text
          AND (c.metadata->>'updated_at')::timestamptz = p.updated_at
      )
DCC_YAML

mkdir -p "$DEFS/failure_alert_sensor"
cat > "$DEFS/failure_alert_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: eng_kb_stale_pages_alert
  label: ENG Confluence index
  assets: [eng_confluence_pages, eng_kb]
  checks: ["eng_kb:sql_check"]
  include_warnings: true
  notify_on_recovery: true
  slack:
    bot_token_env_var: SLACK_BOT_TOKEN
    channel: C0123ABCDEF
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: eng_kb_hourly
  cron_expression: '0 * * * *'
  asset_keys: [eng_confluence_pages, eng_kb]
  default_status: RUNNING
  if_running: skip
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
ask CONFLUENCE_EMAIL 'used by Confluence Documents' 0
ask CONFLUENCE_API_TOKEN 'used by Confluence Documents' 1
ask DATABASE_URL 'used by Confluence Documents' 1
ask OPENAI_API_KEY 'used by Context Engineering Pipeline' 1
ask SLACK_BOT_TOKEN 'used by Failure Alert Sensor' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
