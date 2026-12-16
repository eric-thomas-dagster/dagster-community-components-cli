#!/usr/bin/env bash
# Example "dcc_stale_data_decisions" from dagster-community-components-cli/examples/dcc_stale_data_decisions.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# The customer_360 asset had a data-quality failure that went unnoticed from 2026-12-01 to
# 2026-12-04. Build an asset that lists every agent output in the deployment (answers,
# classifications, summaries, emails drafted) produced during that window that read customer_360,
# along with which customer_360 materialization each one used. Flag outputs that were sent
# externally.
#
# The project has four assets. Two pull Dagster+ asset events and run records, one joins them into
# a report, and one writes the report to ANALYTICS.AUDIT.CUSTOMER_360_IMPACTED_OUTPUTS in
# Snowflake. The report lists every `agents`-group output materialized 2026-12-01 to 2026-12-04
# that recorded a `customer_360_materialization_id`. Each row carries the customer_360
# materialization it used and a `sent_externally` flag. I haven't run any of the YAML, and the
# GraphQL query and `op: sql` flattening below are the most likely places to need a tweak.
#
# Before the first run, check these assumptions:
# - Window is 2026-12-01 00:00 UTC to 2026-12-05 00:00 UTC (the end of 12-04), hard-coded as epoch
# ms in the SQL filter and in the GraphQL `beforeTimestampMillis`. Change both together to re-run
# for another window.
# - Agents write `customer_360_materialization_id`, `sent_externally` (the string 'true'),
# `prompt_version` and `model` as text metadata on their materializations. The id is assumed to be
# the Dagster run id of the customer_360 materialization. If it is a different id, change the join
# `c.c360_run_id = a.c360_mat_id`. Rows with no match show `customer_360_materialization_unmatched
# = true`.
# - The component docs call the default events query a best guess, so I replaced it with an
# `assetNodes` query. Per asset it fetches at most 2,000 materializations before the window end.
# Raise the limit if an agent asset has more than that in the period, and check the query in your
# Dagster+ GraphQL playground.
# - The `op: sql` step uses DuckDB `unnest` and `list_filter` on the nested materialization data.
# Non-text metadata entries come back as `{label}` with no `text` key, which may trip DuckDB's
# type inference. If `dg check defs` or the first run fails on it, replace that step with a short
# `python_asset`. I also guessed `kind: upstream_asset` and `kind: ref` for the step sources, so
# run `dg check defs` before the first run.
# - dataframe_to_snowflake has no `schema` field. I put the schema in the table name
# (`AUDIT.CUSTOMER_360_IMPACTED_OUTPUTS`) with `database: ANALYTICS`. If that doesn't resolve,
# register a `snowflake_resource` with schema AUDIT and set `resource_key` on the sink.
# - Slack is skipped, as you asked. No LLM step runs here, so there is no prompt version, model,
# token or cost to log. The report only surfaces the `prompt_version` and `model` your agents
# already recorded.
# - Placeholders: the Dagster+ org comes from env var DAGSTER_PLUS_ORG, and the deployment is
# assumed to be `prod`. Snowflake uses the default SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER and
# SNOWFLAKE_PASSWORD env vars. The Dagster+ token is read from DAGSTER_PLUS_USER_TOKEN.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-stale_data_decisions}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'aws-encryption-sdk' 'duckdb' 'pandas' 'requests' 'snowflake-connector-python[pandas]>=3.4.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/dagster_plus_asset_events_ingestion"
cat > "$DEFS/dagster_plus_asset_events_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DagsterPlusAssetEventsIngestionComponent
attributes:
  asset_name: dagster_plus_asset_events
  endpoint_url: 'https://{{ env.DAGSTER_PLUS_ORG }}.dagster.cloud/prod/graphql'
  result_path: assetNodes
  lookback_minutes: null
  group_name: customer_360_audit
  query: |
    query {
      assetNodes {
        assetKey { path }
        groupName
        assetMaterializations(limit: 2000, beforeTimestampMillis: "1796428800000") {
          runId
          timestamp
          stepKey
          metadataEntries {
            label
            ... on TextMetadataEntry { text }
          }
        }
      }
    }
DCC_YAML

mkdir -p "$DEFS/dagster_plus_run_events_ingestion"
cat > "$DEFS/dagster_plus_run_events_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DagsterPlusRunEventsIngestionComponent
attributes:
  asset_name: dagster_plus_runs
  endpoint_url: 'https://{{ env.DAGSTER_PLUS_ORG }}.dagster.cloud/prod/graphql'
  lookback_minutes: null
  max_records: 50000
  cursor_record_field: runId
  group_name: customer_360_audit
DCC_YAML

mkdir -p "$DEFS/pandas_pipeline"
cat > "$DEFS/pandas_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: customer_360_impacted_outputs
  group_name: customer_360_audit
  description: Agent outputs materialized 2026-12-01..2026-12-04 that read customer_360, with the customer_360 materialization each used. sent_externally flags outputs sent outside the company.
  include_preview_metadata: true
  primary_step: report
  steps:
    - id: events
      source:
        kind: upstream_asset
        upstream_asset_key: dagster_plus_asset_events
      operations:
        - op: sql
          sql: |
            WITH x AS (
              SELECT assetKey, groupName, unnest(assetMaterializations) AS m FROM self
            )
            SELECT
              array_to_string(assetKey.path, '/') AS asset_key,
              groupName AS group_name,
              m.runId AS run_id,
              m.stepKey AS step_key,
              CAST(m.timestamp AS BIGINT) AS ts_ms,
              epoch_ms(CAST(m.timestamp AS BIGINT)) AS materialized_at,
              list_filter(m.metadataEntries, e -> e.label = 'customer_360_materialization_id')[1].text AS c360_mat_id,
              list_filter(m.metadataEntries, e -> e.label = 'sent_externally')[1].text AS sent_externally_raw,
              list_filter(m.metadataEntries, e -> e.label = 'prompt_version')[1].text AS prompt_version,
              list_filter(m.metadataEntries, e -> e.label = 'model')[1].text AS model
            FROM x
    - id: c360
      source:
        kind: ref
        ref: events
      operations:
        - op: filter
          predicate: "asset_key = 'customer_360'"
        - op: select
          columns: [run_id, materialized_at]
        - op: rename
          mapping:
            run_id: c360_run_id
            materialized_at: c360_materialized_at
    - id: runs
      source:
        kind: upstream_asset
        upstream_asset_key: dagster_plus_runs
      operations:
        - op: select
          columns: [runId, jobName, status]
        - op: rename
          mapping:
            runId: agent_run_id
            jobName: agent_job_name
            status: agent_run_status
    - id: agent_reads
      source:
        kind: ref
        ref: events
      operations:
        - op: filter
          predicate: "group_name = 'agents' AND c360_mat_id IS NOT NULL AND ts_ms >= 1796083200000 AND ts_ms < 1796428800000"
    - id: report
      source:
        kind: ref
        ref: agent_reads
      operations:
        - op: sql
          sql: |
            SELECT
              a.asset_key AS agent_output_asset,
              a.step_key,
              a.run_id AS agent_run_id,
              r.agent_job_name,
              r.agent_run_status,
              a.materialized_at AS output_materialized_at,
              a.prompt_version,
              a.model,
              a.c360_mat_id AS customer_360_materialization_id,
              c.c360_materialized_at AS customer_360_materialized_at,
              (c.c360_run_id IS NULL) AS customer_360_materialization_unmatched,
              COALESCE(lower(a.sent_externally_raw) = 'true', FALSE) AS sent_externally
            FROM self a
            LEFT JOIN c360 c ON c.c360_run_id = a.c360_mat_id
            LEFT JOIN runs r ON r.agent_run_id = a.run_id
            ORDER BY sent_externally DESC, output_materialized_at
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: customer_360_impacted_outputs_snowflake
  upstream_asset_key: customer_360_impacted_outputs
  database: ANALYTICS
  table: AUDIT.CUSTOMER_360_IMPACTED_OUTPUTS
  if_exists: replace
  group_name: customer_360_audit
  description: Incident report table of agent outputs that read customer_360 between 2026-12-01 and 2026-12-04.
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
ask DAGSTER_PLUS_ORG 'used by Dagster Plus Asset Events Ingestion' 0

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
