#!/usr/bin/env bash
# Example "dcc_evals_as_data_products" from dagster-community-components-cli/examples/dcc_evals_as_data_products.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Create a weekly eval pipeline: an asset that samples 200 production LLM outputs from the past
# week across our three LLM assets, an asset that scores each with an LLM-as-judge rubric and with
# exact-match checks where a label exists, and an asset that aggregates scores by model, prompt
# version and week. Add asset checks that fail if any LLM asset's score drops more than 5 points
# week over week. Make the history queryable in Snowflake.
#
# Here's a weekly Snowflake eval chain: a stratified 67-per-asset sample, an LLM-judge score
# (rescaled to 0-100) plus an exact-match score, a rollup by asset, model, prompt version and
# week, and history tables in ANALYTICS.LLM_EVALS. A SQL asset check fails the run if any asset's
# judge or exact-match score drops more than 5 points week over week. The `shell_script` scaffolds
# the whole project (untested).
#
# Before the first run, check these assumptions:
# - Placeholders to replace: the `SNOWFLAKE_SQLALCHEMY_URL` format (account, warehouse, role), the
# grants in setup_snowflake.sql, and the Monday 06:00 UTC schedule.
# - The Snowflake sink has no schema field, so it relies on the Snowflake user's DEFAULT_NAMESPACE
# (ANALYTICS.LLM_EVALS) and default warehouse. Set them with the ALTER USER lines in
# setup_snowflake.sql. The tables are auto-created on first write. The SQL check reads them by
# full name.
# - The sample has no asset-name filter: it takes 67 rows per distinct `asset_name` in LLM_OUTPUTS
# (about 200 for three assets). Add a `WHERE asset_name IN (...)` if the table holds more than
# your three LLM assets.
# - The judge returns a 0-10 average of the three criteria, which Formula multiplies by 10.
# Exact-match is a case-insensitive, trimmed equality on `output` vs `label`. Rows with no label
# are NULL and excluded from the exact-match average.
# - The week-over-week check compares each asset's sample-weighted score against the previous week
# in LLM_EVAL_WEEKLY. It passes on the first run, when there is no prior week. It reports one
# pass/fail with two columns (judge and exact-match), not one result per asset.
# - Metadata: I couldn't confirm that LLM Judge writes tokens and cost as asset metadata. I set
# `judge_model` and `rubric_version` as asset tags. If tokens and cost don't appear in the run,
# add them in a small custom asset. The sample rows carry `model` and `prompt_version` through to
# every table.
# - Slack was skipped because you chose UI-only alerts: failed checks show in Dagster. Add Failure
# Alert Sensor later with a channel ID (it needs `SLACK_BOT_TOKEN`). The per-sample table is
# append-only, so re-running the same week duplicates detail rows. The weekly table upserts, so it
# stays clean.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-evals_as_data}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'litellm>=1.0.0' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: llm_output_sample
  group_name: llm_evals
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  description: 67 random production outputs per LLM asset from the last 7 days, with exact-match score where a label exists.
  query: |
    SELECT asset_name, model, prompt_version, input, output, label, created_at,
           DATE_TRUNC('week', CURRENT_DATE()) AS eval_week,
           'QUESTION:' || CHR(10) || input || CHR(10) || CHR(10) || 'RESPONSE:' || CHR(10) || output AS judged_text,
           IFF(label IS NULL, NULL, IFF(TRIM(LOWER(output)) = TRIM(LOWER(label)), 100, 0)) AS exact_match_score
    FROM ANALYTICS.LLM.LLM_OUTPUTS
    WHERE created_at >= DATEADD(day, -7, CURRENT_TIMESTAMP())
    QUALIFY ROW_NUMBER() OVER (PARTITION BY asset_name ORDER BY RANDOM()) <= 67
DCC_YAML

mkdir -p "$DEFS/llm_judge"
cat > "$DEFS/llm_judge/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.LlmJudgeComponent
attributes:
  asset_name: llm_judged_outputs
  group_name: llm_evals
  upstream_asset_key: llm_output_sample
  response_column: judged_text
  reference_column: label
  criteria: [correctness, helpfulness, format]
  rubric: |
    Score each criterion on a 1-10 scale (1 = unusable, 10 = excellent).
    correctness: factually right and, if a reference answer is given, consistent with it.
    helpfulness: fully addresses the QUESTION.
    format: follows the requested structure and style.
  model: anthropic/claude-sonnet-5-5
  api_key_env_var: ANTHROPIC_API_KEY
  retry_policy_max_retries: 3
  asset_tags:
    judge_model: claude-sonnet-5-5
    rubric_version: v1
DCC_YAML

mkdir -p "$DEFS/formula"
cat > "$DEFS/formula/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FormulaComponent
attributes:
  asset_name: llm_eval_scores
  group_name: llm_evals
  upstream_asset_key: llm_judged_outputs
  expressions:
    judge_score_100: judge_score * 10
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
# defs/llm_eval_scores_sink/defs.yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: llm_eval_scores_history
  group_name: llm_evals
  upstream_asset_key: llm_eval_scores
  table: LLM_EVAL_SCORES
  if_exists: append
---
# defs/llm_eval_weekly_sink/defs.yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: llm_eval_weekly_history
  group_name: llm_evals
  upstream_asset_key: llm_eval_weekly
  table: LLM_EVAL_WEEKLY
  if_exists: upsert
  upsert_key_columns: [asset_name, model, prompt_version, eval_week]
DCC_YAML

mkdir -p "$DEFS/summarize"
cat > "$DEFS/summarize/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SummarizeComponent
attributes:
  asset_name: llm_eval_weekly
  group_name: llm_evals
  upstream_asset_key: llm_eval_scores
  group_by: [asset_name, model, prompt_version, eval_week]
  aggregations:
    avg_judge_score: {col: judge_score_100, agg: mean}
    avg_exact_match: {col: exact_match_score, agg: mean}
    n_samples: {col: judge_score_100, agg: count}
    n_labeled: {col: exact_match_score, agg: count}
DCC_YAML

mkdir -p "$DEFS/sql_check"
cat > "$DEFS/sql_check/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SqlCheckComponent
attributes:
  asset_key: llm_eval_weekly_history
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
  sql: |
    WITH w AS (
      SELECT asset_name, eval_week,
             SUM(avg_judge_score * n_samples) / NULLIF(SUM(n_samples), 0) AS judge,
             SUM(avg_exact_match * n_labeled) / NULLIF(SUM(n_labeled), 0) AS exact
      FROM ANALYTICS.LLM_EVALS.LLM_EVAL_WEEKLY
      GROUP BY asset_name, eval_week
    ),
    cur AS (SELECT * FROM w WHERE eval_week = (SELECT MAX(eval_week) FROM w)),
    prev AS (SELECT * FROM w WHERE eval_week = (SELECT MAX(eval_week) FROM w WHERE eval_week < (SELECT MAX(eval_week) FROM w)))
    SELECT
      COUNT_IF(prev.judge - cur.judge > 5) = 0 AS judge_drop_within_5,
      COUNT_IF(prev.exact - cur.exact > 5) = 0 AS exact_drop_within_5
    FROM cur JOIN prev ON cur.asset_name = prev.asset_name
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: weekly_llm_eval
  cron_expression: '0 6 * * 1'
  execution_timezone: UTC
  default_status: RUNNING
  asset_keys:
    - llm_output_sample
    - llm_judged_outputs
    - llm_eval_scores
    - llm_eval_scores_history
    - llm_eval_weekly
    - llm_eval_weekly_history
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
ask SNOWFLAKE_SQLALCHEMY_URL 'used by Database Query' 1
ask ANTHROPIC_API_KEY 'used by LLM Judge' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
