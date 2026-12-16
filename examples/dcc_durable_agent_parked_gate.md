# Durable agent with a parked approval and a gate: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Checkpoint gate (prompt 43 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_durable_agent_parked_gate_demo.sh`](./setup_dcc_durable_agent_parked_gate_demo.sh)  
**Components:** `external_snowflake_table`, `durable_openai_agent`, `slack_approval_gate`, `agent_review_queue`, `checkpoint`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Combine the durable OpenAI agent component, the agent review queue, and the checkpoint gate. The agent researches a pricing question that needs both a metric answer and a policy decision. The metric part goes through checkpoint; the policy recommendation parks for human approval. If the run stops while parked, it must resume from its saved state without redoing completed tool calls. The final answer is accepted only when the metric artifact passed and the approval was granted.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Slack channel ID for approvals (e.g. C0123ABCDEF)?
- Slack user IDs allowed to approve the policy recommendation?
- S3 bucket/prefix for the approval dir, RunState checkpoints and checkpoint ledger? → **s3://my-bucket/pricing-agent**
- Which Snowflake metric(s) and definition source back the pricing answer (e.g. metric name `net_revenue_per_unit`, SQL or context repo)?

## What the agent built

Scaffold: a `durable_openai_agent` researches the pricing question and parks the policy tool for Slack approval. A `checkpoint` blocking gate requires a passing metric artifact, and an `agent_review_queue` tracks parked approvals. You left the Slack channel, approvers and metric blank, so the YAML uses clearly named sample values you must replace (see assumptions). Resume reads the RunState saved in S3 and replays the journal of completed tool calls instead of re-running them.

| Component | Why |
|---|---|
| `external_snowflake_table` | Declares the Snowflake metrics table as the checkpoint's lineage upstream, so the gate and the agent show real warehouse lineage. |
| `durable_openai_agent` | Runs the agent with a retry-safe replay journal. The policy tool needs approval, so the run parks and later resumes from the saved RunState without redoing completed calls. |
| `slack_approval_gate` | Posts each parked policy recommendation to Slack. Allowlisted approvers react, and the decision is written back to the same approval_dir the agent reads on resume. |
| `agent_review_queue` | Read-only DataFrame of pending reviews with an overdue check, so parked approvals can't be forgotten. |
| `checkpoint` | Blocking gate: the agent run is accepted only if an artifact citing the metric passed the deterministic checks, including reproducing the numbers in Snowflake. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- SAMPLE VALUES TO REPLACE (you left these blank): Slack channel ID `C0123ABCDEF`, approver user ID `U0123ABCDEF`, Snowflake account `myorg-us-east-1`, and the metric `net_revenue_per_unit` with its table ANALYTICS.METRICS.PRICING_METRICS (columns metric_name, value).
- You must add `pricing_tools.py` (the module the agent's `tools:` entries point at) with three functions: `get_pricing_metric` (Snowflake read), `submit_metric_artifact` (writes the artifact to the checkpoint ledger at s3://my-bucket/pricing-agent/ledger), and `propose_price_policy` (the side-effecting action). The durable agent has no MCP field, so checkpoint's own `submit_artifact` can't be called directly.
- Accepted means both conditions hold. The checkpoint's blocking check needs a passing metric artifact, and the policy tool only runs after Slack approval; a rejection or timeout resumes the run with the tool rejected. The parked first run only has to succeed.
- LLM logging gap: prompt version and model are set as asset tags. Token counts are in the agent's output value, but the component writes no cost metadata. Add `budget_asset` or a small wrapper if you need cost as metadata. I added no judge verifier, so the checkpoint makes no LLM calls of its own.
- Secrets are env vars: OPENAI_API_KEY, SLACK_BOT_TOKEN, SNOWFLAKE_SQLALCHEMY_URL, plus AWS credentials for S3. The S3 prefix is `s3://my-bucket/pricing-agent`; the approval dir, RunState checkpoints and ledger share it.
- Slack alerts come from the approval post itself (reactions-polling, no public webhook). The review queue refreshes every 5 minutes, and the replay journal is in /tmp because a retry of the same run keeps its disk.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_durable_agent_parked_gate_demo.sh -o setup_dcc_durable_agent_parked_gate_demo.sh
bash setup_dcc_durable_agent_parked_gate_demo.sh            # or: bash setup_dcc_durable_agent_parked_gate_demo.sh my_project_name
cd durable_agent_parked_gate && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `OPENAI_API_KEY` | Durable OpenAI Agent | yes |
| `SLACK_BOT_TOKEN` | Slack Approval Gate | yes |
| `SNOWFLAKE_SQLALCHEMY_URL` | Checkpoint | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**External Snowflake Table** (`external_snowflake_table`)

```yaml
type: dagster_community_components.ExternalSnowflakeTableAsset
attributes:
  asset_key: pricing_metrics_table
  account: myorg-us-east-1
  database: ANALYTICS
  schema_name: METRICS
  table_name: PRICING_METRICS
  group_name: pricing_agent
```

**Durable OpenAI Agent** (`durable_openai_agent`)

```yaml
type: dagster_community_components.DurableOpenAIAgentComponent
attributes:
  asset_name: pricing_agent
  group_name: pricing_agent
  model: gpt-4o
  api_key_env_var: OPENAI_API_KEY
  max_turns: 8
  deps: [pricing_metrics_table]
  asset_tags:
    prompt_version: pricing-v1
    model: gpt-4o
  instructions: |
    You are a pricing analyst. Answer in two parts.
    1) Metric: call get_pricing_metric, then submit_metric_artifact with the numbers you cite.
    2) Policy: call propose_price_policy (requires human approval).
    Final answer: state the metric result. Say POLICY_APPROVED only if propose_price_policy returned executed; if it was rejected say POLICY_REJECTED.
    Never state a number you did not get from a tool.
  prompt: "Should we raise the list price of the Pro plan by 8%? Give the current net_revenue_per_unit and a policy recommendation."
  tools:
    - "pricing_tools:get_pricing_metric"
    - "pricing_tools:submit_metric_artifact"
    - "pricing_tools:propose_price_policy"
  tools_requiring_approval:
    - "pricing_tools:propose_price_policy"
  approval_dir: s3://my-bucket/pricing-agent/approvals
  park_expires_hours: 24
  on_approval_timeout: reject
  max_resumes: 3
  approval_poll_interval_seconds: 30
  journal_dir: /tmp/pricing_agent_journal
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 5
  retry_policy_backoff: exponential
```

**Slack Approval Gate** (`slack_approval_gate`)

```yaml
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: pricing_policy_gate
  group_name: pricing_agent
  target: agentic_pipeline
  approval_dir: s3://my-bucket/pricing-agent/approvals
  slack_channel: C0123ABCDEF
  slack_bot_token_env_var: SLACK_BOT_TOKEN
  approver_allowlist: [U0123ABCDEF]
  required_approvers: 1
  timeout_hours: 24
  on_timeout: reject
  poll_interval_seconds: 30
```

**Agent Review Queue** (`agent_review_queue`)

```yaml
type: dagster_community_components.AgentReviewQueueComponent
attributes:
  asset_name: pricing_review_queue
  group_name: pricing_agent
  approval_dirs:
    - s3://my-bucket/pricing-agent/approvals
  overdue_after_minutes: 120
  overdue_severity: ERROR
  cron_schedule: "*/5 * * * *"
```

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: pricing_answer
  group_name: pricing_agent
  upstream_asset_key: pricing_metrics_table
  gated_asset_keys: [pricing_agent]
  gate_mode_overrides:
    pricing_agent: always_require_artifact
  ledger: s3://my-bucket/pricing-agent/ledger
  metric_definitions:
    net_revenue_per_unit: "ANALYTICS.METRICS.PRICING_METRICS.net_revenue_per_unit"
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "SELECT value FROM ANALYTICS.METRICS.PRICING_METRICS WHERE metric_name = '{metric}'"
  sensor_minimum_interval_seconds: 30
```

</details>

## How it was tested

- Agent time: 69s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 76s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
