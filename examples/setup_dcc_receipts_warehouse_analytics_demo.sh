#!/usr/bin/env bash
# Example "dcc_receipts_warehouse_analytics" from dagster-community-components-cli/examples/dcc_receipts_warehouse_analytics.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Use context_receipt_sync to land the five canonical receipt tables in Snowflake schema
# AI_RECEIPTS, incrementally. Build dbt models on top for: answers per day by agent, average
# chunks per answer, most-used and least-used chunks, outcome rate by context recipe version, and
# items retrieved but never used. Add a freshness check so the receipt tables are never more than
# 1 hour behind the store.
#
# The plan: a receipt store resource, `context_receipt_sync` into Snowflake `AI_RECEIPTS` every 10
# minutes (cursor in `context_sync_state`), dbt models on top, a 60-minute freshness check, and
# Slack alerts. The dbt model column names are my assumptions and I haven't checked them against
# the real DDL.
#
# Before the first run, check these assumptions:
# - The sync only reads a store that its host can reach. SQLite is not shared across Dagster+
# Serverless runs, so use a hosted store backend or run the sync where the store file lives.
# - CONTEXT_RECEIPTS_SQL_URL looks like
# snowflake://user:pass@account/ANALYTICS/AI_RECEIPTS?warehouse=W&role=R. The Slack channel ID
# C0123ABCDEF is a placeholder, and SLACK_BOT_TOKEN is the bot token env var.
# - dbt models in ./dbt read the five receipt tables as sources: answers_per_day_by_agent,
# avg_chunks_per_answer, chunk_usage (most/least used), outcome_rate_by_recipe_version,
# unused_retrieved_items. They are built from context_receipts, context_receipt_items,
# context_receipt_events and context_receipt_excluded. They need dbt-snowflake and a profiles.yml
# using env vars.
# - The column names are guesses; check them against the DDL the sync creates: created_at on the
# receipts table, and recipe_version and agent in the receipt data or payload_json.
# Retrieved-but-never-used means items with no output_attached or positive outcome event.
# - The freshness check measures lag against the newest receipt in Snowflake. With the 10-minute
# schedule, a 60-minute limit catches a stalled sync, but not a store with no new receipts. Add a
# dbt source freshness test if you want that case covered too.
# - The `project` field on enriched_dbt_project is inherited from the base dbt component; I
# couldn't see it in the schema I fetched. If it fails, use the official
# dagster_dbt.DbtProjectComponent instead.
# - There are no LLM steps in this pipeline, so prompt, model, token and cost metadata does not
# apply. No human approval step is included.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-receipts_warehouse_analytics}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'dagster-dbt' 'dagster-gcp' 'dbt-bigquery' 'google-cloud-bigquery' 'requests' 'sqlalchemy'
DEFS=$(ls -d src/*/defs | head -1)

# A starter dbt project so the definitions load. Replace it with your own: put your dbt project in ./dbt
# (or change the component's project: path). Connection settings come from the env vars in dbt/profiles.yml.
if [ ! -f 'dbt/dbt_project.yml' ]; then
  mkdir -p 'dbt/models'
  cat > 'dbt/dbt_project.yml' <<'DCC_DBT'
name: dcc_starter
version: '1.0.0'
profile: dcc_starter
model-paths: [models]
DCC_DBT
  cat > 'dbt/profiles.yml' <<'DCC_DBT'
dcc_starter:
  target: dev
  outputs:
    dev:
      type: bigquery
      method: oauth
      project: "{{ env_var('DBT_BIGQUERY_PROJECT', 'my-gcp-project') }}"
      dataset: "{{ env_var('DBT_SCHEMA', 'analytics') }}"
      threads: 4
DCC_DBT
  cat > 'dbt/models/example_model.sql' <<'DCC_DBT'
select 1 as id
DCC_DBT
fi

mkdir -p "$DEFS/context_receipt_store"
cat > "$DEFS/context_receipt_store/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  database_path: ./context-receipts.sqlite3
DCC_YAML

mkdir -p "$DEFS/context_receipt_sync"
cat > "$DEFS/context_receipt_sync/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextReceiptSyncComponent
attributes:
  asset_name: context_receipt_sync
  store_resource_key: context_receipts
  backend: sql
  sql_url_env_var: CONTEXT_RECEIPTS_SQL_URL
  sql_dialect: snowflake
  dataset: ANALYTICS.AI_RECEIPTS
  batch_size: 5000
  max_batches: 20
  cron_schedule: '*/10 * * * *'
  kinds: [snowflake]
  retry_policy_max_retries: 2
DCC_YAML

mkdir -p "$DEFS/sql_url_resource"
cat > "$DEFS/sql_url_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SQLUrlResourceComponent
attributes:
  resource_key: snowflake_sql
  connection_url_env_var: CONTEXT_RECEIPTS_SQL_URL
DCC_YAML

mkdir -p "$DEFS/freshness_check"
cat > "$DEFS/freshness_check/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FreshnessCheckComponent
attributes:
  asset_key: context_receipt_sync
  check_name: receipts_within_1h
  resource_key: snowflake_sql
  table_name: ANALYTICS.AI_RECEIPTS.context_receipts
  timestamp_column: created_at
  max_lag_minutes: 60
  warn_lag_minutes: 30
DCC_YAML

mkdir -p "$DEFS/enriched_dbt_project"
cat > "$DEFS/enriched_dbt_project/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.EnrichedDbtProjectComponent
attributes:
  project: '{{ project_root }}/dbt'
  derive_freshness_policies: true
  emit_contract_checks: true
DCC_YAML

mkdir -p "$DEFS/failure_alert_sensor"
cat > "$DEFS/failure_alert_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: receipts_alerts
  assets: [context_receipt_sync]
  checks: ['context_receipt_sync:receipts_within_1h']
  notify_on_recovery: true
  slack:
    bot_token_env_var: SLACK_BOT_TOKEN
    channel: C0123ABCDEF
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
ask CONTEXT_RECEIPTS_SQL_URL 'used by Context Receipt Sync' 1
ask SLACK_BOT_TOKEN 'used by Failure Alert Sensor' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
