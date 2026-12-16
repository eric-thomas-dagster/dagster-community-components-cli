# Multi-turn conversation with memory: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Latency / conversation (prompt 34 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_multi_turn_chat_memory_demo.sh`](./setup_dcc_multi_turn_chat_memory_demo.sh)  
**Components:** `snowflake_resource`, `sql_monitor`, `sql_transform`, `sitemap_crawler_ingestion`, `context_engineering_pipeline`, `knowledge_search_server`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `asset_job`, `cron_schedule`, `dagster_plus_run_events_ingestion`, `summarize`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build a chat agent pipeline where each user message is written to Snowflake table chat.messages. When a new message arrives, run the agent with the last 20 turns of that conversation as context plus retrieval from the docs index, and write its reply back to chat.messages. Every turn should be a recorded materialization so we can audit what context the agent had at any turn. Handle two messages arriving within one second in the same conversation without replying out of order. Report latency per turn launched by API versus by sensor.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Where do the docs come from?
- What is the docs URL, repo or space (sitemap URL, owner/repo, space key)?
- Where should the docs index (vector store) live? → **pgvector**
- Which env vars hold the Snowflake credentials, and which database/schema/warehouse holds chat.messages? → **SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, SNOWFLAKE_WAREHOUSE; database CHAT, schema chat**
- Which Slack channel ID should get latency and failure alerts? → **skip alerts**
- Which LLM and embedding provider should I use? → **Anthropic claude-sonnet-5-5 + OpenAI text-embedding-3-small**
- Where do the docs come from? → **Public website (sitemap)**
- What is the docs location: sitemap URL, owner/repo, or space key?

## What the agent built

I've scaffolded a Snowflake-backed chat loop. A sensor watches a head-of-line queue view of chat.messages, so only the oldest unanswered message in each conversation can run. Each turn is a dynamic partition: it loads the last 20 turns, runs a Claude tool-use agent over a pgvector docs index, commits the reply to chat.messages, and logs latency by launch path (sensor or API).

| Component | Why |
|---|---|
| `snowflake_resource` | One shared credential for the staging write and the docs/latency sinks, with database CHAT and schema chat as defaults. |
| `sql_monitor` | Polls the TURN_QUEUE view and registers each ready message as a dynamic partition, one run per turn. |
| `sql_transform` | Loads the last 20 turns up to the triggering message, and idempotently commits the reply into chat.messages. |
| `sitemap_crawler_ingestion` | Free crawl of the public docs site; its output rows feed the knowledge-base build. |
| `context_engineering_pipeline` | Chunks, embeds (OpenAI) and writes the docs to a pgvector table; reuse_from keeps weekly rebuilds cheap. |
| `knowledge_search_server` | Exposes search_knowledge over the pgvector docs index as an MCP server for the agent; provider and embedder match the build. |
| `agentic_pipeline` | Runs Claude over each turn's 20-turn transcript plus docs search; each step records cost, tokens, latency, model and prompt version as metadata. |
| `agent_result_to_dataframe` | Turns the agent's result dict into one row with text, model, cost, tokens, latency and run columns, ready for the Snowflake sink. |
| `dataframe_to_snowflake` | Stages each turn's reply with its cost/latency; the second instance lands the launch-path latency report in Snowflake. |
| `asset_job` | Two jobs over the same turn assets, so Dagster+ run history separates sensor-launched from API-launched turns by job name. |
| `cron_schedule` | Weekly docs re-crawl and rebuild, plus an hourly refresh of the latency report. |
| `dagster_plus_run_events_ingestion` | Pulls the last day of Dagster+ runs with duration so latency per turn can be split by launch path. |
| `summarize` | Groups runs by job (chat_turn_by_sensor vs chat_turn_by_api) to give turn count, mean and max latency per launch path. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- You left the docs location blank and it has no default, so I used placeholders: sitemap_url https://docs.example.com/sitemap.xml and the Dagster+ endpoint https://your-org.dagster.cloud/prod/graphql. Replace both before running.
- Create this Snowflake DDL once. SEQUENCE CHAT.CHAT.SEQ_MESSAGE. Table MESSAGES in this column order: message_seq NUMBER DEFAULT SEQ_MESSAGE.NEXTVAL, message_id, conversation_id, role, content, created_at TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP(), reply_to_message_id, run_id. View TURN_QUEUE (message_id, conversation_id, message_seq, ready_at): per conversation, the lowest-message_seq user message that has no reply (QUALIFY ROW_NUMBER() OVER (PARTITION BY conversation_id ORDER BY message_seq)=1); ready_at = GREATEST(created_at, latest assistant created_at in that conversation).
- Ordering: only the oldest unanswered message per conversation is in TURN_QUEUE, so two messages in the same second run strictly in order. The context query only reads turns up to the triggering message, and the reply commit is idempotent per message. API launches should target the same head-of-line message: register its dynamic partition in chat_turns, then launch chat_turn_by_api with that partition key.
- Per-turn audit: every turn is a chat_turns partition on chat_turn_context, chat_turn_answer, chat_reply_df, chat_reply_staged and chat_reply_committed. chat_turn_context holds the exact 20-turn transcript; chat_turn_answer records the docs searches, model, tokens, cost, latency and prompt version v1 (bump `version` when the prompt changes).
- I used Agentic Pipeline instead of Anthropic Agent, because the agent needs each turn's transcript from an upstream asset. Alerts are skipped as you asked, so Failure Alert Sensor is left out. SNOWFLAKE_URL is a SQLAlchemy URL built from your SNOWFLAKE_* values (snowflake://USER:PASS@ACCOUNT/CHAT/chat?warehouse=WH), and it needs snowflake-sqlalchemy.
- Unverified: the Agentic Pipeline source accepts the upstream DataFrame as text, and the run-events columns are named jobName and runId. If either name differs, adjust the Summarize snippet. Staging columns are assumed uppercased by the Snowflake sink, as Snowflake does by default. All jobs are summarized, so read the chat_turn_by_sensor and chat_turn_by_api rows.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_multi_turn_chat_memory_demo.sh -o setup_dcc_multi_turn_chat_memory_demo.sh
bash setup_dcc_multi_turn_chat_memory_demo.sh            # or: bash setup_dcc_multi_turn_chat_memory_demo.sh my_project_name
cd multi_turn_chat_memory && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Snowflake Resource |  |
| `SNOWFLAKE_USER` | Snowflake Resource |  |
| `SNOWFLAKE_PASSWORD` | Snowflake Resource | yes |
| `SNOWFLAKE_WAREHOUSE` | Snowflake Resource |  |
| `SNOWFLAKE_URL` | SQL Monitor | yes |
| `OPENAI_API_KEY` | Context Engineering Pipeline | yes |
| `DOCS_DATABASE_URL` | Context Engineering Pipeline | yes |
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |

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
  database: CHAT
  schema_name: chat
  warehouse: "{{ env.SNOWFLAKE_WAREHOUSE }}"
```

**SQL Monitor** (`sql_monitor`)

```yaml
type: dagster_community_components.SQLMonitorSensorComponent
attributes:
  sensor_name: chat_turn_sensor
  connection_string_env_var: SNOWFLAKE_URL
  table_name: CHAT.CHAT.TURN_QUEUE
  watermark_column: ready_at
  id_column: message_id
  job_name: chat_turn_by_sensor
  batch_size: 50
  minimum_interval_seconds: 5
  partition_mode: dynamic_partition
  dynamic_partitions_name: chat_turns
```

**SQL Transform** (`sql_transform`)

```yaml
type: dagster_community_components.SqlTransformComponent
attributes:
  connection_url_env_var: SNOWFLAKE_URL
  group_name: chat
  partition_dimensions:
    - {name: turn, type: dynamic, dynamic_partition_name: chat_turns}
  transforms:
    - asset_name: chat_turn_context
      return_dataframe: true
      sql: |
        {% raw %}
        WITH target AS (
          SELECT conversation_id, message_seq FROM CHAT.CHAT.MESSAGES
          WHERE message_id = '{{ partition_key }}'
        ),
        turns AS (
          SELECT m.message_seq, m.role, m.content
          FROM CHAT.CHAT.MESSAGES m JOIN target t
            ON m.conversation_id = t.conversation_id AND m.message_seq <= t.message_seq
          QUALIFY ROW_NUMBER() OVER (ORDER BY m.message_seq DESC) <= 20
        )
        SELECT LISTAGG(role || ': ' || content, '\n') WITHIN GROUP (ORDER BY message_seq) AS transcript
        FROM turns
        {% endraw %}
    - asset_name: chat_reply_committed
      destination_table: CHAT.CHAT.MESSAGES
      if_exists: overwrite_partition
      partition_columns: {turn: reply_to_message_id}
      upstream_asset_keys: [chat_reply_staged]
      sql: |
        {% raw %}
        SELECT CHAT.CHAT.SEQ_MESSAGE.NEXTVAL AS message_seq,
               r.partition_key || '_reply' AS message_id,
               m.conversation_id AS conversation_id,
               'assistant' AS role,
               r.text AS content,
               CURRENT_TIMESTAMP()::TIMESTAMP_NTZ AS created_at,
               r.partition_key AS reply_to_message_id,
               r.run_id AS run_id
        FROM CHAT.CHAT.AGENT_REPLIES r
        JOIN CHAT.CHAT.MESSAGES m ON m.message_id = r.partition_key
        WHERE r.partition_key = '{{ partition_key }}'
        QUALIFY ROW_NUMBER() OVER (ORDER BY r.materialized_at DESC) = 1
        {% endraw %}
```

**Sitemap Crawler Ingestion** (`sitemap_crawler_ingestion`)

```yaml
type: dagster_community_components.SitemapCrawlerIngestionComponent
attributes:
  asset_name: docs_pages
  sitemap_url: https://docs.example.com/sitemap.xml
  group_name: docs
```

**Context Engineering Pipeline** (`context_engineering_pipeline`)

```yaml
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: docs_kb
  upstream_asset_key: docs_pages
  id_column: url
  text_column: content
  metadata_columns: [title]
  per_step_ops: true
  group_name: docs
  steps:
    - id: chunks
      op: chunk
      chunk_size: 800
      chunk_overlap: 100
      chunk_id_prefix: docs_
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      api_key_env_var: OPENAI_API_KEY
      reuse_from:
        provider: pgvector
        api_key_env_var: DOCS_DATABASE_URL
        collection_name: docs_chunks
    - id: indexed
      op: write_vector_store
      provider: pgvector
      collection_name: docs_chunks
      api_key_env_var: DOCS_DATABASE_URL
      metadata_columns: [chunk_text, title]
```

**Knowledge Search Server** (`knowledge_search_server`)

```yaml
type: dagster_community_components.KnowledgeSearchServerComponent
attributes:
  resource_key: docs_search
  mcp_server_resource_key: docs_search_mcp
  provider: pgvector
  collection_name: docs_chunks
  api_key_env_var: DOCS_DATABASE_URL
  embed_provider: openai
  embed_model: text-embedding-3-small
  embed_api_key_env_var: OPENAI_API_KEY
  group_name: docs
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: chat_turn
  group_name: chat
  partition_type: dynamic
  dynamic_partition_name: chat_turns
  source:
    kind: upstream_asset
    upstream_asset_key: chat_turn_context
  steps:
    - id: answer
      op: tool_use_loop
      version: v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      system_prompt: |
        You are a documentation assistant in an ongoing chat.
        Use the conversation turns for context; the last line is the message to answer.
        Search the docs with search_knowledge before answering product questions.
        Cite the source page URL for every claim; if the docs don't cover it, say so.
        Never invent APIs or settings. Keep replies concise.
      prompt_template: |
        Conversation (oldest first):
        {text}
      mcp_servers:
        - server_resource_key: docs_search_mcp
      max_iterations: 6
      max_tokens: 2000
  outputs:
    assets: [answer]
  policy:
    budget: {max_cost_usd: 0.25, max_seconds: 120}
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: chat_reply_df
  upstream_asset_key: chat_turn_answer
  mode: one_row
  include_columns: [text, model, cost_usd, tokens_total, latency_ms]
  partition_type: dynamic
  dynamic_partition_name: chat_turns
  group_name: chat
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: chat_reply_staged
  upstream_asset_key: chat_reply_df
  table: AGENT_REPLIES
  resource_key: snowflake_resource
  if_exists: append
  partition_type: dynamic
  dynamic_partition_name: chat_turns
  group_name: chat
---
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: chat_turn_latency_table
  upstream_asset_key: chat_turn_latency_by_launch
  table: TURN_LATENCY
  resource_key: snowflake_resource
  if_exists: replace
  group_name: chat_monitoring
```

**AssetJob** (`asset_job`)

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: chat_turn_by_sensor
  asset_keys: [chat_turn_context, chat_turn_answer, chat_reply_df, chat_reply_staged, chat_reply_committed]
  tags: {launch_source: sensor}
---
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: chat_turn_by_api
  asset_keys: [chat_turn_context, chat_turn_answer, chat_reply_df, chat_reply_staged, chat_reply_committed]
  tags: {launch_source: api}
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: refresh_docs_kb
  cron_expression: "0 3 * * 1"
  asset_keys: [docs_pages, docs_kb_chunks, docs_kb_embedded, docs_kb]
  default_status: RUNNING
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: refresh_chat_latency
  cron_expression: "5 * * * *"
  asset_keys: [dagster_runs, chat_turn_latency_by_launch, chat_turn_latency_table]
  default_status: RUNNING
```

**Dagster Plus Run Events Ingestion** (`dagster_plus_run_events_ingestion`)

```yaml
type: dagster_community_components.DagsterPlusRunEventsIngestionComponent
attributes:
  asset_name: dagster_runs
  endpoint_url: https://your-org.dagster.cloud/prod/graphql
  lookback_minutes: 1440
  derived_columns: true
  max_records: 5000
  group_name: chat_monitoring
```

**Summarize** (`summarize`)

```yaml
type: dagster_community_components.SummarizeComponent
attributes:
  asset_name: chat_turn_latency_by_launch
  upstream_asset_key: dagster_runs
  group_by: [jobName]
  aggregations:
    turns: {col: runId, agg: count}
    avg_seconds: {col: duration_seconds, agg: mean}
    max_seconds: {col: duration_seconds, agg: max}
  group_name: chat_monitoring
```

</details>

## How it was tested

- Agent time: 290s over 3 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 132s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
