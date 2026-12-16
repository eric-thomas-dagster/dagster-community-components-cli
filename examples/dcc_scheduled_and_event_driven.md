# Scheduled and event-driven at once: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Canvas-hard (prompt 30 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_scheduled_and_event_driven_demo.sh`](./setup_dcc_scheduled_and_event_driven_demo.sh)  
**Components:** `snowflake_resource`, `python_callable_asset`, `asset_job`, `python_sensor`, `cron_schedule`, `failure_alert_sensor`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> The product_catalog_enrichment asset should do a full refresh nightly at 1am, and also update individual products within 5 minutes when a webhook from Shopify signals a product change. Event-driven updates must not be redone by the nightly run unless the product changed again, and the nightly run must not overwrite a newer event-driven update.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

One `product_catalog_enrichment` asset runs in two modes. A 1am nightly schedule launches `full` mode. A sensor launches `event` mode within about a minute of a Shopify webhook reaching SQS, so it meets the 5-minute target. A Snowflake state table keyed by product (the Shopify `updated_at` that was enriched) makes both rules hold: the nightly run skips products already enriched at their current version, and a guarded MERGE never lets an older result overwrite a newer one.

| Component | Why |
|---|---|
| `snowflake_resource` | Shared Snowflake connection for the enrichment callable, which holds the state table and the catalog table. |
| `python_callable_asset` | Hosts product_catalog_enrichment: full and event modes, per-product freshness guard, LLM enrichment and run metadata, all in one asset. |
| `asset_job` | Two jobs over the same asset. The event job has no tag (event mode). The full-refresh job is tagged so the asset runs in full mode. |
| `python_sensor` | Checks SQS every 30s and launches event mode when messages are waiting. It never consumes messages, so a failed run loses nothing. |
| `cron_schedule` | Nightly 1am full refresh of the tagged full-refresh job. if_running skips the tick if a run is still active. |
| `failure_alert_sensor` | Posts to Slack when either the nightly or the event-driven runs of the enrichment asset fail. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- You must write two small Python modules, which the registry does not generate: `catalog/enrichment.py:enrich_products` and `catalog/sensors.py:queue_has_product_events`. Both are plain functions, roughly 60-100 lines.
- The run mode comes from the run tag `enrichment_mode`, which each job sets (`full` or `event`). The callable reads it from the run context. If no tag is present, treat the run as event mode.
- Event mode: the asset drains SQS itself, in batches of 10, and deletes each message only after its Snowflake MERGE commits. A failed run therefore loses no events. Configure a DLQ on the queue.
- Full mode: the asset pulls products from Shopify. It skips any product whose Shopify `updated_at` is not newer than the watermark in the state table. The Snowflake MERGE only writes when the incoming `updated_at` is greater than the stored one, so a stale nightly row can never overwrite a newer event-driven row. An event for an unchanged product is skipped the same way.
- The state table has one row per product: product_id, source_updated_at, enriched_at, content_hash, prompt_version and mode. A prompt version bump forces re-enrichment. For LLM metadata the callable calls `dg.AssetExecutionContext.get().add_output_metadata(...)` to record prompt_version, model, input/output tokens and cost_usd. I did not verify that this call works inside the callable.
- Shopify webhooks (products/update, products/create) reach SQS via EventBridge or API Gateway -> SQS. The sensor callable should skip a tick if an `enrich_on_event` run is already active. Set a concurrency limit of 1 for the pool `catalog_enrichment` in Dagster+ so full and event runs never overlap.
- Placeholders to replace: Snowflake database/schema/table names, the Slack channel ID, the timezone (UTC assumed), and the model (the default is `anthropic/claude-sonnet-5-5` via LiteLLM). No human approval step is included, since none was requested.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_scheduled_and_event_driven_demo.sh -o setup_dcc_scheduled_and_event_driven_demo.sh
bash setup_dcc_scheduled_and_event_driven_demo.sh            # or: bash setup_dcc_scheduled_and_event_driven_demo.sh my_project_name
cd scheduled_and_event_driven && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Snowflake Resource |  |
| `SNOWFLAKE_USER` | Snowflake Resource |  |
| `SNOWFLAKE_PASSWORD` | Snowflake Resource | yes |
| `SHOPIFY_EVENTS_QUEUE_URL` | PythonCallableAsset | yes |
| `SLACK_BOT_TOKEN` | Failure Alert Sensor | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Snowflake Resource** (`snowflake_resource`)

```yaml
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse: TRANSFORM_WH
  database: ANALYTICS
  schema_name: CATALOG
  role: DAGSTER_ROLE
```

**PythonCallableAsset** (`python_callable_asset`)

```yaml
type: dagster_community_components.PythonCallableAssetComponent
attributes:
  asset_key: product_catalog_enrichment
  callable_path: catalog.enrichment:enrich_products
  context_mode: none
  pool: catalog_enrichment
  group_name: catalog
  kinds: [python, snowflake]
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 30
  kwargs:
    queue_url_env_var: SHOPIFY_EVENTS_QUEUE_URL
    target_table: ANALYTICS.CATALOG.PRODUCT_ENRICHED
    state_table: ANALYTICS.CATALOG.PRODUCT_ENRICHMENT_STATE
    prompt_version: v1
    model: anthropic/claude-sonnet-5-5
  description: Nightly full refresh plus SQS-driven per-product updates, guarded by a per-product Shopify updated_at watermark.
```

**AssetJob** (`asset_job`)

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: enrich_on_event
  asset_keys: [product_catalog_enrichment]
  description: Event-mode run. The asset drains the Shopify change queue.
  tags:
    enrichment_mode: event
```

**AssetJob** (`asset_job`)

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: product_catalog_full_refresh
  asset_keys: [product_catalog_enrichment]
  description: Full-mode run over every Shopify product, skipping products already enriched at their current version.
  tags:
    enrichment_mode: full
```

**Python Sensor** (`python_sensor`)

```yaml
type: dagster_community_components.PythonSensorComponent
attributes:
  sensor_name: shopify_product_change_sensor
  callable_path: catalog.sensors:queue_has_product_events
  job_name: enrich_on_event
  mode: trigger
  fire_mode: every_true_tick
  minimum_interval_seconds: 30
  default_status: running
  kwargs:
    queue_url_env_var: SHOPIFY_EVENTS_QUEUE_URL
    job_name: enrich_on_event
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: product_catalog_nightly_full_refresh
  cron_expression: "0 1 * * *"
  execution_timezone: UTC
  existing_job_name: product_catalog_full_refresh
  default_status: RUNNING
  if_running: skip
```

**Failure Alert Sensor** (`failure_alert_sensor`)

```yaml
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: notify_catalog_enrichment_failures
  assets: [product_catalog_enrichment]
  label: Product catalog enrichment
  notify_on_recovery: true
  slack:
    bot_token_env_var: SLACK_BOT_TOKEN
    channel: C0123ABCDEF
```

</details>

## How it was tested

- Agent time: 80s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 166s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
