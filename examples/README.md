# Examples

End-to-end Dagster pipelines built entirely from registry components.
Each demo:

- Runs end-to-end with a single `curl | bash` then `dg launch`
- Lists exactly what it needs (auth, infra, env vars, cost)
- Has been **validated against real systems**, not just type-checked

The demos are grouped by what they need to run.

## Curated tours (start here)

Meta walkthroughs that index the highest-value demos + tell a story across them:

| Tour | Purpose |
|---|---|
| **[Pipeline components tour](pipeline_components_tour.md)** | The `MLPipelineComponent` + `AgenticPipelineComponent` + sibling `polars_pipeline` / `pyspark_pipeline` / `snowpark_pipeline` / `warehouse_pipeline` family — one YAML shape across six execution engines. Reading path: wine_ml → wine_ml_pipeline_component → agentic_pipeline. Best 45-minute tour for the "one YAML, whole pipeline" story. |
| **[Deploying to Dagster+ (umbrella)](deploying.md)** | The one-stop concept doc — code location vs deployment terminology, agents + queues, branch deployments, Serverless vs Hybrid, dependency handling, plus a scenario matrix pointing at the right tool for every shape. Analog to Prefect's `/concepts/deployments`. Start here if you're new to Dagster+ deployment. |
| **[`dg-deploy` CLI wrapper — full reference](dg_deploy.md)** | Ergonomic single-command wrapper for `dg plus deploy`. Deploys a loose `.py`, folder of `.py`, existing dg-native project (including full `uvx create-dagster` projects), or auto-migrates a legacy `dagster_cloud.yaml`. Modes: Serverless (pex, no Docker), Hybrid (docker + push to your registry), `--dev` (local UI at :3000), `--run` (one-shot local materialize), `--from user/repo/path.py` (curl-and-deploy from GitHub), `--no-mutate` (CI-safe: refuses any project-dir writes). Source: [`lib/dg_deploy.sh`](./lib/dg_deploy.sh). |
| **[Single-file → Dagster+ Serverless (pex, no Docker)](single_file_serverless.md)** | The Prefect-parity story for Dagster+ Serverless. 2 files, ~30 lines of boilerplate around your actual code. Deploys as a **pex bundle** — no Docker, no image registry, no build step. Projects: [`serverless_minimal/`](./serverless_minimal/) (floor — 2 assets, zero external services), [`data_engineering_serverless/`](./data_engineering_serverless/) (real content — 5-asset HN pipeline, no API keys), [`agentic_tour_serverless/`](./agentic_tour_serverless/) (richer LLM example — needs `OPENAI_API_KEY`). Wrapper CLI at [`lib/dg_deploy.sh`](./lib/dg_deploy.sh) — `bash dg-deploy my_flow.py` auto-detects deps + `--from user/repo/path.py` GitHub fetch. **Locations verified live at a private Dagster+ prod deployment**: `hello`, `cli-verify`, `data-engineering`, `migrated-verify`, `migrated-hybrid-verify`, `inplace-verify`, `fullproj-verify`. |
| **[Hybrid git-runner — deploy once, iterate with `git push`](hybrid_git_runner/README.md)** | The Hybrid answer. A runner container (subclass of [`script_orchestrator`](https://github.com/eric-thomas-dagster/script_scheduling_and_orchestration)'s `ScriptGithubComponent`) deployed ONCE to your Hybrid agent; new flows appear in Dagster+ by pushing them to a git repo it watches. Docker enters the picture ONLY for this one-time image build; iteration is `git push`. Three deploy modes (prebuilt / build+push / --image override). Multi-deployment topology (prod/staging/dev with same runner + different env vars). Branch deployments auto-route to PR branches. |
| **[Prefect vs. Dagster+ — the single-file story](prefect_vs_dagster_single_file.md)** | Honest 3-way side-by-side (Prefect Managed / Dagster+ Serverless via pex / Dagster+ Hybrid via git-runner). Both Dagster+ paths skip the "docker build per iteration" cost that would otherwise show up in a naive Hybrid deploy. Multi-deployment + branch-deployment differentiators Prefect doesn't cleanly match. |
| **[Event Automation (Prefect Automations shape)](event_automation.md)** | Prefect's Automations page as ONE Dagster YAML component. **35 trigger types** covering every observable state in Dagster: run lifecycle (`run_status` / `run_duration` / `run_stuck` / `run_startup_slow`), asset events (`asset_materialized` / `asset_observation` / `asset_check_failed`), data quality (`metric_threshold` / `metadata_match` / `asset_value_change` / `freshness_violation` / `absence`), platform health (`daemon_heartbeat` / `code_location_status` / `sensor_failing` / `concurrency_hit`), errors + logs (`step_error` / `log_pattern` with stdout+stderr for K8s/ECS container output), external (`schedule` / `http_poll` / `sqs_poll`), plus **17 action types** (`materialize` / `launch_job` / `cancel_run` / `retry_run` / `webhook` / `slack` / `pagerduty` / `opsgenie` / `discord` / `teams` / `mattermost` / `email` / `sns` / `sqs` / `toggle_sensor` / `toggle_schedule` / `emit_event`). Compound `all_of` + `any_of` triggers give AND/OR logic. Under the hood every automation becomes a real Dagster sensor — full UI, tick history, no separate mini-app. Comprehensive pytest suite (56 tests, all passing). `bash setup_event_automation_demo.sh` for a live demo that fires a webhook on run failure + cron heartbeat. |

## Start here

The ten demos that best answer *"why Dagster on top of my existing stack?"*. Each has been live-validated end-to-end. Skim these first; the depth tables below hold the long tail (~200 more).

| Demo | Why | Cost |
|---|---|---|
| **[Automation-conditions analyzer](automation_analyzer.md)** | Imperative → declarative migration tool. Reads a project's existing schedules + jobs and emits proposed `AutomationConditionApplicatorComponent` rules + a plan of what to disable. `uvx --from dagster-community-components-cli dagster-analyze-schedules`. | $0 |
| **[dbt Slim CI](dbt_slim_ci.md)** | Build only state-modified dbt models on PR deploys, keep morning schedule as full builds. **Three approaches** — ⭐ start with (A) `code_version_changed()` automation condition (zero CI plumbing, least failure-prone), fall through to (B) asset_selection enumeration at CI time via `dbt ls --state`, or (C) translator subclass that tags every asset `dbt/state=modified\|unchanged\|new` so selections like `tag:dbt/state=modified and owner:data-team` work anywhere. Full GH Action snippets for GH artifacts / dbt Cloud / S3. | $0 |
| **[MLflow pipeline (end-to-end MLOps)](mlflow_pipeline.md)** | Uses all 7 MLflow components: workspace + experiment sensor + model sensor + version check + promotion + inference + resource. Trains → registers → promotes → scores, self-contained sqlite MLflow backend. Complementary to official `dagster-mlflow` (which handles the tracking-in-during-training side). | $0 |
| **[Doris + StarRocks (OSS MPP)](doris_starrocks.md)** | Docker-local end-to-end for 6 Doris/StarRocks components (workspace + resource + query + sink + external + routine-load sensor). One demo shell, two engines — both speak MySQL wire protocol so the same YAML validates against `apache/doris` and `starrocks/allin1-ubuntu`. Round-trip: seed 5 rows → SQL query → new DataFrame → bulk-load back in. | $0 |
| **[Message-driven dbt](dbt_queue_driven.md)** | External-queue orchestration of dbt — sensor picks up "build model X with these vars" or "build all", subclasses the official dbt component for runtime vars, publishes success back to a queue as an asset. | $0 |
| **[dbt + ML + dbt (mid-DAG Python)](dbt_ml_pipeline.md)** | The flagship "why Dagster over Airflow" — a Python ML asset sitting between two sets of dbt models, all in one lineage graph. Airflow can't do this. | $0 |
| **[dbt + LLM + dbt (mid-DAG generative)](dbt_llm_pipeline.md)** | Same shape, LLM in the middle. LangChain generates personalized retention emails between dbt models. | ~$0.01 |
| **[Cube semantic layer + LLM](cube_query.md)** | Cube as the LLM safety layer — LLM never touches raw SQL, gets governed metrics from Cube instead. | $0 simple, ~$0.01 LLM |
| **[CRM reconciliation (HubSpot + Salesforce)](crm_reconciliation.md)** | Every RevOps team's "we have both HubSpot and Salesforce" problem. Outer-join contacts across both, get HS-only + SF-only + both. Synth data locally; swap for real ingestion in prod. | $0 |
| **[Temporal — full four-mode integration](temporal_workflow.md)** | Dagster ↔ Temporal: start, observe, push (signals), pull (queries). Real dev-server + Python worker + SWAPI activity. | $0 |
| **[Temporal signal + query (long-lived workflows)](temporal_signal_query.md)** | Push state INTO / pull state OUT of a running Temporal workflow from Dagster assets. | $0 |
| **[Vercel — deployment observation](vercel_deployment.md)** | Dagster observes Vercel deploys; downstream data assets gate on production going live. | $0 |
| **[Vercel AI Gateway agent (multi-provider LLM)](vercel_ai_gateway_agent.md)** | One Vercel key routes to any provider (OpenAI / Anthropic / Google / xAI) with automatic fallback. | ~$0.005 |
| **[LangGraph agent (multi-step reasoning)](langgraph_agent.md)** | Multi-step LangGraph `StateGraph` (plan / research / critique / synthesize) as one Dagster asset. | ~$0.005 |
| **[Agent + MCP tool loop (three-component family)](agent_family.md)** | Real MCP filesystem tools driven by an OpenAI agent, with an LLM judge grading the trajectory. The template for any tool-using agent. | ~$0.005 |
| **[Durable OpenAI Agent (retry-safe replay journal)](durable_openai_agent.md)** | Real `openai-agents` SDK agent wrapped in a replay journal — a forced retry proves the LLM turn isn't re-billed. Two companion demos: [human-in-the-loop tool-approval park/resume](durable_openai_agent_hitl.md) (approvable by an unmodified `slack_approval_gate`/`teams_approval_gate`, zero code changes) and [the same journal backed by `StateStoreResource`](durable_openai_agent_state_store.md) (local-or-cloud) instead of a plain local path. | ~$0.001 |
| **[Supabase pgvector RAG (real vector search + grounding)](supabase_rag.md)** | The RAG demo everyone is building right now — real 1536-d OpenAI embeddings + Supabase pgvector RPC + LLM grounded on retrieval. Local Supabase via CLI. | ~$0.01 |
| **[Firebase (via emulator)](firebase_emulator.md)** | Live-validated Firestore ingestion with filters, running against the official Firebase Emulator Suite. Zero cloud, zero account. | $0 |
| **[PII detection + LLM redaction check](pii_redaction.md)** | Two-pass compliance: Presidio detects PII → redactor scrubs → LLM double-checks each redacted row didn't miss anything (fresh eyes on the scrubbed output). | ~$0.005 |
| **[Data Quality agent — anomaly + LLM explanations](data_quality_agent.md)** | Every DQ pipeline flags "row 42 is anomalous" — no one has time to figure out **why**. Statistical detection + LLM writes a business-plausible reason + concrete followup check per anomaly. | ~$0.005 |
| **[Data Doctor — agent picks remediations from a bounded action space](data_doctor.md)** | The **agent decides what the pipeline does**. gpt-4o-mini looks at each column's DQ profile and picks ONE action from a bounded, safe list (drop_nulls / fill_median / clip_outliers / dedup / …). Full audit trail. This is the "AI decides, Dagster executes" pattern. | ~$0.005 |
| **[Adaptive Triage Router — LLM picks *which downstream* runs per row](adaptive_triage.md)** | Row-by-row content-based routing. Incoming support tickets → LLM classifies into billing / bug / churn_risk / spam / other → `router` fans out to per-route sinks. 100% existing components. | ~$0.005 |
| **[Adaptive Backfill Detective — LLM picks *how to fill each gap*](adaptive_backfill.md)** | Per-partition gap analysis. IoT-sensor readings with random dropouts → LLM picks ok / interpolate / re_ingest / escalate per (sensor, day) → per-action queues. The "adaptive ops" shape. | ~$0.005 |
| **[Supervisor Agent — LLM picks *which agents to call*](supervisor_agent.md)** | The "agent of agents" pattern. A planner LLM picks from a bounded YAML-declared tool set (web_search / kb_expert / math_expert / translator / critic), each pick fans out to its own asset, synthesizer LLM writes the final grounded answer with inline tool citations. | ~$0.02 |
| **[MCP Tool Picker — LLM picks *which MCP tools to call*](mcp_tool_picker.md)** | Same as Supervisor Agent, but tools are **real MCP calls** (stdio / http / sse) instead of LLM personas. Demo uses `@modelcontextprotocol/server-filesystem`; swap for Postgres / GitHub / Slack / Dagster+ MCP in prod. | ~$0.01 |
| **[Adaptive Research Brief — LLM decides *how many things* to research](adaptive_research_brief.md)** | Where DynamicOutput / dynamic partitions fits. Planner LLM picks N sub-topics at runtime (could be 3, could be 12); row-wise researcher writes a note per subtopic; synthesizer combines into a markdown brief. | ~$0.02 |
| **[Iterative Supervisor Agent — chained tool use with per-step lineage](iterative_supervisor_agent.md)** | The **ReAct loop as N real Dagster assets.** Planner runs every step, sees prior tool outputs, picks next tool or `done`. Fixes the placeholder-in-args limitation of single-shot Supervisor. Static DAG, dynamic termination via short-circuit. | ~$0.02 |
| **[Catalog Agent — LLM picks from the live 900-component registry, executes real, with schema discovery](catalog_agent.md)** | The apex. Per-step planner picks REAL components from the manifest; executor materializes them in-process; each step sees the ACTUAL columns of prior steps' outputs so it can plan against customer data with unknown schemas. | ~$0.02 |
| **[Planned Catalog Agent — LLM plans once, real assets forever](planned_catalog_agent.md)** | `dg.StateBackedComponent` variant of `catalog_agent`. Same trajectory + real materializations, but run ONCE at prepare time (`write_state_to_path`) and cached to Dagster's native state store. Every subsequent load emits REAL Dagster assets (no step_N wrappers) — zero LLM cost per run. Perfect for the "input a task in the Dagster+ UI, real assets appear" UX. | ~$0.02 once |
| **[Maintainer Investigation Room — the "AI agentic-orchestration" pattern, Dagster-honest](maintainer_investigation_room.md)** | AI-driven GitHub issue triage as a real Dagster asset graph. Single-YAML `AgenticPipelineComponent` v2: GitHub MCP fetch (via the new `mcp_call` op) → 4 typed-input specialists → 6-input `preliminary` synthesize → skeptic → 4-input `decision` synthesize → maintainer-facing report, gated on a human-signed JSON token. Every port is an asset key — downstream dbt / warehouse assets depend on them, Insights alerts key off the approval check. Ships with a zero-to-something test: a fresh Claude Code session with only `CLAUDE.md` installed composed a validating defs.yaml from an NL prompt in one pass. | ~$0.03 |
| **[Maintainer Investigation Room v3 — every new AI-agentic primitive, one pipeline](maintainer_investigation_room_v3.md)** | The **comprehensive** MIR — same triage pattern rebuilt to exercise every AI-agentic primitive from v0.10.69–v0.10.73: `per_step_ops: true` (11 step_keys in the Runs page + native per-op retry), `fastmcp` transport, `tool_use_loop` (open-ended agent tool-use on repo exploration), `handoff` op to a LangGraph state machine (for the reproduction analysis), `debate` (3 skeptic proposers + arbitrator), `critique_loop` (drafter + critic × 2), plus `SlackApprovalGateComponent` for Slack quorum HITL. 11 first-class Dagster assets per triage, 20-30 total LLM calls per run. Dagster IS the harness at the pipeline level; LangGraph is one step; adjacent MCP + fan-out + HITL steps stay Dagster-native. | ~$0.05 |
| **[Typed named inputs — the "any op joins from any prior op by port name" primitive](typed_named_inputs.md)** | The v2 wiring shape that makes the maintainer-investigation demo work. Adds `inputs: {port_name: {from: step_id} \| {literal: value}}` to every text-emitting op in `AgenticPipelineComponent`. Each port becomes a `{port_name}` placeholder in `prompt_template` + `system_prompt` (and, for `mcp_call`, in string `tool_args`). Standard typed-I/O execution-plan shape, on Dagster's substrate where every port becomes a queryable asset key. Backward-compat: `source: <id>` and `sources: [<ids>]` still work. | — |
| **[Prospect Recon — a real production routine, not an illustration](prospect_recon.md)** | A full-fidelity Dagster port of an actual personal sales-engineering routine, meant to replace it (not demo it): Calendar+Drive signals pick which handed-off prospect to work next, an agentic `tool_use_loop` researches them across Drive/Notion/Tavily web search, `context_engineering_pipeline` builds a governed per-prospect knowledge base (chunk → redact → dedupe → classify → embed, with a real context-receipt store), a forced-function-call step reads that KB to write a structured brief, and the brief is committed to a real downstream repo (`dagster-demo-factory`) plus a Gmail draft + Slack DM. The **Dagster + FastMCP + Prefect** story in one project: Dagster shows the asset graph/history, FastMCP governs the generation-time context-consumption receipt, Prefect (a separate, unmodified routine) reads the committed brief overnight. No safe synthetic scenario to auto-run (needs your own real Calendar/Drive data) — scaffolds, then stops before launch. | real LLM + API calls per run |

## Built from one prompt (DCC agent + skill)

Each of these started as a plain-English request and was turned into a project from registry components by the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) or by Claude Code with the [dagster-community-components skill](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills/dagster-community-components). The setup script builds the project, prompts for the env vars it needs, and runs `dg check defs`, which passed for every row. Unlike the demos below, **none has been run against live systems** yet. Full list with all 52 prompts: [DCC agent test prompts](dcc_agent_prompts.md). Try them on the site: [Prompts to try](https://dagster-component-ui.vercel.app/prompts).

| Demo | Components | Highlights |
|---|---|---|
| [Ticket triage](dcc_ticket_triage.md) | `zendesk_ingestion`, `agentic_pipeline`, `slack_approval_gate`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `dataframe_to_http`, `sql_check`, `cron_schedule` | Easy tier, prompt 1 |
| [Lead enrichment](dcc_lead_enrichment.md) | `salesforce_resource`, `salesforce_record_sensor`, `salesforce_ingestion`, `tavily_tool_server`, `agentic_pipeline`, `slack_approval_gate`, `agent_result_to_dataframe`, `salesforce_record_upsert` | Easy tier, prompt 2 |
| [Invoice extraction](dcc_invoice_extraction.md) | `s3_monitor`, `structured_document_extractor`, `filter`, `dataframe_to_snowflake`, `sql_check`, `asset_job`, `failure_alert_sensor` | Easy tier, prompt 3 |
| [Review sentiment](dcc_review_sentiment.md) | `rest_api_ingestion`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `pandas_pipeline`, `slack_message_send`, `cron_schedule` | Easy tier, prompt 4 |
| [PII tagging](dcc_pii_tagging.md) | `python_asset`, `cron_schedule`, `failure_alert_sensor` | Easy tier, prompt 5 |
| [Meeting notes to tasks](dcc_meeting_notes_to_tasks.md) | `snowflake_resource`, `google_drive_documents`, `dataframe_to_snowflake`, `database_query`, `atlassian_mcp_server`, `agentic_pipeline`, `agent_result_to_dataframe`, `cron_schedule` | Easy tier, prompt 6 |
| [Contract clause check](dcc_contract_clause_check.md) | `s3_monitor`, `asset_job`, `cloud_documents`, `file_ingestion`, `append_fields`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `slack_message_send` | Easy tier, prompt 7 |
| [RAG answer with citations](dcc_rag_answer_citations.md) | `snowflake_resource`, `database_query`, `rag_pipeline`, `python_asset`, `dataframe_to_snowflake`, `sql_check`, `cron_schedule` | Medium tier, prompt 8 |
| [Refund approval](dcc_refund_approval.md) | `sql_monitor`, `asset_job`, `database_query`, `agentic_pipeline`, `slack_approval_gate`, `python_callable_asset`, `dataframe_to_snowflake`, `interval_schedule` | Medium tier, prompt 9 |
| [Knowledge base refresh](dcc_knowledge_base_refresh.md) | `confluence_documents`, `context_engineering_pipeline`, `sql_check`, `failure_alert_sensor`, `cron_schedule` | Medium tier, prompt 10 |
| [Data-quality triage](dcc_data_quality_triage.md) | `event_automation`, `dagster_instance_tools`, `mcp_server_resource`, `anthropic_agent`, `agent_result_to_dataframe`, `github_resource`, `github_issue_upsert`, `slack_message_send` | Medium tier, prompt 11 |
| [Schema-change review](dcc_schema_change_review.md) | `database_query`, `detect_changes`, `dagster_instance_tools`, `agentic_pipeline`, `slack_approval_gate`, `dataframe_to_table`, `event_automation`, `cron_schedule` | Medium tier, prompt 12 |
| [Multi-source research brief](dcc_research_brief.md) | `sql_monitor`, `asset_job`, `salesforce_ingestion`, `neo4j_reader`, `database_query`, `tavily_ingestion`, `dataframe_join`, `dataframe_union`, `agentic_pipeline`, `hitl_site_gate`, `human_approval_gate`, `agent_result_to_dataframe`, `smtp_send_asset`, `static_site`, `static_site_publish` | Medium tier, prompt 13 |
| [SQL generation with guardrails](dcc_sql_generation_guardrails.md) | `agentic_pipeline`, `python_asset`, `slack_approval_gate`, `dataframe_to_snowflake`, `sql_check` | Medium tier, prompt 14 |
| [Agent through MCP](dcc_agent_through_mcp.md) | `anthropic_agent`, `agent_result_to_dataframe`, `slack_message_send`, `cron_schedule` | Medium tier, prompt 15 |
| [Daily partitioned classification with model backfill](dcc_partitioned_classification_backfill.md) | `database_query`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_join`, `pandas_pipeline`, `metric_threshold_alert` | Hard tier, prompt 16 |
| [Model swap with a rollback check](dcc_model_swap_rollback.md) | `database_query`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `slack_message_send`, `slack_approval_gate`, `snowflake_sql_asset`, `cron_schedule` | Hard tier, prompt 17 |
| [Incremental entity resolution](dcc_entity_resolution.md) | `salesforce_ingestion`, `stripe_ingestion`, `zendesk_ingestion`, `snowflake_sql_asset`, `database_query`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `approval_audit_asset`, `asset_to_job_trigger_sensor`, `cron_schedule` | Hard tier, prompt 18 |
| [Freshness-aware agent](dcc_freshness_aware_agent.md) | `dagster_instance_tools`, `dagster_workflow_tools`, `mcp_toolbox_server`, `agentic_pipeline` | Hard tier, prompt 19 |
| [Cost-capped batch](dcc_cost_capped_batch.md) | `cloud_documents`, `litellm_batch_completion`, `python_asset`, `event_automation`, `cron_schedule` | Hard tier, prompt 20 |
| [Human approval mid-backfill](dcc_approval_mid_backfill.md) | `snowflake_resource`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `database_query`, `slack_approval_gate`, `cron_schedule` | Hard tier, prompt 21 |
| [Lineage-driven reprocessing](dcc_lineage_reprocessing.md) | `python_asset`, `human_approval_gate` | Hard tier, prompt 22 |
| [Evals as data products](dcc_evals_as_data_products.md) | `database_query`, `llm_judge`, `formula`, `dataframe_to_snowflake`, `summarize`, `sql_check`, `cron_schedule` | Hard tier, prompt 23 |
| [Agent writing a pipeline](dcc_agent_writing_pipeline.md) | `stripe_ingestion`, `snowflake_resource`, `cron_schedule`, `freshness_check`, `enhanced_data_quality_checks`, `failure_alert_sensor` | Hard tier, prompt 24 |
| [Selective backfill after a prompt change](dcc_selective_backfill_prompt_change.md) | `snowflake_resource`, `database_query`, `litellm_batch_completion`, `python_asset`, `slack_approval_gate` | Canvas-hard tier, prompt 25 |
| [Which agent decisions used stale or bad data?](dcc_stale_data_decisions.md) | `dagster_plus_asset_events_ingestion`, `dagster_plus_run_events_ingestion`, `pandas_pipeline`, `dataframe_to_snowflake` | Canvas-hard tier, prompt 26 |
| [Agent outputs feeding other pipelines](dcc_agent_outputs_feeding_pipelines.md) | `database_query`, `litellm_batch_completion`, `pandas_dataframe_check`, `dataframe_to_snowflake`, `enriched_dbt_project`, `html_dashboard` | Canvas-hard tier, prompt 27 |
| [Checks that block downstream agents](dcc_blocking_checks.md) | `database_query`, `enhanced_data_quality_checks`, `litellm_batch_completion`, `cron_schedule`, `failure_alert_sensor`, `event_automation`, `python_asset` | Canvas-hard tier, prompt 28 |
| [Compliance audit trail](dcc_compliance_audit_trail.md) | `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_s3`, `approval_audit_asset`, `python_asset` | Canvas-hard tier, prompt 29 |
| [Scheduled and event-driven at once](dcc_scheduled_and_event_driven.md) | `snowflake_resource`, `python_callable_asset`, `asset_job`, `python_sensor`, `cron_schedule`, `failure_alert_sensor` | Canvas-hard tier, prompt 30 |
| [Resume a failed run without paying twice](dcc_resume_without_paying_twice.md) | `python_asset`, `failure_alert_sensor` | Canvas-hard tier, prompt 31 |
| [Real-time agent reply](dcc_realtime_agent_reply.md) | `knowledge_search_server`, `anthropic_agent`, `asset_job` | Latency / conversation tier, prompt 32 |
| [High-volume, per-event branching](dcc_per_event_branching.md) | `webhook_inbox_sensor`, `agentic_pipeline`, `agent_result_to_dataframe`, `filter`, `slack_message_send`, `human_approval_gate`, `filesystem_monitor`, `pagerduty_resource`, `pagerduty_incident_upsert`, `asset_job`, `python_asset` | Latency / conversation tier, prompt 33 |
| [Multi-turn conversation with memory](dcc_multi_turn_chat_memory.md) | `snowflake_resource`, `sql_monitor`, `sql_transform`, `sitemap_crawler_ingestion`, `context_engineering_pipeline`, `knowledge_search_server`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `asset_job`, `cron_schedule`, `dagster_plus_run_events_ingestion`, `summarize` | Latency / conversation tier, prompt 34 |
| [Verified metric answer](dcc_verified_metric_answer.md) | `database_query`, `mcp_server_resource`, `checkpoint`, `agentic_pipeline`, `agent_result_to_dataframe`, `filter`, `dataframe_to_snowflake`, `failure_alert_sensor` | Checkpoint gate tier, prompt 35 |
| [Hallucination trap](dcc_hallucination_trap.md) | `context_sql_tool_server`, `checkpoint`, `agentic_pipeline`, `python_asset`, `event_automation` | Checkpoint gate tier, prompt 36 |
| [Weekly exec brief with verified numbers only](dcc_weekly_exec_brief_verified.md) | `database_query`, `checkpoint`, `agentic_pipeline`, `hitl_site_gate`, `static_site`, `static_site_publish`, `agent_result_to_dataframe`, `filter`, `smtp_send_asset`, `asset_job`, `asset_to_job_trigger_sensor`, `cron_schedule`, `failure_alert_sensor` | Checkpoint gate tier, prompt 37 |
| [KPI pack that blocks until all numbers pass](dcc_kpi_pack_blocking.md) | `document_corpus`, `context_sql_tool_server`, `agentic_pipeline`, `checkpoint`, `python_asset` | Checkpoint gate tier, prompt 38 |
| [Stale context rejection](dcc_stale_context_rejection.md) | `checkpoint`, `litellm_agent` | Checkpoint gate tier, prompt 39 |
| [Custom judge verifiers with a cost off-switch](dcc_judge_verifiers_off_switch.md) | `database_query`, `context_sql_tool_server`, `agentic_pipeline`, `checkpoint`, `python_asset` | Checkpoint gate tier, prompt 40 |
| [Slack data bot that only posts verified answers](dcc_slack_verified_data_bot.md) | `slack_ingestion`, `dataframe_to_snowflake`, `cron_schedule`, `slack_agent_request_sensor`, `slack_chat_tools`, `context_sql_tool_server`, `checkpoint`, `anthropic_agent`, `slack_reply`, `failed_run_agent_sensor`, `slack_approval_gate` | Checkpoint gate tier, prompt 41 |
| [Acceptance rate as a data product](dcc_acceptance_rate_data_product.md) | `file_lister`, `dataframe_from_file_list`, `pandas_pipeline`, `snowflake_resource`, `dataframe_to_snowflake`, `metric_threshold_alert`, `cron_schedule` | Checkpoint gate tier, prompt 42 |
| [Durable agent with a parked approval and a gate](dcc_durable_agent_parked_gate.md) | `external_snowflake_table`, `durable_openai_agent`, `slack_approval_gate`, `agent_review_queue`, `checkpoint` | Checkpoint gate tier, prompt 43 |
| [Closed learning loop for a support bot](dcc_closed_learning_loop.md) | `snowflake_resource`, `context_receipt_store`, `context_engineering_pipeline`, `database_query`, `rag_pipeline`, `` | Context receipts tier, prompt 44 |
| [Quarantine bad chunks automatically](dcc_quarantine_bad_chunks.md) | `sitemap_crawler_ingestion`, `context_receipt_store`, `context_engineering_pipeline`, `filter`, `select_columns`, `slack_message_send`, `cron_schedule` | Context receipts tier, prompt 45 |
| [Slack bot that learns from reactions](dcc_slack_bot_learns_reactions.md) | `sitemap_crawler_ingestion`, `context_engineering_pipeline`, `context_receipt_store`, `knowledge_search_server`, `slack_chat_tools`, `anthropic_agent`, `slack_agent_request_sensor`, `slack_reply`, `database_query`, `html_dashboard`, `knowledge_base_eval`, `cron_schedule` | Context receipts tier, prompt 46 |
| [Learn from real customer outcomes, not just thumbs](dcc_learn_from_csat.md) | `context_receipt_store`, `receipt_outcome_ingestion`, `database_query` | Context receipts tier, prompt 47 |
| [Stale-read detection and automatic rebuild](dcc_stale_read_rebuild.md) | `snowflake_resource`, `cloud_documents`, `dataframe_to_snowflake`, `context_engineering_pipeline`, `context_receipt_store`, `inline_dataframe`, `rag_pipeline`, `python_asset` | Context receipts tier, prompt 48 |
| [Receipts in the warehouse for analytics](dcc_receipts_warehouse_analytics.md) | `context_receipt_store`, `context_receipt_sync`, `sql_url_resource`, `freshness_check`, `enriched_dbt_project`, `failure_alert_sensor` | Context receipts tier, prompt 49 |
| [A/B test two context recipes](dcc_ab_test_context_recipes.md) | `sitemap_crawler_ingestion`, `context_engineering_pipeline`, `context_receipt_store`, `knowledge_search_server`, `slack_chat_tools`, `python_asset`, `conditional_asset`, `anthropic_agent`, `slack_agent_request_sensor`, `slack_reply`, `context_receipt_sync`, `sql_transform`, `slack_approval_gate` | Context receipts tier, prompt 50 |
| [Audit what an agent knew](dcc_audit_what_agent_knew.md) | `context_receipt_store`, `sql_transform` | Context receipts tier, prompt 51 |
| [Receipts plus checkpoint: the trust layer](dcc_receipts_plus_checkpoint.md) | `snowflake_resource`, `context_receipt_store`, `context_engineering_pipeline`, `knowledge_search_server`, `checkpoint`, `agentic_pipeline`, `file_lister`, `dataframe_from_file_list`, `dataframe_to_table`, `receipt_outcome_ingestion`, `database_query`, `slack_message_send`, `cron_schedule` | Context receipts tier, prompt 52 |

## Agentic pipeline demos — same shape, two authoring paths

Three canonical patterns × two ways to author each (hand-typed YAML
vs. `PlannedCatalogAgentComponent` NL prompt). Same substrate, same
asset keys, different UX for who writes the plan.

| Pattern | Hand-authored (Claude Code writes defs.yaml) | PCA-authored (LLM planner at prepare time) |
|---|---|---|
| **5-step research chain** (baseline → critique → 2 rewrites → synthesize) | [`agentic_pipeline.md`](agentic_pipeline.md) + [`setup_agentic_pipeline_demo.sh`](setup_agentic_pipeline_demo.sh) | [`pca_research_bot.md`](pca_research_bot.md) + [`setup_pca_research_bot_demo.sh`](setup_pca_research_bot_demo.sh) |
| **3-analyst debate + arbitrator** (bull / bear / neutral, per-ticker partitions) | [`agentic_debate.md`](agentic_debate.md) + [`setup_agentic_debate_demo.sh`](setup_agentic_debate_demo.sh) | [`pca_investment_memo.md`](pca_investment_memo.md) + [`setup_pca_investment_memo_demo.sh`](setup_pca_investment_memo_demo.sh) |
| **AI maintainer investigation room** (GitHub MCP + fan-out + typed joins + human approval) | [`maintainer_investigation_room.md`](maintainer_investigation_room.md) + [`setup_maintainer_investigation_room_demo.sh`](setup_maintainer_investigation_room_demo.sh) | [`pca_maintainer.md`](pca_maintainer.md) + [`setup_pca_maintainer_demo.sh`](setup_pca_maintainer_demo.sh) |

Each row is the same asset shape, authored two ways. Pick the row that
matches your use case, then pick the authoring column that matches your
team's UX preference.

The full depth catalog by what-it-needs-to-run follows.

## Table of contents

- [Built from one prompt (DCC agent + skill)](#built-from-one-prompt-dcc-agent--skill)
- [No auth required (synthetic or public data)](#no-auth-required-synthetic-or-public-data)
  - [Core ETL patterns](#core-etl-patterns)
  - [Pushdown compute (warehouse-native + lazy engines)](#pushdown-compute-warehouse-native--lazy-engines)
  - [Database replication + migration](#database-replication--migration)
  - [Time series + forecasting](#time-series--forecasting)
  - [ML pipelines](#ml-pipelines)
  - [Customer + subscription analytics](#customer--subscription-analytics)
  - [Geospatial](#geospatial)
  - [Public APIs (no auth)](#public-apis-no-auth)
  - [OCSF / Security](#ocsf--security)
  - [Op jobs (no asset materialized)](#op-jobs-no-asset-materialized)
  - [Patterns](#patterns)
  - [Industry data standards](#industry-data-standards)
  - [Media transforms](#media-transforms)
  - [AI / NLP (no auth required)](#ai--nlp-no-auth-required)
  - [AI / NLP — via Vercel AI Gateway (one key, any provider)](#ai--nlp--via-vercel-ai-gateway-one-key-any-provider)
  - [RAG (retrieval-augmented generation)](#rag-retrieval-augmented-generation)
  - [Cloud observability + enterprise SaaS](#cloud-observability--enterprise-saas)
  - [SaaS upsert — resource + sink pattern](#saas-upsert--resource--sink-pattern)
  - [Durable workflow orchestration (Temporal)](#durable-workflow-orchestration-temporal)
- [Azure (subscription required)](#azure-subscription-required)
  - [Storage + lakehouse](#storage--lakehouse)
  - [Databases](#databases)
  - [Orchestration + workflow](#orchestration--workflow)
  - [Streaming + queues](#streaming--queues)
  - [Microsoft Fabric (next-gen Synapse)](#microsoft-fabric-next-gen-synapse)
  - [Observability](#observability)
  - [Auth: managed identity in Azure compute](#auth-managed-identity-in-azure-compute)
- [Google Cloud (GCP, subscription required)](#google-cloud-gcp-subscription-required)
  - [Workspace (Drive, Docs, Sheets, Calendar)](#workspace-drive-docs-sheets-calendar)
  - [Warehouse (BigQuery)](#warehouse-bigquery)
  - [AI / LLM](#ai--llm)
  - [Real-pipeline patterns (multi-component chains)](#real-pipeline-patterns-multi-component-chains)
  - [Auth: workload identity in GCP compute](#auth-workload-identity-in-gcp-compute)
- [Snowflake (subscription required)](#snowflake-subscription-required)
  - [Primary — Snowflake workspace (booth demo)](#primary--snowflake-workspace-booth-demo)
  - [Companion — single-entity components](#companion--single-entity-components-manual-selection)
  - [Pushdown / Snowpark](#pushdown--snowpark)
  - [Snowflake as part of a cross-vendor blueprint](#snowflake-as-part-of-a-cross-vendor-blueprint)
- [Dagster+ required](#dagster-required)
- [Catalog Lineage Sync — multi-target](#catalog-lineage-sync--multi-target-no-auth-required-for-the-file-demo)
- [Cross-vendor blueprints (not validated)](#cross-vendor-blueprints-not-validated)
- [SAP family + OData ecosystem (one component covers many vendors)](#sap-family--odata-ecosystem-one-component-covers-many-vendors)
- [Lakehouse — external Iceberg + Delta tables (cross-engine)](#lakehouse--external-iceberg--delta-tables-cross-engine)
- [How a demo is built](#how-a-demo-is-built)
- [Auth-required demos: comprehensive prereqs](#auth-required-demos-comprehensive-prereqs)

---

## No auth required (synthetic or public data)

The biggest section — these run offline against synthetic data or public APIs.
Useful for onboarding, CI smoke tests, and proving a component works.

### Core ETL patterns

| Demo | Components | Highlights |
|---|---|---|
| [Kitchen Sink](kitchen_sink.md) | `synthetic_data_generator`, `unique_dedup`, `type_coercer`, `outlier_clipper`, `data_cleansing`, `dataframe_join`, `filter`, `select_columns`, `sort`, `summarize`, `rank`, `rfm_segmentation`, `dataframe_to_csv`, `cron_schedule` | The breadth showcase — ingest × 3 → quality × 4 → join → transform × 3 → analytics × 4 → sink × 5 → schedule |
| [Pivot ↔ Unpivot](pivot_unpivot.md) | `file_ingestion`, `pivot`, `unpivot`, `dataframe_to_csv` | Long↔wide round-trip on monthly sales |
| [Router](router.md) | `file_ingestion`, `router`, `dataframe_to_csv` | Multi-output conditional split (high/medium/low value orders) |
| [Detect Changes](detect_changes.md) | `file_ingestion`, `detect_changes`, `dataframe_to_csv` | CDC: classify rows insert/update/delete/unchanged |
| [SCD Type 2](scd_type_2.md) | `file_ingestion`, `scd_type_2`, `dataframe_to_csv` | History-tracking dimension load |
| [Window Calculation](window_calculation.md) | `file_ingestion`, `window_calculation`, `dataframe_to_csv` | Every supported window function on stock prices |
| [Regional Orders Union](regional_orders.md) | `file_ingestion`, `dataframe_union`, `dataframe_to_csv` | Merge multi-region order extracts with mismatched columns |
| [Data Hygiene](data_hygiene.md) | `synthetic_data_generator`, `audit_columns`, `schema_validator`, `field_mapper`, `map_values`, `data_masking`, `hash`, `surrogate_key`, `record_id`, `count_records` | Toolbox demo: audit / validate / rename / canonicalize / mask / hash / surrogate-key / number / aggregate |
| [DataFrame Basics](dataframe_basics.md) | `filter`, `sort`, `unique_dedup`, `select_columns`, `data_cleansing`, `summarize`, `rank`, `running_total`, `transpose` | 9 fundamental shape-preserving transforms |
| [Data Combination](data_combination.md) | `dataframe_join`, `dataframe_union`, `formula`, `type_coercer`, `datetime_parser`, `array_exploder`, `ts_filler` | Joins / unions / reshape / coerce — the toolbox for stitching shapes |
| [Text Extraction](text_extraction.md) | `xml_parser`, `html_parser`, `json_flatten`, `json_path_extractor`, `nested_field_extractor`, `regex_parser` | Pull structured fields from semi-structured columns (XML, HTML, nested JSON) |
| [Transformations Mega-Demo](transformations.md) | 34 transforms — every shape-preserving + shape-changing transform in one chain | Comprehensive toolbox showcase |
| [Partitions](partitions.md) | `dataframe_to_csv`, `per_partition_backfill_job` | The four canonical partition shapes (daily/weekly/monthly + static dimensions) end-to-end |

### Pushdown compute (warehouse-native + lazy engines)

Components that push the compute to the engine instead of materializing through pandas — predicate pushdown to parquet, CTAS chains in the warehouse, lazy chains in polars / PySpark / Snowpark. Each demo exercises many components in one shot.

| Demo | Components | Highlights |
|---|---|---|
| [Warehouse-native pipeline](warehouse_native_pipeline.md) | 12 — `synthetic_data_generator`, `dataframe_to_table`, `warehouse_filter`, `warehouse_top_n_per_group`, `warehouse_dedup`, `warehouse_join`, `warehouse_union`, `warehouse_formula`, `warehouse_multi_field_formula`, `warehouse_multi_row_formula`, `warehouse_summarize`, `warehouse_pipeline` | Every `warehouse_*` CTAS-pushdown component composed end-to-end. Local DuckDB; same YAML retargets to Snowflake / BigQuery / Redshift / Databricks / Postgres / MSSQL. Formula family covers Alteryx "Formula In-DB" / "Multi-Field Formula" / "Multi-Row Formula" equivalents in pure SQL. |
| [Polars-native pushdown](polars_pushdown.md) | `synthetic_data_generator`, `dataframe_to_parquet`, `polars_scan_parquet`, `polars_pipeline` | Predicate + column pushdown to parquet, then 5-op LazyFrame chain in one asset (filter → with_columns → group_by → sort → head). Demonstrates what the per-asset `backend: polars` field architecturally can't deliver. |
| [Polars pipeline (standalone)](polars_pipeline.md) | `synthetic_data_generator`, `polars_pipeline` | Same single-asset multi-op chain pattern, taking pandas DataFrame input (no parquet step). Useful when upstream is already in-memory. |
| [PySpark pipeline](pyspark_pipeline.md) | `synthetic_data_generator`, `dataframe_to_parquet`, `pyspark_pipeline` | Multi-step Spark DataFrame chain compiled to ONE Catalyst plan. `local[*]` Spark for the demo; same YAML retargets to Standalone / YARN / Kubernetes / Databricks Connect. Requires Java 17+. |
| [Snowpark pipeline](snowpark_pipeline.md) **(needs Snowflake creds)** | `snowpark_pipeline` | Multi-step Snowpark DataFrame chain compiled to ONE Snowflake SQL statement. Whole pipeline runs server-side in the Snowflake compute warehouse — no data through Python. Code-level validated; end-to-end run needs `SNOWFLAKE_ACCOUNT` / `SNOWFLAKE_USER` / `SNOWFLAKE_PASSWORD` plus a source table in `RAW.ORDERS`. |

### Database replication + migration

End-to-end SQL → SQL data movement, plus the one-shot lift+shift workflow. Postgres → DuckDB in the demos, but the same YAML retargets to Oracle / Db2 / MSSQL sources and Snowflake / BigQuery / Redshift / Databricks targets unchanged.

| Demo | Components | Highlights |
|---|---|---|
| [Recurring SQL→SQL Replication](replication.md) | `database_replication` | The **recurring data sync** pattern. 3 instances: full refresh, incremental + upsert with watermark, column subset + WHERE filter. Wraps the official `dagster-sling` `@sling_assets` under the hood — no Sling YAML to write. |
| [Warehouse Migration](warehouse_migration.md) | `database_migration_assessment` + `database_schema_inventory` + `database_tables_migration` + `database_constraints_migration` + `database_view_migration` + `database_views_migration` + `database_replication` + `dataframe_to_csv` | The **one-time lift+shift** story. (1) Inventory every source object. (2) Pre-flight assessment dry-runs every CREATE inside a transaction that rolls back — returns per-object status (`auto_convertible` / `needs_review` / `will_fail`), complexity heuristic, and estimated manual effort. (3) DDL-first or data-first migration with all 6 constraint types preserved (PK + FK + NOT NULL + DEFAULT + CHECK + UNIQUE). (4) Bulk view recreation with table-ref + function-name substitutions. (5) Per-step status DataFrames → CSV migration completion report. AWS SCT / SSMA pattern, inside Dagster. |
| [Databricks Workspace → Dagster](databricks_workspace.md) | **official** `DatabricksWorkspaceComponent` (`dagster-databricks`) | **One-script setup** for customers with existing Databricks Jobs. Interactive prompts → enumerates every job in the workspace via the Jobs API → user picks which to bring in → asks about cross-job dependencies → generates a working Dagster project with `databricks_filter.include_jobs.job_ids` + `asset_overrides.<job>.depends_on` populated. Auto-installs `uv` + `jq` if missing. Token verified before scaffolding. |
| [**Snowflake Workspace → Dagster**](snowflake_workspace.md) **(booth demo)** | `snowflake_workspace` + 11 optional add-ons (`warehouse_pipeline`, `snowpark_pipeline`, `snowflake_cortex_asset`, `snowflake_cortex_search`, `snowflake_iceberg_table`, `snowflake_time_travel_asset`, `snowflake_snowpipe_load_sensor`, partitioned heterogeneous chain, `dagster-dbt`, 7 define-as-code DDL components, freshness checks, external table refs) | **Two-script booth demo** — empty Snowflake to fully-orchestrated Dagster project in 5 minutes. Script 1 (`setup_snowflake_environment.sh`) seeds ~30 entities. Script 2 (`setup_snowflake_workspace_demo.sh`) auto-detects what your account can do (capability probes for Iceberg / Cortex / MV / Unistore) and only scaffolds components that materialize. Works on Standard edition with graceful tier-aware degradation. PAT / SSO / keypair / password / password+MFA all supported. |
| [**Qlik Replicate → Dagster**](qlik_replicate.md) | `qlik_replicate_workspace` (StateBackedComponent) + `qlik_replicate_resource` + `qlik_replicate_task_trigger_job` + `qlik_replicate_task_status_sensor` + `qlik_replicate_task_metrics_ingestion` | Wrap Qlik Replicate with Dagster. Mock Qlik Enterprise Manager in Docker (Flask, ~130 MB, $0). Workspace enumerates every server × task and auto-emits one asset per task (Fivetran-shape `task_selector`). Materializing an asset triggers the underlying Replicate task (run/reload/stop) and polls to terminal state. Same base URL swap works against real Qlik EM in prod. |
| [**TM1 (IBM Planning Analytics) → Dagster**](tm1.md) | `tm1_workspace` (StateBackedComponent) + `tm1_resource` + `tm1_process_trigger_job` + `tm1_process_status_sensor` + `tm1_cube_data_ingestion` | Wrap TM1 planning cubes with Dagster. Mock TM1 REST server in Docker. Workspace enumerates every Cube / Process / Chore with per-kind Fivetran-shape selectors and auto-emits one asset each; Process/Chore assets execute their underlying TI when materialized; Cube assets pair with `tm1_cube_data_ingestion` for MDX-based data extraction. CAM SSO supported. |
| [**Qlik Compose → Dagster**](qlik_compose.md) | `qlik_compose_workspace` (StateBackedComponent) + `qlik_compose_resource` + `qlik_compose_workflow_trigger_job` + `qlik_compose_workflow_status_sensor` + `qlik_compose_workflow_metrics_ingestion` | Wrap Qlik Compose (DW automation) with Dagster. Mock Compose REST in Docker. Workspace enumerates every Project × Workflow × Data Mart with per-kind Fivetran-shape selectors. Common pairing: Replicate lands source CDC → Compose runs DW workflows on top → both wrapped as one Dagster asset graph. |
| [**JDE Orchestrator → Dagster**](jde.md) | `jde_orchestrator_workspace` (StateBackedComponent) + `jde_orchestrator_resource` + `jde_orchestration_trigger_job` + `jde_orchestration_status_sensor` + `jde_orchestration_output_ingestion` | Wrap JDE Orchestrator (Oracle's low-code automation for JD Edwards EnterpriseOne) with Dagster. Mock AIS REST in Docker. Supports sync + async orchestration invocation with jobId polling. Workspace auto-emits assets per orchestration. Data Services orchestrations can be materialized as DataFrames for warehouse pipelines. |
| [**IBM Cognos Analytics → Dagster**](cognos.md) | `cognos_workspace` (StateBackedComponent) + `cognos_resource` + `cognos_report_run_job` + `cognos_report_status_sensor` + `cognos_report_data_ingestion` | Wrap Cognos Analytics (BI reports) with Dagster. Mock Cognos REST in Docker. Session-based auth with security namespace (LDAP / CognosEx). Six output formats (PDF/HTML/CSV/XLSX/XML/JSON); CSV+JSON parse into DataFrames for warehouse pipelines. Workspace enumerates reports in Cognos folders with Fivetran-shape selector. |
| [**Fortune 500 Data Platform POC**](f500_poc.md) | `DatabaseQueryComponent`, `DataVaultHubLinkSatelliteComponent`, `TrinoQueryComponent`, `MinIOIOManagerComponent`, `DuckDBTableWriterComponent`, `FreshnessPolicyComponent`, `ShellCommandAssetComponent`, `K8sJobAssetComponent`, `OtlpComputeLogManager` | **Big one** — 6 containers (Postgres + MinIO + Trino + Elasticsearch + Kibana + OpenTelemetry Collector), 3 real Dagster code-locations (`sales/` / `marketing/` / `finance/`) under one `dg.toml` workspace with cross-code-location asset deps. Data Vault 2.0 hub/link/sat in sales, cross-loc dep from marketing/campaign_attribution → sales/dv2/customer_hub, Trino federated read joining postgres.finance + postgres.sales in finance, `FreshnessPolicyComponent` YAML for cross-domain quality gate (100% components — no custom Python), `OtlpComputeLogManager` ships every op's stdout/stderr through OTel Collector into an Elasticsearch data stream browsable in Kibana. Doc includes a "Swapping to GCP" component-substitution guide. |
| [**Retail Data Orchestration (3-scenario)**](retail_data_orchestration.md) — companion docs: [REAL POC from-scratch](retail_data_orchestration_real_from_scratch.md) · [local from-scratch](retail_data_orchestration_from_scratch.md) · [real-mode swap guide](retail_data_orchestration_real_mode.md) | `ShellCommandAssetComponent`, `FilesystemMonitorSensorComponent`, `FreshnessCheckComponent`, `EventAutomationComponent` + `dagster-powerbi` (official) + real-mode swaps to `SnowflakeSnowpipeLoadSensorComponent` / `DbtRunJobComponent` / `DbtCloudJobSensorComponent` / `HvrHubWorkspaceComponent` / `DbtStateReusePatchComponent` | Enterprise orchestrator POC shape — three canonical scenarios in one project: (1) Python extract → object-store landing → load-completion-sensor trigger → dbt build (trigger on load-completion EVIDENCE, not a timer); (2) external replication-API refresh → dbt build; (3) state-awareness skip pattern (defer-to-dbt-state AND orchestrator-native FreshnessPolicy). Includes a companion [real-mode swap guide](retail_data_orchestration_real_mode.md) (single-line YAML replacements from local stand-ins → real Snowflake / dbt Cloud / HVR / Power BI). Bundled criteria mapping table maps every OBS-XX / TRG-XX / REC-XX / INT-XX / ERR-XX / ALT-XX / DEV-XX / OPS-XX evaluation row to the specific component that satisfies it. Components install as **files inside the project** (`dagster-component add`), not as a library import — customers can `cat` every component's source. |

The component family — `database_schema_inventory`, `database_migration_assessment`, `database_tables_migration`, `database_constraints_migration`, `database_view_migration`, `database_views_migration`, `database_replication`, plus the power-user `sling_replication_asset` — all share a consistent design: per-component status DataFrame, `dry_run: true` flag for transaction+rollback validation before commit, `include_patterns` / `exclude_patterns` for fnmatch-style filtering, `*_ddl_overrides` escape hatches for the dialect-quirky 20%, and pre-flight warnings when the target accepts but doesn't enforce constraints (Snowflake / Redshift) or rejects them entirely (BigQuery CHECK).

### Time series + forecasting

| Demo | Components | Highlights |
|---|---|---|
| [Airline Passengers Forecast](passengers_forecast.md) | `file_ingestion`, `datetime_parser`, `ets_forecast`, `dataframe_to_csv` | ETS / Holt-Winters time-series forecasting |
| [Forecast Comparison](forecast_comparison.md) | `time_series_generator`, `ts_filler`, `arima_forecast`, `ets_forecast`, `ts_compare`, `dataframe_to_csv`, `cron_schedule` | Head-to-head ARIMA vs ETS on the same series |
| [Stocks — Anomaly Detection](stocks_anomaly.md) | `file_ingestion`, `anomaly_detection`, `dataframe_to_csv` | Per-ticker z-score outlier flagging |
| [Sensor Gap-Fill](sensor_gapfill.md) | `synthetic_data_generator`, `ts_filler`, `running_total`, `dataframe_to_csv` | Fill missing hourly readings + cumulative metrics |
| [Synthetic Metrics + Anomalies](synthetic_metrics.md) | `time_series_generator`, `anomaly_detection`, `dataframe_to_csv` | No-upstream synthetic generator |
| [Forecasting (ARIMA + ETS)](forecasting.md) | `arima_forecast`, `ets_forecast`, `create_samples` | Side-by-side ARIMA + ETS with train/val/test splitting |
| [Time-Series Advanced](time_series_advanced.md) | `ts_forecast`, `ts_compare`, `ts_covariate_forecast`, `ts_model_factory` | Comparison + covariates + per-group factory |

### ML pipelines

| Demo | Components | Highlights |
|---|---|---|
| [Palmer Penguins](penguins.md) | `file_ingestion`, `imputation`, `one_hot_encoding`, `feature_scaler`, `dataframe_to_parquet` | Canonical ML preprocessing |
| [Iris Unsupervised](iris_unsupervised.md) | `file_ingestion`, `feature_scaler`, `pca`, `k_means_clustering`, `dataframe_to_csv` | PCA + K-Means on the classic dataset |
| [Wine ML Pipeline](wine_ml_pipeline.md) | `file_ingestion`, `feature_scaler`, `create_samples`, `decision_tree_model`, `cross_validation`, `dataframe_to_csv`, `cron_schedule` | Feature scaling → train/test split → decision tree + cross-validation |
| [Titanic Complete](titanic_complete.md) | `file_ingestion`, `unique_dedup`, `data_cleansing`, `outlier_clipper`, `imputation`, `type_coercer`, `tile_binning`, `one_hot_encoding`, `logistic_regression_model`, `summarize`, `filter`, `dataframe_to_csv`, `cron_schedule` | Full DS workflow: ingest → quality → ETL → model → 3 outputs |
| [Churn Prediction](churn.md) | `synthetic_data_generator`, `churn_prediction`, `dataframe_to_csv` | Rule-based scoring with interpretable risk factors |
| [Market Basket](market_basket.md) | `file_ingestion`, `market_basket_rules`, `filter`, `summarize`, `dataframe_to_csv`, `cron_schedule` | Apriori association rules with lift filter |
| [ML Feature Engineering](ml_features.md) | `imputation`, `outlier_clipper`, `label_encoder`, `one_hot_encoding`, `feature_scaler`, `tile_binning` | 6 pre-modeling transforms (drop-in for sklearn pipelines) |
| [MLOps Model-Drift Guardrail](mlops_drift_guardrail.md) | `synthetic_data_generator`, `mlflow_model_inference`, `mlflow_model_version_check`, `anomaly_detection` | Model scoring + registry-state gating + output-drift detection in one graph, against a real local MLflow registry (sqlite). Found a real `dg` bug: a numeric-looking string field value gets silently re-typed by the YAML loader regardless of quoting (worked around via `model_stage: Production`). $0, no cloud account. Live-validated. |

### Customer + subscription analytics

| Demo | Components | Highlights |
|---|---|---|
| [CRM Reconciliation (HubSpot + Salesforce)](crm_reconciliation.md) | `hubspot_ingestion`, `salesforce_ingestion`, `dataframe_join`, `synthetic_data_generator` | The "we have both CRMs" problem — outer-join on email → HubSpot-only + Salesforce-only + both. Synth data locally, swap ingestion type for production. Live-validated. |
| [SaaS Metrics (synthetic Stripe)](saas_metrics.md) | `synthetic_data_generator`, `subscription_metrics`, `dataframe_to_csv` | MRR / ARR / churn / LTV / ARPU |
| [Revenue Attribution](revenue_attribution.md) | `file_ingestion`, `synthetic_data_generator`, `revenue_attribution`, `dataframe_to_csv` | Linear attribution across marketing channels |
| [Retail LTV (CDP)](retail_ltv.md) | `file_ingestion`, `data_cleansing`, `formula`, `ltv_prediction`, `dataframe_to_csv` | LTV on 542k real transactions |
| [Subscription Survival](subscription_survival.md) | `synthetic_data_generator`, `survival_analysis`, `dataframe_to_csv`, `cron_schedule` | Kaplan-Meier survival on SaaS subscriptions |
| [Retail Analytics](retail_analytics.md) | `synthetic_data_generator`, `datetime_parser`, `rfm_segmentation`, `cohort_analysis`, `running_total`, `dataframe_to_csv`, `cron_schedule` | RFM segmentation + cohort analysis + running spend |
| [A/B Full Pipeline](ab_full_pipeline.md) | `synthetic_data_generator`, `ab_treatments`, `ab_test_analysis`, `ab_trend`, `ab_controls`, `dataframe_to_csv`, `cron_schedule` | Assignment + analysis + trend + sample-size |
| [Customer Analytics](customer_analytics.md) | `customer_journey_mapping`, `customer_segmentation`, `multi_touch_attribution`, `random_forest_model`, `text_preprocessing`, `topic_modeling` | Journey / segmentation / attribution / ML / NLP all in one chain |
| [Analytics Mega-Demo](analytics.md) | 40 analytics components | Comprehensive showcase |

### Geospatial

| Demo | Components | Highlights |
|---|---|---|
| [Airports Cluster](airports_cluster.md) | `file_ingestion`, `spatial_cluster`, `dataframe_to_csv` | DBSCAN on lat/lng (haversine, real km) |
| [US Cities Pairwise Distances](cities_distance.md) | `file_ingestion`, `dataframe_join`, `distance_calculator`, `filter`, `sort`, `dataframe_to_csv` | Haversine distance matrix |
| [Cities Nearest Neighbors](cities_nn.md) | `file_ingestion`, `nearest_neighbors`, `dataframe_to_csv` | Top-3 closest cities (sklearn KD-tree) |
| [West Coast Cities Filter](west_coast_cities.md) | `file_ingestion`, `bounding_box_filter`, `dataframe_to_csv` | Geographic bounding-box filter |
| [Store Coverage](store_coverage.md) | `file_ingestion`, `create_points`, `buffer`, `smooth`, `make_grid`, `spatial_join`, `summarize`, `dataframe_to_csv`, `cron_schedule` | Buffer + spatial_join + summarize coverage |

### Public APIs (no auth)

| Demo | Components | Highlights |
|---|---|---|
| [USGS Earthquakes](earthquakes.md) | `rest_api_ingestion`, `json_flatten`, `select_columns`, `sort`, `dataframe_to_json` | REST + nested JSON |
| [Earthquakes Partitioned](partitioned_earthquakes.md) | `rest_api_ingestion`, `json_flatten`, `select_columns`, `sort`, `dataframe_to_json` | Backfillable date range |
| [SpaceX Launches](spacex.md) | `rest_api_ingestion`, `select_columns`, `datetime_parser`, `rank`, `dataframe_to_excel` | Datetime parsing + ranking |
| [SpaceX Multi-Source Join](spacex_join.md) | `rest_api_ingestion`, `dataframe_join`, `select_columns`, `dataframe_to_csv` | Fan-in two REST sources |
| [REST Countries](countries.md) | `rest_api_ingestion`, `formula`, `summarize`, `dataframe_to_json` | Computed columns + rollup |
| [NYC Weather](weather.md) | `rest_api_ingestion`, `datetime_parser`, `running_total`, `transpose`, `dataframe_to_csv` | Cumulative + pivot |
| [Dagster GitHub Releases](releases.md) | `rest_api_ingestion`, `select_columns`, `datetime_parser`, `filter`, `sort`, `dataframe_to_parquet` | Filter + sort + parquet |
| [GitHub Search JSONPath](github_jsonpath.md) | `rest_api_ingestion`, `nested_field_extractor`, `json_path_extractor`, `dataframe_to_csv` | Two ways to flatten nested JSON |
| [HN RSS](hn_rss.md) | `rest_api_ingestion`, `regex_parser`, `filter`, `dataframe_to_csv` | XML feed → structured rows |
| [HN XML Parser](hn_xml.md) | `rest_api_ingestion`, `xml_parser`, `array_exploder`, `dataframe_to_csv` | xpath all the way down |
| [Wikipedia Multi-page Scraper](wiki_scraper.md) | `rest_api_ingestion`, `html_parser`, `array_exploder`, `dataframe_to_json` | Scrape multiple wiki pages |
| [Books Scraper (partitioned)](books_scraper.md) | `rest_api_ingestion`, `html_parser`, `dataframe_to_json` | Multi-page HTML scrape, one partition per page |
| [arXiv PDF Extraction](arxiv_pdf.md) | `file_ingestion`, `pdf_text_extractor`, `formula`, `dataframe_to_csv` | Document → text → word counts |
| [Cars → SQL](cars_sql.md) | `rest_api_ingestion`, `datetime_parser`, `formula`, `dataframe_to_table` | Land DataFrame in SQLite |
| [Movies → SQL](movies_sql.md) | `file_ingestion`, `type_coercer`, `formula`, `dataframe_to_table` | Real MovieLens Top 250 → SQLite |
| [NBA Scoreboard](nba_scoreboard.md) | `rest_api_ingestion`, `json_path_extractor`, `dataframe_to_csv`, `http_poll_sensor` | `http_poll_sensor` with targeted hashing |
| [RSS Sensor](rss_sensor.md) | `rest_api_ingestion`, `xml_parser`, `dataframe_to_csv`, `rss_feed_sensor` | Sensor-driven HN frontpage ingestion |
| [SQL Observation Sensor (DuckDB)](sql_observation_sensor.md) | `external_sql_asset`, `sql_observation_sensor` | Hermetic end-to-end: SQLAlchemy `SELECT COUNT(*)` + `MAX(watermark)` against a seeded DuckDB file, emits AssetMaterialization with a data_version tag. Retargets at Postgres / MySQL / Snowflake / BigQuery / Redshift / any SQLAlchemy dialect by swapping `DUCKDB_URL`. |
| [SQL Monitor (DuckDB)](sql_monitor.md) | `sql_monitor`, `python_callable_job` | Sibling of sql_observation_sensor — sensor emits **one RunRequest per new row past a watermark column** (each row's payload threaded into op config), triggers a target job. First tick initializes the cursor (no double-firing historical rows); second tick after INSERT emits exactly 1 RunRequest with the new row. |
| [SQL → DB (DuckDB → DuckDB)](sql_to_database_asset.md) | `sql_to_database_asset` | Full row-copy from a SQLAlchemy source to a SQLAlchemy destination via pandas.read_sql / to_sql. Both sides are local DuckDB files in the demo; swap either `*_DB_URL` for any dialect (Postgres, MySQL, Snowflake, BigQuery, MSSQL) with no YAML change. Supports incremental mode via `watermark_column` + `watermark_env_var`. |
| [Elasticsearch Asset (Docker ES)](elasticsearch_asset.md) | `synthetic_data_generator`, `elasticsearch_asset` | `mode: index` — upstream DataFrame → bulk-index into a Docker ES single-node. 100 fake products indexed with `product_id` as `_id`. Sibling of the existing `elasticsearch.md` demo (which uses `elasticsearch_reader` for the ES → DataFrame direction). |
| [pgvector Reader (Docker Postgres+pgvector)](pgvector_reader.md) | `pgvector_reader` | Hermetic — no external API keys required. Uses the `query_embedding` literal path (bypasses the OpenAI `query_text` path). Docker `pgvector/pgvector:pg16`, 8 hand-tuned 4-dim vectors + IVFFLAT cosine index, deterministic top-5 ranking (`ml basics` closest, `databases 101` farthest). Retargets at any Postgres+pgvector instance (RDS / Cloud SQL / Neon / Supabase / self-hosted). |
| [pgvector Asset (Ollama + Docker Postgres, both paths)](pgvector_asset.md) | `synthetic_data_generator`, `pgvector_asset` (×2), `litellm_embedding_batch` | Hermetic — Ollama runs the embedder LOCALLY (`ollama/nomic-embed-text`). Exercises both embedding paths of the refactored pgvector_asset (v1.2.0): **inline** (embeds via LiteLLM+Ollama in one step) and **precomputed** (composes `litellm_embedding_batch` upstream, pgvector_asset skips the embedder). Verifies both target tables land 100/100 byte-for-byte identical vectors. Swap `embedding_model` to any LiteLLM-supported provider (OpenAI, Voyage, Cohere, HF TEI, Azure) with no other config change. |

### OCSF / Security

| Demo | Components | Highlights |
|---|---|---|
| [OCSF + Security Lake](ocsf_security_lake.md) | `file_ingestion`, `ocsf_normalizer`, `ocsf_validator`, `dataframe_to_parquet` | Synthetic Dagster+ events through full OCSF pipeline (no AWS required) |

### Op jobs (no asset materialized)

| Demo | Components | Highlights |
|---|---|---|
| [Shell Command Job](shell_command_job.md) | `shell_command_job` | Scheduled shell command, no asset |
| [Dynamic Fanout Job](dynamic_fanout_job.md) | `dynamic_fanout_job` | DynamicOut: discover N items, parallel process, optional collect |
| [Per-File Processor](per_file_processor.md) | `per_file_processor_job` | Inbox-style fan-out: list local CSVs, parse each, archive on success |
| [Composition Primitives](composition_primitives.md) | `python_callable_job`, `http_webhook_job`, `observability_heartbeat_job`, `warehouse_maintenance_job`, `sql_command_job` | 5 small op-job wrappers in one project — SQLite + httpbin.org, no auth |

### Patterns

| Demo | Components | Highlights |
|---|---|---|
| [DuckDB Warehouse](duckdb_warehouse.md) | `file_ingestion`, `duckdb_io_manager`, `cron_schedule` | IO manager round-trip + downstream asset + daily schedule |
| [External Scheduler](external_scheduler.md) | `file_ingestion`, `summarize`, `dataframe_to_csv`, `asset_job` | Pattern for keeping Control-M / Autosys / cron as master with Dagster as executor (GraphQL launchRun) |
| [Control-M Integration](controlm_integration.md) | `controlm_integration` | Wraps each Control-M job as a daily-partitioned Dagster asset (Automation API v2). Ships 5 op-backed jobs (restart / hold / free / kill / reconcile) + 2 sensors (external-execution monitor + inbound trigger) + hourly reconciliation schedule. `demo_mode: true` simulates the full API lifecycle on stdout — zero external deps. Flip to `false` + set `CONTROLM_USER`/`CONTROLM_PASSWORD` for real Control-M. Hybrid-deployment shape (not a Control-M killer — pairs with it). |
| [RunMyJobs Integration](runmyjobs_integration.md) | `runmyjobs_integration` | Wraps each Redwood RunMyJobs (SAP Redwood Scheduler) JobDefinition as a daily-partitioned Dagster asset (REST API, HTTP Basic). Same asset/op/sensor/schedule surface as `controlm_integration` — shops running both can present one Dagster pane of glass. `demo_mode: true` simulates the full REST lifecycle on stdout — zero external deps. Flip to `false` + set `RUNMYJOBS_USER`/`RUNMYJOBS_PASSWORD` for real RMJ. |
| [Jenkins Integration](jenkins_integration.md) | `jenkins_integration` | Wraps each Jenkins job as a daily-partitioned Dagster asset (REST + CSRF crumb + API token). 5 op-backed jobs (rebuild / disable / enable / stop / reconcile), external-execution monitor + inbound-trigger sensors, hourly reconciliation. `demo_mode: true` simulates end-to-end on stdout; flip false + set `JENKINS_USER`/`JENKINS_API_TOKEN` for a real controller. `jenkins/jenkins:lts` public Docker image works out of the box for real-mode testing. Framed as the transition-phase shape — Dagster owns new pipelines, Jenkins keeps what it already runs. |
| [Rundeck Integration](rundeck_integration.md) | `rundeck_integration` | Wraps each Rundeck job as a daily-partitioned Dagster asset (REST + `X-Rundeck-Auth-Token`). 5 op-backed jobs (restart / disable / enable / abort / reconcile), 2 sensors, hourly reconciliation. `demo_mode: true` simulates end-to-end on stdout; flip false + set `RUNDECK_API_TOKEN` for a real Rundeck instance. `rundeck/rundeck` open-source Docker image works out of the box for real-mode testing. |
| [Stonebranch UAC Integration](stonebranch_uac_integration.md) | `stonebranch_uac_integration` | Wraps each Stonebranch Universal Automation Center (UAC) task as a daily-partitioned Dagster asset (REST + HTTP Basic). 5 op-backed jobs (rerun / hold / release / cancel / reconcile), 2 sensors, hourly reconciliation. `demo_mode: true` simulates end-to-end on stdout; flip false + set `STONEBRANCH_USER`/`STONEBRANCH_PASSWORD` for a real UAC server. `stonebranch/uac-demo` Docker image available (trial account required). |
| [IBM Workload Scheduler Integration](iws_integration.md) | `iws_integration` | Wraps each IBM Workload Scheduler (IWS/TWS, formerly Tivoli Workload Scheduler) job as a daily-partitioned Dagster asset (REST + HTTP Basic). 5 op-backed jobs (rerun / hold / release / kill / reconcile), 2 sensors, hourly reconciliation. Distributed engine uses `/twsd/v1`; z/OS uses `/twsz/v1`. `demo_mode: true` simulates end-to-end on stdout; flip false + set `IWS_USER`/`IWS_PASSWORD` for a real IWS controller. IBM `icr.io/wa-container/*` images available (BYOL license-gated). |
| [ActiveBatch Integration](activebatch_integration.md) | `activebatch_integration` | Wraps each ActiveBatch (by Redwood) job as a daily-partitioned Dagster asset (REST + HTTP Basic). 5 op-backed jobs (restart / hold / release / abort / reconcile), 2 sensors, hourly reconciliation. Windows-native; no public Docker image — `demo_mode: true` simulates end-to-end on stdout; flip false + set `ACTIVEBATCH_USER`/`ACTIVEBATCH_PASSWORD` for a real ActiveBatch controller. Sibling to `runmyjobs_integration` (both Redwood). |
| [JAMS Scheduler Integration](jams_integration.md) | `jams_integration` | Wraps each JAMS Scheduler (Fortra/HelpSystems) job as a daily-partitioned Dagster asset (REST + HTTP Basic). 5 op-backed jobs (restart / hold / release / cancel / reconcile), 2 sensors, hourly reconciliation. Windows-native; no public Docker image — `demo_mode: true` simulates end-to-end on stdout; flip false + set `JAMS_USER`/`JAMS_PASSWORD` for a real JAMS server. |
| [GoAnywhere Integration](goanywhere_integration.md) | `goanywhere_integration` | Wraps each Fortra GoAnywhere MFT Project as a daily-partitioned Dagster asset (GACMD REST + HTTP Basic). 3 op-backed jobs (rerun / dashboard summary / reconcile), 2 sensors, hourly reconciliation. `demo_mode: true` simulates the full GACMD lifecycle on stdout; flip false + set `GOANYWHERE_USER`/`GOANYWHERE_PASSWORD` for a real server. Real Docker images exist (`fortrallc/goanywhere-mft`) but need a trial/paid license key to do anything — no license-free mode. |
| [OpCon Integration](opcon_integration.md) | `opcon_integration` | Wraps each SMA Technologies / Continuous OpCon Daily Job as a daily-partitioned Dagster asset (REST + token auth via `/tokens`). 5 op-backed jobs (force-restart / hold / release / cancel / reconcile), 2 sensors, hourly reconciliation. `demo_mode: true` simulates the full lifecycle (token exchange + scheduleactions + dailyjobs polling) on stdout; flip false + set `OPCON_USER`/`OPCON_PASSWORD` for a real server. Richest publicly-documented API in this family — full hosted OpenAPI/Swagger reference + official Java client. On-prem software; no public Docker image. |
| [UiPath Orchestrator Integration](uipath_orchestrator_integration.md) | `uipath_orchestrator_integration` | Wraps each UiPath process (release) as a daily-partitioned Dagster asset (REST + OAuth2 client credentials). 5 op-backed jobs (restart / soft-stop / kill / disable-schedule / reconcile), 2 sensors, hourly reconciliation. `demo_mode: true` simulates end-to-end on stdout; flip false + set `UIPATH_CLIENT_ID`/`UIPATH_CLIENT_SECRET` for a real Orchestrator. UiPath Cloud Community tier is free at cloud.uipath.com/signup for real-mode testing. |
| [Automation Anywhere Integration](automation_anywhere_integration.md) | `automation_anywhere_integration` | Wraps each A360 bot deployment as a daily-partitioned Dagster asset (REST + JWT). 5 op-backed jobs (redeploy / pause / resume / stop / reconcile), 2 sensors, hourly reconciliation. `demo_mode: true` simulates end-to-end on stdout; flip false + set `AUTOMATION_ANYWHERE_USER`/`AUTOMATION_ANYWHERE_PASSWORD` for a real Control Room. AAI Cloud tier available with a business trial account. |
| [Blue Prism Integration](blue_prism_integration.md) | `blue_prism_integration` | Wraps each Blue Prism process session as a daily-partitioned Dagster asset (REST + Basic against Blue Prism 7+ Web API). 5 op-backed jobs (restart / stop / terminate / hold / reconcile), 2 sensors, hourly reconciliation. `demo_mode: true` simulates end-to-end on stdout; flip false + set `BLUE_PRISM_USER`/`BLUE_PRISM_PASSWORD` for a real controller. Windows-native; no public Docker. |
| [Microsoft Power Automate Integration](power_automate_integration.md) | `power_automate_integration` | Wraps each Power Automate cloud flow as a daily-partitioned Dagster asset (REST + OAuth2 via Azure AD/Entra). 5 op-backed jobs (retrigger / cancel / turn-off / turn-on / reconcile), 2 sensors, hourly reconciliation. `demo_mode: true` simulates end-to-end on stdout; flip false + set `POWER_AUTOMATE_TENANT_ID`/`POWER_AUTOMATE_CLIENT_ID`/`POWER_AUTOMATE_CLIENT_SECRET` for a real environment. Cloud-only Microsoft SaaS — no Docker. |
| [Event Automation (Prefect Automations shape)](event_automation.md) | `event_automation` | Prefect Automations UX as one YAML component — 35 triggers → 17 actions in a single declarative block. Full noise-reduction suite (11 knobs): rate limits, business-hours gating, maintenance windows, root-cause correlation suppression, escalation ladders, auto-resolve, LLM-decides-whether-to-page, retry-aware step failures. Asset-selection strings on `asset_keys` (`group:X`, `tag:foo=bar`, `kind:Y`, `marts/*`). Run-filter mixin (`job_name_pattern`, `run_tags`). Cross-code-location targeting via `monitored_locations` — deploy one dedicated alerts location that watches every prod location. Multi-dim partition support (`partition_key: {date: '{partition_date}', region: '{partition_region}'}`). |
| [Data Quality](data_quality.md) | `pandas_dataframe_check`, `pandera_asset_check`, `enhanced_data_quality_checks`, `freshness_check`, `great_expectations_check` | 4 asset_check components on a synthetic orders asset |
| [Data Quality Checks](data_quality_checks.md) | `synthetic_data_generator`, `dataframe_to_csv`, `enhanced_data_quality_checks`, `pandas_dataframe_check`, `pandera_asset_check`, `freshness_check` | End-to-end DQ pipeline |
| [Email Round-Trip (SMTP + IMAP)](email_roundtrip.md) | `synthetic_data_generator`, `smtp_send_asset`, `imap_inbox_source` | Fan out via SMTP, pull replies via IMAP. Local aiosmtpd + pure-Python IMAP stub for offline testing |
| [External Assets](external_assets.md) | 23 external-system integrations as declared assets | Declare external systems without owning their execution (Snowflake / BigQuery / Iceberg / Delta / Kafka / SharePoint / etc.) |
| [Lakehouse Local Roundtrip](lakehouse_local.md) | `synthetic_data_generator`, `iceberg_catalog_resource`, `iceberg_ingestion`, `dataframe_to_iceberg_table`, `delta_ingestion`, `dataframe_to_delta_table`, `external_iceberg_table`, `external_delta_table` | Full Iceberg + Delta read/write cycle on the local filesystem — no cloud, no JVM, SQLite-backed Iceberg catalog |
| [Local Transforms + Sinks](local_transforms.md) | `synthetic_data_generator`, `local_parquet_io_manager`, `filter`, `summarize`, `dataframe_to_avro` | Parquet IO manager + filter → summarize → Avro sink, all on /tmp |
| [Papermill Notebooks](notebooks.md) | `synthetic_data_generator`, `jupyter_notebook_asset` | Execute a `.ipynb` as a Dagster asset via papermill, with injected parameters + executed-notebook artifact |
| [HTTP External Asset](http_external_asset.md) | `http_external_asset` | Wraps any HTTP-driven external job runner as a Dagster asset |
| [Local IO Managers](local_io.md) | 9 IO managers + 3 source/sink components — duckdb / sqlite / lance / polars / parquet / csv / json | Round-trip a DataFrame through every local format |
| [Local Sinks](local_sinks.md) | `dataframe_to_csv`, `dataframe_to_parquet`, `dataframe_to_json`, `dataframe_to_excel`, `dataframe_to_table` | 5 file/table format sinks side by side |
| [Document Extractors](document_extractors.md) | 13 document-source components — PDF / Word / HTML / RST / Markdown / etc. | Mega-demo: every shipped document-extraction component |
| [S3 Dynamic-Partition Pipeline](s3_pipeline.md) | `s3_monitor` (dynamic_partition mode), `file_ingestion` (partitioned), `summarize`, `dataframe_to_parquet` | Sensor-driven round-trip on **local Minio S3** (Docker). Each detected file becomes a tracked dynamic partition → processed → parquet back to S3. Real S3 / GCS / ADLS by swapping the URI scheme. |
| [Kafka End-to-End](kafka.md) | `external_kafka_asset`, `kafka_resource`, `kafka_to_database_asset`, `kafka_monitor`, `kafka_observation_sensor` | Full Kafka family against a **local KRaft broker** (Docker, no Zookeeper). Topic → SQLite via SQLAlchemy + sensor + observation. Retargets at MSK / Confluent Cloud / self-hosted by swapping `bootstrap_servers`. |
| [Apache Pulsar End-to-End](pulsar.md) | `pulsar_to_database_asset`, `pulsar_monitor`, `pulsar_observation_sensor`, `python_callable_job` | Full Pulsar family against a **local `apachepulsar/pulsar:latest` standalone** container. Topic → SQLite + monitor sensor + observation. Retargets at StreamNative Cloud unchanged. |
| [Docker Container Asset](docker_container.md) | `docker_container_asset` | Run any container image as a Dagster asset via `dagster-docker`. Image / command / env / network all declarative; logs stream into the Dagster run log. Demo runs `alpine` + `python:3.11-slim` end-to-end. |
| [MongoDB End-to-End](mongodb.md) | `mongodb_resource`, `mongodb_reader`, `mongodb_writer`, `synthetic_data_generator` | Read / write MongoDB against a **local mongo:7 container**. Query + projection + sort on the reader, append/replace/upsert on the writer. Retargets at Atlas / self-hosted replica set by swapping `connection_string_env_var`. |
| [Redis End-to-End](redis.md) | `redis_resource`, `redis_streams_monitor`, `redis_stream_observation_sensor`, `cache_invalidation_job`, `python_callable_job` | Streams + cache invalidation against a **local redis:7-alpine container**. Cache flush by glob pattern (`session:*`), stream-sensor target job, observation sensor for freshness. Retargets at ElastiCache / Redis Cloud unchanged. |
| [RabbitMQ End-to-End](rabbitmq.md) | `rabbitmq_to_database_asset`, `rabbitmq_monitor`, `rabbitmq_observation_sensor`, `python_callable_job` | AMQP queue → SQLite via SQLAlchemy + sensors against a **local rabbitmq:4-management container**. Uses v4 `rabbitmqadmin` (different CLI from v3). Retargets at Amazon MQ / CloudAMQP unchanged. |
| [NATS End-to-End](nats.md) | `nats_to_database_asset`, `nats_monitor`, `nats_observation_sensor`, `python_callable_job` | JetStream pull-consumer → SQLite against **local nats:latest + natsio/nats-box sidecar** for CLI ops. Pre-creates durable consumer with `--deliver=all` so backfill works. Retargets at Synadia Cloud unchanged. |
| [MQTT End-to-End](mqtt.md) | `mqtt_to_database_asset`, `mqtt_monitor`, `mqtt_observation_sensor`, `python_callable_job` | Topic subscribe → SQLite against a **local eclipse-mosquitto:2 container**. Fire-and-forget broker — demo runs a concurrent publisher during the asset's collect window. Retargets at AWS IoT Core / HiveMQ Cloud unchanged. |
| [Neo4j End-to-End](neo4j.md) | `neo4j_resource`, `neo4j_reader`, `neo4j_writer`, `synthetic_data_generator` | Cypher read + DataFrame → labeled nodes (MERGE upsert) against a **local neo4j:5-community container**. Retargets at AuraDB unchanged. |
| [Elasticsearch End-to-End](elasticsearch.md) | `elasticsearch_resource`, `elasticsearch_reader` | Index search → DataFrame against a **local elasticsearch:8.15 container** (security disabled). Retargets at Elastic Cloud unchanged. |
| [Cassandra End-to-End](cassandra.md) | `cassandra_resource`, `cassandra_reader`, `cassandra_writer` | CQL read + DataFrame → table write against a **local cassandra:5 container**. Seeds 10 events, reader returns all 10, writer copies to a sibling table. |
| [CouchDB End-to-End](couchdb.md) | `couchdb_resource`, `couchdb_reader`, `couchdb_writer` | Mango-selector read + upsert against a **local couchdb:3 container**. Seeds 5 docs (4 active + 1 cancelled), reader filters via `{status: active}`, transform bumps totals +10%, writer upserts back into a target database. |
| [DynamoDB Local End-to-End](dynamodb_local.md) | `dynamodb_resource`, `dynamodb_reader`, `dynamodb_writer` | Scan + BatchWriteItem against the official **amazon/dynamodb-local container**. Uses boto3's `AWS_ENDPOINT_URL_DYNAMODB` env var trick to retarget every reader/writer at the emulator with no component change. Round-trip: 5 seeded items → filter → transform → write back to a sibling table. |
| [ClickHouse advanced (IO manager + sensor)](clickhouse_advanced.md) | `clickhouse_io_manager`, `clickhouse_table_observation_sensor`, `external_clickhouse_table`, `clickhouse_resource` | Companion to `clickhouse.md` — validates the **code-level** ClickHouse components against the same Docker image. Project-wide `ClickhousePandasIOManager` auto-persists DataFrames as tables; observation sensor emits row_count / size_bytes / active_parts every 60s. Fixes upstream `username`/`user` mismatch bug in both IO managers. |
| [Dagster+ MCP (materialize Dagster+ ops as assets)](mcp_dagster_plus.md) | `MCPToolCallComponent` | Wire Dagster+ MCP (`https://mcp.agent.dagster.cloud/mcp/`) via HTTP transport + two headers (`Authorization: Bearer <token>` + `Dagster-Cloud-Organization`). Every tool your org's MCP exposes — recent runs, asset lineage, deployment health — becomes a first-class Dagster asset with materialization history + freshness. Includes a `tools/list` discovery snippet. |
| [Stripe MCP (materialize Stripe ops as assets)](mcp_stripe.md) | `MCPToolCallComponent` | Wire Stripe's official MCP server (`https://mcp.stripe.com/`) via HTTP transport + one header (`Authorization: Bearer <restricted-key>`). Every Stripe MCP tool — customers, charges, balances, payment links — becomes a first-class Dagster asset. Complements the dedicated `StripeIngestion` + `StripeWorkspace` components (which use the REST SDK). |
| [MariaDB (via MySQL components)](mariadb.md) | `mysql_resource`, `synthetic_data_generator`, `dataframe_to_table` | Docker-local `mariadb:11` validated against the existing MySQL components — MariaDB is wire-compatible so the same YAML that works against MySQL 8 works here unchanged. 100 synthetic rows → SQLAlchemy sink → `analytics.orders_snapshot`. Setup script sidesteps MariaDB 11's default TLS + unix_socket quirks. |
| [Memcached (resource + flush job)](memcached.md) | `memcached_resource`, `memcached_cache_flush_job` | Two brand-new components validated against `memcached:1.6-alpine`. Setup script seeds 3 keys via the text protocol, runs the flush job through Dagster, then verifies the keys are gone. Memcached has no SCAN so pattern-match deletes aren't supported; use Redis for glob-based invalidation. |
| [Trino](trino.md) | `trino_resource`, `trino_io_manager` | Trino coordinator (memory catalog) in **local trinodb/trino container**. `dg check defs` passes + connectivity verified; full materialization requires a DELETE-supporting catalog (Iceberg / Delta / Postgres). |
| [Oracle Database](oracle.md) | `oracle_resource`, `dataframe_to_table`, `synthetic_data_generator`, `local_parquet_io_manager` | Oracle Database Free in **local Docker container** — no license, no Instant Client. Retargets at Oracle Autonomous DB / Enterprise / OCI by changing host + service_name only. |
| [IBM Db2](db2.md) | `db2_resource`, `dataframe_to_table`, `synthetic_data_generator`, `local_parquet_io_manager` | Db2 Community Edition in **local Docker container** (free, non-production). Retargets at Db2 on Cloud / Db2 Warehouse by changing host + port + ssl. |
| [IBM Db2 for i (AS/400 / iSeries)](db2_iseries.md) | `db2_resource` + downstream components | Meta-walkthrough for pointing existing Db2 components at a real AS/400 — no Docker image exists for IBM i (proprietary hardware). Covers what changes vs. Db2 LUW + which catalog queries work on i. |
| [Applying Automation Conditions broadly](automation_condition_pipeline.md) | `automation_condition_applicator` | Set Dagster `AutomationCondition`s across many assets at once without editing every `defs.yaml` — fall-through priority, preserve-existing, auto-derive from upstream cadences. Validated against a 4-asset test project. |
| [Cache expensive Python compute — skip re-runs when nothing changed](cached_asset.md) | `cached_asset` (`@cached` decorator on a `@dg.asset`) | 100% offline poster demo for the DCC decorator family. Three back-to-back runs of one asset: RUN 1 MISS (writes parquet cache), RUN 2 HIT (loads parquet, skips compute), RUN 3 MISS after `code_version` bump (new key, new parquet). Ends with an event-log query reading cache metadata (`cache_status` / `cache_key` / `cache_path` / `cache_rows`) — the shape you'd use for a cache-hit-rate dashboard. |
| [Track $ per asset — rolling-window cap + pre-flight breach guard](budget_asset.md) | `budget_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes: (1) `@budget` Python decorator over `@dg.asset` with a user `cost_fn` — 3 runs of $0.40 each; cumulative crosses $1.00 cap on RUN 3 → `budget_breach=true`, (2) `BudgetAssetComponent { wraps: SyntheticDataGeneratorComponent }` — the "money shot" composability with `cost_per_second: 100.0` blowing through the cap on the very first run. Both share event-log-backed cost history + breach state — the shape you'd use for a FinOps dashboard. |
| [Wall-clock SLAs on asset compute — with escalation-after-N-breaches](sla_asset.md) | `sla_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes: (1) `@sla` Python decorator over `@dg.asset` — 4 runs controlled by `SLEEP_SECONDS`; 3 back-to-back breaches → 3rd tagged `sla_escalated=true` (sensor-actionable), (2) `SlaAssetComponent { wraps: SyntheticDataGeneratorComponent }` — the "money shot" composability where an outer decorator component stacks over an inner data-shape component with zero Python. Both share the same breach observation format. Different from `freshness_policy` (source freshness) — this measures compute duration. |
| [Classification-aware retry — transient vs permanent, no thrashing](smart_retry.md) | `smart_retry`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes: (1) `@smart_retry` Python decorator over `@dg.asset` — 3 modes (`success`/`flaky`/`permanent`) exercise transient-retries-via-`STEP_RESTARTED` and permanent-`dg.Failure` paths, (2) `SmartRetryComponent { wraps: SyntheticDataGeneratorComponent }` — the "money shot" composability where classification-aware retry layers over another component's compute with zero Python. Both share the same classification engine. Complement to Dagster's built-in `RetryPolicy` (which retries every failure the same way). |
| [Self-Healing Pipeline — AI ops diagnosis + real remediation](self_healing_pipeline.md) | `dagster_instance_tools`, plain `@asset` glue (`flaky_ingest` / `pipeline_doctor`) | 100% offline. A real run fails (RUN_FAILURE); `pipeline_doctor` diagnoses it via `dagster_instance_tools.call("list_recent_failures"/"get_run_summary", ...)` — the real error class/message/failed step straight from Dagster's own event log, the same read-only toolset an agent would use — then a real remediation + retry succeeds. Found and fixed 2 real upstream bugs along the way (`dagster_instance_tools`'s own `__init__.py` didn't export its component class; its `requirements.txt` had an unparseable inline comment). Honest about limits: `run_failure_remediation`'s own sensor-automated evidence→proposal→approval loop needs a live `dg dev` daemon + a custom triage job, out of scope for a one-shot script — this demos the real, verifiable diagnostic piece underneath it. |
| [Rate-limit an asset — cross-run mutex backed by the event log](throttle_asset.md) | `throttle_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes: (1) `@throttle` Python decorator over `@dg.asset`, (2) `ThrottleAssetComponent { wraps: SyntheticDataGeneratorComponent }` — the "money shot" composability where an outer decorator component stacks over an inner data-shape component with zero Python. Both share the same event-log rate-limit state and emit the same `throttle_skipped` observations. |
| [Hard-kill runaway compute at N seconds](timeout_asset.md) | `timeout_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes: (1) `@timeout` Python decorator hard-kills a `@dg.asset` at N seconds (`SLEEP_SECONDS=0.3` → OK; `SLEEP_SECONDS=2.0` → `dg.Failure`), (2) `TimeoutAssetComponent { wraps: SyntheticDataGeneratorComponent }` — the "money shot" composability wraps an inner 5000-row generator with a 10ms deadline. Both emit the same `timeout_hit` observations. Fills the real gap in Dagster's `RetryPolicy` (which has no timeout knob). Portable across every Dagster deployment shape via `concurrent.futures.ThreadPoolExecutor` (Serverless-safe — no `signal.SIGALRM` dependency). |
| [Dual-run new vs old — vendor swap without risking production](shadow_asset.md) | `shadow_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes: (1) `@shadow` Python decorator dual-runs primary + shadow implementations on a `@dg.asset` (last row diverges → `shadow_match=false`, `diff_rows=1`), (2) `ShadowAssetComponent { wraps: PrimaryComp, shadow_wraps: AltComp }` — the "money shot" composability wraps TWO DCC components side-by-side (perfect for vendor swaps like `wraps: SnowflakeQueryComponent, shadow_wraps: BigqueryQueryComponent`). Both emit the same `shadow_match` observations. Migration playbook: ship shadow → verify convergence via the event log → flip primary → drop shadow. |
| [Point-in-time snapshots — with rollback + compression](snapshot_asset.md) | `snapshot_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes: (1) `@snapshot` Python decorator writes a point-in-time parquet snapshot after every `@dg.asset` materialization, (2) `SnapshotAssetComponent { wraps: SyntheticDataGeneratorComponent }` — the "money shot" composability wraps an inner data-gen with snapshotting, zero Python. Path shape: `<uri>/<asset>/<code_version>/<timestamp>__<run_id>.<ext>`. Auto-detects format (DataFrame→parquet, dict→json, bytes→bin, str→text, else pickle). Every write leaves an `AssetObservation` with `snapshot_path` / `snapshot_bytes` / `snapshot_format` — rollback becomes an event log query. Works with any fsspec URI (local / `s3://` / `gs://` / `abfs://`). |
| [Scrub PII & secrets before they hit the event log](sensitive_asset.md) | `sensitive_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes: (1) `@sensitive` Python decorator scrubs `ssn=... password=... api_token=...` inline in `context.log.*` calls + matching keys in `MaterializeResult.metadata` BEFORE they land in the event log, (2) `SensitiveAssetComponent { wraps: SyntheticDataGeneratorComponent }` — the "money shot" composability proxies an inner component's context.log through the redactor (`wraps: RestApiIngestionComponent` catches any secret an inner accidentally logs). Three strategies: `redact` → `[REDACTED]`, `hash` → `sha256:XXXXXXXX`, `mask` → `***last4`. Emits `sensitive_redacted_count` observation every run for SOC2 per-asset attestation. |
| [Auto-profile every materialization — histograms, quantiles, correlations](profile_asset.md) | `profile_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes: (1) `@profile` Python decorator on a `@dg.asset` returning a 500-row DataFrame, (2) `ProfileAssetComponent { wraps: SyntheticDataGeneratorComponent }` — the outer profile extracts the DataFrame the inner returns and emits per-column `null_ratio` / `distinct_count` / `min` / `max` / `mean` / `std` as one `AssetObservation`. Every materialization is a JSON snapshot in the event log — drift detection = query the log, diff adjacent snapshots. |
| [Route Python `print()` into Dagster logs — legacy code gets observability](log_prints_asset.md) | `log_prints_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes: (1) `@log_prints` Python decorator captures 4 `print()` calls into `context.log.info` with a `[legacy]` prefix, (2) `LogPrintsAssetComponent { wraps: SyntheticDataGeneratorComponent }` — outer redirects the inner's stdout to the run log; wrap is a transparent no-op when the inner is quiet. Best fit: porting legacy scripts that use `print()` for visibility without a rewrite. |
| [Safe-mode any asset — cost estimates + diff-vs-current, no writes](dry_run_asset.md) | `dry_run_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes AND a semantic difference: (1) `@dry_run` Python decorator RUNS the compute + discards the return value, (2) `DryRunAssetComponent { enabled: true, wraps: SyntheticDataGeneratorComponent }` — inner compute is NEVER INVOKED (stronger dry-run, prevents inner's side effects too). Includes a control run with `enabled: false` proving passthrough. Enable via decorator arg, YAML field, run tag `dry_run=true`, or env `DAGSTER_DRY_RUN=1`. |
| [Prefect-style lifecycle callbacks — on_start / on_success / on_failure / on_end](hooks_asset.md) | `hooks_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes AND both callback paths: (1a) `@on_hooks` Python decorator on a succeeding asset (multiple `on_success` hooks fire in list order), (1b) same on a failing asset (`on_failure` fires, then `RuntimeError` re-raised → STEP_FAILURE), (2) `HooksAssetComponent { wraps: SyntheticDataGeneratorComponent }` — outer hooks fire with the inner's DataFrame result. Callbacks are `mod:fn` refs so both shapes reference the same shared `src/<pkg>/hooks.py`. Asset-first equivalent of Dagster's job-scoped `@dg.success_hook` / `@dg.failure_hook`. |
| [Per-partition mutex — event log or Postgres advisory lock](partition_lock_asset.md) | `partition_lock_asset`, `synthetic_data_generator` | 100% offline. Demonstrates BOTH shapes AND a real held-lock conflict: (1) `@partition_lock` Python decorator on a static-partition asset, (2) `PartitionLockAssetComponent { wraps: SyntheticDataGeneratorComponent (static partitions us-east,us-west) }`. For each shape, RUN 1 acquires lock normally; then the script uses `DagsterInstance.report_runless_asset_event` to PRE-INJECT a stale "acquired" observation (simulating a concurrent holder), and RUN 2 SKIPS — compute short-circuits, inner data-gen NEVER invoked. Lock state lives in the event log; auto-expires via `ttl_seconds`; `on_conflict: wait` uses `dg.RetryRequested` (worker slot freed during backoff). |
| [Write-Audit-Publish — atomic staging → validate → promote](lifecycle_wap.md) | `lifecycle_wap` (`@lifecycle` decorator + `LifecycleWapComponent`) | 100% offline. Full Write → Audit → Publish cycle in 3 runs: (1) `py_orders_happy` — 100 clean rows, 3/3 audits pass → PUBLISHED to prod parquet; (2) `py_orders_bad` — 100 rows w/ 5 negative amounts, `amount_positive_check` FAILS → QUARANTINED (prod never written, staging preserved for triage, asset materialization fails so downstream stays blocked); (3) `yaml_orders_happy` — same shape via `LifecycleWapComponent` YAML (`compute.python` references a callable). Backends: filesystem (demoed), sql / iceberg / delta (mentioned). Audit kinds: `row_count_min`, `col_null_ratio_max`, `python` (demoed); `great_expectations` (mentioned — delegates to a GE suite). Every audit is an `AssetCheckResult` visible in Dagster's check panel. |
| [Dynamic sub-steps — Prefect's `@task` for Dagster (with cache-on-retry)](task_asset.md) | `task_asset` (`@task` / `@task_asset` decorators + `TaskAssetComponent` YAML + `child_step` context manager + `FilesystemTaskCache`) | 100% offline. Unique in DCC: FOUR shapes side-by-side. (1) `@task` alone on a plain `@dg.asset` — 3 outer + 6 nested calls emit 9 synthetic `STEP_START`/`STEP_SUCCESS` events with hierarchical step_keys in the log tab (best for agentic tool-use loops where you branch on task results). (2) `@task_asset` — same imperative body but each `@task` call is RECORDED then fanned out via `DynamicOutput`; 9 real graph nodes under `run_task[?]` with parallel execution + per-call durations (best for doc-parser / per-item LLM / scan-then-dispatch). (3) `TaskAssetComponent` YAML — `layers:` declares N compile-time-known layers referencing `mod:fn` callables; scan yields 6 items → `parse_url_process[?]` fans out into 6 mapped nodes → `terminal_reduce` summarizes (best for N-hop YAML pipelines where each hop's width is runtime-discovered). (4) `@task` + `FilesystemTaskCache` — `cache_key_fn` + `cache=` yields per-call caching auto-scoped to `root_run_id` so "Re-execute from failure" hits the cache and net-new runs never see prior runs' cache (deliberate). Setup script materializes twice; walkthrough covers the UI failure-retry recipe that exercises real cache hits. |
| [Producer/consumer schema contracts — with breaking-change detection](data_contract.md) | `data_contract` (`@data_contract` + `@requires_contract` decorators + `DataContractComponent` + `RequiresContractComponent` + `contract_from_json_schema()`) | 100% offline. FOUR features in one flowing pipeline + BOTH shapes: (1) `@data_contract` producer `orders` v1.0.0 emits contract-snapshot `AssetObservation`; (2) `@requires_contract` consumer `daily_totals` reads that observation, passes on `min_version=1.0.0`; (3) `strict_consumer` with `min_version=3.0.0` fails BEFORE compute with `dg.Failure: upstream contract version 1.0.0 < required 3.0.0`; (4) rewriting the producer to v2.0.0 (drops `status`, narrows `amount` float→int) triggers `detect_breaking_changes=True` — an ADDITIONAL observation tagged `contract_breaking_change=true` lands with a rendered markdown diff. Plus YAML shape (`DataContractComponent { compute:, contract: }` + `RequiresContractComponent { compute: | wraps: }`) and bonus `contract_from_json_schema()` helper mapping JSON Schema `type/pattern/enum/minimum/maximum` → DCC `type/regex/allowed_values/min/max`. Contract snapshot travels in every observation so downstream sensors can diff two arbitrary versions from log records alone. |
| [Bank file batch-ingestion — file-level visibility without a partition blowup](bank_file_batch_ingestion.md) | `s3_monitor` (`S3MonitorSensorComponent`, `partition_mode: business_key_batch` — a real registry component, zero custom sensor code) + a hand-rolled `bank_batch_staged` asset (inherently business-specific decrypt/transform/re-encrypt logic) | 100% local (moto's standalone S3 server, no Docker, no real AWS). Multi-tenant file-drop ingestion (100 banks × ~100 files/5min in the real case) WITHOUT one dynamic partition per file — that blows past Dagster's ~100k–250k partition-count ceiling in months. Instead: ONE shared asset on `MultiPartitionsDefinition(bank=static, batch_day=daily)`, re-materialized once per sensor tick that finds new files for that bank (Dagster caps partition KEYS, not materialization events per key). File-level visibility via per-tick metadata + row-level lineage columns (`source_file`, `dagster_run_id`), not a bespoke audit table. Re-run = re-execute a specific historical run_id, replaying its exact persisted file list. Live-validated: seeded 18 files → 6 runs (one per bank); seeded 2 files × 5 rows for every bank → exactly 6 more runs landing on the SAME 6 partitions (partition count stayed at 6). Includes the real `end_offset=1` and DuckDB single-writer gotchas this caught, a credit-cost comparison (~200× fewer credits than the naive per-file-partition + 3-separate-ops approach), and a `dataframe_to_snowflake` swap-in for production. |

---

### Industry data standards

| Demo | Components | Highlights |
|---|---|---|
| [ACORD (Insurance XML)](acord.md) | `synthetic_data_generator`, `acord_xml_parser` | Carrier / broker / quote XML → flat Policy/Claim/Quote rows. Auto-strips namespaces, handles SignonRq boilerplate |
| [FHIR R4 / R5 (Healthcare)](fhir_normalizer.md) | `synthetic_data_generator`, `fhir_resource_normalizer` | 10 resource types (Patient/Observation/Claim/Coverage/Practitioner/Organization/Bundle/Encounter/Condition/MedicationRequest) |
| [HL7 v2 (Healthcare)](hl7_parser.md) | `synthetic_data_generator`, `hl7_v2_parser` | ADT^A01 + ORU^R01 + ORM^O01 → 9 segments parsed (MSH/PID/OBX/ORC/OBR/PV1/EVN/DG1/AL1) |
| [ISO 20022 (Payments)](iso20022.md) | `synthetic_data_generator`, `iso20022_payment_parser` | pacs.008 + pacs.002 XML → flat transaction rows; SEPA/Fedwire/CHIPS compatible |
| [X12 EDI (US B2B)](x12_edi.md) | `synthetic_data_generator`, `x12_edi_parser` | 270/271/835/837/850 transaction sets, ISA/GS envelope walking with auto-detected delimiters |
| [FIX 4.4 (Trading)](fix_message.md) | `synthetic_data_generator`, `fix_message_parser` | NewOrderSingle + ExecutionReport with checksum-correct wire format; tag→column resolution |

### Media transforms

| Demo | Components | Highlights |
|---|---|---|
| [Audio Transform](audio_transform.md) | `synthetic_audio_generator`, `audio_transform_asset` | Resample to 16kHz mono WAVs — Whisper-ready output |
| [Image Transform](image_transform.md) | `synthetic_image_generator`, `image_transform_asset` | PNG → resized WebP thumbnails (Pillow) |
| [Image EXIF Extractor](image_exif.md) | `synthetic_image_generator`, `image_exif_extractor` | JPEGs with injected EXIF → flat DataFrame of metadata |
| [Video Pipeline](video_pipeline.md) | `synthetic_video_generator`, `video_metadata_extractor`, `video_frame_extract_asset`, `video_audio_extract_asset` | MP4 → metadata + sampled frames + extracted audio (ffmpeg/ffprobe) |
| [Text Codec Convert](codec_convert.md) | `synthetic_data_generator`, `text_codec_convert_asset` | Sanitize multilingual text to ASCII (NFD + transliteration) |
| [Vision Pipeline](vision_pipeline.md) | `synthetic_image_generator`, `image_metadata_extractor`, `vision_model` | Image metadata + vision-LLM description |
| [Generative Media Pipeline](generative_media_pipeline.md) | `synthetic_video_generator`, `video_scene_summarizer`, `structured_document_extractor`, `embeddings_generator`, `vector_store_writer` | ffmpeg scene-change detection + vision-LLM summary → structured fields → local embeddings → ChromaDB, one chain, real video files. Requires `OPENAI_API_KEY` (a few cents). Live-validated. |

### AI / NLP — truly no auth (local-only)

These demos run end-to-end with **no API keys** — just `pip install` of local libraries (spaCy / nltk / pandas / etc.) or a locally-installed model server.

| Demo | Components | Highlights |
|---|---|---|
| [Message-driven dbt](dbt_queue_driven.md) | `dagster_dbt.DbtProjectComponent` (subclassed for runtime `--vars`), user-written `@job` ×2, `@sensor`, `@asset` write-back | External-queue orchestration pattern. A sensor picks up messages ("build model X with vars", "build all"), routes to one of two jobs, dbt injects the vars per run, then a `queue_completion` asset writes success back to `output_queue.jsonl`. Sensor simulates queue reads with weighted random (80% single / 15% skip / 5% run-all) so the demo runs with just `dg dev`. Teaches how to customize the official dbt integration via subclassing. Live-validated end-to-end. |
| [dbt + ML + dbt (mid-DAG Python)](dbt_ml_pipeline.md) | `dagster_dbt.DbtProjectComponent` (×2 with `op.name` split), `churn_prediction`, `duckdb_pandas_io_manager` | **Flagship "why Dagster over Airflow" demo.** A Python ML asset sitting between two sets of dbt models, all in ONE lineage graph. Airflow can't do this — dbt is one opaque operator. Dagster treats every dbt model as an asset, so a Python asset drops in. DuckDB + local sklearn heuristic scorer, $0, no API keys. |
| [AI without LLMs](ai_no_llm.md) | `synthetic_data_generator`, `keyword_extractor`, `language_detector`, `pii_detector`, `pii_redactor`, `embeddings_generator` | Rule-based + local-model AI — no API keys needed |
| [Ollama (local LLM)](ollama.md) | `synthetic_data_generator`, `ollama_inference_asset` | Local Llama / Mistral / etc. via Ollama (free, runs in your laptop) — requires `ollama serve` running |
| [Local Qwen Ticket Triage (in-process, no server)](local_qwen_triage.md) | `synthetic_data_generator`, `text_moderator` (local transformer), `filter`, plain `@asset` (`transformers.pipeline`, Qwen2.5-0.5B-Instruct), `dataframe_to_csv` | Unlike Ollama/llama.cpp (a separate server process — no network path from Dagster+ Serverless to your laptop), this loads an open-weight Qwen model **in-process** via `transformers.pipeline()` — the same code runs identically locally and on Dagster+. Tickets moderated for toxicity locally, filtered to the safe ones, Qwen drafts a reply for each. $0, no API key. Live-validated: genuinely coherent on-topic drafts from a 0.5B model. For a real Dagster+ deployment, bake the model into a custom base image (walkthrough covers the exact `dagster-cloud serverless upload-base-image` commands) — containers/disk are ephemeral, so without it every scheduled run re-downloads it. |
| [Text Extraction](text_extraction.md) | `json_flatten`, `json_path_extractor`, `nested_field_extractor`, `xml_parser`, `html_parser`, `regex_parser` | Pull structured fields from semi-structured columns |
| [Qwen3 Self-Hosted (ECS) vs. Bedrock Converse](qwen3_self_hosted_vs_bedrock.md) | `synthetic_data_generator`, **`ecs_pipes_asset`** (new), **`bedrock_converse_asset`** (new) | The self-hosted-vs-managed inference question as a Dagster graph. `ecs_pipes_asset` launches a GPU ECS task via real Dagster Pipes (`demo_mode` runs it as a real local subprocess against a faked boto3 boundary only); `bedrock_converse_asset` calls Bedrock's Converse API directly per row with JSON-schema-validated output. Both `demo_mode: true` — $0, no AWS account. Live-validated. |
| [Agent Memory Formation (Mem0)](agent_memory_formation.md) | `synthetic_data_generator`, `formula`, **`agent_memory_store`** (new) | Distinct from RAG (retrieves from a fixed corpus) and from `conversation_memory` (raw chat history) — an LLM extracts durable per-user facts and consolidates them for later semantic recall. Wraps Mem0's real `add()`/`search()`. `demo_mode: true` — $0, no API keys. Live-validated, including a `memory_search_smoke_check` asset check. |

### AI / NLP — optional OpenAI (works without; better with)

These demos run **without** `OPENAI_API_KEY` set (skipping the OpenAI-touching components) AND **with** it set (full LLM features). Cost is near-zero when the key is set.

| Demo | Components | Cost with key |
|---|---|---|
| [Local NLP Mega-Demo](local_nlp.md) | 9 truly-local NLP components + 4 OpenAI-using ones (`schema_fit`, `precision_match`, `ticket_classifier`, `sql_generator`) — optional | ~$0.05 (shared gpt-4o-mini calls) |
| [Content Moderation](content_moderation.md) | `moderation_scorer` (local) + optional `text_moderator` (OpenAI /moderations) | $0 — OpenAI moderation endpoint is free |

### AI / NLP — requires an LLM provider key

Most demos below default to OpenAI's `gpt-4o-mini` (cheapest, most permissive rate limits). A few are Anthropic-native or multi-provider by design. If you'd rather run an "OpenAI (default)" demo against Anthropic / Gemini / Groq / etc., swap the LLM component in its `defs.yaml` for `litellm_inference_asset` (any LiteLLM-supported provider) or `vercel_ai_gateway_agent` (any provider behind a Vercel key) — one-line change. See the multi-provider rows at the bottom of this table for the swap patterns.

| Demo | Components | Provider | Why the key is required |
|---|---|---|---|
| [NLP Utilities](nlp_utilities.md) | 6 standalone transforms — `document_chunker`, `word_cloud`, `part_of_speech_tagger`, `topic_modeler`, `text_similarity` | OpenAI (default; swappable via LiteLLM) | The `synthetic_data` source uses gpt-4o-mini to generate test articles; the 6 utilities downstream are local |
| [LangGraph Agent](langgraph_agent.md) | `langgraph_agent` | OpenAI (default; swappable via LiteLLM) | Multi-step LangGraph `StateGraph` (plan → research → critique → synthesize) as a single Dagster asset. Each step is a real OpenAI call; supports conditional routing via `condition_regex`. Live-validated 2026-07-02. |
| [dbt + LLM + dbt (mid-DAG generative AI)](dbt_llm_pipeline.md) | `dagster_dbt.DbtProjectComponent` (×2 with `op.name` split), `langchain_chain_asset`, `duckdb_pandas_io_manager` | OpenAI (default; swappable via LiteLLM) | LLM version of the [dbt + ML pipeline](dbt_ml_pipeline.md) — a LangChain asset generates personalized retention emails between the dbt models. `parse_json: true` expands the structured LLM output into DataFrame columns the marts model can select by name. ~$0.01/run on gpt-4o-mini. |
| [PII detection + LLM redaction check](pii_redaction.md) | `synthetic_data_generator`, `pii_detector`, `pii_redactor`, `langchain_chain_asset` | OpenAI (default; swappable via LiteLLM) | Presidio flags PII (PERSON / EMAIL / SSN / etc.) + redactor scrubs, then a gpt-4o-mini pass double-checks the redacted output for anything missed. Two-pass compliance: statistical detection + LLM as fresh eyes. ~$0.005/run. Live-validated. |
| [Data Quality agent — anomaly + LLM explanations](data_quality_agent.md) | `synthetic_data_generator`, `anomaly_detection`, `filter`, `langchain_chain_asset` | OpenAI (default; swappable via LiteLLM) | Statistical anomaly detection + LLM writes a plausible business reason + concrete follow-up check per flagged row. Two-pass DQ: the LLM turns "z-score 4.2" into a queue of pre-thought-out investigation notes for on-call. ~$0.005/run. Live-validated. |
| [Data Doctor — agent-directed DQ remediation](data_doctor.md) | `synthetic_data_generator` (with `inject_dq_issues`), `dataframe_describe`, `langchain_chain_asset`, **`data_remediation_asset`** | OpenAI (default; swappable via LiteLLM) | The **agent decides what the pipeline does.** LLM reads each column's DQ profile and picks ONE action from a bounded, safe list (drop_nulls / fill_median / clip_outliers / dedup / …). `data_remediation_asset` executes the picks. Full audit trail: every action + reason lands in asset metadata. ~$0.005/run. Live-validated. |
| [Adaptive Triage Router — LLM-driven per-row routing](adaptive_triage.md) | `synthetic_data_generator` (support_tickets), `langchain_chain_asset`, `router`, `dataframe_to_csv` | OpenAI (default; swappable via LiteLLM) | LLM classifies each ticket into billing / bug / churn_risk / spam / other; `router` fans out to per-route downstream sinks. Multi-lingual (validated with EN/ES/DE/FR tickets). ~$0.005/run. 100% existing components. Live-validated. |
| [Adaptive Backfill Detective — LLM-driven per-partition gap response](adaptive_backfill.md) | `synthetic_data_generator` (sparse_sensors), `formula`, `summarize`, `langchain_chain_asset`, `router`, `dataframe_to_csv` | OpenAI (default; swappable via LiteLLM) | Per-partition analysis of IoT sensor gaps. LLM reads each (sensor, day)'s reading count + avg temp and picks ok / interpolate / re_ingest / escalate. Bounded action space, full audit trail. 100% existing components. Live-validated. |
| [Supervisor Agent — LLM picks which agents to call](supervisor_agent.md) | **`supervisor_agent`** (new — one YAML block emits planner + N tools + synthesis) | OpenAI (default; swappable via LiteLLM) | The "agent of agents" pattern. Planner LLM picks from a bounded YAML-declared tool set (web_search / kb_expert / math_expert / translator / critic); each pick fans out to its own per-tool Dagster asset (LLM persona); synthesizer LLM writes the final grounded answer with inline tool citations. Validated with a French pricing question — planner picked 3 of 5 tools, synthesizer answered in French. ~$0.02/run. Live-validated. |
| [MCP Tool Picker — LLM picks which MCP tools to call](mcp_tool_picker.md) | **`mcp_tool_picker`** (new — one YAML block emits planner + N MCP-tool assets + synthesis) | OpenAI (default; swappable via LiteLLM) | Same shape as Supervisor Agent, but each tool is a **real MCP call** (stdio / http / sse). Demo runs against `@modelcontextprotocol/server-filesystem` (npx). Planner picks tool + args → per-tool assets invoke MCP → synthesizer grounds the answer. Live-validated with 2 tool picks. ~$0.01/run. |
| [Adaptive Research Brief — LLM decides how many things to research](adaptive_research_brief.md) | **`adaptive_research_brief`** (new — one YAML block emits plan + notes + brief) | OpenAI (default; swappable via LiteLLM) | Where DynamicOutput / dynamic partitions fits. Planner LLM decides N sub-topics per run based on topic scope; row-wise researcher LLM writes a note per subtopic; synthesizer LLM emits a markdown brief with headings + executive summary. Live-validated with N=5 for an Anthropic competitive brief. ~$0.02/run. |
| [Iterative Supervisor Agent — chained tool use with per-step lineage](iterative_supervisor_agent.md) | **`iterative_supervisor_agent`** (new — one YAML block emits N step assets + synthesis) | OpenAI (default; swappable via LiteLLM) | The ReAct loop as N real Dagster assets. Planner runs every step, sees prior tool outputs, picks next tool OR `done`. Static DAG (max_iterations step assets pre-declared), dynamic termination via short-circuit. Chaining companion to Supervisor Agent — fixes the placeholder-in-args limitation. Live-validated: chained math_expert(149*12) → 1788 → writer with the real number → done. ~$0.02/run. |
| [Agentic Pipeline — 5 multi-agent ops in one YAML](agentic_pipeline.md) | **`agentic_pipeline`** (one YAML declares source + N steps + sinks; each step becomes a Dagster asset) | OpenAI (default; swappable via LiteLLM) | Sibling of `ml_pipeline` / `polars_pipeline` / `warehouse_pipeline` for LLM workflows. Five ops in v1 — **`llm_call` / `route` / `debate` / `critique_loop` / `synthesize`** — chain by step id to form any multi-agent pattern. Every step's output is a first-class Dagster asset with typed numeric metadata (`cost_usd` / `latency_ms` / `tokens_total` / `n_llm_calls` / `model_fingerprint`) plus op-specific fields (arbitrator reasoning, router reasoning, all proposals, drafter/critic transcript). Per-op `kind` tag makes the catalog filterable by pipeline op. Demo partitions across 3 dates reading a different question per partition; sinks land in `out/{partition_key}/`. ~$0.001/run (gpt-4o-mini × ~10 calls). Live-validated end-to-end. *`agentic_pipeline` has since grown to 18 ops (`delegate`, `invoke_component`, `tool_use_loop`, and more) — the five demos below showcase the newer surface.* |
| [Pipeline Incident Triage — tool_use_loop, three REAL tools](pipeline_incident_triage.md) **⭐ (flagship)** | **`agentic_pipeline`** (`tool_use_loop` + `extract`) | OpenAI (default; swappable via LiteLLM) | One agent, three real tools: a LIVE HTTP call to the real public status API for github/fivetran/dbt/snowflake, a real `git log`, a real runbook search. Iterates freely (not a fixed call sequence) until it has enough evidence, then `extract` forces the labeled answer into clean `{root_cause, action, reasoning}` JSON. Live-validated: caught Snowflake's status page actually degraded, live, and correctly landed on `action: wait`. Rebuilt from a real production incident-triage tool's actual architecture — not a staged scenario. ~$0.001/run. |
| [Support Ticket Triage — map + invoke_component + delegate](support_ticket_triage.md) **(broadest tour)** | **`agentic_pipeline`** + **`agent_card`** + `filter` | OpenAI (default; swappable via LiteLLM) | Agent categorizes tickets (`map`, forced structured output) → a REAL existing `FilterComponent` deterministically keeps only the severe ones (`invoke_component` — calls the component's actual asset compute function in-process, no reimplementation, no new lineage node) → `delegate` routes to whichever registered agent is tagged `capabilities: [triage]`, with a second deliberately-wrong-capability agent registered alongside it to prove the filter actually excludes it. Live-validated end-to-end via real `dg launch`. ~$0.002/run. |
| [Document Summarization — agent_card + delegate, structured output](document_summarization.md) | **`agentic_pipeline`** + **`agent_card`** | OpenAI (default; swappable via LiteLLM) | The simplest `agent_card` + `delegate` shape: one registered agent, forced structured `{summary, action_items}` instead of free text. Action items extracted verbatim from a real sample incident postmortem. ~$0.0005/run. |
| [Route to a Specialist — delegate, semantic picking](route_to_specialist.md) | **`agentic_pipeline`** + **`agent_card`** | OpenAI (default; swappable via LiteLLM) | Three registered specialists, deliberately **no** `required_capabilities` set — proves the picker LLM does genuine semantic matching (billing/technical/general question → correct specialist), verified with three different real questions each routing correctly. ~$0.0005/run. |
| [Debate the Best Answer — registered personas + inputs: ports](debate_best_answer.md) | **`agentic_pipeline`** + **`agent_card`** | OpenAI (default; swappable via LiteLLM) | Two debater agents (shared capability tag, distinguished by semantics) + one arbitrator (distinct tag), joined with typed `inputs:` ports into a final verdict that genuinely weighs both arguments — not a `source:` chain. Registered-agent alternative to the native `debate` op (see above), for when the personas should be a shared, reusable registry. ~$0.001/run. |
| [Support Fleet Mission Control — categorize → filter → fleet → delegate → synthesize](support_fleet_mission_control.md) **(at-scale tour)** | **`agentic_pipeline`** + **`agent_card_workspace`** + `filter` | OpenAI (default; swappable via LiteLLM) | The "at scale" story: a SIX-agent fleet loaded from one external manifest via `AgentCardWorkspaceComponent` (not six hand-written `AgentCardComponent` YAMLs), four `required_capabilities`-narrowed `delegate` routing decisions each correctly picking 1 of the 6 (2 decoys never touched), fanned into one digest via `synthesize`. Live-validated end-to-end via real `dg launch`, twice. ~$0.01/run. |
| [PR Review Bot — mcp_call + delegate + synthesize](pr_review_bot.md) | **`agentic_pipeline`** + **`agent_card`** | OpenAI (default; swappable via LiteLLM) | Fetches a REAL pull request's diff from GitHub's public API (`mcp_call` — the first deterministic, no-LLM MCP showcase in this set), then three registered reviewer agents (security / style / test-coverage) each `required_capabilities`-forced to exactly one, `synthesize` combines into one review. Live-validated against a real, small, genuinely benign PR (dagster-io/dagster#31999) — the security reviewer correctly found nothing concerning, the test-coverage reviewer correctly flagged the real missing-tests gap. ~$0.002/run. |
| [On-Call Escalation Simulator — tool_use_loop + extract + delegate](oncall_escalation_simulator.md) | **`agentic_pipeline`** + **`agent_card`** | OpenAI (default; swappable via LiteLLM) | Extends Pipeline Incident Triage one stage further: same real investigation (live vendor status, real `git log`, real runbook search) → diagnosis → `delegate` picks (no `required_capabilities` — genuine semantic judgment, not a lookup table) which on-call team (infra / data / payments) owns the escalation, drafting a team-appropriate message. Honest about ambiguity: across two real validation runs on the same genuinely-ambiguous incident, the picker reasonably chose differently each time — documented, not hidden. ~$0.002/run. |
| [Catalog Agent — meta-agent over the live 900-component registry, with schema discovery](catalog_agent.md) | **`catalog_agent`** (new — one YAML block emits N step assets + synthesis) | OpenAI (default; swappable via LiteLLM) | The apex. Per-step planner picks REAL components from the live 900-component manifest via reflection + `dg.materialize()` in-process; sees the ACTUAL columns/preview of every prior step's real DataFrame; handles customer data with unknown schemas. Also: multi-source picks (`dataframe_join`'s left+right upstream keys wire automatically), self-correction on planning errors (dangling/self-dep upstreams surface to the next step so the planner course-corrects), and vague-task interpretation (`"group by month"` when only a timestamp exists auto-inserts a `formula` step). **Setup script ships TWO demos:** a simple 3-step schema-discovery pipeline, and a 7-step multi-source join pipeline driven by a natural-language task (*"generate synthetic orders + customers, join, group by first name, email, month, sum total, count orders, store to csv"*) — no wiring hints, agent figures it out. Set `max_iterations: 1` for single-shot behavior. ~$0.02/run. |
| [Planned Catalog Agent — state-backed catalog_agent, LLM plans once, real assets forever](planned_catalog_agent.md) | **`planned_catalog_agent`** (new — `dg.StateBackedComponent` variant of catalog_agent) | OpenAI (default; swappable via LiteLLM) | Same LLM planner + real materialization trajectory, but run ONCE at prepare time (`write_state_to_path`) and cached via Dagster's native `LOCAL_FILESYSTEM` state. Every subsequent load reads the cached plan and emits REAL Dagster assets (no `step_N` wrappers, no synthesis wrapper) — zero LLM cost per run. State key includes a hash of the task string, so changing the task re-plans on the next `dg utils refresh-defs-state`. Set `refresh_if_dev: false` for deterministic "cache is source of truth" behavior. Perfect for the *"input a task in the Dagster+ UI, real assets appear"* flow. Live-validated: 62s prepare (one trajectory), 2.85s subsequent loads (pure cache read), materialize succeeds end-to-end. ~$0.02 once. |
| [Anthropic Claude](anthropic.md) | `synthetic_data_generator` → `anthropic_llm` | **Anthropic (native)** | Direct `anthropic_llm` component wrapping the Claude API. Native Anthropic SDK — swap providers by replacing `anthropic_llm` with `litellm_inference_asset` or `openai_llm` in the `defs.yaml`. |
| [Vision pipeline](vision_pipeline.md) | `synthetic_image_generator`, `image_metadata_extractor`, `vision_model` | **Anthropic (native — Claude vision)** | Vision component uses Claude's vision endpoint. Image metadata + LLM description as two chained assets. |
| [LiteLLM Multi-Provider](litellm_multi_provider.md) | `litellm_inference_asset` (× 2 providers side-by-side), `synthetic_data_generator`, `dataframe_join`, `dataframe_to_csv` | **Any (LiteLLM: OpenAI / Anthropic / Gemini / Groq / Bedrock / …)** | Point at as many providers as you have keys for; runs each independently and joins outputs for side-by-side comparison. Validated Gemini + OpenAI. |
| [Vercel AI Gateway Agent](vercel_ai_gateway_agent.md) | `vercel_ai_gateway_agent` | **Any (single Vercel `vck_*` key)** | One Vercel gateway key routes to OpenAI / Anthropic / Google / xAI / Groq / etc. via `<provider>/<model>` strings, with optional fallback chain. Live-validated across three providers. |
| **[Local AI A/B — "should we go local" as a Dagster pipeline](local_ai_ab.md)** | **`inference_provider_ab_test` + `provider_ab_evaluator` + `inference_cost_report`** (new — three-component stack) | **Multi-provider** (OpenAI required for judge; Anthropic + local Ollama optional as candidates) | The Dagster-native answer to "should we swap in a local Ollama / Bedrock / Anthropic provider for our workload." Same prompt runs through N providers → each response an asset with cost + latency + tokens → LLM-as-judge scores all in one pass → report asset aggregates with baseline deltas + projected daily savings + recommendation. Optional `min_winner_score` asset check turns the pair into a **branch-deploy merge gate** — swap the provider in a PR, quality holds → merge; drops → merge blocked. Materialize daily → time-series in Insights. ~$0.005/run (gpt-4o-mini candidates + gpt-4o judge). |
| **[Slack Approval Gate — HITL approvals via Slack reactions](slack_approval_gate.md)** | **`slack_approval_gate`** (new) composed with existing `human_approval_gate` + `filesystem_monitor` + `asset_job` | OpenAI (for the synthetic report) + **Slack bot** (chat:write + reactions:read + reactions:write) | Closes the Airflow 2.10 HITL parity gap. Posts a report needing approval to Slack, allowlisted approvers react, sensor polls + writes the standard JSON token on quorum. Composes with the existing `HumanApprovalGateComponent` — Slack side handles posting + polling + quorum, the existing gate handles the downstream asset-check blocking. Reactions polling (not interactive buttons) so it works in Dagster+ Serverless without a public webhook. Multi-approver quorum, allowlist, timeout policies (escalate / reject / approve), escalation pings, full partition support. ~$0.001/run. |
| [Agent Governance Escalation Loop — quorum sign-off, audit trail, real rejection feedback](agent_governance_escalation.md) | `agentic_pipeline`, `multi_approver_gate`, `approval_audit_asset`, `asset_job`, `rejection_feedback_loop` | OpenAI (default; swappable via LiteLLM) | An agent proposes an action, a 2-of-3 quorum of humans must approve it (not just one), every decision is permanently audited, and a REJECTION produces real structured feedback + triggers a re-run — not a dead end. Found and fixed a real crash in `rejection_feedback_loop` (a `.rsplit()` call on a `pathlib.Path`) while live-verifying the sensor actually fires. Live-validated: both the approve path (quorum 2/2 APPROVED) and the reject path (quorum 2/2 REJECTED, feedback files written, re-run triggered). ~$0.0001/run. |
| [Compliance Evidence Automation — AI drafts, a human signs off, every decision is audited](compliance_evidence_automation.md) | `inline_dataframe`, `vanta_evidence_response_agent`, `multi_approver_gate`, `approval_audit_asset` | OpenAI (default; swappable via LiteLLM) | A different flavor of agent governance than the escalation loop above — compliance-specific, not generic. An LLM drafts SOC2 evidence-response narratives per control; a reviewer signs off before anything ships to an auditor; the decision is audited. Live-validated: real evidence narratives drafted for 2 controls, quorum (1/1) APPROVED. ~$0.0002/run. |
| [Warehouse-Native Agent — judged and approved before anything acts on it](warehouse_native_agent.md) | `snowflake_cortex_agent`, `llm_judge`, `human_approval_gate` | OpenAI (judge) + Snowflake Cortex | NL→SQL answered inside the warehouse is powerful but shouldn't act unchecked — an automated judge scores the answer, then a human must approve before anything downstream consumes it. Honest note: `snowflake_cortex_agent` has no demo_mode (confirmed by reading its source) and needs real Snowflake credentials — the judge→approval-gate mechanics were live-verified end-to-end with a stand-in answer since no credentials were available. |

### RAG (retrieval-augmented generation)

**Start here 👉 [RAG walkthrough index](rag.md)** — one landing page with a chooser table across all five RAG walkthroughs, ASCII asset-graph diagrams of the three shapes (retrieve-then-generate, state-tracking, planner-plus-specialists), a recommended reading order, and the RAG component palette (~40 components across sources / chunking / embeddings / vector stores / reranking / retrieval / agents / evaluators / memory / document extraction).

The five walkthroughs the landing page points at:

| Demo | Components | Requires | Highlights |
|---|---|---|---|
| [**RAG in Dagster — pick your shape**](rag.md) | — | — | Chooser + component palette; the single page to send a RAG-curious teammate to. |
| [RAG as State, not as a Pipeline](rag_state.md) | `document_corpus`, `vector_index_snapshot`, `rag_eval` | **No keys** — ChromaDB bundled ONNX embedder | Every RAG artifact as versioned state. Includes an **injected regression** — strip a term from one doc, watch the next snapshot's retrieval-quality asset check fail on its own. Retrieval-only eval, no LLM cost. Rollback = partition selector. ~3 min. |
| [Dagster + Prefect — Orchestration Meets Durable Execution](dagster_orchestrates_prefect.md) | `PrefectResourceComponent` (new), `PrefectFlowRunAssetComponent` (new), `PrefectFlowRunSensorComponent` (new) | **No keys** — local Prefect server, no cloud account | Dagster owns the graph + partitions; Prefect owns per-file work with a runtime-decided task graph (content-type-driven). Local Prefect server (`prefect server start`) + `.serve()`-deployed flow. Same YAML swaps to Prefect Cloud (`api_url` + `api_key_env_var`). Live-validated: 3 file-type variants each triggered a different task DAG inside the Prefect flow. |
| [Data Platform Showcase — Multi-Vendor Ingest → dbt → Dynamic Fan-Out](data_platform_showcase.md) | `SyntheticDataGeneratorComponent` (×3), `DuckDBTableWriterComponent` (×3), `DuckDBResourceComponent`, `dagster_dbt.DbtProjectComponent`, `DynamicFanoutAssetComponent` | **No keys** — local DuckDB, no Docker | The "typical Dagster" data platform: 3 synthetic vendors → raw DuckDB → real dbt models (3 stg + 1 fact) → dynamic fan-out over 4 customer cohorts → per-cohort CSV extracts. Uses the built-in dagster-dbt integration component + native column-level lineage. Live-validated: 500 customers + 6000 fact rows + 4 cohort extracts in one run. |
| [End-to-End RAG in Dagster](rag_complete.md) | `document_corpus`, `document_chunker`, `embeddings_generator`, `vector_store_writer`, `vector_store_query`, `reranker`, `llm_prompt_executor`, `vector_index_snapshot`, `rag_eval`, `dataframe_from_csv` | **No key** up through `reranked`; OpenAI-compatible for the LLM answer step | Two parallel paths over one 5-doc corpus: Path A = state-tracking (corpus → snapshot → eval); Path B = decomposed pipeline (chunker → embed → index → retrieve → rerank → LLM). Every component in the RAG stack as its own asset. Live-validated end-to-end. |
| [One-Component RAG, Driven by Dynamic Queries](rag_pipeline_dynamic.md) | `document_corpus`, `document_chunker`, `embeddings_generator`, `vector_store_writer`, `dataframe_from_csv`, `rag_pipeline` | **OpenAI-compatible key** for the LLM step | `rag_pipeline` (embed + retrieve + generate in one asset) partitioned by `query_id`. One materialization per query, addressable via `dg launch --partition q2`. Add/remove queries by editing a CSV, no pipeline change. Live-validated — 3 partitions each processed 1 row with grounded answers. |
| [The Closed Context-Receipt Loop](context_engineering.md) | `dataframe_from_csv`, `context_engineering_pipeline` (build: chunk → classify → embed → index), `context_receipt_store`, `rag_pipeline` (serve: retrieve, optional generate) | **No keys** for the core loop — HuggingFace zero-shot + sentence-transformers + ChromaDB + local SQLite; OpenAI-compatible optional for a generated answer | Build and serve share one receipt store. Serves the same question 6 times, records real thumbs-down on what got served, rebuilds with the **identical recipe** (same `code_version`) — the chunks that kept failing are excluded from the index, with no manual re-tuning. Live-validated end-to-end: confirmed the exact same 2 chunks excluded after rebuild, and the re-asked question served from 2 different chunks. |
| [The Closed Context-Receipt Loop, Served Over Real MCP](context_engineering_mcp.md) | `dataframe_from_csv`, `context_engineering_pipeline` (Dagster's ONLY job: build the index), `context_receipt_store` — plus two plain (non-Dagster) scripts: a FastMCP gateway (`search_context` / `record_feedback` / `explain`) and a standalone agent that spawns it as a real stdio subprocess | **No keys** for the core loop; OpenAI-compatible optional for a generated answer | Same closed loop as the entry above, but serving runs entirely outside Dagster — a real MCP agent answers every query, not a Dagster run. Live-validated end-to-end over real MCP: 6 real receipts written via `search_context`, 6 real outcomes via `record_feedback`, rebuild excluded the same 2 chunks, re-ask (over MCP again) served 2 different ones. |
| [The Daily-Partitioned Knowledge Base](context_engineering_partitioned.md) | `dataframe_from_csv`, `context_engineering_pipeline` (`partition_type: daily`, `per_step_ops: true`, `source: {kind: warehouse_query}` against a local DuckDB table filtered by `{partition_key}`), `context_receipt_store`, `rag_pipeline` (serve: retrieve, optional generate) | **No keys** for the core loop; OpenAI-compatible optional for a generated answer | Same closed context-receipt loop as the entry above, but the build is partitioned daily instead of all at once. Live-validated end-to-end: three independent daily builds grew the index from 1 to 3 chunks, six real thumbs-down receipts recorded against the day-1 chunk, a rebuild of ONLY the `2026-01-01` partition excluded it while the never-served day-2/day-3 chunks stayed untouched, and the re-asked question was served from different chunks. |
| [Agentic Orchestration — Agents + Humans + Legacy Systems](agentic_orchestration.md) | `dataframe_from_csv`, `llm_prompt_executor` (×2), `human_approval_gate`, `dataframe_to_csv`, `duckdb_table_writer`, `filesystem_monitor`, `asset_job` | **OpenAI-compatible key** for agent steps | Linear pattern: 2 autonomous LLM agents (triage + specialist) → human-in-the-loop gate → post-back to a "legacy" DuckDB warehouse + ticketing sink. Partitioned per case. Sensor auto-progresses on token drop. Simpler shape — start here. |
| [Maintainer Investigation Room — AI agentic-orchestration on Dagster](maintainer_investigation_room.md) | `MCPToolPickerComponent` (GitHub MCP via stdio), `AgenticPipelineComponent` (7 steps: 4-way fan-out + synthesize + critique_loop + report), `HumanApprovalGateComponent`, `FilesystemMonitorSensorComponent`, `AssetJobComponent` | `OPENAI_API_KEY` + `GITHUB_PERSONAL_ACCESS_TOKEN` + `npx` | Fetches a real dagster-io/dagster issue via the official Anthropic GitHub MCP, runs a 4-way specialist fan-out with per-node context isolation, synthesizes triage, skeptic critiques, drafts a maintainer report, gates on a human sign-off. Every specialist output is a first-class asset key — downstream dbt / warehouse / notification assets depend on it in the same graph. Zero-to-something proven — fresh Claude Code with only `CLAUDE.md` installed composed the same shape from an NL prompt, `dagster definitions validate` PASSED. |
| [Agentic Router — One Asset per Case, Steps as Ops, Multiple Downstream Branches](agentic_router.md) | `dataframe_from_csv`, `llm_multi_path_router` (new — 6 bounded tools, 3 branches, real SQL via `duckdb_resource`), `dataframe_to_csv` (×2), `human_approval_gate`, `duckdb_table_writer`, `filesystem_monitor`, `asset_job` | **OpenAI-compatible key** | Router-loop shape from the BPMN "agentic orchestration" pitch, done Dagster-honest. Per-branch DynamicPartitionsDefinition so each branch shows only its actual case keys. Real SQL tool against DuckDB baggage_tracking table (llm_roleplay for stub tools). Per-branch structured payloads (delivery_id/address/eta for delivery_request; voucher_id/amount for voucher_issued; case_summary/urgency for escalation). Live-validated. |
| [Planner + Specialists — When One Retrieval Isn't Enough](rag_supervisor.md) | `document_corpus`, `SupervisorAgent` (with 3 tool personas) | **OpenAI-compatible key** | Planner LLM reads a multi-facet task, picks specialists from a bounded YAML-declared set, each pick fans out to its own asset (specialist LLM persona), synthesizer combines. Every runtime routing decision is a named, replayable asset. Live-validated — planner picked 3 of 3, synthesizer combined into a 4-sentence recommendation. ~$0.005/run. |
| [Vector / RAG (mega-demo)](vector_rag.md) | `embeddings_generator`, `vector_store_writer`, `vector_store_query`, `reranker`, `rag_pipeline`, `conversation_memory` | **OpenAI** | Classic RAG stack in one project: OpenAI embeddings + ChromaDB + rerank + `rag_pipeline` for end-to-end retrieve+generate + `conversation_memory` for multi-turn. |
| [Trustworthy RAG — grounding + judge on top of retrieve-and-generate](trustworthy_rag.md) | `embeddings_generator`, `vector_store_writer`, `rag_pipeline`, `rag_grounding_check`, `llm_judge` | **OpenAI-compatible key** (~$0.01/run; embeddings run locally) | Adds a real trust layer to classic RAG: `rag_grounding_check` (free, n-gram-overlap based) flags fabricated claims the retrieved docs don't support; `llm_judge` independently scores answer quality — both as real Dagster asset checks, not printed text. Live-validated: both checks evaluated against 3 real generated answers. |
| [Supabase pgvector RAG](supabase_rag.md) | `TextEmbeddingAsset`, `SupabaseResource`, `SupabaseVectorSearchAsset`, `LangChainChainAsset` | **OpenAI + local Supabase CLI** | Real pgvector RPC (cosine similarity via `<=>`); local Supabase via the official CLI. 1536-d OpenAI embeddings + LLM grounded on top-k retrieval. |
| [AWS S3 Vectors RAG round-trip](s3_vectors_rag.md) | `synthetic_data_generator`, `embeddings_generator` (sentence-transformers, local), `vector_store_writer` (new `provider: s3vectors`), `vector_store_query` (new `provider: s3vectors`) | **No keys** — `demo_mode: true` on both s3vectors steps | Native vector storage in S3 (GA since 2025-12-02) as a new provider on the existing writer/query components, not a dedicated component. Real embed → write → query round-trip against a local JSON file standing in for the real AWS service. Live-validated: 8 vectors written, 24 query results, every ticket's own embedding ranked itself the closest match. |
| [Receipts Closed Loop (learning RAG)](receipts_learning_loop.md) | `synthetic_data_generator`, `formula`, `embeddings_generator`, `vector_store_writer`, `context_receipt_store`, `rag_pipeline` (`receipts:`), `receipt_outcome_ingestion` | **No keys** — $0, local ChromaDB + sentence-transformers + SQLite | The "receipt store as a platform moat" idea made real: `rag_pipeline` writes a receipt per answer (which chunks, what scores), real feedback is ingested as outcome events, `store.refresh_item_scores()` computes a learned per-chunk prior, and a second retrieval round reads it back via `receipts.rerank`. Live-validated: 10 receipts written, 10 outcomes ingested, 10 real priors computed and used. Honest about limits: on this tiny self-retrieval corpus the #1 result is always a perfect match, so the mechanism is proven real, not staged for a dramatic ranking flip. |

### Semantic layer (Cube)

Governed metrics as first-class Dagster assets, plus the "Cube as LLM safety layer" pattern.

| Demo | Components | Highlights |
|---|---|---|
| [Cube — simple query](cube_query.md) | `cube_query_asset`, `external_cube_metric` | Docker-local Cube dev server with a sample `Orders` cube; two `CubeQueryAssetComponent` queries (summary + by-status) materialize as Dagster DataFrames. **$0, no keys.** Live-validated 2026-07-06. |
| [Cube + LLM (semantic layer for AI)](cube_llm.md) | `cube_query_asset`, `langchain_chain_asset` | Cube gives the LLM a governed, typed interface — no raw SQL, no hallucinated columns. Query customer totals via Cube, then gpt-4o-mini narrates each row in natural language. **Requires OPENAI_API_KEY.** Live-validated. |

### Cloud observability + enterprise SaaS

| Demo | Components | Highlights |
|---|---|---|
| [AWS CloudWatch](aws_cloudwatch.md) | `cloudwatch_metrics_query`, `cloudwatch_logs_insights` | Pull metrics + Logs Insights query results into a DataFrame |
| [New Relic + Dynatrace](newrelic_dynatrace.md) | `newrelic_event_sink`, `dynatrace_metric_sink` | Emit pipeline-row events to APM SaaS |
| [OpenTelemetry Full-Stack](opentelemetry.md) | `otel_metrics_emitter`, `otel_logs_emitter`, `otel_traces_emitter` | Metrics + logs + traces in one demo |
| [Prometheus](prometheus.md) | `prometheus_push_gateway`, `prometheus_query_asset` | Push + pull patterns side by side |
| [Enterprise SaaS Resources](enterprise_saas.md) | `workday_resource`, `marketo_resource`, `intercom_resource`, `plaid_resource` | Declare 4 SaaS APIs in one code location |
| [SAP HANA via SQLAlchemy](sap_hana.md) | `dataframe_to_table` (mssql adapter pattern) | SAP HANA via SQLAlchemy |
| [Precisely Connect ETL](precisely_validation.md) | `precisely_job_sensor` | Sensor-only — Precisely owns the run, Dagster fires `RunRequest` on terminal SUCCESS via the documented Job Status endpoint |
| [Compute Log Managers — Splunk + OTel](compute_log_managers.md) | `SplunkComputeLogManager`, `OtlpComputeLogManager`, `TeeComputeLogManager` | **Instance-level** infra (`dagster.yaml`) — not a defs.yaml component. Routes op stdout/stderr to Splunk HEC + OTel Collector in parallel via Tee. Live-validated: 22 events on each path. |
| [Vercel Deployment](vercel_deployment.md) | `vercel_deployment_sensor`, `external_vercel_deployment` | Poll Vercel `/v6/deployments` for terminal READY, emit `AssetObservation` with commit SHA / branch / URL. Downstream Dagster assets gate on production being live. Live-validated. |
| [Fivetran Cost Governance](fivetran_cost_governance.md) | `fivetran_usage_observation_sensor`, `slack_message_send` | MAR usage observed as a delta (not a cumulative level — correct for Dagster+ Insights, which sums whatever's reported) feeding a budget-threshold Slack alert. Sensor's real tick logic verified via `dagster.build_sensor_context()` (sensors run on the daemon, not `dg launch`). $0, no Fivetran/Slack account. Live-validated. |

### SaaS upsert — resource + sink pattern

The resource + sink pattern for CRUD-shaped SaaS APIs (no orchestration primitive to trigger). Each vendor gets: (a) a rich `_resource` with read + write convenience methods, plus (b) a purpose-built upsert sink that mirrors a DataFrame into the vendor's data. Demos are structurally identical — DataFrame seed → resource → upsert sink → verify — so they read as a family.

| Demo | Components | Highlights |
|---|---|---|
| [Notion](notion.md) | `notion_resource`, `notion_database_upsert`, `notion_page_sync`, `inline_dataframe` | 19-method resource (search / query / create / update / append blocks / add comment / upload file), 2 sinks: multi-row DB upsert (keyed by any property, type-aware serialization) + single-page property patch (with optional markdown body replace). Handles Notion's 2025 API `databases → data_sources` split transparently. 3 back-to-back runs, 0 duplicates. |
| [GitHub](github.md) | `github_resource`, `github_issue_upsert`, `inline_dataframe` | 21-method resource (issues / PRs / workflows / releases / comments / dispatch). Sink upserts DataFrame → issues keyed by a body-embedded `<!-- dagster-key: X -->` HTML comment (survives title edits). Supports GitHub Enterprise via `api_base_url`. 3 back-to-back runs, all `0 created, 5 updated`. |
| [Jira](jira.md) | `jira_resource`, `jira_issue_upsert`, `inline_dataframe` | 16-method resource (issues / JQL search / transitions by name / comments / projects / users). Sink upserts DataFrame → issues keyed by a `dagsterkey-<value>` label so JQL filters server-side. Plain strings auto-wrapped into Atlassian Document Format. Uses the new `POST /search/jql` endpoint (Atlassian retired the old `GET /search` in 2025). 2 back-to-back runs, 0 duplicates. |
| [PagerDuty](pagerduty.md) | `pagerduty_resource`, `pagerduty_incident_upsert`, `inline_dataframe` | ~20-method resource across REST API v2 (services / incidents / users / oncalls) + Events API v2 (send_alert with dedup_key). Sink upserts DataFrame → incidents using `incident_key` for server-side dedup (PagerDuty enforces uniqueness of `incident_key` on OPEN incidents — POSTing with an existing key returns the existing one). Row status column drives forward-only transitions (triggered → acknowledged → resolved). 2 back-to-back runs, 0 duplicates. |
| [Stripe](stripe.md) | `stripe_resource`, `stripe_customer_upsert`, `inline_dataframe` | ~30-method resource covering customers / charges / payment_intents / invoices / subscriptions / products / prices / refunds / events, with native `Idempotency-Key` on every write. Sink upserts DataFrame → Stripe customers matched by email (immediately consistent `list?email=X` endpoint), fallback to `metadata.dagster_key` search when `match_by: metadata`. Idempotency key salted with Dagster run_id so within-run retries are safe but across-run deletes-then-recreates don't hit Stripe's cached "already created" response. 2 back-to-back runs, `0 created, 5 updated` on run 2. |
| [Airtable](airtable.md) | `airtable_resource`, `airtable_record_upsert`, `inline_dataframe` | ~10-method resource for bases / tables / records CRUD. Sink uses Airtable's **native server-side upsert** — `PATCH /v0/{baseId}/{table}?performUpsert[fieldsToMergeOn][]=<field>` — which handles match-and-create-or-update in one request. Auto-chunks at Airtable's 10-records-per-batch limit. `typecast: true` coerces string DataFrame values into typed fields (dates, singleSelects). Simplest upsert story of the six — no eventual consistency, no idempotency-key salt, no search-then-write dance. |

### Durable workflow orchestration (Temporal)

Dagster observes and interacts with Temporal — a durable-execution engine built for long-running workflows. Four modes covered:

| Demo | Components | Highlights |
|---|---|---|
| [Temporal Workflow (trio: trigger + external + sensor)](temporal_workflow.md) | `temporal_workflow_trigger`, `external_temporal_workflow`, `temporal_workflow_sensor` | Full E2E via local `temporal server start-dev` + a real Python worker. Dagster asset starts a Temporal workflow that fetches a Star Wars planet from swapi.dev via a Temporal activity; sensor observes the completed workflow. Live-validated. |
| [Temporal Signal + Query](temporal_signal_query.md) | `temporal_signal_asset`, `temporal_query_asset` | Push state INTO / pull state OUT of a long-lived running workflow. Scripted `query → signal add → query → signal flush → query` sequence against an `OrderBatchWorkflow` with `@signal` + `@query` handlers. Live-validated 2026-07-02. Completes the four-mode Dagster ↔ Temporal integration alongside the trio. |

## Azure (subscription required)

Each Azure demo lists exact provisioning commands and teardown. Costs are noted
per-demo; all of these stay well under the free monthly allotments for personal
subscriptions.

### Storage + lakehouse

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [ADLS Round-Trip](adls_round_trip.md) | `dataframe_to_adls`, `external_adls_asset` | 1 storage account + container | <$0.05/mo |
| [ADLS Inbox](adls_inbox.md) | `adls_monitor` (sensor) → `asset_job` → `adls_to_database_asset` | same storage account, files in `demo/inbox/` | <$0.05/mo |
| [Bicep Self-Provision](bicep_self_provision.md) | `bicep_asset` provisions storage; downstream uses it | none upfront — Bicep creates it | <$0.05/mo |

### Databases

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [Cosmos DB Round-Trip](cosmosdb_round_trip.md) | `cosmosdb_writer` → `cosmosdb_reader` → `dataframe_to_csv` | Cosmos DB account (free tier) | $0 |
| [Azure SQL Database](azure_sql.md) | `synthetic_data_generator` → `dataframe_to_table` (mssql+pymssql) | SQL Server + serverless DB | <$0.05/mo idle |
| [Azure PostgreSQL Flexible](azure_postgres.md) | `synthetic_data_generator` → `dataframe_to_table` (postgresql+psycopg2) | Flexible Server B1ms | ~$13/mo |
| [Azure MySQL Flexible](azure_mysql.md) | `synthetic_data_generator` → `dataframe_to_table` (mysql+pymysql) | Flexible Server B1ms | ~$13/mo |
| [Azure Cache for Redis](azure_redis.md) | `redis_writer` (TLS) → `redis_reader` (TLS) → `dataframe_to_csv` | Cache Basic C0 | ~$16/mo |
| [Azure Data Explorer (Kusto)](azure_data_explorer.md) | `adx_query_asset`, `dataframe_to_adx` | ADX cluster (Free tier OK) | $0 free tier |
| [Azure AI Search](azure_search.md) | `synthetic_data_generator`, `azure_search_indexer`, `azure_search_query`, `dataframe_to_csv` | Azure AI Search Free F1 | $0 free tier |
| [Azure Tables](azure_tables.md) | `synthetic_data_generator`, `dataframe_to_azure_table`, `azure_table_reader`, `dataframe_to_csv` | Storage account + tables | <$0.05/mo |
| [Azure Key Vault](key_vault.md) | `synthetic_data_generator`, `key_vault_resource`, `dataframe_to_table` | Key Vault standard | $0.03/10k operations |

### Orchestration + workflow

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [Azure Data Factory](azure_data_factory.md) | `azure_data_factory` (import + trigger ADF pipelines, capture per-activity metadata) | ADF instance + service principal | $0 idle, $0.001/activity |
| [Azure Synapse Analytics](azure_synapse.md) | `azure_synapse` (import + trigger Synapse pipelines; Spark/notebook discovery) | Synapse workspace + ADLS Gen2 storage + service principal | $0 idle, free serverless SQL <1TB/mo |
| [Synapse Serverless SQL (OPENROWSET)](azure_synapse_serverless.md) | `dataframe_to_adls` → `dataframe_from_sql` (no Synapse-specific component needed!) | Same Synapse workspace + a demo db with master key + db-scoped credential + external data source | $0 — first 1TB/mo scanned is free |

### Streaming + queues

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [Azure Event Hubs Round-Trip](azure_eventhubs.md) | `dataframe_to_eventhub` (NEW) → `eventhubs_to_database_asset` → Postgres | EH Basic namespace + hub | ~$11/mo + $0.028/M events |
| [Azure Service Bus](azure_servicebus.md) | `dataframe_to_servicebus`, `servicebus_to_database_asset` | Service Bus Basic namespace + queue | ~$0.05/M operations |

### Microsoft Fabric (next-gen Synapse)

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [Fabric Full-Stack](fabric_full_stack.md) | All 6 Fabric components: `fabric_workspace`, `fabric_workspace_resource`, `fabric_lakehouse_resource`, `fabric_lakehouse_io_manager`, `dataframe_to_fabric_lakehouse`, `fabric_pipeline_trigger_job` (+ existing `dataframe_from_sql` for the Warehouse SQL endpoint) | F2 capacity + workspace + Lakehouse + Warehouse | ~$0.21/hr ($154/mo always-on) |

### Observability

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [Dagster+ → Sentinel](dagster_plus_to_sentinel.md) **(Dagster+ + Azure)** | `dagster_plus_audit_log_ingestion` → `ocsf_normalizer` → `audit_logs_to_sentinel` | Log Analytics workspace | $0 (5GB/mo free tier) |
| [Azure Log Analytics KQL](azure_log_analytics.md) | `log_analytics_query_asset` | Log Analytics workspace | $0 (5GB/mo free) |

**Validated end-to-end** against a real Azure subscription with a real
Dagster+ deployment. Examples include:
- Sentinel: 176 production audit-log entries → OCSF v1.1 normalize → all 176 landed in `DagsterPlusAudit_CL`
- ADF: `demo_wait_pipeline` triggered, polled Queued→InProgress→Succeeded in 15s, per-activity metadata captured
- Cosmos: 50 orders upserted, 9 high-value rows queried back, CSV report written
- Azure SQL: 100 rows landed in `dbo.orders`, top-5 verified via `SELECT TOP`
- Postgres / MySQL Flexible: 100 rows landed in each in <4s
- Cache for Redis: 30 rows HSET via TLS:6380, read back, CSV report
- Event Hubs: 100 events published in 1.37s, consumer drained 200 events into Postgres in 6.12s
- Synapse: workspace pipeline triggered, polled Queued→Succeeded in 35s, run metadata captured
- Synapse Serverless: parquet on ADLS → OPENROWSET → 7-row aggregation in 3.27s ($0 — free tier)

### Auth: managed identity in Azure compute

When running these in **Azure Container Apps** or **AKS** with a managed
identity attached, you can omit the env-var auth entirely. The Azure
components use `DefaultAzureCredential`, which falls back through
env vars → managed identity → `az login` automatically. Local development
uses env vars; production in Azure compute uses the attached identity.

---

## Google Cloud (GCP, subscription required)

Each GCP demo is validated end-to-end against a real GCP project. Auth via
service-account JSON pointed at by `GOOGLE_APPLICATION_CREDENTIALS`.
Most APIs need to be enabled per-project on first use; the components
surface the exact activation URL on the first call. Costs are noted
per-demo; everything below stays well under the free tier for typical
demos.

### Workspace (Drive, Docs, Sheets, Calendar)

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [Google Sheets](google_sheets.md) | `google_sheets_ingestion` (single-component demo) | SA shared on a sheet, Sheets API enabled | $0 |
| [Google Calendar](google_calendar.md) | `google_calendar_ingestion` → `dataframe_to_csv` + `dataframe_to_bigquery` | SA shared on a calendar, Calendar API enabled | $0 |
| [Drive + Docs + Gemini](google_drive_docs.md) | `google_drive_ingestion` → `google_docs_extractor` → `gemini_llm` → CSV | SA shared on a Drive folder, Drive + Docs + Generative Language APIs enabled | $0 |

### Warehouse (BigQuery)

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [BigQuery Query](bigquery_query.md) | `bigquery_query_asset` against `bigquery-public-data.samples.shakespeare` (single-component demo) | BigQuery API enabled, `roles/bigquery.jobUser` | $0.0001 |
| [BigQuery ML Pipeline](bigquery_ml_pipeline.md) | `bigquery_create_table_from_query_asset` (CTAS) → `bigquery_ml_train_asset` (LOGISTIC_REG) → `bigquery_ml_predict_asset` → CSV | BQ dataset, `roles/bigquery.dataEditor` + `jobUser` | <$0.001 |
| [BigQuery ↔ GCS Bulk Bridge](bigquery_bulk_bridge.md) | `bigquery_export_to_gcs_asset` (EXTRACT) → `bigquery_load_from_gcs_asset` (LOAD JOB) — round-trip | BQ dataset + GCS bucket | $0 (extract + load free) |
| [BigQuery Asset Checks](bigquery_checks.md) | `external_bigquery_table`, `bigquery_dry_run_check`, `bigquery_table_freshness_check` | BQ dataset | $0 (dry-runs free) |
| [BigQuery Vector Search](bq_vector_search.md) | `bigquery_vector_search_asset` | BQ with vector column | $0 with free tier |
| [GCS Round-Trip](gcs_roundtrip.md) | `synthetic_data_generator`, `dataframe_to_gcs`, `bigquery_load_from_gcs_asset`, `bigquery_export_to_gcs_asset` | GCS bucket + BQ dataset | $0 (extract + load free) |

### AI / LLM

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [Gemini LLM](gemini_llm.md) | `synthetic_data_generator` → `gemini_llm` (gemini-2.5-flash) | Gemini API key | $0 (free tier 5 RPM) |
| [Nano Banana](nano_banana.md) | `synthetic_data_generator` (image_prompts) → `gemini_image_generation` (gemini-2.5-flash-image) | Gemini API key, billing enabled (image gen requires it) | ~$0.01–$0.10 |
| [Vertex AI Embeddings](vertex_ai_embeddings.md) | `synthetic_data_generator` (image_prompts) → `vertex_ai_text_embeddings_asset` (text-embedding-004) → `dataframe_to_gcs` (parquet) | Vertex AI API enabled, `roles/aiplatform.user` | $0 (under free tier) |
| [Vision + Translation](vision_translate.md) | `synthetic_image_generator` → `vision_api_asset` (LABEL + OBJECT) → `dataframe_extract_field` (top label) → `translation_api_asset` (es/fr/de/ja) → `dataframe_to_csv` | Vision + Translation APIs enabled | ~$0.005 |
| [Speech + Translation](speech_translate.md) | `synthetic_data_generator` (audio_samples) → `speech_to_text_asset` (Cloud Speech v2) → `translation_api_asset` (es/fr/de/ja) → `dataframe_to_csv` | Speech + Translation APIs enabled | ~$0.001 |
| [Anthropic Claude](anthropic.md) | `synthetic_data_generator`, `anthropic_llm` | Anthropic API key | usage-priced |
| [Gemini LLM](gemini_llm.md) | `synthetic_data_generator`, `gemini_llm` | Gemini API key, billing enabled | $0 free tier / usage |
| [LiteLLM Multi-Provider](litellm_multi_provider.md) | `litellm_inference_asset`, `synthetic_data_generator`, `dataframe_to_csv`, `dataframe_join` | API key for at least one provider | usage-priced |
| [Image Generation (LiteLLM-routed)](image_generation.md) | `synthetic_data_generator` (image_prompts) → `litellm_image_generation` | DALL-E 3 via OpenAI (default) — swaps to Stability / Imagen / Replicate / Bedrock / Nano Banana via one YAML change | ~$0.12 (3× 1024×1024 DALL-E 3) |
| [LLM Execution Mega-Demo](llm_execution.md) | 13 LLM components — OpenAI / LiteLLM / prompt-executor / batch / etc. | OpenAI API key | usage-priced |
| [LiteLLM Agent + MCP](litellm_agent.md) | `litellm_agent` with the official `@modelcontextprotocol/server-filesystem` server as tool layer | OpenAI API key + `npx` | ~$0.0005/run |
| [Agent family (3 shapes of MCP use)](agent_family.md) | `mcp_tool_call` + `openai_agent` + `llm_evaluator` — deterministic, agentic, and evaluated, all on the same MCP server | OpenAI API key + `npx` | ~$0.0005/run |
| [Durable OpenAI Agent (retry-safe replay journal)](durable_openai_agent.md) | `durable_openai_agent` — real `openai-agents` SDK, retry-safe replay journal, plain `journal_dir` path | OpenAI API key | ~$0.001/run |
| [Durable OpenAI Agent (HITL park/resume)](durable_openai_agent_hitl.md) | `durable_openai_agent` — human-in-the-loop tool-approval park/resume, approvable by an unmodified `slack_approval_gate`/`teams_approval_gate` | OpenAI API key | ~$0.001/run |
| [Durable OpenAI Agent (StateStoreResource-backed)](durable_openai_agent_state_store.md) | `durable_openai_agent` — same replay journal, routed through `state_store_resource` (local-or-cloud) instead of a plain local path | OpenAI API key | ~$0.001/run |
| [Vector / RAG](vector_rag.md) | `embeddings_generator`, `vector_store_writer`, `vector_store_query`, `reranker`, `rag_pipeline`, `conversation_memory` | Vector store + embeddings model | usage-priced (~$0.0001/doc) |
| [AI with LLMs](ai_with_llm.md) | `synthetic_data_generator`, `text_classifier`, `entity_extractor`, `sentiment_analyzer`, `document_summarizer`, `data_enricher` | OpenAI / Azure OpenAI key | usage-priced |
| [Multi-modal AI](multimodal_ai.md) | `image_captioner`, `image_llm_extractor`, `litellm_embedding_batch` | OpenAI API key (vision-capable) | usage-priced |
| [HuggingFace (full surface)](huggingface.md) | `huggingface_pipeline`, `huggingface_dataset_asset`, `huggingface_model_asset`, `huggingface_inference_endpoint`, `huggingface_space_status_sensor` | None for local mode + observation assets; `HF_TOKEN` for Inference API + dedicated endpoints | $0 local / usage-priced API / endpoint-hour billing for dedicated |

### Real-pipeline patterns (multi-component chains)

| Demo | Components exercised | Highlights |
|---|---|---|
| [HRIS Normalizer](hris_normalizer.md) | `synthetic_data_generator` (employees) → `hris_normalizer` (vendor-agnostic) → `dataframe_to_csv` | Synthetic vendor export → canonical schema mapped via `value_maps` (case-insensitive: `Active`/`active`/`ACTIVE` → `active`; `Full-Time`/`FT`/`FULL_TIME` → `full_time`) |
| [Bigtable Round-Trip](bigtable_roundtrip.md) | `synthetic_data_generator`, `bigtable_writer_asset`, `bigtable_reader_asset` | Bigtable instance + table | $0.65/hr (dev instance) |
| [Cloud DLP (PII detection)](cloud_dlp.md) | `synthetic_data_generator`, `cloud_dlp_inspect_asset`, `cloud_dlp_pii_check` | DLP API enabled | usage-priced |
| [Cloud Tasks Fan-out](cloud_tasks_fanout.md) | `synthetic_data_generator`, `cloud_tasks_enqueue_asset` | Cloud Tasks queue | $0 free tier |
| [Document AI (OCR)](document_ai.md) | `synthetic_pdf_generator`, `document_ai_extractor` | Document AI API + processor | $1.50/1k pages |
| [Firestore Round-Trip](firestore_roundtrip.md) | `synthetic_data_generator`, `firestore_writer_asset`, `firestore_reader_asset` | Firestore database | $0 free tier |
| [GCP Observability Snapshot](gcp_observability_snapshot.md) | `cloud_logging_query_asset`, `cloud_monitoring_metrics_asset`, `dataframe_flatten_nested_columns`, `dataframe_to_bigquery` | Cloud Logging + Monitoring access | $0 |
| [Pub/Sub Publish](pubsub_publish.md) | `synthetic_data_generator`, `pubsub_publish_asset` | Pub/Sub topic | $0 free tier |

### Auth: workload identity in GCP compute

When running these in **GKE / Cloud Run / Compute Engine / Cloud Functions**
with a service account attached, you can omit the env-var auth entirely.
The Google client libraries fall back through `GOOGLE_APPLICATION_CREDENTIALS`
→ workload identity → `gcloud auth application-default` automatically.
Local development uses the env var; production in GCP compute uses the
attached SA.

**Validated end-to-end** against a real GCP project. Examples include:
- BigQuery ML: 150-row iris → CTAS → LOGISTIC_REG model trained in BQ in 1m36s → 10 predictions returned, setosa @ 99.92% top class
- BigQuery bridge: 150-row table → EXTRACT to GCS parquet (2.6 KB compressed) → LOAD back to a new BQ table → identical row count + schema, ~8s round-trip
- Calendar: 60 events from `ethomasii@gmail.com` next 30 days → CSV + BQ table
- Drive + Docs + Gemini: 1 Doc, 661 words extracted → real Gemini summary → CSV in <6s
- Sheets: 2 rows pulled live from a shared spreadsheet
- Vertex embeddings: 5 product descriptions → 5 × 768-dim vectors via `text-embedding-004`, all distinct
- Vision + Translation: 3 synthetic PNGs → labels (`Red`, `Blue`, `Clip art`) → translated to es/fr/de/ja (赤 / 青 / クリップアート)
- Speech + Translation: `brooklyn_bridge.mp3` → "How old is the Brooklyn Bridge?" → translated to es/fr/de/ja (`ブルックリン橋は何年前にできたのですか？`)

---

## Snowflake (subscription required)

Each Snowflake demo runs against a real Snowflake account. Auth via
`SNOWFLAKE_ACCOUNT` + `SNOWFLAKE_USER` + (password / PAT / keypair) +
`SNOWFLAKE_WAREHOUSE` + `SNOWFLAKE_ROLE`. The booth demo is the primary
shape; single-entity components are the companion when you want to wire
one named task / proc / dynamic table by hand.

### Primary — Snowflake workspace (booth demo)

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [**Snowflake Workspace → Dagster**](snowflake_workspace.md) **(booth demo)** | `snowflake_workspace` + 11 optional add-ons (`warehouse_pipeline`, `snowpark_pipeline`, `snowflake_cortex_asset`, `snowflake_cortex_search`, `snowflake_iceberg_table`, `snowflake_time_travel_asset`, `snowflake_snowpipe_load_sensor`, partitioned heterogeneous chain, `dagster-dbt`, 7 DDL components, freshness checks, external table refs) | Snowflake account (any edition; the script auto-detects capabilities and only scaffolds what your tier supports) | Snowflake credits to materialize |
| [Snowflake account requirements](snowflake_demo_account_requirements.md) | Reference doc — what each privilege / tier unlocks; the booth demo's capability probes; the SECURITY_ASK.md auto-output | — | — |

### Companion — single-entity components (manual selection)

| Demo | Components exercised | Infra needed |
|---|---|---|
| [Snowflake single-entity components](snowflake_single_entity.md) | `snowflake_task_execute_asset`, `snowflake_stored_procedure_call_asset`, `snowflake_dynamic_table_refresh_asset`, `snowflake_task_completion_sensor`, `external_snowflake_openflow_flow`, `snowflake_openflow_status_sensor` | Same Snowflake account, but only the privileges for the named entities |

Use this companion when you want to wire one specific task / proc / DT by hand instead of scanning the whole account. Same auth surface; finer-grained control over `deps`, `partitions_def`, `automation_condition` per asset.

### Pushdown / Snowpark

| Demo | Components exercised | Infra needed | ~Cost |
|---|---|---|---|
| [Snowpark pipeline](snowpark_pipeline.md) | `snowpark_pipeline` | Snowflake account + `RAW.ORDERS` source table | Snowflake credits |

Multi-step Snowpark DataFrame chain compiled to ONE Snowflake SQL statement. Whole pipeline runs server-side in the Snowflake compute warehouse — no data through Python.

### Snowflake as part of a cross-vendor blueprint

| Blueprint | What Snowflake does | Other vendors |
|---|---|---|
| [Snowflake → Iceberg → Databricks Lakeflow](snowflake_iceberg_databricks.md) | Source — Dynamic Iceberg Tables written via `snowflake_workspace` | Databricks Lakeflow (Lakeflow pipelines wrapped in Jobs) |
| [Snowflake → Dagster cross-engine Iceberg](snowflake_to_dagster_iceberg.md) | Source — writes Iceberg via Snowflake-managed catalog | PyIceberg REST client; zero Snowflake compute per Dagster read |

---

## Dagster+ required

| Demo | Pipeline | Highlights |
|---|---|---|
| [Dagster+ Audit → Security Lake](dagster_plus_security_lake.md) | `dagster_plus_audit_log_ingestion` → `ocsf_normalizer` → `ocsf_validator` → Parquet | Asset pipeline with full lineage; local Parquet by default. Validated with 176 real entries. |
| [Deploying any demo to Dagster+](deploy_to_dagster_plus.md) | Meta-walkthrough | Interactive 7-step onboarder for a full dg project: `dg plus login` + CI scaffolding + env var provisioning + deploy. See also **[deploying.md](deploying.md)** (umbrella concept doc) and **[dg_deploy.md](dg_deploy.md)** (single-file wrapper CLI reference). |

---

## Catalog Lineage Sync — multi-target (no auth required for the file demo)

| Demo | Components used | Highlights |
|---|---|---|
| [Catalog Lineage Sync](lineage_catalogs.md) | `lineage_graph_extractor` (source) → `lineage_to_file` (sink) — swap in `lineage_to_purview`, `lineage_to_datahub`, `lineage_to_openmetadata`, `lineage_to_alation`, `lineage_to_collibra`, `lineage_to_webhook` for real catalogs | Lock-step fan-out across N catalogs; per-sink change-detection skip via payload hashing. Validated locally end-to-end with file sink. |
| [Lineage → DataHub (Docker)](lineage_to_datahub.md) | `lineage_graph_extractor` (source) → `lineage_to_datahub` (sink) — DataHub OSS in Docker | End-to-end validated against DataHub v1.3.0 quickstart. 8 datasets ingested + lineage edges confirmed via GraphQL. |

---

## Cross-vendor blueprints (not validated)

Multi-vendor production patterns. These scaffold the Dagster project + defs.yaml and document the architecture + infra prerequisites, but materialization end-to-end requires real Snowflake / Databricks / cloud accounts — bring your own.

| Blueprint | Pipeline | What you bring |
|---|---|---|
| [Snowflake → Iceberg → Databricks Lakeflow](snowflake_iceberg_databricks.md) | `snowflake_workspace` (Dynamic Iceberg Tables) → object storage (Iceberg files) → official `DatabricksWorkspaceComponent` (Lakeflow pipelines wrapped in Jobs) | Snowflake account with external volume for Iceberg; Databricks workspace with Unity Catalog; the Lakeflow pipeline wrapped in a Databricks Job. Full prereq SQL in the walkthrough. |
| [Event Hubs Capture → ADLS → Dagster → Synapse](eh_capture_pipeline.md) | EH Capture writes Parquet to ADLS → `adls_monitor` (dynamic_partition) → `file_ingestion` → `summarize` → curated Parquet → Synapse Serverless OPENROWSET | Azure Event Hubs namespace with Capture enabled; ADLS Gen2 storage account; optionally Synapse Serverless. Stream→durable-storage→batch — production-shape pattern that solves the "queues aren't re-runnable" problem by landing every event in ADLS first. |
| [Pub/Sub → GCS Subscription → Dagster → BigQuery](pubsub_gcs_pipeline.md) | Pub/Sub Cloud Storage Subscription writes Parquet to GCS → `gcs_monitor` (dynamic_partition) → `file_ingestion` → `summarize` → curated Parquet → BigQuery external table | GCP Pub/Sub topic with a Cloud Storage Subscription; GCS bucket; optionally BigQuery dataset. GCP mirror of the EH Capture pattern. |
| [Kinesis Firehose → S3 → Dagster → Athena](kinesis_firehose_pipeline.md) | Kinesis Firehose writes Parquet to S3 (Glue schema) → `s3_monitor` (dynamic_partition) → `file_ingestion` → `summarize` → curated Parquet → Athena external table | Kinesis Data Stream (or direct-PUT to Firehose), Firehose delivery stream, S3 bucket, Glue table, optionally Athena. AWS mirror of the EH Capture / Pub/Sub patterns. |

---

## SAP family + OData ecosystem (one component covers many vendors)

The OData protocol is the dominant enterprise-ERP machine interface. One `odata_ingestion` component covers SAP S/4HANA, SuccessFactors, Datasphere, Microsoft Dynamics 365 / Dataverse, MS Graph, Oracle Fusion, Epicor, IFS Cloud. Plus the headless-OAuth stack (`oauth_token_resource` + `oauth_rest_ingestion`) for Concur, Ariba, and any other Bearer-token REST API.

| Blueprint | Pipeline | What you bring |
|---|---|---|
| [OData generic — Northwind](odata_pipeline.md) | `odata_ingestion` → `summarize` → `dataframe_to_parquet`. Public `services.odata.org/V4/Northwind`. | Nothing — no credentials, no infra. The fastest way to prove the OData component works. |
| [Dremio (Docker, end-to-end)](dremio_pipeline.md) | `dremio_ingestion` → `summarize` → `dataframe_to_parquet`. Docker Dremio OSS + PAT auth. | Docker Desktop. The setup script handles everything else (~2 min UI clicks for first-user + PAT). |
| [SAP S/4HANA](sap_s4hana_pipeline.md) | `odata_ingestion` against S/4HANA — three modes documented: API Business Hub sandbox (free signup), Cloud basic auth (Communication User), Cloud OAuth (XSUAA). Plus `dataframe_to_odata` for write-back with CSRF handling. | Free SAP account at api.sap.com (sandbox); OR an S/4HANA tenant. |
| [SAP SuccessFactors](sap_successfactors_pipeline.md) | `odata_ingestion` against SuccessFactors HRIS — employees, jobs, departments, comp, performance reviews. `User@CompanyID` basic auth or SAML-assertion OAuth. | SuccessFactors API user credentials. |
| [SAP Concur](sap_concur_pipeline.md) | `oauth_token_resource` (refresh_token grant + writeback rotation) → `oauth_rest_ingestion` (next_url pagination). Full headless flow with AWS SM / Azure KV / Vault writeback patterns documented. | Concur OAuth app credentials. |
| [SAP Ariba](sap_ariba_pipeline.md) | `oauth_token_resource` (client_credentials — easy headless) → `oauth_rest_ingestion` (cursor pagination). Operational Reporting / Sourcing / Supplier endpoints. | Ariba Developer Portal app with the right scopes. |
| [SAP Datasphere](sap_datasphere_pipeline.md) | `odata_ingestion` over Datasphere consumption APIs (analytic models). XSUAA OAuth flow. | Datasphere tenant + Space + OAuth client. |
| [SAP HANA](sap_hana_pipeline.md) | `sap_hana_ingestion` for direct SQL — Cloud + on-prem + Calculation Views in `_SYS_BIC`. Pairs with `sap_hana_resource`. | HANA Cloud or on-prem tenant. |
| [Microsoft Dynamics 365 / Dataverse](dynamics365_pipeline.md) | `odata_ingestion` v4 against Dataverse. Azure AD app permissions + workload identity option. | Azure AD app registration with Dataverse access. |
| [Microsoft Graph](msgraph_pipeline.md) | `odata_ingestion` v4 against `graph.microsoft.com`. Users, mail, calendar, Teams, OneDrive, SharePoint. App permissions + workload identity. | Azure AD app registration with Graph application permissions. |
| [SAP RFC (R/3 / ECC / on-prem S/4)](sap_rfc_pipeline.md) | `sap_rfc_resource` + `sap_rfc_ingestion`. Two modes: `read_table` (RFC_READ_TABLE → DataFrame for MARA/KNA1/BSEG/etc.) and `bapi` (any BAPI / Z-RFC). The protocol for on-prem SAP without OData. | SAP-licensed NW RFC SDK install + RFC service user + network access to the SAP gateway. |
| [SAP Event Mesh (event-driven)](sap_event_mesh_pipeline.md) | `sap_event_mesh_sensor` polls Event Mesh queues, registers a dynamic partition per message. Real-time-ish: latency bounded by interval. The right shape for S/4HANA business events / SuccessFactors events. | BTP Event Mesh service instance + OAuth client + queue subscriptions to S/4 topics. |
| [SAP CPI / Integration Suite (iFlow observability)](sap_cpi_pipeline.md) | `sap_cpi_observation_sensor` polls Message Processing Logs → AssetObservations. Pair with `oauth_rest_ingestion` for the trigger side. | Integration Suite OAuth client with `MonitoringDataRead` scope. |
| [SAP IBP (Integrated Business Planning)](sap_ibp_pipeline.md) | `odata_ingestion` against IBP's EXTRACT_ODATA_SRV — forecast key figures, master data, planning views. | IBP tenant + Communication User. |
| [SAP Commerce Cloud (Hybris) OCC](sap_commerce_cloud_pipeline.md) | `oauth_rest_ingestion` against OCC REST APIs — orders / products / customers / carts. Page-based pagination. | Commerce Cloud OAuth client. |
| [SAP Marketing Cloud (incl. Emarsys)](sap_marketing_cloud_pipeline.md) | `odata_ingestion` for CUAN_* services — contacts, interactions, campaigns, consent records. | Marketing Cloud Communication User. |
| [SAP MDG (Master Data Governance)](sap_mdg_pipeline.md) | `odata_ingestion` for MDG_BS_BP_API_SRV (Business Partners), MDG_BS_MAT_API_SRV (Materials), MDG_CHANGE_REQUEST_API_SRV (workflow). Read golden records + observe CR workflow. | MDG running on S/4 or ECC + Communication User. |
| [SAP Fieldglass (contingent workforce)](sap_fieldglass_pipeline.md) | `oauth_rest_ingestion` for workers / SOWs / timesheets / invoices. Page-based pagination. | Fieldglass OAuth client (refresh-token grant — uses writeback rotation). |
| [SAP Analytics Cloud (SAC)](sap_analytics_cloud_pipeline.md) | `oauth_rest_ingestion` + custom asset for SAC's REST APIs. Push data INTO SAC models is the common pattern. | SAC OAuth client with `Public_API` scope. |
| [SAP BW / BW/4HANA](sap_bw_pipeline.md) | Open Hub Destination → HANA table → `sap_hana_ingestion`, OR Open Hub → file → `file_ingestion`. The canonical BW extraction pattern. | BW system + Open Hub Destination configured + DB-or-file output. |

---

## Lakehouse — external Iceberg + Delta tables (cross-engine)

Read from and write to Iceberg / Delta tables owned by **other engines** — Snowflake, Trino, Spark, Flink, Databricks. The official `dagster_iceberg` / `dagster_deltalake` packages only ship IO managers (Dagster owns the table); these blueprints cover the cross-engine pattern using `pyiceberg` and `delta-rs` directly. No Spark / no JVM.

| Blueprint | Pipeline | What you bring |
|---|---|---|
| [Iceberg generic](iceberg_pipeline.md) | `iceberg_catalog_resource` → `iceberg_ingestion` → transform → `dataframe_to_iceberg_table`. Catalog matrix: REST (Polaris / Nessie / Lakekeeper / Tabular / S3 Tables / Snowflake-managed) + Glue + Hive + Hadoop + SQL. | Iceberg catalog credentials + S3/ADLS/GCS storage. |
| [Delta generic](delta_pipeline.md) | `delta_ingestion` → transform → `dataframe_to_delta_table`. Storage: S3 / ADLS / GCS / Unity Catalog / local. Append / overwrite / merge. | Delta table location + storage credentials. |
| [Snowflake → Dagster (cross-engine Iceberg)](snowflake_to_dagster_iceberg.md) | Snowflake writes Iceberg via its managed catalog → Dagster reads via PyIceberg REST. Zero Snowflake compute per read. | Snowflake PAT + external volume IAM role + S3 read access. |
| [Databricks Delta → Dagster](databricks_delta_to_dagster.md) | Databricks writes Delta (UC-managed or HMS) → Dagster reads via delta-rs. Either `uc://` scheme (UC token) or raw `s3://` / `az://` path. | Databricks PAT or OAuth M2M creds. |

---

## How a demo is built

Each demo is a single Bash script (`setup_*.sh`) that:

1. `uvx create-dagster project <name>` — scaffolds a canonical Dagster project
2. `uv add` runtime libs (pyarrow, requests, etc.)
3. `dagster-component add <id> --auto-install` for each component. Class
   files land in `src/<pkg>/components/<id>/`; the configured instance lands
   in `src/<pkg>/defs/<id>/defs.yaml` — the canonical `create-dagster` split
4. Writes a `defs.yaml` per component with demo-specific attributes
5. Prints the run command + an inspect snippet

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_<name>_demo.sh | bash
cd <name>-demo
uv run dg launch --assets '*'
```

## Auth-required demos: comprehensive prereqs

For demos that need credentials, every walkthrough now documents:

- **What to install** (Azure CLI, AWS CLI, etc.)
- **What providers/features to enable** (Microsoft.Storage, Microsoft.OperationalInsights, etc.)
- **What env vars to set** (with the `az` / `aws` commands to fetch them)
- **What it costs** (with realistic numbers for the demo's data volume)
- **How to tear down** (single-command deletion)

If a section is missing from any auth-required walkthrough, file an issue or PR.
