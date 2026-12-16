#!/usr/bin/env bash
# Example "dcc_learn_from_csat" from dagster-community-components-cli/examples/dcc_learn_from_csat.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Connect receipt outcomes to real business results. Use receipt_outcome_ingestion to pull Zendesk
# CSAT scores and ticket reopen events through the Zendesk API, and match them to the receipts of
# the AI-drafted replies on those tickets. Treat CSAT 4-5 as positive, 1-2 and reopens as
# negative. Make ingestion incremental and idempotent so re-running never double-counts an
# outcome. Show which source documents are most associated with low CSAT.
#
# Two `receipt_outcome_ingestion` instances read Zendesk through the Zendesk API. One turns CSAT
# into outcomes (4-5 positive, 1-2 negative). The other turns reopens into negative outcomes. A
# Snowflake `database_query` ranks source documents by mean outcome. The AI-drafted replies must
# write a receipt and store its id on the ticket as `external_id` (see assumptions); the drafting
# pipeline itself isn't in this scaffold.
#
# Before the first run, check these assumptions:
# - The drafting pipeline records a receipt for each AI reply and writes its id into the Zendesk
# ticket's `external_id`. Without that, outcomes can't be matched (the component does no fuzzy
# matching) and rows count as unknown receipts.
# - A Zendesk trigger tags reopened AI-drafted tickets `ai_reply_reopened`. The search query for
# reopens depends on that tag, so change it if you use another one.
# - The CSAT mapping is 4-5 to +1 and 1-2 to -1. Zendesk's search API only exposes good/bad
# ratings, so a 3 is never ingested. For true 1-5 scores, point the source at your CSAT export and
# use `scale: {min: 1, max: 5}` with `skip_values` set for 3.
# - Idempotency comes from `outcome_ref: id`. Re-reads supersede earlier outcomes for the same
# ticket, and the cursor lives in the asset's own metadata, so reruns never double-count.
# - Placeholders to replace: the Zendesk subdomain, the Snowflake warehouse, database and role
# names, and the receipt table names `ctx_receipt_items` and `ctx_receipt_outcomes`. Check the
# real table names in your Snowflake receipt schema after the first receipt write, and set
# `SNOWFLAKE_SQLALCHEMY_URL` to a `snowflake://...` URL.
# - LLM metadata logging (prompt version, model, tokens, cost) and any human approval step belong
# in the drafting pipeline, which this scaffold doesn't cover. Slack alerts and S3 are not used
# here.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-learn_csat}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'pandas' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/context_receipt_store"
cat > "$DEFS/context_receipt_store/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_connection:
    kind: snowflake
    account_env_var: SNOWFLAKE_ACCOUNT
    user_env_var: SNOWFLAKE_USER
    warehouse: ANALYTICS_WH
    database: ANALYTICS
    schema: RECEIPTS
    role: DAGSTER_ROLE
    password_env_var: SNOWFLAKE_PASSWORD
  sql_schema: ANALYTICS.RECEIPTS
  sql_table_prefix: ctx_
  publish_recent_ratings: true
DCC_YAML

mkdir -p "$DEFS/receipt_outcome_ingestion"
cat > "$DEFS/receipt_outcome_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ReceiptOutcomeIngestionComponent
attributes:
  asset_name: zendesk_csat_outcomes
  store_resource_key: context_receipts
  source:
    kind: http_json
    url: https://YOUR_SUBDOMAIN.zendesk.com/api/v2/search.json?query=type:ticket%20satisfaction:good%20satisfaction:bad
    headers_env: {Authorization: ZENDESK_BASIC_AUTH}
    records_path: results
    next_url_path: next_page
    max_pages: 50
  mapping:
    receipt_id: external_id
    signal_value: csat
    value: satisfaction_rating.score
    value_map: {good: 1.0, good_with_comment: 1.0, bad: -1.0, bad_with_comment: -1.0}
    skip_values: [offered, unoffered]
    outcome_ref: id
    occurred_at: updated_at
    source: zendesk_csat
  on_bad_row: skip
  on_unknown_receipt: skip
  unknown_receipt_grace_hours: 24
  max_rows: 2000
  retry_max_attempts: 4
  cron_schedule: '0 * * * *'
  group_name: receipt_outcomes
DCC_YAML

mkdir -p "$DEFS/receipt_outcome_ingestion_2"
cat > "$DEFS/receipt_outcome_ingestion_2/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ReceiptOutcomeIngestionComponent
attributes:
  asset_name: zendesk_reopen_outcomes
  store_resource_key: context_receipts
  source:
    kind: http_json
    url: https://YOUR_SUBDOMAIN.zendesk.com/api/v2/search.json?query=type:ticket%20tags:ai_reply_reopened
    headers_env: {Authorization: ZENDESK_BASIC_AUTH}
    records_path: results
    next_url_path: next_page
    max_pages: 50
  mapping:
    receipt_id: external_id
    signal_value: reopened
    outcome_ref: id
    occurred_at: updated_at
    source: zendesk_reopen
  on_bad_row: skip
  on_unknown_receipt: skip
  unknown_receipt_grace_hours: 24
  max_rows: 2000
  retry_max_attempts: 4
  cron_schedule: '15 * * * *'
  group_name: receipt_outcomes
DCC_YAML

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: low_csat_source_documents
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  deps: [zendesk_csat_outcomes, zendesk_reopen_outcomes]
  group_name: receipt_outcomes
  query: |
    SELECT i.item_id AS source_document,
           COUNT(DISTINCT o.receipt_id) AS rated_replies,
           AVG(o.value) AS mean_outcome,
           SUM(CASE WHEN o.value < 0 THEN 1 ELSE 0 END) AS negative_outcomes,
           SUM(CASE WHEN o.signal = 'reopened' THEN 1 ELSE 0 END) AS reopens
    FROM ANALYTICS.RECEIPTS.ctx_receipt_items i
    JOIN ANALYTICS.RECEIPTS.ctx_receipt_outcomes o ON o.receipt_id = i.receipt_id
    GROUP BY i.item_id
    HAVING COUNT(DISTINCT o.receipt_id) >= 3
    ORDER BY mean_outcome ASC
    LIMIT 50
  include_preview_metadata: true
  freshness_max_lag_minutes: 120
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
ask SNOWFLAKE_ACCOUNT 'used by Context Receipt Store' 0
ask SNOWFLAKE_USER 'used by Context Receipt Store' 0
ask SNOWFLAKE_PASSWORD 'used by Context Receipt Store' 1
ask SNOWFLAKE_SQLALCHEMY_URL 'used by Database Query' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
