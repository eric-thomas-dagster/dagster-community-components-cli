# Agent writing a pipeline: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Hard (prompt 24 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_agent_writing_pipeline_demo.sh`](./setup_dcc_agent_writing_pipeline_demo.sh)  
**Components:** `stripe_ingestion`, `snowflake_resource`, `cron_schedule`, `freshness_check`, `enhanced_data_quality_checks`, `failure_alert_sensor`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Create a new Dagster pipeline that ingests Stripe charges, customers and refunds into Snowflake RAW_STRIPE daily at 3am, using existing registry components only. Add freshness checks (warn at 26 hours) and a row-count anomaly check. Run dg check and fix every error until it passes. Open a pull request with the generated YAML and a summary of what each component does. Do not deploy until the PR is approved.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

The plan is Stripe Ingestion loading straight into Snowflake `RAW_STRIPE` as one asset, `stripe_raw`. It adds a CronSchedule at 03:00, a Freshness Check (warn at 26h), Enhanced Data Quality Checks for row-count anomalies, and a Slack failure alert. Two gaps: the Stripe component has no `refunds` resource, and I can't run `dg check` or open the PR from here.

| Component | Why |
|---|---|
| `stripe_ingestion` | Loads Stripe straight into Snowflake via dlt's `destination` field, with no intermediate step. |
| `snowflake_resource` | Registers the Snowflake connection the freshness and row-count checks query through. |
| `cron_schedule` | Runs the Stripe asset daily at 03:00. |
| `freshness_check` | Warns at 26h and errors at 48h since the last dlt load into RAW_STRIPE. |
| `enhanced_data_quality_checks` | Statistical row-count anomaly detection (z-score) on the charges table, non-blocking. |
| `failure_alert_sensor` | Posts to Slack when the Stripe asset or its freshness check fails, and when it recovers. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Refunds: Stripe Ingestion's resource list has no `refunds`. `balance_transactions` includes refund-type rows as a stand-in. For true refunds, add `dlt_load_collection` (rest_api, endpoint `refunds`) to the same RAW_STRIPE schema; I haven't written that YAML.
- One asset, `stripe_raw`, covers all three resources. Switch to `asset_shape: multi_asset` if you want per-resource selection. Freshness reads dlt's `RAW_STRIPE._DLT_LOADS.INSERTED_AT`, which is load time. It warns at 1560 min (26h) and errors at 2880 min (48h).
- Row-count anomaly: the schema doesn't list the allowed values for `data_source_type` and `sample_method`. `database` and `random` are my best guesses, and `dg check` will confirm them. The z-score method needs about 14 runs of history before it flags anything. The table name `RAW_STRIPE.CHARGES` assumes dlt's default naming.
- Placeholders to replace: Snowflake database, warehouse and role (ANALYTICS / LOADING_WH / LOADER), the Slack channel ID, and the env var names. Secrets are read only from env vars. No LLM steps are used, so prompt-version metadata doesn't apply.
- Not done here: running `dg check defs`, fixing its errors, and opening the PR. The server's scaffold step runs `dg check defs`. The PR should be opened from the generated project (`gh pr create`), and nothing is deployed. The PR summary can reuse the component descriptions above.
- Schedule is 03:00 UTC; change `execution_timezone` if you want local time. A human-approval step is only needed for deploy, which you said to hold until the PR is approved, so no gate component is included.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_agent_writing_pipeline_demo.sh -o setup_dcc_agent_writing_pipeline_demo.sh
bash setup_dcc_agent_writing_pipeline_demo.sh            # or: bash setup_dcc_agent_writing_pipeline_demo.sh my_project_name
cd agent_writing_pipeline && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `STRIPE_API_KEY` | Stripe Ingestion | yes |
| `SNOWFLAKE_DLT_CREDENTIALS_URL` | Stripe Ingestion | yes |
| `SNOWFLAKE_ACCOUNT` | Snowflake Resource |  |
| `SNOWFLAKE_USER` | Snowflake Resource |  |
| `SNOWFLAKE_PASSWORD` | Snowflake Resource | yes |
| `SLACK_BOT_TOKEN` | Failure Alert Sensor | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Stripe Ingestion** (`stripe_ingestion`)

```yaml
type: dagster_community_components.StripeIngestionComponent
attributes:
  asset_name: stripe_raw
  resources: charges,customers,balance_transactions
  api_key_env_var: STRIPE_API_KEY
  incremental: true
  destination: snowflake
  destination_credentials_env_var: SNOWFLAKE_DLT_CREDENTIALS_URL
  dataset_name: RAW_STRIPE
  persist_only: true
  group_name: stripe
  retry_policy_max_retries: 3
  retry_policy_backoff: exponential
```

**Snowflake Resource** (`snowflake_resource`)

```yaml
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  database: ANALYTICS
  warehouse: LOADING_WH
  role: LOADER
  schema_name: RAW_STRIPE
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: stripe_daily_3am
  cron_expression: '0 3 * * *'
  execution_timezone: UTC
  asset_keys:
    - stripe_raw
  default_status: RUNNING
  if_running: skip
```

**Freshness Check** (`freshness_check`)

```yaml
type: dagster_community_components.FreshnessCheckComponent
attributes:
  asset_key: stripe_raw
  check_name: stripe_raw_freshness
  resource_key: snowflake_resource
  table_name: RAW_STRIPE._DLT_LOADS
  timestamp_column: INSERTED_AT
  warn_lag_minutes: 1560
  max_lag_minutes: 2880
  severity: ERROR
```

**Enhanced Data Quality Checks** (`enhanced_data_quality_checks`)

```yaml
type: dagster_community_components.EnhancedDataQualityChecks
attributes:
  data_source_type: database
  table_name: RAW_STRIPE.CHARGES
  database_resource_key: snowflake_resource
  sample_method: random
  anomaly_detection:
    - name: charges_row_count_anomaly
      metric: num_rows
      method: z_score
      threshold: 3.0
      history: 14
      blocking: false
      severity: WARN
```

**Failure Alert Sensor** (`failure_alert_sensor`)

```yaml
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: stripe_failure_alerts
  assets:
    - stripe_raw
  checks:
    - 'stripe_raw:stripe_raw_freshness'
  include_warnings: true
  notify_on_recovery: true
  slack:
    bot_token_env_var: SLACK_BOT_TOKEN
    channel: C0123ABCDEF
```

</details>

## How it was tested

- Agent time: 53s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 137s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
