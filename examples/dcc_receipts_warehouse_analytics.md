# Receipts in the warehouse for analytics: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Context receipts (prompt 49 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_receipts_warehouse_analytics_demo.sh`](./setup_dcc_receipts_warehouse_analytics_demo.sh)  
**Components:** `context_receipt_store`, `context_receipt_sync`, `sql_url_resource`, `freshness_check`, `enriched_dbt_project`, `failure_alert_sensor`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Use context_receipt_sync to land the five canonical receipt tables in Snowflake schema AI_RECEIPTS, incrementally. Build dbt models on top for: answers per day by agent, average chunks per answer, most-used and least-used chunks, outcome rate by context recipe version, and items retrieved but never used. Add a freshness check so the receipt tables are never more than 1 hour behind the store.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

The plan: a receipt store resource, `context_receipt_sync` into Snowflake `AI_RECEIPTS` every 10 minutes (cursor in `context_sync_state`), dbt models on top, a 60-minute freshness check, and Slack alerts. The dbt model column names are my assumptions and I haven't checked them against the real DDL.

| Component | Why |
|---|---|
| `context_receipt_store` | Registers the store the sync reads from; sync needs its resource key. |
| `context_receipt_sync` | Incrementally ships the five receipt tables plus context_sync_state to Snowflake via backend: sql. |
| `sql_url_resource` | Gives the freshness check a Snowflake SQLAlchemy engine from an env var. |
| `freshness_check` | Fails if the newest receipt in Snowflake is more than 60 minutes old. |
| `enriched_dbt_project` | dbt models on the receipt tables (answers/day by agent, chunks/answer, chunk usage, recipe outcome rate, unused items), with freshness and contract checks. |
| `failure_alert_sensor` | Posts to Slack when the sync, the freshness check or a dbt model fails, and on recovery. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- The sync only reads a store that its host can reach. SQLite is not shared across Dagster+ Serverless runs, so use a hosted store backend or run the sync where the store file lives.
- CONTEXT_RECEIPTS_SQL_URL looks like snowflake://user:pass@account/ANALYTICS/AI_RECEIPTS?warehouse=W&role=R. The Slack channel ID C0123ABCDEF is a placeholder, and SLACK_BOT_TOKEN is the bot token env var.
- dbt models in ./dbt read the five receipt tables as sources: answers_per_day_by_agent, avg_chunks_per_answer, chunk_usage (most/least used), outcome_rate_by_recipe_version, unused_retrieved_items. They are built from context_receipts, context_receipt_items, context_receipt_events and context_receipt_excluded. They need dbt-snowflake and a profiles.yml using env vars.
- The column names are guesses; check them against the DDL the sync creates: created_at on the receipts table, and recipe_version and agent in the receipt data or payload_json. Retrieved-but-never-used means items with no output_attached or positive outcome event.
- The freshness check measures lag against the newest receipt in Snowflake. With the 10-minute schedule, a 60-minute limit catches a stalled sync, but not a store with no new receipts. Add a dbt source freshness test if you want that case covered too.
- The `project` field on enriched_dbt_project is inherited from the base dbt component; I couldn't see it in the schema I fetched. If it fails, use the official dagster_dbt.DbtProjectComponent instead.
- There are no LLM steps in this pipeline, so prompt, model, token and cost metadata does not apply. No human approval step is included.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_receipts_warehouse_analytics_demo.sh -o setup_dcc_receipts_warehouse_analytics_demo.sh
bash setup_dcc_receipts_warehouse_analytics_demo.sh            # or: bash setup_dcc_receipts_warehouse_analytics_demo.sh my_project_name
cd receipts_warehouse_analytics && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `CONTEXT_RECEIPTS_SQL_URL` | Context Receipt Sync | yes |
| `SLACK_BOT_TOKEN` | Failure Alert Sensor | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Context Receipt Store** (`context_receipt_store`)

```yaml
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  database_path: ./context-receipts.sqlite3
```

**Context Receipt Sync** (`context_receipt_sync`)

```yaml
type: dagster_community_components.ContextReceiptSyncComponent
attributes:
  asset_name: context_receipt_sync
  store_resource_key: context_receipts
  backend: sql
  sql_url_env_var: CONTEXT_RECEIPTS_SQL_URL
  sql_dialect: snowflake
  dataset: ANALYTICS.AI_RECEIPTS
  batch_size: 5000
  max_batches: 20
  cron_schedule: '*/10 * * * *'
  kinds: [snowflake]
  retry_policy_max_retries: 2
```

**SQL URL Resource** (`sql_url_resource`)

```yaml
type: dagster_community_components.SQLUrlResourceComponent
attributes:
  resource_key: snowflake_sql
  connection_url_env_var: CONTEXT_RECEIPTS_SQL_URL
```

**Freshness Check** (`freshness_check`)

```yaml
type: dagster_community_components.FreshnessCheckComponent
attributes:
  asset_key: context_receipt_sync
  check_name: receipts_within_1h
  resource_key: snowflake_sql
  table_name: ANALYTICS.AI_RECEIPTS.context_receipts
  timestamp_column: created_at
  max_lag_minutes: 60
  warn_lag_minutes: 30
```

**Enriched dbt Project** (`enriched_dbt_project`)

```yaml
type: dagster_community_components.EnrichedDbtProjectComponent
attributes:
  project: '{{ project_root }}/dbt'
  derive_freshness_policies: true
  emit_contract_checks: true
```

**Failure Alert Sensor** (`failure_alert_sensor`)

```yaml
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: receipts_alerts
  assets: [context_receipt_sync]
  checks: ['context_receipt_sync:receipts_within_1h']
  notify_on_recovery: true
  slack:
    bot_token_env_var: SLACK_BOT_TOKEN
    channel: C0123ABCDEF
```

</details>

## How it was tested

- Agent time: 24s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 119s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
