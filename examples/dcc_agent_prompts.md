# DCC agent test prompts

52 pipeline requests, from a single LLM step up to checkpoint gates and context receipts, each turned into a Dagster project from registry components. Most were answered by the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent); a few by Claude Code with the [dagster-community-components skill](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills/dagster-community-components). You can try them yourself from the [Prompts to try](https://dagster-component-ui.vercel.app/prompts) page.

Each linked page shows the prompt, the components chosen, every `defs.yaml`, and a setup script that builds the project, asks for the env vars it needs, and runs `dg check defs`. That check passed for every linked example (2026-12-16, `dagster-community-components` 0.10.239 from PyPI). None has been run against live systems.

*Assumptions given with every prompt:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## Easy

| # | Example | Components |
|---|---|---|
| 1 | [Ticket triage](dcc_ticket_triage.md) | `zendesk_ingestion`, `agentic_pipeline`, `slack_approval_gate`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `dataframe_to_http`, `sql_check`, `cron_schedule` |
| 2 | [Lead enrichment](dcc_lead_enrichment.md) | `salesforce_resource`, `salesforce_record_sensor`, `salesforce_ingestion`, `tavily_tool_server`, `agentic_pipeline`, `slack_approval_gate`, `agent_result_to_dataframe`, `salesforce_record_upsert` |
| 3 | [Invoice extraction](dcc_invoice_extraction.md) | `s3_monitor`, `structured_document_extractor`, `filter`, `dataframe_to_snowflake`, `sql_check`, `asset_job`, `failure_alert_sensor` |
| 4 | [Review sentiment](dcc_review_sentiment.md) | `rest_api_ingestion`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `pandas_pipeline`, `slack_message_send`, `cron_schedule` |
| 5 | [PII tagging](dcc_pii_tagging.md) | `python_asset`, `cron_schedule`, `failure_alert_sensor` |
| 6 | [Meeting notes to tasks](dcc_meeting_notes_to_tasks.md) | `snowflake_resource`, `google_drive_documents`, `dataframe_to_snowflake`, `database_query`, `atlassian_mcp_server`, `agentic_pipeline`, `agent_result_to_dataframe`, `cron_schedule` |
| 7 | [Contract clause check](dcc_contract_clause_check.md) | `s3_monitor`, `asset_job`, `cloud_documents`, `file_ingestion`, `append_fields`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `slack_message_send` |

## Medium

| # | Example | Components |
|---|---|---|
| 8 | [RAG answer with citations](dcc_rag_answer_citations.md) | `snowflake_resource`, `database_query`, `rag_pipeline`, `python_asset`, `dataframe_to_snowflake`, `sql_check`, `cron_schedule` |
| 9 | [Refund approval](dcc_refund_approval.md) | `sql_monitor`, `asset_job`, `database_query`, `agentic_pipeline`, `slack_approval_gate`, `python_callable_asset`, `dataframe_to_snowflake`, `interval_schedule` |
| 10 | [Knowledge base refresh](dcc_knowledge_base_refresh.md) | `confluence_documents`, `context_engineering_pipeline`, `sql_check`, `failure_alert_sensor`, `cron_schedule` |
| 11 | [Data-quality triage](dcc_data_quality_triage.md) | `event_automation`, `dagster_instance_tools`, `mcp_server_resource`, `anthropic_agent`, `agent_result_to_dataframe`, `github_resource`, `github_issue_upsert`, `slack_message_send` |
| 12 | [Schema-change review](dcc_schema_change_review.md) | `database_query`, `detect_changes`, `dagster_instance_tools`, `agentic_pipeline`, `slack_approval_gate`, `dataframe_to_table`, `event_automation`, `cron_schedule` |
| 13 | [Multi-source research brief](dcc_research_brief.md) | `sql_monitor`, `asset_job`, `salesforce_ingestion`, `neo4j_reader`, `database_query`, `tavily_ingestion`, `dataframe_join`, `dataframe_union`, `agentic_pipeline`, `hitl_site_gate`, `human_approval_gate`, `agent_result_to_dataframe`, `smtp_send_asset`, `static_site`, `static_site_publish` |
| 14 | [SQL generation with guardrails](dcc_sql_generation_guardrails.md) | `agentic_pipeline`, `python_asset`, `slack_approval_gate`, `dataframe_to_snowflake`, `sql_check` |
| 15 | [Agent through MCP](dcc_agent_through_mcp.md) | `anthropic_agent`, `agent_result_to_dataframe`, `slack_message_send`, `cron_schedule` |

## Hard

| # | Example | Components |
|---|---|---|
| 16 | [Daily partitioned classification with model backfill](dcc_partitioned_classification_backfill.md) | `database_query`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_join`, `pandas_pipeline`, `metric_threshold_alert` |
| 17 | [Model swap with a rollback check](dcc_model_swap_rollback.md) | `database_query`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `slack_message_send`, `slack_approval_gate`, `snowflake_sql_asset`, `cron_schedule` |
| 18 | [Incremental entity resolution](dcc_entity_resolution.md) | `salesforce_ingestion`, `stripe_ingestion`, `zendesk_ingestion`, `snowflake_sql_asset`, `database_query`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `approval_audit_asset`, `asset_to_job_trigger_sensor`, `cron_schedule` |
| 19 | [Freshness-aware agent](dcc_freshness_aware_agent.md) | `dagster_instance_tools`, `dagster_workflow_tools`, `mcp_toolbox_server`, `agentic_pipeline` |
| 20 | [Cost-capped batch](dcc_cost_capped_batch.md) | `cloud_documents`, `litellm_batch_completion`, `python_asset`, `event_automation`, `cron_schedule` |
| 21 | [Human approval mid-backfill](dcc_approval_mid_backfill.md) | `snowflake_resource`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `database_query`, `slack_approval_gate`, `cron_schedule` |
| 22 | [Lineage-driven reprocessing](dcc_lineage_reprocessing.md) | `python_asset`, `human_approval_gate` |
| 23 | [Evals as data products](dcc_evals_as_data_products.md) | `database_query`, `llm_judge`, `formula`, `dataframe_to_snowflake`, `summarize`, `sql_check`, `cron_schedule` |
| 24 | [Agent writing a pipeline](dcc_agent_writing_pipeline.md) | `stripe_ingestion`, `snowflake_resource`, `cron_schedule`, `freshness_check`, `enhanced_data_quality_checks`, `failure_alert_sensor` |

## Canvas-hard

| # | Example | Components |
|---|---|---|
| 25 | [Selective backfill after a prompt change](dcc_selective_backfill_prompt_change.md) | `snowflake_resource`, `database_query`, `litellm_batch_completion`, `python_asset`, `slack_approval_gate` |
| 26 | [Which agent decisions used stale or bad data?](dcc_stale_data_decisions.md) | `dagster_plus_asset_events_ingestion`, `dagster_plus_run_events_ingestion`, `pandas_pipeline`, `dataframe_to_snowflake` |
| 27 | [Agent outputs feeding other pipelines](dcc_agent_outputs_feeding_pipelines.md) | `database_query`, `litellm_batch_completion`, `pandas_dataframe_check`, `dataframe_to_snowflake`, `enriched_dbt_project`, `html_dashboard` |
| 28 | [Checks that block downstream agents](dcc_blocking_checks.md) | `database_query`, `enhanced_data_quality_checks`, `litellm_batch_completion`, `cron_schedule`, `failure_alert_sensor`, `event_automation`, `python_asset` |
| 29 | [Compliance audit trail](dcc_compliance_audit_trail.md) | `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_s3`, `approval_audit_asset`, `python_asset` |
| 30 | [Scheduled and event-driven at once](dcc_scheduled_and_event_driven.md) | `snowflake_resource`, `python_callable_asset`, `asset_job`, `python_sensor`, `cron_schedule`, `failure_alert_sensor` |
| 31 | [Resume a failed run without paying twice](dcc_resume_without_paying_twice.md) | `python_asset`, `failure_alert_sensor` |

## Latency / conversation

| # | Example | Components |
|---|---|---|
| 32 | [Real-time agent reply](dcc_realtime_agent_reply.md) | `knowledge_search_server`, `anthropic_agent`, `asset_job` |
| 33 | [High-volume, per-event branching](dcc_per_event_branching.md) | `webhook_inbox_sensor`, `agentic_pipeline`, `agent_result_to_dataframe`, `filter`, `slack_message_send`, `human_approval_gate`, `filesystem_monitor`, `pagerduty_resource`, `pagerduty_incident_upsert`, `asset_job`, `python_asset` |
| 34 | [Multi-turn conversation with memory](dcc_multi_turn_chat_memory.md) | `snowflake_resource`, `sql_monitor`, `sql_transform`, `sitemap_crawler_ingestion`, `context_engineering_pipeline`, `knowledge_search_server`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `asset_job`, `cron_schedule`, `dagster_plus_run_events_ingestion`, `summarize` |

## Checkpoint gate

| # | Example | Components |
|---|---|---|
| 35 | [Verified metric answer](dcc_verified_metric_answer.md) | `database_query`, `mcp_server_resource`, `checkpoint`, `agentic_pipeline`, `agent_result_to_dataframe`, `filter`, `dataframe_to_snowflake`, `failure_alert_sensor` |
| 36 | [Hallucination trap](dcc_hallucination_trap.md) | `context_sql_tool_server`, `checkpoint`, `agentic_pipeline`, `python_asset`, `event_automation` |
| 37 | [Weekly exec brief with verified numbers only](dcc_weekly_exec_brief_verified.md) | `database_query`, `checkpoint`, `agentic_pipeline`, `hitl_site_gate`, `static_site`, `static_site_publish`, `agent_result_to_dataframe`, `filter`, `smtp_send_asset`, `asset_job`, `asset_to_job_trigger_sensor`, `cron_schedule`, `failure_alert_sensor` |
| 38 | [KPI pack that blocks until all numbers pass](dcc_kpi_pack_blocking.md) | `document_corpus`, `context_sql_tool_server`, `agentic_pipeline`, `checkpoint`, `python_asset` |
| 39 | [Stale context rejection](dcc_stale_context_rejection.md) | `checkpoint`, `litellm_agent` |
| 40 | [Custom judge verifiers with a cost off-switch](dcc_judge_verifiers_off_switch.md) | `database_query`, `context_sql_tool_server`, `agentic_pipeline`, `checkpoint`, `python_asset` |
| 41 | [Slack data bot that only posts verified answers](dcc_slack_verified_data_bot.md) | `slack_ingestion`, `dataframe_to_snowflake`, `cron_schedule`, `slack_agent_request_sensor`, `slack_chat_tools`, `context_sql_tool_server`, `checkpoint`, `anthropic_agent`, `slack_reply`, `failed_run_agent_sensor`, `slack_approval_gate` |
| 42 | [Acceptance rate as a data product](dcc_acceptance_rate_data_product.md) | `file_lister`, `dataframe_from_file_list`, `pandas_pipeline`, `snowflake_resource`, `dataframe_to_snowflake`, `metric_threshold_alert`, `cron_schedule` |
| 43 | [Durable agent with a parked approval and a gate](dcc_durable_agent_parked_gate.md) | `external_snowflake_table`, `durable_openai_agent`, `slack_approval_gate`, `agent_review_queue`, `checkpoint` |

## Context receipts

| # | Example | Components |
|---|---|---|
| 44 | [Closed learning loop for a support bot](dcc_closed_learning_loop.md) | `snowflake_resource`, `context_receipt_store`, `context_engineering_pipeline`, `database_query`, `rag_pipeline`, `` |
| 45 | [Quarantine bad chunks automatically](dcc_quarantine_bad_chunks.md) | `sitemap_crawler_ingestion`, `context_receipt_store`, `context_engineering_pipeline`, `filter`, `select_columns`, `slack_message_send`, `cron_schedule` |
| 46 | [Slack bot that learns from reactions](dcc_slack_bot_learns_reactions.md) | `sitemap_crawler_ingestion`, `context_engineering_pipeline`, `context_receipt_store`, `knowledge_search_server`, `slack_chat_tools`, `anthropic_agent`, `slack_agent_request_sensor`, `slack_reply`, `database_query`, `html_dashboard`, `knowledge_base_eval`, `cron_schedule` |
| 47 | [Learn from real customer outcomes, not just thumbs](dcc_learn_from_csat.md) | `context_receipt_store`, `receipt_outcome_ingestion`, `database_query` |
| 48 | [Stale-read detection and automatic rebuild](dcc_stale_read_rebuild.md) | `snowflake_resource`, `cloud_documents`, `dataframe_to_snowflake`, `context_engineering_pipeline`, `context_receipt_store`, `inline_dataframe`, `rag_pipeline`, `python_asset` |
| 49 | [Receipts in the warehouse for analytics](dcc_receipts_warehouse_analytics.md) | `context_receipt_store`, `context_receipt_sync`, `sql_url_resource`, `freshness_check`, `enriched_dbt_project`, `failure_alert_sensor` |
| 50 | [A/B test two context recipes](dcc_ab_test_context_recipes.md) | `sitemap_crawler_ingestion`, `context_engineering_pipeline`, `context_receipt_store`, `knowledge_search_server`, `slack_chat_tools`, `python_asset`, `conditional_asset`, `anthropic_agent`, `slack_agent_request_sensor`, `slack_reply`, `context_receipt_sync`, `sql_transform`, `slack_approval_gate` |
| 51 | [Audit what an agent knew](dcc_audit_what_agent_knew.md) | `context_receipt_store`, `sql_transform` |
| 52 | [Receipts plus checkpoint: the trust layer](dcc_receipts_plus_checkpoint.md) | `snowflake_resource`, `context_receipt_store`, `context_engineering_pipeline`, `knowledge_search_server`, `checkpoint`, `agentic_pipeline`, `file_lister`, `dataframe_from_file_list`, `dataframe_to_table`, `receipt_outcome_ingestion`, `database_query`, `slack_message_send`, `cron_schedule` |
