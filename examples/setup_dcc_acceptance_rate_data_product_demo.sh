#!/usr/bin/env bash
# Example "dcc_acceptance_rate_data_product" from dagster-community-components-cli/examples/dcc_acceptance_rate_data_product.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build a weekly asset that aggregates checkpoint results across all data-answering agents:
# artifacts submitted, accepted, rejected, top rejection reasons, by agent, metric and week. Add
# an asset check that fails if any agent's acceptance rate drops more than 10 points week over
# week, and post a Slack alert to #data-eng when it does. Make the history queryable in Snowflake.
#
# The pipeline lists the Checkpoint ledger JSON from S3, aggregates it weekly by agent, metric and
# week, and loads the result to ANALYTICS.AGENTS.CHECKPOINT_WEEKLY in Snowflake. A non-blocking
# asset check on the summary fails when any agent's acceptance rate drops more than 10 points week
# over week, and posts to #data-eng through the Slack webhook. A Monday cron schedule runs the
# whole chain.
#
# Before the first run, check these assumptions:
# - Each artifact in the ledger is one `.json` file (a single JSON object or a records-style JSON)
# under s3://my-bucket/checkpoints. It carries agent, metric, flavor, feedback and submitted_at.
# The Checkpoint docs don't say how the ledger is laid out, so check one file; if entries are
# JSONL, change the glob and `format`.
# - Accepted means flavor is 'success' or 'warning'; rejected means flavor is 'failure', the same
# rule as Checkpoint. Only completed weeks (Monday start, UTC) are reported, so the alert compares
# the last two full weeks.
# - The alert uses the worst per-agent change in the latest week. The Slack message gives the
# number only. The agent names are in the Snowflake table, filtered with
# agent_acceptance_delta_pts < -10. An agent with no artifacts in the prior week has no delta and
# is not checked.
# - The alert is a non-blocking ERROR check, so the Snowflake load still runs when it fails. The
# Slack webhook (SLACK_DATA_ENG_WEBHOOK_URL) is created for #data-eng, so no channel ID is needed.
# - The Snowflake table is fully rebuilt each run (`replace`). The S3 ledger is the source of
# truth, so this stays idempotent. Replace the placeholders: warehouse COMPUTE_WH, and the AWS
# credentials, which come from the standard AWS environment chain.
# - The Checkpoint component and your agents are assumed to be deployed already. This scaffold
# only reports on their ledger. It has no LLM step, so there is no prompt version, token or cost
# metadata to log. It needs no human-approval step, because it only reads and reports.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-acceptance_rate_data}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'aws-encryption-sdk' 'dagster-snowflake' 'duckdb' 'fsspec>=2024.0.0' 'pandas' 'pandas>=2.0.0' 'requests' 'snowflake-connector-python[pandas]>=3.4.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/file_lister"
cat > "$DEFS/file_lister/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FileListerComponent
attributes:
  asset_name: checkpoint_ledger_files
  path: 's3://my-bucket/checkpoints/**/*.json'
  download: false
  group_name: checkpoint_reporting
  kinds: [s3]
DCC_YAML

mkdir -p "$DEFS/dataframe_from_file_list"
cat > "$DEFS/dataframe_from_file_list/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeFromFileListComponent
attributes:
  asset_name: checkpoint_ledger_entries
  upstream_asset_key: checkpoint_ledger_files
  path_column: path
  format: json
  file_name_field: ledger_file
  file_name_format: name
  on_missing_file: skip
  group_name: checkpoint_reporting
DCC_YAML

mkdir -p "$DEFS/pandas_pipeline"
cat > "$DEFS/pandas_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: checkpoint_weekly_summary
  upstream_asset_key: checkpoint_ledger_entries
  group_name: checkpoint_reporting
  description: Weekly checkpoint results by agent, metric and week, with the acceptance-rate change per agent.
  operations:
    # drops non-artifact files such as .judge_cache entries
    - op: drop_nulls
      subset: [submitted_at, agent]
    - op: sql
      sql: |
        WITH base AS (
          SELECT
            CAST(agent AS VARCHAR) AS agent,
            CAST(metric AS VARCHAR) AS metric,
            CAST(date_trunc('week', CAST(submitted_at AS TIMESTAMP)) AS DATE) AS week,
            CAST(flavor AS VARCHAR) AS flavor,
            CAST(feedback AS VARCHAR) AS feedback
          FROM self
          WHERE CAST(date_trunc('week', CAST(submitted_at AS TIMESTAMP)) AS DATE)
                < CAST(date_trunc('week', current_date) AS DATE)
        ),
        agg AS (
          SELECT agent, metric, week,
            COUNT(*) AS artifacts_submitted,
            COUNT(*) FILTER (WHERE flavor <> 'failure') AS artifacts_accepted,
            COUNT(*) FILTER (WHERE flavor = 'failure') AS artifacts_rejected,
            COUNT(*) FILTER (WHERE flavor = 'warning') AS artifacts_accepted_with_warning
          FROM base GROUP BY 1, 2, 3
        ),
        reasons AS (
          SELECT agent, metric, week, feedback, COUNT(*) AS n,
            ROW_NUMBER() OVER (PARTITION BY agent, metric, week
                               ORDER BY COUNT(*) DESC, feedback) AS rn
          FROM base
          WHERE flavor = 'failure' AND feedback IS NOT NULL
          GROUP BY 1, 2, 3, 4
        ),
        top_reasons AS (
          SELECT agent, metric, week,
            string_agg(feedback || ' (' || n || ')', ' | ' ORDER BY n DESC) AS top_rejection_reasons
          FROM reasons WHERE rn <= 3 GROUP BY 1, 2, 3
        ),
        agent_week AS (
          SELECT agent, week,
            SUM(artifacts_accepted) * 1.0 / SUM(artifacts_submitted) AS agent_acceptance_rate
          FROM agg GROUP BY 1, 2
        ),
        agent_delta AS (
          SELECT agent, week, agent_acceptance_rate,
            CASE WHEN week - LAG(week) OVER (PARTITION BY agent ORDER BY week) = 7
                 THEN (agent_acceptance_rate
                       - LAG(agent_acceptance_rate) OVER (PARTITION BY agent ORDER BY week)) * 100
            END AS agent_acceptance_delta_pts
          FROM agent_week
        )
        SELECT a.agent, a.metric, a.week,
          a.artifacts_submitted, a.artifacts_accepted, a.artifacts_rejected,
          a.artifacts_accepted_with_warning,
          a.artifacts_accepted * 1.0 / a.artifacts_submitted AS acceptance_rate,
          COALESCE(r.top_rejection_reasons, '') AS top_rejection_reasons,
          d.agent_acceptance_rate,
          d.agent_acceptance_delta_pts
        FROM agg a
        LEFT JOIN top_reasons r USING (agent, metric, week)
        LEFT JOIN agent_delta d USING (agent, week)
        ORDER BY a.week, a.agent, a.metric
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
  schema_name: AGENTS
  warehouse: COMPUTE_WH
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: checkpoint_weekly_snowflake
  upstream_asset_key: checkpoint_weekly_summary
  resource_key: snowflake_resource
  database: ANALYTICS
  table: CHECKPOINT_WEEKLY
  if_exists: replace
  group_name: checkpoint_reporting
  kinds: [snowflake]
  retry_policy_max_retries: 2
DCC_YAML

mkdir -p "$DEFS/metric_threshold_alert"
cat > "$DEFS/metric_threshold_alert/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.MetricThresholdAlertComponent
attributes:
  check_name: acceptance_rate_drop_alert
  asset_key: checkpoint_weekly_summary
  label: Worst agent acceptance-rate change, week over week (points)
  sql: >-
    SELECT MIN(agent_acceptance_delta_pts) FROM rows
    WHERE week = (SELECT MAX(week) FROM rows)
  condition: below
  threshold: -10
  severity: ERROR
  blocking: false
  notify_on_recovery: true
  description: Fails if any data-answering agent's acceptance rate fell more than 10 points vs the previous week.
  slack:
    webhook_url_env_var: SLACK_DATA_ENG_WEBHOOK_URL
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: checkpoint_weekly_report
  cron_expression: '0 6 * * 1'
  execution_timezone: UTC
  default_status: RUNNING
  asset_keys:
    - checkpoint_ledger_files
    - checkpoint_ledger_entries
    - checkpoint_weekly_summary
    - checkpoint_weekly_snowflake
  description: Monday 06:00 UTC rebuild of the weekly checkpoint report.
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
ask SLACK_DATA_ENG_WEBHOOK_URL 'used by Metric Threshold Alert' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
