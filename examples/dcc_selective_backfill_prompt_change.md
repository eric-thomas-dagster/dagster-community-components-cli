# Selective backfill after a prompt change: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Canvas-hard (prompt 25 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_selective_backfill_prompt_change_demo.sh`](./setup_dcc_selective_backfill_prompt_change_demo.sh)  
**Components:** `snowflake_resource`, `database_query`, `litellm_batch_completion`, `python_asset`, `slack_approval_gate`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> We changed the prompt for the ticket_summary asset from v2 to v3. Re-run only the daily partitions from the last 12 months where either the input tickets changed since the last materialization or the partition was produced with prompt v2. Skip everything else. Show how many partitions were re-run, how many were skipped, and the total LLM cost of the backfill.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Snowflake table holding the tickets (database.schema.table)?
- Which columns hold ticket id, ticket text, and last-modified timestamp? → **ticket_id, body, updated_at**
- Which Slack channel ID gets the backfill report?
- Which LLM model for summaries? → **anthropic/claude-haiku-5-5**
- Should the backfill need human approval before launching (with a dry-run count first)? → **Yes**

## What the agent built

Nothing was returned for the Snowflake table or the Slack channel, so I used sample values (TICKETS_DB.SUPPORT.TICKETS, C0123ABCDEF) that you must replace. The project has a daily-partitioned `ticket_summary` (v3 prompt, Haiku). A Snowflake ledger plus a per-day `MAX(updated_at)` check classifies each of the last 12 months as stale (input changed or prompt v2) or skipped. A dry-run count goes to Slack for approval. On approval a backfill re-runs only the stale partitions, then posts re-run count, skipped count and total LLM cost.

| Component | Why |
|---|---|
| `snowflake_resource` | Registers the Snowflake connection that the ledger sink writes through; credentials come from env vars only. |
| `database_query` | Three instances: daily ticket source, the summary ledger written via sinks, and a SQL-side staleness classifier covering both rules (prompt v2, input changed). |
| `litellm_batch_completion` | Runs the v3 summary prompt per ticket with Claude Haiku on daily partitions; it tracks cost per run. |
| `python_asset` | Builds the stale-partition plan, the dry-run text, and the backfill launcher that waits for the backfill and reports count, skips and cost. |
| `slack_approval_gate` | Human-in-the-loop step: posts the dry-run counts to Slack, and only an approval reaction launches the backfill; a rejection launches nothing. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Replace the sample values you didn't supply: table TICKETS_DB.SUPPORT.TICKETS (and its TICKET_SUMMARY_LEDGER), Slack channel C0123ABCDEF (the ID is at the bottom of the channel's details), approver user U0123ABCDEF, and the warehouse/role/database/schema.
- Assumed `created_at` exists and defines each ticket's daily partition, alongside the `ticket_id`, `body`, `updated_at` you gave. Changed input = `MAX(updated_at)` for that day is later than the ledger's `summarized_at`.
- `litellm_batch_completion` has no `prompt_version` metadata field, so v3 is stamped as an asset tag plus a ledger row (day, prompt_version, model, summarized_at). Seed the ledger once with historical partitions as `v2`; partitions with no ledger row count as skipped. For native per-run prompt-version, model, token and cost metadata, swap in `agentic_pipeline` (`version: v3`); I couldn't verify its source fields here.
- Backfill launch, polling and cost summing use Dagster+ GraphQL (`launchPartitionBackfill`, `latestMaterializationByPartition`). These queries are unvalidated against your deployment. The `cost_usd` and `tokens` metadata labels are assumed, so check the labels `ticket_summary` actually emits.
- I replaced Per Partition Backfill Job, Python Callable Job and Slack Notification Job with python_asset logic, because the partition list is computed at run time. Install `snowflake-sqlalchemy` and `requests` for the code location. Add `ticket_summary_ledger` to your daily job so new partitions get ledger rows.
- Env vars: SNOWFLAKE_SQLALCHEMY_URL, SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, ANTHROPIC_API_KEY, SLACK_BOT_TOKEN, DAGSTER_PLUS_GRAPHQL_URL, DAGSTER_PLUS_USER_TOKEN. The bot polls the channel and must be invited to it.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_selective_backfill_prompt_change_demo.sh -o setup_dcc_selective_backfill_prompt_change_demo.sh
bash setup_dcc_selective_backfill_prompt_change_demo.sh            # or: bash setup_dcc_selective_backfill_prompt_change_demo.sh my_project_name
cd selective_backfill_prompt_change && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_ACCOUNT` | Snowflake Resource |  |
| `SNOWFLAKE_USER` | Snowflake Resource |  |
| `SNOWFLAKE_PASSWORD` | Snowflake Resource | yes |
| `SNOWFLAKE_SQLALCHEMY_URL` | Database Query | yes |
| `ANTHROPIC_API_KEY` | Litellm Batch Completion | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Snowflake Resource** (`snowflake_resource`)

```yaml
type: dagster_community_components.SnowflakeResourceComponent
attributes:
  resource_key: snowflake_resource
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse: COMPUTE_WH
  role: TRANSFORMER
  database: TICKETS_DB
  schema_name: SUPPORT
```

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: tickets_by_day
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  partition_type: daily
  partition_start: "2025-01-01"
  group_name: ticket_summary
  query: |
    SELECT ticket_id, body, updated_at, created_at
    FROM TICKETS_DB.SUPPORT.TICKETS
    WHERE TO_DATE(created_at) = :partition_date
---
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: ticket_summary_ledger
  deps: [ticket_summary]
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  partition_type: daily
  partition_start: "2025-01-01"
  group_name: ticket_summary
  query: |
    SELECT TO_DATE(:partition_date) AS day,
           'v3' AS prompt_version,
           'anthropic/claude-haiku-5-5' AS model,
           CURRENT_TIMESTAMP() AS summarized_at
  sinks:
    - kind: table
      resource_key: snowflake_resource
      table: TICKET_SUMMARY_LEDGER
      schema: SUPPORT
      if_exists: append
      mode: upsert_on_match
      match: [day]
---
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: ticket_input_freshness
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  group_name: ticket_summary_backfill
  query: |
    WITH days AS (
      SELECT TO_DATE(created_at) AS day,
             MAX(updated_at) AS max_updated_at,
             COUNT(*) AS n_tickets
      FROM TICKETS_DB.SUPPORT.TICKETS
      WHERE created_at >= DATEADD(month, -12, CURRENT_DATE)
        AND TO_DATE(created_at) < CURRENT_DATE
      GROUP BY 1
    )
    SELECT TO_VARCHAR(d.day) AS day, d.n_tickets, l.prompt_version, l.summarized_at,
      CASE WHEN l.day IS NULL THEN 'never_materialized'
           WHEN l.prompt_version = 'v2' OR d.max_updated_at > l.summarized_at THEN 'stale'
           ELSE 'up_to_date' END AS status,
      CASE WHEN l.day IS NULL THEN NULL
           WHEN l.prompt_version = 'v2' AND d.max_updated_at > l.summarized_at THEN 'prompt_v2+input_changed'
           WHEN l.prompt_version = 'v2' THEN 'prompt_v2'
           WHEN d.max_updated_at > l.summarized_at THEN 'input_changed' END AS reason
    FROM days d
    LEFT JOIN TICKETS_DB.SUPPORT.TICKET_SUMMARY_LEDGER l ON l.day = d.day
    ORDER BY d.day
```

**Litellm Batch Completion** (`litellm_batch_completion`)

```yaml
type: dagster_community_components.LitellmBatchCompletionComponent
attributes:
  asset_name: ticket_summary
  upstream_asset_key: tickets_by_day
  text_column: body
  output_column: summary
  model: anthropic/claude-haiku-5-5
  api_key_env_var: ANTHROPIC_API_KEY
  system_prompt: "Prompt v3. Summarize the support ticket in two sentences: the customer's problem, then the current status or ask. No preamble."
  max_tokens: 300
  max_workers: 8
  partition_type: daily
  partition_start: "2025-01-01"
  partition_date_column: created_at
  group_name: ticket_summary
  asset_tags:
    prompt_version: v3
    llm_model: anthropic_claude-haiku-5-5
  retry_policy_max_retries: 2
```

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: backfill_plan
  group_name: ticket_summary_backfill
  inputs:
    freshness: ticket_input_freshness
  params:
    est_cost_per_partition_usd: 0.05
  code: |
    df = freshness.copy()
    df.columns = [c.lower() for c in df.columns]
    stale = df[df["status"] == "stale"]
    skipped = df[df["status"] != "stale"]
    result = {
        "partitions": stale["day"].tolist(),
        "reasons": stale.set_index("day")["reason"].to_dict(),
        "n_rerun": int(len(stale)),
        "n_skipped": int(len(skipped)),
        "n_skipped_never_materialized": int((df["status"] == "never_materialized").sum()),
        "est_cost_usd": round(len(stale) * float(params["est_cost_per_partition_usd"]), 2),
    }
---
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: backfill_plan_text
  group_name: ticket_summary_backfill
  inputs:
    plan: backfill_plan
  code: |
    by = {}
    for r in plan["reasons"].values():
        by[r] = by.get(r, 0) + 1
    result = (
        "*ticket_summary prompt v3 backfill (dry run)*\n"
        "Would re-run " + str(plan["n_rerun"]) + " daily partitions, skip " + str(plan["n_skipped"])
        + " (" + str(plan["n_skipped_never_materialized"]) + " never materialized).\n"
        "Reasons: " + str(by) + "\n"
        "Estimated LLM cost: $" + str(plan["est_cost_usd"]) + "\n"
        "React :white_check_mark: to launch, :x: to cancel."
    )
---
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: ticket_summary_backfill
  group_name: ticket_summary_backfill
  timeout_seconds: 14400
  inputs:
    plan: backfill_plan
  params:
    assets: [ticket_summary, ticket_summary_ledger]
    cost_key: cost_usd
    tokens_key: tokens
    slack_channel: C0123ABCDEF
  code: |
    import os, time, requests
    URL = os.environ["DAGSTER_PLUS_GRAPHQL_URL"]
    HDR = {"Dagster-Cloud-Api-Token": os.environ["DAGSTER_PLUS_USER_TOKEN"], "Content-Type": "application/json"}

    def gql(q, v=None):
        r = requests.post(URL, json={"query": q, "variables": v or {}}, headers=HDR, timeout=60)
        r.raise_for_status()
        d = r.json()
        if d.get("errors"):
            raise RuntimeError(d["errors"])
        return d["data"]

    def slack(text):
        requests.post("https://slack.com/api/chat.postMessage",
                      headers={"Authorization": "Bearer " + os.environ["SLACK_BOT_TOKEN"]},
                      json={"channel": params["slack_channel"], "text": text}, timeout=30)

    parts = plan["partitions"]
    if not parts:
        slack("ticket_summary v3 backfill: nothing to re-run (" + str(plan["n_skipped"]) + " skipped).")
        result = {"n_rerun": 0, "n_skipped": plan["n_skipped"], "cost_usd": 0.0}
    else:
        m = "mutation($p: LaunchBackfillParams!){ launchPartitionBackfill(backfillParams:$p){ __typename ... on LaunchBackfillSuccess{ backfillId } ... on PythonError{ message } } }"
        out = gql(m, {"p": {"assetSelection": [{"path": [a]} for a in params["assets"]], "partitionNames": parts}})["launchPartitionBackfill"]
        if out["__typename"] != "LaunchBackfillSuccess":
            raise RuntimeError(str(out))
        bid = out["backfillId"]
        sq = "query($id:String!){ partitionBackfillOrError(backfillId:$id){ __typename ... on PartitionBackfill{ status } } }"
        while True:
            status = gql(sq, {"id": bid})["partitionBackfillOrError"]["status"]
            if status not in ("REQUESTED", "CANCELING", "FAILING"):
                break
            time.sleep(30)
        cq = "query($key:[String!]!,$parts:[String!]!){ assetNodeOrError(assetKey:{path:$key}){ ... on AssetNode { latestMaterializationByPartition(partitions:$parts){ metadataEntries{ label ... on FloatMetadataEntry{floatValue} ... on IntMetadataEntry{intValue} } } } } }"
        cost, tokens = 0.0, 0
        for i in range(0, len(parts), 100):
            mats = gql(cq, {"key": ["ticket_summary"], "parts": parts[i:i + 100]})["assetNodeOrError"]["latestMaterializationByPartition"]
            for mat in mats:
                for e in (mat or {}).get("metadataEntries", []):
                    v = e.get("floatValue", e.get("intValue"))
                    if v is None:
                        continue
                    if e["label"] == params["cost_key"]:
                        cost += float(v)
                    elif e["label"] == params["tokens_key"]:
                        tokens += int(v)
        slack("*ticket_summary v3 backfill " + status + "* (id " + bid + ")\nRe-run: " + str(len(parts))
              + " partitions | Skipped: " + str(plan["n_skipped"]) + "\nLLM cost: $" + format(cost, ".4f")
              + " | tokens: " + str(tokens))
        result = {"backfill_id": bid, "status": status, "n_rerun": len(parts), "n_skipped": plan["n_skipped"], "cost_usd": round(cost, 4), "tokens": tokens}
```

**Slack Approval Gate** (`slack_approval_gate`)

```yaml
type: dagster_community_components.SlackApprovalGateComponent
attributes:
  asset_name: backfill_approval
  upstream_asset_key: backfill_plan_text
  target: run_request
  slack_channel: C0123ABCDEF
  approver_allowlist: [U0123ABCDEF]
  required_approvers: 1
  timeout_hours: 24
  on_timeout: reject
  run_request_mode: asset_selection
  run_request_asset_selection: [ticket_summary_backfill]
  run_request_on_reject: false
  group_name: ticket_summary_backfill
```

</details>

## How it was tested

- Agent time: 222s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 116s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
