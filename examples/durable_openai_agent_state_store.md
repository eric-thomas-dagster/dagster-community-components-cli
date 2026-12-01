# Durable OpenAI Agent — retry-safe replay journal, `StateStoreResource`-backed

The same retry-safe replay journal as the [plain-path demo](durable_openai_agent.md), but routed through a registered [`state_store_resource`](https://dagster-component-ui.vercel.app/c/state_store_resource) (`state_store_resource_key`) instead of a plain `journal_dir` path — the backend you'd actually use for a distributed executor that spins a fresh pod per retry attempt, where a local path wouldn't survive.

Related demos, split out on their own: [the plain-path version of this same journal](durable_openai_agent.md), [human-in-the-loop tool-approval park/resume](durable_openai_agent_hitl.md).

```
resilient_notifier_agent  (state_store_resource_key: durable_agent_state)
       │
       ├─ turn 1: LLM decides to call send_priority_alert(message=...)    [journaled via StateStoreResource.set]
       ├─ send_priority_alert FAILS (simulated transient error, by design)
       ├─ Dagster retry_policy retries the step -- a FRESH subprocess
       ├─ turn 1 REPLAYS via StateStoreResource.get -- no new OpenAI API call
       ├─ send_priority_alert is called again -- succeeds
       └─ turn 2: LLM reports success                                   [real API call]
```

## Run

```bash
export OPENAI_API_KEY=sk-…
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_durable_openai_agent_state_store_demo.sh | bash
```

The script:

1. Scaffolds a Dagster project and installs `durable_openai_agent` + `state_store_resource` via `dagster-component add`.
2. Writes a local function tool with a real, observable side effect (an append-only log file under `data/`) — `send_priority_alert`, which fails on its first call, then succeeds.
3. Registers a `StateStoreResourceComponent` (`data/state_store.json`) and wires one `defs.yaml` — `resilient_notifier_agent`, with `state_store_resource_key` set.
4. Materializes `resilient_notifier_agent`, forcing the real retry, and prints the `journal_model_replays` metadata that proves the already-decided LLM turn wasn't re-billed, read through `StateStoreResource.get`/`.set` instead of a plain file.
5. Prints a short "under the hood" snippet that replays the same mechanism directly (a real OpenAI call + a real `StateStoreResource`) to show the literal journal entry sitting in the resource's own backing file.

Cost: a few cents at most — `gpt-4o-mini`, `max_turns: 3`, two materializations (one of which forces a real retry) plus one direct replay of the journaling mechanism.

## Proving the replay holds through this backend too

Same metadata, same proof as the plain-path demo:

```
status: completed
turns_run: 2
journal_model_replays: 1
journal_tool_replays: 0
final_output: I sent the priority alert: "Priority alert: payments-service error rate has exceeded 5%."
```

The journal is cleared from the resource on a fully successful run, same as a plain `journal_dir` file would be (a later unrelated run must never read stale cached turns) — so `data/state_store.json` is empty right after this materialization finishes, by design. To show the literal entry that lived there mid-retry, the script replays the exact same mechanism directly (a real OpenAI call, a real `StateStoreResource`) and prints the raw key it wrote:

```
peek-demo-run:peek_asset:model:e55cfeb946585fa06551311bbb1ad91187b793bfce7e220dc8845b0d0a2be5e9
```

A flat `{run_id}:{asset_name}:model:{fingerprint}` key, not a nested `journal_dir`-style subfolder — this is what makes it portable to any `fsspec`-backed `storage_uri` (`s3://`, `gs://`, ...), which is the actual point of this backend: a distributed executor that spins a fresh pod per retry attempt has no shared local disk, but it can all point at the same `StateStoreResource`. See the [`state_store_resource`](https://dagster-component-ui.vercel.app/c/state_store_resource) component README for the resource's own `get`/`set`/`delete`/`clear` contract.

## Teardown

```bash
rm -rf durable-openai-agent-state-store-demo
```

## See also

- [The plain-path version of this same replay journal](durable_openai_agent.md)
- [Human-in-the-loop tool-approval park/resume](durable_openai_agent_hitl.md)
- The component READMEs at the registry UI: [durable_openai_agent](https://dagster-component-ui.vercel.app/c/durable_openai_agent), [state_store_resource](https://dagster-component-ui.vercel.app/c/state_store_resource)
