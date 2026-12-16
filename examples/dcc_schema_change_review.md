# Schema-change review: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Medium (prompt 12 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_schema_change_review_demo.sh`](./setup_dcc_schema_change_review_demo.sh)  
**Components:** `database_query`, `detect_changes`, `dagster_instance_tools`, `agentic_pipeline`, `slack_approval_gate`, `dataframe_to_table`, `event_automation`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Detect schema changes in Snowflake RAW tables (added, removed or retyped columns). When one is found, use the Dagster asset graph to list every downstream asset and asset check affected. Have an LLM summarize the likely impact and risk level. If risk is medium or high, pause downstream materializations for human approval: approve continues, reject blocks them and opens a Jira ticket in DATA.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

The plan snapshots RAW column metadata from Snowflake, diffs it against the last approved snapshot, and has Claude list downstream assets and checks using Dagster lineage tools. Medium or high risk goes to a Slack approval: approve runs the downstream refresh, reject opens a DATA Jira ticket through an Atlassian automation webhook. The whole plan is untested, and several agentic_pipeline step fields are guesses (listed in the assumptions).

| Component | Why |
|---|---|
| `database_query` | Reads current RAW column metadata from Snowflake INFORMATION_SCHEMA, and separately the last approved snapshot table. |
| `detect_changes` | Diffs current vs prior snapshot on (table, column) and compares data_type: inserts are added columns, deletes are removed, updates are retyped. |
| `dagster_instance_tools` | Read-only asset_lineage and asset_status tools over the Dagster instance so the LLM lists real downstream assets and checks instead of guessing. |
| `agentic_pipeline` | A tool_use_loop finds downstream assets and checks, then an extract step returns structured impact and risk. Prompt version, model, tokens and cost land as asset metadata automatically. |
| `slack_approval_gate` | Posts the impact report to Slack. On a reaction decision it launches the snapshot refresh tagged approved=true/false, which Event Automation reads, so approve and reject can take different paths. |
| `dataframe_to_table` | Writes the current RAW column list to the snapshot table once a decision is made, so the same change is not re-flagged next run. |
| `event_automation` | Routes by risk and by gate outcome: medium/high posts the Slack gate, low refreshes downstream, approved refreshes downstream, rejected calls a Jira webhook for DATA. |
| `cron_schedule` | Runs the detection and impact assessment hourly. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Verify before running: the agentic_pipeline step fields (tool_use_loop, extract, `source: {kind: upstream_asset, asset_key}`) come from the README, not a full op schema. Run `validate_pipeline` from agentic_pipeline_authoring_tools. Also check that `risk_level` surfaces as metadata on `schema_impact_risk`, which the metadata_match triggers read.
- Placeholders to replace: ANALYTICS (database), Slack channel and approver IDs, and `downstream_asset_a`/`downstream_asset_b` (list your real downstream asset keys in the three materialize actions).
- Lineage depth: Dagster Instance Tools has no `definitions_module` set because that needs your own code. Add `definitions_module: <your_package>.definitions:defs` so asset_lineage returns downstream assets and checks. Without it lineage falls back to event-log-only answers.
- Env vars: SNOWFLAKE_URL (SQLAlchemy URL), ANTHROPIC_API_KEY, SLACK_BOT_TOKEN, SLACK_WEBHOOK_URL, JIRA_DATA_WEBHOOK_URL. The last is the incoming-webhook URL of an Atlassian Automation rule that creates the issue in project DATA.
- Downstream 'pause' works by not auto-materializing: those assets only run when approved or low-risk automation requests them, so exclude them from other schedules. Reject launches nothing downstream.
- Bootstrap: create and seed ANALYTICS.META.RAW_SCHEMA_SNAPSHOT once. The snapshot refreshes after any gate decision, including a reject, so a rejected change is ticketed once and not re-flagged. The bot polls Slack reactions, so no public URL is needed. Invite it to the channel. The schedule is hourly. Prompt version, tokens and cost are emitted by agentic_pipeline as metadata.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_schema_change_review_demo.sh -o setup_dcc_schema_change_review_demo.sh
bash setup_dcc_schema_change_review_demo.sh            # or: bash setup_dcc_schema_change_review_demo.sh my_project_name
cd schema_change_review && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_URL` | Database Query | yes |
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |
| `JIRA_DATA_WEBHOOK_URL` | Event Automation | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Database Query** (`database_query`)

```yaml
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
```

**Detect Changes** (`detect_changes`)

```yaml
type: dagster_community_components.DetectChangesComponent
attributes:
  asset_name: raw_schema_changes
  upstream_asset_key: raw_schema_current
  upstream_prior_key: raw_schema_prior
  business_key_columns: [table_name, column_name]
  compare_columns: [data_type]
  group_name: schema_watch
```

**Dagster Instance Tools** (`dagster_instance_tools`)

```yaml
type: dagster_community_components.DagsterInstanceToolsComponent
attributes:
  resource_key: dagster_instance_tools
  mcp_server_resource_key: dagster_instance_tools_mcp
  allow: [asset_lineage, asset_status]
  mcp_extra_env_vars: [DAGSTER_CLOUD_AGENT_LABEL]
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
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
```

**Slack Approval Gate** (`slack_approval_gate`)

```yaml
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
```

**DataFrame to Table** (`dataframe_to_table`)

```yaml
type: dagster_community_components.DataframeToTableComponent
attributes:
  asset_name: raw_schema_snapshot_write
  upstream_asset_key: raw_schema_current
  database_url_env_var: SNOWFLAKE_URL
  table: RAW_SCHEMA_SNAPSHOT
  if_exists: replace
  group_name: schema_watch
```

**Event Automation** (`event_automation`)

```yaml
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
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: raw_schema_watch_hourly
  cron_expression: '0 * * * *'
  default_status: RUNNING
  asset_keys: [raw_schema_current, raw_schema_prior, raw_schema_changes, schema_impact_impact, schema_impact_risk]
```

</details>

## How it was tested

- Agent time: 132s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 83s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
