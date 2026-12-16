#!/usr/bin/env bash
# Example "dcc_judge_verifiers_off_switch" from dagster-community-components-cli/examples/dcc_judge_verifiers_off_switch.md.
# Scaffold built by Claude Code with the dagster-community-components skill from this request:
# Add two LLM-judge verifiers to the checkpoint gate: one that checks the answer addresses the
# question actually asked, and one that checks the time period and units in the answer match the
# question. Keep the deterministic checks always on. Make the judge verifiers switchable off with
# the CHECKPOINT_JUDGE_ENABLED environment variable without redeploying. Run the same 20 questions
# with judges on and off and report acceptance rate, rejected reasons and LLM cost for each.
#
# Twenty evaluation questions from a Snowflake table are each answered by an agentic_pipeline
# agent (one static partition per question). The agent uses governed Snowflake metric tools and
# must submit its answer to the checkpoint gate. The gate always runs its 5 deterministic
# verifiers plus two blocking LLM judges: does the answer address the question asked, and do the
# time period and units match it. Each judge logs model, prompt version, tokens and cost. Setting
# CHECKPOINT_JUDGE_ENABLED=false in the deployment turns the judges off with no YAML change. A
# python_asset reads the checkpoint ledger and compares acceptance rate, rejected reasons and
# judge LLM cost for the judges-on and judges-off runs.
#
# Before the first run, check these assumptions:
# - Warehouse is Snowflake: SNOWFLAKE_ACCOUNT / SNOWFLAKE_USER / SNOWFLAKE_PASSWORD for the metric
# tools, SNOWFLAKE_SQLALCHEMY_URL (snowflake-sqlalchemy URL) for the questions query and
# numbers_reproduce. Placeholders: database ANALYTICS, schema MARTS, warehouse ANALYST_WH.
# - The 20 questions live in a Snowflake table
# ANALYTICS.EVAL.CHECKPOINT_EVAL_QUESTIONS(question_id, question) with ids q01..q20 (placeholder
# table; replace with yours). Each agent partition reads its own row, so both runs use exactly the
# same questions.
# - Context repo placeholder: acme-analytics/analytics-context (tables/ and metrics/ YAML under
# context/), token in CONTEXT_REPO_GITHUB_TOKEN. It drives the agent's metric tools,
# metric_definitions_source (definition_file_matches) and context_sha_source kind github
# (context_is_current).
# - numbers_reproduce uses reproduction_source kind sql against a placeholder metric-values table
# ANALYTICS.METRICS.METRIC_VALUES(metric_name, metric_value). checkpoint's kind
# context_sql_tool_server reproduction only supports duckdb_path, not a Snowflake warehouse (gap),
# so it can't re-run the context repo's metric SQL directly. Replace the query with one that
# reproduces your metrics.
# - Ledger on S3: s3://acme-dagster-checkpoints/metric_answer (us-east-1), AWS credentials from
# AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY or the run's IAM role. Judge results are cached under
# its .judge_cache/ prefix.
# - Models: the agent runs on anthropic/claude-sonnet-5-5 and both judges on
# anthropic/claude-haiku-5-5 (the cheap model, since the judges are the switchable cost), with
# ANTHROPIC_API_KEY. minimum_score 0.7. Both judges are blocking, so a judge failure rejects the
# answer (set severity: warning to only flag it).
# - Judge prompt versions: answers_question_v1 and period_units_v1. They are logged as
# llm/prompt_version with llm/model, llm/input_tokens, llm/output_tokens and llm/cost_usd on each
# judge check result and in each ledger entry. The agent step logs analyst_answer_v1 and
# agentic_cost_usd/tokens on checkpoint_eval_answer.
# - Off-switch: judge_enabled stays true in YAML. Setting CHECKPOINT_JUDGE_ENABLED=false (or
# off/0/no) in the deployment's environment turns the judges off on the next run; the 5
# deterministic verifiers always run. In Dagster+ set it under Deployment > Environment variables.
# No code or YAML change or image rebuild is needed, though a code-location reload may be needed
# before new runs pick up the value (not verified).
# - WORKAROUND for a component bug: when checkpoint registers its own MCP resource
# (mcp_server_resource_key), it writes CHECKPOINT_JUDGE_ENABLED=true into the subprocess env from
# YAML, and agentic_pipeline's stdio env lets that override the inherited process env. So the
# env-var off-switch would NOT reach submit_artifact: the judges would still be called and billed
# at submission time. The agent step therefore declares the checkpoint MCP server inline (python
# -m dagster_community_components.assets.ai.checkpoint.component) with the same CHECKPOINT_* JSON
# settings and without CHECKPOINT_JUDGE_ENABLED. Those JSON blobs duplicate checkpoint/defs.yaml
# (verified equal at build time) and must be kept in sync until the component is fixed.
# - How to run the comparison (not run here): 1) with CHECKPOINT_JUDGE_ENABLED=true, backfill all
# 20 partitions of checkpoint_eval_answer; the checkpoint sensor materializes each artifact. 2)
# set CHECKPOINT_JUDGE_ENABLED=false and backfill the same 20 partitions again. 3) materialize
# judge_on_off_comparison. It sorts ledger entries into judges_on and judges_off (the judges'
# 'disabled' detail marks off runs) and reports per mode: acceptance rate (final attempt per run),
# rejected reasons (failed verifier counts), and judge LLM cost and tokens summed over all
# attempts.
# - Cost caveats: the report's LLM cost is judge cost from the ledger (the real spend at
# submission). The artifact asset's own judge checks usually show 0 cost because they hit the
# judge cache. Agent cost per mode is agentic_cost_usd on the checkpoint_eval_answer partitions;
# python_asset can't read the Dagster instance, so it isn't summed into the report. Re-running the
# judges-on batch with identical answers hits the judge cache (0 cost): clear .judge_cache/ for a
# fair cost figure. Set the report's params.since to the start of the comparison.
# - judge_on_off_comparison has no automation condition: materialize it by hand after both
# batches. The agent asset has the blocking checkpoint gate in always_require_artifact mode, so a
# run without an accepted artifact fails its check.
# - Dummy values only in .env (gitignored); nothing was materialized and no outside service was
# contacted.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-judge_verifiers_off}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'anyio>=4.9,<4.15' 'duckdb' 'fsspec' 'jsonschema>=4.0.0' 'litellm>=1.30.0' 'mcp>=1.30,<3' 'pandas>=1.5.0' 'pandas>=2.0.0' 'pyarrow>=10.0.0' 'pydantic' 'pyyaml' 'requests' 'sqlalchemy>=1.4' 'sqlalchemy>=2.0.0' 'sqlglot>=28.0.0,<31'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/database_query"
cat > "$DEFS/database_query/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: checkpoint_eval_questions
  group_name: checkpoint_eval
  description: The fixed set of 20 evaluation questions (q01-q20) run with the judge verifiers on and off.
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  query: "SELECT question_id, question FROM ANALYTICS.EVAL.CHECKPOINT_EVAL_QUESTIONS ORDER BY question_id"
  kinds: [snowflake]
  include_preview_metadata: true
DCC_YAML

mkdir -p "$DEFS/context_sql_tool_server"
cat > "$DEFS/context_sql_tool_server/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.ContextSqlToolServerComponent
attributes:
  resource_key: context_sql_tools
  context_repo: acme-analytics/analytics-context
  context_ref: main
  context_path: context
  context_github_token_env_var: CONTEXT_REPO_GITHUB_TOKEN
  warehouse: snowflake
  snowflake_account_env_var: SNOWFLAKE_ACCOUNT
  snowflake_user_env_var: SNOWFLAKE_USER
  snowflake_password_env_var: SNOWFLAKE_PASSWORD
  snowflake_database: ANALYTICS
  snowflake_schema: MARTS
  snowflake_warehouse: ANALYST_WH
  allow: [context_status, list_metrics, list_tables, describe_table, run_metric]
  mcp_server_resource_key: context_sql_mcp
DCC_YAML

mkdir -p "$DEFS/agentic_pipeline"
cat > "$DEFS/agentic_pipeline/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: checkpoint_eval
  group_name: checkpoint_eval
  description: Answers one of the 20 evaluation questions with governed Snowflake metric tools and submits the answer to the checkpoint gate.
  partition_type: static
  partition_values: [q01, q02, q03, q04, q05, q06, q07, q08, q09, q10, q11, q12, q13, q14, q15, q16, q17, q18, q19, q20]
  backfill_policy: multi_run
  source:
    kind: database
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    query: "SELECT question_id, question FROM ANALYTICS.EVAL.CHECKPOINT_EVAL_QUESTIONS WHERE question_id = {partition_key}"
    row_limit: 1
  steps:
    - id: answer
      op: tool_use_loop
      description: Agent answer for one evaluation question, gated by the metric_answer checkpoint.
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      version: analyst_answer_v1
      max_tokens: 8000
      max_iterations: 15
      system_prompt: |
        You are a data analyst. Answer the question in the table you are given using ONLY the governed metric tools.
        1. Call list_metrics, pick the defined metric that matches the question, and call run_metric with the
           group_by and filters the question implies (respect the exact time period and grain it asks for).
        2. Write a one-paragraph answer that states every number you cite, with its unit and the time period.
        3. Call submit_artifact with: question (only the question text), answer, metric, definition_from
           (from run_metric), numbers_cited, context_commit (context_sha from run_metric), group_by_filters.
        4. If submit_artifact returns accepted=false, read its feedback, fix the answer and submit again (at most 2 retries).
        Call finalize when done, with the final answer and whether it was accepted.
      prompt_template: "Question to answer:\n{text}"
      mcp_servers:
        - server_resource_key: context_sql_mcp
        - name: checkpoint_tools
          type: stdio
          command: [python, -m, dagster_community_components.assets.ai.checkpoint.component]
          env:
            CHECKPOINT_LEDGER: s3://acme-dagster-checkpoints/metric_answer
            CHECKPOINT_LEDGER_OPTIONS: '{"client_kwargs": {"region_name": "us-east-1"}}'
            CHECKPOINT_METRIC_DEFINITIONS_SOURCE: '{"context_repo": "acme-analytics/analytics-context", "context_ref": "main", "context_path": "context", "context_github_token_env_var": "CONTEXT_REPO_GITHUB_TOKEN"}'
            CHECKPOINT_REPRODUCTION_SOURCE: '{"kind": "sql", "database_url_env_var": "SNOWFLAKE_SQLALCHEMY_URL", "sql": "SELECT metric_value FROM ANALYTICS.METRICS.METRIC_VALUES WHERE metric_name = ''{metric}''"}'
            CHECKPOINT_CONTEXT_SHA_SOURCE: '{"kind": "github", "repo": "acme-analytics/analytics-context", "ref": "main", "token_env_var": "CONTEXT_REPO_GITHUB_TOKEN"}'
            CHECKPOINT_JUDGE_VERIFIERS: '[{"name": "answers_the_question_asked", "criterion": "The answer directly addresses the exact question that was asked (the same metric, entity, breakdown and comparison the question requests), rather than a related or easier question. Score low if it answers a different question, answers only part of it, or substitutes another metric.", "minimum_score": 0.7, "model": "anthropic/claude-haiku-5-5", "api_key_env_var": "ANTHROPIC_API_KEY", "prompt_version": "answers_question_v1", "severity": "blocking"}, {"name": "period_and_units_match", "criterion": "The time period (e.g. month, quarter, fiscal year, trailing 7 days, date range) and the units (currency, percent vs. percentage points, counts, thousands/millions) stated in the answer match the ones the question asks for. Score low if the period is shifted or different, the grain differs (weekly vs. monthly), or units are missing, mixed or mislabelled.", "minimum_score": 0.7, "model": "anthropic/claude-haiku-5-5", "api_key_env_var": "ANTHROPIC_API_KEY", "prompt_version": "period_units_v1", "severity": "blocking"}]'
      required_tool_calls: [checkpoint_tools__submit_artifact]
  outputs:
    assets: [answer]
DCC_YAML

mkdir -p "$DEFS/checkpoint"
cat > "$DEFS/checkpoint/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: metric_answer
  upstream_asset_key: checkpoint_eval_questions
  gated_asset_keys: [checkpoint_eval_answer]
  gate_mode_overrides:
    checkpoint_eval_answer: always_require_artifact
  ledger: s3://acme-dagster-checkpoints/metric_answer
  ledger_options:
    region_name: us-east-1
  metric_definitions_source:
    context_repo: acme-analytics/analytics-context
    context_ref: main
    context_path: context
    context_github_token_env_var: CONTEXT_REPO_GITHUB_TOKEN
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "SELECT metric_value FROM ANALYTICS.METRICS.METRIC_VALUES WHERE metric_name = '{metric}'"
  context_sha_source:
    kind: github
    repo: acme-analytics/analytics-context
    ref: main
    token_env_var: CONTEXT_REPO_GITHUB_TOKEN
  judge_enabled: true
  judge_verifiers:
    - name: answers_the_question_asked
      criterion: "The answer directly addresses the exact question that was asked (the same metric, entity, breakdown and comparison the question requests), rather than a related or easier question. Score low if it answers a different question, answers only part of it, or substitutes another metric."
      minimum_score: 0.7
      model: anthropic/claude-haiku-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      prompt_version: answers_question_v1
      severity: blocking
    - name: period_and_units_match
      criterion: "The time period (e.g. month, quarter, fiscal year, trailing 7 days, date range) and the units (currency, percent vs. percentage points, counts, thousands/millions) stated in the answer match the ones the question asks for. Score low if the period is shifted or different, the grain differs (weekly vs. monthly), or units are missing, mixed or mislabelled."
      minimum_score: 0.7
      model: anthropic/claude-haiku-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      prompt_version: period_units_v1
      severity: blocking
  group_name: checkpoint_eval
DCC_YAML

mkdir -p "$DEFS/python_asset"
cat > "$DEFS/python_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: judge_on_off_comparison
  group_name: checkpoint_eval
  description: Compares the 20-question runs with CHECKPOINT_JUDGE_ENABLED on and off - acceptance rate, rejected reasons and judge LLM cost - read from the checkpoint ledger.
  deps: [metric_answer_accepted, checkpoint_eval_answer]
  timeout_seconds: 300
  params:
    ledger: s3://acme-dagster-checkpoints/metric_answer
    storage_options:
      client_kwargs:
        region_name: us-east-1
    judge_names: [answers_the_question_asked, period_and_units_match]
    since: "2026-12-01T00:00:00+00:00"
  code: |
    import json
    from collections import Counter, defaultdict
    import fsspec
    import pandas as pd

    fs, root = fsspec.core.url_to_fs(params["ledger"], **(params.get("storage_options") or {}))
    entries = []
    for path in fs.glob(f"{root}/*.json"):
        with fs.open(path, "r") as f:
            e = json.loads(f.read())
        if e.get("submitted_at", "") >= params.get("since", ""):
            entries.append(e)

    judges = params["judge_names"]

    def mode_of(e):
        details = [str((e.get("verdict") or {}).get(j, {}).get("detail", "")) for j in judges]
        return "judges_off" if details and all("disabled" in d for d in details) else "judges_on"

    runs = defaultdict(list)
    for e in entries:
        runs[(mode_of(e), e["run_id"])].append(e)

    rows = []
    for (mode, run_id), attempts in runs.items():
        attempts.sort(key=lambda a: a.get("attempt", 0))
        final = attempts[-1]
        failed = [n for n, v in (final.get("verdict") or {}).items() if not v.get("passed")]
        cost = in_tok = out_tok = 0.0
        for a in attempts:
            for n in judges:
                llm = ((a.get("verdict") or {}).get(n) or {}).get("llm") or {}
                cost += float(llm.get("llm/cost_usd") or llm.get("cost_usd") or 0)
                in_tok += float(llm.get("llm/input_tokens") or llm.get("input_tokens") or 0)
                out_tok += float(llm.get("llm/output_tokens") or llm.get("output_tokens") or 0)
        rows.append({
            "mode": mode, "run_id": run_id, "question": (final.get("artifact") or {}).get("question"),
            "attempts": len(attempts), "accepted": final.get("flavor") != "failure", "flavor": final.get("flavor"),
            "final_failed_checks": ", ".join(failed),
            "ever_rejected_by": ", ".join(sorted({n for a in attempts for n, v in (a.get("verdict") or {}).items() if not v.get("passed")})),
            "judge_cost_usd": round(cost, 6), "judge_input_tokens": int(in_tok), "judge_output_tokens": int(out_tok),
        })
    df = pd.DataFrame(rows)

    summary = {}
    for mode in ("judges_on", "judges_off"):
        sub = df[df["mode"] == mode] if len(df) else df
        n = int(len(sub))
        reasons = Counter()
        for s in (sub["final_failed_checks"] if n else []):
            reasons.update([x for x in s.split(", ") if x])
        summary[mode] = {
            "questions": n,
            "accepted": int(sub["accepted"].sum()) if n else 0,
            "acceptance_rate": round(float(sub["accepted"].mean()), 3) if n else None,
            "rejected_reasons": dict(reasons),
            "judge_llm_cost_usd": round(float(sub["judge_cost_usd"].sum()), 6) if n else 0.0,
            "judge_input_tokens": int(sub["judge_input_tokens"].sum()) if n else 0,
            "judge_output_tokens": int(sub["judge_output_tokens"].sum()) if n else 0,
        }

    lines = ["| mode | questions | accepted | acceptance rate | rejected reasons | judge LLM cost (USD) |", "|---|---|---|---|---|---|"]
    for mode, s in summary.items():
        rr = "; ".join(f"{k}: {v}" for k, v in s["rejected_reasons"].items()) or "none"
        lines.append(f"| {mode} | {s['questions']} | {s['accepted']} | {s['acceptance_rate']} | {rr} | {s['judge_llm_cost_usd']} |")

    result = df
    metadata = {
        "summary": summary,
        "comparison": "\n".join(lines),
        "acceptance_rate_judges_on": summary["judges_on"]["acceptance_rate"] or 0.0,
        "acceptance_rate_judges_off": summary["judges_off"]["acceptance_rate"] or 0.0,
        "judge_llm_cost_usd_on": summary["judges_on"]["judge_llm_cost_usd"],
        "judge_llm_cost_usd_off": summary["judges_off"]["judge_llm_cost_usd"],
    }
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
ask SNOWFLAKE_SQLALCHEMY_URL 'used by Database Query' 1
ask CONTEXT_REPO_GITHUB_TOKEN 'used by Context SQL Tool Server' 1
ask SNOWFLAKE_ACCOUNT 'used by Context SQL Tool Server' 0
ask SNOWFLAKE_USER 'used by Context SQL Tool Server' 0
ask SNOWFLAKE_PASSWORD 'used by Context SQL Tool Server' 1
ask ANTHROPIC_API_KEY 'used by Agentic Pipeline' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
