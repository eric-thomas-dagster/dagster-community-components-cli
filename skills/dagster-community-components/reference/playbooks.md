# Playbooks: which components to combine

Recipes for the asks that come up most, ported from the hosted DCC agent. Each names the components and the fields that matter; read every component's schema before writing YAML (`dagster-component schema <id>`), since fields and enums evolve. Component ids are written as they appear in the manifest.

Contents: Migrations · Tool pages · Ingestion to a warehouse · dbt · Replication · File-arrival sensors · Batch ML scoring · Dashboards and KPI pages (html_dashboard) · Interactive dashboards and other websites (static_site) · Hosting · Monitoring and review sites · Dagster+ run history · Stock research · PDF reports · Audio, transcripts and video · Docs chatbots · Ticket bots · Approval and remediation

---

## Migrations (Airflow, ADF, RunMyJobs, StreamSets)

A migration of an existing project is a multi-phase job (inventory, classify, translate, validate, cut over), not a component list. Use the published skill, with `dagster-expert` alongside:

| Moving from | Skill |
|---|---|
| Airflow / MWAA / Cloud Composer / Astronomer | `migrating-airflow-to-dagster`: https://github.com/eric-thomas-dagster/dagster-community-components-cli/blob/main/skills/migrating-airflow-to-dagster/SKILL.md |
| Azure Data Factory / Synapse pipelines / Fabric Data Factory | `migrating-adf-to-dagster`: https://github.com/eric-thomas-dagster/dagster-community-components-cli/blob/main/skills/migrating-adf-to-dagster/SKILL.md |
| Redwood RunMyJobs / SAP CPS | `migrating-runmyjobs-to-dagster`: https://github.com/eric-thomas-dagster/dagster-community-components-cli/blob/main/skills/migrating-runmyjobs-to-dagster/SKILL.md |
| StreamSets Data Collector / Transformer / Control Hub | `migrating-streamsets-to-dagster`: https://github.com/eric-thomas-dagster/dagster-community-components-cli/blob/main/skills/migrating-streamsets-to-dagster/SKILL.md |

Components that help during a migration (a bridge/orchestrator for a phased cutover, a script wrapper) are a secondary note. **Exception:** a migration *site*, where other people upload their pipelines and get a Dagster project back, is a tool page (next section) running the migrating-* skill.

## Tool pages: upload something, get a result from a Dagster run

People hand over a file, a URL or credentials on a web page and get a result back; the work runs in Dagster. Shape: one `skill_run` asset per job → `static_site` with `site_type: tool` → `static_site_publish` `target: vercel`. No schedule.

- **skill_run** runs any Agent Skill (a folder with SKILL.md, fetched from GitHub at its latest commit) or any CLI, in a fresh uv virtualenv per run. `skill_repo` (owner/name) + `skill_path`. `mode`:
  - `script`: runs `commands` (argv lists with `{python} {repo} {skill} {input} {work}` placeholders; packages installed per run). No model.
  - `agent`: Claude follows SKILL.md with a shell and file editor (skills with no script); `agent_api_key_env_var: ANTHROPIC_API_KEY` (the key stays out of the shell).
  - `script_then_agent`: the commands do the bulk, then Claude finishes what they flagged (stubs, failures).
  - `agent_toggle_field: use_claude` plus a checkbox field named `use_claude` on the page makes Claude a per-request choice. `agent_extra_skills` for companion skills as `owner/repo:path` (dagster-expert is `dagster-io/skills:plugins/dagster/skills/dagster-expert`). `agent_token_budget` / `agent_max_turns` cap cost per request.
- **static_site `tool:` block**: `graphql_url` (`https://{org}.dagster.cloud/{deployment}/graphql`), `location_name`, `asset_key`, `fields` (`[{name, label, type: file|url|text|select|secret|checkbox, required, options, show_when, group}]`), `route_field` + `asset_routes` when a select picks one of several skill_run assets, `daily_runs_per_person` / `daily_runs_total`, and a privacy note (say the upload goes to Anthropic when Claude is on).
- **static_site_publish**: `vercel_signin` (`{allowed_email_domains}`) or `vercel_protection`; `vercel_env` copying `DAGSTER_API_TOKEN`, `BLOB_READ_WRITE_TOKEN` (a *private* Vercel Blob store), `SKILL_RUN_SECRET_KEY` (same value in the code location; encrypts secret fields) and `DATABASE_URL` (daily limits).
- **Migration site**: this shape with the migrating-* skills; commands run `tools/migrate_service/runner.py prepare --tool <tool>` then `check`, `mode: script_then_agent`.

## Ingestion to a warehouse (Salesforce, GitHub, Stripe, ...)

- `salesforce_ingestion`, `github_ingestion`, `stripe_ingestion` (and many other `*_ingestion` components) have a `destination` field (dlt destinations) so source → warehouse is **one component + a schedule** (`cron_schedule`). Recommend that shape.
- If the user wants pre-write schema validation: DataFrame path + `pandera_asset_check` + a separate sink (`dataframe_to_bigquery`, `dataframe_to_snowflake`, ... `dagster-component search dataframe_to`). Mention both options.
- These three (and others) use dlt verified sources: run `dlt init` first (`demo-workflow.md` § dlt verified sources).
- "GitHub Pages" is hosting, not GitHub ingestion.

## dbt

dbt runs come from the official `dagster-dbt` integration (its project component). Registry options to search: `enriched_dbt_project`, `dbt_command_asset`, `dbt_cloud_*`. If the user mentions freshness or test failures, add a freshness check and a Slack alert.

`enriched_dbt_project` (and the official dbt project component) always needs `project: '{{ project_root }}/dbt'` (or `dbt_cloud_workspace` for dbt Cloud), even when you only set options like `derive_freshness_policies`: schema.json can't mark it required. If the user has no dbt project yet, write a starter one at `dbt/` (`uv run dbt init`, or a minimal `dbt_project.yml` + `profiles.yml` + one model), add the adapter (`uv add dbt-<adapter>`), and say in the report that they replace it with their own.

## Replication between databases

Postgres/MySQL/MSSQL/Oracle/... → a warehouse: `database_replication` (row-level, ongoing; prefer for periodic sync) or `database_tables_migration` (schema-first, one-shot lift).

## File-arrival sensors

"When a new file lands in S3/GCS/a folder": a monitor sensor (`filesystem_monitor`, `s3_monitor`, or search `monitor` for other stores) that triggers materialization of the downstream ingest asset.

## Batch ML scoring

Pull features (an ingestion component) → score with a model asset (search for the model type: xgboost, sklearn, an LLM component) → write predictions back with a `dataframe_to_<warehouse>` sink → `cron_schedule`.

## Dashboards and KPI pages (html_dashboard)

The user wants a page people open in a browser, refreshed on a schedule, with a consistent look (an LLM-written insights/KPI page).

Shape: data/research components → `agentic_pipeline` with an `op: extract` step whose `output_schema` is html_dashboard's document schema (in its README; `max_tokens: 16000`) → `html_dashboard` (fixed template) → `static_site_publish` to host it → `cron_schedule` with `execution_timezone`.

- Never have an LLM step write the HTML, and never stop at a local file when the user said dashboard or page.
- Deterministic numbers and charts go in `item_data` from a DataFrame (e.g. `technical_indicators` with `output: latest`).
- **Time series get interactive charts:** an `item_series` block (upstream = a long DataFrame of points per item, e.g. `technical_indicators` with `output: all`; `y_columns` like `[close, sma_20, sma_50]`) draws a Chart.js chart per card. Keep `item_data` for per-card metrics and set its `chart_column: null`; a PNG `chart_path` is only a fallback for email/PDF.
- **Restyling** ("navy background", "our brand orange", "serif"): change style fields, not components: `theme`, `accent`, `colors` (bg, panel, panel2, border, text, muted, accent, positive, negative, warning, neutral, chart_bg), `font_family`, `custom_css`. Light/dark: `theme: auto` follows the system; `theme_toggle: true` adds a switch; `alt_colors` sets the other mode. Arrangement: `layout: grid` (default) / `columns` / `stack`. Section order and names come from the extract step's prompt/output_schema. Only when nothing covers it: `custom_css`, or the user's own copy of `template.html.j2` on GitHub via `template_url` (fetched every run).

## Interactive dashboards and other websites (static_site)

Use **static_site** (not html_dashboard) for:
- An **interactive dashboard** people explore (filters, drill-down, cross-filtering; Superset/Looker/Metabase-like) over rows from a DataFrame: `site_type: dashboard`.
- A **blog / newsletter**, **directory / catalog / leaderboard**, **landing page** (often with a sign-up form), **changelog**, **map** of places, a **chat** page, a **tool** page. Check the `site_type` enum for the current list (it also has workbook, summary, pages, hitl).

Shape: rows from `upstream_asset_key` and/or words from an agentic_pipeline extract step (`content_asset_key`) → `static_site` → `static_site_publish` → `cron_schedule` when content changes.

- **dashboard**: `dashboard.tiles` `[{title, kind, x, bucket, group, value, agg, where, width, tab}]`, `dashboard.filters`, `dashboard.time_column` + default range. Tile kinds include number, line, bar, area, pie, table, pivot, scatter/bubble, heatmap, histogram/density/box/violin, candlestick, gantt, funnel, waterfall, sankey, treemap/sunburst, map and more; read static_site's README for each kind's fields.
  - A time column folds into a category with `bucket` / `y_bucket` (weekday, hour_of_day, month_of_year): never precompute those columns.
  - Table `links` (`{column: 'https://...{other_column}...'}`) make cells clickable. Clicking a bar, segment, slice or row cross-filters.
  - `dashboard.live` (`dialect` postgres|snowflake|bigquery|databricks|clickhouse + table or query; secrets only as env var names) queries the warehouse when the page opens, through a generated Vercel/Netlify function: needs a host that runs functions.
- **Rows**: rename columns with `columns` (`{title: name, image: photo_url, lat: latitude}`). **Words**: an extract step wired as `content_asset_key` (landing pages always; model-written blog posts). The model never writes HTML.
- **directory**: `filters`, `sort_by`, `fields`, `rank_by` (leaderboards), `detail_pages: true`, `noun`. **blog**: `keep_posts` (needs an `output_dir` that persists between runs). **map**: lat/lon columns; `fields` go in popups.
- **Forms** (landing pages): the site is static, so the landing document's `form.action` must be an https endpoint the user owns (Formspree, Tally, Basin, a Supabase or Airtable webhook), never Dagster. Name that service as an account needed; suggest an ingestion step to pull submissions back if they want them in the warehouse.
- **Style**: `theme` light/dark/auto, `theme_toggle`, `accent`, `colors`, `font_family`, `custom_css`, `template_url`. Set `base_url` to the hosted URL for RSS and sitemap links.

## Hosting a page

`static_site_publish` `target` (check the enum): s3 (+ CloudFront), gcs, azure_blob, github_pages, netlify, vercel, cloudflare_pages, aws_lambda, azure_static_web_apps, cloud_run, notion, local. A site with functions (chat, tool, `dashboard.live`) needs vercel, netlify, cloudflare_pages, aws_lambda, azure_static_web_apps or cloud_run, not GitHub Pages/S3. Google Sites has no upload API: host elsewhere and embed the URL.

If the user didn't name a host, that's a blocking question (default GitHub Pages for static pages). Don't ask about conventional credentials: `github_token_env_var` (GITHUB_TOKEN, branch gh-pages), `netlify_token_env_var`, `vercel_token_env_var`, the default AWS/GCP/Azure credential chain; list them in the report.

## Monitoring and review sites

Stopgaps for pages Dagster+ doesn't have in the product yet. Each is a site component → `static_site_publish` with `target: vercel` (they read live through Vercel functions, so not GitHub Pages or S3). For company sign-in use `vercel_signin` (`allowed_email_domains`) with `vercel_protection: off`; `vercel_protection: all` limits it to your Vercel team. Secrets go to the project via `vercel_env`.

- **Ingestion health** (Fivetran-style: last sync, failures, Run now, New pipeline PRs): `ingestion_monitor_site` (`graphql_url`, `token_env_var`, `selection`).
- **Data quality / asset check results**: `asset_check_monitor_site` (`selection` with `groups` / `name_patterns` / `exclude_checks`; `links` to the other sites).
- Neither writes an AI summary. If asked for one, add an llm / agentic_pipeline step over the same data and show it on a `static_site` (`site_type: summary`).
- **Human review queue** (approve, reject, answer, edit, audit trail): `static_site` `site_type: hitl` (one site for the deployment) + `hitl_site_gate`, one gate instance per approval folder (`approval_dir`), each paired with a `human_approval_gate` on the same `approval_dir` and `upstream_asset_key`. Needs a Postgres URL (`db_url_env_var`) shared by gate and site.
- **Static data-quality / check-history page (no Vercel or Dagster+ hosting)**: `dagster_plus_asset_check_events_ingestion` (`organization` + `deployment` or `graphql_url`, `token_env_var`, `lookback_days`, `groups` / `asset_keys` / `check_names`) → `static_site` `site_type: dashboard` (pass rate: value `success`, agg avg, format percent; a table of failures filtered on `success`) → `static_site_publish` `target: github_pages` → `cron_schedule`. A snapshot, so it's only as fresh as the schedule; the token stays in the code location, not the page. Create the Pages repo first (`pitfalls.md`).
- **"Refresh hourly"** on a live (function-backed) site: the page queries when it opens, so it needs no schedule. Only static builds need a `cron_schedule`.

## Dagster+ run history

`dagster_plus_run_events_ingestion` (`endpoint_url: https://{org}.dagster.cloud/{deployment}/graphql`, `user_token_env: DAGSTER_PLUS_USER_TOKEN`, `lookback_minutes: null` for full history, `max_records`). Keep its default query (verified, pages by run ID). It already outputs `started_at` / `ended_at` / `created_at` (UTC), `duration_seconds`, `is_failure` (1/0), `runId`, `jobName`, `status`, so feed `static_site` `site_type: dashboard` directly with no prep step.
- Failure rate: value `is_failure`, agg avg, format percent.
- Weekday × hour heatmap: kind heatmap, x `started_at` bucket hour_of_day, y `started_at` y_bucket weekday.
- Filter on `jobName` and `status`. Run tables: `links: {runId: 'https://{org}.dagster.cloud/{deployment}/runs/{runId}'}`.

## Stock research

No custom Python: `market_data_ingestion` (yfinance needs no key; `lookback_days` ≥ 120) → `technical_indicators` (`output: latest`, `chart_dir` for one PNG per symbol) → `tavily_ingestion` (`query_template: '{symbol} stock news analyst ratings price target sentiment'`, `carry_columns: [symbol, close, change_pct, signal, patterns]`, `topic: finance`) → `agentic_pipeline`. Analyst ratings and sentiment come from Tavily's web results; say so. Include a not-financial-advice disclaimer. Often ends in an html_dashboard page.

## PDF reports

`pdf_report` with `template: report` for anything people read (cover, summary, KPI tiles, sections, tables); `template: table` only for a raw data dump. Words from an extract step wired as `content_asset_key`; numbers from the upstream DataFrame. Style: accent, colors, font_family, custom_css, logo_url, page_size, `template_url`. Emailing it: add `smtp_send_asset`.

## Audio, transcripts and video

- **Transcripts** (calls, meetings, podcasts): `audio_diarized_transcriber` (who spoke when) or `audio_transcriber` / `litellm_audio_transcription` / `speech_to_text_asset` → an extract step for summary, action items, topics → Slack, email, Notion or a table. From video: `video_audio_extract_asset` first.
- **Generated audio** (podcast, narration, briefing): an LLM step writes the script → `litellm_text_to_speech` (needs `model`, e.g. `openai/tts-1-hd`) or `cloud_text_to_speech_asset` (Google).
- **Generated video**: `veo_video_generation` (text-to-video, or image-to-video from `gemini_image_generation` stills). `video_model: gemini-omni-1.2-flash` works with a plain Gemini API key; Veo models need Vertex/Veo access. `aspect_ratio: "9:16"` for Reels/Shorts. It bills per second: keep `max_videos` small, mention `dry_run`, flag the cost. OpenAI's Sora API was shut down; never recommend it.
- **Several clips + narration**: clips from `veo_video_generation`, narration from `litellm_text_to_speech`, joined with `video_compose` (`upstream_asset_key` = clips, `audio_asset_key` = narration, `caption_column`), published with `static_site_publish`.

## Docs chatbots (Slack, Teams or a web page over docs / a knowledge base)

The worked example is the registry's `quickstarts/docs_chatbot/` (README: https://raw.githubusercontent.com/eric-thomas-dagster/dagster-component-templates/main/quickstarts/docs_chatbot/README.md, defs `01_...`–`10_...`). The chain:

1. **Source**: `sitemap_crawler_ingestion` for a public site (`sitemap_url`; free, no key), or `confluence_documents` / `notion_documents` / `google_drive_documents` / `github_documents` for internal docs.
   - Google Drive: `drive_folder_ids` (several folders or shared drives; IDs or Drive URLs), `credentials_env_var` naming the env var with the credentials JSON (service account key, or an authorized_user token from `gcloud auth application-default login`). The folders must be shared with the service account.
   - Several sources: one `context_engineering_pipeline` per source, each writing its own pgvector table, so each refreshes on its own schedule. Search them as one: the search server's collection (or a direct chat knowledge base's `table`) may list several tables comma-separated.
2. **`context_engineering_pipeline`** with `per_step_ops: true` (chunk → embed → write_vector_store); `id_column` = the page url so answers can cite it. Rebuilds on pgvector: set the embed step's `reuse_from: {provider: pgvector, api_key_env_var: <Postgres URL env var>, collection_name: <same table as write_vector_store>}` so a rebuild embeds only new or changed chunks.
3. **`knowledge_graph_builder`** with `upstream_asset_key: <kb>_chunks` and steps starting at `op: extract` (reusing the chunks), then `resolve` and `write_graph`. Optional for small corpora.
4. **`hybrid_knowledge_search_server`** (`resource_key` + `mcp_server_resource_key`) over the same vector collection (its `vector_store` block: provider, collection_name, api_key_env_var, embed_provider...) and graph.
5. **A chat agent** (`anthropic_agent` / `openai_agent` / `litellm_agent`) with `mcp_servers: [{server_resource_key: slack_chat_mcp}, {server_resource_key: <search>_mcp}]`, and a system prompt that requires cited answers and forbids invented APIs.
6. **`slack_chat_tools` + `slack_reply` + `slack_agent_request_sensor`** (`asset_selection: [<answer>, <reply>]`). Teams: `teams_chat_tools`, `teams_reply`, `teams_agent_request_sensor`.
7. **`knowledge_base_eval`** with a short `golden_set`, and a weekly `cron_schedule` to re-crawl and rebuild.

**Where the knowledge base lives** is the user's call: if unsaid, ask, with options from write_vector_store's provider enum (today pgvector, lancedb, qdrant, pinecone, s3vectors, chromadb) and default `pgvector`. Write side and search side must use the same provider and `collection_name` (the table), with `api_key_env_var` naming the env var holding the Postgres URL. Pair pgvector with a hosted embedder (`openai` text-embedding-3-small, `cohere` or `litellm`) on both sides so the build carries no torch. chromadb + sentence_transformers only for a local demo.

**Knowledge graph backend** (write_graph, `knowledge_graph_capture_server`, the hybrid server's graph side, `knowledge_graph_search_server`): offer every provider the schemas accept (today `postgres` with `url_env_var` + `table_prefix`, `neo4j`, `memgraph`, `arcadedb`, `falkordb`, `networkx` as a JSON file or `s3://` path); check the enums first. With pgvector in the plan, default to `postgres` (one database). Same backend and connection on every graph component. Ask KB and graph location together.

**Setup to get right** (blocking when missing):
- **Channel**: `slack_agent_request_sensor` needs the channel ID (e.g. `C0123ABCDEF`, at the bottom of the channel's details), not `#name`; several channels: `slack_channel_ids`. Teams: `teams_team_id` and `teams_channel_id` (like `19:xxx@thread.tacv2`; channel → ... → Get link to channel).
- **The Slack app** (`SLACK_BOT_TOKEN`) or Teams Entra app registration (`TEAMS_CLIENT_ID`) is always an account the user needs. The bot polls the channel, so no Events API, public URL or Socket Mode is needed; it answers only in channels it's invited to.

**Ratings / feedback (👍/👎)**: set the search server's receipts storage (`receipts_sql_url_env_var` + `receipts_sql_schema` + `receipts_sql_table_prefix` on Dagster+; `receipts_db_path` only locally) and `slack_reply`'s `watch_reactions: true` with the same receipts_sql_* values. To stop serving downvoted content: a `context_receipt_store` (`backend: sql`, `sql_url_env_var`, `sql_schema`, `sql_table_prefix` matching the search server's) and on the context_engineering_pipeline `receipts: {resource_key: context_receipts, window_days: 90, min_retrievals: 2, min_outcomes: 2, quarantine: {mean_outcome_below: -0.3, mode: flag}}` (`mode: flag`, not exclude, on pgvector; with a graph also set knowledge_graph_builder's `quarantine_source`). Ratings take effect on the next rebuild, not instantly.

**A smarter bot** gives the same agent more tools, not a router/specialist pipeline:
- **GitHub repo + issues KB**: `github_documents` with `files_source: archive`, `file_extensions`, `exclude_globs: ["*/tests/*", "*_tests/*", "*/test_*.py"]`, `resources: files,issues` (add `prs` for "was there a PR that fixed X"), `include_issue_comments: true`, `issues_since`, `access_token_env_var: GITHUB_TOKEN`; its own context_engineering_pipeline and a second `knowledge_search_server` with distinct `resource_key`, `mcp_server_resource_key` and `inspection_asset_name`.
- **A skill**: `skill_resource` (`local_path` to a skill folder in the project, or `git_url` + `git_path`) and `skill_keys: [<key>]` on the agent. For Dagster questions: dagster-io/skills `plugins/dagster/skills/dagster-expert`.
- **Live Dagster+ data**: an inline `mcp_servers` entry `{name: dagster_plus, type: http, url: https://mcp.agent.dagster.cloud/mcp (EU: https://mcp.agent.eu.dagster.cloud/mcp), headers: {Dagster-Cloud-Organization: <org>, Authorization: "Bearer ${DAGSTER_API_TOKEN}"}, instructions: "read-only: never launch, cancel or change anything"}` (`${ENV}` in a header is read from the env). Needs a Dagster+ user token, ideally a read-only service user's.
- **Live GitHub PRs**: `{name: github, type: http, url: https://api.githubcopilot.com/mcp/x/pull_requests/readonly, headers: {Authorization: "Bearer ${GITHUB_TOKEN}"}, instructions: "recent/open/merged PRs; default repo <owner>/<repo>"}`. A knowledge base matches topics, not dates, so "what's recent" needs a live tool.
- **Charts and documents**: `report_tools_server` (`mcp_server_resource_key: report_tools_mcp`, `files_dir: /tmp/<bot>_reports`) on the agent, and the same folder as `slack_reply`'s `report_files_dir` (needs Slack `files:write`).
- Raise the agent's `max_iterations` (~14) and `max_tokens` (~4000), and say in its system prompt which source answers which kind of question.

**A web chat page that answers in seconds**: `static_site` `site_type: chat` with `chat.backend: direct` (a Vercel function searches the pgvector KB and streams Claude's answer, instead of a Dagster run per question). `direct: {table, receipts: {schema, table_prefix, context_name}}` for ratings; `knowledge_bases: [{name, table, description, context_name}]`, `skill_dir`, `mcp_servers: [{name, url, headers, instructions, label}]` (read-only tools unless `read_only: false`), `dagster_plus: {organization, url, token_env_var, deployment}`, `charts: true`. Share links (`direct.share_links`, on by default) save snapshots to `direct.share_table` in the same Postgres. Publish with `static_site_publish` `target: vercel`, `vercel_protection: all`, `vercel_env` copying ANTHROPIC_API_KEY, the embedding key the KB was built with, the Postgres URL and every env var an mcp_servers header names. One project can hold both the Slack bot and the page over the same knowledge bases.

## Ticket bots

A bot that "works tickets" acts on each ticket: a ticket sensor (`jira_issue_sensor`, whose runs carry `jira/issue_key`, `jira/url`, `jira/summary` tags, so the agent's prompt says "Work Jira ticket {tag.jira/issue_key}: {tag.jira/summary}"; or `linear_issue_sensor`, `pagerduty_incident_sensor`, `servicenow_sensor`) plus tools to read and comment (`atlassian_mcp_server` for Jira). Bulk ingestion of past tickets (`jira_ingestion`) is the knowledge-base side, an addition, not a replacement. When the bot keeps a knowledge base or graph and the user didn't say whether to seed it, ask "Seed it from past tickets?" (default Yes): Yes adds the ticket-history ingestion feeding `knowledge_graph_builder` (and write_vector_store) on the same provider as the live capture.

## Approval and remediation

- `run_failure_remediation` reacts to **failed Dagster runs** (evidence, proposal, approval token, allow-listed retry/rerun). It is not how an incident bot acts on a ticket; add it only when they also want failed runs handled.
- For an incident/SRE bot that remediates with human approval, gate the action itself: the agent's proposed action goes to `slack_approval_gate` (approvers react in the channel; `human_approval_gate` / `teams_approval_gate` / `email_approval_gate` otherwise), and the approved step runs it (e.g. a launch through `dagster_workflow_tools`). On the gate: `run_request_on_reject: false` (a rejection launches nothing), `run_request_forward_tags: [jira/issue_key, jira/url, jira/summary]` (the acting step's prompt can say "Run the approved fix for {tag.jira/issue_key}") and `approval_key_tag: jira/issue_key` (one Slack message per ticket; otherwise an unpartitioned gate reuses its first message).
- Inside an `agentic_pipeline`, an `op: approve` step is the gate; see `pitfalls.md` for its shape.
- Don't write a system prompt that says the agent can't remediate when the user asked for remediation with approval.

## Verified answers from a data agent (checkpoint gate)

When an agent's numbers must be verified before anyone sees them ("only accept answers whose numbers reproduce", "submit an artifact", "block unverified answers"):

- **`checkpoint`** is the gate (required: `asset_name`, `upstream_asset_key`, `ledger`). It provides a `submit_artifact` MCP tool; each artifact (question, answer, metric, definition, numbers cited, context commit) is re-verified by five deterministic checks plus optional LLM-judge verifiers. An artifact asset and an accepted asset share a dynamic partition, a sensor turns each new ledger entry into a run, and a blocking asset check on the agent's asset (`gated_asset_keys`, at least one) fails unless an accepted artifact exists (`always_require_artifact` mode forces one per run).
- The agent itself: `agentic_pipeline` (a `tool_use_loop` step with the checkpoint's MCP server and `required_tool_calls` naming submit_artifact) or another agent component that takes MCP servers.
- Accepted/rejected tables: flatten the artifact and accepted assets to DataFrames (`agent_result_to_dataframe`), filter, then a warehouse sink. Downstream of the checkpoint's sensor needs its own trigger (see `reference/pitfalls.md`).
- There is **no dbt Semantic Layer component**: for "use the canonical metric definitions", either point checkpoint's `metric_definitions_source` at the context repo format it documents, or give the agent the dbt MCP server and restrict its tools; say which in the report.

## Context receipts (what the agent knew, learning from outcomes)

**When the ask says the agent should get better** ("learns as it goes", "improves with every incident", "smarter over time", receipts): that claim needs a measurable loop, and a short prompt never says how "better" is measured. Ask, ahead of anything with a default: (1) which signals mark an answer good or bad (thumbs on the reply, the final resolution matching the bot's top hypothesis, the ticket reopening, a human overriding it); (2) whether to keep context receipts (default yes); (3) how improvement is shown: a weekly scorecard (answers, % matching the resolution, time to first answer, thumbs ratio, context that gained or lost weight), a per-ticket audit (the answer, the exact context it saw, every outcome), or both (default both, as `sql_transform` assets over the receipt tables). Then wire the components below, plus `knowledge_graph_builder` on resolved tickets so the graph grows with each one.

- **`context_receipt_store`**: receipts of what each answer retrieved and excluded, outcomes (thumbs, edits, escalations), learned item priors, and an optional sensor that flags stale reads and can request rebuilds.
- **`receipt_outcome_ingestion`** (required: `source`, `mapping`): turns real feedback (a warehouse table, files, or an HTTP API such as Zendesk CSAT) into outcomes, idempotently and incrementally.
- **`context_receipt_sync`** (required: `store_resource_key`, `dataset`): ships receipts to BigQuery or any SQLAlchemy database (Snowflake, Postgres, ...) for joining with warehouse data.
- Reaction feedback from chat: the `slack_reply` / `teams_reply` components can watch reactions on the bot's replies (`watch_reactions`, with `positive_reaction` / `negative_reaction`) and record them as outcomes.

## Per-record approvals and actions (refunds, credits, account changes)

When each record (a refund request, a ticket, an order) needs its own decision and possibly its own approval:

- **One run per record:** a `sql_monitor` sensor over the source table/view adds each new id as a dynamic partition and launches a job for it (the id as run key). The pipeline is then partitioned on that dynamic partition, so approvals, logs and retries are per record.
- **Gates:** `agentic_pipeline` approve steps park the run until a token is written (`agent_review_queue` lists what's pending; `approval_audit_asset` records decisions). A `when` guard takes one condition; for "A or B" (amount >= 500 OR model says suspicious), compute a single deterministic column upstream (e.g. in the SQL that reads the record) and guard on it, rather than chaining guards. Keep money thresholds in SQL, not in the model's output.
- **The action:** use a dedicated component when one exists (search the vendor + verb). Refunds: `stripe_refund` (idempotency key per row, `skip_already_refunded`, `dry_run`, per-row status output to log). Otherwise the vendor's MCP server component through an `mcp_call` step. Say in the report that remote MCP tool arguments can't be validated offline.
- **Never twice:** dedupe at every layer: the run key, a view that excludes ids already in the decision table, an idempotency key on the API call, and a merge (not append) into the decision log on the record id.
- **Decision log:** build the row deterministically from step results and write it with a warehouse sink (merge on the id); don't have an LLM copy fields into it. Rejected approvals stop the run, so record them too (`approval_audit_asset`) and say where they land.
- **Reviewer edits, then a reply to the requester:** `hitl_site_gate` with `allow_edit: true` (reviewers edit the output; `edited_output` goes downstream) needs `static_site` (`site_type: hitl`) + `static_site_publish` + a Postgres `HITL_DATABASE_URL`. Before an email sink, turn an `agentic_pipeline` step dict into rows with `agent_result_to_dataframe`, then `smtp_send_asset` `mode: per_row` with `to_template: '{requester_email}'`. Carry the requester's address through deterministically (a SQL column), not copied by the model.
- **Several inputs into one pipeline:** `agentic_pipeline` has one `source`; bring other assets in through `inputs` ports (and `mcp_call` steps for live tools).
- **Partition support varies:** before choosing a per-record design, check each component's `partition_type` enum for `dynamic`; some readers/sinks only take time partitions.

