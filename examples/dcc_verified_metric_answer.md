# Verified metric answer: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Checkpoint gate (prompt 35 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_verified_metric_answer_demo.sh`](./setup_dcc_verified_metric_answer_demo.sh)  
**Components:** `database_query`, `mcp_server_resource`, `checkpoint`, `agentic_pipeline`, `agent_result_to_dataframe`, `filter`, `dataframe_to_snowflake`, `failure_alert_sensor`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build a data-answering agent that takes questions from Snowflake table analytics.questions, such as "What was net revenue retention for Q3 2026?". The agent must compute numbers from the canonical metric definitions in our dbt semantic layer, not write its own SQL for defined metrics. Wire in the checkpoint component so every answer is submitted as an artifact through submit_artifact, and the agent's answer asset is only marked accepted when the artifact passes. Store accepted answers in analytics.answers_accepted and rejected ones with the failing check in analytics.answers_rejected.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Which dbt semantic layer do you use? → **dbt Cloud Semantic Layer**
- What S3 URL should the artifact ledger use (e.g. s3://my-bucket/checkpoints)?
- How should the checkpoint reproduce a cited number? Give a Snowflake table or view that exposes the dbt metric values, e.g. analytics.metric_values(metric_name, period, value). → **analytics.metric_values filtered by metric name and period**
- What is the exact column layout of analytics.questions (id column, question text, a status or answered flag)?
- Which Slack channel ID gets rejected-answer and failed-check alerts?
- Which LLM should the agent use? → **Anthropic claude-sonnet-5-5**

## What the agent built

The full scaffold is below. Snowflake questions feed an Anthropic tool-use agent that can only call dbt Semantic Layer metric tools and `submit_artifact`. The checkpoint re-verifies every artifact and blocks the answer asset unless one passes. The verdict then splits into `analytics.answers_accepted` and `analytics.answers_rejected` (with the failing checks), and a Slack alert fires when the gate fails.

| Component | Why |
|---|---|
| `database_query` | Pulls the next unanswered question from analytics.questions, one question per run. |
| `mcp_server_resource` | Registers the dbt Semantic Layer MCP server so the agent gets metric tools, not raw SQL. |
| `checkpoint` | Exposes submit_artifact, re-verifies each artifact, and blocks the agent's answer asset unless an artifact passed. |
| `agentic_pipeline` | Runs the tool-use loop over dbt metric tools and submit_artifact, then extracts a structured verdict. Cost, tokens and model land as step metadata. |
| `agent_result_to_dataframe` | Turns the extracted verdict dict into a DataFrame the Snowflake sinks can write. |
| `filter` | Keeps only checkpoint-accepted answers for analytics.answers_accepted. |
| `dataframe_to_snowflake` | Appends accepted answers to analytics.answers_accepted. |
| `failure_alert_sensor` | Posts to Slack when the agent asset fails or the blocking checkpoint gate rejects a run. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: the S3 ledger URL (`s3://REPLACE-ME-bucket/checkpoints`), the Slack channel ID (`C0123ABCDEF`) and the analytics.questions columns (I assumed `question_id`, `question_text`). You left all three blank. The S3 ledger needs the usual AWS credential env vars.
- Env vars: SNOWFLAKE_URL (a SQLAlchemy `snowflake://` URL), SNOWFLAKE_ACCOUNT/USER/PASSWORD (for the sinks), ANTHROPIC_API_KEY, SLACK_BOT_TOKEN. dbt-mcp reads its own DBT_HOST, DBT_TOKEN and DBT_PROD_ENV_ID from the process environment (dbt Cloud Semantic Layer). Check that the stdio child inherits them. The `env:` block holds only non-secret flags, and SQL and CLI tools are disabled so the agent can't write its own metric SQL.
- numbers_reproduce re-queries analytics.metric_values by metric_name and period. The agent is told to put `period` in `group_by_filters`. `context_sha_source` and `metric_definitions` are left unset (those checks pass trivially). Add them if you want definition and context-commit pinning.
- I assumed the `source: {kind: upstream_asset, asset_key: ...}` fields and the `tool_use_loop`/`extract` step fields. Run `dg check defs`, or use agentic_pipeline_authoring_tools `validate_pipeline`, before the first run. The checkpoint's run_id has to reach submit_artifact through MCP request meta, so confirm in a test run that the gate check sees the artifact.
- Authoritative accept/reject is the Checkpoint gate and the `answer_accepted` asset. The accepted/rejected tables use the verdict the agent extracts from submit_artifact's returned JSON. LLM metadata is automatic: agentic_pipeline step assets record model, tokens, cost and latency, and the asset code_version stands in for the prompt version. No human approval step is added, since nothing needs manual sign-off. If you want one for rejected answers, add human_approval_gate.
- One question is processed per run (LIMIT 1), and no schedule is included. Add a cron_schedule or run it on demand. The checkpoint's own sensor materializes artifacts. Table names are written as `analytics.answers_*`. Make sure the connection's default schema or role can write them. dbt model and freshness checks belong to your dbt project (dagster-dbt), not this scaffold.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_verified_metric_answer_demo.sh -o setup_dcc_verified_metric_answer_demo.sh
bash setup_dcc_verified_metric_answer_demo.sh            # or: bash setup_dcc_verified_metric_answer_demo.sh my_project_name
cd verified_metric_answer && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_URL` | Database Query | yes |
| `ANTHROPIC_API_KEY` | Checkpoint | yes |
| `SLACK_BOT_TOKEN` | Failure Alert Sensor | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: analytics_questions
  database_url_env_var: SNOWFLAKE_URL
  query: |
    SELECT question_id, question_text
    FROM analytics.questions
    WHERE question_id NOT IN (SELECT question_id FROM analytics.answers_accepted)
      AND question_id NOT IN (SELECT question_id FROM analytics.answers_rejected)
    ORDER BY question_id
    LIMIT 1
  group_name: data_answering_agent
```

**MCP Server Resource** (`mcp_server_resource`)

```yaml
type: dagster_community_components.MCPServerResourceComponent
attributes:
  resource_key: dbt_semantic_layer
  name: dbt
  type: stdio
  command: [uvx, dbt-mcp]
  env:
    DISABLE_SQL: "true"
    DISABLE_DBT_CLI: "true"
  instructions: Use only the semantic layer tools (list_metrics, get_dimensions, query_metrics). Never write SQL for a metric that is defined here.
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: answer
  upstream_asset_key: analytics_questions
  gated_asset_keys: [qa_answer]
  gate_mode_overrides:
    qa_answer: always_require_artifact
  ledger: s3://REPLACE-ME-bucket/checkpoints
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_URL
    sql: "SELECT value FROM analytics.metric_values WHERE metric_name = '{metric}' AND period = '{period}'"
  judge_verifiers:
    - name: answer_grounded_in_question
      criterion: The answer directly addresses the question asked and states only numbers returned by the dbt Semantic Layer.
      minimum_score: 0.7
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      severity: warning
  mcp_server_resource_key: checkpoint_tools
  group_name: data_answering_agent
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: qa
  group_name: data_answering_agent
  source:
    kind: upstream_asset
    asset_key: analytics_questions
  steps:
    - id: answer
      op: tool_use_loop
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_tokens: 4000
      mcp_servers:
        - server_resource_key: dbt_semantic_layer
        - server_resource_key: checkpoint_tools
      system_prompt: |
        You answer one business question. Rules:
        - Compute every number with the dbt Semantic Layer metric tools. Never write SQL for a defined metric.
        - If no metric defines it, say so and set no_definition_reason; state no numbers.
        - Finish by calling submit_artifact with question, answer, metric, definition_from, numbers_cited, context_commit, and group_by_filters containing period (e.g. 2026-Q3).
        - If submit_artifact rejects, read the feedback, fix and resubmit at most twice.
        - Report the final submit_artifact result verbatim: accepted, artifact_id, failing checks.
      prompt_template: "Question {question_id}: {text}"
    - id: result
      op: extract
      source: answer
      strict: false
      max_tokens: 4000
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      output_schema:
        type: object
        properties:
          question_id: {type: string}
          question_text: {type: string}
          answer: {type: string}
          artifact_id: {type: string}
          verdict: {type: string, enum: [accepted, rejected]}
          failing_checks: {type: string}
  outputs:
    assets: [answer, result]
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: answer_verdicts
  upstream_asset_key: qa_result
  mode: extract
  on_parse_error: keep_raw
  group_name: data_answering_agent
```

**Filter** (`filter`)

```yaml
type: dagster_community_components.FilterComponent
attributes:
  asset_name: answers_accepted_rows
  upstream_asset_key: answer_verdicts
  condition: 'verdict == "accepted"'
  strict: true
  group_name: data_answering_agent
```

**Filter** (`filter`)

```yaml
type: dagster_community_components.FilterComponent
attributes:
  asset_name: answers_rejected_rows
  upstream_asset_key: answer_verdicts
  condition: 'verdict != "accepted"'
  strict: true
  group_name: data_answering_agent
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: write_answers_accepted
  upstream_asset_key: answers_accepted_rows
  table: analytics.answers_accepted
  if_exists: append
  merge_schema: true
  group_name: data_answering_agent
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: write_answers_rejected
  upstream_asset_key: answers_rejected_rows
  table: analytics.answers_rejected
  if_exists: append
  merge_schema: true
  group_name: data_answering_agent
```

**Failure Alert Sensor** (`failure_alert_sensor`)

```yaml
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: notify_answer_agent_failures
  assets: [qa_answer, qa_result]
  checks: ["qa_answer:answer_checkpoint_gate"]
  label: Data-answering agent
  notify_on_recovery: true
  slack:
    bot_token_env_var: SLACK_BOT_TOKEN
    channel: C0123ABCDEF
```

</details>

## How it was tested

- Agent time: 97s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 95s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
