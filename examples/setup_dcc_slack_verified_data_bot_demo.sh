#!/usr/bin/env bash
# Example "dcc_slack_verified_data_bot" from dagster-community-components-cli/examples/dcc_slack_verified_data_bot.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build a Slack bot flow: questions posted in #ask-data are written to analytics.questions, the
# agent answers with the checkpoint gate, and only accepted answers are posted back in the thread
# with the metric definition and numbers cited. If an answer is rejected, reply that it couldn't
# be verified yet and route the question to the analyst review queue for human approval. When an
# analyst approves a corrected artifact, post it to the original thread.
#
# This scaffold gives you a Slack Q&A bot for #ask-data. Questions land in Snowflake, and an agent
# answers using governed metrics. A blocking Checkpoint gate stops any answer that fails
# verification from being posted. A rejected answer gets a "couldn't verify yet" reply in the
# thread. A drafted correction then goes to analysts for approval, and an approved one is posted
# to the original thread. You didn't give the #ask-data channel ID, the context repo name or the
# analyst user IDs, so the YAML uses placeholders for them (listed in the assumptions).
#
# Before the first run, check these assumptions:
# - Placeholders to replace: channel ID C0123ABCDEF (used for #ask-data and for analyst approvals,
# as you chose), context repo your-org/analytics-context with path context, analyst Slack user ID
# U0123ANALYST, and the CHECKPOINT_LEDGER_URI env var.
# - Rejection flow: the blocking Checkpoint gate fails the run, so slack_reply is skipped and its
# failure watcher posts the 'couldn't verify yet' reply (it fires for any failed run that carries
# Slack tags). A failed-run sensor then launches review_draft and the Slack approval post. The
# Slack approval thread acts as the analyst queue. agent_review_queue is not included: it only
# reads agentic_pipeline `approve` records. Approval is by reaction, so analysts can't edit the
# text; use hitl_site_gate if they need to.
# - analytics.questions: slack_ingestion reads messages from every channel the bot is in, so
# invite it only to #ask-data. dataframe_to_snowflake has no schema field. The table is replaced
# hourly in the user's default schema, so set that to `analytics`. The unfiltered Slack message
# columns also include replies.
# - Checkpoint gaps: numbers_reproduce and context_is_current are skipped. Reproduction via
# context_sql_tool_server only works on DuckDB, and no live context SHA source is configured.
# Verification today is metric-definition match (read from the context repo), numbers stated in
# the answer, and a blocking LLM judge. Add `reproduction_source: {kind: sql, ...}` against your
# metric store to enforce reproduction.
# - LLM logging: each agent carries prompt_version tags and reports model and iterations in its
# output. I couldn't confirm that anthropic_agent emits token and cost metadata, and no model is
# pinned (set one if your version exposes the field). If token and cost metadata are missing, move
# the steps to agentic_pipeline, which records tokens_total and cost_usd per step. The Checkpoint
# judge is a separate LLM step and its usage is not logged either.
# - Context SQL access assumes the component's `warehouse: snowflake` mode, which the README
# documents but the fetched schema doesn't list; remove or adjust the field if `dg check defs`
# rejects it. The approved reply reads review_draft's latest value (unpartitioned), so keep
# concurrent rejections low. The cooldown is 0 so distinct rejections each get routed, capped at
# 20 per hour.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-slack_verified_data}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anthropic>=0.40.0' 'anyio>=4.9,<4.15' 'dlt[duckdb]>=0.4.0' 'duckdb' 'fsspec' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pydantic' 'pyyaml' 'requests' 'slack_sdk>=3.0' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlglot>=28.0.0,<31'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/slack_ingestion"
cat > "$DEFS/slack_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackIngestionComponent
attributes:
  asset_name: slack_questions_raw
  api_token_env_var: SLACK_BOT_TOKEN
  resources: [messages]
  group_name: ask_data_capture
  description: Questions posted in #ask-data (the bot is only invited to that channel).
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: analytics_questions
  upstream_asset_key: slack_questions_raw
  table: questions
  database: ANALYTICS_DB
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  if_exists: replace
  group_name: ask_data_capture
  kinds: [snowflake]
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: capture_questions_hourly
  cron_expression: '0 * * * *'
  asset_keys: [slack_questions_raw, analytics_questions]
  default_status: RUNNING
DCC_YAML

mkdir -p "$DEFS/slack_agent_request_sensor"
cat > "$DEFS/slack_agent_request_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackAgentRequestSensorComponent
attributes:
  sensor_name: ask_data_sensor
  slack_channel_ids: ['C0123ABCDEF']
  asset_selection: 'ask_data_agent,ask_data_reply'
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  trigger_mode: all
  follow_up_threads: true
  post_acknowledgement: true
  acknowledgement_reaction: eyes
  placeholder_text: 'Looking into it and verifying the numbers…'
  default_status: RUNNING
DCC_YAML

mkdir -p "$DEFS/slack_chat_tools"
cat > "$DEFS/slack_chat_tools/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackChatToolsComponent
attributes:
  resource_key: slack_chat_tools
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  channel_template: '{tag.slack/channel}'
  thread_ts_template: '{tag.slack/thread_ts}'
  mcp_server_resource_key: slack_chat_mcp
DCC_YAML

mkdir -p "$DEFS/context_sql_tool_server"
cat > "$DEFS/context_sql_tool_server/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextSqlToolServerComponent
attributes:
  resource_key: context_sql_tool_server
  context_repo: your-org/analytics-context
  context_ref: main
  context_path: context
  context_github_token_env_var: GITHUB_TOKEN
  warehouse: snowflake
  snowflake_account_env_var: SNOWFLAKE_ACCOUNT
  snowflake_user_env_var: SNOWFLAKE_USER
  snowflake_password_env_var: SNOWFLAKE_PASSWORD
  snowflake_database: ANALYTICS_DB
  snowflake_schema: analytics
  allow: [context_status, list_metrics, list_tables, describe_table, run_metric, run_query]
  mcp_server_resource_key: context_sql_mcp
DCC_YAML

mkdir -p "$DEFS/checkpoint"
cat > "$DEFS/checkpoint/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: ask_data_answer
  upstream_asset_key: analytics_questions
  gated_asset_keys: [ask_data_agent]
  gate_mode_overrides:
    ask_data_agent: always_require_artifact
  ledger: '{{ env.CHECKPOINT_LEDGER_URI }}'
  metric_definitions_source:
    context_repo: your-org/analytics-context
    context_ref: main
    context_path: context
    context_github_token_env_var: GITHUB_TOKEN
  judge_verifiers:
    - name: answer_supported_by_definition
      criterion: 'Every claim in the answer is supported by the cited metric definition and numbers; the answer states the definition and the numbers cited, and draws no unsupported conclusions.'
      minimum_score: 0.8
      model: anthropic/claude-haiku-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      severity: blocking
  mcp_server_resource_key: checkpoint_mcp
  group_name: ask_data_gate
DCC_YAML

mkdir -p "$DEFS/anthropic_agent"
cat > "$DEFS/anthropic_agent/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AnthropicAgentComponent
attributes:
  asset_name: ask_data_agent
  group_name: ask_data_answering
  description: 'Answers #ask-data questions from governed metrics. prompt_version=v1'
  asset_tags:
    prompt_version: v1
    llm_step: answer
  prompt: 'Answer the question in Slack thread {tag.slack/thread_ts} of channel {tag.slack/channel} (triggering message {tag.slack/message_ts}). Start with get_thread.'
  system_prompt: |
    You are the #ask-data analyst bot (prompt_version v1). Answer only from governed metrics.
    1. Read the thread (get_thread). Use list_metrics/describe_table/run_metric; run_query only if no metric fits.
    2. Before answering, call submit_artifact with question, answer, metric, definition_from (from run_metric), numbers_cited, context_commit (context_sha) and group_by_filters. With no metric, set no_definition_reason and cite no numbers.
    3. If not accepted, fix it per the feedback and resubmit at most twice. Never state numbers from a rejected artifact.
    4. Final answer in Slack mrkdwn: the answer, the metric name, its definition and source file, every number cited, and the context commit.
    5. If you cannot verify, say so plainly; do not guess.
  max_iterations: 14
  max_tokens: 4000
  mcp_servers:
    - server_resource_key: slack_chat_mcp
    - server_resource_key: context_sql_mcp
    - server_resource_key: checkpoint_mcp
---
type: dagster_community_components.AnthropicAgentComponent
attributes:
  asset_name: review_draft
  group_name: ask_data_review
  description: 'Drafts a corrected answer for analyst review after a failed verification. prompt_version=v1'
  asset_tags:
    prompt_version: v1
    llm_step: review_draft
  prompt: 'The first attempt to answer the question in Slack thread {tag.slack/thread_ts} of channel {tag.slack/channel} failed verification (failed run {tag.eng/failed_run_id}, signature {tag.eng/error_signature}). Re-investigate and propose a corrected answer for analyst review.'
  system_prompt: |
    You draft corrected answers for the analyst team (prompt_version v1). You never post to the thread yourself.
    1. Read the thread (get_thread), re-derive the answer from governed metrics (run_metric), then call submit_artifact.
    2. Your final answer is the user-facing corrected answer in Slack mrkdwn: the answer, metric name, definition and source file, every number cited, the context commit.
    3. If an artifact is still rejected, say exactly what could not be verified so the analyst can decide.
  max_iterations: 14
  max_tokens: 4000
  mcp_servers:
    - server_resource_key: slack_chat_mcp
    - server_resource_key: context_sql_mcp
    - server_resource_key: checkpoint_mcp
DCC_YAML

mkdir -p "$DEFS/slack_reply"
cat > "$DEFS/slack_reply/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackReplyComponent
attributes:
  asset_name: ask_data_reply
  upstream_asset_key: ask_data_agent
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  group_name: ask_data_answering
  convert_markdown: true
  monitor_failures: true
  error_message_template: ':warning: I couldn''t verify an answer to this yet, so I haven''t posted any numbers. I''ve sent it to the analyst review queue; once an analyst approves a corrected answer it will be posted here.'
  update_reaction_on_completion: true
  ack_reaction: eyes
  done_reaction: white_check_mark
  error_reaction: warning
---
type: dagster_community_components.SlackReplyComponent
attributes:
  asset_name: analyst_approved_reply
  upstream_asset_key: review_draft
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  group_name: ask_data_review
  convert_markdown: true
  monitor_failures: false
DCC_YAML

mkdir -p "$DEFS/failed_run_agent_sensor"
cat > "$DEFS/failed_run_agent_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FailedRunAgentSensorComponent
attributes:
  sensor_name: ask_data_rejection_router
  asset_keys: [review_draft, analyst_review_posted]
  required_tags:
    slack/channel: 'C0123ABCDEF'
  slack_channel: 'C0123ABCDEF'
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  message_template: ':mag: Question run <{url}|{run_id}> failed verification. Drafting a corrected answer for analyst review.'
  evidence_dir: /tmp/ask_data_triage
  cooldown_minutes: 0
  max_triage_per_hour: 20
  default_status: RUNNING
DCC_YAML

mkdir -p "$DEFS/slack_approval_gate"
cat > "$DEFS/slack_approval_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: analyst_review
  upstream_asset_key: review_draft
  slack_channel: 'C0123ABCDEF'
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  target: run_request
  run_request_mode: asset_selection
  run_request_asset_selection: [analyst_approved_reply]
  run_request_on_reject: false
  run_request_forward_tags: [slack/channel, slack/thread_ts, eng/failed_run_id]
  approval_key_tag: eng/failed_run_id
  approver_allowlist: ['U0123ANALYST']
  required_approvers: 1
  ping_users_on_post: ['U0123ANALYST']
  timeout_hours: 72
  on_timeout: reject
  history_lookback_hours: 96
  message_template: ':mag: Corrected answer awaiting analyst approval (failed run {partition_key}):\n\n{upstream_text}\n\nReact :{approve_emoji}: to post it to the original thread, :{reject_emoji}: to discard.'
  group_name: ask_data_review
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
ask SLACK_BOT_TOKEN 'used by Slack Ingestion' 1
ask SNOWFLAKE_ACCOUNT 'used by DataFrame to Snowflake' 0
ask SNOWFLAKE_USER 'used by DataFrame to Snowflake' 0
ask SNOWFLAKE_PASSWORD 'used by DataFrame to Snowflake' 1
ask GITHUB_TOKEN 'used by Context SQL Tool Server' 1
ask ANTHROPIC_API_KEY 'used by Checkpoint' 1
ask CHECKPOINT_LEDGER_URI 'used by Checkpoint' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
