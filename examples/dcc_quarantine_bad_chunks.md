# Quarantine bad chunks automatically: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Context receipts (prompt 45 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_quarantine_bad_chunks_demo.sh`](./setup_dcc_quarantine_bad_chunks_demo.sh)  
**Components:** `sitemap_crawler_ingestion`, `context_receipt_store`, `context_engineering_pipeline`, `filter`, `select_columns`, `slack_message_send`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Using the receipts learning loop over our product docs, have the context engineering pipeline quarantine any chunk with at least 5 outcomes where more than 60% are negative, so it's excluded from retrieval on the next rebuild. Produce an asset listing quarantined chunks, their source page, their feedback counts, and a rewrite_candidates list for the docs team. Post the weekly list to #docs.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Where do the product docs come from (sitemap URL, Confluence space, Notion, GitHub repo, Drive folder)? → **Public site via sitemap_crawler_ingestion (give me the sitemap URL)**
- Which vector store holds the knowledge base? → **pgvector**
- Which database holds the receipts and outcomes (thumbs, edits), and which env var has its URL? → **Postgres via env var DOCS_PG_URL**
- What is the Slack channel ID for #docs? → **No safe default**
- Which day and time should the weekly list post? → **Mondays 09:00 UTC**

## What the agent built

Weekly Dagster pipeline: crawl the docs sitemap, rebuild a pgvector knowledge base that flags chunks with at least 5 outcomes and a mostly negative mean as quarantined, then publish the quarantine report and rewrite_candidates assets and post the report to #docs on Mondays at 09:00 UTC. The pipeline's quarantine rule is a mean-outcome threshold, so "more than 60% negative" is approximated as mean below -0.2 (see assumptions).

| Component | Why |
|---|---|
| `sitemap_crawler_ingestion` | Free sitemap crawl of the public product docs. Rows carry doc_id (the page URL), title and content for the chunker. |
| `context_receipt_store` | Holds receipts and outcomes (thumbs, edits) in your Postgres via DOCS_PG_URL, so each rebuild can learn from real feedback. |
| `context_engineering_pipeline` | Builds the pgvector KB (chunk, embed, write) and quarantines chunks with at least 5 outcomes and a mean below -0.2 on each rebuild. |
| `filter` | Keeps only the chunks the rebuild flagged as feedback_quarantined, giving the quarantined-chunks asset. |
| `select_columns` | Shapes the report (chunk, source page, retrieval, rated and mean-outcome counts) and the rewrite_candidates list for the docs team. |
| `slack_message_send` | Posts the weekly quarantine report as one summary message to #docs. |
| `cron_schedule` | Runs the whole chain (re-crawl, rebuild, report, Slack) every Monday at 09:00 UTC. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: sitemap_url (https://docs.example.com/sitemap.xml) and the #docs channel ID (C0123ABCDEF). You gave neither. The channel ID is at the bottom of the channel's details; click the channel name.
- The quarantine block only supports a mean-outcome threshold, not a negative-share one. If outcomes are ±1 thumbs, a share above 60% negative gives a mean below -0.2, so mean_outcome_below: -0.2 with min_outcomes: 5 and min_retrievals: 5 matches your rule. Edits and escalations carry other weights, so the match is only approximate.
- mode: flag on pgvector stamps feedback_quarantined, and the search servers drop those chunks, so they stop being served from the rebuild that flags them. This is the playbook default for pgvector. I assumed the pipeline's output DataFrame keeps the stamped feedback_* columns and the source_id column. If your version doesn't, check the column names with a first run.
- Receipts and outcomes only exist if the serving side writes them. Set the same receipts_sql_* values (DOCS_PG_URL, schema public, prefix docs_) on your knowledge_search_server and on slack_reply's watch_reactions. Ratings take effect on the next weekly rebuild, not instantly.
- Postgres is used for pgvector and receipts, so Snowflake isn't involved. S3 isn't used either; every step passes data as asset values, which suits Dagster+ Serverless. Secrets come from env vars (DOCS_PG_URL, OPENAI_API_KEY, SLACK_BOT_TOKEN).
- No generative LLM step is included. The only model call is the embedding, which records embedding_model per chunk, and the embed step's reuse_from keeps weekly rebuilds cheap. If you later add an LLM step to draft rewrites, use agentic_pipeline; it logs model, tokens, cost and prompt version as asset metadata. No human approval step was requested.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_quarantine_bad_chunks_demo.sh -o setup_dcc_quarantine_bad_chunks_demo.sh
bash setup_dcc_quarantine_bad_chunks_demo.sh            # or: bash setup_dcc_quarantine_bad_chunks_demo.sh my_project_name
cd quarantine_bad_chunks && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `DOCS_PG_URL` | Context Receipt Store | yes |
| `SLACK_BOT_TOKEN` | Slack Message Send | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Sitemap Crawler Ingestion** (`sitemap_crawler_ingestion`)

```yaml
type: dagster_community_components.SitemapCrawlerIngestionComponent
attributes:
  asset_name: docs_pages
  sitemap_url: https://docs.example.com/sitemap.xml   # PLACEHOLDER: your docs sitemap
  group_name: docs_kb
  write_disposition: replace
  skip_unchanged: true
```

**Context Receipt Store** (`context_receipt_store`)

```yaml
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_url_env_var: DOCS_PG_URL
  sql_schema: public
  sql_table_prefix: docs_
```

**Context Engineering Pipeline** (`context_engineering_pipeline`)

```yaml
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: docs_kb
  upstream_asset_key: docs_pages
  id_column: doc_id
  text_column: content
  metadata_columns: [url, title]
  group_name: docs_kb
  description: Product-docs knowledge base (pgvector) with receipt-driven quarantine
  steps:
    - id: chunks
      op: chunk
      chunk_size: 800
      chunk_overlap: 100
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      reuse_from:
        provider: pgvector
        api_key_env_var: DOCS_PG_URL
        collection_name: docs_kb
    - id: indexed
      op: write_vector_store
      provider: pgvector
      api_key_env_var: DOCS_PG_URL
      collection_name: docs_kb
  receipts:
    resource_key: context_receipts
    window_days: 90
    min_retrievals: 5
    min_outcomes: 5
    rewrite_below: -0.2
    quarantine:
      mean_outcome_below: -0.2
      mode: flag
```

**Filter** (`filter`)

```yaml
type: dagster_community_components.FilterComponent
attributes:
  asset_name: docs_quarantined_chunks
  upstream_asset_key: docs_kb
  condition: feedback_quarantined == True
  group_name: docs_kb
```

**Select Columns** (`select_columns`)

```yaml
type: dagster_community_components.SelectColumnsComponent
attributes:
  asset_name: docs_quarantine_report
  upstream_asset_key: docs_quarantined_chunks
  columns: [chunk_id, source_id, title, feedback_retrievals, feedback_rated, feedback_mean_outcome]
  rename:
    source_id: source_page
  group_name: docs_kb
```

**Select Columns** (`select_columns`)

```yaml
type: dagster_community_components.SelectColumnsComponent
attributes:
  asset_name: docs_rewrite_candidates
  upstream_asset_key: docs_quarantine_report
  columns: [source_page, title, chunk_id, feedback_rated, feedback_mean_outcome]
  group_name: docs_kb
```

**Slack Message Send** (`slack_message_send`)

```yaml
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: docs_quarantine_slack_post
  upstream_asset_key: docs_quarantine_report
  token_env_var: SLACK_BOT_TOKEN
  mode: summary
  channel_template: C0123ABCDEF   # PLACEHOLDER: channel ID of #docs
  summary_template: |
    *Weekly docs quarantine report*: {row_count} chunk(s) quarantined (at least 5 outcomes, mostly negative). They are excluded from retrieval on the next rebuild. Docs team: see docs_rewrite_candidates.
    {table_md}
  group_name: docs_kb
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: docs_quarantine_weekly
  cron_expression: "0 9 * * 1"
  execution_timezone: UTC
  default_status: RUNNING
  asset_keys:
    - docs_pages
    - docs_kb
    - docs_quarantined_chunks
    - docs_quarantine_report
    - docs_rewrite_candidates
    - docs_quarantine_slack_post
```

</details>

## How it was tested

- Agent time: 83s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 73s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
