#!/usr/bin/env bash
# durable_openai_agent demo — retry-safe replay journal.
#
# WHAT THIS DEMONSTRATES
#
#   oncall_notifier_agent calls send_notification, which fails on its FIRST
#   invocation (a simulated transient error) and succeeds on every call
#   after that. retry_policy_max_retries lets Dagster retry the whole step
#   -- a FRESH subprocess, same as a real crash/pod-death recovery. The
#   journal_model_replays metadata on the successful materialization proves
#   the LLM turn that already decided to call the tool was NOT re-billed on
#   that retry -- only the tool call itself (which genuinely failed) re-ran.
#
# Two related demos, split out on their own (not bundled here):
#   - Human-in-the-loop tool-approval park/resume: setup_durable_openai_agent_hitl_demo.sh
#   - The same replay journal, StateStoreResource-backed: setup_durable_openai_agent_state_store_demo.sh
#
# COST: a few cents at most -- gpt-4o-mini, max_turns capped at 3, two
# materializations (one of which runs twice due to the forced retry).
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

# --- 2. Install durable_openai_agent via the CLI -------------------------
echo ">>> Installing durable_openai_agent"
CLI="uvx --from dagster-community-components-cli dagster-component"
$CLI add durable_openai_agent --auto-install >/dev/null 2>&1

# --- 3. A local function tool with a REAL, observable side effect --------
cat > "src/$PKG/tools.py" <<'PYEOF'
"""Local function tool for the durable_openai_agent retry-journal demo.

Has a real, observable side effect (appended to a file under data/) so every
step below can be followed and verified by reading it directly -- nothing
here is mocked.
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
PYEOF

# --- 4. defs.yaml: retry-safe replay journal -----------------------------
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
echo "  Retry-safe replay journal"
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

echo ""
echo "──────────────────────────────────────────────────────────────────────"
echo "Teardown:"
echo "  rm -rf $PROJECT_DIR"
echo ""
echo "See setup_durable_openai_agent_hitl_demo.sh for human-in-the-loop park/resume,"
echo "and setup_durable_openai_agent_state_store_demo.sh for the StateStoreResource-backed"
echo "version of this same replay journal."
echo "──────────────────────────────────────────────────────────────────────"
