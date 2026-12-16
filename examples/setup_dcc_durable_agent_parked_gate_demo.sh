#!/usr/bin/env bash
# Example "dcc_durable_agent_parked_gate" from dagster-community-components-cli/examples/dcc_durable_agent_parked_gate.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Combine the durable OpenAI agent component, the agent review queue, and the checkpoint gate. The
# agent researches a pricing question that needs both a metric answer and a policy decision. The
# metric part goes through checkpoint; the policy recommendation parks for human approval. If the
# run stops while parked, it must resume from its saved state without redoing completed tool
# calls. The final answer is accepted only when the metric artifact passed and the approval was
# granted.
#
# Scaffold: a `durable_openai_agent` researches the pricing question and parks the policy tool for
# Slack approval. A `checkpoint` blocking gate requires a passing metric artifact, and an
# `agent_review_queue` tracks parked approvals. You left the Slack channel, approvers and metric
# blank, so the YAML uses clearly named sample values you must replace (see assumptions). Resume
# reads the RunState saved in S3 and replays the journal of completed tool calls instead of
# re-running them.
#
# Before the first run, check these assumptions:
# - SAMPLE VALUES TO REPLACE (you left these blank): Slack channel ID `C0123ABCDEF`, approver user
# ID `U0123ABCDEF`, Snowflake account `myorg-us-east-1`, and the metric `net_revenue_per_unit`
# with its table ANALYTICS.METRICS.PRICING_METRICS (columns metric_name, value).
# - You must add `pricing_tools.py` (the module the agent's `tools:` entries point at) with three
# functions: `get_pricing_metric` (Snowflake read), `submit_metric_artifact` (writes the artifact
# to the checkpoint ledger at s3://my-bucket/pricing-agent/ledger), and `propose_price_policy`
# (the side-effecting action). The durable agent has no MCP field, so checkpoint's own
# `submit_artifact` can't be called directly.
# - Accepted means both conditions hold. The checkpoint's blocking check needs a passing metric
# artifact, and the policy tool only runs after Slack approval; a rejection or timeout resumes the
# run with the tool rejected. The parked first run only has to succeed.
# - LLM logging gap: prompt version and model are set as asset tags. Token counts are in the
# agent's output value, but the component writes no cost metadata. Add `budget_asset` or a small
# wrapper if you need cost as metadata. I added no judge verifier, so the checkpoint makes no LLM
# calls of its own.
# - Secrets are env vars: OPENAI_API_KEY, SLACK_BOT_TOKEN, SNOWFLAKE_SQLALCHEMY_URL, plus AWS
# credentials for S3. The S3 prefix is `s3://my-bucket/pricing-agent`; the approval dir, RunState
# checkpoints and ledger share it.
# - Slack alerts come from the approval post itself (reactions-polling, no public webhook). The
# review queue refreshes every 5 minutes, and the replay journal is in /tmp because a retry of the
# same run keeps its disk.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-durable_agent_parked}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.10,<4.11' 'anyio>=4.9,<4.15' 'fsspec' 'mcp>=1.30,<3' 'openai-agents>=0.26.0' 'openai>=1.30.0' 'pandas' 'protobuf==6.33.6' 'slack_sdk>=3.0' 'tabulate'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/external_snowflake_table"
cat > "$DEFS/external_snowflake_table/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ExternalSnowflakeTableAsset
attributes:
  asset_key: pricing_metrics_table
  account: myorg-us-east-1
  database: ANALYTICS
  schema_name: METRICS
  table_name: PRICING_METRICS
  group_name: pricing_agent
DCC_YAML

mkdir -p "$DEFS/durable_openai_agent"
cat > "$DEFS/durable_openai_agent/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DurableOpenAIAgentComponent
attributes:
  asset_name: pricing_agent
  group_name: pricing_agent
  model: gpt-4o
  api_key_env_var: OPENAI_API_KEY
  max_turns: 8
  deps: [pricing_metrics_table]
  asset_tags:
    prompt_version: pricing-v1
    model: gpt-4o
  instructions: |
    You are a pricing analyst. Answer in two parts.
    1) Metric: call get_pricing_metric, then submit_metric_artifact with the numbers you cite.
    2) Policy: call propose_price_policy (requires human approval).
    Final answer: state the metric result. Say POLICY_APPROVED only if propose_price_policy returned executed; if it was rejected say POLICY_REJECTED.
    Never state a number you did not get from a tool.
  prompt: "Should we raise the list price of the Pro plan by 8%? Give the current net_revenue_per_unit and a policy recommendation."
  tools:
    - "pricing_tools:get_pricing_metric"
    - "pricing_tools:submit_metric_artifact"
    - "pricing_tools:propose_price_policy"
  tools_requiring_approval:
    - "pricing_tools:propose_price_policy"
  approval_dir: s3://my-bucket/pricing-agent/approvals
  park_expires_hours: 24
  on_approval_timeout: reject
  max_resumes: 3
  approval_poll_interval_seconds: 30
  journal_dir: /tmp/pricing_agent_journal
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 5
  retry_policy_backoff: exponential
DCC_YAML

mkdir -p "$DEFS/slack_approval_gate"
cat > "$DEFS/slack_approval_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: pricing_policy_gate
  group_name: pricing_agent
  target: agentic_pipeline
  approval_dir: s3://my-bucket/pricing-agent/approvals
  slack_channel: C0123ABCDEF
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  approver_allowlist: [U0123ABCDEF]
  required_approvers: 1
  timeout_hours: 24
  on_timeout: reject
  poll_interval_seconds: 30
DCC_YAML

mkdir -p "$DEFS/agent_review_queue"
cat > "$DEFS/agent_review_queue/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentReviewQueueComponent
attributes:
  asset_name: pricing_review_queue
  group_name: pricing_agent
  approval_dirs:
    - s3://my-bucket/pricing-agent/approvals
  overdue_after_minutes: 120
  overdue_severity: ERROR
  cron_schedule: "*/5 * * * *"
DCC_YAML

mkdir -p "$DEFS/checkpoint"
cat > "$DEFS/checkpoint/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: pricing_answer
  group_name: pricing_agent
  upstream_asset_key: pricing_metrics_table
  gated_asset_keys: [pricing_agent]
  gate_mode_overrides:
    pricing_agent: always_require_artifact
  ledger: s3://my-bucket/pricing-agent/ledger
  metric_definitions:
    net_revenue_per_unit: "ANALYTICS.METRICS.PRICING_METRICS.net_revenue_per_unit"
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "SELECT value FROM ANALYTICS.METRICS.PRICING_METRICS WHERE metric_name = '{metric}'"
  sensor_minimum_interval_seconds: 30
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
ask OPENAI_API_KEY 'used by Durable OpenAI Agent' 1
ask SLACK_BOT_TOKEN 'used by Slack Approval Gate' 1
ask SNOWFLAKE_SQLALCHEMY_URL 'used by Checkpoint' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
