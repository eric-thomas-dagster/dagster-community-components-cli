# Durable OpenAI Agent — retry-safe replay journal + human-in-the-loop park/resume

Runs a real [`openai-agents` SDK](https://openai.github.io/openai-agents-python/) agent (`agents.Agent` / `agents.Runner` — the actual Agents SDK, not the raw `openai` client `openai_agent`/`litellm_agent` use) wrapped in a retry-safe replay journal, so a Dagster `retry_policy` retry after a mid-run crash doesn't re-bill LLM calls that already completed. Also demonstrates the SDK's native human-in-the-loop tool-approval mechanism, parked and resumed the way Dagster's own `agentic_pipeline` component already does it — and approvable by an **unmodified** `slack_approval_gate` / `teams_approval_gate` instance, with zero code changes to either gate.

```
Scenario 1 — retry-safe replay journal

  oncall_notifier_agent
         │
         ├─ turn 1: LLM decides to call send_notification(message=...)    [journaled]
         ├─ send_notification FAILS (simulated transient error, by design)
         ├─ Dagster retry_policy retries the step -- a FRESH subprocess
         ├─ turn 1 REPLAYS from the journal -- no new OpenAI API call
         ├─ send_notification is called again (it was never journaled -- it failed) -- succeeds
         └─ turn 2: LLM reports success                                   [real API call]

Scenario 2 — human-in-the-loop park/resume

  account_action_agent
         │
         ├─ LLM decides to call archive_old_record(...) -- requires approval
         ├─ run PARKS (succeeds, doesn't fail): RunState checkpointed, pending record written
         ├─ a human (or slack_approval_gate / teams_approval_gate) writes the decision token
         └─ account_action_agent_approval_resume_sensor resumes -> archive_old_record actually runs

Scenario 3 — same replay journal, StateStoreResource-backed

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
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_durable_openai_agent_demo.sh | bash
```

The script:

1. Scaffolds a Dagster project and installs `durable_openai_agent` via `dagster-component add`.
2. Writes two local function tools with real, observable side effects (append-only log files under `data/`) — `send_notification` (fails on its first call, then succeeds) and `archive_old_record`.
3. Wires two `defs.yaml`s — `oncall_notifier_agent` (scenario 1) and `account_action_agent` (scenario 2, with `tools_requiring_approval` + `approval_dir` set).
4. Materializes `oncall_notifier_agent`, forcing the real retry, and prints the `journal_model_replays` metadata that proves the already-decided LLM turn wasn't re-billed.
5. Materializes `account_action_agent` (parks), hand-writes the decision token exactly the way the pending record's own `approve_by_writing` block describes, then drives the resume directly (in production the generated `account_action_agent_approval_resume_sensor` does this on its own poll interval — the script skips waiting on it).
6. Prints `data/archived_records.log` to prove the side effect only exists after approval.
7. Registers a `StateStoreResourceComponent` (`data/state_store.json`) and materializes `resilient_notifier_agent` — the same forced-retry shape as scenario 1, but with `state_store_resource_key` set, so the replay journal is read/written through `StateStoreResource.get`/`.set` instead of a plain `journal_dir` path. Prints the same `journal_model_replays` proof, then a short "under the hood" snippet that replays the same mechanism directly (a real OpenAI call + a real `StateStoreResource`) to show the literal journal entry — a flat `{run_id}:{asset_name}:model:{fingerprint}` key — sitting in the resource's own backing file.

Cost: a few cents at most — `gpt-4o-mini`, `max_turns: 3`, five total materializations (two of which force a real retry) plus one resume.

## Scenario 1 in detail: proving the replay, not just the retry

A plain retry proves nothing on its own — anything will "work" on a second attempt if the bug was transient. The proof here is in the **metadata**, read straight off the successful materialization:

```
status: completed
turns_run: 2
journal_model_replays: 1
journal_tool_replays: 0
final_output: I sent the notification: "Alert: checkout-service p99 latency has exceeded 2 seconds."
```

`journal_model_replays: 1` — the turn where the LLM decided to call `send_notification` was served from the journal on the retry, not re-sent to OpenAI. `journal_tool_replays: 0` is also correct: the tool call itself genuinely failed on attempt 1, so it was never journaled — it ran for real (and succeeded) on the retry. The `flaky_tool_attempts.json` counter confirms the tool was invoked exactly twice; `notifications_sent.log` confirms the notification itself was only ever sent once.

## Scenario 2 in detail: the pending record IS the drop-in contract

The pending record `durable_openai_agent` writes to `approval_dir` is **not a custom format** — it's field-for-field the same shape Dagster's own `agentic_pipeline` component's `approve: {mode: park}` step already uses (`key`, `fingerprint`, `summary`/`preview`, `approve_by_writing`). That's why an **unmodified** `slack_approval_gate` / `teams_approval_gate` instance (`target: agentic_pipeline`, pointed at the same `approval_dir`) can approve or reject these tool calls today, with no new gate component and no new `target` mode — proven by a real, passing cross-component test in each gate's own test suite in [`dagster-component-templates`](https://github.com/eric-thomas-dagster/dagster-component-templates), not just claimed here.

```yaml
# Completely unmodified slack_approval_gate -- it doesn't know or care that the pending
# record it's watching came from durable_openai_agent instead of agentic_pipeline.
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: account_action_gate
  target: agentic_pipeline
  approval_dir: "{{ project_root }}/data/approvals"   # same dir account_action_agent writes to
  slack_channel: C0123456789
  approver_allowlist: [U_ONCALL]
  required_approvers: 1
```

```yaml
# Same for Teams.
type: dagster_community_components.TeamsApprovalGateComponent
attributes:
  asset_name: account_action_gate
  target: agentic_pipeline
  approval_dir: "{{ project_root }}/data/approvals"
  teams_team_id: ...
  teams_channel_id: ...
  approver_allowlist: [alice@company.com]
  required_approvers: 1
```

Drop either into `src/$PKG/defs/account_action_gate/defs.yaml` next to the two `defs.yaml`s the setup script writes, swap in real Slack/Teams credentials, and the exact same pending record this demo hand-approves gets approved by a reaction in chat instead.

## Scenario 3 in detail: the same journal, a different backend

`resilient_notifier_agent` proves the replay guarantee holds identically when `state_store_resource_key` is set — same metadata, same `journal_model_replays: 1`:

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

## Why Dagster has no "pause" (and why that's fine)

Dagster's `RunStatus` has no `PAUSED` state, so "resume" is always a *second run* — the same pattern `agentic_pipeline`'s own `approve: {mode: park}` step already uses: checkpoint state as JSON, end the run **successfully**, let a sensor fire a new `RunRequest` once a human decides. Here the checkpoint is the SDK's own `agents.RunState.to_json()` instead of a hand-rolled pipeline-state dict — the `openai-agents` SDK already has a native tool-approval-interrupt mechanism (`agents.function_tool(..., needs_approval=True)` → `result.interruptions` → `RunState.approve()`/`.reject()`) built for exactly this kind of pause, so this component plugs it directly into Dagster's park/resume idiom rather than reinventing one.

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

- [Agent family (3 shapes of MCP use)](agent_family.md) — `openai_agent`'s MCP tool loop
- [LiteLLM Agent with MCP](litellm_agent.md) — multi-vendor agent + Dagster+ MCP example
- The component READMEs at the registry UI: [durable_openai_agent](https://dagster-component-ui.vercel.app/c/durable_openai_agent), [slack_approval_gate](https://dagster-component-ui.vercel.app/c/slack_approval_gate), [teams_approval_gate](https://dagster-component-ui.vercel.app/c/teams_approval_gate)
