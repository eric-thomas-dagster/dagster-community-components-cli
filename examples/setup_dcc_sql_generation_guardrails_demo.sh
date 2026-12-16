#!/usr/bin/env bash
# Example "dcc_sql_generation_guardrails" from dagster-community-components-cli/examples/dcc_sql_generation_guardrails.md.
# Scaffold built by the DCC agent (dagster-component-ui.vercel.app/dcc-agent) from this request:
# Build a pipeline that takes natural-language business questions from Snowflake table
# analytics.questions and has an agent write SQL against our dbt semantic layer only. Before
# running, do an EXPLAIN and estimate the cost; if the estimate exceeds 5 credits, pause for human
# approval. Run approved queries with a 60-second timeout and read-only role. Store question, SQL,
# cost estimate, row count and result sample. Add a check that fails if any query touches a table
# outside the ANALYTICS schema.
#
# The pipeline reads pending questions from analytics.questions and has Claude write SQL against
# the ANALYTICS schema only. Each query gets a static guard and an EXPLAIN-based credit estimate.
# Queries over 5 credits wait for a Slack approval. The rest run immediately under
# READONLY_ANALYST with a 60s timeout. Question, SQL, estimate, row count and a 5-row sample go to
# ANALYTICS_AUDIT.QUERY_RESULTS, and a check fails if any query touched a table outside ANALYTICS.
#
# Before the first run, check these assumptions:
# - Slack channel ID and approver user ID were left blank, so the snippet uses placeholders
# (C0123ABCDEF, U0123ABCDEF); replace them. Approval is one decision per batch. The approved run
# uses the latest sql_estimates, and an empty batch still posts a harmless 'nothing to approve'
# message.
# - Create ANALYTICS_AUDIT.QUERY_RESULTS once before the first run. Columns: question_id,
# question_text, sql, tables_touched, explain_objects, bytes_assigned, partitions_assigned,
# est_credits, status, detail, run_status, row_count, result_sample, query_id, executed_at,
# approved. The intake query's NOT EXISTS needs it. Also confirm the sink accepts the dotted
# schema.table name, or set the schema on the writer connection. The writer role SQLAGENT_WRITER
# is an assumed name.
# - Snowflake gives no credit figure from EXPLAIN, so est_credits = credits_per_hour ×
# bytesAssigned ÷ scan_bytes_per_sec ÷ 3600. The defaults (2 credits/hour, 200 MB/s) are guesses;
# calibrate them against QUERY_HISTORY. The semantic layer is treated as the ANALYTICS schema. The
# guard parses SQL with sqlglot and rejects anything that is not a single SELECT inside ANALYTICS,
# and READONLY_ANALYST should only have SELECT there.
# - The agentic_pipeline source fields (kind: database, database_url_env_var, query) and the
# output_schema shape were written from the schema summary, not a full spec. Run `dg check defs`,
# or the validate_pipeline authoring tool, to confirm them. The execute_approved snippet needs the
# execute_queries code body pasted in; only its params differ.
# - Env vars: SNOWFLAKE_URL (snowflake://user:pass@account/db/ANALYTICS?warehouse=WH, used for
# intake, the checks and the Python assets), SNOWFLAKE_ACCOUNT/USER/PASSWORD (sink),
# ANTHROPIC_API_KEY, SLACK_BOT_TOKEN. The bot polls the channel, so no public URL is needed;
# invite it to the channel.
# - Left out to stay lean: a cron_schedule (the pipeline runs on demand), a failure_alert_sensor
# for Slack alerts when the check fails, and a dbt freshness check on the semantic layer. Add them
# if you want them.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-sql_generation_guardrails}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas' 'pandas>=1.5.0' 'requests' 'slack_sdk>=3.0' 'snowflake-connector-python[pandas]>=3.4.0' 'sqlalchemy' 'sqlalchemy>=1.4'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: sqlq
  group_name: nl_sql_agent
  source:
    kind: database
    database_url_env_var: SNOWFLAKE_URL
    query: |
      SELECT TO_JSON(OBJECT_CONSTRUCT(
        'semantic_catalog', (SELECT LISTAGG(table_name || '.' || column_name || ' ' || data_type, '; ') WITHIN GROUP (ORDER BY table_name, ordinal_position) FROM information_schema.columns WHERE table_schema = 'ANALYTICS'),
        'questions', (SELECT ARRAY_AGG(OBJECT_CONSTRUCT('question_id', question_id, 'question_text', question_text)) FROM (SELECT q.question_id, q.question_text FROM analytics.questions q WHERE NOT EXISTS (SELECT 1 FROM analytics_audit.query_results r WHERE r.question_id = q.question_id) ORDER BY q.created_at LIMIT 20))
      )) AS payload
  steps:
    - id: sql_gen
      op: extract
      version: sqlgen-v1
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_tokens: 8000
      system_prompt: |
        You write Snowflake SQL for business questions. Use ONLY the tables and columns listed in semantic_catalog (the dbt semantic layer, schema ANALYTICS), always schema-qualified as ANALYTICS.<table>. One read-only SELECT (CTEs allowed) per question, no DDL/DML, no invented columns, add LIMIT 1000 unless the result is an aggregate. If a question cannot be answered from the catalog, return an empty sql string.
      prompt_template: |
        Input JSON (semantic_catalog and questions):
        {text}
        Return one entry per question, echoing question_id and question_text.
      output_schema:
        type: object
        properties:
          queries:
            type: array
            items:
              type: object
              properties:
                question_id: {type: string}
                question_text: {type: string}
                sql: {type: string}
              required: [question_id, question_text, sql]
        required: [queries]
  outputs:
    assets: [sql_gen]
  policy:
    budget:
      max_cost_usd: 1.0
      max_llm_calls: 3
DCC_YAML

mkdir -p "$DEFS/python_asset"
cat > "$DEFS/python_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: sql_estimates
  group_name: nl_sql_agent
  inputs:
    gen: sqlq_sql_gen
  params:
    role: READONLY_ANALYST
    timeout_s: 60
    approval_credits: 5.0
    credits_per_hour: 2
    scan_bytes_per_sec: 200000000
  timeout_seconds: 300
  code: |
    import json, os
    import pandas as pd
    import snowflake.connector
    import sqlglot
    from sqlglot import exp
    from sqlalchemy.engine import make_url

    u = make_url(os.environ["SNOWFLAKE_URL"])
    DB = u.database.split("/")[0].upper()

    def find_queries(o):
        if isinstance(o, dict):
            if isinstance(o.get("queries"), list):
                return o["queries"]
            for v in o.values():
                r = find_queries(v)
                if r is not None:
                    return r
        elif isinstance(o, str):
            try:
                return find_queries(json.loads(o))
            except Exception:
                return None
        return None

    def analyse(sql):
        try:
            trees = [t for t in sqlglot.parse(sql, read="snowflake") if t is not None]
        except Exception as e:
            return [], "blocked_unsafe", f"parse_error: {e}"
        if len(trees) != 1:
            return [], "blocked_unsafe", "not_a_single_statement"
        t = trees[0]
        if not isinstance(t, (exp.Select, exp.Union)):
            return [], "blocked_unsafe", "not_a_select"
        bad = (exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Merge, exp.Command)
        if any(isinstance(n, bad) for n in t.walk()):
            return [], "blocked_unsafe", "contains_write_or_ddl"
        ctes = {c.alias_or_name.upper() for c in t.find_all(exp.CTE)}
        touched = []
        for tb in t.find_all(exp.Table):
            if not tb.name:
                continue
            if not tb.db and tb.name.upper() in ctes:
                continue
            touched.append(f"{(tb.catalog or DB).upper()}.{(tb.db or 'ANALYTICS').upper()}.{tb.name.upper()}")
        outside = [x for x in touched if x.split(".")[1] != "ANALYTICS" or x.split(".")[0] != DB]
        if outside:
            return touched, "blocked_schema", "outside ANALYTICS: " + ", ".join(outside)
        return touched, "ok", ""

    def plan_objects(o, acc):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "objects" and isinstance(v, list):
                    acc.update(str(x) for x in v)
                else:
                    plan_objects(v, acc)
        elif isinstance(o, list):
            for v in o:
                plan_objects(v, acc)

    conn = snowflake.connector.connect(
        account=u.host, user=u.username, password=u.password, database=DB,
        schema="ANALYTICS", warehouse=u.query.get("warehouse"), role=params["role"],
        session_parameters={"STATEMENT_TIMEOUT_IN_SECONDS": params["timeout_s"], "QUERY_TAG": "nl_sql_agent"},
    )
    cur = conn.cursor()
    rows = []
    for q in find_queries(gen) or []:
        sql = (q.get("sql") or "").strip().rstrip(";")
        row = {"question_id": str(q.get("question_id")), "question_text": q.get("question_text"), "sql": sql,
               "tables_touched": "[]", "explain_objects": "[]", "bytes_assigned": 0, "partitions_assigned": 0,
               "est_credits": 0.0, "status": "", "detail": ""}
        if not sql:
            row.update(status="blocked_unsafe", detail="empty_sql (unanswerable from semantic layer)")
            rows.append(row)
            continue
        touched, status, detail = analyse(sql)
        row.update(tables_touched=json.dumps(touched), status=status, detail=detail)
        if status == "ok":
            try:
                cur.execute("EXPLAIN USING JSON " + sql)
                plan = json.loads(cur.fetchone()[0])
                g = plan.get("GlobalStats", {})
                b = int(g.get("bytesAssigned", 0))
                objs = set()
                plan_objects(plan, objs)
                est = round(params["credits_per_hour"] * (b / params["scan_bytes_per_sec"]) / 3600, 4)
                row.update(bytes_assigned=b, partitions_assigned=int(g.get("partitionsAssigned", 0)),
                           est_credits=est, explain_objects=json.dumps(sorted(objs)),
                           status="needs_approval" if est > params["approval_credits"] else "ready")
            except Exception as e:
                row.update(status="explain_failed", detail=str(e)[:500])
        rows.append(row)
    conn.close()
    cols = ["question_id", "question_text", "sql", "tables_touched", "explain_objects", "bytes_assigned",
            "partitions_assigned", "est_credits", "status", "detail"]
    result = pd.DataFrame(rows, columns=cols)
---
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: approval_request
  group_name: nl_sql_agent
  inputs:
    estimates: sql_estimates
  params:
    approval_credits: 5.0
  code: |
    pend = estimates[estimates["status"] == "needs_approval"]
    if pend.empty:
        result = "No queries exceed the approval threshold; nothing to approve."
    else:
        lines = [f"*{len(pend)} query(ies) estimated above {params['approval_credits']} credits*"]
        for r in pend.to_dict("records"):
            lines.append(f"- `{r['question_id']}` ~{r['est_credits']} credits ({int(r['bytes_assigned']):,} bytes)\nQ: {r['question_text']}\n```{r['sql'][:1500]}```")
        result = "\n".join(lines)
---
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: execute_queries
  group_name: nl_sql_agent
  inputs:
    estimates: sql_estimates
  params:
    role: READONLY_ANALYST
    timeout_s: 60
    max_rows_counted: 100000
    execute_statuses: [ready]
    only_executable: false
    approved: false
  timeout_seconds: 900
  code: |
    import json, os
    from datetime import datetime, timezone
    import pandas as pd
    import snowflake.connector
    from sqlalchemy.engine import make_url

    u = make_url(os.environ["SNOWFLAKE_URL"])
    conn = snowflake.connector.connect(
        account=u.host, user=u.username, password=u.password, database=u.database.split("/")[0],
        schema="ANALYTICS", warehouse=u.query.get("warehouse"), role=params["role"],
        session_parameters={"STATEMENT_TIMEOUT_IN_SECONDS": params["timeout_s"], "QUERY_TAG": "nl_sql_agent"},
    )
    cur = conn.cursor()
    extra = ["run_status", "row_count", "result_sample", "query_id", "executed_at", "approved"]
    out = []
    for r in estimates.to_dict("records"):
        run_it = r["status"] in params["execute_statuses"]
        if params["only_executable"] and not run_it:
            continue
        r.update(row_count=None, result_sample=None, query_id=None, executed_at=None, approved=params["approved"])
        r["run_status"] = "pending_approval" if r["status"] == "needs_approval" else r["status"]
        if run_it:
            try:
                cur.execute(r["sql"], timeout=params["timeout_s"])
                r["query_id"] = cur.sfqid
                names = [c[0] for c in cur.description]
                n, sample = 0, []
                while True:
                    b = cur.fetchmany(1000)
                    if not b:
                        break
                    if len(sample) < 5:
                        sample += [dict(zip(names, x)) for x in b[: 5 - len(sample)]]
                    n += len(b)
                    if n >= params["max_rows_counted"]:
                        break
                r.update(row_count=n, result_sample=json.dumps(sample, default=str), run_status="executed",
                         executed_at=datetime.now(timezone.utc).isoformat())
            except Exception as e:
                r.update(run_status="failed", detail=str(e)[:500])
        out.append(r)
    conn.close()
    result = pd.DataFrame(out, columns=list(estimates.columns) + extra)
---
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: execute_approved
  group_name: nl_sql_agent
  inputs:
    estimates: sql_estimates
  params:
    role: READONLY_ANALYST
    timeout_s: 60
    max_rows_counted: 100000
    execute_statuses: [needs_approval]
    only_executable: true
    approved: true
  timeout_seconds: 900
  code: |
    # identical body to execute_queries (copy it here); params above switch it to approved-only mode
DCC_YAML

mkdir -p "$DEFS/slack_approval_gate"
cat > "$DEFS/slack_approval_gate/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: sql_approval
  group_name: nl_sql_agent
  target: run_request
  upstream_asset_key: approval_request
  slack_channel: C0123ABCDEF            # placeholder: channel ID
  approver_allowlist: [U0123ABCDEF]     # placeholder: approver Slack user ID(s)
  required_approvers: 1
  timeout_hours: 24
  on_timeout: reject
  message_template: |
    {upstream_text}
    React {approve_emoji} to run these queries, {reject_emoji} to reject.
  run_request_mode: asset_selection
  run_request_asset_selection: [execute_approved, store_approved_results]
  run_request_on_reject: false
DCC_YAML

mkdir -p "$DEFS/dataframe_to_snowflake"
cat > "$DEFS/dataframe_to_snowflake/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: store_results
  upstream_asset_key: execute_queries
  table: ANALYTICS_AUDIT.QUERY_RESULTS
  role: SQLAGENT_WRITER
  if_exists: upsert
  upsert_key_columns: [question_id]
  merge_schema: true
  group_name: nl_sql_agent
---
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: store_approved_results
  upstream_asset_key: execute_approved
  table: ANALYTICS_AUDIT.QUERY_RESULTS
  role: SQLAGENT_WRITER
  if_exists: upsert
  upsert_key_columns: [question_id]
  merge_schema: true
  group_name: nl_sql_agent
DCC_YAML

mkdir -p "$DEFS/sql_check"
cat > "$DEFS/sql_check/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.SqlCheckComponent
attributes:
  asset_key: store_results
  connection_string_env_var: SNOWFLAKE_URL
  severity_override: ERROR
  sql: |
    SELECT COUNT(*) = 0 AS only_analytics_schema
    FROM ANALYTICS_AUDIT.QUERY_RESULTS r,
         LATERAL FLATTEN(input => PARSE_JSON(r.tables_touched)) f
    WHERE SPLIT_PART(f.value::string, '.', 2) <> 'ANALYTICS'
       OR SPLIT_PART(f.value::string, '.', 1) <> CURRENT_DATABASE()
---
type: dagster_community_components.SqlCheckComponent
attributes:
  asset_key: store_approved_results
  connection_string_env_var: SNOWFLAKE_URL
  severity_override: ERROR
  sql: |
    SELECT COUNT(*) = 0 AS only_analytics_schema
    FROM ANALYTICS_AUDIT.QUERY_RESULTS r,
         LATERAL FLATTEN(input => PARSE_JSON(r.tables_touched)) f
    WHERE SPLIT_PART(f.value::string, '.', 2) <> 'ANALYTICS'
       OR SPLIT_PART(f.value::string, '.', 1) <> CURRENT_DATABASE()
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
ask SNOWFLAKE_URL 'used by Agentic Pipeline' 1
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
