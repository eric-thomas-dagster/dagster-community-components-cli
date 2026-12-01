# Durable OpenAI Agent — retry-safe replay journal

Runs a real [`openai-agents` SDK](https://openai.github.io/openai-agents-python/) agent (`agents.Agent` / `agents.Runner` — the actual Agents SDK, not the raw `openai` client `openai_agent`/`litellm_agent` use) wrapped in a retry-safe replay journal, so a Dagster `retry_policy` retry after a mid-run crash doesn't re-bill LLM calls that already completed.

Two related demos, split out on their own:

- [Human-in-the-loop tool-approval park/resume](durable_openai_agent_hitl.md) — approvable by an **unmodified** `slack_approval_gate` / `teams_approval_gate` instance, zero code changes to either gate.
- [The same replay journal, `StateStoreResource`-backed](durable_openai_agent_state_store.md) — the portable backend for a distributed executor with no shared local disk.

```
oncall_notifier_agent
       │
       ├─ turn 1: LLM decides to call send_notification(message=...)    [journaled]
       ├─ send_notification FAILS (simulated transient error, by design)
       ├─ Dagster retry_policy retries the step -- a FRESH subprocess
       ├─ turn 1 REPLAYS from the journal -- no new OpenAI API call
       ├─ send_notification is called again (it was never journaled -- it failed) -- succeeds
       └─ turn 2: LLM reports success                                   [real API call]
```

## Run

```bash
export OPENAI_API_KEY=sk-…
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_durable_openai_agent_demo.sh | bash
```

The script:

1. Scaffolds a Dagster project and installs `durable_openai_agent` via `dagster-component add`.
2. Writes a local function tool with a real, observable side effect (an append-only log file under `data/`) — `send_notification`, which fails on its first call, then succeeds.
3. Wires one `defs.yaml` — `oncall_notifier_agent`, with `retry_policy_max_retries: 1`.
4. Materializes `oncall_notifier_agent`, forcing the real retry, and prints the `journal_model_replays` metadata that proves the already-decided LLM turn wasn't re-billed.

Cost: a few cents at most — `gpt-4o-mini`, `max_turns: 3`, two materializations (one of which forces a real retry).

## Proving the replay, not just the retry

A plain retry proves nothing on its own — anything will "work" on a second attempt if the bug was transient. The proof here is in the **metadata**, read straight off the successful materialization:

```
status: completed
turns_run: 2
journal_model_replays: 1
journal_tool_replays: 0
final_output: I sent the notification: "Alert: checkout-service p99 latency has exceeded 2 seconds."
```

`journal_model_replays: 1` — the turn where the LLM decided to call `send_notification` was served from the journal on the retry, not re-sent to OpenAI. `journal_tool_replays: 0` is also correct: the tool call itself genuinely failed on attempt 1, so it was never journaled — it ran for real (and succeeded) on the retry. The `flaky_tool_attempts.json` counter confirms the tool was invoked exactly twice; `notifications_sent.log` confirms the notification itself was only ever sent once.

## Why Dagster has no "pause" (and why that's fine)

Dagster's `RunStatus` has no `PAUSED` state, so a mid-run crash is recovered the ordinary way — a retry of the same run, a fresh subprocess. This journal exists specifically so that recovery doesn't cost you the LLM calls you already paid for and got a correct answer from.

## Two bugs this demo caught (fixed upstream, not routed around)

Live-running this component for the first time surfaced two real bugs in `durable_openai_agent` itself, both fixed in `dagster-component-templates` before this demo was written up:

1. `agents.function_tool`'s default `failure_error_function` silently swallows a raised tool exception into an in-band "An error occurred" message the model sees — it never reaches Dagster, so `retry_policy` never engages. Fixed by passing `failure_error_function=None` so the real exception propagates.
2. A replayed turn's reconstructed `ModelResponse` carried extra never-set SDK-internal fields (`async_`/`caller`/`namespace`) as explicit nulls, which the next real API call rejected with `Unknown parameter 'input[N].async_'`. Fixed with `exclude_unset=True` on the journal's serialization.

## `durable_openai_agent` vs `openai_agent`

Use `durable_openai_agent` when your agent's tools are hosted tools (web search / code interpreter / file search) and/or local function tools, you're using `retry_policy`, and you want retries to not re-bill completed turns. Use [`openai_agent`](litellm_agent.md) when you need MCP tool servers or the outcome-ledger machinery — `durable_openai_agent` doesn't replicate those; see the [`agent_family`](agent_family.md) demo for that shape.

## Teardown

```bash
rm -rf durable-openai-agent-demo
```

## See also

- [Human-in-the-loop tool-approval park/resume](durable_openai_agent_hitl.md)
- [The same replay journal, `StateStoreResource`-backed](durable_openai_agent_state_store.md)
- [Agent family (3 shapes of MCP use)](agent_family.md) — `openai_agent`'s MCP tool loop
- [LiteLLM Agent with MCP](litellm_agent.md) — multi-vendor agent + Dagster+ MCP example
- The component README at the registry UI: [durable_openai_agent](https://dagster-component-ui.vercel.app/c/durable_openai_agent)
