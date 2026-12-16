#!/usr/bin/env bash
# Example "dcc_cost_capped_batch" from dagster-community-components-cli/examples/dcc_cost_capped_batch.md.
# Scaffold built by Claude Code with the dagster-community-components skill from this request:
# Summarize all 50,000 documents in s3://research/papers/ with an LLM, partitioned by upload
# month. Enforce a hard budget of $200 per calendar month across all runs. When the budget is
# reached, stop launching new partitions, mark remaining ones as pending, and resume automatically
# on the 1st of next month. Show spend to date and remaining budget as asset metadata after every
# run.
#
# paper_documents extracts the text of every paper in s3://research/papers/, and paper_summaries
# (litellm_batch_completion, monthly partitions on upload time) summarizes each paper with Claude
# Haiku. It logs model, prompt version, tokens and cost per partition, and caches results on S3 so
# a retry never pays twice. summarization_budget is an inline python_asset that controls spending
# through the Dagster GraphQL API. It sums this calendar month's llm/cost_usd across all runs,
# launches the oldest pending month only when spend plus an estimate fits under $200 and nothing
# is in flight, and records spend to date, remaining budget, pending partitions and the resume
# date as metadata. It runs after every summaries run (event_automation), every hour, and at 00:05
# UTC on the 1st, when the month's spend resets and launching resumes.
#
# Before the first run, check these assumptions:
# - Model: anthropic/claude-haiku-5-5 (cheapest current Claude, priced in litellm so llm/cost_usd
# is populated). API key from ANTHROPIC_API_KEY. max_tokens 500, temperature 0. Input truncated to
# 30,000 characters per paper through the format spec in prompt_template ({text:.30000}), which
# caps the cost of each document. At roughly $0.01 per paper, $200 covers about 20k papers a
# month, so the 50k-paper corpus takes about 3 months.
# - Upload month = the S3 object's last-modified time (cloud_documents' updated_at). Partitions
# are monthly in UTC from 2023-01-01 (placeholder: set partition_start to the month of the oldest
# upload). With partition_end_offset 0, the current month's uploads are summarized once the month
# closes.
# - Hard cap granularity: the controller launches one partition at a time and only when
# month-to-date spend + estimate <= $200. The estimate is 1.25x the most expensive partition so
# far, or $25 before any data exists. A single partition can still overshoot if it costs more than
# the estimate. Possible component gap: litellm_batch_completion has no max_cost_usd /
# stop-at-budget field to stop mid-partition.
# - Spend is counted from llm/cost_usd metadata on successful paper_summaries materializations. A
# run that fails mid-partition spends money without recording it (the S3 cache means a rerun
# doesn't pay again for rows already done). For exact accounting, reconcile against the provider's
# usage/cost API.
# - 'Pending' partitions are those never attempted. They stay unmaterialized (missing in the UI)
# and are listed in budget/pending_partitions with budget/state=budget_exhausted and
# budget/resumes_on. Failed partitions are listed in budget/failed_partitions and are not
# relaunched automatically, to avoid a spend loop. Re-run them by hand; the cache makes that
# cheap.
# - Spend metadata (budget/spend_to_date_usd, budget/remaining_usd, budget/pct_used, budget/state,
# budget/pending_*) sits on the summarization_budget asset, which event_automation re-materializes
# after every paper_summaries run. Per-run cost/tokens/prompt_version are on each paper_summaries
# partition (llm/*).
# - Do not backfill paper_summaries by hand: that bypasses the budget. Only summarization_budget
# launches partitions, tagging each backfill with budget/launched_by=summarization_budget.
# - The controller needs DAGSTER_GRAPHQL_URL (e.g.
# https://<org>.dagster.cloud/<deployment>/graphql, or http://localhost:3000/graphql locally) and
# DAGSTER_CLOUD_API_TOKEN (a Dagster+ agent/user token that can launch backfills; leave unset for
# OSS). GraphQL queries were validated against the installed dagster-graphql schema. Possible
# component gap: no registry component reads materialization metadata across runs and launches
# partitions under a budget, so this is a python_asset with inline code.
# - S3 credentials via the standard AWS env vars (AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY,
# AWS_DEFAULT_REGION) or an instance role. LLM cache at s3://research/llm-cache/paper_summaries/
# (placeholder: any writable prefix). Bump prompt_version to force fresh summaries.
# - paper_documents is unpartitioned and refreshed on the 1st of each month: cloud_documents
# extracts every file and only then filters by partition, so a partitioned copy would re-extract
# all 50k files per month. Extraction costs compute only, no LLM spend. It needs dlt, pdfplumber,
# python-docx, beautifulsoup4 and s3fs installed. The 50k-document DataFrame goes through the
# default IO manager, so use an S3 IO manager on Dagster+.
# - Schedules and the event_automation sensor default to RUNNING. Times in UTC. Summaries stay in
# the IO manager. Writing them to Snowflake is optional (dataframe_to_snowflake) and was left out
# because the request named no destination. No Slack alert on budget exhaustion was added because
# none was requested.
# - Env vars to set (.env locally, Deployment > Environment variables in Dagster+):
# ANTHROPIC_API_KEY, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_DEFAULT_REGION,
# DAGSTER_GRAPHQL_URL, DAGSTER_CLOUD_API_TOKEN. Nothing was materialized or run live; only dg
# check defs and dg list defs.
#
# Usage: bash this_script.sh [project_dir]
#   DCC_NO_PROMPT=1      don't ask for env vars (set them in .env later)
#   DCC_PACKAGE=<spec>   install dagster-community-components from <spec> (a version pin, git URL or wheel)
set -euo pipefail

PROJECT="${1:-cost_capped_batch}"
fail() { echo "✗ $*" >&2; exit 1; }
command -v uv >/dev/null 2>&1 || fail "uv is required: https://docs.astral.sh/uv/getting-started/installation/"
[ -e "$PROJECT" ] && fail "$PROJECT already exists; pass another directory name"
case "$PROJECT" in [a-zA-Z]*) ;; *) fail "the project name must start with a letter: $PROJECT" ;; esac

uvx create-dagster@latest project "$PROJECT" --uv-sync
cd "$PROJECT"
uv add "${DCC_PACKAGE:-dagster-community-components}" 'beautifulsoup4>=4.12.0' 'croniter' 'dlt[duckdb]>=1.0.0' 'fsspec>=2023.1.0' 'litellm>=1.0.0' 'markitdown[pptx,xlsx,docx,pdf]>=0.1.0' 'pandas>=1.5.0' 'pdfplumber>=0.10.0' 'python-docx>=1.0.0' 'requests' 'requests>=2.28.0' 'tabulate>=0.9.0'
DEFS=$(ls -d src/*/defs | head -1)

mkdir -p "$DEFS/cloud_documents"
cat > "$DEFS/cloud_documents/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CloudDocumentsComponent
attributes:
  asset_name: paper_documents
  provider: s3
  source_path: s3://research/papers/
  group_name: research_summaries
  description: Text of every paper in s3://research/papers/ (pdfplumber/python-docx extraction), one row per document, with updated_at = S3 upload/last-modified time.
  kinds: [s3, python]
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 30
DCC_YAML

mkdir -p "$DEFS/litellm_batch_completion"
cat > "$DEFS/litellm_batch_completion/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.LitellmBatchCompletionComponent
attributes:
  asset_name: paper_summaries
  upstream_asset_key: paper_documents
  text_column: content
  output_column: summary
  model: anthropic/claude-haiku-5-5
  api_key_env_var: ANTHROPIC_API_KEY
  system_prompt: You summarize research papers for a literature review. Be faithful to the paper and never invent results.
  prompt_template: "Summarize this research paper in 5-8 sentences: the question, the method, the main results with numbers, and the limitations.\n\nTitle: {title}\n\n{text:.30000}"
  prompt_version: summary-v1
  cache_uri: s3://research/llm-cache/paper_summaries/
  max_tokens: 500
  temperature: 0.0
  max_workers: 8
  partition_type: monthly
  partition_start: "2023-01-01"
  partition_timezone: UTC
  partition_date_column: updated_at
  group_name: research_summaries
  description: One LLM summary per paper, partitioned by upload month. Launched one partition at a time by summarization_budget, never by a plain backfill.
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 60
DCC_YAML

mkdir -p "$DEFS/python_asset"
cat > "$DEFS/python_asset/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: summarization_budget
  group_name: research_summaries
  description: >-
    Monthly LLM budget controller for paper_summaries. Sums llm/cost_usd from every paper_summaries
    materialization this calendar month (UTC), launches the oldest pending upload-month partition only
    when month-to-date spend plus a cost estimate stays under the cap and nothing is in flight, and
    records spend to date, remaining budget and pending partitions as metadata. When the cap is reached
    it launches nothing; the month rollover resets spend and the next run resumes.
  kinds: [python, budget]
  deps: [paper_summaries]
  timeout_seconds: 300
  params:
    budget_usd: 200.0
    target_asset: paper_summaries
    default_partition_estimate_usd: 25.0
    estimate_safety_factor: 1.25
    launched_by_tag: summarization_budget
  code: |
    import os, json, datetime as dt
    import requests

    url = os.environ["DAGSTER_GRAPHQL_URL"]
    headers = {"Content-Type": "application/json"}
    token = os.environ.get("DAGSTER_CLOUD_API_TOKEN")
    if token:
        headers["Dagster-Cloud-Api-Token"] = token

    def gql(query, variables=None):
        r = requests.post(url, json={"query": query, "variables": variables or {}}, headers=headers, timeout=60)
        r.raise_for_status()
        body = r.json()
        if body.get("errors"):
            raise RuntimeError(json.dumps(body["errors"])[:2000])
        return body["data"]

    budget = float(params["budget_usd"])
    key = {"path": params["target_asset"].split("/")}
    now = dt.datetime.now(dt.timezone.utc)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    next_month = (month_start + dt.timedelta(days=32)).replace(day=1)

    # 1. Spend: every paper_summaries materialization, summed by calendar month of the run.
    mats = gql("""
    query Mats($key: AssetKeyInput!) {
      assetOrError(assetKey: $key) {
        __typename
        ... on Asset {
          assetMaterializations(limit: 100000) {
            partition
            timestamp
            metadataEntries {
              label
              ... on FloatMetadataEntry { floatValue }
              ... on IntMetadataEntry { intValue }
            }
          }
        }
      }
    }""", {"key": key})["assetOrError"].get("assetMaterializations") or []

    def entry(m, label):
        for e in m["metadataEntries"]:
            if e["label"] == label:
                v = e.get("floatValue", e.get("intValue"))
                return float(v) if v is not None else 0.0
        return 0.0

    spend_this_month, cost_by_partition = 0.0, {}
    tokens_in = tokens_out = calls = 0.0
    for m in mats:
        cost = entry(m, "llm/cost_usd")
        ts = dt.datetime.fromtimestamp(float(m["timestamp"]) / 1000, dt.timezone.utc)
        if m.get("partition"):
            cost_by_partition[m["partition"]] = max(cost_by_partition.get(m["partition"], 0.0), cost)
        if ts >= month_start:
            spend_this_month += cost
            tokens_in += entry(m, "llm/input_tokens")
            tokens_out += entry(m, "llm/output_tokens")
            calls += entry(m, "llm/calls_made")
    remaining = max(budget - spend_this_month, 0.0)

    # 2. Partition status: all keys vs materialized / in progress / failed.
    node = gql("""
    query Parts($key: AssetKeyInput!) {
      assetNodeOrError(assetKey: $key) {
        __typename
        ... on AssetNode {
          partitionKeysByDimension { name partitionKeys }
          assetPartitionStatuses {
            __typename
            ... on TimePartitionStatuses { ranges { status startKey endKey } }
          }
        }
      }
    }""", {"key": key})["assetNodeOrError"]
    all_keys = node["partitionKeysByDimension"][0]["partitionKeys"]
    index = {k: i for i, k in enumerate(all_keys)}
    status = {}
    for rng in (node.get("assetPartitionStatuses") or {}).get("ranges") or []:
        for k in all_keys[index[rng["startKey"]]: index[rng["endKey"]] + 1]:
            status[k] = rng["status"]
    done = [k for k in all_keys if status.get(k) == "MATERIALIZED"]
    running = [k for k in all_keys if status.get(k) == "MATERIALIZING"]
    failed = [k for k in all_keys if status.get(k) == "FAILED"]
    pending = [k for k in all_keys if k not in status]

    # 3. In flight: a backfill this controller launched that hasn't finished.
    bfs = gql("""
    query Bfs {
      partitionBackfillsOrError(status: REQUESTED, limit: 50) {
        __typename
        ... on PartitionBackfills { results { id tags { key value } } }
      }
    }""")["partitionBackfillsOrError"].get("results") or []
    in_flight = [b["id"] for b in bfs
                 if any(t["key"] == "budget/launched_by" and t["value"] == params["launched_by_tag"] for t in b["tags"])]

    # 4. Estimate the next partition's cost from the most expensive one so far.
    estimate = (max(cost_by_partition.values()) if cost_by_partition else float(params["default_partition_estimate_usd"]))
    estimate *= float(params["estimate_safety_factor"])

    launched, state = None, "idle"
    if in_flight or running:
        state = "partition_in_flight"
    elif not pending:
        state = "complete" if not failed else "only_failed_partitions_left"
    elif spend_this_month + estimate > budget:
        state = "budget_exhausted"
    else:
        nxt = pending[0]
        res = gql("""
        mutation Launch($p: LaunchBackfillParams!) {
          launchPartitionBackfill(backfillParams: $p) {
            __typename
            ... on LaunchBackfillSuccess { backfillId }
            ... on PythonError { message }
          }
        }""", {"p": {"partitionNames": [nxt], "assetSelection": [key], "fromFailure": False,
                     "tags": [{"key": "budget/launched_by", "value": params["launched_by_tag"]},
                              {"key": "budget/month", "value": month_start.strftime("%Y-%m")}]}})["launchPartitionBackfill"]
        if res["__typename"] != "LaunchBackfillSuccess":
            raise RuntimeError(f"launch of {nxt} failed: {res}")
        launched, state = nxt, "launched"
        pending = pending[1:]

    print(f"{state}: spent ${spend_this_month:.2f} of ${budget:.2f} in {month_start:%Y-%m}; launched={launched}; pending={len(pending)}")
    result = {
        "month": month_start.strftime("%Y-%m"), "budget_usd": budget, "spend_to_date_usd": round(spend_this_month, 4),
        "remaining_budget_usd": round(remaining, 4), "state": state, "launched_partition": launched,
        "pending_partitions": pending, "failed_partitions": failed, "completed_partitions": done,
    }
    metadata = {
        "budget/month": month_start.strftime("%Y-%m"),
        "budget/limit_usd": budget,
        "budget/spend_to_date_usd": round(spend_this_month, 4),
        "budget/remaining_usd": round(remaining, 4),
        "budget/pct_used": round(100 * spend_this_month / budget, 1) if budget else 0.0,
        "budget/next_partition_estimate_usd": round(estimate, 2),
        "budget/state": state,
        "budget/launched_partition": launched or "",
        "budget/resumes_on": next_month.strftime("%Y-%m-%d") if state == "budget_exhausted" else "",
        "budget/pending_count": len(pending),
        "budget/pending_partitions": pending,
        "budget/failed_partitions": failed,
        "budget/completed_count": len(done),
        "llm/input_tokens_this_month": int(tokens_in),
        "llm/output_tokens_this_month": int(tokens_out),
        "llm/calls_this_month": int(calls),
    }
DCC_YAML

mkdir -p "$DEFS/event_automation"
cat > "$DEFS/event_automation/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.EventAutomationComponent
attributes:
  name: summaries_budget_after_each_run
  description: After every paper_summaries partition lands, re-run summarization_budget so spend metadata is current and the next partition launches if the budget allows.
  default_status: RUNNING
  when:
    - type: asset_materialized
      asset_keys: [paper_summaries]
  then:
    - type: materialize
      asset_keys: [summarization_budget]
DCC_YAML

mkdir -p "$DEFS/cron_schedule"
cat > "$DEFS/cron_schedule/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: summarization_budget_hourly
  job_name: summarization_budget_hourly_job
  cron_expression: "15 * * * *"
  execution_timezone: UTC
  asset_keys: [summarization_budget]
  default_status: RUNNING
  description: Safety net. Re-evaluates the monthly LLM budget every hour and launches the next pending month if there is room and nothing is in flight.
DCC_YAML

mkdir -p "$DEFS/cron_schedule_2"
cat > "$DEFS/cron_schedule_2/defs.yaml" <<'DCC_YAML'
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: summaries_monthly_resume
  job_name: summaries_monthly_resume_job
  cron_expression: "5 0 1 * *"
  execution_timezone: UTC
  asset_keys: [paper_documents, summarization_budget]
  default_status: RUNNING
  description: On the 1st of each month (00:05 UTC) re-list s3://research/papers/ so last month's uploads are included, then run summarization_budget, whose spend counter has reset, so pending partitions resume.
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
ask ANTHROPIC_API_KEY 'used by LiteLLM Batch Completion' 1

uv run dg check defs
echo "✓ $PROJECT is ready. Start it with: cd $PROJECT && uv run dg dev"
