# Review sentiment: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Easy (prompt 4 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_review_sentiment_demo.sh`](./setup_dcc_review_sentiment_demo.sh)  
**Components:** `rest_api_ingestion`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `pandas_pipeline`, `slack_message_send`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Every night at 2am, load the previous day's product reviews from the reviews API. For each review, use an LLM to return sentiment (positive, neutral, negative), main topic, and severity from 1 to 5. Save results to Snowflake partitioned by day. Post a Slack summary to #product-feedback with counts by sentiment and the three most severe negative reviews.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- What is the reviews API endpoint URL?
- How does the API authenticate and filter by date? (bearer or basic, env var name, and the query param names for the day range) → **bearer token in REVIEWS_API_TOKEN; params created_after / created_before**
- Where is the list of reviews in the JSON response, and what are the field names for review id, text, product and rating? → **json_path: data; fields id, text, product_id, rating**
- Which Snowflake database, schema and table should results land in? → **table PRODUCT_REVIEW_ANALYSIS in the connection's default database and schema**
- Which Slack channel should the summary go to (channel ID is safest)? → **#product-feedback**

## What the agent built

The nightly 2am pipeline is a daily-partitioned chain. It fetches yesterday's reviews, has Claude return sentiment, topic and severity for each one, upserts them into Snowflake, and posts the sentiment counts and the three most severe negative reviews to #product-feedback. You still need to replace the reviews API URL placeholder, and I couldn't check the `agentic_pipeline` `map` and `source` field names, so validate them before the first run (see assumptions).

| Component | Why |
|---|---|
| `rest_api_ingestion` | Pulls one day of reviews per daily partition, with {partition_date} / {partition_date_next} filling the created_after / created_before params. |
| `agentic_pipeline` | Runs one LLM call per review with forced structured output; emits prompt version, model, tokens and cost as asset metadata on every run. |
| `agent_result_to_dataframe` | Explodes the per-review records from the pipeline into a DataFrame and stamps run_id and review_day columns for Snowflake. |
| `dataframe_to_snowflake` | Writes the analysed reviews to Snowflake with upsert on review id, so a re-run of a day never duplicates rows. |
| `pandas_pipeline` | Builds the one-row digest (counts per sentiment plus the top three negative reviews by severity) with a DuckDB SQL step; it waits for the Snowflake write. |
| `slack_message_send` | Posts the daily digest to #product-feedback, using the bot token from SLACK_BOT_TOKEN. |
| `cron_schedule` | Runs the whole chain every night at 02:00; on a daily-partitioned job each tick materializes the previous (just completed) day. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholder to replace: `api_url` in reviews_raw (https://REPLACE_ME/v1/reviews). You left it blank and it has no safe default. Also confirm the response has reviews under `data` with fields id, text, product_id, rating.
- Unverified `agentic_pipeline` field names: I couldn't see the per-op schema. `source.asset_key`, the `{item}` placeholder, `output_schema` and `output_join: records` follow the support_ticket_triage walkthrough and component conventions. The `explode_field: records` in Agent Result to DataFrame depends on them. Check with `dg check defs` and the agentic_pipeline_authoring_tools `validate_pipeline` before the first run.
- LLM auditing: Agentic Pipeline emits agentic_prompt_version (`version: v1`, plus a prompt hash), model, agentic_step_tokens and agentic_step_cost_usd as asset metadata on `review_analyze`. Bump `version` whenever you edit the prompt.
- The model is `anthropic/claude-haiku-5-5` and LiteLLM reads ANTHROPIC_API_KEY. Only text, product and rating are needed in the prompt. Add `{item}` fields if the review text sits under a different key.
- Snowflake rows are upserted on (id, review_day) into PRODUCT_REVIEW_ANALYSIS in the connection's default database and schema. Credentials come from SNOWFLAKE_ACCOUNT / SNOWFLAKE_USER / SNOWFLAKE_PASSWORD, and the table is auto-created.
- The schedule fires 02:00 UTC for yesterday's partition (partitions are UTC by default). The Slack digest is gated on the Snowflake write, and the bot must be invited to #product-feedback. No review pagination is configured; add a `pagination` block if the API pages results.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_review_sentiment_demo.sh -o setup_dcc_review_sentiment_demo.sh
bash setup_dcc_review_sentiment_demo.sh            # or: bash setup_dcc_review_sentiment_demo.sh my_project_name
cd review_sentiment && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SLACK_BOT_TOKEN` | Slack Message Send | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**REST API Fetcher** (`rest_api_ingestion`)

```yaml
type: dagster_community_components.RestApiIngestionComponent
attributes:
  asset_name: reviews_raw
  api_url: https://REPLACE_ME/v1/reviews   # <-- your reviews API endpoint
  method: GET
  auth_type: bearer
  auth_token: ${REVIEWS_API_TOKEN}
  params: '{"created_after": "{partition_date}", "created_before": "{partition_date_next}"}'
  json_path: data
  partition_type: daily
  partition_start: "2025-01-01"
  retry_policy_max_retries: 3
  group_name: product_reviews
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: review
  group_name: product_reviews
  partition_type: daily
  partition_start: "2025-01-01"
  source:
    kind: upstream_asset
    asset_key: reviews_raw
  steps:
    - id: analyze
      op: map
      model: anthropic/claude-haiku-5-5
      version: v1
      max_tokens: 4000
      prompt_template: |
        You analyse customer product reviews. Return sentiment (positive, neutral or negative),
        the main topic as 1-3 lowercase words, and severity from 1 (trivial) to 5 (critical:
        safety, data loss, billing or legal problems). Use severity 1 for positive reviews.
        Review: {item}
      output_schema:
        type: object
        properties:
          sentiment: {type: string, enum: [positive, neutral, negative]}
          topic: {type: string}
          severity: {type: integer, minimum: 1, maximum: 5}
        required: [sentiment, topic, severity]
      output_join: records
  outputs:
    assets: [analyze]
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: review_analysis
  upstream_asset_key: review_analyze
  mode: explode
  explode_field: records
  add_run_columns: true
  extra_columns:
    review_day: "{partition_key}"
  partition_type: daily
  partition_start: "2025-01-01"
  group_name: product_reviews
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: review_analysis_snowflake
  upstream_asset_key: review_analysis
  table: PRODUCT_REVIEW_ANALYSIS
  if_exists: upsert
  upsert_key_columns: [id, review_day]
  merge_schema: true
  partition_type: daily
  partition_start: "2025-01-01"
  retry_policy_max_retries: 2
  group_name: product_reviews
```

**Pandas Pipeline** (`pandas_pipeline`)

```yaml
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: review_digest
  upstream_asset_key: review_analysis
  deps: [review_analysis_snowflake]
  partition_type: daily
  partition_start: "2025-01-01"
  group_name: product_reviews
  operations:
    - op: sql
      sql: |
        SELECT
          max(review_day) AS review_day,
          count(*) AS total,
          count(*) FILTER (WHERE sentiment = 'positive') AS positive,
          count(*) FILTER (WHERE sentiment = 'neutral') AS neutral,
          count(*) FILTER (WHERE sentiment = 'negative') AS negative,
          (SELECT coalesce(string_agg(
                    '• [severity ' || CAST(severity AS VARCHAR) || '] ' || topic || ': ' || substr(CAST(text AS VARCHAR), 1, 160),
                    chr(10) ORDER BY severity DESC), 'none')
             FROM (SELECT * FROM self WHERE sentiment = 'negative'
                   ORDER BY severity DESC LIMIT 3)) AS top_negative
        FROM self
```

**Slack Message Send** (`slack_message_send`)

```yaml
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: review_digest_slack
  upstream_asset_key: review_digest
  token_env_var: SLACK_BOT_TOKEN
  mode: per_row
  channel_template: "#product-feedback"
  message_template: |
    *Product reviews for {review_day}* ({total} analysed)
    :large_green_circle: Positive: {positive}   :white_circle: Neutral: {neutral}   :red_circle: Negative: {negative}
    *Three most severe negative reviews:*
    {top_negative}
  partition_type: daily
  partition_start: "2025-01-01"
  group_name: product_reviews
  retry_policy_max_retries: 2
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: nightly_product_reviews
  cron_expression: "0 2 * * *"
  asset_keys:
    - reviews_raw
    - review_analyze
    - review_analysis
    - review_analysis_snowflake
    - review_digest
    - review_digest_slack
  partition_type: daily
  partition_start: "2025-01-01"
  default_status: RUNNING
```

</details>

## How it was tested

- Agent time: 98s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 94s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
