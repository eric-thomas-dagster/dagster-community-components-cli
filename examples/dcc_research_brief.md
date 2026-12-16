# Multi-source research brief: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Medium (prompt 13 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_research_brief_demo.sh`](./setup_dcc_research_brief_demo.sh)  
**Components:** `sql_monitor`, `asset_job`, `salesforce_ingestion`, `neo4j_reader`, `database_query`, `tavily_ingestion`, `dataframe_join`, `dataframe_union`, `agentic_pipeline`, `hitl_site_gate`, `human_approval_gate`, `agent_result_to_dataframe`, `smtp_send_asset`, `static_site`, `static_site_publish`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Given a company name submitted through a form (Snowflake table sales.brief_requests), build a research brief: run web searches for recent news and funding, pull open opportunities and past activity from Salesforce, and query our Neo4j knowledge graph for relationships to existing customers and partners. Have an LLM write a one-page brief with sources for every claim. Pause for human review so the requester can edit, then email the approved brief to them.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Which columns in sales.brief_requests hold the request id, company name, requester email, and a created/updated timestamp? → **request_id, company_name, requester_email, created_at**
- How is the Neo4j graph modelled (labels and relationship types for companies, customers, partners)? → **(:Organization {name})-[r]-(:Organization {type: 'customer'|'partner'})**
- How should the human review step work? → **Review web page with edit (HITL Site Gate + Vercel + Postgres)**
- Which LLM provider and model should write the brief? → **Anthropic claude-sonnet-5-5**
- Which Snowflake database/schema should hold the landed Salesforce and Tavily data, and which env var holds the Snowflake SQLAlchemy URL? → **ANALYTICS.BRIEFS, env var SNOWFLAKE_URL**
- Which SMTP provider and sender address should send the approved brief? → **SMTP_HOST / SMTP_USER / SMTP_PASSWORD env vars, sender briefs@yourcompany.com**

## What the agent built

Each new row in sales.brief_requests becomes a dynamic partition. For that partition the pipeline gathers Tavily news and funding results, open Salesforce opportunities and past activity from Snowflake, and Neo4j customer/partner relationships. Claude drafts a cited brief, the requester edits and approves it on a Vercel review page, and the approved brief is emailed to them. The agentic pipeline records prompt version, model, tokens and cost as asset metadata. Salesforce and Neo4j refreshes are not scheduled in this set.

| Component | Why |
|---|---|
| `sql_monitor` | Watches sales.brief_requests and registers each new request_id as a dynamic partition, launching one pipeline run per request. |
| `asset_job` | Defines the partitioned job the sensor launches for each request, covering evidence gathering, drafting and review posting. |
| `salesforce_ingestion` | One component lands Account, Opportunity and Task incrementally into ANALYTICS.BRIEFS in Snowflake through dlt, with no separate sink. |
| `neo4j_reader` | Reads Organization relationships to customer and partner nodes from the knowledge graph. |
| `database_query` | Reads the request row and builds the per-request Salesforce evidence by joining the landed tables to the request's company name. |
| `tavily_ingestion` | Runs web searches per request for recent news and funding, returning rows that carry request_id for joining and citation. |
| `dataframe_join` | Matches graph relationships to the request by company name, and later attaches the requester's email to the approved brief. |
| `dataframe_union` | Stacks web, Salesforce and graph evidence into one table where each row has a source_type and a url or source_ref to cite. |
| `agentic_pipeline` | One LLM step writes the cited one-page brief; prompt version, model, tokens and cost are emitted as asset metadata automatically. |
| `hitl_site_gate` | Files the draft on a Vercel review page where the requester edits and approves, then writes the approval token and re-runs the gate and email. |
| `human_approval_gate` | Passes the brief downstream only with an approval token, substituting the reviewer's edited text. |
| `agent_result_to_dataframe` | Turns the approved brief dict into a DataFrame row stamped with the partition key so it can join back to the requester. |
| `smtp_send_asset` | Emails the approved brief to the requester via SMTP using env-var credentials. |
| `static_site` | Builds the hitl review-queue site (approve, reject, edit, audit trail) that reads the Postgres table hitl_site_gate writes. |
| `static_site_publish` | Hosts the review site on Vercel with company sign-in and passes the Postgres URL to the page's functions. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- `brief_review_posted` is the asset HITL Site Gate emits for `asset_name: brief_review`. The approval gate has no `deps` on it because the gate only runs after a decision, when the watcher re-runs it.
- Not verified: the agentic_pipeline `source: {kind: upstream_asset, asset_key: ...}` field names and the approval-gate behaviour on a reject token. Run `dg check defs` or `validate_pipeline`, and test a rejection, because the email asset must not send after a reject.
- Components are sequenced by dynamic partitions keyed by request_id. SNOWFLAKE_URL must be a Snowflake URL for database ANALYTICS that also resolves `sales.brief_requests`. It is shared by dlt, SQLAlchemy and the sensor.
- The Neo4j query is unfiltered and is joined to the request on exact company_name. Salesforce matching uses a case-insensitive Account.name. Fuzzy matching and a per-company Cypher filter are not included.
- The Salesforce and Neo4j refresh schedule was cut to stay within the component limit. Add a `cron_schedule` over sf_raw_account, sf_raw_opportunity, sf_raw_task and graph_relationships, e.g. every 4h, and materialize them once before the first request. A Slack failure alert (`failure_alert_sensor`) was also left out.
- Placeholders to replace: yourcompany.com, the S3 bucket `brief-approvals` (default AWS credential chain), the Vercel project name, and the SMTP provider behind SMTP_HOST/SMTP_USER/SMTP_PASSWORD. The approved text is emailed as plain-text markdown.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_research_brief_demo.sh -o setup_dcc_research_brief_demo.sh
bash setup_dcc_research_brief_demo.sh            # or: bash setup_dcc_research_brief_demo.sh my_project_name
cd research_brief && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_URL` | SQL Monitor | yes |
| `SALESFORCE_PASSWORD` | Salesforce Ingestion | yes |
| `SALESFORCE_SECURITY_TOKEN` | Salesforce Ingestion | yes |
| `SALESFORCE_USERNAME` | Salesforce Ingestion |  |
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |
| `SMTP_HOST` | Smtp Send Asset |  |
| `SMTP_USER` | Smtp Send Asset |  |
| `SMTP_PASSWORD` | Smtp Send Asset | yes |
| `HITL_DATABASE_URL` | Static Site | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**SQL Monitor** (`sql_monitor`)

```yaml
type: dagster_community_components.SQLMonitorSensorComponent
attributes:
  sensor_name: brief_requests_monitor
  connection_string_env_var: SNOWFLAKE_URL
  table_name: sales.brief_requests
  watermark_column: created_at
  id_column: request_id
  job_name: brief_request_job
  partition_mode: dynamic_partition
  dynamic_partitions_name: brief_requests
  batch_size: 20
  minimum_interval_seconds: 60
  default_status: running
```

**AssetJob** (`asset_job`)

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: brief_request_job
  asset_keys:
    - brief_request
    - web_news
    - web_funding
    - sf_open_opportunities
    - sf_past_activity
    - graph_for_request
    - brief_evidence
    - brief_draft
    - brief_review_posted
```

**Salesforce Ingestion** (`salesforce_ingestion`)

```yaml
type: dagster_community_components.SalesforceIngestionComponent
attributes:
  asset_name: sf_raw
  username: '{{ env.SALESFORCE_USERNAME }}'
  password_env_var: SALESFORCE_PASSWORD
  security_token_env_var: SALESFORCE_SECURITY_TOKEN
  sf_objects: [Account, Opportunity, Task]
  asset_shape: multi_asset
  incremental_field: SystemModstamp
  destination: snowflake
  dataset_name: BRIEFS
  destination_credentials_env_var: SNOWFLAKE_URL
  persist_only: true
  group_name: salesforce
```

**Neo4j Reader** (`neo4j_reader`)

```yaml
type: dagster_community_components.Neo4jReaderComponent
attributes:
  asset_name: graph_relationships
  query: |
    MATCH (c:Organization)-[r]-(o:Organization)
    WHERE o.type IN ['customer', 'partner']
    RETURN c.name AS company_name,
           'neo4j_relationship' AS source_type,
           'Neo4j/' + c.name + '-' + type(r) + '-' + o.name AS source_ref,
           type(r) AS relationship,
           o.name AS related_org,
           o.type AS related_type
  group_name: graph
```

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: brief_request
  database_url_env_var: SNOWFLAKE_URL
  query: |
    SELECT TO_VARCHAR(request_id) AS request_id, company_name, requester_email, created_at
    FROM sales.brief_requests
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  partition_static_column: request_id
  group_name: brief_evidence
---
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: sf_open_opportunities
  database_url_env_var: SNOWFLAKE_URL
  deps: [sf_raw_account, sf_raw_opportunity]
  query: |
    SELECT TO_VARCHAR(r.request_id) AS request_id, r.company_name,
           'salesforce_opportunity' AS source_type,
           'SF/Opportunity/' || o.id AS source_ref,
           o.name AS title, o.stage_name, o.amount, o.close_date, o.last_modified_date
    FROM sales.brief_requests r
    JOIN ANALYTICS.BRIEFS.account a ON LOWER(TRIM(a.name)) = LOWER(TRIM(r.company_name))
    JOIN ANALYTICS.BRIEFS.opportunity o ON o.account_id = a.id
    WHERE o.is_closed = FALSE
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  partition_static_column: request_id
  group_name: brief_evidence
---
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: sf_past_activity
  database_url_env_var: SNOWFLAKE_URL
  deps: [sf_raw_account, sf_raw_task]
  query: |
    SELECT TO_VARCHAR(r.request_id) AS request_id, r.company_name,
           'salesforce_task' AS source_type,
           'SF/Task/' || t.id AS source_ref,
           t.subject AS title, t.status, t.activity_date, t.description
    FROM sales.brief_requests r
    JOIN ANALYTICS.BRIEFS.account a ON LOWER(TRIM(a.name)) = LOWER(TRIM(r.company_name))
    JOIN ANALYTICS.BRIEFS.task t ON t.account_id = a.id
    QUALIFY ROW_NUMBER() OVER (PARTITION BY r.request_id ORDER BY t.activity_date DESC) <= 25
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  partition_static_column: request_id
  group_name: brief_evidence
```

**Tavily Search Ingestion** (`tavily_ingestion`)

```yaml
type: dagster_community_components.TavilyIngestionComponent
attributes:
  asset_name: web_news
  upstream_asset_key: brief_request
  query_template: '{company_name} company news'
  carry_columns: [request_id, company_name]
  topic: news
  max_results: 5
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  partition_static_column: request_id
  group_name: brief_evidence
---
type: dagster_community_components.TavilyIngestionComponent
attributes:
  asset_name: web_funding
  upstream_asset_key: brief_request
  query_template: '{company_name} funding round investors raised'
  carry_columns: [request_id, company_name]
  topic: finance
  max_results: 5
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  partition_static_column: request_id
  group_name: brief_evidence
```

**DataFrame Join** (`dataframe_join`)

```yaml
type: dagster_community_components.DataframeJoin
attributes:
  asset_name: graph_for_request
  left_asset_key: brief_request
  right_asset_key: graph_relationships
  how: inner
  "on": [company_name]
  keep_only_columns: [request_id, company_name, source_type, source_ref, relationship, related_org, related_type]
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  group_name: brief_evidence
---
type: dagster_community_components.DataframeJoin
attributes:
  asset_name: brief_email_rows
  left_asset_key: brief_request
  right_asset_key: brief_approved_df
  how: inner
  left_on: [request_id]
  right_on: [partition_key]
  keep_only_columns: [request_id, company_name, requester_email, text]
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  group_name: brief_delivery
```

**DataFrame Union** (`dataframe_union`)

```yaml
type: dagster_community_components.DataframeUnion
attributes:
  asset_name: brief_evidence
  upstream_asset_keys: [web_news, web_funding, sf_open_opportunities, sf_past_activity, graph_for_request]
  join: outer
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  group_name: brief_evidence
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: brief
  group_name: brief_writer
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  source:
    kind: upstream_asset
    asset_key: brief_evidence
  steps:
    - id: draft
      op: llm_call
      version: v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      temperature: 0.2
      max_tokens: 4000
      system_prompt: |
        You write one-page company research briefs for a sales team.
        Use ONLY the evidence rows provided. Never invent facts.
        Every factual sentence ends with a citation like [1]. End with a Sources list mapping
        each number to the row's url (web rows) or source_ref (Salesforce / Neo4j rows).
        If a section has no evidence, write 'No evidence found'.
        Sections: Snapshot, Recent news, Funding, Open Salesforce opportunities, Past activity,
        Relationships to our customers and partners, Open questions. Max 450 words, markdown.
      prompt_template: |
        Request {partition_key}. Evidence rows (columns vary by source_type):
        {text}

        Write the brief.
  outputs:
    assets: [draft]
```

**HITL Site Gate** (`hitl_site_gate`)

```yaml
type: dagster_community_components.HitlSiteGateComponent
attributes:
  asset_name: brief_review
  target: human_approval_gate
  upstream_asset_key: brief_draft
  approval_dir: s3://brief-approvals/approvals
  title: 'Review brief: {partition_key}'
  question: Edit the brief if needed, then approve to email it to the requester.
  allow_edit: true
  required_approvers: 1
  timeout_hours: 72
  on_timeout: reject
  rerun_asset_key: [brief_approved, brief_approved_df, brief_email_rows, brief_email]
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  group_name: brief_review
```

**Human Approval Gate** (`human_approval_gate`)

```yaml
type: dagster_community_components.HumanApprovalGateComponent
attributes:
  asset_name: brief_approved
  upstream_asset_key: brief_draft
  approval_dir: s3://brief-approvals/approvals
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  group_name: brief_review
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: brief_approved_df
  upstream_asset_key: brief_approved
  mode: one_row
  include_columns: [text]
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  group_name: brief_delivery
```

**Smtp Send Asset** (`smtp_send_asset`)

```yaml
type: dagster_community_components.SmtpSendAssetComponent
attributes:
  asset_name: brief_email
  upstream_asset_key: brief_email_rows
  host_env_var: SMTP_HOST
  port: 587
  use_starttls: true
  username_env_var: SMTP_USER
  password_env_var: SMTP_PASSWORD
  sender: briefs@yourcompany.com
  mode: per_row
  to_template: '{requester_email}'
  subject_template: 'Research brief: {company_name}'
  body_template: '{text}'
  max_send: 1
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  group_name: brief_delivery
```

**Static Site** (`static_site`)

```yaml
type: dagster_community_components.StaticSiteComponent
attributes:
  asset_name: brief_review_site
  site_type: hitl
  output_dir: site/brief_review
  site_title: Brief review
  hitl:
    db_url_env_var: HITL_DATABASE_URL
    sources: [brief_review]
    reviewers: ['@yourcompany.com']
  group_name: brief_review
```

**Static Site Publish** (`static_site_publish`)

```yaml
type: dagster_community_components.StaticSitePublishComponent
attributes:
  asset_name: brief_review_publish
  upstream_asset_key: brief_review_site
  target: vercel
  vercel_project: brief-review
  vercel_env:
    HITL_DATABASE_URL: HITL_DATABASE_URL
  vercel_signin:
    allowed_email_domains: [yourcompany.com]
  vercel_protection: 'off'
  group_name: brief_review
```

</details>

## How it was tested

- Agent time: 232s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 92s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
