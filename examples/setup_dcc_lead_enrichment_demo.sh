#!/usr/bin/env bash
# Example "dcc_lead_enrichment" from dagster-community-components-cli/examples/dcc_lead_enrichment.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build a pipeline triggered when new leads appear in Salesforce. For each lead, call the Clearbit
# API (or a web search tool) to get company size, industry and website. Have an LLM write a
# one-paragraph account summary and a fit score from 1 to 5 based on: B2B SaaS, 200 to 5,000
# employees, uses Snowflake or Databricks. Write summary and fit score back to custom Salesforce
# fields. Skip leads already enriched in the last 30 days.
#
# A Salesforce sensor finds un-enriched leads, and a Salesforce Ingestion asset pulls their rows.
# An Agentic Pipeline researches them with Tavily web search and has Claude write the summary and
# 1–5 fit score. A Slack approval gate then holds the batch before Salesforce Record Upsert writes
# it back to custom fields. The component names are real, but I wrote the pipeline step fields
# from the README without checking them against the per-op schema. Run `dg check defs` and adjust.
# The scaffold script is untested.
#
# Before the first run, check these assumptions:
# - Clearbit has no registry component and is now HubSpot-owned, so Tavily web search replaces it.
# For Clearbit itself, add an http_resource-based tool server.
# - Batch design: each sensor tick enriches up to 25 leads in one run, and one Slack approval
# covers the batch. Per-lead approval would need dynamic partitions.
# - I wrote tool_use_loop, extract and approve step fields (mcp_servers, output_schema,
# approval_dir, mode: park) from the README, not the per-op schema. Validate with `dg check defs`,
# or with agentic_pipeline_authoring_tools.
# - Prompt version, model, tokens and cost are emitted automatically as asset metadata
# (agentic_prompt_version, agentic_step_cost_usd, agentic_step_tokens). The `version: v1` on each
# step is the prompt version, so bump it when you edit a prompt.
# - Replace placeholders: S3 bucket in approval_dir, Slack channel ID and approver user IDs, and
# the sensor's asset_keys. The sensor lists the whole chain. Adjust the keys to match the
# generated asset names, and map `enriched_at` in the DataFrame (the LLM won't set it).
# - Skip-if-enriched-in-30-days uses Enriched_At__c in both the sensor's soql_filter and the
# ingestion's where_clause. Salesforce Record Upsert needs a field marked External ID. I used Id,
# and it may need a dedicated External ID field.
# - Use S3 (or another fsspec URL) for approval_dir. A local path won't work on Serverless. Add a
# Snowflake audit copy of enrichments with dataframe_to_snowflake if you want one. Slack alerts on
# failure can use failure_alert_sensor.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-lead_enrichment}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'PyJWT[crypto]>=2.8' 'anyio>=4.9,<4.15' 'dlt[duckdb]>=0.4.0' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pydantic' 'requests' 'requests>=2.28' 'simple-salesforce>=1.12.0' 'slack_sdk>=3.0' 'sqlalchemy>=1.4'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/salesforce_resource"
cat > "$DEFS/salesforce_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SalesforceResourceComponent
attributes:
  resource_key: salesforce
  auth_mode: password
  username: '{{ env.SF_USERNAME }}'
  consumer_key_env_var: SF_CONSUMER_KEY
  consumer_secret_env_var: SF_CONSUMER_SECRET
  password_env_var: SF_PASSWORD
  security_token_env_var: SF_SECURITY_TOKEN
DCC_YAML

mkdir -p "$DEFS/salesforce_record_sensor"
cat > "$DEFS/salesforce_record_sensor/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/salesforce_ingestion"
cat > "$DEFS/salesforce_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SalesforceIngestionComponent
attributes:
  asset_name: sf_new_leads
  resource_key: salesforce
  sf_objects: [Lead]
  where_clause: "IsConverted = false AND (Enriched_At__c = null OR Enriched_At__c < LAST_N_DAYS:30)"
  max_rows_per_resource: 25
  group_name: lead_enrichment
DCC_YAML

mkdir -p "$DEFS/tavily_tool_server"
cat > "$DEFS/tavily_tool_server/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.TavilyToolServerComponent
attributes:
  resource_key: tavily_tools
  mcp_server_resource_key: tavily_mcp
  max_results: 5
  max_calls_per_server: 60
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/slack_approval_gate"
cat > "$DEFS/slack_approval_gate/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: enriched_leads_df
  upstream_asset_key: lead_enrichment_approved
  mode: extract
  on_parse_error: keep_raw
DCC_YAML

mkdir -p "$DEFS/salesforce_record_upsert"
cat > "$DEFS/salesforce_record_upsert/defs.yaml" <<'DCC_YAML'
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
ask SF_CONSUMER_KEY 'used by Salesforce Resource' 1
ask SF_CONSUMER_SECRET 'used by Salesforce Resource' 1
ask SF_PASSWORD 'used by Salesforce Resource' 1
ask SF_SECURITY_TOKEN 'used by Salesforce Resource' 1
ask SF_USERNAME 'used by Salesforce Resource' 0

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
