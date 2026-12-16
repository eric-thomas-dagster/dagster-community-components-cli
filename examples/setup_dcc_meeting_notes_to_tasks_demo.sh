#!/usr/bin/env bash
# Example "dcc_meeting_notes_to_tasks" from dagster-community-components-cli/examples/dcc_meeting_notes_to_tasks.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# When a new meeting transcript appears in the Google Drive folder Meetings/Transcripts, extract
# action items with owner, due date and a one-line description. Create a Jira ticket in project
# OPS for each action item, assigned to the owner if they exist in Jira, otherwise unassigned with
# the owner name in the description. Store transcript, extracted items and Jira keys in Snowflake.
#
# Every 15 minutes the project reads the Drive folder, upserts transcripts into Snowflake, and
# picks the transcripts with no results yet. Claude extracts the action items (owner, due date,
# one-line description). A Jira agent then looks up each owner, creates the OPS tickets and
# returns the keys. Items and keys land in Snowflake, and every LLM step records prompt version,
# model, tokens and cost as asset metadata.
#
# Before the first run, check these assumptions:
# - Placeholders to replace: `<MEETINGS_TRANSCRIPTS_FOLDER_ID>` (you left it blank; the Drive
# component takes a folder ID, not the path Meetings/Transcripts) and the Snowflake `warehouse:
# COMPUTE_WH`.
# - The registry has no Drive-arrival sensor, so this polls every 15 minutes. 'New' means a
# transcript with no ACTION_ITEMS row yet. Transcripts with no action items get a
# `no_action_items` row so they aren't reprocessed. At most 5 new transcripts are handled per
# tick.
# - Run once before the first tick: `CREATE TABLE IF NOT EXISTS ANALYTICS.MEETINGS.ACTION_ITEMS
# (doc_id STRING, kind STRING, owner STRING, due_date STRING, description STRING, jira_key STRING,
# assigned STRING, run_id STRING, partition_key STRING, materialized_at TIMESTAMP, asset_key
# STRING)`. Otherwise the anti-join query fails on the first tick.
# - I wrote the agentic_pipeline `source` fields (`kind: upstream_asset`, `asset_key`) and the
# step arguments (`max_iterations`, `output_schema`, `inputs`) without a schema to check them
# against. Run `dg check defs` and the `agentic_pipeline_authoring_tools` `validate_pipeline` tool
# before the first live run. Setting `mode: extract` on agent_result_to_dataframe against the
# `{rows: [...]}` output also needs a quick check.
# - Auth: SNOWFLAKE_SQLALCHEMY_URL is the SQLAlchemy URL used by the anti-join query. Atlassian
# MCP needs an org admin to enable token-based MCP auth. The agent is limited to project OPS and
# checks for an existing issue with label `transcript-<doc_id>` before creating one. Env vars must
# also be set in Dagster+ if you deploy.
# - Cut for brevity: Slack failure alerts (add failure_alert_sensor if wanted) and any human
# approval step, since you didn't ask for one. Cost, tokens and prompt version/hash appear as
# `agentic_step_*` and `agentic_prompt_version` metadata on each pipeline asset, with a $2/run
# budget cap.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-meeting_notes_tasks}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio' 'anyio>=4.9,<4.15' 'beautifulsoup4>=4.12.0' 'dagster-snowflake' 'google-api-python-client>=2.0.0' 'google-auth>=2.0.0' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'markitdown[pptx,xlsx,docx,pdf]>=0.1.0' 'mcp' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pdfplumber>=0.7.0' 'pyarrow>=10.0.0' 'python-docx>=1.0.0' 'requests' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0.0'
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
  schema_name: MEETINGS
  warehouse: COMPUTE_WH
DCC_YAML

mkdir -p "$DEFS/google_drive_documents"
cat > "$DEFS/google_drive_documents/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.GoogleDriveDocumentsComponent
attributes:
  asset_name: meeting_transcripts
  drive_folder_id: "<MEETINGS_TRANSCRIPTS_FOLDER_ID>"
  credentials_env_var: GOOGLE_DRIVE_CREDENTIALS
  group_name: meeting_actions
  retry_policy_max_retries: 2
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: transcripts_to_snowflake
  upstream_asset_key: meeting_transcripts
  resource_key: snowflake_resource
  table: TRANSCRIPTS
  if_exists: upsert
  upsert_key_columns: [doc_id]
  group_name: meeting_actions
DCC_YAML

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: new_transcripts
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  deps: [transcripts_to_snowflake]
  group_name: meeting_actions
  query: |
    SELECT t.doc_id, t.title, t.url, t.updated_at, t.content
    FROM ANALYTICS.MEETINGS.TRANSCRIPTS t
    LEFT JOIN ANALYTICS.MEETINGS.ACTION_ITEMS a ON a.doc_id = t.doc_id
    WHERE a.doc_id IS NULL
    ORDER BY t.updated_at
    LIMIT 5
DCC_YAML

mkdir -p "$DEFS/atlassian_mcp_server"
cat > "$DEFS/atlassian_mcp_server/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AtlassianMcpServerComponent
attributes:
  resource_key: atlassian_mcp
  auth_mode: personal_api_token
  atlassian_email_env_var: ATLASSIAN_EMAIL
  atlassian_api_token_env_var: ATLASSIAN_API_TOKEN
  max_requests_per_second: 3
  instructions: "Jira project OPS only. Never delete, transition or edit existing issues."
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: meeting_actions
  group_name: meeting_actions
  source:
    kind: upstream_asset
    asset_key: new_transcripts
  policy:
    budget: {max_cost_usd: 2.0, max_llm_calls: 60, max_seconds: 600}
    tools: {max_calls_per_run: 60}
  steps:
    - id: extract_items
      op: extract
      version: v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_tokens: 8000
      prompt_template: |
        Below are meeting transcripts, one row per transcript (doc_id, title, url, content).
        For every transcript extract each action item: owner (person's full name as spoken, or "unknown"),
        due_date (ISO YYYY-MM-DD, or null if none stated) and a one-line description.
        If a transcript has no action items, emit ONE entry for it with kind "no_action_items" and null other fields.
        Never invent items. Keep doc_id exactly as given.

        {text}
      output_schema:
        type: object
        properties:
          items:
            type: array
            items:
              type: object
              properties:
                doc_id: {type: string}
                kind: {type: string, enum: [action_item, no_action_items]}
                owner: {type: [string, "null"]}
                due_date: {type: [string, "null"]}
                description: {type: [string, "null"]}
              required: [doc_id, kind, owner, due_date, description]
        required: [items]
    - id: create_tickets
      op: tool_use_loop
      version: v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_tokens: 4000
      max_iterations: 40
      mcp_servers:
        - server_resource_key: atlassian_mcp
      inputs:
        items: {from: extract_items}
      system_prompt: |
        You create Jira tickets in project OPS only. For each item with kind=action_item:
        1. Search OPS (JQL) for an existing issue with label transcript-<doc_id> and the same summary; if found, reuse its key, do not create.
        2. Look up the owner by name with the Jira user-search tool. If exactly one active user matches, assign to that account id.
           Otherwise leave it unassigned and start the description with "Owner: <name>".
        3. Create the issue: summary = the one-line description, description includes due date and the transcript URL,
           label transcript-<doc_id>, due date set when present.
        Skip items with kind=no_action_items. Finish with one line per item: doc_id | description | jira_key | assigned or unassigned.
      prompt_template: "Create the Jira tickets for these action items:\n{items}"
    - id: jira_results
      op: extract
      version: v1
      model: anthropic/claude-haiku-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_tokens: 8000
      inputs:
        items: {from: extract_items}
        jira_log: {from: create_tickets}
      prompt_template: |
        Combine the extracted items with the Jira log into final rows. Keep one row per extracted item
        (including the no_action_items rows, with a null jira_key).
        Items:
        {items}

        Jira log:
        {jira_log}
      output_schema:
        type: object
        properties:
          rows:
            type: array
            items:
              type: object
              properties:
                doc_id: {type: string}
                kind: {type: string}
                owner: {type: [string, "null"]}
                due_date: {type: [string, "null"]}
                description: {type: [string, "null"]}
                jira_key: {type: [string, "null"]}
                assigned: {type: string, enum: [assigned, unassigned, not_applicable]}
              required: [doc_id, kind, owner, due_date, description, jira_key, assigned]
        required: [rows]
  outputs:
    assets: [extract_items, create_tickets, jira_results]
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: action_items_table
  upstream_asset_key: meeting_actions_jira_results
  mode: extract
  group_name: meeting_actions
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake_2"
cat > "$DEFS/dataframe_to_snowflake_2/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: action_items_to_snowflake
  upstream_asset_key: action_items_table
  resource_key: snowflake_resource
  table: ACTION_ITEMS
  if_exists: append
  merge_schema: true
  group_name: meeting_actions
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: meeting_actions_every_15_min
  cron_expression: "*/15 * * * *"
  default_status: RUNNING
  if_running: skip
  asset_keys:
    - meeting_transcripts
    - transcripts_to_snowflake
    - new_transcripts
    - meeting_actions_extract_items
    - meeting_actions_create_tickets
    - meeting_actions_jira_results
    - action_items_table
    - action_items_to_snowflake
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
ask GOOGLE_DRIVE_CREDENTIALS 'used by Google Drive Documents' 1
ask SNOWFLAKE_SQLALCHEMY_URL 'used by Database Query' 1
ask ATLASSIAN_EMAIL 'used by Atlassian MCP Server' 0
ask ATLASSIAN_API_TOKEN 'used by Atlassian MCP Server' 1
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
