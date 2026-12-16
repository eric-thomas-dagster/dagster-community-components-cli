# Weekly exec brief with verified numbers only: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Checkpoint gate (prompt 37 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_weekly_exec_brief_verified_demo.sh`](./setup_dcc_weekly_exec_brief_verified_demo.sh)  
**Components:** `database_query`, `checkpoint`, `agentic_pipeline`, `hitl_site_gate`, `static_site`, `static_site_publish`, `agent_result_to_dataframe`, `filter`, `smtp_send_asset`, `asset_job`, `asset_to_job_trigger_sensor`, `cron_schedule`, `failure_alert_sensor`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Every Monday at 6am, have an agent write a one-page executive brief covering revenue, net new customers, churn, NRR and support backlog for the prior week. Every number in the brief must come from an artifact that passed checkpoint. If any number fails, pause for human approval showing the failing artifact and its check results; the approver can fix and resubmit or drop that metric. The brief is emailed to the exec list only when every remaining number is accepted.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- For each of revenue, net new customers, churn, NRR and support backlog: which Snowflake tables/columns and what exact definition (e.g. 'churned = subscription ended in the week')? → **No safe default**
- How should the approver review a failing number? → **HITL review site (edit / drop / approve)**
- Who may approve (emails or Slack user IDs), and which Slack channel ID gets alerts? → **No safe default**
- Exec distribution list address(es), and the sender address? → **EXEC_BRIEF_TO / EXEC_BRIEF_FROM env vars**
- S3 bucket/prefix for the Checkpoint artifact ledger? → **s3://<your-bucket>/exec-brief-ledger**
- Timezone for 'Monday 6am'? → **America/New_York**

## What the agent built

The scaffold has Snowflake metric rows, a Claude step that must pass each number through Checkpoint, and a human review on a signed-in Vercel site that runs only when a number fails. The brief goes out by SMTP only when the final step says every remaining number is accepted. You didn't give the metric definitions or approvers, so those are placeholders, and a few `agentic_pipeline` step fields need checking on the first run (listed in assumptions).

| Component | Why |
|---|---|
| `database_query` | Reads last week's five metrics from one Snowflake view that holds your definitions, so the agent never computes anything itself. |
| `checkpoint` | Re-verifies every number the agent cites against a fresh Snowflake query, records artifacts in S3, and blocks the brief asset unless this run has an accepted artifact. |
| `agentic_pipeline` | One pipeline: verify each number via Checkpoint, park for human review only on failures, re-verify the final set, then write the one-page brief with prompt version, tokens and cost logged as metadata. |
| `hitl_site_gate` | Files each parked review into Postgres for the signed-in review site and writes the decision back to the pipeline's approval token. |
| `static_site` | Builds the review queue web page where approvers see the failing artifact and check results, then approve, edit or drop. |
| `static_site_publish` | Hosts the review site on Vercel behind company sign-in. |
| `agent_result_to_dataframe` | Turns the final brief step's result into the one-row DataFrame the email sink needs. |
| `filter` | Fails closed: only a row with send_status == 'send' reaches the email, and strict mode errors if the column is missing. |
| `smtp_send_asset` | Emails the brief to the exec list from EXEC_BRIEF_TO / EXEC_BRIEF_FROM, capped at one message per run. |
| `asset_job` | Defines the email job (DataFrame, filter, send) that runs after the brief step finishes, including after a human review resumes it. |
| `asset_to_job_trigger_sensor` | Launches the email job whenever the brief step materializes, on the same-week path or after a human review resumes the pipeline. |
| `cron_schedule` | Starts the metrics pull and pipeline every Monday at 6am ET. |
| `failure_alert_sensor` | Posts to Slack when the metrics pull, the brief, the Checkpoint gate or the email fails. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: the view ANALYTICS.EXEC_BRIEF.WEEKLY_METRICS_V (you give the real tables and definitions for revenue, net new customers, churn, NRR and support backlog; one row per metric per week_start, Monday start), <your-bucket>, <your-domain>.com, the approver email(s) and the Slack channel ID <C0123ABCDEF>. Checkpoint re-queries that same view, so it catches transcription and drift but not a wrong definition.
- Defaults used: env vars EXEC_BRIEF_TO and EXEC_BRIEF_FROM, ledger at s3://<your-bucket>/exec-brief-ledger, Monday 6am America/New_York. All assets are unpartitioned; each review is keyed by its fingerprint with a 72h max age.
- Check these on the first run with `agentic_pipeline_authoring_tools` validate_pipeline: the `source.asset_key` name, whether `{ledger}` fills in the approve summary, whether the review step's `when` reads `review_needed` as a top-level field of the ledger step, and whether the reviewer's choice/answer reaches `resolve` through the `review` input. The send filter runs in strict mode, so a wrong `send_status` column name fails closed instead of sending.
- Fix and resubmit: the reviewer's instruction goes to `resolve`, which resubmits every remaining number through Checkpoint. A fix has to reproduce from Snowflake, so correct the definition in the view first. Drop removes the metric. The gate counts only this run's artifacts, which is why `resolve` re-verifies all of them.
- The email is a separate job fired by the sensor on `exec_brief_ready`. Checkpoint's blocking check can't stop that cross-run job, so the Filter on `send_status == 'send'` is the real send guard. `send_status` is set by the final step, so spot-check it. Judge verifiers are off, so every LLM call is the pipeline's own, with prompt version, model, tokens and cost on the asset metadata.
- The review site needs a Postgres URL (HITL_DATABASE_URL, e.g. Neon), a Google OAuth client for sign-in, and Vercel and AWS credentials. The Snowflake URL goes in SNOWFLAKE_SQLALCHEMY_URL (snowflake-sqlalchemy format).

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_weekly_exec_brief_verified_demo.sh -o setup_dcc_weekly_exec_brief_verified_demo.sh
bash setup_dcc_weekly_exec_brief_verified_demo.sh            # or: bash setup_dcc_weekly_exec_brief_verified_demo.sh my_project_name
cd weekly_exec_brief_verified && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_SQLALCHEMY_URL` | Database Query | yes |
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |
| `HITL_DATABASE_URL` | HITL Site Gate | yes |
| `SMTP_HOST` | Smtp Send Asset |  |
| `SMTP_USERNAME` | Smtp Send Asset |  |
| `SMTP_PASSWORD` | Smtp Send Asset | yes |
| `EXEC_BRIEF_FROM` | Smtp Send Asset |  |
| `EXEC_BRIEF_TO` | Smtp Send Asset |  |
| `SLACK_BOT_TOKEN` | Failure Alert Sensor | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Database Query** (`database_query`)

```yaml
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
```

**Checkpoint** (`checkpoint`)

```yaml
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
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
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
```

**HITL Site Gate** (`hitl_site_gate`)

```yaml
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
```

**Static Site** (`static_site`)

```yaml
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
```

**Static Site Publish** (`static_site_publish`)

```yaml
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
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: exec_brief_row
  upstream_asset_key: exec_brief_ready
  mode: one_row
  group_name: exec_brief
```

**Filter** (`filter`)

```yaml
type: dagster_community_components.FilterComponent
attributes:
  asset_name: exec_brief_to_send
  upstream_asset_key: exec_brief_row
  condition: "send_status == 'send'"
  strict: true
  group_name: exec_brief
```

**Smtp Send Asset** (`smtp_send_asset`)

```yaml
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
```

**AssetJob** (`asset_job`)

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: exec_brief_email_job
  asset_keys: [exec_brief_row, exec_brief_to_send, exec_brief_email]
```

**Asset To Job Trigger Sensor** (`asset_to_job_trigger_sensor`)

```yaml
type: dagster_community_components.AssetToJobTriggerSensorComponent
attributes:
  sensor_name: exec_brief_email_trigger
  monitored_selection: exec_brief_ready
  job_name: exec_brief_email_job
  default_status: running
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: exec_brief_monday_6am
  cron_expression: "0 6 * * 1"
  execution_timezone: America/New_York
  asset_keys: [weekly_metrics, exec_brief_ledger, exec_brief_ready]
  default_status: RUNNING
```

**Failure Alert Sensor** (`failure_alert_sensor`)

```yaml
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
```

</details>

## How it was tested

- Agent time: 301s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 86s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
