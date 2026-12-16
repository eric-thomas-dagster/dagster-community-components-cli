# A/B test two context recipes: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Context receipts (prompt 50 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_ab_test_context_recipes_demo.sh`](./setup_dcc_ab_test_context_recipes_demo.sh)  
**Components:** `sitemap_crawler_ingestion`, `context_engineering_pipeline`, `context_receipt_store`, `knowledge_search_server`, `slack_chat_tools`, `python_asset`, `conditional_asset`, `anthropic_agent`, `slack_agent_request_sensor`, `slack_reply`, `context_receipt_sync`, `sql_transform`, `slack_approval_gate`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Run two versions of the context engineering pipeline in parallel: recipe A with 500-token chunks and recipe B with 250-token chunks plus a dedupe step. Route half of incoming questions to each, with receipts recording which recipe served each answer. After 200 questions with feedback, produce a comparison asset of positive outcome rate, average chunks used and cost per answer by recipe, and recommend which to promote. Promotion requires human approval.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Which document source should both recipes index?
- Where should the vector stores live? → **pgvector**
- Slack channel ID where questions arrive and approvals are posted?
- Which Slack user IDs may approve promotion?
- Snowflake database/schema for the comparison table, and which env vars hold the Snowflake and Postgres credentials? → **ANALYTICS.CONTEXT_AB; SNOWFLAKE_* and RECEIPTS_DATABASE_URL**

## What the agent built

Full scaffold: two context_engineering_pipeline recipes (A: 500-token chunks, B: 250-token chunks + dedupe) into separate pgvector tables, a 50/50 router that sends each Slack question to one recipe's agent, and receipts in Postgres synced to Snowflake. A comparison asset is gated on 200 rated answers, and promotion is a Slack human-approval step.

| Component | Why |
|---|---|
| `sitemap_crawler_ingestion` | Shared corpus both recipes index; free, no key. Swap the sitemap_url for your own docs site. |
| `context_engineering_pipeline` | Two recipe instances over the same corpus. Distinct code_version and chunk_id_prefix let receipts attribute each answer to a recipe. |
| `context_receipt_store` | Receipt store in Postgres, shared by both search servers, Slack ratings and the Snowflake sync. |
| `knowledge_search_server` | One search server per recipe table; each records receipts, so every answer is attributable to a recipe. |
| `slack_chat_tools` | Lets either agent read the live Slack thread it is answering. |
| `python_asset` | Draws the A/B ticket for each question (50/50 random). Once a recipe is promoted it routes everything to the winner. |
| `conditional_asset` | Two complementary gates read the same ticket, so exactly one recipe's agent and reply run per question; the other is skipped. |
| `anthropic_agent` | One agent per recipe, identical prompt and model, different search server. Prompt version is tagged on the asset. |
| `slack_agent_request_sensor` | Polls the channel and launches the whole ab_chat group (ticket, gates, then whichever agent and reply the gates allow). |
| `slack_reply` | Posts each answer and links the receipt to the message, so a 👍/👎 reaction rates the right recipe. |
| `context_receipt_sync` | Ships receipts from Postgres into Snowflake ANALYTICS.CONTEXT_AB every 15 minutes, so the comparison is plain SQL. |
| `sql_transform` | Comparison table by recipe, one-row recommendation, and the promotion record. A blocking check holds everything until 200 rated answers exist. |
| `slack_approval_gate` | Human-in-the-loop promotion: the recommendation is posted to Slack and only an approver reaction launches promote_winning_recipe; a rejection launches nothing. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: you left the document source, Slack channel and approvers blank, so I used the docs.dagster.io sitemap, the SLACK_CHANNEL_ID env var, and approver U0123ABCDEF. Set SLACK_CHANNEL_ID to the channel ID (C..., not the name) and invite the bot.
- Routing: ab_router_ticket draws 'a' or 'b' at random, then the gates skip the other arm. Add the tiny function ab_project/routing.py `def in_arm(ticket, arm): return ticket == arm` that the ConditionalAssets call. Once a recipe is promoted, the ticket reads PROMOTED_RECIPE and sends all traffic to the winner. Skipped-arm behaviour is untested, so dry-run it.
- Receipt table and column names (context_receipt_items.item_id, context_receipt_events.signal with thumbs_up/thumbs_down) are best guesses from the store README and are untested. The recipe comes from the chunk_id prefix (a_/b_). Check them against the synced Snowflake tables. Rating changes via outcome_ref are not de-duplicated in the SQL.
- SNOWFLAKE_URL is a SQLAlchemy URL for your Snowflake account (needs snowflake-sqlalchemy). You said SNOWFLAKE_*, so rename it if yours differs. The same URL is used for sync, transforms, checks and the router.
- Cost per answer is an estimate: chunks used × chunk tokens × $3/M input tokens, in the SQL. anthropic_agent has no model field and no per-call token/cost metadata, so only the prompt version is tagged on the asset. Exact LLM tokens and cost need a custom wrapper.
- Cut as optional extras: weekly cron re-crawl/rebuild, a cron for recipe_comparison (materialize it manually), the pipelines' receipts: feedback block, and knowledge_base_eval. The 200-answer gate is a blocking check on recipe_comparison, so the approval post only happens once 200 answers are rated.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_ab_test_context_recipes_demo.sh -o setup_dcc_ab_test_context_recipes_demo.sh
bash setup_dcc_ab_test_context_recipes_demo.sh            # or: bash setup_dcc_ab_test_context_recipes_demo.sh my_project_name
cd ab_test_context_recipes && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `OPENAI_API_KEY` | Context Engineering Pipeline | yes |
| `RECEIPTS_DATABASE_URL` | Context Engineering Pipeline | yes |
| `SLACK_BOT_TOKEN` | Slack Chat Tools | yes |
| `SLACK_CHANNEL_ID` | Slack Agent Request Sensor |  |
| `SNOWFLAKE_URL` | Context Receipt Sync | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Sitemap Crawler Ingestion** (`sitemap_crawler_ingestion`)

```yaml
type: dagster_community_components.SitemapCrawlerIngestionComponent
attributes:
  asset_name: docs_pages
  sitemap_url: https://docs.dagster.io/sitemap.xml
  include_patterns: /guides/
  group_name: ab_corpus
```

**Context Engineering Pipeline** (`context_engineering_pipeline`)

```yaml
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: recipe_a_kb
  upstream_asset_key: docs_pages
  id_column: doc_id
  text_column: content
  metadata_columns: [title, url]
  code_version: recipe_a_500tok
  group_name: ab_corpus
  steps:
    - id: chunks
      op: chunk
      chunk_size: 500
      chunk_overlap: 50
      length_unit: tokens
      chunk_id_prefix: a_
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      api_key_env_var: OPENAI_API_KEY
      reuse_from: {provider: pgvector, api_key_env_var: RECEIPTS_DATABASE_URL, collection_name: recipe_a_chunks}
    - id: indexed
      op: write_vector_store
      provider: pgvector
      collection_name: recipe_a_chunks
      api_key_env_var: RECEIPTS_DATABASE_URL
---
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: recipe_b_kb
  upstream_asset_key: docs_pages
  id_column: doc_id
  text_column: content
  metadata_columns: [title, url]
  code_version: recipe_b_250tok_dedupe
  group_name: ab_corpus
  steps:
    - id: chunks
      op: chunk
      chunk_size: 250
      chunk_overlap: 25
      length_unit: tokens
      chunk_id_prefix: b_
    - id: deduped
      op: dedupe
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      api_key_env_var: OPENAI_API_KEY
      reuse_from: {provider: pgvector, api_key_env_var: RECEIPTS_DATABASE_URL, collection_name: recipe_b_chunks}
    - id: indexed
      op: write_vector_store
      provider: pgvector
      collection_name: recipe_b_chunks
      api_key_env_var: RECEIPTS_DATABASE_URL
```

**Context Receipt Store** (`context_receipt_store`)

```yaml
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_url_env_var: RECEIPTS_DATABASE_URL
  sql_schema: public
  sql_table_prefix: ab_
```

**Knowledge Search Server** (`knowledge_search_server`)

```yaml
type: dagster_community_components.KnowledgeSearchServerComponent
attributes:
  resource_key: knowledge_search_a
  mcp_server_resource_key: ks_a_mcp
  inspection_asset_name: knowledge_search_a_tools
  provider: pgvector
  collection_name: recipe_a_chunks
  api_key_env_var: RECEIPTS_DATABASE_URL
  embed_provider: openai
  embed_model: text-embedding-3-small
  embed_api_key_env_var: OPENAI_API_KEY
  receipts_sql_url_env_var: RECEIPTS_DATABASE_URL
  receipts_sql_schema: public
  receipts_sql_table_prefix: ab_
  group_name: ab_chat
---
type: dagster_community_components.KnowledgeSearchServerComponent
attributes:
  resource_key: knowledge_search_b
  mcp_server_resource_key: ks_b_mcp
  inspection_asset_name: knowledge_search_b_tools
  provider: pgvector
  collection_name: recipe_b_chunks
  api_key_env_var: RECEIPTS_DATABASE_URL
  embed_provider: openai
  embed_model: text-embedding-3-small
  embed_api_key_env_var: OPENAI_API_KEY
  receipts_sql_url_env_var: RECEIPTS_DATABASE_URL
  receipts_sql_schema: public
  receipts_sql_table_prefix: ab_
  group_name: ab_chat
```

**Slack Chat Tools** (`slack_chat_tools`)

```yaml
type: dagster_community_components.SlackChatToolsComponent
attributes:
  resource_key: slack_chat_tools
  mcp_server_resource_key: slack_chat_mcp
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  channel_template: '{tag.slack/channel}'
  thread_ts_template: '{tag.slack/thread_ts}'
```

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: ab_router_ticket
  group_name: ab_chat
  timeout_seconds: 60
  code: |
    import os, random
    result = 'a' if random.random() < 0.5 else 'b'
    try:
        import sqlalchemy as sa
        with sa.create_engine(os.environ['SNOWFLAKE_URL']).connect() as c:
            row = c.execute(sa.text('SELECT recipe FROM ANALYTICS.CONTEXT_AB.PROMOTED_RECIPE ORDER BY promoted_at DESC LIMIT 1')).fetchone()
        if row:
            result = 'a' if row[0].startswith('recipe_a') else 'b'
    except Exception:
        pass
```

**ConditionalAsset** (`conditional_asset`)

```yaml
type: dagster_community_components.ConditionalAssetComponent
attributes:
  mode: short_circuit
  callable_path: ab_project.routing:in_arm
  asset_key: ab_router/gate_a
  kwargs: {arm: a}
  inputs: {ticket: ab_router_ticket}
  group_name: ab_chat
---
type: dagster_community_components.ConditionalAssetComponent
attributes:
  mode: short_circuit
  callable_path: ab_project.routing:in_arm
  asset_key: ab_router/gate_b
  kwargs: {arm: b}
  inputs: {ticket: ab_router_ticket}
  group_name: ab_chat
```

**Anthropic Agent** (`anthropic_agent`)

```yaml
type: dagster_community_components.AnthropicAgentComponent
attributes:
  asset_name: recipe_a_answer
  deps: [ab_router/gate_a]
  group_name: ab_chat
  asset_tags: {prompt_version: v1, recipe: recipe_a_500tok}
  max_iterations: 8
  max_tokens: 2000
  system_prompt: |
    Answer from the knowledge base only. Call get_thread to read the question,
    then search_knowledge. Cite each source URL. If nothing relevant is found, say so.
    Never invent APIs. Write Slack mrkdwn.
  prompt: Answer the latest question in this Slack thread.
  mcp_servers:
    - {server_resource_key: slack_chat_mcp}
    - {server_resource_key: ks_a_mcp}
---
type: dagster_community_components.AnthropicAgentComponent
attributes:
  asset_name: recipe_b_answer
  deps: [ab_router/gate_b]
  group_name: ab_chat
  asset_tags: {prompt_version: v1, recipe: recipe_b_250tok_dedupe}
  max_iterations: 8
  max_tokens: 2000
  system_prompt: |
    Answer from the knowledge base only. Call get_thread to read the question,
    then search_knowledge. Cite each source URL. If nothing relevant is found, say so.
    Never invent APIs. Write Slack mrkdwn.
  prompt: Answer the latest question in this Slack thread.
  mcp_servers:
    - {server_resource_key: slack_chat_mcp}
    - {server_resource_key: ks_b_mcp}
```

**Slack Agent Request Sensor** (`slack_agent_request_sensor`)

```yaml
type: dagster_community_components.SlackAgentRequestSensorComponent
attributes:
  sensor_name: ab_slack_questions
  slack_channel_id: '{{ env.SLACK_CHANNEL_ID }}'
  asset_selection: 'group:ab_chat'
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  trigger_mode: mention
```

**Slack Reply** (`slack_reply`)

```yaml
type: dagster_community_components.SlackReplyComponent
attributes:
  asset_name: recipe_a_reply
  upstream_asset_key: recipe_a_answer
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  group_name: ab_chat
  receipts_sql_url_env_var: RECEIPTS_DATABASE_URL
  receipts_sql_schema: public
  receipts_sql_table_prefix: ab_
  watch_reactions: true
---
type: dagster_community_components.SlackReplyComponent
attributes:
  asset_name: recipe_b_reply
  upstream_asset_key: recipe_b_answer
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  group_name: ab_chat
  receipts_sql_url_env_var: RECEIPTS_DATABASE_URL
  receipts_sql_schema: public
  receipts_sql_table_prefix: ab_
  watch_reactions: true
```

**Context Receipt Sync** (`context_receipt_sync`)

```yaml
type: dagster_community_components.ContextReceiptSyncComponent
attributes:
  asset_name: receipts_to_snowflake
  store_resource_key: context_receipts
  backend: sql
  sql_url_env_var: SNOWFLAKE_URL
  sql_dialect: snowflake
  dataset: ANALYTICS.CONTEXT_AB
  cron_schedule: '*/15 * * * *'
  group_name: ab_analysis
```

**SQL Transform** (`sql_transform`)

```yaml
type: dagster_community_components.SqlTransformComponent
attributes:
  asset_name: recipe_comparison
  deps: [receipts_to_snowflake]
  connection_url_env_var: SNOWFLAKE_URL
  destination_table: ANALYTICS.CONTEXT_AB.RECIPE_COMPARISON
  group_name: ab_analysis
  description: Positive outcome rate, avg chunks used and est. context cost per answer by recipe.
  checks:
    - name: min_200_rated_answers
      blocking: true
      sql: SELECT IFF(COUNT(DISTINCT receipt_id) < 200, 1, 0) FROM ANALYTICS.CONTEXT_AB.CONTEXT_RECEIPT_EVENTS WHERE signal IN ('thumbs_up','thumbs_down')
  sql: |
    WITH used AS (
      SELECT receipt_id, LEFT(MIN(item_id), 2) AS prefix, COUNT(*) AS chunks_used
      FROM ANALYTICS.CONTEXT_AB.CONTEXT_RECEIPT_ITEMS GROUP BY receipt_id
    ), rated AS (
      SELECT receipt_id,
             AVG(IFF(signal = 'thumbs_up', 1, 0)) AS positive
      FROM ANALYTICS.CONTEXT_AB.CONTEXT_RECEIPT_EVENTS
      WHERE signal IN ('thumbs_up','thumbs_down') GROUP BY receipt_id
    ), by_recipe AS (
      SELECT IFF(u.prefix = 'a_', 'recipe_a_500tok', 'recipe_b_250tok_dedupe') AS recipe,
             COUNT(*) AS answers, COUNT(r.receipt_id) AS rated_answers,
             AVG(r.positive) AS positive_rate, AVG(u.chunks_used) AS avg_chunks_used,
             AVG(u.chunks_used * IFF(u.prefix = 'a_', 500, 250)) * 0.000003 AS est_context_cost_per_answer_usd
      FROM used u LEFT JOIN rated r USING (receipt_id)
      WHERE u.prefix IN ('a_', 'b_') GROUP BY 1
    )
    SELECT *, SUM(rated_answers) OVER () AS total_rated,
           CASE WHEN SUM(rated_answers) OVER () < 200 THEN 'insufficient_data'
                WHEN positive_rate = MAX(positive_rate) OVER () THEN 'promote' ELSE 'keep' END AS recommendation
    FROM by_recipe
---
type: dagster_community_components.SqlTransformComponent
attributes:
  asset_name: recipe_recommendation
  upstream_asset_keys: [recipe_comparison]
  connection_url_env_var: SNOWFLAKE_URL
  return_dataframe: true
  group_name: ab_analysis
  sql: SELECT recipe, positive_rate, avg_chunks_used, est_context_cost_per_answer_usd, total_rated FROM ANALYTICS.CONTEXT_AB.RECIPE_COMPARISON WHERE recommendation = 'promote'
---
type: dagster_community_components.SqlTransformComponent
attributes:
  asset_name: promote_winning_recipe
  connection_url_env_var: SNOWFLAKE_URL
  destination_table: ANALYTICS.CONTEXT_AB.PROMOTED_RECIPE
  if_exists: append
  group_name: ab_promotion
  sql: SELECT recipe, CURRENT_TIMESTAMP() AS promoted_at FROM ANALYTICS.CONTEXT_AB.RECIPE_COMPARISON WHERE recommendation = 'promote'
```

**Slack Approval Gate** (`slack_approval_gate`)

```yaml
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: promotion_approval
  upstream_asset_key: recipe_recommendation
  target: run_request
  slack_channel: '{{ env.SLACK_CHANNEL_ID }}'
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  approver_allowlist: [U0123ABCDEF]
  required_approvers: 1
  run_request_mode: asset_selection
  run_request_asset_selection: [promote_winning_recipe]
  run_request_on_reject: false
  group_name: ab_promotion
```

</details>

## How it was tested

- Agent time: 188s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 80s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
