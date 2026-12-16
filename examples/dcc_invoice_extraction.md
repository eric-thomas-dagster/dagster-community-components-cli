# Invoice extraction: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Easy (prompt 3 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_invoice_extraction_demo.sh`](./setup_dcc_invoice_extraction_demo.sh)  
**Components:** `s3_monitor`, `structured_document_extractor`, `filter`, `dataframe_to_snowflake`, `sql_check`, `asset_job`, `failure_alert_sensor`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> When a PDF lands in s3://finance-inbox/invoices/, extract vendor name, invoice number, invoice date, due date, currency, line items and total into a typed schema. Validate that line items sum to the total within 1 cent. Load valid invoices into Snowflake table finance.invoices. Route invalid ones to finance.invoices_review with the reason. Add an asset check that fails if any invoice number is duplicated for the same vendor.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

An S3 sensor triggers a job that extracts each invoice PDF with an LLM into the typed schema. Reconciliation, plus a quality-check split, routes valid rows to finance.invoices and invalid rows (with the reason) to finance.invoices_review. A SQL asset check fails on duplicate (vendor, invoice number), and Slack alerts on failures. One gap: structured_document_extractor does not log prompt version, model, tokens and cost as asset metadata, so that requirement is only partly met (see assumptions).

| Component | Why |
|---|---|
| `s3_monitor` | Event-driven trigger: fires the ingest job when new PDFs appear under invoices/. |
| `structured_document_extractor` | LLM extracts the typed invoice fields from PDFs and validates that line items sum to the total within $0.01. |
| `filter` | Splits out rows that passed required-field and sum-to-total validation (a second instance keeps the failures). |
| `dataframe_to_snowflake` | Loads valid invoices into finance.invoices and invalid ones, with _validation_issues as the reason, into finance.invoices_review. |
| `sql_check` | Asset check that fails when any (vendor, invoice number) appears more than once. |
| `asset_job` | The job the sensor launches: extract, split, load both tables. |
| `failure_alert_sensor` | Slack alert when extraction or loads fail. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- The extractor lists s3://finance-inbox/invoices/*.pdf itself and moves processed files to processed/. The sensor only triggers the job. If Dagster rejects the sensor's run_config for the asset op, switch the sensor to partition_mode: dynamic_partition.
- LLM audit gap: the extractor has no fields for prompt version, tokens or cost. I tag the asset with model and prompt_version only. For full token and cost metadata, rebuild extraction as an agentic_pipeline `extract` step, which records cost, latency and tokens; this needs a PDF-to-text step first.
- Invalid rows keep the extractor's _validation_status and _validation_issues columns, so _validation_issues serves as the reason. Tables use append so duplicates stay detectable; the nested line_items column may need JSON-stringifying (e.g. dataframe_flatten_nested_columns) before the Snowflake load.
- Placeholders to replace: database FINANCE_DB, bucket region, the SNOWFLAKE_SQLALCHEMY_URL (a snowflake-sqlalchemy URL used by the check) and the Slack webhook. Add the duplicate check to Slack alerts via the sensor's `checks` field once you know its real name from `dg list defs`.
- No human approval step is included since none was requested; invalid invoices land in the review table. Dagster+ runs need all env vars set under Deployment, Environment variables.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_invoice_extraction_demo.sh -o setup_dcc_invoice_extraction_demo.sh
bash setup_dcc_invoice_extraction_demo.sh            # or: bash setup_dcc_invoice_extraction_demo.sh my_project_name
cd invoice_extraction && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `OPENAI_API_KEY` | Structured Document Extractor | yes |
| `SNOWFLAKE_SQLALCHEMY_URL` | SQL Check | yes |
| `SLACK_WEBHOOK_URL` | Failure Alert Sensor | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**S3 Monitor** (`s3_monitor`)

```yaml
type: dagster_community_components.S3MonitorSensorComponent
attributes:
  sensor_name: finance_invoice_inbox
  bucket_name: finance-inbox
  prefix: invoices/
  key_pattern: '.*\.pdf$'
  job_name: invoice_ingest_job
  op_name: invoice_extracted
```

**Structured Document Extractor** (`structured_document_extractor`)

```yaml
type: dagster_community_components.StructuredDocumentExtractorComponent
attributes:
  asset_name: invoice_extracted
  path: s3://finance-inbox/invoices/*.pdf
  document_type: invoice
  input_type: file
  model: gpt-4o
  api_key_env_var: OPENAI_API_KEY
  output_fields: [vendor_name, invoice_number, invoice_date, due_date, currency, line_items, total]
  additional_prompt: 'Dates as YYYY-MM-DD. line_items is a list of {description, quantity, unit_price, amount}; amount and total are plain numbers.'
  validation:
    required_fields: [vendor_name, invoice_number, invoice_date, currency, total]
    reconcile: {total_field: total, items_field: line_items, item_amount_key: amount, tolerance: 0.01}
    min_pass_rate: 0.9
  post_process: move
  post_process_dir: s3://finance-inbox/processed/
  llm_max_retries: 2
  group_name: finance_invoices
  asset_tags: {llm_model: gpt-4o, prompt_version: v1}
```

**Filter** (`filter`)

```yaml
type: dagster_community_components.FilterComponent
attributes:
  asset_name: invoices_valid
  upstream_asset_key: invoice_extracted
  condition: '_validation_status == "ok"'
  strict: true
  group_name: finance_invoices
---
type: dagster_community_components.FilterComponent
attributes:
  asset_name: invoices_invalid
  upstream_asset_key: invoice_extracted
  condition: '_validation_status == "ok"'
  negate: true
  strict: true
  group_name: finance_invoices
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: finance_invoices_load
  upstream_asset_key: invoices_valid
  database: FINANCE_DB
  table: finance.invoices
  if_exists: append
  merge_schema: true
  group_name: finance_invoices
---
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: finance_invoices_review_load
  upstream_asset_key: invoices_invalid
  database: FINANCE_DB
  table: finance.invoices_review
  if_exists: append
  merge_schema: true
  group_name: finance_invoices
```

**SQL Check** (`sql_check`)

```yaml
type: dagster_community_components.SqlCheckComponent
attributes:
  asset_key: finance_invoices_load
  sql: |
    SELECT COUNT(*) = 0 AS no_duplicates FROM (
      SELECT vendor_name, invoice_number FROM finance.invoices
      GROUP BY vendor_name, invoice_number HAVING COUNT(*) > 1)
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
```

**AssetJob** (`asset_job`)

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: invoice_ingest_job
  asset_keys: [invoice_extracted, invoices_valid, invoices_invalid, finance_invoices_load, finance_invoices_review_load]
```

**Failure Alert Sensor** (`failure_alert_sensor`)

```yaml
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: invoice_failures_to_slack
  assets: [invoice_extracted, finance_invoices_load, finance_invoices_review_load]
  notify_on_recovery: true
  slack:
    webhook_url_env_var: SLACK_WEBHOOK_URL
```

</details>

## How it was tested

- Agent time: 59s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 95s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
