#!/usr/bin/env bash
# Example "dcc_review_sentiment" from dagster-community-components-cli/examples/dcc_review_sentiment.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Every night at 2am, load the previous day's product reviews from the reviews API. For each
# review, use an LLM to return sentiment (positive, neutral, negative), main topic, and severity
# from 1 to 5. Save results to Snowflake partitioned by day. Post a Slack summary to
# #product-feedback with counts by sentiment and the three most severe negative reviews.
#
# The nightly 2am pipeline is a daily-partitioned chain. It fetches yesterday's reviews, has
# Claude return sentiment, topic and severity for each one, upserts them into Snowflake, and posts
# the sentiment counts and the three most severe negative reviews to #product-feedback. You still
# need to replace the reviews API URL placeholder, and I couldn't check the `agentic_pipeline`
# `map` and `source` field names, so validate them before the first run (see assumptions).
#
# Before the first run, check these assumptions:
# - Placeholder to replace: `api_url` in reviews_raw (https://REPLACE_ME/v1/reviews). You left it
# blank and it has no safe default. Also confirm the response has reviews under `data` with fields
# id, text, product_id, rating.
# - Unverified `agentic_pipeline` field names: I couldn't see the per-op schema.
# `source.asset_key`, the `{item}` placeholder, `output_schema` and `output_join: records` follow
# the support_ticket_triage walkthrough and component conventions. The `explode_field: records` in
# Agent Result to DataFrame depends on them. Check with `dg check defs` and the
# agentic_pipeline_authoring_tools `validate_pipeline` before the first run.
# - LLM auditing: Agentic Pipeline emits agentic_prompt_version (`version: v1`, plus a prompt
# hash), model, agentic_step_tokens and agentic_step_cost_usd as asset metadata on
# `review_analyze`. Bump `version` whenever you edit the prompt.
# - The model is `anthropic/claude-haiku-5-5` and LiteLLM reads ANTHROPIC_API_KEY. Only text,
# product and rating are needed in the prompt. Add `{item}` fields if the review text sits under a
# different key.
# - Snowflake rows are upserted on (id, review_day) into PRODUCT_REVIEW_ANALYSIS in the
# connection's default database and schema. Credentials come from SNOWFLAKE_ACCOUNT /
# SNOWFLAKE_USER / SNOWFLAKE_PASSWORD, and the table is auto-created.
# - The schedule fires 02:00 UTC for yesterday's partition (partitions are UTC by default). The
# Slack digest is gated on the Snowflake write, and the bot must be invited to #product-feedback.
# No review pagination is configured; add a `pagination` block if the API pages results.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-review_sentiment}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'aws-encryption-sdk' 'dagster-slack' 'duckdb' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'requests' 'requests>=2.28.0' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy>=1.4'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/rest_api_ingestion"
cat > "$DEFS/rest_api_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.RestApiIngestionComponent
attributes:
  asset_name: reviews_raw
  api_url: https://REPLACE_ME/v1/reviews   # <-- your reviews API endpoint
  method: GET
  auth_type: bearer
  auth_token: ${REVIEWS_API_TOKEN}
  params: '{"created_after": "{partition_date}", "created_before": "{partition_date_next}"}'
  json_path: data
  partition_type: daily
  partition_start: "2025-01-01"
  retry_policy_max_retries: 3
  group_name: product_reviews
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: review
  group_name: product_reviews
  partition_type: daily
  partition_start: "2025-01-01"
  source:
    kind: upstream_asset
    asset_key: reviews_raw
  steps:
    - id: analyze
      op: map
      model: anthropic/claude-haiku-5-5
      version: v1
      max_tokens: 4000
      prompt_template: |
        You analyse customer product reviews. Return sentiment (positive, neutral or negative),
        the main topic as 1-3 lowercase words, and severity from 1 (trivial) to 5 (critical:
        safety, data loss, billing or legal problems). Use severity 1 for positive reviews.
        Review: {item}
      output_schema:
        type: object
        properties:
          sentiment: {type: string, enum: [positive, neutral, negative]}
          topic: {type: string}
          severity: {type: integer, minimum: 1, maximum: 5}
        required: [sentiment, topic, severity]
      output_join: records
  outputs:
    assets: [analyze]
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: review_analysis
  upstream_asset_key: review_analyze
  mode: explode
  explode_field: records
  add_run_columns: true
  extra_columns:
    review_day: "{partition_key}"
  partition_type: daily
  partition_start: "2025-01-01"
  group_name: product_reviews
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: review_analysis_snowflake
  upstream_asset_key: review_analysis
  table: PRODUCT_REVIEW_ANALYSIS
  if_exists: upsert
  upsert_key_columns: [id, review_day]
  merge_schema: true
  partition_type: daily
  partition_start: "2025-01-01"
  retry_policy_max_retries: 2
  group_name: product_reviews
DCC_YAML

mkdir -p "$DEFS/pandas_pipeline"
cat > "$DEFS/pandas_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: review_digest
  upstream_asset_key: review_analysis
  deps: [review_analysis_snowflake]
  partition_type: daily
  partition_start: "2025-01-01"
  group_name: product_reviews
  operations:
    - op: sql
      sql: |
        SELECT
          max(review_day) AS review_day,
          count(*) AS total,
          count(*) FILTER (WHERE sentiment = 'positive') AS positive,
          count(*) FILTER (WHERE sentiment = 'neutral') AS neutral,
          count(*) FILTER (WHERE sentiment = 'negative') AS negative,
          (SELECT coalesce(string_agg(
                    '• [severity ' || CAST(severity AS VARCHAR) || '] ' || topic || ': ' || substr(CAST(text AS VARCHAR), 1, 160),
                    chr(10) ORDER BY severity DESC), 'none')
             FROM (SELECT * FROM self WHERE sentiment = 'negative'
                   ORDER BY severity DESC LIMIT 3)) AS top_negative
        FROM self
DCC_YAML

mkdir -p "$DEFS/slack_message_send"
cat > "$DEFS/slack_message_send/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: review_digest_slack
  upstream_asset_key: review_digest
  token_env_var: SLACK_BOT_TOKEN
  mode: per_row
  channel_template: "#product-feedback"
  message_template: |
    *Product reviews for {review_day}* ({total} analysed)
    :large_green_circle: Positive: {positive}   :white_circle: Neutral: {neutral}   :red_circle: Negative: {negative}
    *Three most severe negative reviews:*
    {top_negative}
  partition_type: daily
  partition_start: "2025-01-01"
  group_name: product_reviews
  retry_policy_max_retries: 2
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: nightly_product_reviews
  cron_expression: "0 2 * * *"
  asset_keys:
    - reviews_raw
    - review_analyze
    - review_analysis
    - review_analysis_snowflake
    - review_digest
    - review_digest_slack
  partition_type: daily
  partition_start: "2025-01-01"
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
ask SLACK_BOT_TOKEN 'used by Slack Message Send' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
