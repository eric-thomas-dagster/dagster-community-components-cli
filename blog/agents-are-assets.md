---
title: "Agents are assets"
date: 2026-12-16
author: Eric Thomas
description: "What an agent produces, whether a knowledge base, an answer or a decision, is data someone else relies on. Model it as a Dagster asset and it gets lineage, staleness, blocking checks, partitions, per-result cost and prompt versions, and reruns of only what a change affects. A walk through the three places agents meet Dagster: agents build the project, agents run inside it, and agents operate it."
---

# Agents are assets

**Eric Thomas · December 2026**

*This is an independent project, not an official Dagster Labs position. The components are mine, in Eric's component library, and so are the opinions.*

*Drafted by an agent (Claude) from the components, tests and live projects it describes. Eric is still editing it, so expect some tweaks.*

---

Most writing about agents is about the loop: the model, the tools, the prompt, the number of turns. That part matters, but it's not where agent projects usually go wrong in production. They go wrong after the loop, when the output becomes something other people use.

An agent that summarizes yesterday's tickets produces a table. An agent that answers a customer produces an answer that gets sent. An agent that reads invoices produces a decision someone pays on. A knowledge base that agents search is itself built by a pipeline. Each of those is a piece of data with an owner, a consumer and a shelf life.

Dagster already has a name for that: an **asset**. My argument in this post is simple. Model the agent's output as an asset, and you get the tools you'd want for it without building them yourself.

## What you get when the output is an asset

**Lineage.** The answer asset depends on the knowledge base asset, which depends on the docs it was built from. When someone asks where an answer came from, the graph shows it. When a source table breaks, you can see which agent outputs sit downstream of it.

**Staleness.** `litellm_agent` sets the asset's `code_version` to a hash of its prompt, model and configured MCP servers. Edit the prompt or swap the model and Dagster marks the asset stale, then its downstream once it's rebuilt. `agentic_pipeline` does the same per step: editing one step's prompt changes only that step's version, so only that step and what follows it go stale. (One honest gap: the hash covers the servers you configured, not the tools a server happens to expose at run time. If a server changes its tools without a config change, the version doesn't move.)

**Checks that block downstream.** An asset check can be *blocking*: if it fails, nothing downstream materializes. That's the right default for an agent output headed somewhere that matters. The `checkpoint` component uses exactly that mechanism. A data-answering agent submits its answer as an artifact, the artifact is re-verified, and if a blocking verifier fails, the `_accepted` asset after it never builds. The component doesn't implement that refusal itself; Dagster's own blocking-check behavior does. I cover the verifiers in the companion post, [Verified agent answers](https://dagster-component-ui.vercel.app/blog/verified-agent-answers).

**Partitions.** Agents are usually run over units: one ticket, one day, one customer. A partitioned asset gives each unit its own materialization, its own status and its own history. A failed ticket is retried on its own. A backfill runs a month of days without touching the ones that worked. `litellm_agent` and `agentic_pipeline` both take `partition_type` (daily, weekly, monthly, hourly, static, multi or dynamic), and the prompt can use `{partition_key}`.

**Cost and versions on every result.** Every materialization carries metadata, so every result can say what produced it and what it cost. `litellm_agent` records `llm/model`, `llm/input_tokens`, `llm/output_tokens`, `llm/cost_usd` and, when you set `prompt_version`, `llm/prompt_version`. `agentic_pipeline` records `agentic_step_cost_usd`, `agentic_step_tokens` and `agentic_prompt_version` / `agentic_prompt_hash` per step, plus run totals. With partitions, that's per ticket or per day, not a monthly bill you have to reverse-engineer.

**Reruns of only what changed.** Once each result records the prompt version that made it, a change to the prompt doesn't have to mean "rebuild everything." `stale_partition_rerun` is a sensor that reads the latest materialization of every partition, compares the recorded version with the current one, and requests reruns for just the partitions that differ:

```yaml
type: dagster_community_components.StalePartitionRerunComponent
attributes:
  sensor_name: rerun_stale_ticket_summaries
  asset_keys: [ticket_summaries]
  metadata_keys: [llm/prompt_version]
  current_value_source: env_var
  current_value_env_var: SUMMARY_PROMPT_VERSION
  materialized_within_days: 30
  max_partitions_per_tick: 50
  mode: runs
  dry_run: true
  default_status: stopped
```

It ships stopped and in dry-run mode, so the first thing it does is list what it *would* rerun. Partitions that already carry the current version are left alone.

None of this is agent-specific code. It's what Dagster does for any asset. The point is that you only get it if the agent's output is an asset and not a side effect of a script.

## The three places agents meet Dagster

Agents show up in a Dagster project in three different roles. They're easy to blur together, so I keep them apart.

### 1. Agents build it

The first role is writing the project. Eric's component library has over 1,600 components, and every one is a class you reference from a `defs.yaml`. That makes the project something an agent can assemble from parts instead of writing from scratch, and something a person can review by reading a short YAML file per step.

Two agents do this today:

- **The [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent)** on the registry site. You describe a pipeline, it asks the questions it can't answer on its own (which Slack channel, which warehouse schema), then picks components and writes the `defs.yaml` files.
- **The `dagster-community-components` skill for Claude Code** ([source](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills/dagster-community-components)). It follows the same loop on your machine, with one thing the hosted agent can't do: it runs `dg check defs` and fixes what fails before it reports back. Its rules are short: never invent a component id or field, search before concluding nothing exists, keep secrets out of YAML, and don't write a believable fake for a value only you know.

I tested the DCC agent on 71 real requests. It built 65 of them correctly on the first try. The ones it built are written up one per page, with the prompt, the components chosen and every `defs.yaml`, in the [DCC agent test prompts](https://dagster-component-ui.vercel.app/examples/dcc_agent_prompts), and you can run them yourself from the [Prompts to try](https://dagster-component-ui.vercel.app/prompts) page.

What comes out of this role is an ordinary Dagster project. Nothing in it depends on the agent that wrote it.

### 2. Agents run inside pipelines

The second role is the one this post is mostly about: the agent is a step, and its output is an asset.

`litellm_agent` is the single-agent case. One prompt, a tool-calling loop over the MCP servers you list, one final answer. This is its example, trimmed:

```yaml
type: dagster_community_components.LiteLLMAgentComponent
attributes:
  asset_name: filesystem_agent_run
  prompt: "List the three largest files in /tmp by size and return their paths."
  model: gpt-4o-mini
  api_key_env_var: OPENAI_API_KEY
  max_iterations: 10
  temperature: 0.0
  mcp_servers:
    - name: fs
      type: stdio
      command: [npx, -y, "@modelcontextprotocol/server-filesystem", /tmp]
  group_name: ai
```

The materialization shows the final answer, the number of iterations, every tool call with its arguments, and why the loop stopped. Add `partition_type: daily` and `prompt_version: v3` and each day's run is its own record with the prompt version stamped on it.

`agentic_pipeline` is the multi-step case: `source`, `steps` and `outputs` in one file, with step types like `route`, `critique_loop`, `debate`, `synthesize`, `delegate` and `tool_use_loop`. Each step you list under `outputs.assets` becomes its own asset, so the intermediate results are inspectable too:

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: research_bot
  group_name: agents
  source:
    kind: literal
    text: "Explain in 3-4 sentences how attention works in transformer language models."
  steps:
    - id: routed
      op: route
      router:
        model: gpt-4o-mini
        api_key_env_var: OPENAI_API_KEY
      specialists:
        - name: technical
          description: "Handles deep CS / ML / systems questions. Precise, formula-friendly."
          model: gpt-4o
          api_key_env_var: OPENAI_API_KEY
          system_prompt: "You are a senior ML engineer. Give concise, precise technical answers."
        - name: general
          description: "General knowledge, everyday questions, non-technical topics."
          model: gpt-4o-mini
          api_key_env_var: OPENAI_API_KEY
          system_prompt: "You are a helpful assistant. Explain clearly."
      fallback: general
    # ... critique_loop, debate and synthesize steps in the full example
  outputs:
    assets: [routed]
```

It also takes an optional `policy:` block that limits what the agent may touch: which env vars it can read, which paths and hosts, which tools and with what arguments, and a budget in cost, tokens, model calls or seconds. A budget can carry across runs with a durable ledger (`max_cost_usd_per_day`, `max_cost_usd_per_partition`). This is enforcement at the component's boundary, not an OS sandbox, and the README says so.

The library has other agent steps (`anthropic_agent`, the knowledge-base builders, `rag_pipeline`), but these two show the shape: the agent does the reasoning, and the asset around it records what happened.

### 3. Agents operate it

The third role is running the deployment. Dagster+ has an MCP server, at `https://mcp.agent.dagster.cloud/mcp/`, with tools across runs, assets, deployments, alerts, issues and metrics. An agent connected to it can find assets, check their partitions and health, launch a run, and read a failed run's logs.

You can connect it to Claude Code, which speaks the same streamable-HTTP transport. Or you can make it a tool for an agent inside the pipeline. This is the `mcp_servers` entry from the `litellm_agent` README:

```yaml
mcp_servers:
  - name: dgp
    type: http
    url: https://mcp.agent.dagster.cloud/mcp/
    headers:
      Dagster-Cloud-Organization: my-org
    headers_env:
      Authorization: DAGSTER_PLUS_BEARER    # env var holds "Bearer <token>"
```

That's what makes the three roles fit together. An agent wrote the project from components, agents run as assets inside it, and an agent with the Dagster+ MCP server can look at those same assets, see which ones are failing and read why. Because the outputs are assets, the operating agent doesn't need a separate place to look for agent results. They're in the catalog with everything else.

## Where I'd start

If you have an agent in a script or a notebook today, I wouldn't start with any of the clever parts. I'd start with three things:

1. Make its output an asset, so it has a place in the graph and a history.
2. Partition it by whatever unit it naturally runs over, so one bad ticket doesn't mean rerunning the day.
3. Set `prompt_version`, so every result says which prompt made it, and later you can rerun only the partitions an edit affects.

Checks, receipts and feedback come next, and they're the subject of the [companion post](https://dagster-component-ui.vercel.app/blog/verified-agent-answers).

## Try it

```bash
uvx create-dagster@latest project agents --uv-sync
cd agents
uv add dagster-community-components litellm mcp
uvx --from dagster-community-components-cli dagster-component info litellm_agent
```

Then put the `litellm_agent` YAML above in `src/agents/defs/filesystem_agent_run/defs.yaml`, set `OPENAI_API_KEY`, and run `uv run dg check defs`.

*Components referenced above are in the [registry](https://dagster-component-ui.vercel.app): [`litellm_agent`](https://dagster-component-ui.vercel.app/c/litellm_agent), [`agentic_pipeline`](https://dagster-component-ui.vercel.app/c/agentic_pipeline), [`checkpoint`](https://dagster-component-ui.vercel.app/c/checkpoint), [`stale_partition_rerun`](https://dagster-component-ui.vercel.app/c/stale_partition_rerun). Each page has the schema, the example YAML and the README.*
