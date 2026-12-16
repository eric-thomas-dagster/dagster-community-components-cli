# SQL generation with guardrails: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Medium (prompt 14 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_sql_generation_guardrails_demo.sh`](./setup_dcc_sql_generation_guardrails_demo.sh)  
**Components:** `agentic_pipeline`, `python_asset`, `slack_approval_gate`, `dataframe_to_snowflake`, `sql_check`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Build a pipeline that takes natural-language business questions from Snowflake table analytics.questions and has an agent write SQL against our dbt semantic layer only. Before running, do an EXPLAIN and estimate the cost; if the estimate exceeds 5 credits, pause for human approval. Run approved queries with a 60-second timeout and read-only role. Store question, SQL, cost estimate, row count and result sample. Add a check that fails if any query touches a table outside the ANALYTICS schema.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Which Slack channel ID should approval requests go to?
- Which Slack user IDs may approve queries over 5 credits, and how many must approve? → **1 approver**
- Where is the dbt semantic layer in Snowflake? Which ANALYTICS views/tables may the agent query? → **All tables/views in the ANALYTICS schema**
- What are the names of your Snowflake database, warehouse, and read-only role for query execution? → **Database from SNOWFLAKE_URL; role READONLY_ANALYST**
- How does analytics.questions mark rows to process (id and question column names, status/processed column)? → **columns question_id, question_text, created_at; process all rows not yet in the results table**
- Where should results be stored? → **Snowflake table ANALYTICS_AUDIT.QUERY_RESULTS**

## What the agent built

The pipeline reads pending questions from analytics.questions and has Claude write SQL against the ANALYTICS schema only. Each query gets a static guard and an EXPLAIN-based credit estimate. Queries over 5 credits wait for a Slack approval. The rest run immediately under READONLY_ANALYST with a 60s timeout. Question, SQL, estimate, row count and a 5-row sample go to ANALYTICS_AUDIT.QUERY_RESULTS, and a check fails if any query touched a table outside ANALYTICS.

| Component | Why |
|---|---|
| `agentic_pipeline` | One extract step reads pending questions plus the ANALYTICS column catalog and returns SQL as structured JSON. Prompt version, model, tokens and cost land as asset metadata automatically. |
| `python_asset` | Inline Python does the deterministic work: sqlglot guard, EXPLAIN credit estimate, Slack text, and read-only execution with a 60s timeout (two execute instances: auto and approved). |
| `slack_approval_gate` | Human-in-the-loop step: posts over-threshold SQL and estimates to Slack and, on one approver's reaction, launches only the approved execution and sink assets. A rejection launches nothing. |
| `dataframe_to_snowflake` | Stores question, SQL, cost estimate, row count and result sample. Upserting on question_id lets an approved run replace its earlier pending_approval row. |
| `sql_check` | Fails if any stored query touched a table outside ANALYTICS (or another database), including queries the guard blocked before execution. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Slack channel ID and approver user ID were left blank, so the snippet uses placeholders (C0123ABCDEF, U0123ABCDEF); replace them. Approval is one decision per batch. The approved run uses the latest sql_estimates, and an empty batch still posts a harmless 'nothing to approve' message.
- Create ANALYTICS_AUDIT.QUERY_RESULTS once before the first run. Columns: question_id, question_text, sql, tables_touched, explain_objects, bytes_assigned, partitions_assigned, est_credits, status, detail, run_status, row_count, result_sample, query_id, executed_at, approved. The intake query's NOT EXISTS needs it. Also confirm the sink accepts the dotted schema.table name, or set the schema on the writer connection. The writer role SQLAGENT_WRITER is an assumed name.
- Snowflake gives no credit figure from EXPLAIN, so est_credits = credits_per_hour × bytesAssigned ÷ scan_bytes_per_sec ÷ 3600. The defaults (2 credits/hour, 200 MB/s) are guesses; calibrate them against QUERY_HISTORY. The semantic layer is treated as the ANALYTICS schema. The guard parses SQL with sqlglot and rejects anything that is not a single SELECT inside ANALYTICS, and READONLY_ANALYST should only have SELECT there.
- The agentic_pipeline source fields (kind: database, database_url_env_var, query) and the output_schema shape were written from the schema summary, not a full spec. Run `dg check defs`, or the validate_pipeline authoring tool, to confirm them. The execute_approved snippet needs the execute_queries code body pasted in; only its params differ.
- Env vars: SNOWFLAKE_URL (snowflake://user:pass@account/db/ANALYTICS?warehouse=WH, used for intake, the checks and the Python assets), SNOWFLAKE_ACCOUNT/USER/PASSWORD (sink), ANTHROPIC_API_KEY, SLACK_BOT_TOKEN. The bot polls the channel, so no public URL is needed; invite it to the channel.
- Left out to stay lean: a cron_schedule (the pipeline runs on demand), a failure_alert_sensor for Slack alerts when the check fails, and a dbt freshness check on the semantic layer. Add them if you want them.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_sql_generation_guardrails_demo.sh -o setup_dcc_sql_generation_guardrails_demo.sh
bash setup_dcc_sql_generation_guardrails_demo.sh            # or: bash setup_dcc_sql_generation_guardrails_demo.sh my_project_name
cd sql_generation_guardrails && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_URL` | Agentic Pipeline | yes |
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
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
```

**Python Asset** (`python_asset`)

```yaml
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
```

**Slack Approval Gate** (`slack_approval_gate`)

```yaml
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
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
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
```

**SQL Check** (`sql_check`)

```yaml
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
```

</details>

## How it was tested

- Agent time: 186s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 84s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
