#!/usr/bin/env bash
# Example "dcc_research_brief" from dagster-community-components-cli/examples/dcc_research_brief.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Given a company name submitted through a form (Snowflake table sales.brief_requests), build a
# research brief: run web searches for recent news and funding, pull open opportunities and past
# activity from Salesforce, and query our Neo4j knowledge graph for relationships to existing
# customers and partners. Have an LLM write a one-page brief with sources for every claim. Pause
# for human review so the requester can edit, then email the approved brief to them.
#
# Each new row in sales.brief_requests becomes a dynamic partition. For that partition the
# pipeline gathers Tavily news and funding results, open Salesforce opportunities and past
# activity from Snowflake, and Neo4j customer/partner relationships. Claude drafts a cited brief,
# the requester edits and approves it on a Vercel review page, and the approved brief is emailed
# to them. The agentic pipeline records prompt version, model, tokens and cost as asset metadata.
# Salesforce and Neo4j refreshes are not scheduled in this set.
#
# Before the first run, check these assumptions:
# - `brief_review_posted` is the asset HITL Site Gate emits for `asset_name: brief_review`. The
# approval gate has no `deps` on it because the gate only runs after a decision, when the watcher
# re-runs it.
# - Not verified: the agentic_pipeline `source: {kind: upstream_asset, asset_key: ...}` field
# names and the approval-gate behaviour on a reject token. Run `dg check defs` or
# `validate_pipeline`, and test a rejection, because the email asset must not send after a reject.
# - Components are sequenced by dynamic partitions keyed by request_id. SNOWFLAKE_URL must be a
# Snowflake URL for database ANALYTICS that also resolves `sales.brief_requests`. It is shared by
# dlt, SQLAlchemy and the sensor.
# - The Neo4j query is unfiltered and is joined to the request on exact company_name. Salesforce
# matching uses a case-insensitive Account.name. Fuzzy matching and a per-company Cypher filter
# are not included.
# - The Salesforce and Neo4j refresh schedule was cut to stay within the component limit. Add a
# `cron_schedule` over sf_raw_account, sf_raw_opportunity, sf_raw_task and graph_relationships,
# e.g. every 4h, and materialize them once before the first request. A Slack failure alert
# (`failure_alert_sensor`) was also left out.
# - Placeholders to replace: yourcompany.com, the S3 bucket `brief-approvals` (default AWS
# credential chain), the Vercel project name, and the SMTP provider behind
# SMTP_HOST/SMTP_USER/SMTP_PASSWORD. The approved text is emailed as plain-text markdown.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-research_brief}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'dlt[duckdb]>=0.4.0' 'dlt[duckdb]>=1.0.0' 'jinja2>=3.1.0' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'neo4j>=5.0.0' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'psycopg2-binary>=2.9' 'pyarrow>=10.0.0' 'pyarrow>=14.0.0' 'pydantic' 'requests' 'requests>=2.28.0' 'simple-salesforce>=1.12.0' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0' 'sqlalchemy>=2.0.0' 'tabulate>=0.9.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/sql_monitor"
cat > "$DEFS/sql_monitor/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/asset_job"
cat > "$DEFS/asset_job/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/salesforce_ingestion"
cat > "$DEFS/salesforce_ingestion/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/neo4j_reader"
cat > "$DEFS/neo4j_reader/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/tavily_ingestion"
cat > "$DEFS/tavily_ingestion/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/dataframe_join"
cat > "$DEFS/dataframe_join/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/dataframe_union"
cat > "$DEFS/dataframe_union/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeUnion
attributes:
  asset_name: brief_evidence
  upstream_asset_keys: [web_news, web_funding, sf_open_opportunities, sf_past_activity, graph_for_request]
  join: outer
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  group_name: brief_evidence
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/hitl_site_gate"
cat > "$DEFS/hitl_site_gate/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/human_approval_gate"
cat > "$DEFS/human_approval_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.HumanApprovalGateComponent
attributes:
  asset_name: brief_approved
  upstream_asset_key: brief_draft
  approval_dir: s3://brief-approvals/approvals
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  group_name: brief_review
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: brief_approved_df
  upstream_asset_key: brief_approved
  mode: one_row
  include_columns: [text]
  partition_type: dynamic
  dynamic_partition_name: brief_requests
  group_name: brief_delivery
DCC_YAML

mkdir -p "$DEFS/smtp_send_asset"
cat > "$DEFS/smtp_send_asset/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/static_site"
cat > "$DEFS/static_site/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/static_site_publish"
cat > "$DEFS/static_site_publish/defs.yaml" <<'DCC_YAML'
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
ask SNOWFLAKE_URL 'used by SQL Monitor' 1
ask SALESFORCE_PASSWORD 'used by Salesforce Ingestion' 1
ask SALESFORCE_SECURITY_TOKEN 'used by Salesforce Ingestion' 1
ask SALESFORCE_USERNAME 'used by Salesforce Ingestion' 0
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1
ask SMTP_HOST 'used by Smtp Send Asset' 0
ask SMTP_USER 'used by Smtp Send Asset' 0
ask SMTP_PASSWORD 'used by Smtp Send Asset' 1
ask HITL_DATABASE_URL 'used by Static Site' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
