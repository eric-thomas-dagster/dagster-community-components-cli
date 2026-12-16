# Evals as data products: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Hard (prompt 23 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_evals_as_data_products_demo.sh`](./setup_dcc_evals_as_data_products_demo.sh)  
**Components:** `database_query`, `llm_judge`, `formula`, `dataframe_to_snowflake`, `summarize`, `sql_check`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Create a weekly eval pipeline: an asset that samples 200 production LLM outputs from the past week across our three LLM assets, an asset that scores each with an LLM-as-judge rubric and with exact-match checks where a label exists, and an asset that aggregates scores by model, prompt version and week. Add asset checks that fail if any LLM asset's score drops more than 5 points week over week. Make the history queryable in Snowflake.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Which Snowflake table holds the production LLM outputs, and what are its column names (output, model, prompt_version, label, timestamp, asset name)? → **ANALYTICS.LLM.LLM_OUTPUTS with columns asset_name, model, prompt_version, input, output, label, created_at**
- What are the three LLM asset names, and should the 200-sample be split evenly (about 67 each) or drawn randomly across all three? → **Stratified: ~67 per asset**
- Which Snowflake database and schema should store the eval history (scores and weekly aggregates)? → **ANALYTICS.LLM_EVALS**
- Which judge model and rubric should the LLM-as-judge use? → **anthropic/claude-sonnet-5-5 with a 1-10 scale on correctness, helpfulness and format, rescaled to 0-100**
- Which Slack channel ID should receive the failed-check alerts? → **none: alerts only appear in the Dagster UI**

## What the agent built

Here's a weekly Snowflake eval chain: a stratified 67-per-asset sample, an LLM-judge score (rescaled to 0-100) plus an exact-match score, a rollup by asset, model, prompt version and week, and history tables in ANALYTICS.LLM_EVALS. A SQL asset check fails the run if any asset's judge or exact-match score drops more than 5 points week over week. The `shell_script` scaffolds the whole project (untested).

| Component | Why |
|---|---|
| `database_query` | Samples last week's outputs from Snowflake, stratified 67 per asset. Computes the exact-match score in SQL, so unlabeled rows stay NULL instead of scoring 0. |
| `llm_judge` | Scores each sampled output against the correctness, helpfulness and format rubric, with claude-sonnet-5-5 as the judge. The label is passed as the reference where one exists. |
| `formula` | Rescales the judge's 0-10 average to 0-100 so it shares a scale with exact-match. |
| `dataframe_to_snowflake` | Writes per-sample scores (append) and the weekly rollup (upsert on the group keys) to Snowflake, so the history is queryable in SQL. |
| `summarize` | Aggregates judge and exact-match scores by asset, model, prompt version and week, with a sample count for weighting. |
| `sql_check` | Week-over-week regression gate. It fails if any asset's judge or exact-match score fell more than 5 points versus the prior week in the Snowflake history. |
| `cron_schedule` | Runs the whole chain every Monday morning, so the week that just ended is evaluated. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: the `SNOWFLAKE_SQLALCHEMY_URL` format (account, warehouse, role), the grants in setup_snowflake.sql, and the Monday 06:00 UTC schedule.
- The Snowflake sink has no schema field, so it relies on the Snowflake user's DEFAULT_NAMESPACE (ANALYTICS.LLM_EVALS) and default warehouse. Set them with the ALTER USER lines in setup_snowflake.sql. The tables are auto-created on first write. The SQL check reads them by full name.
- The sample has no asset-name filter: it takes 67 rows per distinct `asset_name` in LLM_OUTPUTS (about 200 for three assets). Add a `WHERE asset_name IN (...)` if the table holds more than your three LLM assets.
- The judge returns a 0-10 average of the three criteria, which Formula multiplies by 10. Exact-match is a case-insensitive, trimmed equality on `output` vs `label`. Rows with no label are NULL and excluded from the exact-match average.
- The week-over-week check compares each asset's sample-weighted score against the previous week in LLM_EVAL_WEEKLY. It passes on the first run, when there is no prior week. It reports one pass/fail with two columns (judge and exact-match), not one result per asset.
- Metadata: I couldn't confirm that LLM Judge writes tokens and cost as asset metadata. I set `judge_model` and `rubric_version` as asset tags. If tokens and cost don't appear in the run, add them in a small custom asset. The sample rows carry `model` and `prompt_version` through to every table.
- Slack was skipped because you chose UI-only alerts: failed checks show in Dagster. Add Failure Alert Sensor later with a channel ID (it needs `SLACK_BOT_TOKEN`). The per-sample table is append-only, so re-running the same week duplicates detail rows. The weekly table upserts, so it stays clean.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_evals_as_data_products_demo.sh -o setup_dcc_evals_as_data_products_demo.sh
bash setup_dcc_evals_as_data_products_demo.sh            # or: bash setup_dcc_evals_as_data_products_demo.sh my_project_name
cd evals_as_data_products && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_SQLALCHEMY_URL` | Database Query | yes |
| `ANTHROPIC_API_KEY` | LLM Judge | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: llm_output_sample
  group_name: llm_evals
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  description: 67 random production outputs per LLM asset from the last 7 days, with exact-match score where a label exists.
  query: |
    SELECT asset_name, model, prompt_version, input, output, label, created_at,
           DATE_TRUNC('week', CURRENT_DATE()) AS eval_week,
           'QUESTION:' || CHR(10) || input || CHR(10) || CHR(10) || 'RESPONSE:' || CHR(10) || output AS judged_text,
           IFF(label IS NULL, NULL, IFF(TRIM(LOWER(output)) = TRIM(LOWER(label)), 100, 0)) AS exact_match_score
    FROM ANALYTICS.LLM.LLM_OUTPUTS
    WHERE created_at >= DATEADD(day, -7, CURRENT_TIMESTAMP())
    QUALIFY ROW_NUMBER() OVER (PARTITION BY asset_name ORDER BY RANDOM()) <= 67
```

**LLM Judge** (`llm_judge`)

```yaml
type: dagster_community_components.LlmJudgeComponent
attributes:
  asset_name: llm_judged_outputs
  group_name: llm_evals
  upstream_asset_key: llm_output_sample
  response_column: judged_text
  reference_column: label
  criteria: [correctness, helpfulness, format]
  rubric: |
    Score each criterion on a 1-10 scale (1 = unusable, 10 = excellent).
    correctness: factually right and, if a reference answer is given, consistent with it.
    helpfulness: fully addresses the QUESTION.
    format: follows the requested structure and style.
  model: anthropic/claude-sonnet-5-5
  api_key_env_var: ANTHROPIC_API_KEY
  retry_policy_max_retries: 3
  asset_tags:
    judge_model: claude-sonnet-5-5
    rubric_version: v1
```

**Formula** (`formula`)

```yaml
type: dagster_community_components.FormulaComponent
attributes:
  asset_name: llm_eval_scores
  group_name: llm_evals
  upstream_asset_key: llm_judged_outputs
  expressions:
    judge_score_100: judge_score * 10
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
# defs/llm_eval_scores_sink/defs.yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: llm_eval_scores_history
  group_name: llm_evals
  upstream_asset_key: llm_eval_scores
  table: LLM_EVAL_SCORES
  if_exists: append
---
# defs/llm_eval_weekly_sink/defs.yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: llm_eval_weekly_history
  group_name: llm_evals
  upstream_asset_key: llm_eval_weekly
  table: LLM_EVAL_WEEKLY
  if_exists: upsert
  upsert_key_columns: [asset_name, model, prompt_version, eval_week]
```

**Summarize** (`summarize`)

```yaml
type: dagster_community_components.SummarizeComponent
attributes:
  asset_name: llm_eval_weekly
  group_name: llm_evals
  upstream_asset_key: llm_eval_scores
  group_by: [asset_name, model, prompt_version, eval_week]
  aggregations:
    avg_judge_score: {col: judge_score_100, agg: mean}
    avg_exact_match: {col: exact_match_score, agg: mean}
    n_samples: {col: judge_score_100, agg: count}
    n_labeled: {col: exact_match_score, agg: count}
```

**SQL Check** (`sql_check`)

```yaml
type: dagster_community_components.SqlCheckComponent
attributes:
  asset_key: llm_eval_weekly_history
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
  sql: |
    WITH w AS (
      SELECT asset_name, eval_week,
             SUM(avg_judge_score * n_samples) / NULLIF(SUM(n_samples), 0) AS judge,
             SUM(avg_exact_match * n_labeled) / NULLIF(SUM(n_labeled), 0) AS exact
      FROM ANALYTICS.LLM_EVALS.LLM_EVAL_WEEKLY
      GROUP BY asset_name, eval_week
    ),
    cur AS (SELECT * FROM w WHERE eval_week = (SELECT MAX(eval_week) FROM w)),
    prev AS (SELECT * FROM w WHERE eval_week = (SELECT MAX(eval_week) FROM w WHERE eval_week < (SELECT MAX(eval_week) FROM w)))
    SELECT
      COUNT_IF(prev.judge - cur.judge > 5) = 0 AS judge_drop_within_5,
      COUNT_IF(prev.exact - cur.exact > 5) = 0 AS exact_drop_within_5
    FROM cur JOIN prev ON cur.asset_name = prev.asset_name
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: weekly_llm_eval
  cron_expression: '0 6 * * 1'
  execution_timezone: UTC
  default_status: RUNNING
  asset_keys:
    - llm_output_sample
    - llm_judged_outputs
    - llm_eval_scores
    - llm_eval_scores_history
    - llm_eval_weekly
    - llm_eval_weekly_history
```

</details>

## How it was tested

- Agent time: 112s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 67s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
