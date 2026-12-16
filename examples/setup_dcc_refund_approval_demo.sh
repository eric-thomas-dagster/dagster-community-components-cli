#!/usr/bin/env bash
# Example "dcc_refund_approval" from dagster-community-components-cli/examples/dcc_refund_approval.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Every 15 minutes, pull new refund requests from the Stripe dispute and support queue tables.
# Classify each request as valid, suspicious or policy-violation with a reason. Refunds under $500
# classified as valid go straight to the Stripe refunds API. Refunds of $500 or more, and anything
# suspicious, pause for human approval showing customer history, order details and the model's
# reason. Log every decision, approver and Stripe refund ID to finance.refund_decisions. Never
# refund the same charge twice.
#
# The scaffold is a 15-minute SQL sensor per queue that registers each new request as a dynamic
# partition. An Agentic Pipeline classifies it and parks only exceptions at a Slack approval, and
# a 15-minute sweeper issues the Stripe refunds and appends every decision to
# `finance.refund_decisions`. One small project module (`refund_ops/execute.py`, the sweeper
# callable) must be written by you, because the Stripe refunds API is form-encoded and needs a
# per-charge idempotency key that no catalog component provides. I guessed the `when` predicate
# name (`equals`) and the `source.asset_key` field from the schema text, so run `dg check defs`
# and adjust if either is rejected.
#
# Before the first run, check these assumptions:
# - Placeholders to replace: `REFUND_BUCKET` (S3), Slack `C0000000000` channel and `U0000000000`
# approver IDs (left blank in your answers; the bot must be invited to the channel), Snowflake
# `database: ANALYTICS`, and the refund policy text in the classify prompt.
# - Assumed columns and tables: `created_at` on both queues, request_ids unique across the queues,
# and `STRIPE.PUBLIC.CHARGE(id, description, created)` for order details.
# `FINANCE.REFUND_DECISIONS` must exist with request_id, charge_id, customer_id, amount_cents,
# verdict, reason, decision_path, approver, stripe_refund_id, model, prompt_version, tokens,
# cost_usd and decided_at. The sink takes a qualified table name because it has no schema field;
# if that fails, set FINANCE as the connection's default schema.
# - The `refund_ops.execute:run_sweep` callable (you write it) reads the decision JSON from S3 and
# the approval tokens/pending records, and skips any charge_id already in REFUND_DECISIONS. It
# re-reads amount and currency from Snowflake rather than trusting the LLM. It auto-refunds only a
# valid verdict under 50000 cents in USD; everything else needs an `approved: true` token, and a
# request the model wrongly marked `needs_review: no` is logged as blocked, never refunded. It
# calls Stripe with `Idempotency-Key: refund-<charge_id>` after checking the charge for an
# existing refund, so a charge is never refunded twice. It returns decision rows, including
# rejected and timed-out ones. Parked requests may have no decision JSON until the resumed run
# finishes, so it falls back to the pending record.
# - Stripe Resource is not used, because the sweeper calls the Stripe SDK directly with
# `STRIPE_API_KEY`. Env vars: SNOWFLAKE_ACCOUNT/USER/PASSWORD for the sink,
# `SNOWFLAKE_SQLALCHEMY_URL` (a `snowflake://` SQLAlchemy URL) for the sensors and query,
# ANTHROPIC_API_KEY, STRIPE_API_KEY, SLACK_BOT_TOKEN, and AWS credentials for S3.
# - Behaviour you can change: classification uses claude-sonnet-5-5 with a $0.25 per-run budget
# cap. Approvals time out as a rejection after 72 hours (switch `on_timeout` to `escalate` if you
# prefer). The gate polls Slack reactions (✅/❌), so no public webhook is needed. Customer history
# and order details reach the reviewer through the model-written `approval_brief`.
# - The sensors start from the first poll, so set the watermark baseline you want before enabling
# them or the whole backlog will be classified. Prompt version, model, tokens and cost are emitted
# automatically as `agentic_*` asset metadata.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-refund_approval}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'boto3' 'jinja2' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'requests' 'slack_sdk>=3.0' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/sql_monitor"
cat > "$DEFS/sql_monitor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SQLMonitorSensorComponent
attributes:
  sensor_name: refund_support_monitor
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
  table_name: SUPPORT.PUBLIC.REFUND_REQUESTS
  watermark_column: created_at
  id_column: request_id
  job_name: refund_triage_job
  minimum_interval_seconds: 900
  default_status: running
  partition_mode: dynamic_partition
  dynamic_partitions_name: refund_requests
---
type: dagster_community_components.SQLMonitorSensorComponent
attributes:
  sensor_name: refund_dispute_monitor
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
  table_name: STRIPE.PUBLIC.DISPUTES
  watermark_column: created_at
  id_column: request_id
  job_name: refund_triage_job
  minimum_interval_seconds: 900
  default_status: running
  partition_mode: dynamic_partition
  dynamic_partitions_name: refund_requests
DCC_YAML

mkdir -p "$DEFS/asset_job"
cat > "$DEFS/asset_job/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: refund_triage_job
  asset_keys: [refund_request, refund_triage_classify, refund_triage_gate]
DCC_YAML

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: refund_request
  group_name: refunds
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  partition_type: dynamic
  dynamic_partition_name: refund_requests
  partition_static_column: request_id
  query: |
    WITH q AS (
      SELECT request_id, charge_id, amount_cents, currency, customer_id, created_at, 'support' AS queue
        FROM SUPPORT.PUBLIC.REFUND_REQUESTS
      UNION ALL
      SELECT request_id, charge_id, amount_cents, currency, customer_id, created_at, 'dispute' AS queue
        FROM STRIPE.PUBLIC.DISPUTES
    )
    SELECT q.*,
           c.description AS order_description,
           c.created AS charge_created_at,
           COUNT(*) OVER (PARTITION BY q.customer_id) - 1 AS other_requests_by_customer,
           (SELECT COUNT(*) FROM FINANCE.REFUND_DECISIONS d
             WHERE d.customer_id = q.customer_id AND d.stripe_refund_id IS NOT NULL) AS prior_refunds,
           (SELECT COALESCE(SUM(d.amount_cents), 0) FROM FINANCE.REFUND_DECISIONS d
             WHERE d.customer_id = q.customer_id AND d.stripe_refund_id IS NOT NULL) AS prior_refunded_cents
    FROM q
    LEFT JOIN STRIPE.PUBLIC.CHARGE c ON c.id = q.charge_id
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: refund_triage
  group_name: refunds
  partition_type: dynamic
  dynamic_partition_name: refund_requests
  source: {kind: upstream_asset, asset_key: refund_request}
  steps:
    - id: classify
      op: extract
      strict: false
      model: anthropic/claude-sonnet-5-5
      max_tokens: 4000
      version: classify-v1
      system_prompt: |
        You review refund requests for a payments team. Classify as valid, suspicious or policy_violation.
        Policy (replace with yours): valid = charge within 90 days, no abuse pattern; suspicious = repeat refunds,
        mismatched order details, unusual amount; policy_violation = outside the refund window or non-refundable item.
        Echo request_id, charge_id and amount_cents exactly. Set needs_review to "yes" if verdict is not valid
        OR amount_cents >= 50000, otherwise "no". Write approval_brief for a finance reviewer:
        customer history, order details and the reason, in under 120 words.
      prompt_template: "Refund request and context:\n{text}"
      output_schema:
        type: object
        properties:
          request_id: {type: string}
          charge_id: {type: string}
          amount_cents: {type: integer}
          verdict: {type: string, enum: [valid, suspicious, policy_violation]}
          reason: {type: string}
          needs_review: {type: string, enum: ["yes", "no"]}
          approval_brief: {type: string}
        required: [request_id, charge_id, amount_cents, verdict, reason, needs_review, approval_brief]
    - id: gate
      op: approve
      source: classify
      mode: park
      when: {source: classify, field: needs_review, equals: "yes"}
      approval_dir: s3://REFUND_BUCKET/refund-approvals
      key: "{partition_key}"
      summary: "{text}"
      on_timeout: reject
  outputs:
    assets: [classify, gate]
    json_sinks:
      - {from: classify, path: "s3://REFUND_BUCKET/refund-triage/decisions/{partition_key}.json"}
  policy:
    budget: {max_cost_usd: 0.25, max_llm_calls: 3}
DCC_YAML

mkdir -p "$DEFS/slack_approval_gate"
cat > "$DEFS/slack_approval_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: refund_approvals
  target: agentic_pipeline
  approval_dir: s3://REFUND_BUCKET/refund-approvals
  slack_channel: C0000000000
  approver_allowlist: [U0000000000]
  required_approvers: 1
  timeout_hours: 72
  on_timeout: reject
DCC_YAML

mkdir -p "$DEFS/python_callable_asset"
cat > "$DEFS/python_callable_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PythonCallableAssetComponent
attributes:
  asset_key: refund_execution
  group_name: refunds
  callable_path: refund_ops.execute:run_sweep
  context_mode: none
  kwargs:
    decisions_uri: s3://REFUND_BUCKET/refund-triage/decisions
    approval_dir: s3://REFUND_BUCKET/refund-approvals
    auto_limit_cents: 50000
    currency: usd
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 30
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: refund_decision_log
  upstream_asset_key: refund_execution
  group_name: refunds
  database: ANALYTICS
  table: FINANCE.REFUND_DECISIONS
  if_exists: append
DCC_YAML

mkdir -p "$DEFS/interval_schedule"
cat > "$DEFS/interval_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.IntervalScheduleComponent
attributes:
  schedule_name: refund_sweep_every_15m
  every: 15m
  asset_keys: [refund_execution, refund_decision_log]
  default_status: RUNNING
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
ask SNOWFLAKE_SQLALCHEMY_URL 'used by SQL Monitor' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
