#!/usr/bin/env bash
# Example "dcc_invoice_extraction" from dagster-community-components-cli/examples/dcc_invoice_extraction.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# When a PDF lands in s3://finance-inbox/invoices/, extract vendor name, invoice number, invoice
# date, due date, currency, line items and total into a typed schema. Validate that line items sum
# to the total within 1 cent. Load valid invoices into Snowflake table finance.invoices. Route
# invalid ones to finance.invoices_review with the reason. Add an asset check that fails if any
# invoice number is duplicated for the same vendor.
#
# An S3 sensor triggers a job that extracts each invoice PDF with an LLM into the typed schema.
# Reconciliation, plus a quality-check split, routes valid rows to finance.invoices and invalid
# rows (with the reason) to finance.invoices_review. A SQL asset check fails on duplicate (vendor,
# invoice number), and Slack alerts on failures. One gap: structured_document_extractor does not
# log prompt version, model, tokens and cost as asset metadata, so that requirement is only partly
# met (see assumptions).
#
# Before the first run, check these assumptions:
# - The extractor lists s3://finance-inbox/invoices/*.pdf itself and moves processed files to
# processed/. The sensor only triggers the job. If Dagster rejects the sensor's run_config for the
# asset op, switch the sensor to partition_mode: dynamic_partition.
# - LLM audit gap: the extractor has no fields for prompt version, tokens or cost. I tag the asset
# with model and prompt_version only. For full token and cost metadata, rebuild extraction as an
# agentic_pipeline `extract` step, which records cost, latency and tokens; this needs a
# PDF-to-text step first.
# - Invalid rows keep the extractor's _validation_status and _validation_issues columns, so
# _validation_issues serves as the reason. Tables use append so duplicates stay detectable; the
# nested line_items column may need JSON-stringifying (e.g. dataframe_flatten_nested_columns)
# before the Snowflake load.
# - Placeholders to replace: database FINANCE_DB, bucket region, the SNOWFLAKE_SQLALCHEMY_URL (a
# snowflake-sqlalchemy URL used by the check) and the Slack webhook. Add the duplicate check to
# Slack alerts via the sensor's `checks` field once you know its real name from `dg list defs`.
# - No human approval step is included since none was requested; invalid invoices land in the
# review table. Dagster+ runs need all env vars set under Deployment, Environment variables.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-invoice_extraction}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'Pillow>=9.0.0' 'boto3>=1.26.0' 'fsspec>=2024.0.0' 'litellm>=1.30.0' 'pandas' 'pandas>=2.0.0' 'pdfplumber>=0.7.0' 'requests' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/s3_monitor"
cat > "$DEFS/s3_monitor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.S3MonitorSensorComponent
attributes:
  sensor_name: finance_invoice_inbox
  bucket_name: finance-inbox
  prefix: invoices/
  key_pattern: '.*\.pdf$'
  job_name: invoice_ingest_job
  op_name: invoice_extracted
DCC_YAML

mkdir -p "$DEFS/structured_document_extractor"
cat > "$DEFS/structured_document_extractor/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/filter"
cat > "$DEFS/filter/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/sql_check"
cat > "$DEFS/sql_check/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SqlCheckComponent
attributes:
  asset_key: finance_invoices_load
  sql: |
    SELECT COUNT(*) = 0 AS no_duplicates FROM (
      SELECT vendor_name, invoice_number FROM finance.invoices
      GROUP BY vendor_name, invoice_number HAVING COUNT(*) > 1)
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
DCC_YAML

mkdir -p "$DEFS/asset_job"
cat > "$DEFS/asset_job/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: invoice_ingest_job
  asset_keys: [invoice_extracted, invoices_valid, invoices_invalid, finance_invoices_load, finance_invoices_review_load]
DCC_YAML

mkdir -p "$DEFS/failure_alert_sensor"
cat > "$DEFS/failure_alert_sensor/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: invoice_failures_to_slack
  assets: [invoice_extracted, finance_invoices_load, finance_invoices_review_load]
  notify_on_recovery: true
  slack:
    webhook_url_env_var: SLACK_WEBHOOK_URL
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
ask OPENAI_API_KEY 'used by Structured Document Extractor' 1
ask SNOWFLAKE_SQLALCHEMY_URL 'used by SQL Check' 1
ask SLACK_WEBHOOK_URL 'used by Failure Alert Sensor' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
