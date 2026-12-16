#!/usr/bin/env bash
# Example "dcc_closed_learning_loop" from dagster-community-components-cli/examples/dcc_closed_learning_loop.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build a context engineering pipeline over our support docs in Snowflake table support.docs:
# chunk, dedupe, embed into Chroma, with receipts enabled. Build a RAG pipeline that answers
# questions from support.questions, retrieves the top 3 chunks reranked by learned receipt priors,
# and stores a receipt per answer with the chunk IDs and the context recipe's code version. Ingest
# thumbs up/down from support.answer_feedback as receipt outcomes. Rebuild the context pipeline
# and show which chunks moved up or down in ranking because of feedback.
#
# The plan is a Snowflake docs table feeding a receipt-ready Chroma knowledge base, then a RAG
# answer asset that reranks by learned receipt priors, then thumbs up/down ingestion from
# Snowflake as receipt outcomes. Rebuilding the KB reads those outcomes back, and the build run
# reports which chunks moved. The step field names inside `steps:` (dedupe, retrieve, rerank,
# generate) and the Snowflake column names are my best guesses, so check them against the READMEs
# and your tables before running.
#
# Before the first run, check these assumptions:
# - Chunk movement: after feedback ingestion, rebuilding `support_kb` stamps each chunk with
# feedback_prior, feedback_mean_outcome and feedback_rated. The run metadata lists best/worst
# chunks, rewrite_candidates and quarantined chunks. Priors take effect for `answered_questions`
# via `receipts.rerank` on the next answer run. This setup has no side-by-side ranking diff asset.
# Run `answered_questions` before and after the rebuild and compare the receipt item order. The
# `shadow:` block in rag_pipeline receipts can A/B a candidate recipe.
# - Placeholders to replace: Snowflake database, schema and warehouse names. The columns I assumed
# are support.docs(doc_id, title, body, updated_at), support.questions(question_id, question), and
# support.answer_feedback(receipt_id, rating, user_id, created_at). Env vars are
# SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, SNOWFLAKE_SQLALCHEMY_URL
# (snowflake://...) and ANTHROPIC_API_KEY.
# - Feedback rows must carry the receipt_id that rag_pipeline writes to its `receipt_id` column.
# Your app has to store that id when showing an answer. Ratings must be the strings thumbs_up and
# thumbs_down.
# - The dedupe step is configured with defaults, and the retrieve step's `top_k` field name is
# unverified. Check both against the component READMEs.
# - Embeddings use local sentence-transformers and the vector store is local Chroma, as requested.
# Chroma files are lost on Dagster+ Serverless between runs, so switch `write_vector_store` and
# the retriever to pgvector there.
# - LLM audit (prompt version, model, tokens, cost) rests on the persona prompt carrying its
# version and on generate emitting model, token and cost metadata. I haven't confirmed
# rag_pipeline's generate op does that, so verify it. Human approval and Slack alerts are not
# wired, because nothing in this flow needs them.
# - Prior-based reranking needs `chunk_id` in the Chroma metadata. context_engineering_pipeline
# stamps it when `stamp_provenance` is on, which is the default. The KB is rebuilt on demand or on
# a schedule, which you can add with cron_schedule.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-closed_learning_loop}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'dagster-snowflake' 'litellm>=1.30.0' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/snowflake_resource"
cat > "$DEFS/snowflake_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse: COMPUTE_WH
  database: SUPPORT_DB
  schema_name: SUPPORT
DCC_YAML

mkdir -p "$DEFS/context_receipt_store"
cat > "$DEFS/context_receipt_store/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  backend: sql
  sql_connection:
    kind: snowflake
    account_env_var: SNOWFLAKE_ACCOUNT
    user_env_var: SNOWFLAKE_USER
    warehouse: COMPUTE_WH
    database: SUPPORT_DB
    schema: RECEIPTS
    password_env_var: SNOWFLAKE_PASSWORD
  sql_schema: SUPPORT_DB.RECEIPTS
  sql_table_prefix: ctx_
  usage_sensor_enabled: true
  score_prior_strength: 5
  check_asset_keys: [answered_questions]
DCC_YAML

mkdir -p "$DEFS/context_engineering_pipeline"
cat > "$DEFS/context_engineering_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextEngineeringPipelineComponent
attributes:
  asset_name: support_kb
  source:
    kind: warehouse_query
    resource_key: snowflake_resource
    sql: SELECT doc_id, title, body, updated_at FROM support.docs
  id_column: doc_id
  text_column: body
  metadata_columns: [title, updated_at]
  per_step_ops: true
  code_version: support-kb-v1
  steps:
    - id: chunks
      op: chunk
      chunk_size: 500
      chunk_overlap: 50
      chunk_id_prefix: doc_
    - id: deduped
      op: dedupe
    - id: embedded
      op: embed
      provider: sentence_transformers
      model: all-MiniLM-L6-v2
    - id: indexed
      op: write_vector_store
      provider: chromadb
      connection_string: ./chroma_support_kb
      collection_name: support_docs
  receipts:
    resource_key: context_receipts
    window_days: 30
    min_retrievals: 3
    min_outcomes: 3
    refresh_priors: true
    quarantine:
      mean_outcome_below: -0.3
      mode: flag
    regression_check:
      min_outcomes: 10
      max_drop: 0.15
      severity: WARN
    rewrite_below: -0.3
DCC_YAML

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: support_questions
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  query: SELECT question_id, question AS query FROM support.questions
  group_name: support_rag
DCC_YAML

mkdir -p "$DEFS/rag_pipeline"
cat > "$DEFS/rag_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.RAGPipelineComponent
attributes:
  asset_name: answered_questions
  upstream_asset_key: support_questions
  deps: [support_kb]
  query_column: query
  answer_column: answer
  group_name: support_rag
  retrievers:
    kb:
      kind: chromadb
      collection_name: support_docs
      path: ./chroma_support_kb
      embedding:
        provider: sentence_transformers
        model: all-MiniLM-L6-v2
  personas:
    support_agent:
      provider: anthropic
      model: claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      system_prompt: Answer only from the retrieved support docs and cite chunk ids. Prompt version support-answer-v1.
  steps:
    - id: retrieved
      op: retrieve
      retriever: kb
      top_k: 3
    - id: answer
      op: generate
      persona: support_agent
  receipts:
    resource_key: context_receipts
    context_name: support_kb
    caller_id: support_rag
    purpose: answer_support_question
    policy_version: support-kb-v1
    rerank:
      prior_weight: 0.3
      fetch_multiplier: 3
DCC_YAML

mkdir -p "$DEFS/receipt_outcome_ingestion"
cat > "$DEFS/receipt_outcome_ingestion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ReceiptOutcomeIngestionComponent
attributes:
  asset_name: answer_feedback_outcomes
  store_resource_key: context_receipts
  deps: [answered_questions]
  source:
    kind: sql
    resource_key: snowflake_resource
    query: SELECT receipt_id, rating, user_id, created_at FROM support.answer_feedback WHERE created_at > {since} ORDER BY created_at
  initial_since: '1970-01-01'
  mapping:
    receipt_id: receipt_id
    signal: rating
    value_map:
      thumbs_up: 1
      thumbs_down: -1
    outcome_ref: user_id
    occurred_at: created_at
    source: support_answer_feedback
  on_bad_row: skip
  on_unknown_receipt: skip
  unknown_receipt_grace_hours: 6
  cron_schedule: '0 * * * *'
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
ask SNOWFLAKE_SQLALCHEMY_URL 'used by Database Query' 1
ask ANTHROPIC_API_KEY 'used by RAG Pipeline' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
