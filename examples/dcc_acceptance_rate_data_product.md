# Acceptance rate as a data product: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Checkpoint gate (prompt 42 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_acceptance_rate_data_product_demo.sh`](./setup_dcc_acceptance_rate_data_product_demo.sh)  
**Components:** `file_lister`, `dataframe_from_file_list`, `pandas_pipeline`, `snowflake_resource`, `dataframe_to_snowflake`, `metric_threshold_alert`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build a weekly asset that aggregates checkpoint results across all data-answering agents: artifacts submitted, accepted, rejected, top rejection reasons, by agent, metric and week. Add an asset check that fails if any agent's acceptance rate drops more than 10 points week over week, and post a Slack alert to #data-eng when it does. Make the history queryable in Snowflake.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- What is the S3 ledger URL your Checkpoint component writes to (the `ledger` value)? → **s3://my-bucket/checkpoints**
- What are the JSON field names in a ledger entry for agent, metric, outcome (accepted/flavor) and rejection reason/feedback, and the submit timestamp? → **agent, metric, flavor, feedback, submitted_at**
- Snowflake database, schema and table for the weekly history? → **ANALYTICS.AGENTS.CHECKPOINT_WEEKLY**
- Which env var holds the Slack incoming-webhook URL for #data-eng? → **SLACK_DATA_ENG_WEBHOOK_URL**

## What the agent built

The pipeline lists the Checkpoint ledger JSON from S3, aggregates it weekly by agent, metric and week, and loads the result to ANALYTICS.AGENTS.CHECKPOINT_WEEKLY in Snowflake. A non-blocking asset check on the summary fails when any agent's acceptance rate drops more than 10 points week over week, and posts to #data-eng through the Slack webhook. A Monday cron schedule runs the whole chain.

| Component | Why |
|---|---|
| `file_lister` | Lists every artifact JSON in the Checkpoint S3 ledger. Metadata only, since the next step reads the files straight from S3. |
| `dataframe_from_file_list` | Reads and unions all the ledger entries into one DataFrame, with the source file name as a column. |
| `pandas_pipeline` | Aggregates the ledger by agent, metric and week with DuckDB SQL. It adds top rejection reasons and the week-over-week acceptance-rate change per agent. |
| `snowflake_resource` | Holds one Snowflake connection (database ANALYTICS, schema AGENTS) so the sink writes into the right schema. It uses env vars for credentials. |
| `dataframe_to_snowflake` | Writes the weekly history to ANALYTICS.AGENTS.CHECKPOINT_WEEKLY so it can be queried in Snowflake. |
| `metric_threshold_alert` | The asset check. It fails when the worst per-agent acceptance-rate change in the latest complete week is below -10 points, and it posts to Slack. |
| `cron_schedule` | Runs the ledger, summary, Snowflake load and the alert check once a week, after the previous week has closed. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Each artifact in the ledger is one `.json` file (a single JSON object or a records-style JSON) under s3://my-bucket/checkpoints. It carries agent, metric, flavor, feedback and submitted_at. The Checkpoint docs don't say how the ledger is laid out, so check one file; if entries are JSONL, change the glob and `format`.
- Accepted means flavor is 'success' or 'warning'; rejected means flavor is 'failure', the same rule as Checkpoint. Only completed weeks (Monday start, UTC) are reported, so the alert compares the last two full weeks.
- The alert uses the worst per-agent change in the latest week. The Slack message gives the number only. The agent names are in the Snowflake table, filtered with agent_acceptance_delta_pts < -10. An agent with no artifacts in the prior week has no delta and is not checked.
- The alert is a non-blocking ERROR check, so the Snowflake load still runs when it fails. The Slack webhook (SLACK_DATA_ENG_WEBHOOK_URL) is created for #data-eng, so no channel ID is needed.
- The Snowflake table is fully rebuilt each run (`replace`). The S3 ledger is the source of truth, so this stays idempotent. Replace the placeholders: warehouse COMPUTE_WH, and the AWS credentials, which come from the standard AWS environment chain.
- The Checkpoint component and your agents are assumed to be deployed already. This scaffold only reports on their ledger. It has no LLM step, so there is no prompt version, token or cost metadata to log. It needs no human-approval step, because it only reads and reports.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_acceptance_rate_data_product_demo.sh -o setup_dcc_acceptance_rate_data_product_demo.sh
bash setup_dcc_acceptance_rate_data_product_demo.sh            # or: bash setup_dcc_acceptance_rate_data_product_demo.sh my_project_name
cd acceptance_rate_data_product && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Snowflake Resource |  |
| `SNOWFLAKE_USER` | Snowflake Resource |  |
| `SNOWFLAKE_PASSWORD` | Snowflake Resource | yes |
| `SLACK_DATA_ENG_WEBHOOK_URL` | Metric Threshold Alert | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**File Lister** (`file_lister`)

```yaml
type: dagster_community_components.FileListerComponent
attributes:
  asset_name: checkpoint_ledger_files
  path: 's3://my-bucket/checkpoints/**/*.json'
  download: false
  group_name: checkpoint_reporting
  kinds: [s3]
```

**Dataframe From File List** (`dataframe_from_file_list`)

```yaml
type: dagster_community_components.DataframeFromFileListComponent
attributes:
  asset_name: checkpoint_ledger_entries
  upstream_asset_key: checkpoint_ledger_files
  path_column: path
  format: json
  file_name_field: ledger_file
  file_name_format: name
  on_missing_file: skip
  group_name: checkpoint_reporting
```

**Pandas Pipeline** (`pandas_pipeline`)

```yaml
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: checkpoint_weekly_summary
  upstream_asset_key: checkpoint_ledger_entries
  group_name: checkpoint_reporting
  description: Weekly checkpoint results by agent, metric and week, with the acceptance-rate change per agent.
  operations:
    # drops non-artifact files such as .judge_cache entries
    - op: drop_nulls
      subset: [submitted_at, agent]
    - op: sql
      sql: |
        WITH base AS (
          SELECT
            CAST(agent AS VARCHAR) AS agent,
            CAST(metric AS VARCHAR) AS metric,
            CAST(date_trunc('week', CAST(submitted_at AS TIMESTAMP)) AS DATE) AS week,
            CAST(flavor AS VARCHAR) AS flavor,
            CAST(feedback AS VARCHAR) AS feedback
          FROM self
          WHERE CAST(date_trunc('week', CAST(submitted_at AS TIMESTAMP)) AS DATE)
                < CAST(date_trunc('week', current_date) AS DATE)
        ),
        agg AS (
          SELECT agent, metric, week,
            COUNT(*) AS artifacts_submitted,
            COUNT(*) FILTER (WHERE flavor <> 'failure') AS artifacts_accepted,
            COUNT(*) FILTER (WHERE flavor = 'failure') AS artifacts_rejected,
            COUNT(*) FILTER (WHERE flavor = 'warning') AS artifacts_accepted_with_warning
          FROM base GROUP BY 1, 2, 3
        ),
        reasons AS (
          SELECT agent, metric, week, feedback, COUNT(*) AS n,
            ROW_NUMBER() OVER (PARTITION BY agent, metric, week
                               ORDER BY COUNT(*) DESC, feedback) AS rn
          FROM base
          WHERE flavor = 'failure' AND feedback IS NOT NULL
          GROUP BY 1, 2, 3, 4
        ),
        top_reasons AS (
          SELECT agent, metric, week,
            string_agg(feedback || ' (' || n || ')', ' | ' ORDER BY n DESC) AS top_rejection_reasons
          FROM reasons WHERE rn <= 3 GROUP BY 1, 2, 3
        ),
        agent_week AS (
          SELECT agent, week,
            SUM(artifacts_accepted) * 1.0 / SUM(artifacts_submitted) AS agent_acceptance_rate
          FROM agg GROUP BY 1, 2
        ),
        agent_delta AS (
          SELECT agent, week, agent_acceptance_rate,
            CASE WHEN week - LAG(week) OVER (PARTITION BY agent ORDER BY week) = 7
                 THEN (agent_acceptance_rate
                       - LAG(agent_acceptance_rate) OVER (PARTITION BY agent ORDER BY week)) * 100
            END AS agent_acceptance_delta_pts
          FROM agent_week
        )
        SELECT a.agent, a.metric, a.week,
          a.artifacts_submitted, a.artifacts_accepted, a.artifacts_rejected,
          a.artifacts_accepted_with_warning,
          a.artifacts_accepted * 1.0 / a.artifacts_submitted AS acceptance_rate,
          COALESCE(r.top_rejection_reasons, '') AS top_rejection_reasons,
          d.agent_acceptance_rate,
          d.agent_acceptance_delta_pts
        FROM agg a
        LEFT JOIN top_reasons r USING (agent, metric, week)
        LEFT JOIN agent_delta d USING (agent, week)
        ORDER BY a.week, a.agent, a.metric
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
  schema_name: AGENTS
  warehouse: COMPUTE_WH
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: checkpoint_weekly_snowflake
  upstream_asset_key: checkpoint_weekly_summary
  resource_key: snowflake_resource
  database: ANALYTICS
  table: CHECKPOINT_WEEKLY
  if_exists: replace
  group_name: checkpoint_reporting
  kinds: [snowflake]
  retry_policy_max_retries: 2
```

**Metric Threshold Alert** (`metric_threshold_alert`)

```yaml
type: dagster_community_components.MetricThresholdAlertComponent
attributes:
  check_name: acceptance_rate_drop_alert
  asset_key: checkpoint_weekly_summary
  label: Worst agent acceptance-rate change, week over week (points)
  sql: >-
    SELECT MIN(agent_acceptance_delta_pts) FROM rows
    WHERE week = (SELECT MAX(week) FROM rows)
  condition: below
  threshold: -10
  severity: ERROR
  blocking: false
  notify_on_recovery: true
  description: Fails if any data-answering agent's acceptance rate fell more than 10 points vs the previous week.
  slack:
    webhook_url_env_var: SLACK_DATA_ENG_WEBHOOK_URL
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: checkpoint_weekly_report
  cron_expression: '0 6 * * 1'
  execution_timezone: UTC
  default_status: RUNNING
  asset_keys:
    - checkpoint_ledger_files
    - checkpoint_ledger_entries
    - checkpoint_weekly_summary
    - checkpoint_weekly_snowflake
  description: Monday 06:00 UTC rebuild of the weekly checkpoint report.
```

</details>

## How it was tested

- Agent time: 93s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 94s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
