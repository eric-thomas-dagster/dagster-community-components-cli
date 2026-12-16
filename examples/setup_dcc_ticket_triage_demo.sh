#!/usr/bin/env bash
# Example "dcc_ticket_triage" from dagster-community-components-cli/examples/dcc_ticket_triage.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build a Dagster pipeline that pulls new Zendesk tickets every 10 minutes. For each ticket, use
# an LLM to classify it into one of: billing, bug, how-to, account, other, with a confidence score
# from 0 to 1. Draft a reply for each ticket. If confidence is below 0.7 or the category is
# billing, pause for human approval before the reply is posted back to Zendesk. Store every
# ticket, its category, confidence, draft and final reply in Snowflake table
# support.ticket_triage. Add an asset check that fails if more than 20% of tickets in a run fall
# below 0.7 confidence.
#
# Every 10 minutes the pipeline pulls Zendesk tickets, then one LLM step classifies each ticket,
# scores confidence and drafts a reply. Low-confidence and billing drafts pause at a Slack
# approval gate. Replies post back to Zendesk, everything lands in `support.ticket_triage`
# (Snowflake), and a SQL check fails any run where more than 20% of tickets are under 0.7
# confidence. I haven't validated the `agentic_pipeline` step fields or the shaping of the Zendesk
# reply body. Check the pipeline with `agentic_pipeline_authoring_tools` `validate_pipeline`, and
# treat the shell script as untested.
#
# Before the first run, check these assumptions:
# - Placeholders to replace: Slack channel ID `C0123ABCDEF`, approver/escalation user IDs, S3
# `approval_dir` (a shared path, so it works on Serverless), Snowflake database `ANALYTICS`,
# warehouse and role.
# - Unverified: the `agentic_pipeline` step fields (the `upstream_asset` source key names,
# `extract`/`approve` options). Run `validate_pipeline` from `agentic_pipeline_authoring_tools`
# before the first run.
# - Approval is one gate per run. The run parks if any ticket has needs_review=yes; the Slack
# message lists those tickets, and approving or rejecting applies to the batch. A per-ticket gate
# would need dynamic partitions keyed by ticket id.
# - Zendesk comment bodies need `{"ticket":{"comment":{...}}}`. The `zendesk_reply_post` snippet
# doesn't shape that yet, so add a `formula`/transform step first and only pass approved or
# confident rows.
# - Dedup uses the Snowflake upsert on ticket_id and a 200-ticket cap per run. Persist a cursor or
# filter out ticket_ids already in `support.ticket_triage`, or tickets are re-drafted every 10
# minutes.
# - Prompt version, model, tokens and cost are emitted by `agentic_pipeline` as step metadata
# (`agentic_prompt_version`, `agentic_step_cost_usd`, `agentic_step_tokens`). The model is
# `anthropic/claude-sonnet-5-5`.
# - Slack alerts and the check use env-var credentials only. The bot polls the channel, so no
# public URL is needed and it must be invited to the channel.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-ticket_triage}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'dlt[duckdb]>=0.4.0' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'requests' 'slack_sdk>=3.0' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy' 'sqlalchemy>=1.4'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/zendesk_ingestion"
cat > "$DEFS/zendesk_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ZendeskIngestionComponent
attributes:
  asset_name: zendesk_tickets
  subdomain: '{{ env.ZENDESK_SUBDOMAIN }}'
  email: '{{ env.ZENDESK_EMAIL }}'
  api_token_env_var: ZENDESK_API_TOKEN
  resources: [tickets]
  max_rows_per_resource: 200
  group_name: support_triage
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: support
  group_name: support_triage
  source: {kind: upstream_asset, asset_key: zendesk_tickets}
  steps:
    - id: triage
      op: extract
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      version: triage-v1
      strict: false
      max_tokens: 16000
      prompt_template: |
        For each Zendesk ticket below return category (billing|bug|how-to|account|other),
        confidence (0-1), draft_reply, needs_review (true if confidence<0.7 or category=billing).
        Tickets: {text}
      output_schema:
        type: object
        properties:
          items:
            type: array
            items:
              type: object
              properties:
                ticket_id: {type: string}
                category: {type: string, enum: [billing, bug, how-to, account, other]}
                confidence: {type: number}
                draft_reply: {type: string}
                needs_review: {type: string, enum: ['yes', 'no']}
    - id: human_review
      op: approve
      source: triage
      approval_dir: s3://my-bucket/approvals/support
      key: '{partition_key}'
      mode: park
      summary: 'Tickets with needs_review=yes await approval'
  outputs:
    assets: [triage, human_review]
  policy:
    budget: {max_cost_usd: 1.0}
DCC_YAML

mkdir -p "$DEFS/slack_approval_gate"
cat > "$DEFS/slack_approval_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: support_review
  target: agentic_pipeline
  approval_dir: s3://my-bucket/approvals/support
  slack_channel: C0123ABCDEF
  approver_allowlist: [U0123APPROVER]
  required_approvers: 1
  timeout_hours: 4
  on_timeout: escalate
  escalate_slack_user: U0123LEAD
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: ticket_triage_rows
  upstream_asset_key: support_triage
  mode: extract
  on_parse_error: keep_raw
  group_name: support_triage
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: ticket_triage
  upstream_asset_key: ticket_triage_rows
  table: SUPPORT.TICKET_TRIAGE
  database: ANALYTICS
  if_exists: upsert
  upsert_key_columns: [ticket_id]
  merge_schema: true
  group_name: support_triage
DCC_YAML

mkdir -p "$DEFS/dataframe_to_http"
cat > "$DEFS/dataframe_to_http/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToHttpComponent
attributes:
  asset_name: zendesk_reply_post
  upstream_asset_key: ticket_triage_rows
  url: 'https://{{ env.ZENDESK_SUBDOMAIN }}.zendesk.com/api/v2/tickets/{ticket_id}.json'
  method: PUT
  batch_mode: per_record
  auth_type: basic
  auth_username_env_var: ZENDESK_BASIC_USER
  auth_password_env_var: ZENDESK_API_TOKEN
  max_retries: 3
  fail_after_n_failures: 5
  group_name: support_triage
DCC_YAML

mkdir -p "$DEFS/sql_check"
cat > "$DEFS/sql_check/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SqlCheckComponent
attributes:
  asset_key: ticket_triage
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
  sql: |
    SELECT COALESCE(AVG(IFF(confidence < 0.7, 1, 0)), 0) <= 0.20 AS low_confidence_share_ok
    FROM SUPPORT.TICKET_TRIAGE
    WHERE run_id = (SELECT run_id FROM SUPPORT.TICKET_TRIAGE ORDER BY materialized_at DESC LIMIT 1)
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: zendesk_triage_every_10m
  cron_expression: '*/10 * * * *'
  asset_keys: [zendesk_tickets, support_triage, support_human_review, ticket_triage_rows, ticket_triage, zendesk_reply_post]
  if_running: skip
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
ask ZENDESK_API_TOKEN 'used by Zendesk Ingestion' 1
ask ZENDESK_SUBDOMAIN 'used by Zendesk Ingestion' 0
ask ZENDESK_EMAIL 'used by Zendesk Ingestion' 0
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1
ask ZENDESK_BASIC_USER 'used by DataFrame to HTTP' 0
ask SNOWFLAKE_SQLALCHEMY_URL 'used by SQL Check' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
