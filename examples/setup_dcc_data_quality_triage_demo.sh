#!/usr/bin/env bash
# Example "dcc_data_quality_triage" from dagster-community-components-cli/examples/dcc_data_quality_triage.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# When any asset check fails in this deployment, run an agent that reads the failing check result,
# the run logs, the upstream assets' latest materialization metadata, and the last 10 commits to
# the dbt repo through the GitHub MCP. Have it write a root-cause hypothesis with evidence and a
# suggested fix. Create a Dagster+ issue with that write-up and post a link to #data-incidents. Do
# not attempt any fix automatically.
#
# An Event Automation trigger fires on any failed asset check. It opens a dynamic partition keyed
# by the failing run id and materializes a read-only Claude agent (dagster_instance_tools, GitHub
# MCP, Dagster+ MCP) that writes a root-cause write-up. That write-up becomes a GitHub issue, and
# a Slack message goes to #data-incidents. Nothing is auto-fixed: the agent has read-only tools
# and no fix step exists. The script scaffolds the project but is untested.
#
# Before the first run, check these assumptions:
# - Placeholders to replace: <owner>/<dbt-repo> (the same repo holds the dbt project and receives
# incident issues), <org> and <deployment> (Dagster+ organization and deployment on Serverless).
# - The 'Dagster+ issue' is a GitHub issue. The Slack channel is addressed as '#data-incidents',
# so no channel ID is needed, but the bot must be invited to it.
# - Read-only is enforced by the toolsets, not by the prompt. The GitHub MCP URL is the /readonly
# toolset, and DAGSTER_API_TOKEN should belong to a Viewer-role service user, because the Dagster+
# MCP also exposes write tools.
# - GITHUB_MCP_AUTHORIZATION holds the full header value ('Bearer <token>'), because headers_env
# reads the whole value from one env var.
# - The failing run id travels as the dynamic partition key, so multiple failed checks in one run
# share one RCA and issue. The agent finds check names from that run.
# - The Anthropic Agent schema has no model field, so the model is the component default. Its
# result dict records the model and iterations but no token or cost fields. The prompt_version tag
# is set. Logging tokens and cost as asset metadata, as you required, needs one more step: either
# swap this agent for agentic_pipeline (cost and tokens per step natively) or add a small
# post-step. Confirm this before relying on it.
# - GitHub Issue Upsert doesn't return the issue URL, and the Slack message is not ordered after
# the issue sink. The Slack message links to the data-incident issue list (newest first) and the
# failing Dagster+ run. A direct issue link needs a custom step.
# - There is no approval step because the agent only writes a report. If you later want a human to
# approve any remediation, add Human Approval Gate.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-data_quality_triage}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anthropic>=0.40.0' 'anyio>=4.9,<4.15' 'croniter' 'dagster-slack' 'mcp>=1.30,<3' 'pandas' 'pydantic' 'requests'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/event_automation"
cat > "$DEFS/event_automation/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.EventAutomationComponent
attributes:
  name: check_failure_rca
  default_status: running
  when:
    - type: asset_check_failed
      minimum_interval_seconds: 60
  then:
    - type: add_dynamic_partition
      partitions_def_name: incident_runs
      partition_key: '{run_id}'
    - type: materialize
      asset_keys: [incident_rca, incident_rca_table, github_incident_issue, slack_incident_notice]
      partition_key: '{run_id}'
DCC_YAML

mkdir -p "$DEFS/dagster_instance_tools"
cat > "$DEFS/dagster_instance_tools/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DagsterInstanceToolsComponent
attributes:
  resource_key: dagster_instance_tools
  mcp_server_resource_key: dagster_instance_mcp
  allow: [get_run_summary, get_run_logs, asset_status, asset_lineage, list_recent_failures]
DCC_YAML

mkdir -p "$DEFS/mcp_server_resource"
cat > "$DEFS/mcp_server_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.MCPServerResourceComponent
attributes:
  resource_key: github_mcp
  name: github
  type: http
  url: https://api.githubcopilot.com/mcp/x/repos/readonly
  headers_env:
    Authorization: GITHUB_MCP_AUTHORIZATION
  instructions: 'Read-only. Default repo <owner>/<dbt-repo>. Use list_commits with perPage=10 for recent changes, then get_commit for suspicious ones.'
DCC_YAML

mkdir -p "$DEFS/anthropic_agent"
cat > "$DEFS/anthropic_agent/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AnthropicAgentComponent
attributes:
  asset_name: incident_rca
  group_name: incident_response
  partition_type: dynamic
  dynamic_partition_name: incident_runs
  max_tokens: 4000
  max_iterations: 14
  asset_tags:
    prompt_version: v1
  mcp_servers:
    - server_resource_key: dagster_instance_mcp
    - server_resource_key: github_mcp
    - name: dagster_plus
      type: http
      url: https://mcp.agent.dagster.cloud/mcp
      headers:
        Dagster-Cloud-Organization: <org>
        Authorization: 'Bearer ${DAGSTER_API_TOKEN}'
      instructions: 'Read-only: never launch, cancel, rerun or change anything. Use it for asset check results and upstream materialization metadata.'
  system_prompt: |
    You are a read-only data incident investigator. Never attempt, run or trigger a fix.
    Failing run id: {partition_key}. Prompt version: v1.
    Use dagster_instance tools for the run summary and run logs, and the dagster_plus MCP for the failing asset check result and the upstream assets' latest materialization metadata.
    Use the github MCP for the last 10 commits to the dbt repo.
    Every claim in the write-up must cite its evidence (check name, log line, metadata key, commit SHA). Say so when evidence is missing.
    The suggested fix is text for a human to review only.
  prompt: |
    Investigate the failed asset check(s) in run {partition_key}. Reply with ONLY a JSON object, no code fence: {"title": "RCA: <asset> <check> failed", "body": "<markdown with sections: Summary, Failing check, Root-cause hypothesis, Evidence, Suggested fix (not applied), Confidence, Prompt version v1>"}
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: incident_rca_table
  upstream_asset_key: incident_rca
  mode: extract
  on_parse_error: keep_raw
  partition_type: dynamic
  dynamic_partition_name: incident_runs
  extra_columns:
    incident_key: 'rca-{partition_key}'
DCC_YAML

mkdir -p "$DEFS/github_resource"
cat > "$DEFS/github_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.GithubResourceComponent
attributes:
  resource_key: github_resource
  token_env_var: GITHUB_TOKEN
DCC_YAML

mkdir -p "$DEFS/github_issue_upsert"
cat > "$DEFS/github_issue_upsert/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.GitHubIssueUpsertComponent
attributes:
  asset_name: github_incident_issue
  upstream_asset_key: incident_rca_table
  repo: <owner>/<dbt-repo>
  resource_key: github_resource
  key_column: incident_key
  title_column: title
  body_column: body
  default_labels: [data-incident, auto-rca]
  group_name: incident_response
  partition_type: dynamic
  dynamic_partition_name: incident_runs
DCC_YAML

mkdir -p "$DEFS/slack_message_send"
cat > "$DEFS/slack_message_send/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: slack_incident_notice
  upstream_asset_key: incident_rca_table
  token_env_var: SLACK_BOT_TOKEN
  mode: per_row
  channel_template: '#data-incidents'
  message_template: ':rotating_light: Asset check failed. RCA draft filed: {title}\nIssues: https://github.com/<owner>/<dbt-repo>/issues?q=is%3Aissue+label%3Adata-incident+sort%3Acreated-desc\nFailing run: https://<org>.dagster.cloud/<deployment>/runs/{partition_key}'
  group_name: incident_response
  partition_type: dynamic
  dynamic_partition_name: incident_runs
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
ask GITHUB_TOKEN 'used by GitHub Resource' 1
ask SLACK_BOT_TOKEN 'used by Slack Message Send' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
