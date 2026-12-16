# Ticket triage: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Easy (prompt 1 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_ticket_triage_demo.sh`](./setup_dcc_ticket_triage_demo.sh)  
**Components:** `zendesk_ingestion`, `agentic_pipeline`, `slack_approval_gate`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `dataframe_to_http`, `sql_check`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build a Dagster pipeline that pulls new Zendesk tickets every 10 minutes. For each ticket, use an LLM to classify it into one of: billing, bug, how-to, account, other, with a confidence score from 0 to 1. Draft a reply for each ticket. If confidence is below 0.7 or the category is billing, pause for human approval before the reply is posted back to Zendesk. Store every ticket, its category, confidence, draft and final reply in Snowflake table support.ticket_triage. Add an asset check that fails if more than 20% of tickets in a run fall below 0.7 confidence.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

Every 10 minutes the pipeline pulls Zendesk tickets, then one LLM step classifies each ticket, scores confidence and drafts a reply. Low-confidence and billing drafts pause at a Slack approval gate. Replies post back to Zendesk, everything lands in `support.ticket_triage` (Snowflake), and a SQL check fails any run where more than 20% of tickets are under 0.7 confidence. I haven't validated the `agentic_pipeline` step fields or the shaping of the Zendesk reply body. Check the pipeline with `agentic_pipeline_authoring_tools` `validate_pipeline`, and treat the shell script as untested.

| Component | Why |
|---|---|
| `zendesk_ingestion` | Pulls tickets via dlt's verified Zendesk source into a DataFrame; token stays in an env var. |
| `agentic_pipeline` | One extract step classifies, scores and drafts; an approve step parks the run for human sign-off. Prompt version, model, tokens and cost are logged as asset metadata. |
| `slack_approval_gate` | Posts parked approvals to Slack; allowlisted approvers react ✅/❌ and the pipeline resumes. No public webhook needed. |
| `agent_result_to_dataframe` | Turns the pipeline's JSON result into one row per ticket for the Snowflake sink. |
| `dataframe_to_snowflake` | Upserts every ticket with category, confidence, draft and final reply into support.ticket_triage, keyed on ticket_id. |
| `dataframe_to_http` | Posts each approved or auto-approved reply back to Zendesk, one PUT per ticket. |
| `sql_check` | Asset check that fails when more than 20% of tickets in the latest run have confidence below 0.7. |
| `cron_schedule` | Runs the whole chain every 10 minutes. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: Slack channel ID `C0123ABCDEF`, approver/escalation user IDs, S3 `approval_dir` (a shared path, so it works on Serverless), Snowflake database `ANALYTICS`, warehouse and role.
- Unverified: the `agentic_pipeline` step fields (the `upstream_asset` source key names, `extract`/`approve` options). Run `validate_pipeline` from `agentic_pipeline_authoring_tools` before the first run.
- Approval is one gate per run. The run parks if any ticket has needs_review=yes; the Slack message lists those tickets, and approving or rejecting applies to the batch. A per-ticket gate would need dynamic partitions keyed by ticket id.
- Zendesk comment bodies need `{"ticket":{"comment":{...}}}`. The `zendesk_reply_post` snippet doesn't shape that yet, so add a `formula`/transform step first and only pass approved or confident rows.
- Dedup uses the Snowflake upsert on ticket_id and a 200-ticket cap per run. Persist a cursor or filter out ticket_ids already in `support.ticket_triage`, or tickets are re-drafted every 10 minutes.
- Prompt version, model, tokens and cost are emitted by `agentic_pipeline` as step metadata (`agentic_prompt_version`, `agentic_step_cost_usd`, `agentic_step_tokens`). The model is `anthropic/claude-sonnet-5-5`.
- Slack alerts and the check use env-var credentials only. The bot polls the channel, so no public URL is needed and it must be invited to the channel.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_ticket_triage_demo.sh -o setup_dcc_ticket_triage_demo.sh
bash setup_dcc_ticket_triage_demo.sh            # or: bash setup_dcc_ticket_triage_demo.sh my_project_name
cd ticket_triage && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `ZENDESK_API_TOKEN` | Zendesk Ingestion | yes |
| `ZENDESK_SUBDOMAIN` | Zendesk Ingestion |  |
| `ZENDESK_EMAIL` | Zendesk Ingestion |  |
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |
| `ZENDESK_BASIC_USER` | DataFrame to HTTP |  |
| `SNOWFLAKE_SQLALCHEMY_URL` | SQL Check | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Zendesk Ingestion** (`zendesk_ingestion`)

```yaml
type: dagster_community_components.ZendeskIngestionComponent
attributes:
  asset_name: zendesk_tickets
  subdomain: '{{ env.ZENDESK_SUBDOMAIN }}'
  email: '{{ env.ZENDESK_EMAIL }}'
  api_token_env_var: ZENDESK_API_TOKEN
  resources: [tickets]
  max_rows_per_resource: 200
  group_name: support_triage
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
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
```

**Slack Approval Gate** (`slack_approval_gate`)

```yaml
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
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: ticket_triage_rows
  upstream_asset_key: support_triage
  mode: extract
  on_parse_error: keep_raw
  group_name: support_triage
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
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
```

**DataFrame to HTTP** (`dataframe_to_http`)

```yaml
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
```

**SQL Check** (`sql_check`)

```yaml
type: dagster_community_components.SqlCheckComponent
attributes:
  asset_key: ticket_triage
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
  sql: |
    SELECT COALESCE(AVG(IFF(confidence < 0.7, 1, 0)), 0) <= 0.20 AS low_confidence_share_ok
    FROM SUPPORT.TICKET_TRIAGE
    WHERE run_id = (SELECT run_id FROM SUPPORT.TICKET_TRIAGE ORDER BY materialized_at DESC LIMIT 1)
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: zendesk_triage_every_10m
  cron_expression: '*/10 * * * *'
  asset_keys: [zendesk_tickets, support_triage, support_human_review, ticket_triage_rows, ticket_triage, zendesk_reply_post]
  if_running: skip
  default_status: RUNNING
```

</details>

## How it was tested

- Agent time: 72s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 102s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
