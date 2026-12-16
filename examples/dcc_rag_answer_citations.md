# RAG answer with citations: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Medium (prompt 8 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_rag_answer_citations_demo.sh`](./setup_dcc_rag_answer_citations_demo.sh)  
**Components:** `snowflake_resource`, `database_query`, `rag_pipeline`, `python_asset`, `dataframe_to_snowflake`, `sql_check`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build a pipeline that answers questions submitted to Snowflake table support.questions. For each question, retrieve the top 5 chunks from our pgvector index of product docs, then have an LLM answer using only those chunks and cite chunk IDs. Store question, answer, cited chunk IDs and retrieval scores. Add an asset check that fails if any cited chunk ID is not in the retrieved set, and a second check that fails if more than 10% of answers say "I don't know".
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Which pgvector table holds the product-docs chunks, and which embedding model built it? → **table: product_docs, text-embedding-3-small (OpenAI)**
- Which Snowflake database and schema contain support.questions, and which columns hold the question ID and the question text? → **SUPPORT.PUBLIC.QUESTIONS (question_id, question_text)**
- Which Snowflake table should store the results (question, answer, cited chunk IDs, retrieval scores)? → **SUPPORT.PUBLIC.QUESTION_ANSWERS, if_exists: append (upsert on question_id)**
- Which LLM should answer? → **openai gpt-4o-mini**
- Should it process every question each run, or only new questions that have no answer yet? → **Only unanswered questions, daily**
- Which Slack channel should receive failed-check alerts? → **No Slack alerts until you give a channel ID**

## What the agent built

The pipeline reads unanswered rows from SUPPORT.PUBLIC.QUESTIONS and retrieves the top 5 pgvector chunks. gpt-4o-mini answers using only those chunks and cites chunk IDs. Results are upserted to SUPPORT.PUBLIC.QUESTION_ANSWERS, and two SQL asset checks cover uncited or invented chunk IDs and an "I don't know" rate above 10%. I couldn't confirm how RAG Pipeline renders chunk IDs into `{context}` or the key names in its `sources` column. Check the assumptions below before the first run.

| Component | Why |
|---|---|
| `snowflake_resource` | Shared Snowflake connection (SUPPORT.PUBLIC) so the sink resolves schema PUBLIC; secrets come from env vars. |
| `database_query` | Pulls only questions that have no answer yet, using an anti-join against the answers table. |
| `rag_pipeline` | Retrieves top-5 pgvector chunks per question, then generates a citation-only answer. Emits tokens and cost as asset metadata. |
| `python_asset` | Extracts cited and retrieved chunk IDs and scores, flags "I don't know" answers, and stamps prompt version, model and time. |
| `dataframe_to_snowflake` | Upserts question, answer, cited IDs and retrieval scores into SUPPORT.PUBLIC.QUESTION_ANSWERS keyed on question_id. |
| `sql_check` | Fails if any answer from the last 24 hours cites a chunk ID that was not in its retrieved set. |
| `cron_schedule` | Runs the whole chain daily so newly submitted questions get answered. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Create SUPPORT.PUBLIC.QUESTION_ANSWERS before the first run; the anti-join query reads it. Column names are UPPERCASE so the SQL checks need no quoting.
- `{context}` must show each chunk's id. RAG Pipeline's docs for it don't say how chunk IDs are rendered. If they are missing, put the id into the `content` column at index time. Also confirm the key names in `sources`; the parser tries chunk_id, metadata.chunk_id, item_id and id.
- Prompt version, model, tokens and cost: RAG Pipeline emits total_tokens and total_cost_usd natively. Prompt version and model are in the asset tags and description, and stored per row in PROMPT_VERSION and MODEL. Bump all of them together when you change the prompt.
- Checks look at the last 24 hours of rows rather than the whole table, so old failures don't alert forever. Each SQL Check instance has its own `check_name`.
- `if_exists: upsert` goes beyond the schema's listed enum but matches the field description. If validation rejects it, use `append`. The anti-join already keeps re-runs from duplicating rows.
- SNOWFLAKE_SQLALCHEMY_URL is a snowflake-sqlalchemy URL, e.g. snowflake://user:pass@account/SUPPORT/PUBLIC?warehouse=COMPUTE_WH&role=...; install snowflake-sqlalchemy. Warehouse COMPUTE_WH is a placeholder. No Slack alerts and no human approval step are included. Add `failure_alert_sensor` with the check keys once you have a channel ID.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_rag_answer_citations_demo.sh -o setup_dcc_rag_answer_citations_demo.sh
bash setup_dcc_rag_answer_citations_demo.sh            # or: bash setup_dcc_rag_answer_citations_demo.sh my_project_name
cd rag_answer_citations && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Snowflake Resource |  |
| `SNOWFLAKE_USER` | Snowflake Resource |  |
| `SNOWFLAKE_PASSWORD` | Snowflake Resource | yes |
| `SNOWFLAKE_SQLALCHEMY_URL` | Database Query | yes |
| `OPENAI_API_KEY` | RAG Pipeline | yes |
| `PGVECTOR_URL` | RAG Pipeline | yes |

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
  database: SUPPORT
  schema_name: PUBLIC
  warehouse: COMPUTE_WH
```

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: open_questions
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  group_name: support_qa
  query: |
    SELECT q.question_id AS question_id, q.question_text AS query
    FROM SUPPORT.PUBLIC.QUESTIONS q
    LEFT JOIN SUPPORT.PUBLIC.QUESTION_ANSWERS a
      ON a.question_id = q.question_id
    WHERE a.question_id IS NULL
```

**RAG Pipeline** (`rag_pipeline`)

```yaml
type: dagster_community_components.RAGPipelineComponent
attributes:
  asset_name: question_answers_raw
  upstream_asset_key: open_questions
  query_column: query
  answer_column: answer
  sources_column: sources
  include_sources: true
  group_name: support_qa
  description: "Product-docs RAG answers. prompt_version=v1, model=gpt-4o-mini"
  asset_tags:
    prompt_version: v1
    llm_model: gpt-4o-mini
  retry_policy_max_retries: 2
  personas:
    docs_answerer:
      provider: openai
      model: gpt-4o-mini
      api_key_env_var: OPENAI_API_KEY
      temperature: 0.0
      max_tokens: 800
  retrievers:
    docs_vs:
      kind: pgvector
      table: product_docs
      connection_env_var: PGVECTOR_URL
      embedding_column: embedding
      content_column: content
      metadata_column: metadata
      embedding:
        provider: openai
        model: text-embedding-3-small
        api_key_env_var: OPENAI_API_KEY
  steps:
    - id: found
      op: retrieve
      retriever: docs_vs
      top_k: 5
    - id: answered
      op: generate
      source: found
      persona: docs_answerer
      system_prompt: |
        [prompt_version=v1]
        You answer product-support questions using ONLY the context chunks provided.
        Each chunk is labeled with its chunk id. After every claim, cite the chunk id
        in exactly this form: [chunk:<id>]. Only cite ids that appear in the context.
        Never use outside knowledge. If the context does not contain the answer,
        reply exactly: I don't know.
      prompt_template: |
        Question: {query}

        Context:
        {context}
```

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: answers_parsed
  group_name: support_qa
  inputs:
    raw: question_answers_raw
  params:
    prompt_version: v1
    model: gpt-4o-mini
  code: |
    import json, re
    import pandas as pd
    from datetime import datetime, timezone

    def _id(d):
        md = d.get('metadata') or {}
        v = d.get('chunk_id') or md.get('chunk_id') or d.get('item_id') or d.get('id')
        return str(v) if v is not None else None

    rows = []
    for _, r in raw.iterrows():
        docs = r['sources']
        if isinstance(docs, str):
            try:
                docs = json.loads(docs)
            except Exception:
                docs = []
        docs = [d for d in (docs or []) if isinstance(d, dict)]
        retrieved = [{'id': _id(d), 'score': (float(d['score']) if d.get('score') is not None else None)} for d in docs]
        retrieved_ids = [x['id'] for x in retrieved if x['id']]
        ans = str(r['answer'] or '').strip()
        cited = [c.strip() for c in re.findall(r'\[chunk:([^\]]+)\]', ans)]
        cited = list(dict.fromkeys(cited))
        idk = ans.replace('\u2019', "'").lower().startswith("i don't know")
        rows.append({
            'QUESTION_ID': r['question_id'],
            'QUESTION': r['query'],
            'ANSWER': ans,
            'CITED_CHUNK_IDS': json.dumps(cited),
            'RETRIEVED_CHUNK_IDS': json.dumps(retrieved_ids),
            'RETRIEVAL_SCORES': json.dumps(retrieved),
            'IS_IDK': bool(idk),
            'PROMPT_VERSION': params['prompt_version'],
            'MODEL': params['model'],
            'ANSWERED_AT': datetime.now(timezone.utc).replace(tzinfo=None),
        })
    result = pd.DataFrame(rows)
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: question_answers
  upstream_asset_key: answers_parsed
  resource_key: snowflake_resource
  database: SUPPORT
  table: QUESTION_ANSWERS
  if_exists: upsert
  upsert_key_columns: [QUESTION_ID]
  group_name: support_qa
```

**SQL Check** (`sql_check`)

```yaml
type: dagster_community_components.SqlCheckComponent
attributes:
  check_name: cited_chunks_in_retrieved_set
  asset_key: question_answers
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
  sql: |
    SELECT COUNT(*) = 0
    FROM SUPPORT.PUBLIC.QUESTION_ANSWERS
    WHERE ANSWERED_AT >= DATEADD('hour', -24, SYSDATE())
      AND ARRAY_SIZE(ARRAY_EXCEPT(PARSE_JSON(CITED_CHUNK_IDS), PARSE_JSON(RETRIEVED_CHUNK_IDS))) > 0
```

**SQL Check** (`sql_check`)

```yaml
type: dagster_community_components.SqlCheckComponent
attributes:
  check_name: idk_rate_at_most_10_pct
  asset_key: question_answers
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
  sql: |
    SELECT COALESCE(AVG(IFF(IS_IDK, 1, 0)), 0) <= 0.10
    FROM SUPPORT.PUBLIC.QUESTION_ANSWERS
    WHERE ANSWERED_AT >= DATEADD('hour', -24, SYSDATE())
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: daily_support_qa
  cron_expression: "0 6 * * *"
  asset_keys: [open_questions, question_answers_raw, answers_parsed, question_answers]
  default_status: RUNNING
```

</details>

## How it was tested

- Agent time: 124s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 107s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
