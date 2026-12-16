# Stale-read detection and automatic rebuild: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Context receipts (prompt 48 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_stale_read_rebuild_demo.sh`](./setup_dcc_stale_read_rebuild_demo.sh)  
**Components:** `snowflake_resource`, `cloud_documents`, `dataframe_to_snowflake`, `context_engineering_pipeline`, `context_receipt_store`, `inline_dataframe`, `rag_pipeline`, `python_asset`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Enable the receipt store's sensor so it flags answers that used chunks from a source document that has since changed, and requests a rebuild of the affected context assets. Test it: answer 10 questions, edit two of the source docs, and confirm the sensor flags the receipts that used old versions and triggers a rebuild of only the affected chunks. Produce an asset listing the flagged answers and whether they were sent externally.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

The plan keeps everything in Snowflake. S3 docs land in a table, `context_engineering_pipeline` builds the chunks in SQL mode, and `rag_pipeline` answers 10 questions and records receipts. The receipt store's usage sensor flags stale reads and rebuilds only the KB asset, and an asset lists the flagged answers with a sent-externally column. Two parts are unverified: the receipt-table column names in the report asset, and the chunk and embed step fields.

| Component | Why |
|---|---|
| `snowflake_resource` | Shared Snowflake connection used by the SQL-mode knowledge base build. |
| `cloud_documents` | Reads the source documents from S3 with real text extraction. Each row carries doc_id, content and content_hash, so edits show up as hash changes. |
| `dataframe_to_snowflake` | Lands the documents in a Snowflake table, which is the SQL-mode build's source. |
| `context_engineering_pipeline` | Builds the chunks inside Snowflake. Incremental reuse by content_hash means an edited doc re-embeds only its changed chunks, and every chunk carries provenance for receipts. |
| `context_receipt_store` | Stores receipts in Snowflake. Its usage sensor flags stale reads, refreshes priors and requests a rebuild of kb_chunks only. |
| `inline_dataframe` | Holds the 10 test questions, each tagged internal or external audience. That tag is what the 'sent externally' column in the report is based on. |
| `rag_pipeline` | Answers the questions from the Snowflake KB with Claude and writes a receipt_id per answer through the receipt store, tagged with a prompt version. |
| `python_asset` | Builds flagged_answers: the answers whose receipts used chunk versions that have since changed, with a sent_externally column. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Test plan: (1) materialize docs_s3, docs_table, kb_chunks, test_questions and rag_answers, giving 10 receipts. (2) Edit two S3 docs. (3) Rematerialize docs_s3 and docs_table. (4) The usage sensor, with stale_reads_threshold 1 for the test, flags the stale items and requests a kb_chunks rebuild. (5) Materialize flagged_answers. Raise the threshold, default 25, for production.
- The rebuild re-chunks the whole table, but incremental: true reuses embeddings whose content_hash matches. Only chunks from the two edited docs are re-embedded, and the run metadata shows the reuse counts.
- UNVERIFIED: flagged_answers assumes the columns context_receipt_items(receipt_id, item_id, content_hash) and a KB_CHUNKS.chunk_id column. Check the real receipt table columns after the selftest asset has created them. The chunk and embed steps use default settings, so set the embed model and chunk size from the component README.
- 'Sent externally' comes from the audience column on the test questions (external means sent). In production, pass the real channel or audience as a receipt tag or caller_id.
- LLM logging: receipts carry policy_version (prompt version), and Claude is configured through the persona. I did not confirm that rag_pipeline logs tokens and cost as asset metadata, so check its README. If it doesn't, wrap generation with agentic_pipeline (cost_usd and tokens_total are native metadata there) or add a metadata step.
- Human approval is not added. The sensor only rebuilds an internal index asset and no external action is taken. Use slack_approval_gate if you want a gate before rebuilds.
- Placeholders to replace: s3://my-company-docs/kb/, the RAG database, schemas, role and warehouse. Secrets are env vars, and S3 access uses the standard AWS_* variables. For Dagster+ Serverless the receipts are in Snowflake, so no local SQLite is used.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_stale_read_rebuild_demo.sh -o setup_dcc_stale_read_rebuild_demo.sh
bash setup_dcc_stale_read_rebuild_demo.sh            # or: bash setup_dcc_stale_read_rebuild_demo.sh my_project_name
cd stale_read_rebuild && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Snowflake Resource |  |
| `SNOWFLAKE_USER` | Snowflake Resource |  |
| `SNOWFLAKE_PASSWORD` | Snowflake Resource | yes |
| `ANTHROPIC_API_KEY` | RAG Pipeline | yes |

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
  database: RAG
  warehouse: RAG_WH
  role: RAG_ROLE
  schema_name: CONTENT
```

**Cloud Documents** (`cloud_documents`)

```yaml
type: dagster_community_components.CloudDocumentsComponent
attributes:
  asset_name: docs_s3
  provider: s3
  source_path: s3://my-company-docs/kb/
  group_name: context
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: docs_table
  upstream_asset_key: docs_s3
  table: DOCS_RAW
  database: RAG
  resource_key: snowflake_resource
  if_exists: replace
  group_name: context
```

**Context Engineering Pipeline** (`context_engineering_pipeline`)

```yaml
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: kb_chunks
  execution_mode: sql
  sql_dialect: snowflake_cortex
  output_table: RAG.CONTENT.KB_CHUNKS
  incremental: true
  per_step_ops: true
  source:
    kind: warehouse_query
    resource_key: snowflake_resource
    sql: SELECT doc_id, title, url, content FROM RAG.CONTENT.DOCS_RAW
  id_column: doc_id
  text_column: content
  metadata_columns: [title, url]
  code_version: kb-recipe-1
  deps: [docs_table]
  group_name: context
  steps:
    - {id: chunk, op: chunk}
    - {id: embed, op: embed}
  receipts:
    dataset: RAG.RECEIPTS
    resource_key: snowflake_resource
    window_days: 30
    min_retrievals: 1
    min_outcomes: 1
```

**Context Receipt Store** (`context_receipt_store`)

```yaml
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_schema: RAG.RECEIPTS
  sql_connection:
    kind: snowflake
    account_env_var: SNOWFLAKE_ACCOUNT
    user_env_var: SNOWFLAKE_USER
    warehouse: RAG_WH
    role: RAG_ROLE
    password_env_var: SNOWFLAKE_PASSWORD
  usage_sensor_enabled: true
  usage_sensor_interval_seconds: 60
  rebuild_asset_keys: [kb_chunks]
  stale_reads_threshold: 1
  check_asset_keys: [kb_chunks]
  selftest_asset: true
```

**Inline DataFrame** (`inline_dataframe`)

```yaml
type: dagster_community_components.InlineDataframeComponent
attributes:
  asset_name: test_questions
  columns: [question_id, query, audience]
  rows:
    - [q1, "How do I reset my password?", internal]
    - [q2, "What is the refund window?", external]
    - [q3, "Which plans include SSO?", external]
    - [q4, "How long are invoices retained?", internal]
    - [q5, "How do I rotate API keys?", internal]
    - [q6, "What is the uptime SLA?", external]
    - [q7, "How do I export my data?", external]
    - [q8, "Who approves discounts over 20%?", internal]
    - [q9, "What regions do you host in?", external]
    - [q10, "How do I escalate a P1 incident?", internal]
  group_name: answers
```

**RAG Pipeline** (`rag_pipeline`)

```yaml
type: dagster_community_components.RAGPipelineComponent
attributes:
  asset_name: rag_answers
  upstream_asset_key: test_questions
  query_column: query
  group_name: answers
  deps: [kb_chunks]
  retrievers:
    kb:
      kind: snowflake
      table: RAG.CONTENT.KB_CHUNKS
  personas:
    answerer:
      provider: anthropic
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      system_prompt: "Answer only from the provided context and cite sources. Prompt version: answer-prompt-v1."
      max_tokens: 1000
  steps:
    - {id: retrieve, op: retrieve, retriever: kb}
    - {id: answer, op: generate, persona: answerer}
  receipts:
    resource_key: context_receipts
    context_name: support_kb
    caller_id: test-run
    purpose: qa
    policy_version: answer-prompt-v1
```

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: flagged_answers
  group_name: answers
  deps: [kb_chunks]
  inputs:
    answers: rag_answers
    questions: test_questions
  code: |
    import os
    import pandas as pd
    import snowflake.connector
    conn = snowflake.connector.connect(
        account=os.environ['SNOWFLAKE_ACCOUNT'], user=os.environ['SNOWFLAKE_USER'],
        password=os.environ['SNOWFLAKE_PASSWORD'], warehouse='RAG_WH', role='RAG_ROLE')
    # ASSUMPTION: receipt item columns (receipt_id, item_id, content_hash); verify against your receipt tables
    stale = pd.read_sql(
        "SELECT DISTINCT i.receipt_id, i.item_id AS chunk_id "
        "FROM RAG.RECEIPTS.context_receipt_items i "
        "JOIN RAG.CONTENT.KB_CHUNKS c ON c.chunk_id = i.item_id "
        "WHERE i.content_hash <> c.content_hash", conn)
    stale.columns = [c.lower() for c in stale.columns]
    agg = stale.groupby('receipt_id')['chunk_id'].apply(list).reset_index(name='stale_chunks')
    df = answers.merge(agg, on='receipt_id', how='inner')
    df = df.merge(questions[['query', 'audience']], on='query', how='left')
    df['sent_externally'] = df['audience'].eq('external')
    df['flagged_reason'] = 'served from a chunk whose source document changed'
    result = df[['receipt_id', 'query', 'answer', 'stale_chunks', 'audience', 'sent_externally', 'flagged_reason']]
```

</details>

## How it was tested

- Agent time: 66s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 82s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
