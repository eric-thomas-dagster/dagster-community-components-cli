#!/usr/bin/env bash
# Example "dcc_audit_what_agent_knew" from dagster-community-components-cli/examples/dcc_audit_what_agent_knew.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Given any answer ID from the last 90 days, build an asset that returns the full receipt: the
# question, the chunks retrieved and the ones excluded, their source documents and versions, the
# context recipe code version, the model, the answer, and every outcome recorded against it.
# Include whether any of those chunks have since been quarantined or their source changed.
#
# The plan has two pieces. A Snowflake-backed Context Receipt Store holds every retrieval,
# exclusion and outcome. A partitioned SQL Transform asset, keyed by answer ID, assembles the full
# receipt, including per-chunk quarantine and source-changed flags. The receipt column names and
# the chunk table in the SQL are my assumptions, so check them against the tables the store
# creates before you run it.
#
# Before the first run, check these assumptions:
# - Placeholders to replace: the SQL names columns on the receipt tables (receipt_id, query_text,
# answer_text, model, prompt_version, code_version, item_id, source_uri, data_version,
# content_hash, payload_json) and a chunk table ANALYTICS.CONTEXT.KB_CHUNKS with chunk_id,
# content_hash and feedback_quarantined. Compare these to the tables the store creates and to your
# knowledge-base table, then adjust. Warehouse WH, role RECEIPTS_RW and the schema name are also
# placeholders.
# - The answer ID is the receipt_id. Register IDs as dynamic partitions named 'answer_ids' (for
# example from your Slack answer log or a sensor), then materialize one partition per ID. The
# check fails if the receipt is missing or older than 90 days.
# - The receipt rows are expected to carry question, model, prompt version, recipe code version
# and answer text. Have the answering agent and the context_engineering_pipeline write those onto
# each receipt; I did not fetch schemas for those components, so they are not in this scaffold.
# - The scaffold has no LLM step, so prompt version, tokens and cost metadata are not logged by
# anything here. The answering agent step must log them as asset metadata.
# - Quarantine and source-change flags are computed live. A chunk counts as quarantined if
# feedback_quarantined is set in the current chunk table, and as source-changed if its current
# content_hash differs from the hash served. The flag only appears if your knowledge-base build
# writes that table, which the Snowflake-native context_engineering_pipeline can do.
# - Secrets come from env vars: SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, and
# SNOWFLAKE_URL (a snowflake:// SQLAlchemy URL) for the transform. Receipt retention is set to 120
# days, which covers the 90-day window.
# - Slack alerts and human approval are not wired in, because this asset is read-only and needs
# neither. Add slack_reply or an approval gate if you want the receipt posted to a thread or a
# review step.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-audit_what_agent}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'jinja2>=3.0' 'pandas>=1.5.0' 'sqlalchemy>=1.4'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/context_receipt_store"
cat > "$DEFS/context_receipt_store/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_schema: ANALYTICS.CONTEXT
  sql_table_prefix: prod_
  sql_connection:
    kind: snowflake
    account_env_var: SNOWFLAKE_ACCOUNT
    user_env_var: SNOWFLAKE_USER
    warehouse: WH
    role: RECEIPTS_RW
    password_env_var: SNOWFLAKE_PASSWORD
  default_retention_days: 120
  enforce_retention: true
DCC_YAML

mkdir -p "$DEFS/sql_transform"
cat > "$DEFS/sql_transform/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SqlTransformComponent
attributes:
  asset_name: answer_receipt
  group_name: context
  connection_url_env_var: SNOWFLAKE_URL
  return_dataframe: true
  kinds: [snowflake]
  description: Full receipt for one answer ID (receipt_id), last 90 days.
  partition_dimensions:
    - name: answer_id
      type: dynamic
      dynamic_partition_name: answer_ids
  sql: |
    WITH r AS (
      SELECT * FROM ANALYTICS.CONTEXT.PROD_CONTEXT_RECEIPTS
      WHERE receipt_id = '{% raw %}{{ partition_key }}{% endraw %}'
        AND created_at >= DATEADD(day, -90, CURRENT_TIMESTAMP())
    ),
    retrieved AS (
      SELECT i.receipt_id, ARRAY_AGG(OBJECT_CONSTRUCT(
          'chunk_id', i.item_id, 'rank', i.rank, 'score', i.score,
          'source_doc', i.source_uri, 'source_version', i.data_version,
          'content_hash_served', i.content_hash,
          'quarantined_now', COALESCE(c.feedback_quarantined, FALSE),
          'source_changed_since', (c.content_hash IS NULL OR c.content_hash <> i.content_hash)
        )) AS chunks
      FROM ANALYTICS.CONTEXT.PROD_CONTEXT_RECEIPT_ITEMS i
      LEFT JOIN ANALYTICS.CONTEXT.KB_CHUNKS c ON c.chunk_id = i.item_id
      WHERE i.receipt_id IN (SELECT receipt_id FROM r) GROUP BY i.receipt_id
    ),
    excluded AS (
      SELECT receipt_id, ARRAY_AGG(OBJECT_CONSTRUCT('chunk_id', item_id, 'reason', reason)) AS excluded_chunks
      FROM ANALYTICS.CONTEXT.PROD_CONTEXT_RECEIPT_EXCLUDED
      WHERE receipt_id IN (SELECT receipt_id FROM r) GROUP BY receipt_id
    ),
    ev AS (
      SELECT receipt_id,
        ARRAY_AGG(OBJECT_CONSTRUCT('type', event_type, 'at', occurred_at, 'payload', PARSE_JSON(payload_json))) AS events
      FROM ANALYTICS.CONTEXT.PROD_CONTEXT_RECEIPT_EVENTS
      WHERE receipt_id IN (SELECT receipt_id FROM r) GROUP BY receipt_id
    )
    SELECT r.receipt_id AS answer_id, r.query_text AS question, r.created_at,
           r.code_version AS recipe_code_version, r.model, r.prompt_version,
           r.answer_text AS answer,
           retrieved.chunks AS retrieved_chunks, excluded.excluded_chunks,
           ev.events AS outcomes_and_evidence
    FROM r
    LEFT JOIN retrieved USING (receipt_id)
    LEFT JOIN excluded USING (receipt_id)
    LEFT JOIN ev USING (receipt_id)
  checks:
    - name: receipt_exists_within_90_days
      blocking: true
      sql: SELECT CASE WHEN COUNT(*) = 1 THEN 0 ELSE 1 END FROM ANALYTICS.CONTEXT.PROD_CONTEXT_RECEIPTS WHERE receipt_id = '{% raw %}{{ partition_key }}{% endraw %}' AND created_at >= DATEADD(day, -90, CURRENT_TIMESTAMP())
DCC_YAML

# Env vars the YAML reads. Each one not already set in your shell or .env is asked for once and
# saved to .env (keep .env out of git). In Dagster+, set them under Deployment -> Environment variables.
touch .env
ask() {
  local name=$1 what=$2 secret=$3 v=""
  if [ -n "${!name:-}" ] || grep -q "^$name=" .env; then return; fi
  if [ -n "${DCC_NO_PROMPT:-}" ] || [ ! -r /dev/tty ]; then echo "  - set $name in .env ($what)"; return; fi
  if [ "$secret" = 1 ]; then read -rsp "$name ($what, input hidden, Enter to skip): " v </dev/tty; echo; else read -rp "$name ($what, Enter to skip): " v </dev/tty; fi
  [ -n "$v" ] && printf '%s=%s\n' "$name" "$v" >> .env || true
}
ask SNOWFLAKE_ACCOUNT 'used by Context Receipt Store' 0
ask SNOWFLAKE_USER 'used by Context Receipt Store' 0
ask SNOWFLAKE_PASSWORD 'used by Context Receipt Store' 1
ask SNOWFLAKE_URL 'used by SQL Transform' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
