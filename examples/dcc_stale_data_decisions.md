# Which agent decisions used stale or bad data?: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Canvas-hard (prompt 26 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_stale_data_decisions_demo.sh`](./setup_dcc_stale_data_decisions_demo.sh)  
**Components:** `dagster_plus_asset_events_ingestion`, `dagster_plus_run_events_ingestion`, `pandas_pipeline`, `dataframe_to_snowflake`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> The customer_360 asset had a data-quality failure that went unnoticed from 2026-12-01 to 2026-12-04. Build an asset that lists every agent output in the deployment (answers, classifications, summaries, emails drafted) produced during that window that read customer_360, along with which customer_360 materialization each one used. Flag outputs that were sent externally.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- What is your Dagster+ GraphQL endpoint (org and deployment)? → **https://<org>.dagster.cloud/prod/graphql**
- How do I recognise an agent output asset? → **Asset group name 'agents'**
- How does an agent output record which customer_360 materialization it read? → **Metadata key customer_360_materialization_id**
- What marks an output as sent externally? → **Metadata flag sent_externally=true**
- Which Slack channel ID should the summary go to? → **none (skip the Slack summary)**
- Which Snowflake database and schema should the report table go to? → **ANALYTICS.AUDIT**

## What the agent built

The project has four assets. Two pull Dagster+ asset events and run records, one joins them into a report, and one writes the report to ANALYTICS.AUDIT.CUSTOMER_360_IMPACTED_OUTPUTS in Snowflake. The report lists every `agents`-group output materialized 2026-12-01 to 2026-12-04 that recorded a `customer_360_materialization_id`. Each row carries the customer_360 materialization it used and a `sent_externally` flag. I haven't run any of the YAML, and the GraphQL query and `op: sql` flattening below are the most likely places to need a tweak.

| Component | Why |
|---|---|
| `dagster_plus_asset_events_ingestion` | Pulls every asset's materializations, with run id, timestamp and metadata, from Dagster+ GraphQL. This is the evidence of which agent outputs used which customer_360 materialization. |
| `dagster_plus_run_events_ingestion` | Pulls run records (job name, status, tags) so each flagged output shows which run produced it. |
| `pandas_pipeline` | Does the whole analysis in one asset: flatten the events, keep agent outputs that read customer_360 in the window, join to the customer_360 materialization and the run, and flag external sends. |
| `dataframe_to_snowflake` | Lands the audit report in Snowflake at ANALYTICS.AUDIT so it can be queried and shared. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Window is 2026-12-01 00:00 UTC to 2026-12-05 00:00 UTC (the end of 12-04), hard-coded as epoch ms in the SQL filter and in the GraphQL `beforeTimestampMillis`. Change both together to re-run for another window.
- Agents write `customer_360_materialization_id`, `sent_externally` (the string 'true'), `prompt_version` and `model` as text metadata on their materializations. The id is assumed to be the Dagster run id of the customer_360 materialization. If it is a different id, change the join `c.c360_run_id = a.c360_mat_id`. Rows with no match show `customer_360_materialization_unmatched = true`.
- The component docs call the default events query a best guess, so I replaced it with an `assetNodes` query. Per asset it fetches at most 2,000 materializations before the window end. Raise the limit if an agent asset has more than that in the period, and check the query in your Dagster+ GraphQL playground.
- The `op: sql` step uses DuckDB `unnest` and `list_filter` on the nested materialization data. Non-text metadata entries come back as `{label}` with no `text` key, which may trip DuckDB's type inference. If `dg check defs` or the first run fails on it, replace that step with a short `python_asset`. I also guessed `kind: upstream_asset` and `kind: ref` for the step sources, so run `dg check defs` before the first run.
- dataframe_to_snowflake has no `schema` field. I put the schema in the table name (`AUDIT.CUSTOMER_360_IMPACTED_OUTPUTS`) with `database: ANALYTICS`. If that doesn't resolve, register a `snowflake_resource` with schema AUDIT and set `resource_key` on the sink.
- Slack is skipped, as you asked. No LLM step runs here, so there is no prompt version, model, token or cost to log. The report only surfaces the `prompt_version` and `model` your agents already recorded.
- Placeholders: the Dagster+ org comes from env var DAGSTER_PLUS_ORG, and the deployment is assumed to be `prod`. Snowflake uses the default SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER and SNOWFLAKE_PASSWORD env vars. The Dagster+ token is read from DAGSTER_PLUS_USER_TOKEN.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_stale_data_decisions_demo.sh -o setup_dcc_stale_data_decisions_demo.sh
bash setup_dcc_stale_data_decisions_demo.sh            # or: bash setup_dcc_stale_data_decisions_demo.sh my_project_name
cd stale_data_decisions && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `DAGSTER_PLUS_ORG` | Dagster Plus Asset Events Ingestion |  |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Dagster Plus Asset Events Ingestion** (`dagster_plus_asset_events_ingestion`)

```yaml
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
```

**Dagster Plus Run Events Ingestion** (`dagster_plus_run_events_ingestion`)

```yaml
type: dagster_community_components.DagsterPlusRunEventsIngestionComponent
attributes:
  asset_name: dagster_plus_runs
  endpoint_url: 'https://{{ env.DAGSTER_PLUS_ORG }}.dagster.cloud/prod/graphql'
  lookback_minutes: null
  max_records: 50000
  cursor_record_field: runId
  group_name: customer_360_audit
```

**Pandas Pipeline** (`pandas_pipeline`)

```yaml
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
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: customer_360_impacted_outputs_snowflake
  upstream_asset_key: customer_360_impacted_outputs
  database: ANALYTICS
  table: AUDIT.CUSTOMER_360_IMPACTED_OUTPUTS
  if_exists: replace
  group_name: customer_360_audit
  description: Incident report table of agent outputs that read customer_360 between 2026-12-01 and 2026-12-04.
```

</details>

## How it was tested

- Agent time: 109s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 110s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
