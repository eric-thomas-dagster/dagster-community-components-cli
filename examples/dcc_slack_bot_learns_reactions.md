# Slack bot that learns from reactions: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Context receipts (prompt 46 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_slack_bot_learns_reactions_demo.sh`](./setup_dcc_slack_bot_learns_reactions_demo.sh)  
**Components:** `sitemap_crawler_ingestion`, `context_engineering_pipeline`, `context_receipt_store`, `knowledge_search_server`, `slack_chat_tools`, `anthropic_agent`, `slack_agent_request_sensor`, `slack_reply`, `database_query`, `html_dashboard`, `knowledge_base_eval`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build a Slack Q&A bot in #ask-support: questions are answered by the RAG pipeline with receipts, replies are posted with slack_reply linked to their receipts, and a reaction watcher records thumbs-up and thumbs-down reactions as outcomes against the receipt for that reply. After a week of test traffic, show per-chunk feedback, which chunks the bot now prefers, and answer quality trend by day.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- What is the Slack channel ID for #ask-support?
- What source should the bot answer from? → **Public docs site (sitemap_crawler_ingestion)**
- If it is a docs site, what is the sitemap URL (or give the Confluence space / Notion root / Drive folder / GitHub repo)?
- Where should the knowledge base live? → **pgvector**
- Which env var holds your Postgres URL for the knowledge base and receipts? → **DATABASE_URL**
- Which embedding provider should be used? → **openai (text-embedding-3-small)**
- What is the channel ID for #ask-support (e.g. C0123ABCDEF)?
- What is the docs sitemap URL (e.g. https://docs.example.com/sitemap.xml)?

## What the agent built

Here is the full project for the #ask-support bot. It crawls your docs into a pgvector knowledge base, and Claude answers with cited chunks. Every reply is linked to its receipt in Postgres, and 👍/👎 reactions are recorded as outcomes on that receipt. A daily dashboard shows per-chunk feedback, which chunks the bot now prefers, and quality by day. The channel ID and sitemap URL were left blank, so the snippets carry placeholders (`C0123ABCDEF`, `https://docs.example.com/sitemap.xml`) that you must replace.

| Component | Why |
|---|---|
| `sitemap_crawler_ingestion` | Crawls the public docs sitemap with no API key and lands page rows in Postgres. |
| `context_engineering_pipeline` | Chunks, embeds and writes the docs to pgvector, stamping provenance and learning from receipts on every rebuild. |
| `context_receipt_store` | Keeps receipts and outcomes in your Postgres, refreshes learned chunk priors, and flags chunks worth rewriting. |
| `knowledge_search_server` | Gives the agent a search_knowledge tool over the pgvector table and writes a receipt for every search. |
| `slack_chat_tools` | Lets the agent read the live Slack thread it is answering via get_thread. |
| `anthropic_agent` | Claude answers each question using the thread and the docs search tool, with cited sources. |
| `slack_agent_request_sensor` | Polls #ask-support and launches the agent and reply assets for each question. |
| `slack_reply` | Posts the answer, links it to its receipt, and records 👍/👎 reactions as outcomes on that receipt. |
| `database_query` | Three SQL assets read the Postgres receipt tables: per-chunk feedback, preferred chunks, and daily quality. |
| `html_dashboard` | Renders the three report tables as one page: per-chunk feedback, preferred chunks, and quality by day. |
| `knowledge_base_eval` | Golden-set retrieval check that fails on a quality drop after each weekly rebuild. |
| `cron_schedule` | Re-crawls and rebuilds weekly, which also applies the feedback quarantine, and refreshes the report daily. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- PLACEHOLDERS to replace: the Slack channel ID `C0123ABCDEF` (sensor), the sitemap URL `https://docs.example.com/sitemap.xml`, and the two golden-set questions in the eval. Also confirm the column names in the three report SQL queries (e.g. `prior`, `occurred_at`) against your receipt tables in `public`, since I inferred them from the docs.
- Postgres (pgvector) holds the knowledge base and receipts, as you chose, so Snowflake is not used. The Postgres user needs to create the `vector` extension, and the `public` schema must exist.
- The bot answers when @-mentioned, plus follow-ups in threads it has answered. Set `trigger_mode: all` for a dedicated channel where every message is a question. The Slack app needs scopes channels:history (or groups:history), chat:write, reactions:read, reactions:write, users:read.email. The bot polls the channel, so no Events API or public URL is needed.
- Ratings take effect on the next weekly rebuild (chunks with mean outcome below -0.3 are flagged). Reaction names: 👍 is `+1`, but YAML turns a bare `-1` into a number, so `negative_reaction` is `thumbsdown`. Slack records a 👎 click as `-1`, so check that it registers, or switch to another emoji such as `disappointed`.
- LLM logging: the agent has no model field, so the model is Anthropic's default. The agent output records model and iterations, and prompt_version is an asset tag. I did not confirm per-run token and cost metadata for this component, so that part may need a small addition.
- Left out: the knowledge graph and hybrid search (optional for a docs-sized corpus), and `static_site_publish` (the dashboard writes to /tmp). On Dagster+ Serverless, publish it, e.g. with `static_site_publish`. The preview shows the Slack thread only.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_slack_bot_learns_reactions_demo.sh -o setup_dcc_slack_bot_learns_reactions_demo.sh
bash setup_dcc_slack_bot_learns_reactions_demo.sh            # or: bash setup_dcc_slack_bot_learns_reactions_demo.sh my_project_name
cd slack_bot_learns_reactions && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `DATABASE_URL` | Sitemap Crawler Ingestion | yes |
| `OPENAI_API_KEY` | Context Engineering Pipeline | yes |
| `SLACK_BOT_TOKEN` | Slack Chat Tools | yes |
| `ANTHROPIC_API_KEY` | Anthropic Agent | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Sitemap Crawler Ingestion** (`sitemap_crawler_ingestion`)

```yaml
type: dagster_community_components.SitemapCrawlerIngestionComponent
attributes:
  asset_name: docs_pages
  sitemap_url: https://docs.example.com/sitemap.xml   # PLACEHOLDER: replace
  destination: postgres
  destination_credentials_env_var: DATABASE_URL
  dataset_name: docs_crawl
  write_disposition: replace
  strip_boilerplate: true
  group_name: ask_support_kb
```

**Context Engineering Pipeline** (`context_engineering_pipeline`)

```yaml
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: docs_kb
  upstream_asset_key: docs_pages
  id_column: url
  text_column: content
  metadata_columns: [title, url]
  per_step_ops: true
  group_name: ask_support_kb
  receipts:
    resource_key: context_receipts
    window_days: 30
    min_retrievals: 2
    min_outcomes: 2
    quarantine:
      mean_outcome_below: -0.3
      mode: flag
  steps:
    - id: chunks
      op: chunk
      chunk_size: 800
      chunk_overlap: 100
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      api_key_env_var: OPENAI_API_KEY
      reuse_from:
        provider: pgvector
        api_key_env_var: DATABASE_URL
        collection_name: docs_chunks
    - id: indexed
      op: write_vector_store
      provider: pgvector
      collection_name: docs_chunks
      api_key_env_var: DATABASE_URL
```

**Context Receipt Store** (`context_receipt_store`)

```yaml
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_url_env_var: DATABASE_URL
  sql_schema: public
  usage_sensor_enabled: true
  usage_sensor_interval_seconds: 600
  maintenance_check_asset_keys: [docs_kb]
```

**Knowledge Search Server** (`knowledge_search_server`)

```yaml
type: dagster_community_components.KnowledgeSearchServerComponent
attributes:
  resource_key: docs_search
  mcp_server_resource_key: docs_search_mcp
  inspection_asset_name: docs_search_tools
  knowledge_base: docs_kb
  provider: pgvector
  collection_name: docs_chunks
  api_key_env_var: DATABASE_URL
  embed_provider: openai
  embed_model: text-embedding-3-small
  embed_api_key_env_var: OPENAI_API_KEY
  receipts_sql_url_env_var: DATABASE_URL
  receipts_sql_schema: public
```

**Slack Chat Tools** (`slack_chat_tools`)

```yaml
type: dagster_community_components.SlackChatToolsComponent
attributes:
  resource_key: slack_chat_tools
  mcp_server_resource_key: slack_chat_mcp
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  channel_template: "{tag.slack/channel}"
  thread_ts_template: "{tag.slack/thread_ts}"
```

**Anthropic Agent** (`anthropic_agent`)

```yaml
type: dagster_community_components.AnthropicAgentComponent
attributes:
  asset_name: ask_support_agent
  group_name: ask_support_bot
  api_key_env_var: ANTHROPIC_API_KEY
  max_iterations: 8
  max_tokens: 2000
  asset_tags:
    prompt_version: v1
  system_prompt: |
    You answer support questions in Slack using ONLY the docs knowledge base.
    Call get_thread first to read the conversation, then search_knowledge (try 2 phrasings if needed).
    Cite every claim with the source URL from the search results. Use Slack mrkdwn.
    If nothing relevant is found, say so and suggest a human; never invent features or APIs.
    Keep answers under 200 words.
  prompt: "Answer the latest question in Slack channel {tag.slack/channel}, thread {tag.slack/thread_ts}."
  mcp_servers:
    - server_resource_key: slack_chat_mcp
    - server_resource_key: docs_search_mcp
```

**Slack Agent Request Sensor** (`slack_agent_request_sensor`)

```yaml
type: dagster_community_components.SlackAgentRequestSensorComponent
attributes:
  sensor_name: ask_support_sensor
  slack_channel_id: C0123ABCDEF   # PLACEHOLDER: replace with the #ask-support channel ID
  asset_selection: "ask_support_agent,ask_support_reply"
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  trigger_mode: mention
  follow_up_threads: true
  post_acknowledgement: true
  acknowledgement_reaction: eyes
  placeholder_text: "Looking into it…"
  set_isolation_disabled_tag: true
  use_in_process_executor: true
  minimum_interval_seconds: 15
  default_status: RUNNING
```

**Slack Reply** (`slack_reply`)

```yaml
type: dagster_community_components.SlackReplyComponent
attributes:
  asset_name: ask_support_reply
  upstream_asset_key: ask_support_agent
  group_name: ask_support_bot
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  receipts_sql_url_env_var: DATABASE_URL
  receipts_sql_schema: public
  watch_reactions: true
  positive_reaction: "+1"
  negative_reaction: thumbsdown
  rating_poll_interval_seconds: 60
  update_reaction_on_completion: true
  ack_reaction: eyes
  done_reaction: white_check_mark
  error_reaction: warning
  log_answers: true
```

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: chunk_feedback
  group_name: ask_support_report
  database_url_env_var: DATABASE_URL
  query: |
    SELECT i.item_id AS chunk_id,
           COUNT(DISTINCT i.receipt_id) AS retrievals,
           COUNT(*) FILTER (WHERE e.signal = 'thumbs_up') AS thumbs_up,
           COUNT(*) FILTER (WHERE e.signal = 'thumbs_down') AS thumbs_down,
           ROUND(AVG(e.value)::numeric, 3) AS mean_outcome
    FROM public.context_receipt_items i
    LEFT JOIN public.context_receipt_events e ON e.receipt_id = i.receipt_id
    GROUP BY i.item_id
    ORDER BY mean_outcome ASC NULLS LAST, retrievals DESC
    LIMIT 100
---
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: preferred_chunks
  group_name: ask_support_report
  database_url_env_var: DATABASE_URL
  query: |
    SELECT * FROM public.context_item_scores
    ORDER BY prior DESC NULLS LAST
    LIMIT 25
---
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: daily_quality
  group_name: ask_support_report
  database_url_env_var: DATABASE_URL
  query: |
    SELECT e.occurred_at::timestamptz::date AS day,
           COUNT(*) AS ratings,
           COUNT(*) FILTER (WHERE e.signal = 'thumbs_up') AS thumbs_up,
           COUNT(*) FILTER (WHERE e.signal = 'thumbs_down') AS thumbs_down,
           ROUND(AVG(e.value)::numeric, 3) AS mean_outcome
    FROM public.context_receipt_events e
    WHERE e.signal IN ('thumbs_up', 'thumbs_down')
    GROUP BY 1
    ORDER BY 1
```

**HTML Dashboard** (`html_dashboard`)

```yaml
type: dagster_community_components.HtmlDashboardComponent
attributes:
  asset_name: support_bot_report
  group_name: ask_support_report
  output_dir: /tmp/support_bot_report
  title: Ask-Support bot feedback
  subtitle: Per-chunk ratings, preferred chunks and quality trend
  theme: auto
  theme_toggle: true
  accent: "#4f8cff"
  tables:
    - upstream_asset_key: daily_quality
      title: Answer quality by day
    - upstream_asset_key: chunk_feedback
      title: Per-chunk feedback (worst first)
      max_rows: 50
    - upstream_asset_key: preferred_chunks
      title: Chunks the bot now prefers (learned priors)
      max_rows: 25
```

**Knowledge Base Eval** (`knowledge_base_eval`)

```yaml
type: dagster_community_components.KnowledgeBaseEvalComponent
attributes:
  asset_name: ask_support_kb_eval
  group_name: ask_support_kb
  search_resource_key: docs_search
  upstream_asset_key: docs_kb
  k: 5
  min_score: 0.5
  expected_sources_match_mode: contains
  golden_set:   # PLACEHOLDER: replace with real questions from your docs
    - question: How do I get started?
      expected_terms: [install]
    - question: How do I configure authentication?
      expected_terms: [auth]
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: weekly_docs_refresh
  cron_expression: "0 6 * * 1"
  default_status: RUNNING
  asset_keys: [docs_pages, docs_kb_chunks, docs_kb_embedded, docs_kb, ask_support_kb_eval]
---
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: daily_support_report
  cron_expression: "0 7 * * *"
  default_status: RUNNING
  asset_keys: [chunk_feedback, preferred_chunks, daily_quality, support_bot_report]
```

</details>

## How it was tested

- Agent time: 143s over 3 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 104s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
