#!/usr/bin/env bash
# Example "dcc_rag_answer_citations" from dagster-community-components-cli/examples/dcc_rag_answer_citations.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build a pipeline that answers questions submitted to Snowflake table support.questions. For each
# question, retrieve the top 5 chunks from our pgvector index of product docs, then have an LLM
# answer using only those chunks and cite chunk IDs. Store question, answer, cited chunk IDs and
# retrieval scores. Add an asset check that fails if any cited chunk ID is not in the retrieved
# set, and a second check that fails if more than 10% of answers say "I don't know".
#
# The pipeline reads unanswered rows from SUPPORT.PUBLIC.QUESTIONS and retrieves the top 5
# pgvector chunks. gpt-4o-mini answers using only those chunks and cites chunk IDs. Results are
# upserted to SUPPORT.PUBLIC.QUESTION_ANSWERS, and two SQL asset checks cover uncited or invented
# chunk IDs and an "I don't know" rate above 10%. I couldn't confirm how RAG Pipeline renders
# chunk IDs into `{context}` or the key names in its `sources` column. Check the assumptions below
# before the first run.
#
# Before the first run, check these assumptions:
# - Create SUPPORT.PUBLIC.QUESTION_ANSWERS before the first run; the anti-join query reads it.
# Column names are UPPERCASE so the SQL checks need no quoting.
# - `{context}` must show each chunk's id. RAG Pipeline's docs for it don't say how chunk IDs are
# rendered. If they are missing, put the id into the `content` column at index time. Also confirm
# the key names in `sources`; the parser tries chunk_id, metadata.chunk_id, item_id and id.
# - Prompt version, model, tokens and cost: RAG Pipeline emits total_tokens and total_cost_usd
# natively. Prompt version and model are in the asset tags and description, and stored per row in
# PROMPT_VERSION and MODEL. Bump all of them together when you change the prompt.
# - Checks look at the last 24 hours of rows rather than the whole table, so old failures don't
# alert forever. Each SQL Check instance has its own `check_name`.
# - `if_exists: upsert` goes beyond the schema's listed enum but matches the field description. If
# validation rejects it, use `append`. The anti-join already keeps re-runs from duplicating rows.
# - SNOWFLAKE_SQLALCHEMY_URL is a snowflake-sqlalchemy URL, e.g.
# snowflake://user:pass@account/SUPPORT/PUBLIC?warehouse=COMPUTE_WH&role=...; install
# snowflake-sqlalchemy. Warehouse COMPUTE_WH is a placeholder. No Slack alerts and no human
# approval step are included. Add `failure_alert_sensor` with the check keys once you have a
# channel ID.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-rag_answer_citations}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'dagster-snowflake' 'litellm>=1.30.0' 'pandas' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy' 'sqlalchemy>=2.0.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/snowflake_resource"
cat > "$DEFS/snowflake_resource/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  database: SUPPORT
  schema_name: PUBLIC
  warehouse: COMPUTE_WH
DCC_YAML

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: open_questions
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  group_name: support_qa
  query: |
    SELECT q.question_id AS question_id, q.question_text AS query
    FROM SUPPORT.PUBLIC.QUESTIONS q
    LEFT JOIN SUPPORT.PUBLIC.QUESTION_ANSWERS a
      ON a.question_id = q.question_id
    WHERE a.question_id IS NULL
DCC_YAML

mkdir -p "$DEFS/rag_pipeline"
cat > "$DEFS/rag_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.RAGPipelineComponent
attributes:
  asset_name: question_answers_raw
  upstream_asset_key: open_questions
  query_column: query
  answer_column: answer
  sources_column: sources
  include_sources: true
  group_name: support_qa
  description: "Product-docs RAG answers. prompt_version=v1, model=gpt-4o-mini"
  asset_tags:
    prompt_version: v1
    llm_model: gpt-4o-mini
  retry_policy_max_retries: 2
  personas:
    docs_answerer:
      provider: openai
      model: gpt-4o-mini
      api_key_env_var: OPENAI_API_KEY
      temperature: 0.0
      max_tokens: 800
  retrievers:
    docs_vs:
      kind: pgvector
      table: product_docs
      connection_env_var: PGVECTOR_URL
      embedding_column: embedding
      content_column: content
      metadata_column: metadata
      embedding:
        provider: openai
        model: text-embedding-3-small
        api_key_env_var: OPENAI_API_KEY
  steps:
    - id: found
      op: retrieve
      retriever: docs_vs
      top_k: 5
    - id: answered
      op: generate
      source: found
      persona: docs_answerer
      system_prompt: |
        [prompt_version=v1]
        You answer product-support questions using ONLY the context chunks provided.
        Each chunk is labeled with its chunk id. After every claim, cite the chunk id
        in exactly this form: [chunk:<id>]. Only cite ids that appear in the context.
        Never use outside knowledge. If the context does not contain the answer,
        reply exactly: I don't know.
      prompt_template: |
        Question: {query}

        Context:
        {context}
DCC_YAML

mkdir -p "$DEFS/python_asset"
cat > "$DEFS/python_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: answers_parsed
  group_name: support_qa
  inputs:
    raw: question_answers_raw
  params:
    prompt_version: v1
    model: gpt-4o-mini
  code: |
    import json, re
    import pandas as pd
    from datetime import datetime, timezone

    def _id(d):
        md = d.get('metadata') or {}
        v = d.get('chunk_id') or md.get('chunk_id') or d.get('item_id') or d.get('id')
        return str(v) if v is not None else None

    rows = []
    for _, r in raw.iterrows():
        docs = r['sources']
        if isinstance(docs, str):
            try:
                docs = json.loads(docs)
            except Exception:
                docs = []
        docs = [d for d in (docs or []) if isinstance(d, dict)]
        retrieved = [{'id': _id(d), 'score': (float(d['score']) if d.get('score') is not None else None)} for d in docs]
        retrieved_ids = [x['id'] for x in retrieved if x['id']]
        ans = str(r['answer'] or '').strip()
        cited = [c.strip() for c in re.findall(r'\[chunk:([^\]]+)\]', ans)]
        cited = list(dict.fromkeys(cited))
        idk = ans.replace('\u2019', "'").lower().startswith("i don't know")
        rows.append({
            'QUESTION_ID': r['question_id'],
            'QUESTION': r['query'],
            'ANSWER': ans,
            'CITED_CHUNK_IDS': json.dumps(cited),
            'RETRIEVED_CHUNK_IDS': json.dumps(retrieved_ids),
            'RETRIEVAL_SCORES': json.dumps(retrieved),
            'IS_IDK': bool(idk),
            'PROMPT_VERSION': params['prompt_version'],
            'MODEL': params['model'],
            'ANSWERED_AT': datetime.now(timezone.utc).replace(tzinfo=None),
        })
    result = pd.DataFrame(rows)
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: question_answers
  upstream_asset_key: answers_parsed
  resource_key: snowflake_resource
  database: SUPPORT
  table: QUESTION_ANSWERS
  if_exists: upsert
  upsert_key_columns: [QUESTION_ID]
  group_name: support_qa
DCC_YAML

mkdir -p "$DEFS/sql_check"
cat > "$DEFS/sql_check/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SqlCheckComponent
attributes:
  check_name: cited_chunks_in_retrieved_set
  asset_key: question_answers
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
  sql: |
    SELECT COUNT(*) = 0
    FROM SUPPORT.PUBLIC.QUESTION_ANSWERS
    WHERE ANSWERED_AT >= DATEADD('hour', -24, SYSDATE())
      AND ARRAY_SIZE(ARRAY_EXCEPT(PARSE_JSON(CITED_CHUNK_IDS), PARSE_JSON(RETRIEVED_CHUNK_IDS))) > 0
DCC_YAML

mkdir -p "$DEFS/sql_check_2"
cat > "$DEFS/sql_check_2/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SqlCheckComponent
attributes:
  check_name: idk_rate_at_most_10_pct
  asset_key: question_answers
  connection_string_env_var: SNOWFLAKE_SQLALCHEMY_URL
  sql: |
    SELECT COALESCE(AVG(IFF(IS_IDK, 1, 0)), 0) <= 0.10
    FROM SUPPORT.PUBLIC.QUESTION_ANSWERS
    WHERE ANSWERED_AT >= DATEADD('hour', -24, SYSDATE())
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: daily_support_qa
  cron_expression: "0 6 * * *"
  asset_keys: [open_questions, question_answers_raw, answers_parsed, question_answers]
  default_status: RUNNING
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
ask OPENAI_API_KEY 'used by RAG Pipeline' 1
ask PGVECTOR_URL 'used by RAG Pipeline' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
