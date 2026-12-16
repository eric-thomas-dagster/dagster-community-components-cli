#!/usr/bin/env bash
# Example "dcc_scheduled_and_event_driven" from dagster-community-components-cli/examples/dcc_scheduled_and_event_driven.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# The product_catalog_enrichment asset should do a full refresh nightly at 1am, and also update
# individual products within 5 minutes when a webhook from Shopify signals a product change.
# Event-driven updates must not be redone by the nightly run unless the product changed again, and
# the nightly run must not overwrite a newer event-driven update.
#
# One `product_catalog_enrichment` asset runs in two modes. A 1am nightly schedule launches `full`
# mode. A sensor launches `event` mode within about a minute of a Shopify webhook reaching SQS, so
# it meets the 5-minute target. A Snowflake state table keyed by product (the Shopify `updated_at`
# that was enriched) makes both rules hold: the nightly run skips products already enriched at
# their current version, and a guarded MERGE never lets an older result overwrite a newer one.
#
# Before the first run, check these assumptions:
# - You must write two small Python modules, which the registry does not generate:
# `catalog/enrichment.py:enrich_products` and `catalog/sensors.py:queue_has_product_events`. Both
# are plain functions, roughly 60-100 lines.
# - The run mode comes from the run tag `enrichment_mode`, which each job sets (`full` or
# `event`). The callable reads it from the run context. If no tag is present, treat the run as
# event mode.
# - Event mode: the asset drains SQS itself, in batches of 10, and deletes each message only after
# its Snowflake MERGE commits. A failed run therefore loses no events. Configure a DLQ on the
# queue.
# - Full mode: the asset pulls products from Shopify. It skips any product whose Shopify
# `updated_at` is not newer than the watermark in the state table. The Snowflake MERGE only writes
# when the incoming `updated_at` is greater than the stored one, so a stale nightly row can never
# overwrite a newer event-driven row. An event for an unchanged product is skipped the same way.
# - The state table has one row per product: product_id, source_updated_at, enriched_at,
# content_hash, prompt_version and mode. A prompt version bump forces re-enrichment. For LLM
# metadata the callable calls `dg.AssetExecutionContext.get().add_output_metadata(...)` to record
# prompt_version, model, input/output tokens and cost_usd. I did not verify that this call works
# inside the callable.
# - Shopify webhooks (products/update, products/create) reach SQS via EventBridge or API Gateway
# -> SQS. The sensor callable should skip a tick if an `enrich_on_event` run is already active.
# Set a concurrency limit of 1 for the pool `catalog_enrichment` in Dagster+ so full and event
# runs never overlap.
# - Placeholders to replace: Snowflake database/schema/table names, the Slack channel ID, the
# timezone (UTC assumed), and the model (the default is `anthropic/claude-sonnet-5-5` via
# LiteLLM). No human approval step is included, since none was requested.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-scheduled_event_driven}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'boto3' 'dagster-snowflake' 'jinja2' 'requests'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/snowflake_resource"
cat > "$DEFS/snowflake_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse: TRANSFORM_WH
  database: ANALYTICS
  schema_name: CATALOG
  role: DAGSTER_ROLE
DCC_YAML

mkdir -p "$DEFS/python_callable_asset"
cat > "$DEFS/python_callable_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PythonCallableAssetComponent
attributes:
  asset_key: product_catalog_enrichment
  callable_path: catalog.enrichment:enrich_products
  context_mode: none
  pool: catalog_enrichment
  group_name: catalog
  kinds: [python, snowflake]
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 30
  kwargs:
    queue_url_env_var: SHOPIFY_EVENTS_QUEUE_URL
    target_table: ANALYTICS.CATALOG.PRODUCT_ENRICHED
    state_table: ANALYTICS.CATALOG.PRODUCT_ENRICHMENT_STATE
    prompt_version: v1
    model: anthropic/claude-sonnet-5-5
  description: Nightly full refresh plus SQS-driven per-product updates, guarded by a per-product Shopify updated_at watermark.
DCC_YAML

mkdir -p "$DEFS/asset_job"
cat > "$DEFS/asset_job/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: enrich_on_event
  asset_keys: [product_catalog_enrichment]
  description: Event-mode run. The asset drains the Shopify change queue.
  tags:
    enrichment_mode: event
DCC_YAML

mkdir -p "$DEFS/asset_job_2"
cat > "$DEFS/asset_job_2/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: product_catalog_full_refresh
  asset_keys: [product_catalog_enrichment]
  description: Full-mode run over every Shopify product, skipping products already enriched at their current version.
  tags:
    enrichment_mode: full
DCC_YAML

mkdir -p "$DEFS/python_sensor"
cat > "$DEFS/python_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PythonSensorComponent
attributes:
  sensor_name: shopify_product_change_sensor
  callable_path: catalog.sensors:queue_has_product_events
  job_name: enrich_on_event
  mode: trigger
  fire_mode: every_true_tick
  minimum_interval_seconds: 30
  default_status: running
  kwargs:
    queue_url_env_var: SHOPIFY_EVENTS_QUEUE_URL
    job_name: enrich_on_event
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: product_catalog_nightly_full_refresh
  cron_expression: "0 1 * * *"
  execution_timezone: UTC
  existing_job_name: product_catalog_full_refresh
  default_status: RUNNING
  if_running: skip
DCC_YAML

mkdir -p "$DEFS/failure_alert_sensor"
cat > "$DEFS/failure_alert_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: notify_catalog_enrichment_failures
  assets: [product_catalog_enrichment]
  label: Product catalog enrichment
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
ask SNOWFLAKE_ACCOUNT 'used by Snowflake Resource' 0
ask SNOWFLAKE_USER 'used by Snowflake Resource' 0
ask SNOWFLAKE_PASSWORD 'used by Snowflake Resource' 1
ask SHOPIFY_EVENTS_QUEUE_URL 'used by PythonCallableAsset' 1
ask SLACK_BOT_TOKEN 'used by Failure Alert Sensor' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
