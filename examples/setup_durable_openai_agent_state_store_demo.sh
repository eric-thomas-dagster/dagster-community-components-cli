#!/usr/bin/env bash
# durable_openai_agent demo — retry-safe replay journal, StateStoreResource-backed.
#
# WHAT THIS DEMONSTRATES
#
#   resilient_notifier_agent calls send_priority_alert, which fails on its
#   FIRST invocation (a simulated transient error) and succeeds on every
#   call after that -- the same flaky-tool-retry shape as the plain
#   setup_durable_openai_agent_demo.sh demo, but state_store_resource_key
#   routes the replay journal through a registered StateStoreResource
#   (data/state_store.json) instead of a plain journal_dir path -- the
#   backend you'd actually use for a distributed executor that spins a
#   fresh pod per retry attempt, where a local path wouldn't survive.
#   Same journal_model_replays proof as the plain-path demo, plus a short
#   "under the hood" snippet showing the real journal entry sitting in the
#   resource's own backing file.
#
# Related demos, split out on their own (not bundled here):
#   - The plain-path version of this same replay journal: setup_durable_openai_agent_demo.sh
#   - Human-in-the-loop tool-approval park/resume: setup_durable_openai_agent_hitl_demo.sh
#
# COST: a few cents at most -- gpt-4o-mini, max_turns capped at 3, two
# materializations (one of which runs twice due to the forced retry) plus
# one direct replay of the journaling mechanism to print its raw contents.
#
# REQUIREMENTS: uv, OPENAI_API_KEY.

set -eo pipefail

PROJECT_DIR="${1:-durable-openai-agent-state-store-demo}"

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

# --- 3. A local function tool with a REAL, observable side effect --------
cat > "src/$PKG/tools.py" <<'PYEOF'
"""Local function tool for the durable_openai_agent StateStoreResource demo.

Has a real, observable side effect (appended to a file under data/) so every
step below can be followed and verified by reading it directly -- nothing
here is mocked.
"""
import json
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


def send_priority_alert(message: str) -> str:
    """Fails with a simulated transient error on its FIRST call for a given
    message, then succeeds on every call after that -- used to prove the
    replay guarantee holds when state_store_resource_key routes the journal
    through a StateStoreResource instead of a plain journal_dir path."""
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

# --- 4. defs.yaml: resource-backed journal + checkpoint -------------------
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
  description: "Retry-safe replay journal, routed through a StateStoreResource (state_store_resource_key) instead of a plain journal_dir path -- the cloud-portable backend."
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

# --- 5. Validate ----------------------------------------------------------
echo ""
echo ">>> Validating defs"
uv run dg check defs 2>&1 | tail -3

export DAGSTER_HOME="$(pwd)/.demo_dagster_home"
mkdir -p "$DAGSTER_HOME"
touch "$DAGSTER_HOME/dagster.yaml"

# --- 6. Materialize, forced retry, prove the replay -----------------------
echo ""
echo "──────────────────────────────────────────────────────────────────────"
echo "  Retry-safe replay journal, backed by StateStoreResource"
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
echo ">>> materialization metadata -- journal_model_replays proves the retry did NOT re-bill the already-decided LLM turn, now through state_store_resource_key:"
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
echo "See setup_durable_openai_agent_demo.sh for the plain journal_dir version of this"
echo "same replay journal, and setup_durable_openai_agent_hitl_demo.sh for human-in-the-loop"
echo "tool-approval park/resume."
echo "──────────────────────────────────────────────────────────────────────"
