#!/usr/bin/env bash
# Example "dcc_agent_writing_pipeline" from dagster-community-components-cli/examples/dcc_agent_writing_pipeline.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Create a new Dagster pipeline that ingests Stripe charges, customers and refunds into Snowflake
# RAW_STRIPE daily at 3am, using existing registry components only. Add freshness checks (warn at
# 26 hours) and a row-count anomaly check. Run dg check and fix every error until it passes. Open
# a pull request with the generated YAML and a summary of what each component does. Do not deploy
# until the PR is approved.
#
# The plan is Stripe Ingestion loading straight into Snowflake `RAW_STRIPE` as one asset,
# `stripe_raw`. It adds a CronSchedule at 03:00, a Freshness Check (warn at 26h), Enhanced Data
# Quality Checks for row-count anomalies, and a Slack failure alert. Two gaps: the Stripe
# component has no `refunds` resource, and I can't run `dg check` or open the PR from here.
#
# Before the first run, check these assumptions:
# - Refunds: Stripe Ingestion's resource list has no `refunds`. `balance_transactions` includes
# refund-type rows as a stand-in. For true refunds, add `dlt_load_collection` (rest_api, endpoint
# `refunds`) to the same RAW_STRIPE schema; I haven't written that YAML.
# - One asset, `stripe_raw`, covers all three resources. Switch to `asset_shape: multi_asset` if
# you want per-resource selection. Freshness reads dlt's `RAW_STRIPE._DLT_LOADS.INSERTED_AT`,
# which is load time. It warns at 1560 min (26h) and errors at 2880 min (48h).
# - Row-count anomaly: the schema doesn't list the allowed values for `data_source_type` and
# `sample_method`. `database` and `random` are my best guesses, and `dg check` will confirm them.
# The z-score method needs about 14 runs of history before it flags anything. The table name
# `RAW_STRIPE.CHARGES` assumes dlt's default naming.
# - Placeholders to replace: Snowflake database, warehouse and role (ANALYTICS / LOADING_WH /
# LOADER), the Slack channel ID, and the env var names. Secrets are read only from env vars. No
# LLM steps are used, so prompt-version metadata doesn't apply.
# - Not done here: running `dg check defs`, fixing its errors, and opening the PR. The server's
# scaffold step runs `dg check defs`. The PR should be opened from the generated project (`gh pr
# create`), and nothing is deployed. The PR summary can reuse the component descriptions above.
# - Schedule is 03:00 UTC; change `execution_timezone` if you want local time. A human-approval
# step is only needed for deploy, which you said to hold until the PR is approved, so no gate
# component is included.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-agent_writing}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'dagster-snowflake' 'dlt[duckdb]>=0.4.0' 'numpy>=1.21.0' 'pandas>=1.3.0' 'pandas>=1.5.0' 'requests' 'scipy>=1.7.0' 'sqlalchemy'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/stripe_ingestion"
cat > "$DEFS/stripe_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.StripeIngestionComponent
attributes:
  asset_name: stripe_raw
  resources: charges,customers,balance_transactions
  api_key_env_var: STRIPE_API_KEY
  incremental: true
  destination: snowflake
  destination_credentials_env_var: SNOWFLAKE_DLT_CREDENTIALS_URL
  dataset_name: RAW_STRIPE
  persist_only: true
  group_name: stripe
  retry_policy_max_retries: 3
  retry_policy_backoff: exponential
DCC_YAML

mkdir -p "$DEFS/snowflake_resource"
cat > "$DEFS/snowflake_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  database: ANALYTICS
  warehouse: LOADING_WH
  role: LOADER
  schema_name: RAW_STRIPE
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: stripe_daily_3am
  cron_expression: '0 3 * * *'
  execution_timezone: UTC
  asset_keys:
    - stripe_raw
  default_status: RUNNING
  if_running: skip
DCC_YAML

mkdir -p "$DEFS/freshness_check"
cat > "$DEFS/freshness_check/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FreshnessCheckComponent
attributes:
  asset_key: stripe_raw
  check_name: stripe_raw_freshness
  resource_key: snowflake_resource
  table_name: RAW_STRIPE._DLT_LOADS
  timestamp_column: INSERTED_AT
  warn_lag_minutes: 1560
  max_lag_minutes: 2880
  severity: ERROR
DCC_YAML

mkdir -p "$DEFS/enhanced_data_quality_checks"
cat > "$DEFS/enhanced_data_quality_checks/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.EnhancedDataQualityChecks
attributes:
  data_source_type: database
  table_name: RAW_STRIPE.CHARGES
  database_resource_key: snowflake_resource
  sample_method: random
  anomaly_detection:
    - name: charges_row_count_anomaly
      metric: num_rows
      method: z_score
      threshold: 3.0
      history: 14
      blocking: false
      severity: WARN
DCC_YAML

mkdir -p "$DEFS/failure_alert_sensor"
cat > "$DEFS/failure_alert_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: stripe_failure_alerts
  assets:
    - stripe_raw
  checks:
    - 'stripe_raw:stripe_raw_freshness'
  include_warnings: true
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
ask STRIPE_API_KEY 'used by Stripe Ingestion' 1
ask SNOWFLAKE_DLT_CREDENTIALS_URL 'used by Stripe Ingestion' 1
ask SNOWFLAKE_ACCOUNT 'used by Snowflake Resource' 0
ask SNOWFLAKE_USER 'used by Snowflake Resource' 0
ask SNOWFLAKE_PASSWORD 'used by Snowflake Resource' 1
ask SLACK_BOT_TOKEN 'used by Failure Alert Sensor' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
