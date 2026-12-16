#!/usr/bin/env bash
# Example "dcc_contract_clause_check" from dagster-community-components-cli/examples/dcc_contract_clause_check.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# When a contract PDF is added to s3://legal/contracts/incoming/, compare it against our standard
# MSA clause list stored in s3://legal/templates/msa_clauses.json. Flag missing clauses, clauses
# with materially different terms (liability cap, indemnification, termination, auto-renewal), and
# anything unusual. Output a review table per contract and send a Slack message to #legal-review
# with the contract name and flag count.
#
# Pipeline: an S3 sensor registers each new PDF in contracts/incoming/ as a dynamic partition,
# which extracts the contract text and joins it to the MSA clause list. Claude then returns
# structured findings (missing clauses, materially different terms, unusual language) to a
# Snowflake review table and a Slack summary to #legal-review. I couldn't verify a few config
# fields (listed in the assumptions), so run `dg check defs` and fix any that fail.
#
# Before the first run, check these assumptions:
# - Unverified fields: the Agentic Pipeline `source: {kind: upstream_asset, asset_key}` shape, the
# extract-step field names, and the Agent Result to DataFrame `explode` output. `dg check defs`
# will flag any that are wrong; adjust them from agentic_pipeline's ops_schema.json.
# - msa_clauses.json is assumed to be tabular JSON that pandas can read (e.g. an array of {clause,
# standard_text, ...}). Append Fields attaches it to the contract row as extra columns, and the
# whole row is serialized into the prompt as {text}.
# - Cloud Documents walks the whole incoming/ prefix and then filters to the partition's doc_id,
# so keep the folder small by moving processed PDFs elsewhere. The partition key is the full s3://
# URI so it matches doc_id; if your IO manager rejects '://', register an S3 or Parquet IO
# manager.
# - Only flagged items (missing, different, unusual) become rows, so the Slack flag count is the
# row count. The contract name appears in the table, not the header. A contract with zero flags
# gives an empty table.
# - Snowflake credentials use the SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER and SNOWFLAKE_PASSWORD env
# vars; the database LEGAL and table CONTRACT_REVIEW_FINDINGS are placeholders to replace. The
# model is claude-sonnet-5-5 with a $1 per-run budget cap. Prompt version `msa-review-v1`, tokens
# and cost are logged as step metadata. Bump `version` whenever you edit the prompt.
# - No approval step is included since you didn't ask for one. To gate sending, add an `approve`
# step in the pipeline or a human_approval_gate before the Slack asset.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-contract_clause_check}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'beautifulsoup4>=4.12.0' 'boto3>=1.26.0' 'dagster-slack' 'dlt[duckdb]>=1.0.0' 'fastavro>=1.9.0' 'fsspec>=2023.1.0' 'fsspec>=2024.0.0' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'markitdown[pptx,xlsx,docx,pdf]>=0.1.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pdfplumber>=0.10.0' 'pyarrow>=10.0.0' 'python-docx>=1.0.0' 'requests' 'requests>=2.28.0' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy>=1.4' 'tabulate>=0.9.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/s3_monitor"
cat > "$DEFS/s3_monitor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.S3MonitorSensorComponent
attributes:
  sensor_name: new_contract_sensor
  bucket_name: legal
  prefix: contracts/incoming/
  key_pattern: '.*\.pdf$'
  job_name: contract_review_job
  partition_mode: dynamic_partition
  dynamic_partitions_name: contracts
  partition_key_template: 's3://{bucket}/{key}'
DCC_YAML

mkdir -p "$DEFS/asset_job"
cat > "$DEFS/asset_job/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: contract_review_job
  asset_keys:
    - contract_documents
    - msa_clauses
    - contract_with_clauses
    - contract_review_review
    - contract_review_findings
    - contract_review_snowflake
    - contract_review_slack
DCC_YAML

mkdir -p "$DEFS/cloud_documents"
cat > "$DEFS/cloud_documents/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CloudDocumentsComponent
attributes:
  asset_name: contract_documents
  provider: s3
  source_path: s3://legal/contracts/incoming/
  partition_type: dynamic
  dynamic_partition_name: contracts
  partition_static_column: doc_id
  group_name: contract_review
DCC_YAML

mkdir -p "$DEFS/file_ingestion"
cat > "$DEFS/file_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FileIngestionComponent
attributes:
  asset_name: msa_clauses
  file_path: s3://legal/templates/msa_clauses.json
  format: json
  partition_type: dynamic
  dynamic_partition_name: contracts
  group_name: contract_review
DCC_YAML

mkdir -p "$DEFS/append_fields"
cat > "$DEFS/append_fields/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AppendFields
attributes:
  asset_name: contract_with_clauses
  upstream_asset_key: contract_documents
  source_asset_key: msa_clauses
  partition_type: dynamic
  dynamic_partition_name: contracts
  group_name: contract_review
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: contract_review
  group_name: contract_review
  partition_type: dynamic
  dynamic_partition_name: contracts
  source:
    kind: upstream_asset
    asset_key: contract_with_clauses
  personas:
    legal_reviewer:
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      temperature: 0
      system_prompt: You are a careful commercial-contracts reviewer. Compare the contract only against the supplied standard MSA clauses. Quote contract language; never invent terms.
  steps:
    - id: review
      op: extract
      persona: legal_reviewer
      version: msa-review-v1
      strict: false
      max_tokens: 16000
      prompt_template: |
        Input (JSON; contract text is in `content`, standard MSA clauses in `clauses`):
        {text}
        For every standard clause decide: present_ok, missing, or different. Pay special attention to liability cap, indemnification, termination and auto-renewal; call out materially different terms. Also list unusual clauses not in the standard list. Return ONLY flagged items (missing, different, unusual), not present_ok ones.
      output_schema:
        type: object
        properties:
          findings:
            type: array
            items:
              type: object
              properties:
                clause: {type: string}
                status: {type: string, enum: [missing, different, unusual]}
                standard_term: {type: string}
                contract_term: {type: string}
                risk: {type: string, enum: [low, medium, high]}
                notes: {type: string}
              required: [clause, status, risk, notes]
        required: [findings]
  outputs:
    assets: [review]
  policy:
    env: {allow: [ANTHROPIC_API_KEY]}
    budget: {max_cost_usd: 1.0}
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: contract_review_findings
  upstream_asset_key: contract_review_review
  mode: explode
  explode_field: findings
  extra_columns:
    contract: '{partition_key}'
  partition_type: dynamic
  dynamic_partition_name: contracts
  group_name: contract_review
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: contract_review_snowflake
  upstream_asset_key: contract_review_findings
  table: CONTRACT_REVIEW_FINDINGS
  database: LEGAL
  if_exists: append
  partition_type: dynamic
  dynamic_partition_name: contracts
  group_name: contract_review
DCC_YAML

mkdir -p "$DEFS/slack_message_send"
cat > "$DEFS/slack_message_send/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: contract_review_slack
  upstream_asset_key: contract_review_findings
  token_env_var: SLACK_BOT_TOKEN
  mode: summary
  channel_template: '#legal-review'
  summary_template: ':page_facing_up: Contract review complete - {row_count} flag(s)\n{table_md}'
  partition_type: dynamic
  dynamic_partition_name: contracts
  group_name: contract_review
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
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1
ask SLACK_BOT_TOKEN 'used by Slack Message Send' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
