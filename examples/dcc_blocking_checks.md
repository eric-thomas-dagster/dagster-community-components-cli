# Checks that block downstream agents: a pipeline built from one prompt

**Built by:** Claude Code with the [dagster-community-components skill](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills/dagster-community-components), from the prompt below, taking sensible defaults instead of asking.  
**Tier:** Canvas-hard (prompt 28 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_blocking_checks_demo.sh`](./setup_dcc_blocking_checks_demo.sh)  
**Components:** `database_query`, `enhanced_data_quality_checks`, `litellm_batch_completion`, `cron_schedule`, `failure_alert_sensor`, `event_automation`, `python_asset`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Add blocking asset checks to raw_orders: no null order IDs, amounts between 0 and 100,000, and row count within 30% of the 7-day average. If any check fails, the downstream order_risk_agent asset must not run for that partition, and a Slack alert goes to #data-incidents with the failing check and sample rows. When the data is fixed and checks pass, the agent runs automatically.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

raw_orders is a daily-partitioned Snowflake read (database_query) that a 06:00 UTC schedule loads each day. Three blocking, ERROR-severity, per-partition checks run with it: non-null order_id, amount in [0, 100000], and row count within 30% of the warehouse's prior 7-day daily average. order_risk_agent (litellm_batch_completion with Claude, which logs model, prompt version, tokens and cost) has the automation condition eager() AND all_deps_blocking_checks_passed(). It never runs for a partition whose checks failed, and it runs automatically once the partition is reloaded and passes. A failing check posts to #data-incidents (failure_alert_sensor, with a recovery notice), and an event_automation trigger runs a python_asset that posts sample offending rows and the 7-day counts to the same channel.

| Component | Why |
|---|---|
| `database_query` | Defines raw_orders itself: a daily-partitioned Snowflake read (one day per partition via :partition_date) that also builds the order_summary text the agent reads and the warehouse-computed 7-day average row count the volume check compares against. |
| `enhanced_data_quality_checks` | Three blocking, ERROR-severity, per-partition asset checks on raw_orders: no null order_id, amount between 0 and 100,000, and row count within 30% of the prior 7-day daily average. |
| `litellm_batch_completion` | order_risk_agent scores each order's risk with Claude per daily partition, logs llm/model, llm/prompt_version, tokens and cost as metadata, and its eager + all_deps_blocking_checks_passed automation condition keeps it from running on a partition until every blocking check passes, then runs it automatically. |
| `cron_schedule` | Loads yesterday's raw_orders partition at 06:00 UTC, and its checks run in the same run. The agent isn't in this job, so it's started only by its automation condition. |
| `failure_alert_sensor` | Posts to #data-incidents (through that channel's incoming webhook) naming the failing check, with the run link and what launched it, and posts again when the check recovers. |
| `event_automation` | When any of the three raw_orders checks fails, it materializes raw_orders_failing_samples (throttled to once per 15 minutes). |
| `python_asset` | Possible component gap: posts sample offending rows (null order_id or out-of-range amount) plus the 7-day row counts for the failed day to #data-incidents, because no alert component includes sample rows. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Warehouse is Snowflake: orders live in ANALYTICS.RAW.ORDERS with columns order_id, customer_id, order_date, amount, currency, status, ship_country, payment_method. Replace the table and column names with yours (they appear in raw_orders and in raw_orders_failing_samples' params/SQL).
- SNOWFLAKE_DATABASE_URL: a snowflake-sqlalchemy URL (snowflake://user:pass@account/DB/SCHEMA?warehouse=...&role=...), set in .env locally and under Deployment > Environment variables in Dagster+. The project adds snowflake-sqlalchemy as a dependency.
- Daily partitions in UTC, starting 2026-11-01. The schedule runs at 06:00 UTC for the previous day. Change partition_start in the four places it appears (raw_orders, raw_orders_checks partitions_def, order_risk_agent, raw_orders_schedule) together, since they must match.
- 'Within 30% of the 7-day average' means the partition's row count vs the average daily count of the 7 calendar days before it, computed in Snowflake (prev_7d_avg_rows in raw_orders' SQL) and checked by a custom_dataframe_check. Before choosing this I tried enhanced_data_quality_checks' percent_delta. A local test showed its max_delta is ignored (the threshold is fixed at 20%), and its baseline also counts values from earlier failed evaluations.
- The checks are partitioned explicitly with partitions_def: {type: daily, start_date: 2026-11-01}. Inheriting partitioning from the sibling asset (as the README describes) only works when selections is used, not with assets:.
- Blocking needs severity ERROR: Dagster skips downstream assets only for ERROR-severity blocking checks, so all three are ERROR. I tested in-process with stub data on an ephemeral instance: null id + 200,000 amount failed two checks and skipped a downstream asset; +25% rows passed; -40% rows failed.
- 'The agent runs automatically when the data is fixed': order_risk_agent's automation condition is eager() & all_deps_blocking_checks_passed() (set through post_processing in its defs.yaml). Rematerializing the fixed raw_orders partition, or rerunning its checks until they pass, launches the agent for that partition. The Dagster automation condition sensor (default_automation_condition_sensor) must be on: it is in Dagster+, and locally under Automation in the UI. eager() only acts on the latest daily partition. Fixed older partitions need a backfill of order_risk_agent.
- database_query and litellm_batch_completion each add a non-blocking column_schema_change check to their asset (raw_orders, order_risk_agent) automatically. It doesn't block anything.
- Slack: SLACK_DATA_INCIDENTS_WEBHOOK_URL is an incoming-webhook URL bound to #data-incidents (create it in a Slack app with Incoming Webhooks). A webhook avoids needing the channel ID. To use a bot token instead, set slack.bot_token_env_var plus channel to the channel ID (C0...) in failure_alert_sensor.
- Gap: failure_alert_sensor names the failing check and run but not the partition or sample rows, and event_automation's asset_check_failed trigger doesn't give the partition key. So raw_orders_failing_samples is a python_asset (possible component gap) that assumes the failed partition is yesterday (UTC). For a backfill of an older day its samples are for the wrong day. One incident sends two Slack messages (the alert, then the samples).
- order_risk_agent model: anthropic/claude-sonnet-5-5, ANTHROPIC_API_KEY env var, prompt_version order-risk-v1, temperature 0, max_tokens 300. It returns JSON {risk_score, risk_level, reasons} per order in the risk_assessment column. llm/model, llm/prompt_version, llm/input_tokens, llm/output_tokens and llm/cost_usd are logged as materialization metadata by the component.
- Storage: assets pass DataFrames through Dagster's default IO manager. That's fine locally and on Dagster+ (which persists IO manager storage), but for production consider a Snowflake IO manager (snowflake_io_manager) or a sinks: entry on raw_orders.
- Sensors and the schedule start RUNNING. Dummy values only in .env. Nothing was materialized against Snowflake, no LLM was called and no Slack message was sent: only dg check defs plus an in-process check test with stub data.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_blocking_checks_demo.sh -o setup_dcc_blocking_checks_demo.sh
bash setup_dcc_blocking_checks_demo.sh            # or: bash setup_dcc_blocking_checks_demo.sh my_project_name
cd blocking_checks && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_DATABASE_URL` | Database Query | yes |
| `ANTHROPIC_API_KEY` | LiteLLM Batch Completion | yes |
| `SLACK_DATA_INCIDENTS_WEBHOOK_URL` | Failure Alert Sensor | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: raw_orders
  description: One day of orders read from the Snowflake warehouse (daily partitions, UTC).
  group_name: orders_quality
  database_url_env_var: SNOWFLAKE_DATABASE_URL
  query: |
    SELECT
      order_id,
      customer_id,
      order_date,
      amount,
      currency,
      status,
      ship_country,
      payment_method,
      'Order ' || COALESCE(TO_VARCHAR(order_id), '(missing id)')
        || ' | customer ' || COALESCE(TO_VARCHAR(customer_id), '(unknown)')
        || ' | amount ' || COALESCE(TO_VARCHAR(amount), '(none)') || ' ' || COALESCE(currency, '')
        || ' | status ' || COALESCE(status, '')
        || ' | ship to ' || COALESCE(ship_country, '')
        || ' | paid by ' || COALESCE(payment_method, '') AS order_summary,
      (SELECT COUNT(*) / 7.0
         FROM ANALYTICS.RAW.ORDERS prev
        WHERE prev.order_date >= DATEADD(day, -7, :partition_date)
          AND prev.order_date < :partition_date) AS prev_7d_avg_rows
    FROM ANALYTICS.RAW.ORDERS
    WHERE order_date >= :partition_date
      AND order_date < DATEADD(day, 1, :partition_date)
  partition_type: daily
  partition_start: "2026-11-01"
  partition_date_column: order_date
  kinds: [snowflake]
  include_preview_metadata: true
  preview_rows: 10
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 30
```

**Enhanced Data Quality Checks** (`enhanced_data_quality_checks`)

```yaml
type: dagster_community_components.EnhancedDataQualityChecks
attributes:
  assets:
    raw_orders:
      data_source_type: dataframe
      partitions_def:
        type: daily
        start_date: "2026-11-01"
      null_check:
        - name: raw_orders_order_id_not_null
          column: order_id
          severity: ERROR
          blocking: true
      range_check:
        - name: raw_orders_amount_in_range
          column: amount
          min_value: 0
          max_value: 100000
          severity: ERROR
          blocking: true
      custom_dataframe_check:
        - name: raw_orders_row_count_vs_7d_avg
          description: Row count of the partition is within 30% of the average daily count over the 7 days before it (prev_7d_avg_rows comes from the warehouse in raw_orders' SQL).
          python_code: "abs(len(df) - float(df['prev_7d_avg_rows'].iloc[0])) <= 0.30 * float(df['prev_7d_avg_rows'].iloc[0])"
          expected_result: true
          comparison: equals
          severity: ERROR
          blocking: true
```

**LiteLLM Batch Completion** (`litellm_batch_completion`)

```yaml
type: dagster_community_components.LitellmBatchCompletionComponent
attributes:
  asset_name: order_risk_agent
  description: Scores each order's fraud / fulfilment risk with Claude. Runs per daily partition only after every blocking check on raw_orders passes.
  group_name: orders_quality
  upstream_asset_key: raw_orders
  text_column: order_summary
  output_column: risk_assessment
  model: anthropic/claude-sonnet-5-5
  api_key_env_var: ANTHROPIC_API_KEY
  prompt_version: order-risk-v1
  system_prompt: >-
    You are an order risk analyst. Assess the fraud and fulfilment risk of one e-commerce order.
    Reply with JSON only, shaped {"risk_score": <0-100 integer>, "risk_level": "low" | "medium" | "high",
    "reasons": [<up to 3 short strings>]}. Base the score only on the fields given; never invent facts.
  prompt_template: "Order: {order_summary}"
  max_tokens: 300
  temperature: 0.0
  max_workers: 8
  partition_type: daily
  partition_start: "2026-11-01"
  partition_date_column: order_date
  kinds: [anthropic]
post_processing:
  assets:
    - target: "*"
      attributes:
        automation_condition: "{{ dg.AutomationCondition.eager().__and__(dg.AutomationCondition.all_deps_blocking_checks_passed()) }}"
```

**Cron Schedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: raw_orders_daily
  description: Loads yesterday's raw_orders partition; its blocking checks run in the same run. order_risk_agent follows through its automation condition.
  asset_keys: [raw_orders]
  cron_expression: "0 6 * * *"
  partition_type: daily
  partition_start: "2026-11-01"
  partition_timezone: UTC
  default_status: RUNNING
```

**Failure Alert Sensor** (`failure_alert_sensor`)

```yaml
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: notify_raw_orders_checks
  label: raw_orders data quality
  checks:
    - "raw_orders:raw_orders_order_id_not_null"
    - "raw_orders:raw_orders_amount_in_range"
    - "raw_orders:raw_orders_row_count_vs_7d_avg"
  assets: [raw_orders]
  notify_on_recovery: true
  slack:
    webhook_url_env_var: SLACK_DATA_INCIDENTS_WEBHOOK_URL
    mention: "<!here>"
  default_status: running
```

**Event Automation** (`event_automation`)

```yaml
type: dagster_community_components.EventAutomationComponent
attributes:
  name: raw_orders_failing_samples_trigger
  description: When any raw_orders blocking check fails, materialize raw_orders_failing_samples (posts sample rows to Slack).
  default_status: running
  when:
    - type: asset_check_failed
      asset_keys: [raw_orders]
      check_names:
        - raw_orders_order_id_not_null
        - raw_orders_amount_in_range
        - raw_orders_row_count_vs_7d_avg
      throttle:
        min_seconds_between_fires: 900
        strategy: silence
  then:
    - type: materialize
      asset_keys: [raw_orders_failing_samples]
```

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: raw_orders_failing_samples
  description: On a raw_orders check failure, posts sample offending rows and the 7-day row counts to #data-incidents.
  group_name: orders_quality
  deps: [raw_orders]
  params:
    db_url_env_var: SNOWFLAKE_DATABASE_URL
    slack_webhook_env_var: SLACK_DATA_INCIDENTS_WEBHOOK_URL
    table: ANALYTICS.RAW.ORDERS
    sample_rows: 10
    min_amount: 0
    max_amount: 100000
    max_row_count_delta_pct: 30
  timeout_seconds: 120
  code: |
    import os
    import datetime as _dt
    import pandas as pd
    import requests
    import sqlalchemy as sa

    day = (_dt.datetime.now(_dt.timezone.utc).date() - _dt.timedelta(days=1)).isoformat()
    engine = sa.create_engine(os.environ[params["db_url_env_var"]])
    table = params["table"]
    bad = pd.read_sql(sa.text(
        f"SELECT order_id, customer_id, order_date, amount, currency, status FROM {table} "
        "WHERE order_date >= :d AND order_date < DATEADD(day, 1, :d) "
        "AND (order_id IS NULL OR amount IS NULL OR amount < :lo OR amount > :hi) "
        "LIMIT :n"),
        engine, params={"d": day, "lo": params["min_amount"], "hi": params["max_amount"], "n": params["sample_rows"]})
    counts = pd.read_sql(sa.text(
        f"SELECT CAST(order_date AS DATE) AS day, COUNT(*) AS n FROM {table} "
        "WHERE order_date >= DATEADD(day, -7, :d) AND order_date < DATEADD(day, 1, :d) "
        "GROUP BY 1 ORDER BY 1"),
        engine, params={"d": day})
    counts["day"] = counts["day"].astype(str)
    today = int(counts.loc[counts["day"] == day, "n"].sum())
    prior = counts.loc[counts["day"] != day, "n"]
    avg7 = float(prior.mean()) if len(prior) else 0.0
    delta = abs(today - avg7) / avg7 * 100 if avg7 else 0.0

    lines = [f":rotating_light: raw_orders checks failed for partition {day}; order_risk_agent is blocked for it.",
             f"Row count {today} vs 7-day average {avg7:.0f} ({delta:.1f}% off, limit {params['max_row_count_delta_pct']}%)."]
    if len(bad):
        lines.append(f"Sample rows with a null order_id or amount outside {params['min_amount']}-{params['max_amount']}:")
        lines.append("```" + bad.to_string(index=False, max_colwidth=40) + "```")
    else:
        lines.append("No rows with a null order_id or out-of-range amount (the row-count check is the one failing).")
    lines.append("Fix the data and re-materialize the partition; order_risk_agent runs automatically once all checks pass.")
    text = "\n".join(lines)
    resp = requests.post(os.environ[params["slack_webhook_env_var"]], json={"text": text}, timeout=30)
    resp.raise_for_status()
    result = {"partition": day, "sample_rows": len(bad), "row_count": today, "avg_7d": avg7, "delta_pct": round(delta, 1)}
```

</details>

## How it was tested

- Build time: 1199s (Claude Code + skill, including its own `dg check defs` loop).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 122s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
