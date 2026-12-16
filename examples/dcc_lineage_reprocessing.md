# Lineage-driven reprocessing: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Hard (prompt 22 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_lineage_reprocessing_demo.sh`](./setup_dcc_lineage_reprocessing_demo.sh)  
**Components:** `python_asset`, `human_approval_gate`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> The raw_orders asset had bad data for partitions 2026-11-10 through 2026-11-12, now fixed. Find every downstream asset partition that depended on those three days, including LLM-generated assets like order_risk_summary and weekly_exec_brief. Re-run only those partitions in dependency order. Produce a report asset listing every re-materialized partition and how its output changed compared with the previous version.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- Which Slack channel ID gets the alerts and approval request? → **none**
- Snowflake database.schema for the diff report and snapshot tables? → **ANALYTICS.DAGSTER_REPORTS**
- How are order_risk_summary and weekly_exec_brief partitioned? → **Daily and weekly (brief)**
- Trigger the backfill manually (partition range as run config) or from a sensor? → **Manual**
- Which Dagster+ asset keys and code location hold the downstream assets, and who approves? → **raw_orders downstream, approvers from SLACK_APPROVER_IDS env var**

## What the agent built

The scaffold is a manual, five-step chain: impact plan, Snowflake snapshot, human approval, one dependency-ordered Dagster+ backfill, then a before/after report written to ANALYTICS.DAGSTER_REPORTS. You said no Slack channel, so I dropped the Slack components and used the file-token Human Approval Gate (approval tokens in S3). Nothing here has been run.

| Component | Why |
|---|---|
| `python_asset` | Four inline-Python assets: lineage walk and partition mapping, pre-rerun Snowflake snapshot, backfill launch and poll via Dagster+ GraphQL, and the diff report. |
| `human_approval_gate` | Dagster human-in-the-loop step: the backfill runs only after an approval token exists in S3 (rerun_approval.json with approved:true, approver, reason). |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Slack is dropped: you gave no channel, so there are no Slack alerts and no Slack approval. Approval is a JSON token in S3 (RERUN_APPROVAL_DIR, e.g. s3://bucket/rerun-approvals) holding approver and reason. SLACK_APPROVER_IDS is not used, so restrict who can write to that S3 prefix with IAM. To use Slack later, swap the gate for slack_approval_gate and add a channel ID.
- Placeholders to replace: the Snowflake table names, partition columns and text columns under `targets`, in both rerun_before_snapshot and rerun_diff_report. The `llm_metadata_labels` must match the metadata keys your order_risk_summary and weekly_exec_brief steps emit. The defaults are agentic_pipeline's keys (agentic_prompt_version, agentic_step_cost_usd, agentic_step_tokens, model_fingerprint).
- Env vars: DAGSTER_GRAPHQL_URL (https://<org>.dagster.cloud/<deployment>/graphql), DAGSTER_API_TOKEN, SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, optional SNOWFLAKE_WAREHOUSE and SNOWFLAKE_ROLE, RERUN_APPROVAL_DIR, and optional RERUN_START and RERUN_END (they override the 2026-11-10 to 2026-11-12 defaults). The project must also have requests, snowflake-connector-python[pandas], fsspec and s3fs installed, and the Python Asset subprocess is assumed to inherit the environment.
- Manual flow: set the dates, then materialize rerun_impact_plan, rerun_before_snapshot and rerun_approval_gate in that order. The gate stays approval_pending until the token is written. After that, materialize rerun_execute_backfill and rerun_diff_report. The executor deletes the token after launch so it can't approve a later rerun. The DAG itself doesn't enforce the order.
- A single backfill built with partitionsByAssets re-runs the partitions in dependency order. Daily assets map to the same day. Weekly assets map to the containing Sunday-start week, so 2026-11-10 to 2026-11-12 gives 2026-11-08. Partitions that were never materialized are built too, and unpartitioned downstream assets are listed under skipped_unpartitioned and not re-run.
- No new LLM step is added; the order_risk_summary and weekly_exec_brief assets are your own. The report pulls prompt version, model, tokens and cost from each re-run's materialization metadata. If you want an LLM-written change narrative, add an agentic_pipeline step, which logs those fields itself. Row pairing in the diff is approximate: rows are sorted and compared in order.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_lineage_reprocessing_demo.sh -o setup_dcc_lineage_reprocessing_demo.sh
bash setup_dcc_lineage_reprocessing_demo.sh            # or: bash setup_dcc_lineage_reprocessing_demo.sh my_project_name
cd lineage_reprocessing && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `RERUN_APPROVAL_DIR` | Human Approval Gate |  |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: rerun_impact_plan
  group_name: rerun
  description: Walks the Dagster+ asset graph downstream of raw_orders and maps the fixed days to every downstream partition key (daily to same day, weekly to containing week).
  timeout_seconds: 120
  params:
    root_asset: raw_orders
    start: "2026-11-10"
    end: "2026-11-12"
    week_start_weekday: 6   # Sunday (Python Monday=0); matches Dagster's default weekly partitions
  code: |
    import os, uuid, datetime as dt, requests
    d0 = dt.date.fromisoformat(os.environ.get("RERUN_START", params["start"]))
    d1 = dt.date.fromisoformat(os.environ.get("RERUN_END", params["end"]))
    days = [d0 + dt.timedelta(i) for i in range((d1 - d0).days + 1)]
    q = "{ assetNodes { assetKey { path } dependedByKeys { path } partitionDefinition { description } } }"
    r = requests.post(os.environ["DAGSTER_GRAPHQL_URL"], json={"query": q},
                      headers={"Dagster-Cloud-Api-Token": os.environ["DAGSTER_API_TOKEN"]}, timeout=60)
    r.raise_for_status()
    nodes = {"/".join(n["assetKey"]["path"]): n for n in r.json()["data"]["assetNodes"]}
    root = params["root_asset"]
    depth, stack = {root: 0}, [root]
    while stack:
        k = stack.pop()
        for c in nodes.get(k, {"dependedByKeys": []})["dependedByKeys"]:
            c = "/".join(c["path"])
            if depth.get(c, -1) < depth[k] + 1:
                depth[c] = depth[k] + 1
                stack.append(c)
    def keys_for(desc):
        desc = (desc or "").lower()
        if desc.startswith("daily"):
            return sorted({d.isoformat() for d in days})
        if desc.startswith("weekly"):
            off = params["week_start_weekday"]
            return sorted({(d - dt.timedelta((d.weekday() - off) % 7)).isoformat() for d in days})
        if desc.startswith("monthly"):
            return sorted({d.replace(day=1).isoformat() for d in days})
        return []
    plan, skipped = [], []
    for k in sorted(depth, key=lambda x: (depth[x], x)):
        if k == root:
            continue
        desc = ((nodes.get(k) or {}).get("partitionDefinition") or {}).get("description")
        keys = keys_for(desc)
        (plan if keys else skipped).append({"asset_key": k, "depth": depth[k], "partitions": keys, "partition_definition": desc})
    result = {"rerun_id": uuid.uuid4().hex[:12], "root_asset": root, "start": str(d0), "end": str(d1),
              "plan": plan, "skipped_unpartitioned": skipped}
---
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: rerun_before_snapshot
  group_name: rerun
  description: Copies the current rows of every affected partition into ANALYTICS.DAGSTER_REPORTS.RERUN_SNAPSHOT before anything is recomputed.
  timeout_seconds: 900
  inputs:
    impact: rerun_impact_plan
  params:
    targets:
      order_risk_summary:
        table: ANALYTICS.PUBLIC.ORDER_RISK_SUMMARY
        partition_column: ORDER_DATE
        text_columns: [SUMMARY]
      weekly_exec_brief:
        table: ANALYTICS.PUBLIC.WEEKLY_EXEC_BRIEF
        partition_column: WEEK_START
        text_columns: [BRIEF]
  code: |
    import os
    import snowflake.connector as sf
    c = sf.connect(account=os.environ["SNOWFLAKE_ACCOUNT"], user=os.environ["SNOWFLAKE_USER"],
                   password=os.environ["SNOWFLAKE_PASSWORD"], warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE"),
                   role=os.environ.get("SNOWFLAKE_ROLE"), database="ANALYTICS", schema="DAGSTER_REPORTS")
    cur = c.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS RERUN_SNAPSHOT (RERUN_ID STRING, ASSET_KEY STRING, PARTITION_KEY STRING, ROW_JSON VARIANT, CAPTURED_AT TIMESTAMP_NTZ)")
    rid, n = impact["rerun_id"], {}
    for s in impact["plan"]:
        t = params["targets"].get(s["asset_key"])
        if not t:
            continue
        col = t["partition_column"]
        keys = ",".join("'%s'" % k for k in s["partitions"])
        cur.execute(
            f"INSERT INTO RERUN_SNAPSHOT SELECT %s, %s, TO_VARCHAR({col}), OBJECT_CONSTRUCT_KEEP_NULL(*), CURRENT_TIMESTAMP() "
            f"FROM {t['table']} WHERE TO_VARCHAR({col}) IN ({keys})", (rid, s["asset_key"]))
        n[s["asset_key"]] = cur.rowcount
    result = {"plan": impact, "snapshotted_rows": n}
---
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: rerun_execute_backfill
  group_name: rerun
  description: After approval, launches ONE Dagster+ backfill over exactly the planned partitions (Dagster orders it by asset dependencies) and waits for it to finish.
  timeout_seconds: 7200
  inputs:
    gated: rerun_approval_gate
  params:
    poll_timeout_seconds: 6900
    reason: raw_orders_bad_data_2026-11-10_to_12_fixed
  code: |
    import os, time, datetime as dt, requests
    plan = inputs["gated"]["plan"]
    url = os.environ["DAGSTER_GRAPHQL_URL"]
    hdr = {"Dagster-Cloud-Api-Token": os.environ["DAGSTER_API_TOKEN"]}
    def gql(q, v=None):
        r = requests.post(url, json={"query": q, "variables": v or {}}, headers=hdr, timeout=60)
        r.raise_for_status()
        d = r.json()
        if d.get("errors"):
            raise RuntimeError(d["errors"])
        return d["data"]
    steps = [s for s in plan["plan"] if s["partitions"]]
    path = lambda s: {"path": s["asset_key"].split("/")}
    p = {"assetSelection": [path(s) for s in steps],
         "partitionsByAssets": [{"assetKey": path(s), "partitions": {"range": {"start": s["partitions"][0], "end": s["partitions"][-1]}}} for s in steps],
         "tags": [{"key": "rerun/id", "value": plan["rerun_id"]}, {"key": "rerun/reason", "value": params["reason"]}]}
    d = gql("mutation($p: LaunchBackfillParams!){ launchPartitionBackfill(backfillParams:$p){ __typename ... on LaunchBackfillSuccess { backfillId } ... on PythonError { message } } }", {"p": p})["launchPartitionBackfill"]
    if d["__typename"] != "LaunchBackfillSuccess":
        raise RuntimeError(d)
    bid = d["backfillId"]
    try:  # consume the approval token so it cannot approve a later rerun
        import fsspec
        fs, pth = fsspec.core.url_to_fs(os.environ["RERUN_APPROVAL_DIR"].rstrip("/") + "/rerun_approval.json")
        fs.rm(pth)
    except Exception:
        pass
    deadline, status = time.time() + params["poll_timeout_seconds"], None
    while time.time() < deadline:
        s = gql("query($id:String!){ partitionBackfillOrError(backfillId:$id){ __typename ... on PartitionBackfill { status } ... on PythonError { message } } }", {"id": bid})["partitionBackfillOrError"]
        status = s.get("status")
        if status in ("COMPLETED", "COMPLETED_SUCCESS", "COMPLETED_FAILED", "FAILED", "CANCELED"):
            break
        time.sleep(20)
    if status not in ("COMPLETED", "COMPLETED_SUCCESS"):
        raise RuntimeError(f"backfill {bid} ended with status {status}")
    result = {"plan": plan, "backfill_id": bid, "status": status, "finished_at": dt.datetime.utcnow().isoformat()}
---
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: rerun_diff_report
  group_name: rerun
  description: One row per re-materialized partition - before/after row counts, changed columns, text similarity for LLM text, and prompt version / model / tokens / cost of the rerun. Appended to ANALYTICS.DAGSTER_REPORTS.RERUN_REPORT.
  timeout_seconds: 1800
  inputs:
    executed: rerun_execute_backfill
  params:
    llm_assets: [order_risk_summary, weekly_exec_brief]
    llm_metadata_labels: [agentic_prompt_version, agentic_step_cost_usd, agentic_step_tokens, model_fingerprint]
    targets:
      order_risk_summary:
        table: ANALYTICS.PUBLIC.ORDER_RISK_SUMMARY
        partition_column: ORDER_DATE
        text_columns: [SUMMARY]
      weekly_exec_brief:
        table: ANALYTICS.PUBLIC.WEEKLY_EXEC_BRIEF
        partition_column: WEEK_START
        text_columns: [BRIEF]
  code: |
    import os, json, difflib, datetime as dt, requests, pandas as pd
    from collections import Counter
    import snowflake.connector as sf
    from snowflake.connector.pandas_tools import write_pandas
    ex = inputs["executed"]
    plan = ex["plan"]
    rid = plan["rerun_id"]
    c = sf.connect(account=os.environ["SNOWFLAKE_ACCOUNT"], user=os.environ["SNOWFLAKE_USER"],
                   password=os.environ["SNOWFLAKE_PASSWORD"], warehouse=os.environ.get("SNOWFLAKE_WAREHOUSE"),
                   role=os.environ.get("SNOWFLAKE_ROLE"), database="ANALYTICS", schema="DAGSTER_REPORTS")
    cur = c.cursor()
    def llm_meta(asset, k):
        q = ("query($k:[AssetKeyInput!]!,$p:[String!]){ assetNodes(assetKeys:$k){ assetMaterializations(partitions:$p, limit:1){ "
             "runId metadataEntries { label ... on TextMetadataEntry{text} ... on FloatMetadataEntry{floatValue} ... on IntMetadataEntry{intValue} } } } }")
        try:
            r = requests.post(os.environ["DAGSTER_GRAPHQL_URL"], json={"query": q, "variables": {"k": [{"path": asset.split("/")}], "p": [k]}},
                              headers={"Dagster-Cloud-Api-Token": os.environ["DAGSTER_API_TOKEN"]}, timeout=60)
            m = r.json()["data"]["assetNodes"][0]["assetMaterializations"][0]
        except Exception:
            return {}
        out = {"llm_run_id": m["runId"]}
        for e in m["metadataEntries"]:
            if e["label"] in params["llm_metadata_labels"]:
                vals = [v for v in (e.get("text"), e.get("floatValue"), e.get("intValue")) if v is not None]
                out["llm_" + e["label"]] = str(vals[0]) if vals else None
        return out
    rows = []
    for s in plan["plan"]:
        a, t = s["asset_key"], params["targets"].get(s["asset_key"])
        for k in s["partitions"]:
            row = {"rerun_id": rid, "backfill_id": ex["backfill_id"], "asset_key": a, "partition_key": k, "change_status": "no_snapshot_configured"}
            if t:
                cur.execute("SELECT TO_JSON(ROW_JSON) FROM RERUN_SNAPSHOT WHERE RERUN_ID=%s AND ASSET_KEY=%s AND PARTITION_KEY=%s", (rid, a, k))
                before = sorted(x[0] for x in cur.fetchall())
                col = t["partition_column"]
                cur.execute(f"SELECT TO_JSON(OBJECT_CONSTRUCT_KEEP_NULL(*)) FROM {t['table']} WHERE TO_VARCHAR({col}) = %s", (k,))
                after = sorted(x[0] for x in cur.fetchall())
                cb, ca = Counter(before), Counter(after)
                row.update(rows_before=len(before), rows_after=len(after),
                           rows_removed=sum((cb - ca).values()), rows_added=sum((ca - cb).values()),
                           change_status="new" if not before else ("unchanged" if cb == ca else "changed"))
                if cb != ca:
                    bj, aj = [json.loads(x) for x in before], [json.loads(x) for x in after]
                    cols = set()
                    for x, y in zip(bj, aj):
                        cols |= {kk for kk in set(x) | set(y) if x.get(kk) != y.get(kk)}
                    row["changed_columns"] = ",".join(sorted(cols))
                    for tc in t.get("text_columns", []):
                        bt = "\n".join(str(x.get(tc, "")) for x in bj)
                        at = "\n".join(str(x.get(tc, "")) for x in aj)
                        row["text_similarity"] = round(difflib.SequenceMatcher(None, bt, at).ratio(), 4)
                        row["before_text"], row["after_text"] = bt[:1000], at[:1000]
            if a in params["llm_assets"]:
                row.update(llm_meta(a, k))
            rows.append(row)
    base = ["rerun_id", "backfill_id", "asset_key", "partition_key", "change_status", "rows_before", "rows_after", "rows_added",
            "rows_removed", "changed_columns", "text_similarity", "before_text", "after_text", "llm_run_id"]
    df = pd.DataFrame(rows).reindex(columns=base + ["llm_" + l for l in params["llm_metadata_labels"]])
    df["reported_at"] = dt.datetime.utcnow().isoformat()
    df.columns = [x.upper() for x in df.columns]
    write_pandas(c, df, "RERUN_REPORT", database="ANALYTICS", schema="DAGSTER_REPORTS", auto_create_table=True)
    result = df
```

**Human Approval Gate** (`human_approval_gate`)

```yaml
type: dagster_community_components.HumanApprovalGateComponent
attributes:
  asset_name: rerun_approval_gate
  upstream_asset_key: rerun_before_snapshot
  approval_dir: '{{ env.RERUN_APPROVAL_DIR }}'
  default_approval_key: rerun_approval
  group_name: rerun
  description: Approve the planned partition rerun (see rerun_before_snapshot value) by writing rerun_approval.json {approved, approver, reason} to the approval dir.
```

</details>

## How it was tested

- Agent time: 198s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 71s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
