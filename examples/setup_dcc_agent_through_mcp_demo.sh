#!/usr/bin/env bash
# Example "dcc_agent_through_mcp" from dagster-community-components-cli/examples/dcc_agent_through_mcp.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Every morning at 7am, run an agent that uses the Dagster MCP to list failed runs and failed
# asset checks in the last 24 hours, and the GitHub MCP to find commits merged in that window.
# Group failures by likely cause, link each group to suspect commits, and post a digest to
# #data-eng with run links. Record the digest as an asset so we can see trends over time.
#
# A 7am cron schedule runs an Anthropic agent with the read-only Dagster+ MCP and GitHub MCP
# servers. The agent groups failures by likely cause, links each group to suspect commits, and
# returns a digest. That digest is the recorded asset. A DataFrame step stamps each run row, so
# the history shows trends, and a Slack sink posts it to #data-eng. One gap: I couldn't confirm
# that the agent component logs tokens and cost as asset metadata. Prompt version and model are
# tagged, but you may need a small wrapper for tokens and cost (see assumptions).
#
# Before the first run, check these assumptions:
# - Placeholders to replace: YOUR_ORG, YOUR_DEPLOYMENT, YOUR_OWNER/YOUR_REPO. Slack posts to
# '#data-eng' by name, so the bot needs chat:write and must be invited to the channel.
# - The agent can only use read-only tools. allowed_tools uses wildcards (dagster_plus__list_*,
# get_*), so check the real tool names with a tools/list call and adjust. The GitHub MCP URL is
# the read-only repos toolset.
# - Tokens and cost: I could not confirm that anthropic_agent writes token counts or cost to
# metadata. Prompt version and model are asset_tags, and iterations and tool_calls_made are in the
# result row. For exact tokens and cost, add a small post-step or use agentic_pipeline, which
# records cost, latency and tokens as metadata.
# - Trends: each run appends a stamped row to failure_digest (run_id, materialized_at,
# final_answer). Materialization history in Dagster is the trend record. Add
# dataframe_to_snowflake if you want it queryable in the warehouse.
# - No human approval step, since this is a read-only digest. The schedule is 7am America/New_York
# and is set to RUNNING. Secrets come from env vars, never from YAML.
# - The Anthropic Agent defaults to its own model setting, so check the model field of your
# installed component version. If you set one, use claude-sonnet-5-5.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-agent_through_mcp}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anthropic>=0.40.0' 'dagster-slack' 'pandas'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/anthropic_agent"
cat > "$DEFS/anthropic_agent/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AnthropicAgentComponent
attributes:
  asset_name: failure_digest_agent
  group_name: data_eng_digest
  max_tokens: 4000
  max_iterations: 14
  prompt_caching: true
  asset_tags:
    prompt_version: digest-v1
    model: claude-sonnet-5-5
  allowed_tools: ['dagster_plus__list_*', 'dagster_plus__get_*', 'github__*']
  mcp_servers:
    - name: dagster_plus
      type: http
      url: https://mcp.agent.dagster.cloud/mcp
      headers:
        Dagster-Cloud-Organization: YOUR_ORG
        Authorization: 'Bearer ${DAGSTER_API_TOKEN}'
      instructions: 'Read-only: never launch, cancel, terminate or change anything.'
    - name: github
      type: http
      url: https://api.githubcopilot.com/mcp/x/repos/readonly
      headers:
        Authorization: 'Bearer ${GITHUB_TOKEN}'
      instructions: 'Find commits merged in the window. Default repo YOUR_OWNER/YOUR_REPO.'
  system_prompt: |
    You write a daily data-engineering failure digest in Slack mrkdwn.
    1. Use Dagster tools to list FAILED runs and failed asset checks from the last 24h.
    2. Use GitHub tools to list commits merged to main in the same window.
    3. Group failures by likely cause (error message, asset, code location, timing). Do not invent causes.
    4. For each group give: cause, affected runs as <https://YOUR_ORG.dagster.cloud/YOUR_DEPLOYMENT/runs/RUN_ID|RUN_ID>, suspect commits (sha, author, title) with confidence.
    5. If nothing failed, say so in one line.
    End with a one-line trend note. Only cite runs and commits returned by tools.
  prompt: 'Produce the digest for the last 24 hours (prompt_version digest-v1).'
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: failure_digest
  upstream_asset_key: failure_digest_agent
  mode: one_row
  include_columns: [final_answer, iterations, tool_calls_made, stopped_reason, model]
  extra_columns:
    prompt_version: digest-v1
  group_name: data_eng_digest
DCC_YAML

mkdir -p "$DEFS/slack_message_send"
cat > "$DEFS/slack_message_send/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: failure_digest_slack
  upstream_asset_key: failure_digest
  token_env_var: SLACK_BOT_TOKEN
  mode: per_row
  channel_template: '#data-eng'
  message_template: '{final_answer}'
  group_name: data_eng_digest
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: failure_digest_7am
  cron_expression: '0 7 * * *'
  execution_timezone: America/New_York
  default_status: RUNNING
  asset_keys: [failure_digest_agent, failure_digest, failure_digest_slack]
  if_running: skip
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
