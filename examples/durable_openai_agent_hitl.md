# Durable OpenAI Agent — human-in-the-loop tool-approval park/resume

Demonstrates the [`openai-agents` SDK](https://openai.github.io/openai-agents-python/)'s native human-in-the-loop tool-approval mechanism, parked and resumed the way Dagster's own `agentic_pipeline` component already does it — and approvable by an **unmodified** `slack_approval_gate` / `teams_approval_gate` instance, with zero code changes to either gate.

Related demo, split out on its own: [the retry-safe replay journal](durable_openai_agent.md) (plain path or [`StateStoreResource`-backed](durable_openai_agent_state_store.md)).

```
account_action_agent
       │
       ├─ LLM decides to call archive_old_record(...) -- requires approval
       ├─ run PARKS (succeeds, doesn't fail): RunState checkpointed, pending record written
       ├─ a human (or slack_approval_gate / teams_approval_gate) writes the decision token
       └─ account_action_agent_approval_resume_sensor resumes -> archive_old_record actually runs
```

## Run

```bash
export OPENAI_API_KEY=sk-…
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_durable_openai_agent_hitl_demo.sh | bash
```

The script:

1. Scaffolds a Dagster project and installs `durable_openai_agent` via `dagster-component add`.
2. Writes a local function tool with a real, observable side effect (an append-only log file under `data/`) — `archive_old_record`.
3. Wires one `defs.yaml` — `account_action_agent`, with `tools_requiring_approval` + `approval_dir` set.
4. Materializes `account_action_agent` (parks), hand-writes the decision token exactly the way the pending record's own `approve_by_writing` block describes, then drives the resume directly (in production the generated `account_action_agent_approval_resume_sensor` does this on its own poll interval — the script skips waiting on it).
5. Prints `data/archived_records.log` to prove the side effect only exists after approval.

Cost: a few cents at most — `gpt-4o-mini`, `max_turns: 3`, one materialization (parks) plus one resume.

## The pending record IS the drop-in contract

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

Drop either into `src/$PKG/defs/account_action_gate/defs.yaml` next to the one `defs.yaml` the setup script writes, swap in real Slack/Teams credentials, and the exact same pending record this demo hand-approves gets approved by a reaction in chat instead.

## Why Dagster has no "pause" (and why that's fine)

Dagster's `RunStatus` has no `PAUSED` state, so "resume" is always a *second run* — the same pattern `agentic_pipeline`'s own `approve: {mode: park}` step already uses: checkpoint state as JSON, end the run **successfully**, let a sensor fire a new `RunRequest` once a human decides. Here the checkpoint is the SDK's own `agents.RunState.to_json()` instead of a hand-rolled pipeline-state dict — the `openai-agents` SDK already has a native tool-approval-interrupt mechanism (`agents.function_tool(..., needs_approval=True)` → `result.interruptions` → `RunState.approve()`/`.reject()`) built for exactly this kind of pause, so this component plugs it directly into Dagster's park/resume idiom rather than reinventing one.

## Teardown

```bash
rm -rf durable-openai-agent-hitl-demo
```

## See also

- [The retry-safe replay journal](durable_openai_agent.md)
- [The same replay journal, `StateStoreResource`-backed](durable_openai_agent_state_store.md)
- The component READMEs at the registry UI: [durable_openai_agent](https://dagster-component-ui.vercel.app/c/durable_openai_agent), [slack_approval_gate](https://dagster-component-ui.vercel.app/c/slack_approval_gate), [teams_approval_gate](https://dagster-component-ui.vercel.app/c/teams_approval_gate)
