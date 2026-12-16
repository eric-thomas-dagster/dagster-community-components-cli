# Meeting notes to tasks: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Easy (prompt 6 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_meeting_notes_to_tasks_demo.sh`](./setup_dcc_meeting_notes_to_tasks_demo.sh)  
**Components:** `snowflake_resource`, `google_drive_documents`, `dataframe_to_snowflake`, `database_query`, `atlassian_mcp_server`, `agentic_pipeline`, `agent_result_to_dataframe`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> When a new meeting transcript appears in the Google Drive folder Meetings/Transcripts, extract action items with owner, due date and a one-line description. Create a Jira ticket in project OPS for each action item, assigned to the owner if they exist in Jira, otherwise unassigned with the owner name in the description. Store transcript, extracted items and Jira keys in Snowflake.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- What is the Google Drive folder ID (or URL) of Meetings/Transcripts?
- Which Snowflake database and schema should the tables go in? → **ANALYTICS.MEETINGS**
- How should the Jira tickets be created? → **Agent with Atlassian MCP (assigns, returns keys)**
- How often should I check the Drive folder for new transcripts? → **every 15 minutes**

## What the agent built

Every 15 minutes the project reads the Drive folder, upserts transcripts into Snowflake, and picks the transcripts with no results yet. Claude extracts the action items (owner, due date, one-line description). A Jira agent then looks up each owner, creates the OPS tickets and returns the keys. Items and keys land in Snowflake, and every LLM step records prompt version, model, tokens and cost as asset metadata.

| Component | Why |
|---|---|
| `snowflake_resource` | One shared Snowflake connection (ANALYTICS.MEETINGS) used by every Snowflake sink in the project. |
| `google_drive_documents` | Reads each transcript in the Drive folder as one row (doc_id, title, content, url, updated_at, content_hash). |
| `dataframe_to_snowflake` | Upserts transcripts by doc_id into ANALYTICS.MEETINGS.TRANSCRIPTS; the same component also writes the action-items table. |
| `database_query` | Selects only transcripts that have no ACTION_ITEMS rows yet, so each transcript is processed once and Jira never gets duplicates. |
| `atlassian_mcp_server` | Gives the agent Jira tools (user lookup, JQL search, create issue) over Atlassian's hosted MCP, authenticated with an API token. |
| `agentic_pipeline` | Extract action items, create the Jira tickets through the MCP tools, then structure the results. Each step is an asset with prompt version, cost and token metadata. |
| `agent_result_to_dataframe` | Turns the final JSON rows into a DataFrame (one row per action item, stamped with run_id) for the Snowflake sink. |
| `cron_schedule` | Polls the Drive folder every 15 minutes and runs the whole chain; a tick is skipped while the previous run is still going. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: `<MEETINGS_TRANSCRIPTS_FOLDER_ID>` (you left it blank; the Drive component takes a folder ID, not the path Meetings/Transcripts) and the Snowflake `warehouse: COMPUTE_WH`.
- The registry has no Drive-arrival sensor, so this polls every 15 minutes. 'New' means a transcript with no ACTION_ITEMS row yet. Transcripts with no action items get a `no_action_items` row so they aren't reprocessed. At most 5 new transcripts are handled per tick.
- Run once before the first tick: `CREATE TABLE IF NOT EXISTS ANALYTICS.MEETINGS.ACTION_ITEMS (doc_id STRING, kind STRING, owner STRING, due_date STRING, description STRING, jira_key STRING, assigned STRING, run_id STRING, partition_key STRING, materialized_at TIMESTAMP, asset_key STRING)`. Otherwise the anti-join query fails on the first tick.
- I wrote the agentic_pipeline `source` fields (`kind: upstream_asset`, `asset_key`) and the step arguments (`max_iterations`, `output_schema`, `inputs`) without a schema to check them against. Run `dg check defs` and the `agentic_pipeline_authoring_tools` `validate_pipeline` tool before the first live run. Setting `mode: extract` on agent_result_to_dataframe against the `{rows: [...]}` output also needs a quick check.
- Auth: SNOWFLAKE_SQLALCHEMY_URL is the SQLAlchemy URL used by the anti-join query. Atlassian MCP needs an org admin to enable token-based MCP auth. The agent is limited to project OPS and checks for an existing issue with label `transcript-<doc_id>` before creating one. Env vars must also be set in Dagster+ if you deploy.
- Cut for brevity: Slack failure alerts (add failure_alert_sensor if wanted) and any human approval step, since you didn't ask for one. Cost, tokens and prompt version/hash appear as `agentic_step_*` and `agentic_prompt_version` metadata on each pipeline asset, with a $2/run budget cap.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_meeting_notes_to_tasks_demo.sh -o setup_dcc_meeting_notes_to_tasks_demo.sh
bash setup_dcc_meeting_notes_to_tasks_demo.sh            # or: bash setup_dcc_meeting_notes_to_tasks_demo.sh my_project_name
cd meeting_notes_to_tasks && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Snowflake Resource |  |
| `SNOWFLAKE_USER` | Snowflake Resource |  |
| `SNOWFLAKE_PASSWORD` | Snowflake Resource | yes |
| `GOOGLE_DRIVE_CREDENTIALS` | Google Drive Documents | yes |
| `SNOWFLAKE_SQLALCHEMY_URL` | Database Query | yes |
| `ATLASSIAN_EMAIL` | Atlassian MCP Server |  |
| `ATLASSIAN_API_TOKEN` | Atlassian MCP Server | yes |
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Snowflake Resource** (`snowflake_resource`)

```yaml
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  database: ANALYTICS
  schema_name: MEETINGS
  warehouse: COMPUTE_WH
```

**Google Drive Documents** (`google_drive_documents`)

```yaml
type: dagster_community_components.GoogleDriveDocumentsComponent
attributes:
  asset_name: meeting_transcripts
  drive_folder_id: "<MEETINGS_TRANSCRIPTS_FOLDER_ID>"
  credentials_env_var: GOOGLE_DRIVE_CREDENTIALS
  group_name: meeting_actions
  retry_policy_max_retries: 2
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: transcripts_to_snowflake
  upstream_asset_key: meeting_transcripts
  resource_key: snowflake_resource
  table: TRANSCRIPTS
  if_exists: upsert
  upsert_key_columns: [doc_id]
  group_name: meeting_actions
```

**Database Query** (`database_query`)

```yaml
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
```

**Atlassian MCP Server** (`atlassian_mcp_server`)

```yaml
type: dagster_community_components.AtlassianMcpServerComponent
attributes:
  resource_key: atlassian_mcp
  auth_mode: personal_api_token
  atlassian_email_env_var: ATLASSIAN_EMAIL
  atlassian_api_token_env_var: ATLASSIAN_API_TOKEN
  max_requests_per_second: 3
  instructions: "Jira project OPS only. Never delete, transition or edit existing issues."
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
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
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: action_items_table
  upstream_asset_key: meeting_actions_jira_results
  mode: extract
  group_name: meeting_actions
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: action_items_to_snowflake
  upstream_asset_key: action_items_table
  resource_key: snowflake_resource
  table: ACTION_ITEMS
  if_exists: append
  merge_schema: true
  group_name: meeting_actions
```

**CronSchedule** (`cron_schedule`)

```yaml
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
```

</details>

## How it was tested

- Agent time: 131s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 111s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
