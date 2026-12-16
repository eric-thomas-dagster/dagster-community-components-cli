# Daily partitioned classification with model backfill: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Hard (prompt 16 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_partitioned_classification_backfill_demo.sh`](./setup_dcc_partitioned_classification_backfill_demo.sh)  
**Components:** `database_query`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_join`, `pandas_pipeline`, `metric_threshold_alert`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Classify support tickets as a daily-partitioned asset starting 2025-06-01, using model A and prompt v1. Then add a second asset that reclassifies the same partitions with model B and prompt v2. Backfill all partitions for the v2 asset. Build a comparison asset per day showing agreement rate and the categories that shifted most. Add an asset check that warns if daily agreement drops below 85%.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

The plan is five daily-partitioned stages from 2025-06-01: tickets from Snowflake, v1 classification (model A, prompt v1), v2 reclassification (model B, prompt v2), a per-day comparison asset, and a Slack-notifying WARN check when agreement falls below 85%. The agentic_pipeline step records prompt version/hash, model, tokens and cost as asset metadata by default. I couldn't verify every nested field in the agentic_pipeline source and step schema, so run `dg check defs` on the scaffold and adjust those two blocks if it flags anything.

| Component | Why |
|---|---|
| `database_query` | Reads each day's support tickets from Snowflake as a daily-partitioned DataFrame feeding both classifiers. |
| `agentic_pipeline` | Classification v1: per-ticket structured output with prompt version, model, tokens and cost emitted as asset metadata automatically. |
| `agent_result_to_dataframe` | Turns v1's agent dict output into a partitioned DataFrame of ticket_id and category. |
| `dataframe_join` | Joins v1 and v2 labels on ticket_id so each partition has category_a and category_b side by side. |
| `pandas_pipeline` | Builds the per-day comparison row: ticket count, agreement rate, and the category shifts that moved most (DuckDB SQL). |
| `metric_threshold_alert` | WARN asset check on the comparison asset when daily agreement drops below 85%, notifying Slack. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: Snowflake table SUPPORT.PUBLIC.TICKETS and its columns, the category list, and models A/B (gpt-4o-mini vs gpt-4o). Prompts v1/v2 are drafts.
- Prompt version (`version: v1/v2`), prompt hash, model, tokens, cost and LLM calls are emitted automatically as asset metadata by agentic_pipeline, so no extra code is needed.
- Field names inside the agentic_pipeline `source`/`map` step, and the `records` explode field, follow the walkthrough and README but weren't fully verifiable; if `dg check defs` complains, adjust those blocks.
- Backfill all v2 partitions with: `dg launch --assets ticket_class_v2_classify --partition-range 2025-06-01...<yesterday>` (or the UI backfill). Downstream frame, join, comparison and check assets then fill in. This is a command to run, not a YAML component.
- Env vars: SNOWFLAKE_SQLALCHEMY_URL (snowflake-sqlalchemy URL), OPENAI_API_KEY, SLACK_WEBHOOK_URL. Add a cron_schedule component for daily runs if you want automation.
- No human approval step was requested, so none is added; the check is WARN-severity and non-blocking.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_partitioned_classification_backfill_demo.sh -o setup_dcc_partitioned_classification_backfill_demo.sh
bash setup_dcc_partitioned_classification_backfill_demo.sh            # or: bash setup_dcc_partitioned_classification_backfill_demo.sh my_project_name
cd partitioned_classification_backfill && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_SQLALCHEMY_URL` | Database Query | yes |
| `SLACK_WEBHOOK_URL` | Metric Threshold Alert | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: support_tickets
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  query: "SELECT ticket_id, subject, body, created_at FROM SUPPORT.PUBLIC.TICKETS"
  partition_type: daily
  partition_start: "2025-06-01"
  partition_date_column: created_at
  group_name: ticket_classification
  kinds: [snowflake]
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: ticket_class_v1
  group_name: ticket_classification
  partition_type: daily
  partition_start: "2025-06-01"
  source: {kind: upstream_asset, upstream_asset_key: support_tickets}
  steps:
    - id: classify
      op: map
      version: v1
      model: gpt-4o-mini
      temperature: 0
      max_tokens: 4000
      prompt_template: "Classify this support ticket into exactly one of: billing, bug, account_access, feature_request, how_to, other.\n\nTicket: {item}"
      output_schema:
        type: object
        properties:
          ticket_id: {type: string}
          category: {type: string, enum: [billing, bug, account_access, feature_request, how_to, other]}
        required: [ticket_id, category]
      output_join: records
  outputs:
    assets: [classify]
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: ticket_class_v2
  group_name: ticket_classification
  partition_type: daily
  partition_start: "2025-06-01"
  source: {kind: upstream_asset, upstream_asset_key: support_tickets}
  steps:
    - id: classify
      op: map
      version: v2
      model: gpt-4o
      temperature: 0
      max_tokens: 4000
      prompt_template: "You are a support triage lead. Choose the single best category from: billing, bug, account_access, feature_request, how_to, other. Prefer the customer's primary intent over secondary mentions.\n\nTicket: {item}"
      output_schema:
        type: object
        properties:
          ticket_id: {type: string}
          category: {type: string, enum: [billing, bug, account_access, feature_request, how_to, other]}
        required: [ticket_id, category]
      output_join: records
  outputs:
    assets: [classify]
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: ticket_class_v1_frame
  upstream_asset_key: ticket_class_v1_classify
  mode: explode
  explode_field: records
  flatten_nested: true
  partition_type: daily
  partition_start: "2025-06-01"
  group_name: ticket_classification
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: ticket_class_v2_frame
  upstream_asset_key: ticket_class_v2_classify
  mode: explode
  explode_field: records
  flatten_nested: true
  partition_type: daily
  partition_start: "2025-06-01"
  group_name: ticket_classification
```

**DataFrame Join** (`dataframe_join`)

```yaml
type: dagster_community_components.DataframeJoin
attributes:
  asset_name: ticket_class_joined
  left_asset_key: ticket_class_v1_frame
  right_asset_key: ticket_class_v2_frame
  how: inner
  "on": [ticket_id]
  suffixes: [_a, _b]
  partition_type: daily
  partition_start: "2025-06-01"
  group_name: ticket_classification
```

**Pandas Pipeline** (`pandas_pipeline`)

```yaml
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: daily_classification_comparison
  upstream_asset_key: ticket_class_joined
  operations:
    - op: sql
      query: |
        SELECT
          COUNT(*) AS n_tickets,
          AVG(CASE WHEN category_a = category_b THEN 1.0 ELSE 0.0 END) AS agreement_rate,
          (SELECT string_agg(category_a || ' -> ' || category_b || ': ' || CAST(n AS VARCHAR), '; ')
             FROM (SELECT category_a, category_b, COUNT(*) AS n FROM self
                   WHERE category_a <> category_b GROUP BY 1, 2 ORDER BY n DESC LIMIT 5)) AS top_shifts
        FROM self
  partition_type: daily
  partition_start: "2025-06-01"
  group_name: ticket_classification
```

**Metric Threshold Alert** (`metric_threshold_alert`)

```yaml
type: dagster_community_components.MetricThresholdAlertComponent
attributes:
  check_name: daily_agreement_below_85pct
  asset_key: daily_classification_comparison
  label: Classifier agreement rate
  value: agreement_rate
  agg: avg
  condition: below
  threshold: 0.85
  format: percent
  severity: WARN
  slack:
    webhook_url_env_var: SLACK_WEBHOOK_URL
```

</details>

## How it was tested

- Agent time: 80s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 92s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
