#!/usr/bin/env bash
# Example "dcc_verified_metric_answer" from dagster-community-components-cli/examples/dcc_verified_metric_answer.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build a data-answering agent that takes questions from Snowflake table analytics.questions, such
# as "What was net revenue retention for Q3 2026?". The agent must compute numbers from the
# canonical metric definitions in our dbt semantic layer, not write its own SQL for defined
# metrics. Wire in the checkpoint component so every answer is submitted as an artifact through
# submit_artifact, and the agent's answer asset is only marked accepted when the artifact passes.
# Store accepted answers in analytics.answers_accepted and rejected ones with the failing check in
# analytics.answers_rejected.
#
# The full scaffold is below. Snowflake questions feed an Anthropic tool-use agent that can only
# call dbt Semantic Layer metric tools and `submit_artifact`. The checkpoint re-verifies every
# artifact and blocks the answer asset unless one passes. The verdict then splits into
# `analytics.answers_accepted` and `analytics.answers_rejected` (with the failing checks), and a
# Slack alert fires when the gate fails.
#
# Before the first run, check these assumptions:
# - Placeholders to replace: the S3 ledger URL (`s3://REPLACE-ME-bucket/checkpoints`), the Slack
# channel ID (`C0123ABCDEF`) and the analytics.questions columns (I assumed `question_id`,
# `question_text`). You left all three blank. The S3 ledger needs the usual AWS credential env
# vars.
# - Env vars: SNOWFLAKE_URL (a SQLAlchemy `snowflake://` URL), SNOWFLAKE_ACCOUNT/USER/PASSWORD
# (for the sinks), ANTHROPIC_API_KEY, SLACK_BOT_TOKEN. dbt-mcp reads its own DBT_HOST, DBT_TOKEN
# and DBT_PROD_ENV_ID from the process environment (dbt Cloud Semantic Layer). Check that the
# stdio child inherits them. The `env:` block holds only non-secret flags, and SQL and CLI tools
# are disabled so the agent can't write its own metric SQL.
# - numbers_reproduce re-queries analytics.metric_values by metric_name and period. The agent is
# told to put `period` in `group_by_filters`. `context_sha_source` and `metric_definitions` are
# left unset (those checks pass trivially). Add them if you want definition and context-commit
# pinning.
# - I assumed the `source: {kind: upstream_asset, asset_key: ...}` fields and the
# `tool_use_loop`/`extract` step fields. Run `dg check defs`, or use
# agentic_pipeline_authoring_tools `validate_pipeline`, before the first run. The checkpoint's
# run_id has to reach submit_artifact through MCP request meta, so confirm in a test run that the
# gate check sees the artifact.
# - Authoritative accept/reject is the Checkpoint gate and the `answer_accepted` asset. The
# accepted/rejected tables use the verdict the agent extracts from submit_artifact's returned
# JSON. LLM metadata is automatic: agentic_pipeline step assets record model, tokens, cost and
# latency, and the asset code_version stands in for the prompt version. No human approval step is
# added, since nothing needs manual sign-off. If you want one for rejected answers, add
# human_approval_gate.
# - One question is processed per run (LIMIT 1), and no schedule is included. Add a cron_schedule
# or run it on demand. The checkpoint's own sensor materializes artifacts. Table names are written
# as `analytics.answers_*`. Make sure the connection's default schema or role can write them. dbt
# model and freshness checks belong to your dbt project (dagster-dbt), not this scaffold.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-verified_metric_answer}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'fsspec' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'requests' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: analytics_questions
  database_url_env_var: SNOWFLAKE_URL
  query: |
    SELECT question_id, question_text
    FROM analytics.questions
    WHERE question_id NOT IN (SELECT question_id FROM analytics.answers_accepted)
      AND question_id NOT IN (SELECT question_id FROM analytics.answers_rejected)
    ORDER BY question_id
    LIMIT 1
  group_name: data_answering_agent
DCC_YAML

mkdir -p "$DEFS/mcp_server_resource"
cat > "$DEFS/mcp_server_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.MCPServerResourceComponent
attributes:
  resource_key: dbt_semantic_layer
  name: dbt
  type: stdio
  command: [uvx, dbt-mcp]
  env:
    DISABLE_SQL: "true"
    DISABLE_DBT_CLI: "true"
  instructions: Use only the semantic layer tools (list_metrics, get_dimensions, query_metrics). Never write SQL for a metric that is defined here.
DCC_YAML

mkdir -p "$DEFS/checkpoint"
cat > "$DEFS/checkpoint/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: answer
  upstream_asset_key: analytics_questions
  gated_asset_keys: [qa_answer]
  gate_mode_overrides:
    qa_answer: always_require_artifact
  ledger: s3://REPLACE-ME-bucket/checkpoints
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_URL
    sql: "SELECT value FROM analytics.metric_values WHERE metric_name = '{metric}' AND period = '{period}'"
  judge_verifiers:
    - name: answer_grounded_in_question
      criterion: The answer directly addresses the question asked and states only numbers returned by the dbt Semantic Layer.
      minimum_score: 0.7
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      severity: warning
  mcp_server_resource_key: checkpoint_tools
  group_name: data_answering_agent
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: qa
  group_name: data_answering_agent
  source:
    kind: upstream_asset
    asset_key: analytics_questions
  steps:
    - id: answer
      op: tool_use_loop
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_tokens: 4000
      mcp_servers:
        - server_resource_key: dbt_semantic_layer
        - server_resource_key: checkpoint_tools
      system_prompt: |
        You answer one business question. Rules:
        - Compute every number with the dbt Semantic Layer metric tools. Never write SQL for a defined metric.
        - If no metric defines it, say so and set no_definition_reason; state no numbers.
        - Finish by calling submit_artifact with question, answer, metric, definition_from, numbers_cited, context_commit, and group_by_filters containing period (e.g. 2026-Q3).
        - If submit_artifact rejects, read the feedback, fix and resubmit at most twice.
        - Report the final submit_artifact result verbatim: accepted, artifact_id, failing checks.
      prompt_template: "Question {question_id}: {text}"
    - id: result
      op: extract
      source: answer
      strict: false
      max_tokens: 4000
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      output_schema:
        type: object
        properties:
          question_id: {type: string}
          question_text: {type: string}
          answer: {type: string}
          artifact_id: {type: string}
          verdict: {type: string, enum: [accepted, rejected]}
          failing_checks: {type: string}
  outputs:
    assets: [answer, result]
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: answer_verdicts
  upstream_asset_key: qa_result
  mode: extract
  on_parse_error: keep_raw
  group_name: data_answering_agent
DCC_YAML

mkdir -p "$DEFS/filter"
cat > "$DEFS/filter/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FilterComponent
attributes:
  asset_name: answers_accepted_rows
  upstream_asset_key: answer_verdicts
  condition: 'verdict == "accepted"'
  strict: true
  group_name: data_answering_agent
DCC_YAML

mkdir -p "$DEFS/filter_2"
cat > "$DEFS/filter_2/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FilterComponent
attributes:
  asset_name: answers_rejected_rows
  upstream_asset_key: answer_verdicts
  condition: 'verdict != "accepted"'
  strict: true
  group_name: data_answering_agent
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: write_answers_accepted
  upstream_asset_key: answers_accepted_rows
  table: analytics.answers_accepted
  if_exists: append
  merge_schema: true
  group_name: data_answering_agent
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake_2"
cat > "$DEFS/dataframe_to_snowflake_2/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: write_answers_rejected
  upstream_asset_key: answers_rejected_rows
  table: analytics.answers_rejected
  if_exists: append
  merge_schema: true
  group_name: data_answering_agent
DCC_YAML

mkdir -p "$DEFS/failure_alert_sensor"
cat > "$DEFS/failure_alert_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: notify_answer_agent_failures
  assets: [qa_answer, qa_result]
  checks: ["qa_answer:answer_checkpoint_gate"]
  label: Data-answering agent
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
ask SNOWFLAKE_URL 'used by Database Query' 1
ask ANTHROPIC_API_KEY 'used by Checkpoint' 1
ask SLACK_BOT_TOKEN 'used by Failure Alert Sensor' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
