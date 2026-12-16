# Data-quality triage: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Medium (prompt 11 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_data_quality_triage_demo.sh`](./setup_dcc_data_quality_triage_demo.sh)  
**Components:** `event_automation`, `dagster_instance_tools`, `mcp_server_resource`, `anthropic_agent`, `agent_result_to_dataframe`, `github_resource`, `github_issue_upsert`, `slack_message_send`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> When any asset check fails in this deployment, run an agent that reads the failing check result, the run logs, the upstream assets' latest materialization metadata, and the last 10 commits to the dbt repo through the GitHub MCP. Have it write a root-cause hypothesis with evidence and a suggested fix. Create a Dagster+ issue with that write-up and post a link to #data-incidents. Do not attempt any fix automatically.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Where should the 'Dagster+ issue' be created? Dagster+ has no issue tracker, so I'd file it as a GitHub issue. → **GitHub issue**
- Which GitHub repo holds the dbt project (owner/repo), and which repo should receive the incident issues? → **Same repo for both**
- What is the Slack channel ID for #data-incidents? → **none**
- Which LLM provider should the agent use? → **Anthropic Claude**
- Is this Dagster+ Serverless or Hybrid, and which deployment name should the agent read? → **Serverless**

## What the agent built

An Event Automation trigger fires on any failed asset check. It opens a dynamic partition keyed by the failing run id and materializes a read-only Claude agent (dagster_instance_tools, GitHub MCP, Dagster+ MCP) that writes a root-cause write-up. That write-up becomes a GitHub issue, and a Slack message goes to #data-incidents. Nothing is auto-fixed: the agent has read-only tools and no fix step exists. The script scaffolds the project but is untested.

| Component | Why |
|---|---|
| `event_automation` | Fires on any failed asset check, registers the failing run id as a dynamic partition, and materializes the RCA chain for that partition. |
| `dagster_instance_tools` | Read-only tools for run summary, redacted run logs, asset status and lineage, exposed to the agent as an MCP server. |
| `mcp_server_resource` | Registers GitHub's read-only repos MCP toolset once, so the agent can read the last 10 dbt repo commits. |
| `anthropic_agent` | Claude tool-calling loop that investigates the failure and returns a JSON write-up (title, body). It has no write tools. |
| `agent_result_to_dataframe` | Parses the agent's JSON answer into a one-row DataFrame with a stable incident_key the issue sink can match on. |
| `github_resource` | Shared GitHub credentials for the issue sink. |
| `github_issue_upsert` | Files the write-up as a GitHub issue. A re-run for the same failing run updates the issue instead of duplicating it. |
| `slack_message_send` | Posts the incident notice and link to #data-incidents. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: <owner>/<dbt-repo> (the same repo holds the dbt project and receives incident issues), <org> and <deployment> (Dagster+ organization and deployment on Serverless).
- The 'Dagster+ issue' is a GitHub issue. The Slack channel is addressed as '#data-incidents', so no channel ID is needed, but the bot must be invited to it.
- Read-only is enforced by the toolsets, not by the prompt. The GitHub MCP URL is the /readonly toolset, and DAGSTER_API_TOKEN should belong to a Viewer-role service user, because the Dagster+ MCP also exposes write tools.
- GITHUB_MCP_AUTHORIZATION holds the full header value ('Bearer <token>'), because headers_env reads the whole value from one env var.
- The failing run id travels as the dynamic partition key, so multiple failed checks in one run share one RCA and issue. The agent finds check names from that run.
- The Anthropic Agent schema has no model field, so the model is the component default. Its result dict records the model and iterations but no token or cost fields. The prompt_version tag is set. Logging tokens and cost as asset metadata, as you required, needs one more step: either swap this agent for agentic_pipeline (cost and tokens per step natively) or add a small post-step. Confirm this before relying on it.
- GitHub Issue Upsert doesn't return the issue URL, and the Slack message is not ordered after the issue sink. The Slack message links to the data-incident issue list (newest first) and the failing Dagster+ run. A direct issue link needs a custom step.
- There is no approval step because the agent only writes a report. If you later want a human to approve any remediation, add Human Approval Gate.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_data_quality_triage_demo.sh -o setup_dcc_data_quality_triage_demo.sh
bash setup_dcc_data_quality_triage_demo.sh            # or: bash setup_dcc_data_quality_triage_demo.sh my_project_name
cd data_quality_triage && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `GITHUB_TOKEN` | GitHub Resource | yes |
| `SLACK_BOT_TOKEN` | Slack Message Send | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Event Automation** (`event_automation`)

```yaml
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
```

**Dagster Instance Tools** (`dagster_instance_tools`)

```yaml
type: dagster_community_components.DagsterInstanceToolsComponent
attributes:
  resource_key: dagster_instance_tools
  mcp_server_resource_key: dagster_instance_mcp
  allow: [get_run_summary, get_run_logs, asset_status, asset_lineage, list_recent_failures]
```

**MCP Server Resource** (`mcp_server_resource`)

```yaml
type: dagster_community_components.MCPServerResourceComponent
attributes:
  resource_key: github_mcp
  name: github
  type: http
  url: https://api.githubcopilot.com/mcp/x/repos/readonly
  headers_env:
    Authorization: GITHUB_MCP_AUTHORIZATION
  instructions: 'Read-only. Default repo <owner>/<dbt-repo>. Use list_commits with perPage=10 for recent changes, then get_commit for suspicious ones.'
```

**Anthropic Agent** (`anthropic_agent`)

```yaml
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
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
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
```

**GitHub Resource** (`github_resource`)

```yaml
type: dagster_community_components.GithubResourceComponent
attributes:
  resource_key: github_resource
  token_env_var: GITHUB_TOKEN
```

**GitHub Issue Upsert** (`github_issue_upsert`)

```yaml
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
```

**Slack Message Send** (`slack_message_send`)

```yaml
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
```

</details>

## How it was tested

- Agent time: 110s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 141s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
