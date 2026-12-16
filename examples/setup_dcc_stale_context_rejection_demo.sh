#!/usr/bin/env bash
# Example "dcc_stale_context_rejection" from dagster-community-components-cli/examples/dcc_stale_context_rejection.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Configure the verified metric agent so each artifact records the context commit it used (the
# materialization of the upstream metric assets at answer time). Add a rule that checkpoint
# rejects an artifact if the upstream asset has been re-materialized since that commit with
# changed data. Test it by answering a question, then re-materializing the upstream asset with a
# corrected partition, then resubmitting the old artifact. It should be rejected with a
# stale-context reason.
#
# I'm using `checkpoint`'s built-in `context_is_current` verifier for the stale-context rule. I'm
# pointing its `context_sha_source` at a digest of the latest materialization data version per
# partition of the upstream metric assets. Re-materializing a partition with corrected data
# changes the digest, so an old artifact is rejected as stale. The verified metric agent is a
# `litellm_agent` wired to `submit_artifact`. The test sequence is in the assumptions.
#
# Before the first run, check these assumptions:
# - Test sequence: (1) ask the agent a question, so it submits an artifact with context_commit =
# the current digest and the artifact is accepted. (2) Re-materialize one partition of the
# upstream metric asset with corrected data. (3) Re-materialize the old artifact partition, or
# resubmit it. `context_is_current` recomputes the digest, so it no longer matches and the
# artifact is rejected with a stale-context reason. Because the check is blocking,
# `metric_answer_accepted` does not materialize.
# - Re-materializing with unchanged data keeps the digest only if the upstream assets emit a
# stable `dagster/data_version` tag or a `content_hash` metadata key. Without either, the script
# falls back to the event id, so any re-materialization counts as a change. Add a content hash to
# the metric assets for the 'changed data' behavior.
# - Upstream asset keys `metrics/weekly_active_users` and `metrics/revenue`, the S3 ledger bucket,
# and the `SNOWFLAKE_SQLALCHEMY_URL` env var (Snowflake SQLAlchemy URL) are placeholders to
# replace. Credentials come from env vars only.
# - The command-based sha runs `DagsterInstance.get()` in a subprocess, so DAGSTER_HOME or
# instance config must be visible to it. If that is awkward on Dagster+, switch
# `context_sha_source` to `kind: file` and write the digest to S3 from a small
# post-materialization step.
# - The agent must obtain the digest for `context_commit` itself. The prompt tells it to use the
# current context digest, but nothing in this config exposes that value as a tool. Expose it via
# the metric tool's response or a small tool, otherwise the agent has no way to supply it.
# Checkpoint compares only the first 7 characters.
# - Logging prompt version, model, tokens and cost as asset metadata is only partly covered here:
# prompt version is an asset tag and the model is in the YAML. I did not verify that litellm_agent
# emits token and cost metadata, so check this. The judge verifier's cost is not logged by this
# config.
# - Alerts to Slack on gate failures, and a human-in-the-loop approval step, are not included. If
# you want them, add `failure_alert_sensor` and `slack_approval_gate`. Install the Slack app with
# `SLACK_BOT_TOKEN`.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-stale_context_rejection}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'fsspec' 'litellm>=1.30.0' 'mcp>=1.30,<3'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/checkpoint"
cat > "$DEFS/checkpoint/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: metric_answer
  upstream_asset_key: metrics/weekly_active_users
  gated_asset_keys: [verified_metric_agent]
  gate_mode_overrides:
    verified_metric_agent: always_require_artifact
  ledger: s3://my-bucket/checkpoints
  group_name: verified_answers
  mcp_server_resource_key: checkpoint_tools
  metric_definitions:
    weekly_active_users: metrics/wau.sql
    revenue: metrics/revenue.sql
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "SELECT * FROM ANALYTICS.METRICS.{metric}"
  # context commit = digest of the latest materialization (data_version / content_hash)
  # of every partition of the upstream metric assets, resolved live on every verify
  context_sha_source:
    kind: command
    command:
      - python
      - -c
      - |
        import hashlib
        from dagster import DagsterInstance, AssetKey, EventRecordsFilter, DagsterEventType
        i = DagsterInstance.get()
        h = hashlib.sha256()
        for k in ['metrics/weekly_active_users', 'metrics/revenue']:
            latest = {}
            flt = EventRecordsFilter(event_type=DagsterEventType.ASSET_MATERIALIZATION, asset_key=AssetKey.from_user_string(k))
            for r in i.get_event_records(flt, ascending=True):
                m = r.asset_materialization
                ch = m.metadata.get('content_hash')
                latest[m.partition or ''] = (m.tags or {}).get('dagster/data_version') or (str(ch.value) if ch else str(r.storage_id))
            for p in sorted(latest):
                h.update(f'{k}|{p}|{latest[p]}'.encode())
        print(h.hexdigest())
  judge_verifiers:
    - name: answer_supported_by_data
      criterion: The answer makes no claim beyond the cited metric rows and columns.
      minimum_score: 0.7
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      severity: warning
DCC_YAML

mkdir -p "$DEFS/litellm_agent"
cat > "$DEFS/litellm_agent/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.LiteLLMAgentComponent
attributes:
  asset_name: verified_metric_agent
  model: anthropic/claude-sonnet-5-5
  api_key_env_var: ANTHROPIC_API_KEY
  prompt: "Answer the user's metric question from the governed metrics."
  system_prompt: |
    Prompt version: metric-agent-v1.
    Answer only from governed metrics; never state a number you did not query.
    Before replying, call checkpoint_tools__submit_artifact with question, answer, metric,
    definition_from, numbers_cited and context_commit (the current context digest).
    If it returns accepted=false, read the feedback (e.g. stale context), re-query and resubmit.
  max_iterations: 14
  max_tokens: 4000
  deps: [metrics/weekly_active_users, metrics/revenue]
  asset_tags:
    prompt_version: metric-agent-v1
  mcp_servers:
    - server_resource_key: checkpoint_tools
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
ask SNOWFLAKE_SQLALCHEMY_URL 'used by Checkpoint' 1
ask ANTHROPIC_API_KEY 'used by Checkpoint' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
