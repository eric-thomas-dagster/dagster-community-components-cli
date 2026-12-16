#!/usr/bin/env bash
# Example "dcc_stale_read_rebuild" from dagster-community-components-cli/examples/dcc_stale_read_rebuild.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Enable the receipt store's sensor so it flags answers that used chunks from a source document
# that has since changed, and requests a rebuild of the affected context assets. Test it: answer
# 10 questions, edit two of the source docs, and confirm the sensor flags the receipts that used
# old versions and triggers a rebuild of only the affected chunks. Produce an asset listing the
# flagged answers and whether they were sent externally.
#
# The plan keeps everything in Snowflake. S3 docs land in a table, `context_engineering_pipeline`
# builds the chunks in SQL mode, and `rag_pipeline` answers 10 questions and records receipts. The
# receipt store's usage sensor flags stale reads and rebuilds only the KB asset, and an asset
# lists the flagged answers with a sent-externally column. Two parts are unverified: the
# receipt-table column names in the report asset, and the chunk and embed step fields.
#
# Before the first run, check these assumptions:
# - Test plan: (1) materialize docs_s3, docs_table, kb_chunks, test_questions and rag_answers,
# giving 10 receipts. (2) Edit two S3 docs. (3) Rematerialize docs_s3 and docs_table. (4) The
# usage sensor, with stale_reads_threshold 1 for the test, flags the stale items and requests a
# kb_chunks rebuild. (5) Materialize flagged_answers. Raise the threshold, default 25, for
# production.
# - The rebuild re-chunks the whole table, but incremental: true reuses embeddings whose
# content_hash matches. Only chunks from the two edited docs are re-embedded, and the run metadata
# shows the reuse counts.
# - UNVERIFIED: flagged_answers assumes the columns context_receipt_items(receipt_id, item_id,
# content_hash) and a KB_CHUNKS.chunk_id column. Check the real receipt table columns after the
# selftest asset has created them. The chunk and embed steps use default settings, so set the
# embed model and chunk size from the component README.
# - 'Sent externally' comes from the audience column on the test questions (external means sent).
# In production, pass the real channel or audience as a receipt tag or caller_id.
# - LLM logging: receipts carry policy_version (prompt version), and Claude is configured through
# the persona. I did not confirm that rag_pipeline logs tokens and cost as asset metadata, so
# check its README. If it doesn't, wrap generation with agentic_pipeline (cost_usd and
# tokens_total are native metadata there) or add a metadata step.
# - Human approval is not added. The sensor only rebuilds an internal index asset and no external
# action is taken. Use slack_approval_gate if you want a gate before rebuilds.
# - Placeholders to replace: s3://my-company-docs/kb/, the RAG database, schemas, role and
# warehouse. Secrets are env vars, and S3 access uses the standard AWS_* variables. For Dagster+
# Serverless the receipts are in Snowflake, so no local SQLite is used.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-stale_read_rebuild}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'beautifulsoup4>=4.12.0' 'dagster-snowflake' 'dlt[duckdb]>=1.0.0' 'fsspec>=2023.1.0' 'litellm>=1.30.0' 'markitdown[pptx,xlsx,docx,pdf]>=0.1.0' 'pandas' 'pandas>=1.3' 'pandas>=1.5.0' 'pdfplumber>=0.10.0' 'python-docx>=1.0.0' 'requests>=2.28.0' 'snowflake-connector-python[pandas]>=3.4.0' 'tabulate>=0.9.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/snowflake_resource"
cat > "$DEFS/snowflake_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  database: RAG
  warehouse: RAG_WH
  role: RAG_ROLE
  schema_name: CONTENT
DCC_YAML

mkdir -p "$DEFS/cloud_documents"
cat > "$DEFS/cloud_documents/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CloudDocumentsComponent
attributes:
  asset_name: docs_s3
  provider: s3
  source_path: s3://my-company-docs/kb/
  group_name: context
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: docs_table
  upstream_asset_key: docs_s3
  table: DOCS_RAW
  database: RAG
  resource_key: snowflake_resource
  if_exists: replace
  group_name: context
DCC_YAML

mkdir -p "$DEFS/context_engineering_pipeline"
cat > "$DEFS/context_engineering_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: kb_chunks
  execution_mode: sql
  sql_dialect: snowflake_cortex
  output_table: RAG.CONTENT.KB_CHUNKS
  incremental: true
  per_step_ops: true
  source:
    kind: warehouse_query
    resource_key: snowflake_resource
    sql: SELECT doc_id, title, url, content FROM RAG.CONTENT.DOCS_RAW
  id_column: doc_id
  text_column: content
  metadata_columns: [title, url]
  code_version: kb-recipe-1
  deps: [docs_table]
  group_name: context
  steps:
    - {id: chunk, op: chunk}
    - {id: embed, op: embed}
  receipts:
    dataset: RAG.RECEIPTS
    resource_key: snowflake_resource
    window_days: 30
    min_retrievals: 1
    min_outcomes: 1
DCC_YAML

mkdir -p "$DEFS/context_receipt_store"
cat > "$DEFS/context_receipt_store/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_schema: RAG.RECEIPTS
  sql_connection:
    kind: snowflake
    account_env_var: SNOWFLAKE_ACCOUNT
    user_env_var: SNOWFLAKE_USER
    warehouse: RAG_WH
    role: RAG_ROLE
    password_env_var: SNOWFLAKE_PASSWORD
  usage_sensor_enabled: true
  usage_sensor_interval_seconds: 60
  rebuild_asset_keys: [kb_chunks]
  stale_reads_threshold: 1
  check_asset_keys: [kb_chunks]
  selftest_asset: true
DCC_YAML

mkdir -p "$DEFS/inline_dataframe"
cat > "$DEFS/inline_dataframe/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.InlineDataframeComponent
attributes:
  asset_name: test_questions
  columns: [question_id, query, audience]
  rows:
    - [q1, "How do I reset my password?", internal]
    - [q2, "What is the refund window?", external]
    - [q3, "Which plans include SSO?", external]
    - [q4, "How long are invoices retained?", internal]
    - [q5, "How do I rotate API keys?", internal]
    - [q6, "What is the uptime SLA?", external]
    - [q7, "How do I export my data?", external]
    - [q8, "Who approves discounts over 20%?", internal]
    - [q9, "What regions do you host in?", external]
    - [q10, "How do I escalate a P1 incident?", internal]
  group_name: answers
DCC_YAML

mkdir -p "$DEFS/rag_pipeline"
cat > "$DEFS/rag_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.RAGPipelineComponent
attributes:
  asset_name: rag_answers
  upstream_asset_key: test_questions
  query_column: query
  group_name: answers
  deps: [kb_chunks]
  retrievers:
    kb:
      kind: snowflake
      table: RAG.CONTENT.KB_CHUNKS
  personas:
    answerer:
      provider: anthropic
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      system_prompt: "Answer only from the provided context and cite sources. Prompt version: answer-prompt-v1."
      max_tokens: 1000
  steps:
    - {id: retrieve, op: retrieve, retriever: kb}
    - {id: answer, op: generate, persona: answerer}
  receipts:
    resource_key: context_receipts
    context_name: support_kb
    caller_id: test-run
    purpose: qa
    policy_version: answer-prompt-v1
DCC_YAML

mkdir -p "$DEFS/python_asset"
cat > "$DEFS/python_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: flagged_answers
  group_name: answers
  deps: [kb_chunks]
  inputs:
    answers: rag_answers
    questions: test_questions
  code: |
    import os
    import pandas as pd
    import snowflake.connector
    conn = snowflake.connector.connect(
        account=os.environ['SNOWFLAKE_ACCOUNT'], user=os.environ['SNOWFLAKE_USER'],
        password=os.environ['SNOWFLAKE_PASSWORD'], warehouse='RAG_WH', role='RAG_ROLE')
    # ASSUMPTION: receipt item columns (receipt_id, item_id, content_hash); verify against your receipt tables
    stale = pd.read_sql(
        "SELECT DISTINCT i.receipt_id, i.item_id AS chunk_id "
        "FROM RAG.RECEIPTS.context_receipt_items i "
        "JOIN RAG.CONTENT.KB_CHUNKS c ON c.chunk_id = i.item_id "
        "WHERE i.content_hash <> c.content_hash", conn)
    stale.columns = [c.lower() for c in stale.columns]
    agg = stale.groupby('receipt_id')['chunk_id'].apply(list).reset_index(name='stale_chunks')
    df = answers.merge(agg, on='receipt_id', how='inner')
    df = df.merge(questions[['query', 'audience']], on='query', how='left')
    df['sent_externally'] = df['audience'].eq('external')
    df['flagged_reason'] = 'served from a chunk whose source document changed'
    result = df[['receipt_id', 'query', 'answer', 'stale_chunks', 'audience', 'sent_externally', 'flagged_reason']]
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
ask SNOWFLAKE_ACCOUNT 'used by Snowflake Resource' 0
ask SNOWFLAKE_USER 'used by Snowflake Resource' 0
ask SNOWFLAKE_PASSWORD 'used by Snowflake Resource' 1
ask ANTHROPIC_API_KEY 'used by RAG Pipeline' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
