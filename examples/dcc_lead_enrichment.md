# Lead enrichment: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Easy (prompt 2 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_lead_enrichment_demo.sh`](./setup_dcc_lead_enrichment_demo.sh)  
**Components:** `salesforce_resource`, `salesforce_record_sensor`, `salesforce_ingestion`, `tavily_tool_server`, `agentic_pipeline`, `slack_approval_gate`, `agent_result_to_dataframe`, `salesforce_record_upsert`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build a pipeline triggered when new leads appear in Salesforce. For each lead, call the Clearbit API (or a web search tool) to get company size, industry and website. Have an LLM write a one-paragraph account summary and a fit score from 1 to 5 based on: B2B SaaS, 200 to 5,000 employees, uses Snowflake or Databricks. Write summary and fit score back to custom Salesforce fields. Skip leads already enriched in the last 30 days.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

A Salesforce sensor finds un-enriched leads, and a Salesforce Ingestion asset pulls their rows. An Agentic Pipeline researches them with Tavily web search and has Claude write the summary and 1–5 fit score. A Slack approval gate then holds the batch before Salesforce Record Upsert writes it back to custom fields. The component names are real, but I wrote the pipeline step fields from the README without checking them against the per-op schema. Run `dg check defs` and adjust. The scaffold script is untested.

| Component | Why |
|---|---|
| `salesforce_resource` | One shared credential for the sensor, the lead read and the write-back. |
| `salesforce_record_sensor` | Fires when new or updated Leads appear. The SOQL filter skips leads enriched in the last 30 days. |
| `salesforce_ingestion` | Reads the matching lead rows (company, website, email) into a DataFrame for the agent. No destination is set, so it returns a DataFrame. |
| `tavily_tool_server` | Web search tool for company size, industry and website. Clearbit is not in the catalog, so Tavily stands in for it. |
| `agentic_pipeline` | Research with tools, structured scoring, then a human approval gate. Prompt version, cost, tokens and model go on each asset as metadata automatically. |
| `slack_approval_gate` | The human-in-the-loop step. Approvers react in Slack to release the parked pipeline, no public webhook needed. |
| `agent_result_to_dataframe` | Turns the approved JSON lead list into rows, one per lead, for the Salesforce write-back. |
| `salesforce_record_upsert` | Writes summary and fit score back to custom Lead fields and stamps Enriched_At__c, which drives the 30-day skip. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Clearbit has no registry component and is now HubSpot-owned, so Tavily web search replaces it. For Clearbit itself, add an http_resource-based tool server.
- Batch design: each sensor tick enriches up to 25 leads in one run, and one Slack approval covers the batch. Per-lead approval would need dynamic partitions.
- I wrote tool_use_loop, extract and approve step fields (mcp_servers, output_schema, approval_dir, mode: park) from the README, not the per-op schema. Validate with `dg check defs`, or with agentic_pipeline_authoring_tools.
- Prompt version, model, tokens and cost are emitted automatically as asset metadata (agentic_prompt_version, agentic_step_cost_usd, agentic_step_tokens). The `version: v1` on each step is the prompt version, so bump it when you edit a prompt.
- Replace placeholders: S3 bucket in approval_dir, Slack channel ID and approver user IDs, and the sensor's asset_keys. The sensor lists the whole chain. Adjust the keys to match the generated asset names, and map `enriched_at` in the DataFrame (the LLM won't set it).
- Skip-if-enriched-in-30-days uses Enriched_At__c in both the sensor's soql_filter and the ingestion's where_clause. Salesforce Record Upsert needs a field marked External ID. I used Id, and it may need a dedicated External ID field.
- Use S3 (or another fsspec URL) for approval_dir. A local path won't work on Serverless. Add a Snowflake audit copy of enrichments with dataframe_to_snowflake if you want one. Slack alerts on failure can use failure_alert_sensor.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_lead_enrichment_demo.sh -o setup_dcc_lead_enrichment_demo.sh
bash setup_dcc_lead_enrichment_demo.sh            # or: bash setup_dcc_lead_enrichment_demo.sh my_project_name
cd lead_enrichment && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SF_CONSUMER_KEY` | Salesforce Resource | yes |
| `SF_CONSUMER_SECRET` | Salesforce Resource | yes |
| `SF_PASSWORD` | Salesforce Resource | yes |
| `SF_SECURITY_TOKEN` | Salesforce Resource | yes |
| `SF_USERNAME` | Salesforce Resource |  |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Salesforce Resource** (`salesforce_resource`)

```yaml
type: dagster_community_components.SalesforceResourceComponent
attributes:
  resource_key: salesforce
  auth_mode: password
  username: '{{ env.SF_USERNAME }}'
  consumer_key_env_var: SF_CONSUMER_KEY
  consumer_secret_env_var: SF_CONSUMER_SECRET
  password_env_var: SF_PASSWORD
  security_token_env_var: SF_SECURITY_TOKEN
```

**SalesforceRecordSensor** (`salesforce_record_sensor`)

```yaml
type: dagster_community_components.SalesforceRecordSensorComponent
attributes:
  sensor_name: new_lead_sensor
  sobject: Lead
  fields: [Id, Name, LastModifiedDate]
  soql_filter: "IsConverted = false AND (Enriched_At__c = null OR Enriched_At__c < LAST_N_DAYS:30)"
  resource_key: salesforce
  asset_keys: [sf_new_leads, lead_enrichment_enrich_summary, lead_enrichment_enrich_scored, lead_enrichment_approved, enriched_leads_df, sf_lead_writeback]
  minimum_interval_seconds: 300
  default_status: running
```

**Salesforce Ingestion** (`salesforce_ingestion`)

```yaml
type: dagster_community_components.SalesforceIngestionComponent
attributes:
  asset_name: sf_new_leads
  resource_key: salesforce
  sf_objects: [Lead]
  where_clause: "IsConverted = false AND (Enriched_At__c = null OR Enriched_At__c < LAST_N_DAYS:30)"
  max_rows_per_resource: 25
  group_name: lead_enrichment
```

**Tavily Tool Server** (`tavily_tool_server`)

```yaml
type: dagster_community_components.TavilyToolServerComponent
attributes:
  resource_key: tavily_tools
  mcp_server_resource_key: tavily_mcp
  max_results: 5
  max_calls_per_server: 60
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: lead_enrichment
  group_name: lead_enrichment
  per_step_ops: true
  source: {kind: upstream_asset, asset_key: sf_new_leads}
  policy:
    budget: {max_cost_usd: 2.0, max_llm_calls: 150}
    env: {allow: [ANTHROPIC_API_KEY, TAVILY_API_KEY]}
  steps:
    - id: enrich_summary
      op: tool_use_loop
      version: v1
      model: anthropic/claude-sonnet-5-5
      max_tokens: 4000
      mcp_servers: [{server_resource_key: tavily_mcp}]
      prompt_template: |
        For each lead below, use web search to find company employee count, industry, website and whether they use Snowflake or Databricks. Then write a one-paragraph account summary per lead. Never invent facts; say 'unknown'.
        {text}
    - id: enrich_scored
      op: extract
      version: v1
      strict: false
      model: anthropic/claude-sonnet-5-5
      max_tokens: 8000
      source: enrich_summary
      prompt_template: |
        Score each lead 1-5 fit: B2B SaaS, 200-5000 employees, uses Snowflake or Databricks (5 = all three). Return Id, summary, fit_score, employees, industry, website.
        {text}
      output_schema:
        type: object
        properties:
          leads:
            type: array
            items:
              type: object
              properties:
                Id: {type: string}
                summary: {type: string}
                fit_score: {type: integer}
                employees: {type: string}
                industry: {type: string}
                website: {type: string}
    - id: approved
      op: approve
      source: enrich_scored
      approval_dir: s3://my-bucket/lead-approvals
      key: lead-enrichment-batch
      summary: "Approve writing enrichment to Salesforce leads"
      mode: park
  outputs:
    assets: [enrich_summary, enrich_scored, approved]
```

**Slack Approval Gate** (`slack_approval_gate`)

```yaml
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: lead_enrichment_gate
  target: agentic_pipeline
  approval_dir: s3://my-bucket/lead-approvals
  slack_channel: C0123ABCDEF
  approver_allowlist: [U0123ABCDEF]
  required_approvers: 1
  timeout_hours: 24
  on_timeout: reject
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: enriched_leads_df
  upstream_asset_key: lead_enrichment_approved
  mode: extract
  on_parse_error: keep_raw
```

**Salesforce Record Upsert** (`salesforce_record_upsert`)

```yaml
type: dagster_community_components.SalesforceRecordUpsertComponent
attributes:
  asset_name: sf_lead_writeback
  upstream_asset_key: enriched_leads_df
  resource_key: salesforce
  sobject: Lead
  external_id_field: Id
  fields_map:
    Id: Id
    summary: Account_Summary__c
    fit_score: Fit_Score__c
    enriched_at: Enriched_At__c
  group_name: lead_enrichment
```

</details>

## How it was tested

- Agent time: 58s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 103s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
