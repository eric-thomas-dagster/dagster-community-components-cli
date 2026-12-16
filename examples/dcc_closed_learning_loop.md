# Closed learning loop for a support bot: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Context receipts (prompt 44 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_closed_learning_loop_demo.sh`](./setup_dcc_closed_learning_loop_demo.sh)  
**Components:** `snowflake_resource`, `context_receipt_store`, `context_engineering_pipeline`, `database_query`, `rag_pipeline`, ``  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build a context engineering pipeline over our support docs in Snowflake table support.docs: chunk, dedupe, embed into Chroma, with receipts enabled. Build a RAG pipeline that answers questions from support.questions, retrieves the top 3 chunks reranked by learned receipt priors, and stores a receipt per answer with the chunk IDs and the context recipe's code version. Ingest thumbs up/down from support.answer_feedback as receipt outcomes. Rebuild the context pipeline and show which chunks moved up or down in ranking because of feedback.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

The plan is a Snowflake docs table feeding a receipt-ready Chroma knowledge base, then a RAG answer asset that reranks by learned receipt priors, then thumbs up/down ingestion from Snowflake as receipt outcomes. Rebuilding the KB reads those outcomes back, and the build run reports which chunks moved. The step field names inside `steps:` (dedupe, retrieve, rerank, generate) and the Snowflake column names are my best guesses, so check them against the READMEs and your tables before running.

| Component | Why |
|---|---|
| `snowflake_resource` | Shared Snowflake connection used by the KB build (support.docs) and the feedback ingestion (support.answer_feedback). |
| `context_receipt_store` | Stores receipts, outcomes and learned chunk priors in Snowflake, so every host and run shares them. SQLite wouldn't survive Serverless. |
| `context_engineering_pipeline` | Builds the Chroma KB from support.docs with chunk, dedupe, embed and write_vector_store. It stamps provenance and an explicit recipe code_version, and with `receipts:` it reads feedback back on rebuild. |
| `database_query` | Pulls the questions from support.questions into a DataFrame with a `query` column for the RAG asset. |
| `rag_pipeline` | Retrieves the top 3 chunks, reranks them by learned receipt priors, generates an answer, and writes a receipt per answer (chunk ids and the KB's code_version). |
| `` | Turns support.answer_feedback thumbs up/down into receipt outcomes, incrementally and idempotently, so priors and recipe_outcomes learn from them. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Chunk movement: after feedback ingestion, rebuilding `support_kb` stamps each chunk with feedback_prior, feedback_mean_outcome and feedback_rated. The run metadata lists best/worst chunks, rewrite_candidates and quarantined chunks. Priors take effect for `answered_questions` via `receipts.rerank` on the next answer run. This setup has no side-by-side ranking diff asset. Run `answered_questions` before and after the rebuild and compare the receipt item order. The `shadow:` block in rag_pipeline receipts can A/B a candidate recipe.
- Placeholders to replace: Snowflake database, schema and warehouse names. The columns I assumed are support.docs(doc_id, title, body, updated_at), support.questions(question_id, question), and support.answer_feedback(receipt_id, rating, user_id, created_at). Env vars are SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, SNOWFLAKE_SQLALCHEMY_URL (snowflake://...) and ANTHROPIC_API_KEY.
- Feedback rows must carry the receipt_id that rag_pipeline writes to its `receipt_id` column. Your app has to store that id when showing an answer. Ratings must be the strings thumbs_up and thumbs_down.
- The dedupe step is configured with defaults, and the retrieve step's `top_k` field name is unverified. Check both against the component READMEs.
- Embeddings use local sentence-transformers and the vector store is local Chroma, as requested. Chroma files are lost on Dagster+ Serverless between runs, so switch `write_vector_store` and the retriever to pgvector there.
- LLM audit (prompt version, model, tokens, cost) rests on the persona prompt carrying its version and on generate emitting model, token and cost metadata. I haven't confirmed rag_pipeline's generate op does that, so verify it. Human approval and Slack alerts are not wired, because nothing in this flow needs them.
- Prior-based reranking needs `chunk_id` in the Chroma metadata. context_engineering_pipeline stamps it when `stamp_provenance` is on, which is the default. The KB is rebuilt on demand or on a schedule, which you can add with cron_schedule.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_closed_learning_loop_demo.sh -o setup_dcc_closed_learning_loop_demo.sh
bash setup_dcc_closed_learning_loop_demo.sh            # or: bash setup_dcc_closed_learning_loop_demo.sh my_project_name
cd closed_learning_loop && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Snowflake Resource |  |
| `SNOWFLAKE_USER` | Snowflake Resource |  |
| `SNOWFLAKE_PASSWORD` | Snowflake Resource | yes |
| `SNOWFLAKE_SQLALCHEMY_URL` | Database Query | yes |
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
  warehouse: COMPUTE_WH
  database: SUPPORT_DB
  schema_name: SUPPORT
```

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
    warehouse: COMPUTE_WH
    database: SUPPORT_DB
    schema: RECEIPTS
    password_env_var: SNOWFLAKE_PASSWORD
  sql_schema: SUPPORT_DB.RECEIPTS
  sql_table_prefix: ctx_
  usage_sensor_enabled: true
  score_prior_strength: 5
  check_asset_keys: [answered_questions]
```

**Context Engineering Pipeline** (`context_engineering_pipeline`)

```yaml
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: support_kb
  source:
    kind: warehouse_query
    resource_key: snowflake_resource
    sql: SELECT doc_id, title, body, updated_at FROM support.docs
  id_column: doc_id
  text_column: body
  metadata_columns: [title, updated_at]
  per_step_ops: true
  code_version: support-kb-v1
  steps:
    - id: chunks
      op: chunk
      chunk_size: 500
      chunk_overlap: 50
      chunk_id_prefix: doc_
    - id: deduped
      op: dedupe
    - id: embedded
      op: embed
      provider: sentence_transformers
      model: all-MiniLM-L6-v2
    - id: indexed
      op: write_vector_store
      provider: chromadb
      connection_string: ./chroma_support_kb
      collection_name: support_docs
  receipts:
    resource_key: context_receipts
    window_days: 30
    min_retrievals: 3
    min_outcomes: 3
    refresh_priors: true
    quarantine:
      mean_outcome_below: -0.3
      mode: flag
    regression_check:
      min_outcomes: 10
      max_drop: 0.15
      severity: WARN
    rewrite_below: -0.3
```

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: support_questions
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  query: SELECT question_id, question AS query FROM support.questions
  group_name: support_rag
```

**RAG Pipeline** (`rag_pipeline`)

```yaml
type: dagster_community_components.RAGPipelineComponent
attributes:
  asset_name: answered_questions
  upstream_asset_key: support_questions
  deps: [support_kb]
  query_column: query
  answer_column: answer
  group_name: support_rag
  retrievers:
    kb:
      kind: chromadb
      collection_name: support_docs
      path: ./chroma_support_kb
      embedding:
        provider: sentence_transformers
        model: all-MiniLM-L6-v2
  personas:
    support_agent:
      provider: anthropic
      model: claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      system_prompt: Answer only from the retrieved support docs and cite chunk ids. Prompt version support-answer-v1.
  steps:
    - id: retrieved
      op: retrieve
      retriever: kb
      top_k: 3
    - id: answer
      op: generate
      persona: support_agent
  receipts:
    resource_key: context_receipts
    context_name: support_kb
    caller_id: support_rag
    purpose: answer_support_question
    policy_version: support-kb-v1
    rerank:
      prior_weight: 0.3
      fetch_multiplier: 3
```

**receipt_outcome_ingestion** (``)

```yaml
type: dagster_community_components.ReceiptOutcomeIngestionComponent
attributes:
  asset_name: answer_feedback_outcomes
  store_resource_key: context_receipts
  deps: [answered_questions]
  source:
    kind: sql
    resource_key: snowflake_resource
    query: SELECT receipt_id, rating, user_id, created_at FROM support.answer_feedback WHERE created_at > {since} ORDER BY created_at
  initial_since: '1970-01-01'
  mapping:
    receipt_id: receipt_id
    signal: rating
    value_map:
      thumbs_up: 1
      thumbs_down: -1
    outcome_ref: user_id
    occurred_at: created_at
    source: support_answer_feedback
  on_bad_row: skip
  on_unknown_receipt: skip
  unknown_receipt_grace_hours: 6
  cron_schedule: '0 * * * *'
```

</details>

## How it was tested

- Agent time: 43s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 71s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
