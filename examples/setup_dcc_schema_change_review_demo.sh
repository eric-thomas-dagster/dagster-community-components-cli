#!/usr/bin/env bash
# Example "dcc_schema_change_review" from dagster-community-components-cli/examples/dcc_schema_change_review.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Detect schema changes in Snowflake RAW tables (added, removed or retyped columns). When one is
# found, use the Dagster asset graph to list every downstream asset and asset check affected. Have
# an LLM summarize the likely impact and risk level. If risk is medium or high, pause downstream
# materializations for human approval: approve continues, reject blocks them and opens a Jira
# ticket in DATA.
#
# The plan snapshots RAW column metadata from Snowflake, diffs it against the last approved
# snapshot, and has Claude list downstream assets and checks using Dagster lineage tools. Medium
# or high risk goes to a Slack approval: approve runs the downstream refresh, reject opens a DATA
# Jira ticket through an Atlassian automation webhook. The whole plan is untested, and several
# agentic_pipeline step fields are guesses (listed in the assumptions).
#
# Before the first run, check these assumptions:
# - Verify before running: the agentic_pipeline step fields (tool_use_loop, extract, `source:
# {kind: upstream_asset, asset_key}`) come from the README, not a full op schema. Run
# `validate_pipeline` from agentic_pipeline_authoring_tools. Also check that `risk_level` surfaces
# as metadata on `schema_impact_risk`, which the metadata_match triggers read.
# - Placeholders to replace: ANALYTICS (database), Slack channel and approver IDs, and
# `downstream_asset_a`/`downstream_asset_b` (list your real downstream asset keys in the three
# materialize actions).
# - Lineage depth: Dagster Instance Tools has no `definitions_module` set because that needs your
# own code. Add `definitions_module: <your_package>.definitions:defs` so asset_lineage returns
# downstream assets and checks. Without it lineage falls back to event-log-only answers.
# - Env vars: SNOWFLAKE_URL (SQLAlchemy URL), ANTHROPIC_API_KEY, SLACK_BOT_TOKEN,
# SLACK_WEBHOOK_URL, JIRA_DATA_WEBHOOK_URL. The last is the incoming-webhook URL of an Atlassian
# Automation rule that creates the issue in project DATA.
# - Downstream 'pause' works by not auto-materializing: those assets only run when approved or
# low-risk automation requests them, so exclude them from other schedules. Reject launches nothing
# downstream.
# - Bootstrap: create and seed ANALYTICS.META.RAW_SCHEMA_SNAPSHOT once. The snapshot refreshes
# after any gate decision, including a reject, so a rejected change is ticketed once and not
# re-flagged. The bot polls Slack reactions, so no public URL is needed. Invite it to the channel.
# The schedule is hourly. Prompt version, tokens and cost are emitted by agentic_pipeline as
# metadata.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-schema_change_review}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'croniter' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'pydantic' 'requests' 'slack_sdk>=3.0' 'sqlalchemy' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
# defs/raw_schema_current/defs.yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: raw_schema_current
  database_url_env_var: SNOWFLAKE_URL
  group_name: schema_watch
  query: |
    SELECT table_name, column_name, data_type
    FROM ANALYTICS.INFORMATION_SCHEMA.COLUMNS
    WHERE table_schema = 'RAW'
---
# defs/raw_schema_prior/defs.yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: raw_schema_prior
  database_url_env_var: SNOWFLAKE_URL
  group_name: schema_watch
  query: |
    SELECT table_name, column_name, data_type
    FROM ANALYTICS.META.RAW_SCHEMA_SNAPSHOT
DCC_YAML

mkdir -p "$DEFS/detect_changes"
cat > "$DEFS/detect_changes/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DetectChangesComponent
attributes:
  asset_name: raw_schema_changes
  upstream_asset_key: raw_schema_current
  upstream_prior_key: raw_schema_prior
  business_key_columns: [table_name, column_name]
  compare_columns: [data_type]
  group_name: schema_watch
DCC_YAML

mkdir -p "$DEFS/dagster_instance_tools"
cat > "$DEFS/dagster_instance_tools/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DagsterInstanceToolsComponent
attributes:
  resource_key: dagster_instance_tools
  mcp_server_resource_key: dagster_instance_tools_mcp
  allow: [asset_lineage, asset_status]
  mcp_extra_env_vars: [DAGSTER_CLOUD_AGENT_LABEL]
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: schema_impact
  group_name: schema_watch
  source:
    kind: upstream_asset
    asset_key: raw_schema_changes
  steps:
    - id: impact
      op: tool_use_loop
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      version: v1
      max_iterations: 12
      mcp_servers:
        - server_resource_key: dagster_instance_tools_mcp
      system_prompt: |
        You assess Snowflake RAW schema changes. For each changed table use asset_lineage to list EVERY downstream asset and asset check, and asset_status where useful. Never invent asset names.
        Write: changes, affected downstream assets, affected checks, likely impact, risk (none|low|medium|high) with reasons.
      prompt_template: "Schema changes (change_type = insert/update/delete):\n{text}"
    - id: risk
      op: extract
      source: impact
      strict: false
      max_tokens: 4000
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      output_schema:
        type: object
        properties:
          risk_level: {type: string, enum: [none, low, medium, high]}
          summary: {type: string}
        required: [risk_level, summary]
  outputs:
    assets: [impact, risk]
DCC_YAML

mkdir -p "$DEFS/slack_approval_gate"
cat > "$DEFS/slack_approval_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: schema_gate
  upstream_asset_key: schema_impact_impact
  slack_channel: C0123ABCDEF
  approver_allowlist: [U0123ABCDEF]
  target: run_request
  run_request_mode: asset_selection
  run_request_asset_selection: [raw_schema_snapshot_write]
  run_request_tag_prefix: schema_gate
  run_request_on_reject: true
  group_name: schema_watch
DCC_YAML

mkdir -p "$DEFS/dataframe_to_table"
cat > "$DEFS/dataframe_to_table/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToTableComponent
attributes:
  asset_name: raw_schema_snapshot_write
  upstream_asset_key: raw_schema_current
  database_url_env_var: SNOWFLAKE_URL
  table: RAW_SCHEMA_SNAPSHOT
  if_exists: replace
  group_name: schema_watch
DCC_YAML

mkdir -p "$DEFS/event_automation"
cat > "$DEFS/event_automation/defs.yaml" <<'DCC_YAML'
# defs/schema_risk_high/defs.yaml
type: dagster_community_components.EventAutomationComponent
attributes:
  name: schema_risk_high
  default_status: running
  when:
    - {type: metadata_match, asset_key: schema_impact_risk, metadata_key: risk_level, regex: '^(medium|high)$'}
  then:
    - {type: materialize, asset_keys: [schema_gate_posted]}
---
# defs/schema_risk_low/defs.yaml
type: dagster_community_components.EventAutomationComponent
attributes:
  name: schema_risk_low
  default_status: running
  when:
    - {type: metadata_match, asset_key: schema_impact_risk, metadata_key: risk_level, regex: '^low$'}
  then:
    - {type: materialize, asset_keys: [downstream_asset_a, downstream_asset_b]}
    - {type: slack, webhook_url_env_var: SLACK_WEBHOOK_URL, message: 'Low-risk RAW schema change auto-continued'}
---
# defs/schema_gate_approved/defs.yaml
type: dagster_community_components.EventAutomationComponent
attributes:
  name: schema_gate_approved
  default_status: running
  when:
    - {type: tag_set, tag_key: schema_gate/approved, tag_value: 'true'}
  then:
    - {type: materialize, asset_keys: [downstream_asset_a, downstream_asset_b]}
---
# defs/schema_gate_rejected/defs.yaml
type: dagster_community_components.EventAutomationComponent
attributes:
  name: schema_gate_rejected
  default_status: running
  when:
    - {type: tag_set, tag_key: schema_gate/approved, tag_value: 'false'}
  then:
    - type: webhook
      url: '{{ env.JIRA_DATA_WEBHOOK_URL }}'
      body_template: '{"project": "DATA", "summary": "RAW schema change rejected", "run_id": "{run_id}", "url": "{url}"}'
    - {type: slack, webhook_url_env_var: SLACK_WEBHOOK_URL, message: 'RAW schema change rejected - downstream blocked, DATA ticket opened'}
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: raw_schema_watch_hourly
  cron_expression: '0 * * * *'
  default_status: RUNNING
  asset_keys: [raw_schema_current, raw_schema_prior, raw_schema_changes, schema_impact_impact, schema_impact_risk]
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
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1
ask JIRA_DATA_WEBHOOK_URL 'used by Event Automation' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
