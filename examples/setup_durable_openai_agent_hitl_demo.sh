#!/usr/bin/env bash
# durable_openai_agent demo — human-in-the-loop tool-approval park/resume.
#
# WHAT THIS DEMONSTRATES
#
#   account_action_agent's archive_old_record is gated by
#   tools_requiring_approval. Materializing it PARKS (succeeds, doesn't
#   fail) instead of archiving anything -- a pending-approval record +
#   checkpoint are written to data/approvals. We hand-write the decision
#   token exactly the way the pending record's own `approve_by_writing`
#   block instructs, then drive the resume directly (in production, the
#   generated `account_action_agent_approval_resume_sensor` does this on
#   its own poll interval -- we skip waiting on it here). The side effect
#   (an archived-record log line) appears ONLY after approval, never
#   before.
#
#   The SAME pending record, unmodified, is also what an existing
#   slack_approval_gate / teams_approval_gate instance (target:
#   agentic_pipeline) can approve with zero code changes to either gate --
#   see durable_openai_agent_hitl.md for that drop-in YAML.
#
# Related demo, split out on its own (not bundled here): the retry-safe
# replay journal (plain path or StateStoreResource-backed) --
# setup_durable_openai_agent_demo.sh / setup_durable_openai_agent_state_store_demo.sh
#
# COST: a few cents at most -- gpt-4o-mini, max_turns capped at 3, one
# materialization (parks) plus one resume.
#
# REQUIREMENTS: uv, OPENAI_API_KEY.

set -eo pipefail

PROJECT_DIR="${1:-durable-openai-agent-hitl-demo}"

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
"""Local function tool for the durable_openai_agent HITL park/resume demo.

Has a real, observable side effect (appended to a file under data/) so every
step below can be followed and verified by reading it directly -- nothing
here is mocked.
"""
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "data"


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
PYEOF

# --- 4. defs.yaml: HITL tool-approval park/resume -------------------------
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

# --- 5. Validate ----------------------------------------------------------
echo ""
echo ">>> Validating defs"
uv run dg check defs 2>&1 | tail -3

export DAGSTER_HOME="$(pwd)/.demo_dagster_home"
mkdir -p "$DAGSTER_HOME"
touch "$DAGSTER_HOME/dagster.yaml"

# --- 6. Materialize (parks), approve, resume ------------------------------
echo ""
echo "──────────────────────────────────────────────────────────────────────"
echo "  Human-in-the-loop tool-approval park/resume"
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
echo "    slack_approval_gate / teams_approval_gate uses -- see durable_openai_agent_hitl.md):"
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

echo ""
echo "──────────────────────────────────────────────────────────────────────"
echo "Teardown:"
echo "  rm -rf $PROJECT_DIR"
echo ""
echo "See durable_openai_agent_hitl.md for the drop-in slack_approval_gate / teams_approval_gate"
echo "YAML that approves this exact pending record with zero code changes to either gate."
echo "──────────────────────────────────────────────────────────────────────"
