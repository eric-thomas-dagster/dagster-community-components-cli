#!/usr/bin/env bash
# Example "dcc_model_swap_rollback" from dagster-community-components-cli/examples/dcc_model_swap_rollback.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# We have a production summarization asset using prompt v3. Add a shadow asset that runs prompt v4
# on the same daily partitions. Score both against our golden eval set
# (s3://evals/summaries/golden.jsonl) with an LLM-as-judge rubric for accuracy and completeness.
# Only promote v4 to the production asset if its score is at least 2 points higher for 7
# consecutive days; otherwise keep v3 and post the comparison to Slack. Promotion requires human
# approval.
#
# The scaffold has a daily v3 production summary with a v4 shadow beside it. Both are scored by an
# Opus judge on your S3 golden set, and the scores land in Snowflake. A 7-day comparison is posted
# to Slack, and a Slack approval gate guards the guarded write of `active_prompt_version` to a
# Snowflake config table. Your Slack channel ID and the Snowflake documents table were left blank,
# so those are placeholders you must replace before running.
#
# Before the first run, check these assumptions:
# - Placeholders to replace: the Slack channel ID (twice), approver Slack user IDs, and the
# documents table and columns in docs_daily (DOCS_DB.PUBLIC.DOCUMENTS, doc_date, doc_text).
# - I dropped Shadow Asset and LLM Judge: Shadow Asset needs Python callables and LLM Judge only
# scores DataFrames. v3 and v4 run as parallel steps in one agentic_pipeline and Opus `extract`
# steps do the judging (accuracy and completeness, 0-10).
# - Prompts are inlined (`<contents of prompts/v3.txt>`) because I found no file-loading field.
# Paste the files' text in, keep them in prompts/ for review, and the `version: v3/v4` tag is
# logged. Each step also records `agentic_prompt_version`, tokens and `agentic_step_cost_usd` as
# metadata.
# - The golden set is read as one text blob. The judge scores all records at once, so it is a
# daily aggregate and not a per-item score.
# - Not verified: agentic_pipeline's source key `asset_key`, the `approve` step fields, and
# whether the scalar judge fields (accuracy, completeness) reach Agent Result to DataFrame's
# one_row mode. Run `dg check defs` and fix any field names it flags.
# - Promotion is manual and safe. The Slack post says when the verdict is ELIGIBLE (the last 7
# scored days, v4 at least 2 points ahead on each). You then materialize `promotion_gate`, a
# reviewer approves in Slack, and `promote_v4` writes to PROMPT_CONFIG only if the verdict still
# holds. A rejection or timeout fails the gate and v3 stays.
# - Production consumption: the pipeline cannot read PROMPT_CONFIG at run time. Switch the
# production summarizer by reading `active_prompt_version` in your own code or by editing the YAML
# to v4.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-model_swap_rollback}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'dagster-slack' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'requests' 'slack_sdk>=3.0' 'snowflake-connector-python>=3.0.0' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: docs_daily
  database_url_env_var: SNOWFLAKE_DATABASE_URL
  query: "SELECT doc_id, doc_text, doc_date FROM DOCS_DB.PUBLIC.DOCUMENTS"  # PLACEHOLDER table/columns
  partition_type: daily
  partition_start: "2026-01-01"
  partition_date_column: doc_date
  group_name: summarization
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
# ---- summaries/defs.yaml : v3 production + v4 shadow on the same daily partition
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: summaries
  group_name: summarization
  partition_type: daily
  partition_start: "2026-01-01"
  source: {kind: upstream_asset, asset_key: docs_daily}
  steps:
    - id: v3
      op: llm_call
      version: v3
      model: anthropic/claude-sonnet-5-5
      max_tokens: 4000
      prompt_template: "<contents of prompts/v3.txt>\n\n{text}"
    - id: v4
      op: llm_call
      version: v4
      model: anthropic/claude-sonnet-5-5
      max_tokens: 4000
      prompt_template: "<contents of prompts/v4.txt>\n\n{text}"
  outputs:
    assets: [v3, v4]
---
# ---- golden_eval/defs.yaml : both prompts on the golden set, judged by Opus
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: golden_eval
  group_name: summarization
  partition_type: daily
  partition_start: "2026-01-01"
  source: {kind: file, path: "s3://evals/summaries/golden.jsonl"}
  steps:
    - id: gen_v3
      op: llm_call
      version: v3
      model: anthropic/claude-sonnet-5-5
      max_tokens: 8000
      prompt_template: "<contents of prompts/v3.txt>\n\nSummarize the document field of every JSONL record below; return one summary per record_id.\n\n{text}"
    - id: gen_v4
      op: llm_call
      version: v4
      model: anthropic/claude-sonnet-5-5
      max_tokens: 8000
      prompt_template: "<contents of prompts/v4.txt>\n\nSummarize the document field of every JSONL record below; return one summary per record_id.\n\n{text}"
    - id: judge_v3
      op: extract
      strict: false
      max_tokens: 4000
      model: anthropic/claude-opus-5-5
      inputs: {candidate: {from: gen_v3}}
      prompt_template: "Rubric: accuracy = facts match the reference summaries; completeness = key points covered. Score each 0-10 averaged over all records.\n\nGolden set:\n{text}\n\nCandidate summaries:\n{candidate}"
      output_schema: {type: object, properties: {accuracy: {type: number}, completeness: {type: number}, rationale: {type: string}}, required: [accuracy, completeness]}
    - id: judge_v4
      op: extract
      strict: false
      max_tokens: 4000
      model: anthropic/claude-opus-5-5
      inputs: {candidate: {from: gen_v4}}
      prompt_template: "Rubric: accuracy = facts match the reference summaries; completeness = key points covered. Score each 0-10 averaged over all records.\n\nGolden set:\n{text}\n\nCandidate summaries:\n{candidate}"
      output_schema: {type: object, properties: {accuracy: {type: number}, completeness: {type: number}, rationale: {type: string}}, required: [accuracy, completeness]}
  outputs:
    assets: [judge_v3, judge_v4]
---
# ---- promotion/defs.yaml : human approval, parked until a Slack reviewer decides
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: promotion
  group_name: summarization
  source: {kind: upstream_asset, asset_key: promotion_candidate}
  steps:
    - id: gate
      op: approve
      mode: park
      approval_dir: s3://evals/summaries/approvals
      checkpoint_dir: s3://evals/summaries/checkpoints
      key: promote-summarizer-v4
      summary: "Promote summarization prompt v4 to production? 7-day comparison:\n{text}"
  outputs:
    assets: [gate]
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: eval_scores_v3_df
  upstream_asset_key: golden_eval_judge_v3
  mode: one_row
  include_columns: [accuracy, completeness]
  extra_columns: {prompt_version: v3}
  partition_type: daily
  partition_start: "2026-01-01"
---
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: eval_scores_v4_df
  upstream_asset_key: golden_eval_judge_v4
  mode: one_row
  include_columns: [accuracy, completeness]
  extra_columns: {prompt_version: v4}
  partition_type: daily
  partition_start: "2026-01-01"
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: eval_scores_v3
  upstream_asset_key: eval_scores_v3_df
  table: SUMMARY_EVAL_SCORES
  if_exists: append
  merge_schema: true
  partition_type: daily
  partition_start: "2026-01-01"
---
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: eval_scores_v4
  upstream_asset_key: eval_scores_v4_df
  table: SUMMARY_EVAL_SCORES
  if_exists: append
  merge_schema: true
  partition_type: daily
  partition_start: "2026-01-01"
DCC_YAML

mkdir -p "$DEFS/database_query_2"
cat > "$DEFS/database_query_2/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: promotion_candidate
  database_url_env_var: SNOWFLAKE_DATABASE_URL
  deps: [eval_scores_v3, eval_scores_v4]
  group_name: summarization
  query: |
    WITH d AS (
      SELECT TO_DATE(partition_key) AS run_date, prompt_version,
             AVG((accuracy + completeness) / 2) AS score
      FROM SUMMARY_EVAL_SCORES
      WHERE TO_DATE(partition_key) >= DATEADD(day, -6, CURRENT_DATE)
      GROUP BY 1, 2),
    p AS (
      SELECT run_date,
             MAX(IFF(prompt_version = 'v3', score, NULL)) AS v3,
             MAX(IFF(prompt_version = 'v4', score, NULL)) AS v4
      FROM d GROUP BY 1)
    SELECT COUNT(*) AS days_scored,
           COUNT_IF(v4 - v3 >= 2) AS days_v4_2pts_ahead,
           ROUND(AVG(v3), 2) AS avg_v3, ROUND(AVG(v4), 2) AS avg_v4,
           IFF(COUNT(*) = 7 AND COUNT_IF(v4 - v3 >= 2) = 7, 'ELIGIBLE', 'NOT_ELIGIBLE') AS verdict
    FROM p
DCC_YAML

mkdir -p "$DEFS/slack_message_send"
cat > "$DEFS/slack_message_send/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: slack_comparison
  upstream_asset_key: promotion_candidate
  token_env_var: SLACK_BOT_TOKEN
  mode: summary
  channel_template: C0000000000  # PLACEHOLDER channel ID
  summary_template: "*Summarizer prompt v4 vs v3 (last 7 days)*\n{table_md}\nIf verdict is ELIGIBLE, materialize `promotion_gate` to request approval; otherwise v3 stays in production."
  group_name: summarization
DCC_YAML

mkdir -p "$DEFS/slack_approval_gate"
cat > "$DEFS/slack_approval_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: promotion_slack_gate
  target: agentic_pipeline
  approval_dir: s3://evals/summaries/approvals
  slack_channel: C0000000000  # PLACEHOLDER channel ID
  approver_allowlist: [U0000000000]  # PLACEHOLDER Slack user IDs
  required_approvers: 1
  timeout_hours: 72
  on_timeout: reject
DCC_YAML

mkdir -p "$DEFS/snowflake_sql_asset"
cat > "$DEFS/snowflake_sql_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SnowflakeSqlAssetComponent
attributes:
  asset_key: promote_v4
  deps: [promotion_gate]
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse_env_var: SNOWFLAKE_WAREHOUSE
  role_env_var: SNOWFLAKE_ROLE
  group_name: summarization
  sql_statements:
    - "CREATE TABLE IF NOT EXISTS PROMPT_CONFIG (name STRING, active_prompt_version STRING, promoted_at TIMESTAMP_NTZ)"
    - |
      MERGE INTO PROMPT_CONFIG t
      USING (
        SELECT 'summarization' AS name, 'v4' AS active_prompt_version, CURRENT_TIMESTAMP() AS promoted_at
        FROM (
          WITH d AS (SELECT TO_DATE(partition_key) AS run_date, prompt_version, AVG((accuracy + completeness) / 2) AS score
                     FROM SUMMARY_EVAL_SCORES WHERE TO_DATE(partition_key) >= DATEADD(day, -6, CURRENT_DATE) GROUP BY 1, 2),
               p AS (SELECT run_date, MAX(IFF(prompt_version='v3', score, NULL)) AS v3, MAX(IFF(prompt_version='v4', score, NULL)) AS v4 FROM d GROUP BY 1)
          SELECT IFF(COUNT(*) = 7 AND COUNT_IF(v4 - v3 >= 2) = 7, 'ELIGIBLE', 'NOT_ELIGIBLE') AS verdict FROM p
        ) WHERE verdict = 'ELIGIBLE'
      ) s ON t.name = s.name
      WHEN MATCHED THEN UPDATE SET active_prompt_version = s.active_prompt_version, promoted_at = s.promoted_at
      WHEN NOT MATCHED THEN INSERT (name, active_prompt_version, promoted_at) VALUES (s.name, s.active_prompt_version, s.promoted_at)
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: summarization_daily
  partition_type: daily
  partition_start: "2026-01-01"
  cron_expression: "0 6 * * *"
  default_status: RUNNING
  asset_keys: [docs_daily, summaries_v3, summaries_v4, golden_eval_judge_v3, golden_eval_judge_v4, eval_scores_v3_df, eval_scores_v4_df, eval_scores_v3, eval_scores_v4]
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: summarization_comparison_daily
  cron_expression: "0 7 * * *"
  default_status: RUNNING
  asset_keys: [promotion_candidate, slack_comparison]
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
ask SNOWFLAKE_DATABASE_URL 'used by Database Query' 1
ask SLACK_BOT_TOKEN 'used by Slack Message Send' 1
ask SNOWFLAKE_ACCOUNT 'used by Snowflake SQL Asset' 0
ask SNOWFLAKE_USER 'used by Snowflake SQL Asset' 0
ask SNOWFLAKE_PASSWORD 'used by Snowflake SQL Asset' 1
ask SNOWFLAKE_WAREHOUSE 'used by Snowflake SQL Asset' 0
ask SNOWFLAKE_ROLE 'used by Snowflake SQL Asset' 0

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
