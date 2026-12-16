# Agent through MCP: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Medium (prompt 15 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_agent_through_mcp_demo.sh`](./setup_dcc_agent_through_mcp_demo.sh)  
**Components:** `anthropic_agent`, `agent_result_to_dataframe`, `slack_message_send`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Every morning at 7am, run an agent that uses the Dagster MCP to list failed runs and failed asset checks in the last 24 hours, and the GitHub MCP to find commits merged in that window. Group failures by likely cause, link each group to suspect commits, and post a digest to #data-eng with run links. Record the digest as an asset so we can see trends over time.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

A 7am cron schedule runs an Anthropic agent with the read-only Dagster+ MCP and GitHub MCP servers. The agent groups failures by likely cause, links each group to suspect commits, and returns a digest. That digest is the recorded asset. A DataFrame step stamps each run row, so the history shows trends, and a Slack sink posts it to #data-eng. One gap: I couldn't confirm that the agent component logs tokens and cost as asset metadata. Prompt version and model are tagged, but you may need a small wrapper for tokens and cost (see assumptions).

| Component | Why |
|---|---|
| `anthropic_agent` | Runs a tool-calling loop over the Dagster+ and GitHub MCP servers, restricted to read-only tools. Its materialized result is the digest asset. |
| `agent_result_to_dataframe` | Turns the agent's dict result into one stamped row per run (run_id, materialized_at), so digests accumulate as a queryable history. |
| `slack_message_send` | Posts the digest to #data-eng from the failure_digest row. |
| `cron_schedule` | Fires the three-asset chain every day at 7am. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: YOUR_ORG, YOUR_DEPLOYMENT, YOUR_OWNER/YOUR_REPO. Slack posts to '#data-eng' by name, so the bot needs chat:write and must be invited to the channel.
- The agent can only use read-only tools. allowed_tools uses wildcards (dagster_plus__list_*, get_*), so check the real tool names with a tools/list call and adjust. The GitHub MCP URL is the read-only repos toolset.
- Tokens and cost: I could not confirm that anthropic_agent writes token counts or cost to metadata. Prompt version and model are asset_tags, and iterations and tool_calls_made are in the result row. For exact tokens and cost, add a small post-step or use agentic_pipeline, which records cost, latency and tokens as metadata.
- Trends: each run appends a stamped row to failure_digest (run_id, materialized_at, final_answer). Materialization history in Dagster is the trend record. Add dataframe_to_snowflake if you want it queryable in the warehouse.
- No human approval step, since this is a read-only digest. The schedule is 7am America/New_York and is set to RUNNING. Secrets come from env vars, never from YAML.
- The Anthropic Agent defaults to its own model setting, so check the model field of your installed component version. If you set one, use claude-sonnet-5-5.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_agent_through_mcp_demo.sh -o setup_dcc_agent_through_mcp_demo.sh
bash setup_dcc_agent_through_mcp_demo.sh            # or: bash setup_dcc_agent_through_mcp_demo.sh my_project_name
cd agent_through_mcp && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SLACK_BOT_TOKEN` | Slack Message Send | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Anthropic Agent** (`anthropic_agent`)

```yaml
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
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: failure_digest
  upstream_asset_key: failure_digest_agent
  mode: one_row
  include_columns: [final_answer, iterations, tool_calls_made, stopped_reason, model]
  extra_columns:
    prompt_version: digest-v1
  group_name: data_eng_digest
```

**Slack Message Send** (`slack_message_send`)

```yaml
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: failure_digest_slack
  upstream_asset_key: failure_digest
  token_env_var: SLACK_BOT_TOKEN
  mode: per_row
  channel_template: '#data-eng'
  message_template: '{final_answer}'
  group_name: data_eng_digest
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: failure_digest_7am
  cron_expression: '0 7 * * *'
  execution_timezone: America/New_York
  default_status: RUNNING
  asset_keys: [failure_digest_agent, failure_digest, failure_digest_slack]
  if_running: skip
```

</details>

## How it was tested

- Agent time: 34s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 74s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
