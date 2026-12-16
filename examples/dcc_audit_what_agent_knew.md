# Audit what an agent knew: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Context receipts (prompt 51 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_audit_what_agent_knew_demo.sh`](./setup_dcc_audit_what_agent_knew_demo.sh)  
**Components:** `context_receipt_store`, `sql_transform`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Given any answer ID from the last 90 days, build an asset that returns the full receipt: the question, the chunks retrieved and the ones excluded, their source documents and versions, the context recipe code version, the model, the answer, and every outcome recorded against it. Include whether any of those chunks have since been quarantined or their source changed.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

The plan has two pieces. A Snowflake-backed Context Receipt Store holds every retrieval, exclusion and outcome. A partitioned SQL Transform asset, keyed by answer ID, assembles the full receipt, including per-chunk quarantine and source-changed flags. The receipt column names and the chunk table in the SQL are my assumptions, so check them against the tables the store creates before you run it.

| Component | Why |
|---|---|
| `context_receipt_store` | Keeps receipts, items, exclusions and outcome events in Snowflake as shared tables that gateways, the Slack bot and the receipt asset all use. |
| `sql_transform` | Builds the full receipt for one answer ID, as one row per partition, by joining the receipt tables to the live chunk table. Dynamic partitions let you materialize any answer ID on demand. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: the SQL names columns on the receipt tables (receipt_id, query_text, answer_text, model, prompt_version, code_version, item_id, source_uri, data_version, content_hash, payload_json) and a chunk table ANALYTICS.CONTEXT.KB_CHUNKS with chunk_id, content_hash and feedback_quarantined. Compare these to the tables the store creates and to your knowledge-base table, then adjust. Warehouse WH, role RECEIPTS_RW and the schema name are also placeholders.
- The answer ID is the receipt_id. Register IDs as dynamic partitions named 'answer_ids' (for example from your Slack answer log or a sensor), then materialize one partition per ID. The check fails if the receipt is missing or older than 90 days.
- The receipt rows are expected to carry question, model, prompt version, recipe code version and answer text. Have the answering agent and the context_engineering_pipeline write those onto each receipt; I did not fetch schemas for those components, so they are not in this scaffold.
- The scaffold has no LLM step, so prompt version, tokens and cost metadata are not logged by anything here. The answering agent step must log them as asset metadata.
- Quarantine and source-change flags are computed live. A chunk counts as quarantined if feedback_quarantined is set in the current chunk table, and as source-changed if its current content_hash differs from the hash served. The flag only appears if your knowledge-base build writes that table, which the Snowflake-native context_engineering_pipeline can do.
- Secrets come from env vars: SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, and SNOWFLAKE_URL (a snowflake:// SQLAlchemy URL) for the transform. Receipt retention is set to 120 days, which covers the 90-day window.
- Slack alerts and human approval are not wired in, because this asset is read-only and needs neither. Add slack_reply or an approval gate if you want the receipt posted to a thread or a review step.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_audit_what_agent_knew_demo.sh -o setup_dcc_audit_what_agent_knew_demo.sh
bash setup_dcc_audit_what_agent_knew_demo.sh            # or: bash setup_dcc_audit_what_agent_knew_demo.sh my_project_name
cd audit_what_agent_knew && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Context Receipt Store |  |
| `SNOWFLAKE_USER` | Context Receipt Store |  |
| `SNOWFLAKE_PASSWORD` | Context Receipt Store | yes |
| `SNOWFLAKE_URL` | SQL Transform | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Context Receipt Store** (`context_receipt_store`)

```yaml
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_schema: ANALYTICS.CONTEXT
  sql_table_prefix: prod_
  sql_connection:
    kind: snowflake
    account_env_var: SNOWFLAKE_ACCOUNT
    user_env_var: SNOWFLAKE_USER
    warehouse: WH
    role: RECEIPTS_RW
    password_env_var: SNOWFLAKE_PASSWORD
  default_retention_days: 120
  enforce_retention: true
```

**SQL Transform** (`sql_transform`)

```yaml
type: dagster_community_components.SqlTransformComponent
attributes:
  asset_name: answer_receipt
  group_name: context
  connection_url_env_var: SNOWFLAKE_URL
  return_dataframe: true
  kinds: [snowflake]
  description: Full receipt for one answer ID (receipt_id), last 90 days.
  partition_dimensions:
    - name: answer_id
      type: dynamic
      dynamic_partition_name: answer_ids
  sql: |
    WITH r AS (
      SELECT * FROM ANALYTICS.CONTEXT.PROD_CONTEXT_RECEIPTS
      WHERE receipt_id = '{% raw %}{{ partition_key }}{% endraw %}'
        AND created_at >= DATEADD(day, -90, CURRENT_TIMESTAMP())
    ),
    retrieved AS (
      SELECT i.receipt_id, ARRAY_AGG(OBJECT_CONSTRUCT(
          'chunk_id', i.item_id, 'rank', i.rank, 'score', i.score,
          'source_doc', i.source_uri, 'source_version', i.data_version,
          'content_hash_served', i.content_hash,
          'quarantined_now', COALESCE(c.feedback_quarantined, FALSE),
          'source_changed_since', (c.content_hash IS NULL OR c.content_hash <> i.content_hash)
        )) AS chunks
      FROM ANALYTICS.CONTEXT.PROD_CONTEXT_RECEIPT_ITEMS i
      LEFT JOIN ANALYTICS.CONTEXT.KB_CHUNKS c ON c.chunk_id = i.item_id
      WHERE i.receipt_id IN (SELECT receipt_id FROM r) GROUP BY i.receipt_id
    ),
    excluded AS (
      SELECT receipt_id, ARRAY_AGG(OBJECT_CONSTRUCT('chunk_id', item_id, 'reason', reason)) AS excluded_chunks
      FROM ANALYTICS.CONTEXT.PROD_CONTEXT_RECEIPT_EXCLUDED
      WHERE receipt_id IN (SELECT receipt_id FROM r) GROUP BY receipt_id
    ),
    ev AS (
      SELECT receipt_id,
        ARRAY_AGG(OBJECT_CONSTRUCT('type', event_type, 'at', occurred_at, 'payload', PARSE_JSON(payload_json))) AS events
      FROM ANALYTICS.CONTEXT.PROD_CONTEXT_RECEIPT_EVENTS
      WHERE receipt_id IN (SELECT receipt_id FROM r) GROUP BY receipt_id
    )
    SELECT r.receipt_id AS answer_id, r.query_text AS question, r.created_at,
           r.code_version AS recipe_code_version, r.model, r.prompt_version,
           r.answer_text AS answer,
           retrieved.chunks AS retrieved_chunks, excluded.excluded_chunks,
           ev.events AS outcomes_and_evidence
    FROM r
    LEFT JOIN retrieved USING (receipt_id)
    LEFT JOIN excluded USING (receipt_id)
    LEFT JOIN ev USING (receipt_id)
  checks:
    - name: receipt_exists_within_90_days
      blocking: true
      sql: SELECT CASE WHEN COUNT(*) = 1 THEN 0 ELSE 1 END FROM ANALYTICS.CONTEXT.PROD_CONTEXT_RECEIPTS WHERE receipt_id = '{% raw %}{{ partition_key }}{% endraw %}' AND created_at >= DATEADD(day, -90, CURRENT_TIMESTAMP())
```

</details>

## How it was tested

- Agent time: 34s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 52s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
