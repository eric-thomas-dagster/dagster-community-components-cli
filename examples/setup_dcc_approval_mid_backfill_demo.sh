#!/usr/bin/env bash
# Example "dcc_approval_mid_backfill" from dagster-community-components-cli/examples/dcc_approval_mid_backfill.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Backfill 12 months of daily fraud-score partitions with our new scoring agent. Before writing
# each partition, compare the score distribution to the previous model's. If the mean shifts more
# than 15% or the high-risk count doubles, pause that partition for human approval with a summary
# chart; approve writes it, skip leaves the old scores in place. Other partitions keep running
# while one waits.
#
# You left the input table, Slack channel and approver IDs blank again. I built the full scaffold
# with those as clearly marked placeholders to replace before the first run. Each of the 12 daily
# partitions is scored by an LLM and staged in Snowflake. A SQL drift check then compares the new
# scores to ANALYTICS.FRAUD.FRAUD_SCORES. Only partitions with a mean shift over 15% or a doubled
# high-risk count park for Slack approval, and the other partitions keep running.
#
# Before the first run, check these assumptions:
# - Placeholders to replace (you left these blank): <INPUT_DB.SCHEMA.TABLE> and <DATE_COLUMN> in
# fraud_score's query, Slack channel C0123ABCDEF, approver user IDs U0123ABCDEF,
# <APPROVALS_BUCKET> (S3), and partition_start 2025-01-01 (a stand-in for 12 months before today,
# in all instances).
# - Table assumptions: FRAUD_SCORES has TXN_ID, SCORE and SCORE_DATE columns. FRAUD_SCORES_STAGING
# is created in ANALYTICS.FRAUD on first write. The agent sees every column (SELECT *), scores run
# 0-1, and high risk means score >= 0.8. A day with no baseline rows is published without review.
# SNOWFLAKE_SQLALCHEMY_URL holds a snowflake:// SQLAlchemy URL.
# - Gate flow: the drift math is SQL, not the LLM. A drifted partition parks at `approve` (mode:
# park) and the run ends, so other partitions keep going. Slack polling resumes it on ✅. ❌ fails
# that partition, so its publish never runs and the old scores stay. Start the 12-month backfill
# from the `fraud` group. After an approval, materialize fraud_scores_publish for that partition;
# auto-publishing after a resume isn't wired up.
# - Every scoring step records agentic_prompt_version (v1), model, agentic_step_tokens and
# agentic_step_cost_usd as asset metadata. policy.budget caps cost at $5 per run. Models are
# anthropic/claude-sonnet-5-5 for scoring and claude-haiku-5-5 for a trivial triage step that
# reads the SQL flag.
# - The 'chart' is a text histogram inside the Slack message, because the gate posts text only. An
# image chart would need Report Tools Server plus a slack_reply flow, which I left out. The Slack
# bot polls the channel, so no public URL is needed.
# - Unconfirmed from the docs I could read: agentic_pipeline's source field names
# (database_url_env_var, asset_key) and the `equals` predicate in `when`. The explode_field
# `scores` is also my guess at where the scoring step stores its parsed output. Run
# validate_pipeline from agentic_pipeline_authoring_tools, or `dg check defs`, and adjust before
# the first backfill.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-approval_mid_backfill}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'dagster-snowflake' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'requests' 'slack_sdk>=3.0' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/snowflake_resource"
cat > "$DEFS/snowflake_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  database: ANALYTICS
  schema_name: FRAUD
  warehouse: COMPUTE_WH
  role: DAGSTER_ROLE
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
# defs/fraud_score/defs.yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: fraud_score
  group_name: fraud
  partition_type: daily
  partition_start: "2025-01-01"   # placeholder: set to 12 months before today
  backfill_policy: multi_run
  source:
    kind: database
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    query: "SELECT * FROM <INPUT_DB.SCHEMA.TABLE> WHERE <DATE_COLUMN> = {partition_key}"
  policy:
    budget:
      max_cost_usd: 5.0
  steps:
    - id: score
      op: extract
      version: v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_tokens: 16000
      system_prompt: |
        You are a fraud-scoring agent. Score every transaction from 0 (legitimate) to 1 (certain fraud).
        Use only the fields given. Return one entry per transaction and never invent TXN_IDs.
      prompt_template: |
        Transactions for {partition_key} (rows from the warehouse):
        {text}
        Return a score for every TXN_ID.
      output_schema:
        type: object
        properties:
          scores:
            type: array
            items:
              type: object
              properties:
                TXN_ID: {type: string}
                SCORE: {type: number}
              required: [TXN_ID, SCORE]
        required: [scores]
  outputs:
    assets: [score]
---
# defs/fraud_review/defs.yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: fraud_review
  group_name: fraud
  partition_type: daily
  partition_start: "2025-01-01"   # placeholder: same start as fraud_score
  backfill_policy: multi_run
  source:
    kind: upstream_asset
    asset_key: fraud_drift
  steps:
    - id: triage
      op: extract
      version: v1
      model: anthropic/claude-haiku-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_tokens: 4000
      prompt_template: |
        Fraud drift report:
        {text}
        Set decision to review_required if the report's first line starts with REVIEW_REQUIRED, otherwise no_review.
        Copy the whole report verbatim into summary.
      output_schema:
        type: object
        properties:
          decision: {type: string, enum: [review_required, no_review]}
          summary: {type: string}
        required: [decision, summary]
    - id: gate
      op: approve
      source: triage
      mode: park
      when: {source: triage, field: decision, equals: review_required}
      approval_dir: s3://<APPROVALS_BUCKET>/fraud-approvals
      checkpoint_dir: s3://<APPROVALS_BUCKET>/fraud-checkpoints
      key: "fraud-{partition_key}"
      summary: "{text}"
      park_expires_hours: 168
  outputs:
    assets: [gate]
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: fraud_scores_new
  upstream_asset_key: fraud_score_score
  mode: explode
  explode_field: scores
  add_run_columns: false
  extra_columns:
    SCORE_DATE: "{partition_key}"
  group_name: fraud
  partition_type: daily
  partition_start: "2025-01-01"
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
# defs/fraud_scores_staging/defs.yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: fraud_scores_staging
  upstream_asset_key: fraud_scores_new
  resource_key: snowflake_resource
  database: ANALYTICS
  table: FRAUD_SCORES_STAGING
  if_exists: upsert
  upsert_key_columns: [SCORE_DATE, TXN_ID]
  group_name: fraud
  partition_type: daily
  partition_start: "2025-01-01"
  partition_date_column: SCORE_DATE
---
# defs/fraud_scores_publish/defs.yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: fraud_scores_publish
  upstream_asset_key: fraud_scores_new
  deps: [fraud_review_gate]
  resource_key: snowflake_resource
  database: ANALYTICS
  table: FRAUD_SCORES
  if_exists: upsert
  upsert_key_columns: [SCORE_DATE, TXN_ID]
  group_name: fraud
  partition_type: daily
  partition_start: "2025-01-01"
  partition_date_column: SCORE_DATE
DCC_YAML

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: fraud_drift
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  deps: [fraud_scores_staging]
  group_name: fraud
  partition_type: daily
  partition_start: "2025-01-01"
  partition_date_column: SCORE_DATE
  query: |
    WITH n AS (SELECT SCORE FROM ANALYTICS.FRAUD.FRAUD_SCORES_STAGING WHERE SCORE_DATE = :partition_date),
    o AS (SELECT SCORE FROM ANALYTICS.FRAUD.FRAUD_SCORES WHERE SCORE_DATE = :partition_date),
    s AS (
      SELECT (SELECT AVG(SCORE) FROM n) AS new_mean, (SELECT AVG(SCORE) FROM o) AS old_mean,
             (SELECT COUNT_IF(SCORE >= 0.8) FROM n) AS new_high, (SELECT COUNT_IF(SCORE >= 0.8) FROM o) AS old_high
    ),
    d AS (
      SELECT s.*, COALESCE(ABS(new_mean - old_mean) > 0.15 * old_mean
                           OR (old_high > 0 AND new_high >= 2 * old_high), FALSE) AS drifted
      FROM s
    ),
    bk AS (SELECT column1 AS v FROM VALUES (0),(1),(2),(3),(4)),
    nb AS (SELECT FLOOR(LEAST(SCORE, 0.999) * 5) AS v, COUNT(*) AS c FROM n GROUP BY 1),
    ob AS (SELECT FLOOR(LEAST(SCORE, 0.999) * 5) AS v, COUNT(*) AS c FROM o GROUP BY 1),
    h AS (
      SELECT LISTAGG(
        TO_VARCHAR(bk.v / 5.0, '0.0') || ' old ' ||
        REPEAT('#', COALESCE(ROUND(20 * COALESCE(ob.c, 0) / NULLIF((SELECT COUNT(*) FROM o), 0)), 0)::INT) || CHAR(10) ||
        '    new ' || REPEAT('#', COALESCE(ROUND(20 * COALESCE(nb.c, 0) / NULLIF((SELECT COUNT(*) FROM n), 0)), 0)::INT),
        CHAR(10)) WITHIN GROUP (ORDER BY bk.v) AS chart
      FROM bk LEFT JOIN nb ON nb.v = bk.v LEFT JOIN ob ON ob.v = bk.v
    )
    SELECT :partition_date AS score_date, d.new_mean, d.old_mean, d.new_high, d.old_high, d.drifted,
           (CASE WHEN d.drifted THEN 'REVIEW_REQUIRED' ELSE 'NO_REVIEW' END) || ' ' || :partition_date || CHAR(10) ||
           'mean old ' || COALESCE(TO_VARCHAR(d.old_mean, '0.000'), 'n/a') || ' -> new ' || COALESCE(TO_VARCHAR(d.new_mean, '0.000'), 'n/a') ||
           ' (' || COALESCE(TO_VARCHAR(100 * (d.new_mean - d.old_mean) / NULLIF(d.old_mean, 0), '0.0'), 'n/a') || '%)' || CHAR(10) ||
           'high-risk >=0.8 old ' || COALESCE(d.old_high::VARCHAR, 'n/a') || ' -> new ' || COALESCE(d.new_high::VARCHAR, 'n/a') || CHAR(10) ||
           'score distribution (# = share of rows):' || CHAR(10) || h.chart AS summary
    FROM d CROSS JOIN h
DCC_YAML

mkdir -p "$DEFS/slack_approval_gate"
cat > "$DEFS/slack_approval_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: fraud_review_slack
  target: agentic_pipeline
  approval_dir: s3://<APPROVALS_BUCKET>/fraud-approvals
  slack_channel: C0123ABCDEF            # placeholder: your channel ID
  approver_allowlist: [U0123ABCDEF]     # placeholder: approver Slack user IDs
  required_approvers: 1
  poll_interval_seconds: 30
  group_name: fraud
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: fraud_daily
  cron_expression: "0 7 * * *"
  asset_keys:
    - fraud_score_score
    - fraud_scores_new
    - fraud_scores_staging
    - fraud_drift
    - fraud_review_gate
    - fraud_scores_publish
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
ask SNOWFLAKE_ACCOUNT 'used by Snowflake Resource' 0
ask SNOWFLAKE_USER 'used by Snowflake Resource' 0
ask SNOWFLAKE_PASSWORD 'used by Snowflake Resource' 1
ask SNOWFLAKE_SQLALCHEMY_URL 'used by Agentic Pipeline' 1
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
