# Learn from real customer outcomes, not just thumbs: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Context receipts (prompt 47 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_learn_from_csat_demo.sh`](./setup_dcc_learn_from_csat_demo.sh)  
**Components:** `context_receipt_store`, `receipt_outcome_ingestion`, `database_query`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Connect receipt outcomes to real business results. Use receipt_outcome_ingestion to pull Zendesk CSAT scores and ticket reopen events through the Zendesk API, and match them to the receipts of the AI-drafted replies on those tickets. Treat CSAT 4-5 as positive, 1-2 and reopens as negative. Make ingestion incremental and idempotent so re-running never double-counts an outcome. Show which source documents are most associated with low CSAT.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

Two `receipt_outcome_ingestion` instances read Zendesk through the Zendesk API. One turns CSAT into outcomes (4-5 positive, 1-2 negative). The other turns reopens into negative outcomes. A Snowflake `database_query` ranks source documents by mean outcome. The AI-drafted replies must write a receipt and store its id on the ticket as `external_id` (see assumptions); the drafting pipeline itself isn't in this scaffold.

| Component | Why |
|---|---|
| `context_receipt_store` | Shared Snowflake-backed receipt store that the ingestion assets write outcomes into, and the drafting pipeline writes receipts into. |
| `receipt_outcome_ingestion` | Incremental, idempotent Zendesk CSAT ingestion: 4-5 maps to positive, 1-2 to negative, 3 is neutral, unanswered surveys are skipped. |
| `database_query` | Ranks source documents by mean outcome in the Snowflake receipt tables, with lowest-CSAT documents first. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- The drafting pipeline records a receipt for each AI reply and writes its id into the Zendesk ticket's `external_id`. Without that, outcomes can't be matched (the component does no fuzzy matching) and rows count as unknown receipts.
- A Zendesk trigger tags reopened AI-drafted tickets `ai_reply_reopened`. The search query for reopens depends on that tag, so change it if you use another one.
- The CSAT mapping is 4-5 to +1 and 1-2 to -1. Zendesk's search API only exposes good/bad ratings, so a 3 is never ingested. For true 1-5 scores, point the source at your CSAT export and use `scale: {min: 1, max: 5}` with `skip_values` set for 3.
- Idempotency comes from `outcome_ref: id`. Re-reads supersede earlier outcomes for the same ticket, and the cursor lives in the asset's own metadata, so reruns never double-count.
- Placeholders to replace: the Zendesk subdomain, the Snowflake warehouse, database and role names, and the receipt table names `ctx_receipt_items` and `ctx_receipt_outcomes`. Check the real table names in your Snowflake receipt schema after the first receipt write, and set `SNOWFLAKE_SQLALCHEMY_URL` to a `snowflake://...` URL.
- LLM metadata logging (prompt version, model, tokens, cost) and any human approval step belong in the drafting pipeline, which this scaffold doesn't cover. Slack alerts and S3 are not used here.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_learn_from_csat_demo.sh -o setup_dcc_learn_from_csat_demo.sh
bash setup_dcc_learn_from_csat_demo.sh            # or: bash setup_dcc_learn_from_csat_demo.sh my_project_name
cd learn_from_csat && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Context Receipt Store |  |
| `SNOWFLAKE_USER` | Context Receipt Store |  |
| `SNOWFLAKE_PASSWORD` | Context Receipt Store | yes |
| `SNOWFLAKE_SQLALCHEMY_URL` | Database Query | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Context Receipt Store** (`context_receipt_store`)

```yaml
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_connection:
    kind: snowflake
    account_env_var: SNOWFLAKE_ACCOUNT
    user_env_var: SNOWFLAKE_USER
    warehouse: ANALYTICS_WH
    database: ANALYTICS
    schema: RECEIPTS
    role: DAGSTER_ROLE
    password_env_var: SNOWFLAKE_PASSWORD
  sql_schema: ANALYTICS.RECEIPTS
  sql_table_prefix: ctx_
  publish_recent_ratings: true
```

**Receipt Outcome Ingestion** (`receipt_outcome_ingestion`)

```yaml
type: dagster_community_components.ReceiptOutcomeIngestionComponent
attributes:
  asset_name: zendesk_csat_outcomes
  store_resource_key: context_receipts
  source:
    kind: http_json
    url: https://YOUR_SUBDOMAIN.zendesk.com/api/v2/search.json?query=type:ticket%20satisfaction:good%20satisfaction:bad
    headers_env: {Authorization: ZENDESK_BASIC_AUTH}
    records_path: results
    next_url_path: next_page
    max_pages: 50
  mapping:
    receipt_id: external_id
    signal_value: csat
    value: satisfaction_rating.score
    value_map: {good: 1.0, good_with_comment: 1.0, bad: -1.0, bad_with_comment: -1.0}
    skip_values: [offered, unoffered]
    outcome_ref: id
    occurred_at: updated_at
    source: zendesk_csat
  on_bad_row: skip
  on_unknown_receipt: skip
  unknown_receipt_grace_hours: 24
  max_rows: 2000
  retry_max_attempts: 4
  cron_schedule: '0 * * * *'
  group_name: receipt_outcomes
```

**Receipt Outcome Ingestion** (`receipt_outcome_ingestion`)

```yaml
type: dagster_community_components.ReceiptOutcomeIngestionComponent
attributes:
  asset_name: zendesk_reopen_outcomes
  store_resource_key: context_receipts
  source:
    kind: http_json
    url: https://YOUR_SUBDOMAIN.zendesk.com/api/v2/search.json?query=type:ticket%20tags:ai_reply_reopened
    headers_env: {Authorization: ZENDESK_BASIC_AUTH}
    records_path: results
    next_url_path: next_page
    max_pages: 50
  mapping:
    receipt_id: external_id
    signal_value: reopened
    outcome_ref: id
    occurred_at: updated_at
    source: zendesk_reopen
  on_bad_row: skip
  on_unknown_receipt: skip
  unknown_receipt_grace_hours: 24
  max_rows: 2000
  retry_max_attempts: 4
  cron_schedule: '15 * * * *'
  group_name: receipt_outcomes
```

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: low_csat_source_documents
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  deps: [zendesk_csat_outcomes, zendesk_reopen_outcomes]
  group_name: receipt_outcomes
  query: |
    SELECT i.item_id AS source_document,
           COUNT(DISTINCT o.receipt_id) AS rated_replies,
           AVG(o.value) AS mean_outcome,
           SUM(CASE WHEN o.value < 0 THEN 1 ELSE 0 END) AS negative_outcomes,
           SUM(CASE WHEN o.signal = 'reopened' THEN 1 ELSE 0 END) AS reopens
    FROM ANALYTICS.RECEIPTS.ctx_receipt_items i
    JOIN ANALYTICS.RECEIPTS.ctx_receipt_outcomes o ON o.receipt_id = i.receipt_id
    GROUP BY i.item_id
    HAVING COUNT(DISTINCT o.receipt_id) >= 3
    ORDER BY mean_outcome ASC
    LIMIT 50
  include_preview_metadata: true
  freshness_max_lag_minutes: 120
```

</details>

## How it was tested

- Agent time: 34s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 83s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
