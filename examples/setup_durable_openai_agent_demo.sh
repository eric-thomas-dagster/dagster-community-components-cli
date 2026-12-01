#!/usr/bin/env bash
# durable_openai_agent demo — retry-safe replay journal + human-in-the-loop park/resume.
#
# WHAT THIS DEMONSTRATES
#
#   Scenario 1 — retry-safe replay journal:
#     oncall_notifier_agent calls send_notification, which fails on its FIRST
#     invocation (a simulated transient error) and succeeds on every call
#     after that. retry_policy_max_retries lets Dagster retry the whole step
#     -- a FRESH subprocess, same as a real crash/pod-death recovery. The
#     journal_model_replays metadata on the successful materialization proves
#     the LLM turn that already decided to call the tool was NOT re-billed on
#     that retry -- only the tool call itself (which genuinely failed) re-ran.
#
#   Scenario 2 — human-in-the-loop tool-approval park/resume:
#     account_action_agent's archive_old_record is gated by
#     tools_requiring_approval. Materializing it PARKS (succeeds, doesn't
#     fail) instead of archiving anything -- a pending-approval record +
#     checkpoint are written to data/approvals. We hand-write the decision
#     token exactly the way the pending record's own `approve_by_writing`
#     block instructs, then drive the resume directly (in production, the
#     generated `account_action_agent_approval_resume_sensor` does this on
#     its own poll interval -- we skip waiting on it here). The side effect
#     (an archived-record log line) appears ONLY after approval, never
#     before.
#
#     The SAME pending record, unmodified, is also what an existing
#     slack_approval_gate / teams_approval_gate instance (target:
#     agentic_pipeline) can approve with zero code changes to either gate --
#     see durable_openai_agent.md for that drop-in YAML.
#
#   Scenario 3 — the same replay journal, backed by StateStoreResource:
#     resilient_notifier_agent is the SAME flaky-tool-retry shape as
#     oncall_notifier_agent (send_priority_alert fails once, then succeeds),
#     but state_store_resource_key routes the journal through a registered
#     StateStoreResource (data/state_store.json) instead of a plain
#     journal_dir path -- the backend you'd actually use for a distributed
#     executor that spins a fresh pod per retry attempt, where a local path
#     wouldn't survive. Same journal_model_replays proof as scenario 1,
#     plus a short "under the hood" snippet showing the real journal entry
#     sitting in the resource's own backing file.
#
# COST: a few cents at most -- gpt-4o-mini, max_turns capped at 3, four
# materializations (two of which run twice due to the forced retry) plus
# one resume.
#
# REQUIREMENTS: uv, OPENAI_API_KEY.

set -eo pipefail

PROJECT_DIR="${1:-durable-openai-agent-demo}"

if ! command -v uv >/dev/null 2>&1; then echo "✗ uv required"; exit 1; fi
if [ -z "${OPENAI_API_KEY:-}" ]; then
  echo "✗ OPENAI_API_KEY not set."
  exit 1
fi

# --- 1. Scaffold Dagster project ----------------------------------------
echo ">>> Scaffolding $PROJECT_DIR"
rm -rf "$PROJECT_DIR"
uvx create-dagster@latest project "$PROJECT_DIR" --no-uv-sync >/dev/null
cd "$PROJECT_DIR"
PKG="$(ls src/ | head -1)"

uv add --dev -q dagster-dg-cli dagster-webserver
uv add -q 'openai-agents>=0.26.0' 'openai>=1.30.0'
# protobuf==6.33.6 -- NOT arbitrary. Confirmed live (2026-12-01): the latest `dagster`
# pulls protobuf 7.x, but Dagster+ Serverless's own injected OpenTelemetry
# auto-instrumentation layer ships an OLDER protobuf runtime (6.33.6) and crash-loops
# the code server at boot (`VersionError: Detected incompatible Protobuf Gencode/Runtime
# versions`) on the gencode/runtime mismatch. Pinning protobuf down to the exact version
# Serverless's sidecar already provides resolves cleanly against `dagster`'s own
# constraint (no need to downgrade dagster itself) and fixes the crash. Local
# `dg dev`/materialize runs work fine either way; this matters specifically if you
# deploy this demo to Dagster+ Serverless.
uv add -q 'protobuf==6.33.6'

# --- 2. Install durable_openai_agent + state_store_resource via the CLI --
echo ">>> Installing durable_openai_agent + state_store_resource"
CLI="uvx --from dagster-community-components-cli dagster-component"
$CLI add durable_openai_agent --auto-install >/dev/null 2>&1
$CLI add state_store_resource --auto-install >/dev/null 2>&1

# --- 3. Local function tools with REAL, observable side effects ---------
cat > "src/$PKG/tools.py" <<'PYEOF'
"""Local function tools for the durable_openai_agent demo.

Both have real, observable side effects (appended to files under data/) so
every step below can be followed and verified by reading those files
directly -- nothing here is mocked.
"""
import json
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def send_notification(message: str) -> str:
    """Fails with a simulated transient error on its FIRST call for a given
    message, then succeeds on every call after that -- used to prove a
    Dagster retry after this failure does not re-bill the LLM turn that
    already decided to call this tool."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    counter_path = DATA_DIR / "flaky_tool_attempts.json"
    attempts = json.loads(counter_path.read_text()) if counter_path.exists() else {}
    count = attempts.get(message, 0)
    attempts[message] = count + 1
    counter_path.write_text(json.dumps(attempts))
    if count < 1:
        raise RuntimeError("simulated transient failure: notification delivery timed out")
    with open(DATA_DIR / "notifications_sent.log", "a", encoding="utf-8") as f:
        f.write(message + "\n")
    return f"Notification sent: {message!r}"


def archive_old_record(record_id: str, reason: str) -> str:
    """Archive a customer record. Gated by tools_requiring_approval on
    account_action_agent -- the agent pauses here until a human (or an
    unmodified slack_approval_gate / teams_approval_gate) approves it. Real
    side effect: appends to data/archived_records.log -- only ever written
    AFTER approval."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with open(DATA_DIR / "archived_records.log", "a", encoding="utf-8") as f:
        f.write(f"{record_id}: {reason}\n")
    return f"Archived record {record_id!r} ({reason})"


def send_priority_alert(message: str) -> str:
    """Same flaky-once-then-succeeds shape as send_notification, with its own counter
    file so the two never collide -- used by resilient_notifier_agent (scenario 3) to
    prove the SAME replay guarantee holds when state_store_resource_key routes the
    journal through a StateStoreResource instead of a plain journal_dir path."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    counter_path = DATA_DIR / "priority_alert_attempts.json"
    attempts = json.loads(counter_path.read_text()) if counter_path.exists() else {}
    count = attempts.get(message, 0)
    attempts[message] = count + 1
    counter_path.write_text(json.dumps(attempts))
    if count < 1:
        raise RuntimeError("simulated transient failure: priority alert delivery timed out")
    with open(DATA_DIR / "priority_alerts_sent.log", "a", encoding="utf-8") as f:
        f.write(message + "\n")
    return f"Priority alert sent: {message!r}"
PYEOF

# --- 4. defs.yaml: scenario 1 (retry-safe replay journal) ----------------
mkdir -p "src/$PKG/defs/oncall_notifier_agent"
cat > "src/$PKG/defs/oncall_notifier_agent/defs.yaml" <<EOF
type: $PKG.components.durable_openai_agent.component.DurableOpenAIAgentComponent
attributes:
  asset_name: oncall_notifier_agent
  group_name: durable_agent_demo
  description: "Retry-safe replay journal: send_notification fails once by design; the retry does not re-bill the LLM turn that already decided to call it."
  prompt: "An on-call alert fired: 'checkout-service p99 latency exceeded 2s'. Call send_notification with a short, one-sentence message describing this alert."
  instructions: "You are an on-call assistant. Call the send_notification tool exactly once per request, then report what you sent."
  model: gpt-4o-mini
  api_key_env_var: OPENAI_API_KEY
  max_turns: 3
  tools:
    - $PKG.tools:send_notification
  journal_dir: "{{ project_root }}/data/journal"
  retry_policy_max_retries: 1
  retry_policy_delay_seconds: 1
EOF

# --- 5. defs.yaml: scenario 2 (HITL tool-approval park/resume) -----------
mkdir -p "src/$PKG/defs/account_action_agent"
cat > "src/$PKG/defs/account_action_agent/defs.yaml" <<EOF
type: $PKG.components.durable_openai_agent.component.DurableOpenAIAgentComponent
attributes:
  asset_name: account_action_agent
  group_name: durable_agent_demo
  description: "Human-in-the-loop park/resume: archive_old_record requires approval, so the run parks (succeeds, doesn't fail) instead of acting."
  prompt: "Customer record CUST000001 requested account deletion per their support ticket. Archive it with reason 'customer requested deletion'."
  instructions: "You are an account operations assistant. Call the archive_old_record tool exactly once per request, then report what happened."
  model: gpt-4o-mini
  api_key_env_var: OPENAI_API_KEY
  max_turns: 3
  tools:
    - $PKG.tools:archive_old_record
  tools_requiring_approval:
    - $PKG.tools:archive_old_record
  journal_dir: "{{ project_root }}/data/journal"
  approval_dir: "{{ project_root }}/data/approvals"
  park_expires_hours: 24
  on_approval_timeout: reject
EOF

# --- 6. defs.yaml: scenario 3 (resource-backed journal + checkpoint) ----
mkdir -p "src/$PKG/defs/durable_agent_state"
cat > "src/$PKG/defs/durable_agent_state/defs.yaml" <<EOF
type: $PKG.components.state_store_resource.component.StateStoreResourceComponent
attributes:
  resource_key: durable_agent_state
  storage_uri: "{{ project_root }}/data/state_store.json"
EOF

mkdir -p "src/$PKG/defs/resilient_notifier_agent"
cat > "src/$PKG/defs/resilient_notifier_agent/defs.yaml" <<EOF
type: $PKG.components.durable_openai_agent.component.DurableOpenAIAgentComponent
attributes:
  asset_name: resilient_notifier_agent
  group_name: durable_agent_demo
  description: "Same retry-safe replay journal as oncall_notifier_agent, but routed through a StateStoreResource (state_store_resource_key) instead of a plain journal_dir path -- the cloud-portable backend."
  prompt: "A priority alert fired: 'payments-service error rate exceeded 5%'. Call send_priority_alert with a short, one-sentence message describing this alert."
  instructions: "You are an on-call assistant. Call the send_priority_alert tool exactly once per request, then report what you sent."
  model: gpt-4o-mini
  api_key_env_var: OPENAI_API_KEY
  max_turns: 3
  tools:
    - $PKG.tools:send_priority_alert
  state_store_resource_key: durable_agent_state
  retry_policy_max_retries: 1
  retry_policy_delay_seconds: 1
EOF

# --- 7. Validate ----------------------------------------------------------
echo ""
echo ">>> Validating defs"
uv run dg check defs 2>&1 | tail -3

export DAGSTER_HOME="$(pwd)/.demo_dagster_home"
mkdir -p "$DAGSTER_HOME"
touch "$DAGSTER_HOME/dagster.yaml"

# --- 8. Scenario 1: materialize, forced retry, prove the replay -----------
echo ""
echo "──────────────────────────────────────────────────────────────────────"
echo "  Scenario 1: retry-safe replay journal"
echo "──────────────────────────────────────────────────────────────────────"
echo ">>> Materializing oncall_notifier_agent (send_notification fails on its first call)"
uv run dg launch --assets oncall_notifier_agent 2>&1 \
  | grep -E "STEP_UP_FOR_RETRY|STEP_RESTARTED|RUN_SUCCESS|RUN_FAILURE|simulated transient"

echo ""
echo ">>> flaky tool was called twice (fails once, then succeeds):"
cat data/flaky_tool_attempts.json
echo ""
echo ">>> notification was sent exactly once (not re-sent on retry):"
cat data/notifications_sent.log

echo ""
echo ">>> materialization metadata -- journal_model_replays proves the retry did NOT re-bill the already-decided LLM turn:"
uv run python <<'PYEOF'
from dagster import DagsterInstance, AssetKey, EventRecordsFilter, DagsterEventType
instance = DagsterInstance.get()
events = instance.get_event_records(EventRecordsFilter(
    event_type=DagsterEventType.ASSET_MATERIALIZATION, asset_key=AssetKey("oncall_notifier_agent"),
))
mat = events[-1].event_log_entry.dagster_event.event_specific_data.materialization
for k in ("status", "turns_run", "journal_model_replays", "journal_tool_replays", "final_output"):
    v = mat.metadata.get(k)
    print(f"  {k}: {v.value if v else None}")
PYEOF

# --- 9. Scenario 2: materialize (parks), approve, resume ------------------
echo ""
echo "──────────────────────────────────────────────────────────────────────"
echo "  Scenario 2: human-in-the-loop tool-approval park/resume"
echo "──────────────────────────────────────────────────────────────────────"
echo ">>> Materializing account_action_agent (archive_old_record requires approval)"
uv run dg launch --assets account_action_agent 2>&1 | grep -E "RUN_SUCCESS|RUN_FAILURE" || true

PENDING_FILE=$(find data/approvals/pending -name '*.json' | head -1)
echo ""
echo ">>> Parked -- no archive happened yet:"
if [ -f data/archived_records.log ]; then echo "  (unexpected: data/archived_records.log already exists)"; else echo "  data/archived_records.log does not exist yet, as expected"; fi
echo ""
echo ">>> Pending-approval record ($PENDING_FILE):"
cat "$PENDING_FILE"

echo ""
echo ">>> Approving by hand-writing the decision token the pending record's own"
echo "    approve_by_writing block describes (same mechanism an unmodified"
echo "    slack_approval_gate / teams_approval_gate uses -- see durable_openai_agent.md):"
uv run python <<'PYEOF'
import datetime, glob, json
pending_path = glob.glob("data/approvals/pending/*.json")[0]
pend = json.load(open(pending_path))
tok = dict(pend["approve_by_writing"]["json"])
tok.update(approved=True, approver="demo-script", reason="approved for demo",
           approved_at=datetime.datetime.now(datetime.timezone.utc).isoformat())
with open(pend["approve_by_writing"]["path"], "w") as f:
    json.dump(tok, f)
print("  wrote", pend["approve_by_writing"]["path"])
PYEOF

echo ""
echo ">>> Resuming. In production the generated account_action_agent_approval_resume_sensor"
echo "    does this automatically on its poll interval; driving it directly here to avoid"
echo "    waiting on that interval in a one-shot script:"
uv run python <<PYEOF
import glob, json
import dagster as dg
definitions = __import__("$PKG.definitions", fromlist=["defs"])

pending_path = glob.glob("data/approvals/pending/*.json")[0]
pend = json.load(open(pending_path))

real_defs = definitions.defs.load_fn()
asset_node = real_defs.resolve_asset_graph().get(dg.AssetKey("account_action_agent"))

result = dg.materialize(
    assets=[asset_node.assets_def],
    selection=[dg.AssetKey("account_action_agent")],
    instance=dg.DagsterInstance.get(),
    tags={
        "durable_openai_agent/resume_checkpoint": pend["checkpoint_path"],
        "durable_openai_agent/decision": "approved",
        "durable_openai_agent/rejection_message": "",
        "durable_openai_agent/resume_count": "1",
        "durable_openai_agent/of_run": pend["of_run"],
    },
)
print("resume success:", result.success)
PYEOF

echo ""
echo ">>> Archived AFTER approval, not before:"
cat data/archived_records.log

# --- 10. Scenario 3: same replay journal, StateStoreResource-backed -------
echo ""
echo "──────────────────────────────────────────────────────────────────────"
echo "  Scenario 3: retry-safe replay journal, backed by StateStoreResource"
echo "──────────────────────────────────────────────────────────────────────"
echo ">>> Materializing resilient_notifier_agent (send_priority_alert fails on its first call)"
uv run dg launch --assets resilient_notifier_agent 2>&1 \
  | grep -E "STEP_UP_FOR_RETRY|STEP_RESTARTED|RUN_SUCCESS|RUN_FAILURE|simulated transient"

echo ""
echo ">>> flaky tool was called twice (fails once, then succeeds):"
cat data/priority_alert_attempts.json
echo ""
echo ">>> alert was sent exactly once (not re-sent on retry):"
cat data/priority_alerts_sent.log

echo ""
echo ">>> materialization metadata -- same proof as scenario 1, now through state_store_resource_key:"
uv run python <<'PYEOF'
from dagster import DagsterInstance, AssetKey, EventRecordsFilter, DagsterEventType
instance = DagsterInstance.get()
events = instance.get_event_records(EventRecordsFilter(
    event_type=DagsterEventType.ASSET_MATERIALIZATION, asset_key=AssetKey("resilient_notifier_agent"),
))
mat = events[-1].event_log_entry.dagster_event.event_specific_data.materialization
for k in ("status", "turns_run", "journal_model_replays", "journal_tool_replays", "final_output"):
    v = mat.metadata.get(k)
    print(f"  {k}: {v.value if v else None}")
PYEOF

echo ""
echo ">>> Under the hood: the journal is cleared from the resource on a fully successful run"
echo "    (same as a plain journal_dir file -- that's by design, a later unrelated run must"
echo "    never read stale cached turns), so data/state_store.json is empty right now. To show"
echo "    the actual entry that lived there mid-retry, this replays the exact same mechanism"
echo "    directly against a REAL StateStoreResource and a REAL OpenAI call -- not mocked:"
uv run python <<EOF
import asyncio, importlib.util, json


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


doa = _load("durable_openai_agent_peek", "src/$PKG/components/durable_openai_agent/component.py")
ssr = _load("state_store_resource_peek", "src/$PKG/components/state_store_resource/component.py")

state = ssr.StateStoreResource(storage_uri="data/state_store_peek.json")
import agents
from agents.models.interface import ModelTracing
from openai import AsyncOpenAI
client = AsyncOpenAI()
inner = agents.OpenAIResponsesModel(model="gpt-4o-mini", openai_client=client)

async def one_turn(journal):
    model = doa._build_journaled_model(inner, journal)
    return await model.get_response(
        system_instructions="Reply with exactly: OK", input="Say OK.",
        model_settings=agents.ModelSettings(), tools=[], output_schema=None, handoffs=[],
        tracing=ModelTracing.DISABLED, previous_response_id=None, conversation_id=None, prompt=None,
    )

run_id = "peek-demo-run"
j1 = doa._Journal("/unused", run_id, "peek_asset", state_resource=state)
asyncio.run(one_turn(j1))  # attempt 1: a real API call, journaled into the resource
print("  after attempt 1 -- raw contents of data/state_store_peek.json:")
print(" ", json.dumps(json.load(open("data/state_store_peek.json")), indent=2)[:400])

j2 = doa._Journal("/unused", run_id, "peek_asset", state_resource=state)  # attempt 2: "the retry"
asyncio.run(one_turn(j2))
print(f"  attempt 2 replayed from the resource: {j2.model_replays == 1} (model_replays={j2.model_replays})")
EOF

echo ""
echo "──────────────────────────────────────────────────────────────────────"
echo "Teardown:"
echo "  rm -rf $PROJECT_DIR"
echo ""
echo "See durable_openai_agent.md for the drop-in slack_approval_gate / teams_approval_gate"
echo "YAML that approves this exact pending record with zero code changes to either gate."
echo "──────────────────────────────────────────────────────────────────────"
