#!/usr/bin/env bash
# Example "dcc_compliance_audit_trail" from dagster-community-components-cli/examples/dcc_compliance_audit_trail.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# For every output of the refund_decision agent asset, store: prompt version, model name and
# version, input data asset versions, retrieved context IDs, tool calls made, token cost, the
# final decision, and the human approver if any. Build an audit asset that, given any refund ID
# from the past 90 days, returns that full record. Retention is 7 years in s3://audit/refunds/.
#
# The plan has five components: `refund_decision` as an agentic pipeline with a human approval
# step, one S3 audit record per refund ID, the approval token audit, and a lookup asset that
# returns the full record. Two gaps need checking before you rely on it for compliance. The prompt
# version and model are written as static columns, and the token, cost, retrieved-context and
# tool-call fields are only captured if the upstream step result carries them. Also, the 7-year
# retention has to be set on the bucket with S3 Object Lock, which no component here does.
#
# Before the first run, check these assumptions:
# - Placeholders to replace: the pipeline source text (it should load the refund request, policy
# and context), the `input_asset_versions` column, and `refund_id` in the lookup. For a different
# refund ID, edit the `refund_id` param and re-materialize. Refund IDs are registered as dynamic
# partitions named `refunds`.
# - Retention is not enforced by these components. Create s3://audit with Object Lock in
# compliance mode (7 years), versioning and a lifecycle rule. The same bucket holds the records
# and the approval tokens, and the Dagster role needs read and write access.
# - The approval is the pipeline's own `approve` step in park mode: the run ends at the gate and a
# generated sensor resumes it. An approver drops a JSON token (approved, approver, reason) in
# s3://audit/refunds/approvals/<refund_id>.json. `refund_approval_audit` then tabulates who
# approved and when.
# - Prompt version and model are static columns. Token cost, retrieved context IDs and tool calls
# are captured only if the step result dict carries them. Check the audit rows after a first run.
# If they are missing, add `receipts:` with a `context_receipt_store` resource, or a
# `tool_use_loop` step whose result carries the tool calls, and add those fields to
# `include_columns`.
# - The model is `anthropic/claude-sonnet-5-5`, read from ANTHROPIC_API_KEY. AWS credentials come
# from the default chain or IAM role. Snowflake is not used by these five components. Add
# `snowflake_resource` and a `database` source if the refund data lives there.
# - The approve step in park mode raises a `pending_approvals` warn check. Slack alerting is left
# out. `failure_alert_sensor` could notify Slack of overdue approvals if you want it.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-compliance_audit_trail}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'boto3' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5' 'pandas>=1.5.0' 'pyarrow' 'requests' 's3fs' 'sqlalchemy>=1.4' 'tabulate>=0.9'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: refund
  group_name: refunds
  partition_type: dynamic
  dynamic_partition_name: refunds
  per_step_ops: true
  source:
    kind: literal
    text: "Refund request {partition_key}. REPLACE with order, policy and context lookup."
  steps:
    - id: decision
      op: extract
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      strict: false
      max_tokens: 4000
      prompt_template: |
        Decide on this refund per policy v1. Return decision, amount and reason.
        {text}
      output_schema:
        type: object
        properties:
          decision: {type: string}
          amount: {type: number}
          reason: {type: string}
    - id: approval
      op: approve
      source: decision
      approval_dir: s3://audit/refunds/approvals
      key: "{partition_key}"
      summary: "Approve refund decision for {partition_key}"
      mode: park
  outputs:
    assets: [decision, approval]
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: refund_audit_rows
  upstream_asset_key: refund_decision
  deps: [refund_approval]
  mode: one_row
  partition_type: dynamic
  dynamic_partition_name: refunds
  extra_columns:
    refund_id: "{partition_key}"
    prompt_version: refund-v1
    model: anthropic/claude-sonnet-5-5
    input_asset_versions: "REPLACE: refund_requests@<version>"
  group_name: refunds
DCC_YAML

mkdir -p "$DEFS/dataframe_to_s3"
cat > "$DEFS/dataframe_to_s3/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToS3Component
attributes:
  asset_name: refund_audit_store
  upstream_asset_key: refund_audit_rows
  bucket: audit
  key: "refunds/records/{row.refund_id}.json"
  format: json
  partition_type: dynamic
  dynamic_partition_name: refunds
  group_name: refunds
DCC_YAML

mkdir -p "$DEFS/approval_audit_asset"
cat > "$DEFS/approval_audit_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ApprovalAuditAssetComponent
attributes:
  asset_name: refund_approval_audit
  approval_dir: s3://audit/refunds/approvals
  group_name: refunds
  schedule_cron: "0 * * * *"
DCC_YAML

mkdir -p "$DEFS/python_asset"
cat > "$DEFS/python_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: refund_audit_lookup
  group_name: refunds
  kinds: [python, audit]
  deps: [refund_audit_store, refund_approval_audit]
  params:
    refund_id: REPLACE_WITH_REFUND_ID
    max_age_days: 90
  code: |
    import json, fsspec, datetime as dt
    fs = fsspec.filesystem('s3')
    rid = params['refund_id']
    with fs.open(f's3://audit/refunds/records/{rid}.json') as f:
        rec = json.load(f)
    rec = rec[0] if isinstance(rec, list) else rec
    ts = dt.datetime.fromisoformat(str(rec['materialized_at']))
    age = (dt.datetime.now(ts.tzinfo) - ts).days
    if age > params['max_age_days']:
        raise ValueError(f'{rid} older than {params["max_age_days"]} days')
    try:
        with fs.open(f's3://audit/refunds/approvals/{rid}.json') as f:
            rec['approval'] = json.load(f)
    except FileNotFoundError:
        rec['approval'] = None
    result = rec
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

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
