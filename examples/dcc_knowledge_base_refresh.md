# Knowledge base refresh: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Medium (prompt 10 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_knowledge_base_refresh_demo.sh`](./setup_dcc_knowledge_base_refresh_demo.sh)  
**Components:** `confluence_documents`, `context_engineering_pipeline`, `sql_check`, `failure_alert_sensor`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Keep a vector index of our Confluence space ENG in sync. Detect pages created, updated or deleted since the last run. Re-chunk and re-embed only changed pages, delete vectors for removed pages, and leave unchanged pages alone. Model each Confluence page as an upstream asset so the index has lineage back to its source pages. Add a freshness check that warns if any source page changed more than 6 hours ago without being re-embedded.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Which vector store should hold the index? → **pgvector**
- What is your Confluence Cloud site URL? → **https://YOURSITE.atlassian.net**
- Which Slack channel ID gets the stale-page warnings? → **C0123ABCDEF**
- How often should the sync run? → **every hour**

## What the agent built

Hourly pipeline: `confluence_documents` snapshots space ENG into Postgres, `context_engineering_pipeline` chunks it and embeds only new or changed chunks into pgvector, and removed pages are pruned from the index. A `sql_check` warns when a page changed more than 6 hours ago without being re-embedded, and `failure_alert_sensor` posts that warning to Slack channel C0123ABCDEF. The scaffold script is below. Three names (the sync-mode value, the vector-table metadata columns, and the check name) are unconfirmed.

| Component | Why |
|---|---|
| `confluence_documents` | Pulls full page bodies for space ENG, one row per page with doc_id/updated_at/content_hash. `replace` makes deleted pages disappear from the snapshot. |
| `context_engineering_pipeline` | Chunks pages and embeds into pgvector. `reuse_from` embeds only new or changed chunks, and a mirror-style sync drops vectors of removed pages. |
| `sql_check` | Warn-level check on the index: passes only if no page older than 6h lacks a chunk embedded from its current updated_at. |
| `failure_alert_sensor` | Posts to Slack when the staleness check or either asset fails, including WARN-severity results, and again on recovery. |
| `cron_schedule` | Runs the page sync and index rebuild every hour. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Pages and the vector index live in the same Postgres (`DATABASE_URL`) so the 6-hour check is one SQL query. Pages therefore land in Postgres rather than Snowflake. To keep them in Snowflake, set `destination: snowflake`; the check would then have to compare pages against the index some other way.
- Created and updated pages: `replace` re-lists the space every run, and `reuse_from` skips re-embedding chunks whose content_hash is unchanged. Unchanged pages are still re-chunked (cheap), not skipped. Deleted pages drop out of the snapshot and are removed from pgvector by the sync step.
- UNCONFIRMED: I could not verify the exact value of `sync_mode` on `write_vector_store`. `mirror` is my guess, so confirm it with `dagster-component schema context_engineering_pipeline`. If it's wrong, use whatever value makes pgvector delete vectors for source ids missing from the run.
- UNCONFIRMED: the check SQL assumes the page table is `eng_docs.eng_confluence_pages` and that chunk metadata is a jsonb `metadata` column with `source_id` and `updated_at` keys. The watched check name `eng_kb:sql_check` is also a guess. After the first run, inspect `eng_kb_chunks` and the check name in the Dagster UI and adjust.
- Per-page lineage: every chunk is stamped with its page `source_id` and carries the `eng_confluence_pages` asset as its source. I did not create a graph node per page, because the page set is dynamic. `external_asset_catalog` would only work for a fixed page list.
- The only model call is OpenAI embeddings. I could not confirm that the embed step logs prompt version, model, tokens and cost as asset metadata, so verify that in the run. There are no generative LLM steps and no approval step.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_knowledge_base_refresh_demo.sh -o setup_dcc_knowledge_base_refresh_demo.sh
bash setup_dcc_knowledge_base_refresh_demo.sh            # or: bash setup_dcc_knowledge_base_refresh_demo.sh my_project_name
cd knowledge_base_refresh && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `CONFLUENCE_EMAIL` | Confluence Documents |  |
| `CONFLUENCE_API_TOKEN` | Confluence Documents | yes |
| `DATABASE_URL` | Confluence Documents | yes |
| `OPENAI_API_KEY` | Context Engineering Pipeline | yes |
| `SLACK_BOT_TOKEN` | Failure Alert Sensor | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Confluence Documents** (`confluence_documents`)

```yaml
type: dagster_community_components.ConfluenceDocumentsComponent
attributes:
  asset_name: eng_confluence_pages
  group_name: eng_kb
  base_url: https://YOURSITE.atlassian.net
  email_env_var: CONFLUENCE_EMAIL
  api_token_env_var: CONFLUENCE_API_TOKEN
  space_key: ENG
  body_format: view
  destination: postgres
  destination_credentials_env_var: DATABASE_URL
  dataset_name: eng_docs
  write_disposition: replace
  retry_policy_max_retries: 3
```

**Context Engineering Pipeline** (`context_engineering_pipeline`)

```yaml
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: eng_kb
  group_name: eng_kb
  upstream_asset_key: eng_confluence_pages
  id_column: doc_id
  text_column: content
  metadata_columns: [title, url, updated_at]
  steps:
    - id: chunks
      op: chunk
      chunk_size: 800
      chunk_overlap: 80
      chunk_id_prefix: eng_
    - id: embedded
      op: embed
      provider: openai
      model: text-embedding-3-small
      api_key_env_var: OPENAI_API_KEY
      reuse_from:
        provider: pgvector
        api_key_env_var: DATABASE_URL
        collection_name: eng_kb_chunks
    - id: indexed
      op: write_vector_store
      provider: pgvector
      api_key_env_var: DATABASE_URL
      collection_name: eng_kb_chunks
      sync_mode: mirror
```

**SQL Check** (`sql_check`)

```yaml
type: dagster_community_components.SqlCheckComponent
attributes:
  asset_key: eng_kb
  connection_string_env_var: DATABASE_URL
  severity_override: WARN
  sql: |
    SELECT COUNT(*) = 0 AS all_changed_pages_reembedded
    FROM eng_docs.eng_confluence_pages p
    WHERE p.updated_at < now() - interval '6 hours'
      AND NOT EXISTS (
        SELECT 1 FROM eng_kb_chunks c
        WHERE c.metadata->>'source_id' = p.doc_id::text
          AND (c.metadata->>'updated_at')::timestamptz = p.updated_at
      )
```

**Failure Alert Sensor** (`failure_alert_sensor`)

```yaml
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: eng_kb_stale_pages_alert
  label: ENG Confluence index
  assets: [eng_confluence_pages, eng_kb]
  checks: ["eng_kb:sql_check"]
  include_warnings: true
  notify_on_recovery: true
  slack:
    bot_token_env_var: SLACK_BOT_TOKEN
    channel: C0123ABCDEF
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: eng_kb_hourly
  cron_expression: '0 * * * *'
  asset_keys: [eng_confluence_pages, eng_kb]
  default_status: RUNNING
  if_running: skip
```

</details>

## How it was tested

- Agent time: 86s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 102s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
