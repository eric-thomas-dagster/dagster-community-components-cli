#!/usr/bin/env bash
# Example "dcc_weekly_exec_brief_verified" from dagster-community-components-cli/examples/dcc_weekly_exec_brief_verified.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Every Monday at 6am, have an agent write a one-page executive brief covering revenue, net new
# customers, churn, NRR and support backlog for the prior week. Every number in the brief must
# come from an artifact that passed checkpoint. If any number fails, pause for human approval
# showing the failing artifact and its check results; the approver can fix and resubmit or drop
# that metric. The brief is emailed to the exec list only when every remaining number is accepted.
#
# The scaffold has Snowflake metric rows, a Claude step that must pass each number through
# Checkpoint, and a human review on a signed-in Vercel site that runs only when a number fails.
# The brief goes out by SMTP only when the final step says every remaining number is accepted. You
# didn't give the metric definitions or approvers, so those are placeholders, and a few
# `agentic_pipeline` step fields need checking on the first run (listed in assumptions).
#
# Before the first run, check these assumptions:
# - Placeholders to replace: the view ANALYTICS.EXEC_BRIEF.WEEKLY_METRICS_V (you give the real
# tables and definitions for revenue, net new customers, churn, NRR and support backlog; one row
# per metric per week_start, Monday start), <your-bucket>, <your-domain>.com, the approver
# email(s) and the Slack channel ID <C0123ABCDEF>. Checkpoint re-queries that same view, so it
# catches transcription and drift but not a wrong definition.
# - Defaults used: env vars EXEC_BRIEF_TO and EXEC_BRIEF_FROM, ledger at
# s3://<your-bucket>/exec-brief-ledger, Monday 6am America/New_York. All assets are unpartitioned;
# each review is keyed by its fingerprint with a 72h max age.
# - Check these on the first run with `agentic_pipeline_authoring_tools` validate_pipeline: the
# `source.asset_key` name, whether `{ledger}` fills in the approve summary, whether the review
# step's `when` reads `review_needed` as a top-level field of the ledger step, and whether the
# reviewer's choice/answer reaches `resolve` through the `review` input. The send filter runs in
# strict mode, so a wrong `send_status` column name fails closed instead of sending.
# - Fix and resubmit: the reviewer's instruction goes to `resolve`, which resubmits every
# remaining number through Checkpoint. A fix has to reproduce from Snowflake, so correct the
# definition in the view first. Drop removes the metric. The gate counts only this run's
# artifacts, which is why `resolve` re-verifies all of them.
# - The email is a separate job fired by the sensor on `exec_brief_ready`. Checkpoint's blocking
# check can't stop that cross-run job, so the Filter on `send_status == 'send'` is the real send
# guard. `send_status` is set by the final step, so spot-check it. Judge verifiers are off, so
# every LLM call is the pipeline's own, with prompt version, model, tokens and cost on the asset
# metadata.
# - The review site needs a Postgres URL (HITL_DATABASE_URL, e.g. Neon), a Google OAuth client for
# sign-in, and Vercel and AWS credentials. The Snowflake URL goes in SNOWFLAKE_SQLALCHEMY_URL
# (snowflake-sqlalchemy format).
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-weekly_exec_brief}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'fsspec' 'jinja2>=3.1.0' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'psycopg2-binary>=2.9' 'pyarrow>=10.0.0' 'pyarrow>=14.0.0' 'pydantic' 'requests' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: weekly_metrics
  group_name: exec_brief
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  # PLACEHOLDER view: one row per metric (revenue, net_new_customers, churn, nrr, support_backlog) per week_start
  query: |
    SELECT metric_name, value, week_start
    FROM ANALYTICS.EXEC_BRIEF.WEEKLY_METRICS_V
    WHERE week_start = DATEADD('day', -7, DATE_TRUNC('week', CURRENT_DATE))
  retry_policy_max_retries: 2
DCC_YAML

mkdir -p "$DEFS/checkpoint"
cat > "$DEFS/checkpoint/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: exec_metric
  upstream_asset_key: weekly_metrics
  gated_asset_keys: [exec_brief_ready]
  gate_mode_overrides:
    exec_brief_ready: always_require_artifact
  ledger: s3://<your-bucket>/exec-brief-ledger
  metric_definitions:
    revenue: metrics/revenue.sql
    net_new_customers: metrics/net_new_customers.sql
    churn: metrics/churn.sql
    nrr: metrics/nrr.sql
    support_backlog: metrics/support_backlog.sql
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "SELECT value FROM ANALYTICS.EXEC_BRIEF.WEEKLY_METRICS_V WHERE metric_name = '{metric}' AND week_start = DATEADD('day', -7, DATE_TRUNC('week', CURRENT_DATE))"
  judge_enabled: false
  mcp_server_resource_key: exec_checkpoint_mcp
  group_name: exec_brief
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: exec_brief
  group_name: exec_brief
  source:
    kind: upstream_asset
    asset_key: weekly_metrics
  personas:
    claude:
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      temperature: 0
      max_tokens: 16000
  steps:
    - id: verify
      op: tool_use_loop
      persona: claude
      version: v1
      mcp_servers:
        - server_resource_key: exec_checkpoint_mcp
      prompt_template: |
        Prior-week metrics (one row per metric):
        {text}
        For EACH of revenue, net_new_customers, churn, nrr, support_backlog call submit_artifact once:
        question, answer (one sentence stating the number exactly as given), metric (the metric name),
        definition_from (metrics/<metric>.sql), numbers_cited ([value]).
        Never change a number. If an artifact fails, do not retry with a different number.
        Finish with one line per metric: metric | value | accepted | artifact_id | failed checks | feedback (copy the tool output verbatim).
    - id: ledger
      op: extract
      persona: claude
      version: v1
      strict: false
      max_tokens: 4000
      source: verify
      output_schema:
        type: object
        properties:
          review_needed: {type: string, enum: ["yes", "no"]}
          metrics:
            type: array
            items:
              type: object
              properties:
                metric: {type: string}
                value: {type: number}
                status: {type: string, enum: [accepted, failed]}
                artifact_id: {type: string}
                failing_checks: {type: string}
                feedback: {type: string}
        required: [review_needed, metrics]
    - id: review
      op: approve
      mode: park
      park_expires_hours: 72
      when: {source: ledger, field: review_needed, equals: "yes"}
      approval_dir: s3://<your-bucket>/exec-brief-approvals
      key: exec_brief
      max_age_hours: 72
      inputs:
        ledger: {from: ledger}
      summary: "Weekly exec brief: these metrics failed Checkpoint. Failing artifacts and check results:\n{ledger}"
    - id: resolve
      op: tool_use_loop
      persona: claude
      version: v1
      mcp_servers:
        - server_resource_key: exec_checkpoint_mcp
      inputs:
        ledger: {from: ledger}
        review: {from: review}
      prompt_template: |
        Ledger: {ledger}
        Reviewer instructions (may be empty; they can drop a metric or supply a corrected value/definition): {review}
        Build the FINAL metric list: leave out dropped metrics; use the reviewer's correction for fixed ones.
        Call submit_artifact for EVERY metric in the final list, including ones accepted earlier. Do not submit dropped metrics.
        Finish with one line per final metric: metric | value | accepted | artifact_id | failed checks.
    - id: ready
      op: extract
      persona: claude
      version: v1
      strict: false
      max_tokens: 16000
      source: resolve
      output_schema:
        type: object
        properties:
          send_status: {type: string, enum: [send, hold]}
          subject: {type: string}
          body_text: {type: string}
        required: [send_status, subject, body_text]
      system_prompt: |
        Write a one-page executive brief for the prior week. Use ONLY metrics marked accepted=true; copy each number verbatim; invent nothing.
        send_status = send only if at least one metric is listed and every listed metric is accepted=true, otherwise hold.
  outputs:
    assets: [ledger, ready]
DCC_YAML

mkdir -p "$DEFS/hitl_site_gate"
cat > "$DEFS/hitl_site_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.HitlSiteGateComponent
attributes:
  asset_name: exec_brief_review
  target: agentic_pipeline
  approval_dir: s3://<your-bucket>/exec-brief-approvals
  db_url_env_var: HITL_DATABASE_URL
  choices:
    - "drop|Drop failing metric(s) and continue"
    - "resubmit|Fix and resubmit"
  answer_mode: optional
  required_approvers: 1
  approvers: ["finance-lead@<your-domain>.com"]
  group_name: exec_brief
DCC_YAML

mkdir -p "$DEFS/static_site"
cat > "$DEFS/static_site/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.StaticSiteComponent
attributes:
  asset_name: exec_brief_review_site
  site_type: hitl
  output_dir: ./build/exec_brief_review
  site_title: Exec brief review
  hitl:
    db_url_env_var: HITL_DATABASE_URL
    sources: [exec_brief_review]
    reviewers: ["@<your-domain>.com"]
  group_name: exec_brief
DCC_YAML

mkdir -p "$DEFS/static_site_publish"
cat > "$DEFS/static_site_publish/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.StaticSitePublishComponent
attributes:
  asset_name: exec_brief_review_publish
  upstream_asset_key: exec_brief_review_site
  target: vercel
  vercel_project: exec-brief-review
  vercel_env:
    HITL_DATABASE_URL: HITL_DATABASE_URL
  vercel_signin:
    allowed_email_domains: ["<your-domain>.com"]
  group_name: exec_brief
DCC_YAML

mkdir -p "$DEFS/agent_result_to_dataframe"
cat > "$DEFS/agent_result_to_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: exec_brief_row
  upstream_asset_key: exec_brief_ready
  mode: one_row
  group_name: exec_brief
DCC_YAML

mkdir -p "$DEFS/filter"
cat > "$DEFS/filter/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FilterComponent
attributes:
  asset_name: exec_brief_to_send
  upstream_asset_key: exec_brief_row
  condition: "send_status == 'send'"
  strict: true
  group_name: exec_brief
DCC_YAML

mkdir -p "$DEFS/smtp_send_asset"
cat > "$DEFS/smtp_send_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SmtpSendAssetComponent
attributes:
  asset_name: exec_brief_email
  upstream_asset_key: exec_brief_to_send
  host_env_var: SMTP_HOST
  port: 587
  username_env_var: SMTP_USERNAME
  password_env_var: SMTP_PASSWORD
  sender_env_var: EXEC_BRIEF_FROM
  mode: per_row
  to_template: '{{ env.EXEC_BRIEF_TO }}'
  subject_template: '{subject}'
  body_template: '{body_text}'
  max_send: 1
  group_name: exec_brief
DCC_YAML

mkdir -p "$DEFS/asset_job"
cat > "$DEFS/asset_job/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: exec_brief_email_job
  asset_keys: [exec_brief_row, exec_brief_to_send, exec_brief_email]
DCC_YAML

mkdir -p "$DEFS/asset_to_job_trigger_sensor"
cat > "$DEFS/asset_to_job_trigger_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AssetToJobTriggerSensorComponent
attributes:
  sensor_name: exec_brief_email_trigger
  monitored_selection: exec_brief_ready
  job_name: exec_brief_email_job
  default_status: running
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: exec_brief_monday_6am
  cron_expression: "0 6 * * 1"
  execution_timezone: America/New_York
  asset_keys: [weekly_metrics, exec_brief_ledger, exec_brief_ready]
  default_status: RUNNING
DCC_YAML

mkdir -p "$DEFS/failure_alert_sensor"
cat > "$DEFS/failure_alert_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: exec_brief_failures
  label: Weekly exec brief
  assets: [weekly_metrics, exec_brief_ready, exec_brief_email]
  checks: ["exec_brief_ready:exec_metric_checkpoint_gate"]
  notify_on_recovery: true
  slack:
    bot_token_env_var: SLACK_BOT_TOKEN
    channel: "<C0123ABCDEF>"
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
ask SNOWFLAKE_SQLALCHEMY_URL 'used by Database Query' 1
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1
ask HITL_DATABASE_URL 'used by HITL Site Gate' 1
ask SMTP_HOST 'used by Smtp Send Asset' 0
ask SMTP_USERNAME 'used by Smtp Send Asset' 0
ask SMTP_PASSWORD 'used by Smtp Send Asset' 1
ask EXEC_BRIEF_FROM 'used by Smtp Send Asset' 0
ask EXEC_BRIEF_TO 'used by Smtp Send Asset' 0
ask SLACK_BOT_TOKEN 'used by Failure Alert Sensor' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
