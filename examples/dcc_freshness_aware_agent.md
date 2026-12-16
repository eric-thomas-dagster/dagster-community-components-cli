# Freshness-aware agent: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Hard (prompt 19 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_freshness_aware_agent_demo.sh`](./setup_dcc_freshness_aware_agent_demo.sh)  
**Components:** `dagster_instance_tools`, `dagster_workflow_tools`, `mcp_toolbox_server`, `agentic_pipeline`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build an agent asset that answers account questions using the customer_360 asset. Before answering, it must check customer_360's last materialization time. If older than 6 hours, trigger a refresh of customer_360 and its upstream assets, wait for completion, then answer. If the refresh fails, answer with a clear note that the data may be stale and include the last refresh time. Record which version of customer_360 each answer used.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- What are the asset keys of customer_360 and every upstream asset the refresh must rebuild? → **customer_360 plus its direct upstreams, which you must list**
- What is the Snowflake table (database.schema.table) behind customer_360, and which column identifies an account? → **ANALYTICS.PUBLIC.CUSTOMER_360, account_id**
- How do account questions reach the agent? → **Run tag / Launchpad**
- Which Slack channel ID gets the refresh-failure and stale-answer alerts? → **none (alerts skipped)**
- What is the Python module of your code location (the one that defines customer_360)? → **my_project.definitions**

## What the agent built

One `agentic_pipeline` (`c360_answer`) does it all. It checks customer_360's last materialization, refreshes customer_360 and its upstreams through a scoped write tool if it is over 6 hours old, and then answers from Snowflake. If the refresh fails, the answer says the data may be stale and gives the last refresh time. Every answer asset carries the customer_360 version it used. The scaffold script is untested. A few tool and field names below come from partial docs, so run the authoring tools' `validate_pipeline` once before the first launch.

| Component | Why |
|---|---|
| `dagster_instance_tools` | Read-only asset_status tool, so the agent can check customer_360's last materialization and version. |
| `dagster_workflow_tools` | Write tool that lets the agent materialize only customer_360 and its upstreams. Each call is a synchronous run, so the agent waits for completion. |
| `mcp_toolbox_server` | Gives the agent one parameterized Snowflake lookup on ANALYTICS.PUBLIC.CUSTOMER_360 by account_id, with no free-form SQL. |
| `agentic_pipeline` | One YAML has parse, freshness guard, status, answer and version record steps. Each step is an asset with prompt version, model, tokens and cost metadata. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- customer_360's upstream keys (stg_accounts, stg_orders, stg_support_tickets, stg_product_usage) are placeholders. Replace them in `allow_assets` and in the guard prompt with your real direct upstreams. Every key in `allow_assets` must exist in my_project.definitions.
- Questions arrive via the run tag `question_input`, a JSON string with account_id and question. This was the Run tag / Launchpad choice.
- Alerts were skipped, so there is no Slack component. A refresh failure shows up as data_state=refresh_failed on the `status` and `record` assets, and the answer text carries the stale-data note.
- I couldn't confirm several names, so run `validate_pipeline` (agentic_pipeline_authoring_tools) first. They are the `asset_status` argument names, `max_iterations` and `allowed_tools` on tool_use_loop, and the Toolbox Snowflake `tools.yaml` syntax. The guard also assumes asset_status returns a current-time or age value. If it doesn't, add a small time tool.
- The 6-hour rule is enforced by the agent's prompt, not in code. Prompt version, model, tokens and cost are emitted per step by the pipeline itself (`agentic_prompt_version`, `agentic_step_tokens`, `agentic_step_cost_usd`). Register those keys as Insights custom metrics if you want them aggregated.
- The "which version each answer used" requirement is met by the `record` asset (customer_360_version, last_refresh_time, data_state). Each materialization stays in Dagster's event log, so it is queryable per run.
- `per_step_ops: true` gives per-step retry and run visibility, but lineage is flat in that mode. The workflow tool's allow-list and the pipeline budget policy bound what the agent can refresh and spend. Nothing here needs a local file or a shared DuckDB, so it is Serverless-safe.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_freshness_aware_agent_demo.sh -o setup_dcc_freshness_aware_agent_demo.sh
bash setup_dcc_freshness_aware_agent_demo.sh            # or: bash setup_dcc_freshness_aware_agent_demo.sh my_project_name
cd freshness_aware_agent && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Dagster Instance Tools** (`dagster_instance_tools`)

```yaml
type: dagster_community_components.DagsterInstanceToolsComponent
attributes:
  resource_key: dagster_instance_tools
  allow: [asset_status]
  definitions_module: my_project.definitions
  mcp_server_resource_key: instance_tools_mcp
```

**Dagster Workflow Tools** (`dagster_workflow_tools`)

```yaml
type: dagster_community_components.DagsterWorkflowToolsComponent
attributes:
  resource_key: dagster_workflow_tools
  definitions_module: my_project.definitions
  allow: [materialize_assets]
  allow_assets:
    - customer_360
    - stg_accounts
    - stg_orders
    - stg_support_tickets
    - stg_product_usage
  default_tags: {triggered_by: c360-answer-agent}
  mcp_server_resource_key: workflow_tools_mcp
```

**MCP Toolbox Server** (`mcp_toolbox_server`)

```yaml
type: dagster_community_components.McpToolboxServerComponent
attributes:
  resource_key: snowflake_toolbox
  tools_file: src/my_project/tools/snowflake_tools.yaml
  env_from:
    SNOWFLAKE_ACCOUNT: SNOWFLAKE_ACCOUNT
    SNOWFLAKE_USER: SNOWFLAKE_USER
    SNOWFLAKE_PASSWORD: SNOWFLAKE_PASSWORD
    SNOWFLAKE_WAREHOUSE: SNOWFLAKE_WAREHOUSE
    SNOWFLAKE_ROLE: SNOWFLAKE_ROLE
  instructions: Only call get_account_360. Never run free-form SQL.
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: c360
  group_name: customer_360_agent
  per_step_ops: true
  run_input_tag: question_input     # launch with tag question_input='{"account_id":"A123","question":"..."}'
  source: {kind: literal, text: "{input}"}
  policy:
    tools: {max_calls_per_run: 15}
    budget: {max_cost_usd: 0.50, max_llm_calls: 30, max_seconds: 900}
  steps:
    - id: parse
      op: extract
      version: v1
      model: anthropic/claude-haiku-5-5
      max_tokens: 4000
      prompt_template: "Extract account_id and question from this JSON request: {text}"
      output_schema:
        type: object
        properties:
          account_id: {type: string}
          question: {type: string}
        required: [account_id, question]
    - id: guard
      op: tool_use_loop
      version: v1
      model: anthropic/claude-sonnet-5-5
      max_tokens: 4000
      max_iterations: 8
      mcp_servers:
        - {server_resource_key: instance_tools_mcp}
        - {server_resource_key: workflow_tools_mcp}
      allowed_tools:
        - instance_tools_mcp__asset_status
        - workflow_tools_mcp__materialize_assets
      system_prompt: |
        You guard data freshness for asset customer_360. Rules:
        1. Call asset_status for customer_360. Work out its age in hours from the last materialization time.
        2. Age <= 6h: do nothing else.
        3. Age > 6h or never materialized: call materialize_assets ONCE with keys
           [customer_360, stg_accounts, stg_orders, stg_support_tickets, stg_product_usage]. It blocks until done.
        4. If that call reports any failure, do NOT retry. Re-check asset_status and report refresh_failed.
        5. Finish by stating: STATE (fresh|refreshed|refresh_failed), the last successful materialization time (ISO),
           the customer_360 version (materialization id / run id / data version from asset_status), age_hours_before.
      prompt_template: "Run the freshness guard now. Request context: {text}"
      inputs:
        text: {from: parse}
    - id: status
      op: extract
      version: v1
      model: anthropic/claude-haiku-5-5
      max_tokens: 4000
      prompt_template: "Extract the freshness result from: {text}"
      source: guard
      output_schema:
        type: object
        properties:
          state: {type: string, enum: [fresh, refreshed, refresh_failed]}
          last_materialization_time: {type: string}
          customer_360_version: {type: string}
          age_hours_before: {type: number}
        required: [state, last_materialization_time, customer_360_version]
    - id: answer
      op: tool_use_loop
      version: v1
      model: anthropic/claude-sonnet-5-5
      max_tokens: 4000
      max_iterations: 6
      mcp_servers:
        - {server_resource_key: snowflake_toolbox}
      allowed_tools: [snowflake_toolbox__get_account_360]
      system_prompt: |
        Answer account questions using ONLY get_account_360 results for the given account_id.
        If freshness state is refresh_failed, open the answer with a clear note that the data may be stale
        and state the last refresh time. Never invent values; say so if a field is missing.
        End with: 'Data: customer_360 version <version>, refreshed <time>'.
      prompt_template: |
        account_id: {account}
        question: {question}
        freshness state: {state}
        last refresh time: {refresh_time}
        customer_360 version: {version}
      inputs:
        account: {from: parse}
        question: {from: parse}
        state: {from: status}
        refresh_time: {from: status}
        version: {from: status}
    - id: record
      op: extract
      version: v1
      model: anthropic/claude-haiku-5-5
      max_tokens: 4000
      prompt_template: "Return the answer text unchanged plus provenance. Answer: {text}  Status: {status}"
      source: answer
      inputs:
        status: {from: status}
      output_schema:
        type: object
        properties:
          answer: {type: string}
          customer_360_version: {type: string}
          last_refresh_time: {type: string}
          data_state: {type: string, enum: [fresh, refreshed, refresh_failed]}
        required: [answer, customer_360_version, last_refresh_time, data_state]
  outputs:
    assets: [guard, status, answer, record]
```

</details>

## How it was tested

- Agent time: 171s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 86s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
