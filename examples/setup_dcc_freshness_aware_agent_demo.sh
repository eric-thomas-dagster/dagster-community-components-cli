#!/usr/bin/env bash
# Example "dcc_freshness_aware_agent" from dagster-community-components-cli/examples/dcc_freshness_aware_agent.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build an agent asset that answers account questions using the customer_360 asset. Before
# answering, it must check customer_360's last materialization time. If older than 6 hours,
# trigger a refresh of customer_360 and its upstream assets, wait for completion, then answer. If
# the refresh fails, answer with a clear note that the data may be stale and include the last
# refresh time. Record which version of customer_360 each answer used.
#
# One `agentic_pipeline` (`c360_answer`) does it all. It checks customer_360's last
# materialization, refreshes customer_360 and its upstreams through a scoped write tool if it is
# over 6 hours old, and then answers from Snowflake. If the refresh fails, the answer says the
# data may be stale and gives the last refresh time. Every answer asset carries the customer_360
# version it used. The scaffold script is untested. A few tool and field names below come from
# partial docs, so run the authoring tools' `validate_pipeline` once before the first launch.
#
# Before the first run, check these assumptions:
# - customer_360's upstream keys (stg_accounts, stg_orders, stg_support_tickets,
# stg_product_usage) are placeholders. Replace them in `allow_assets` and in the guard prompt with
# your real direct upstreams. Every key in `allow_assets` must exist in my_project.definitions.
# - Questions arrive via the run tag `question_input`, a JSON string with account_id and question.
# This was the Run tag / Launchpad choice.
# - Alerts were skipped, so there is no Slack component. A refresh failure shows up as
# data_state=refresh_failed on the `status` and `record` assets, and the answer text carries the
# stale-data note.
# - I couldn't confirm several names, so run `validate_pipeline`
# (agentic_pipeline_authoring_tools) first. They are the `asset_status` argument names,
# `max_iterations` and `allowed_tools` on tool_use_loop, and the Toolbox Snowflake `tools.yaml`
# syntax. The guard also assumes asset_status returns a current-time or age value. If it doesn't,
# add a small time tool.
# - The 6-hour rule is enforced by the agent's prompt, not in code. Prompt version, model, tokens
# and cost are emitted per step by the pipeline itself (`agentic_prompt_version`,
# `agentic_step_tokens`, `agentic_step_cost_usd`). Register those keys as Insights custom metrics
# if you want them aggregated.
# - The "which version each answer used" requirement is met by the `record` asset
# (customer_360_version, last_refresh_time, data_state). Each materialization stays in Dagster's
# event log, so it is queryable per run.
# - `per_step_ops: true` gives per-step retry and run visibility, but lineage is flat in that
# mode. The workflow tool's allow-list and the pipeline budget policy bound what the agent can
# refresh and spend. Nothing here needs a local file or a shared DuckDB, so it is Serverless-safe.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-freshness_aware_agent}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas>=1.5.0' 'pydantic' 'requests' 'sqlalchemy>=1.4'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/dagster_instance_tools"
cat > "$DEFS/dagster_instance_tools/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DagsterInstanceToolsComponent
attributes:
  resource_key: dagster_instance_tools
  allow: [asset_status]
  definitions_module: my_project.definitions
  mcp_server_resource_key: instance_tools_mcp
DCC_YAML

mkdir -p "$DEFS/dagster_workflow_tools"
cat > "$DEFS/dagster_workflow_tools/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/mcp_toolbox_server"
cat > "$DEFS/mcp_toolbox_server/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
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
DCC_YAML

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
