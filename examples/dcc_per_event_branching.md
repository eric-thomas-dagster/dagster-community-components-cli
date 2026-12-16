# High-volume, per-event branching: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Latency / conversation (prompt 33 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_per_event_branching_demo.sh`](./setup_dcc_per_event_branching_demo.sh)  
**Components:** `webhook_inbox_sensor`, `agentic_pipeline`, `agent_result_to_dataframe`, `filter`, `slack_message_send`, `human_approval_gate`, `filesystem_monitor`, `pagerduty_resource`, `pagerduty_incident_upsert`, `asset_job`, `python_asset`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> In the fast_lane code location, build a job triggered per incoming webhook event (order placed, order cancelled, payment failed). An agent step classifies the event's risk and routes it: low risk logs only, medium risk posts to Slack, high risk pauses for human approval and creates a PagerDuty incident. Configure in-process, non-isolated runs. Fire 500 events over 5 minutes and report throughput, median latency, failures, and memory use of the code server.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

The agent asked before building; each question was answered with its default:

- How do webhook events reach Dagster? → **JSONL inbox file written by a small receiver**
- Which Slack channel ID gets medium-risk alerts?
- Which PagerDuty service ID and routing key env var should high-risk incidents use? → **PAGERDUTY_API_KEY**
- What makes an event low, medium or high risk? → **order placed = low; order cancelled = medium; payment failed = high**
- Where should the load test run and how should I measure code server memory? → **Local dg dev**

## What the agent built

Webhook events land in a JSONL inbox, and a sensor launches one run per event in a new `fast_lane` code location. gpt-4o-mini classifies each event as low, medium or high. Medium posts to Slack; high waits for an approval token, then opens a PagerDuty incident. Two things need your attention. The in-process executor can't be set from YAML. The throughput, latency and memory figures only come from running the load-test asset yourself, so no results are reported here.

| Component | Why |
|---|---|
| `webhook_inbox_sensor` | Polls the receiver's JSONL inbox and launches one run per event, registering each event_id as a dynamic partition. |
| `agentic_pipeline` | One LLM step classifies each event's risk; cost, tokens and prompt version/hash are logged as asset metadata automatically. |
| `agent_result_to_dataframe` | Turns the classification dict into a one-row DataFrame (label in `text`, event id in `partition_key`) for the routing filters. |
| `filter` | Deterministic routing: keep the row only on its branch (medium or high). Low-risk rows are kept in `risk_row` and logged only. |
| `slack_message_send` | Posts one message per medium-risk event; an empty frame for other risks sends nothing. |
| `human_approval_gate` | Dagster-native human-in-the-loop step: stays pending until `<event_id>.json` with approved:true lands, then passes the high-risk row through. |
| `filesystem_monitor` | Watches the approval directory; a new token launches the approval job for that event's partition. |
| `pagerduty_resource` | Registers PagerDuty credentials from env vars for the incident sink. |
| `pagerduty_incident_upsert` | Creates the incident for an approved high-risk event; incident_key = event id makes retries idempotent. |
| `asset_job` | Defines the per-event job the sensor launches, and the approval job that runs the gate plus PagerDuty once a token arrives. |
| `python_asset` | Load test: fires 500 events over 300s through the inbox, waits for runs to drain, and reports throughput, median latency, failures and peak/avg code-server RSS. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Receiver: a small external process (not a Dagster component) must write `/tmp/fast_lane/events/<event_id>.json` and append the same JSON line, with an `event_id` field, to `/tmp/fast_lane/inbox.jsonl`. The load-test asset plays that role itself. Local paths only; a Dagster+ Serverless deploy would need S3 or a hosted store instead.
- Your Slack channel answer was blank and had no default, so medium alerts read `SLACK_ALERT_CHANNEL_ID`. The PagerDuty service ID comes from `PAGERDUTY_SERVICE_ID` and the From email from `PAGERDUTY_FROM_EMAIL`. Slack uses `SLACK_BOT_TOKEN`; PagerDuty uses `PAGERDUTY_API_KEY`. Set all of these before running.
- Routing: low = order placed, medium = order cancelled, high = payment failed; the LLM returns one word and `risk_row` holds it. Low events are logged only, via the `risk_classify` asset metadata. The approval gate always materializes, so non-high events show a pending WARN check, not a failure. PagerDuty fires only after `/tmp/fast_lane/approvals/<event_id>.json` with `approved: true` is written, which launches `high_risk_approved_job`.
- In-process, non-isolated runs can't be set from YAML: AssetJob has no executor field. Add a one-line Python `dg.Definitions(executor=dg.in_process_executor)` in the fast_lane project. This scaffold does not set it. Dagster's default run launcher still starts a process per run unless you also configure it.
- Load test: needs `dg dev` running (sensor daemon), `DAGSTER_HOME` set, and `psutil` installed. Run `risk` assets are LLM-bound, so throughput will mostly reflect OpenAI latency and rate limits. Memory is the summed RSS of `dagster api grpc` / code-server processes, sampled every 2s. The asset prints a JSON report; no results are reported here.
- LLM audit trail comes from agentic_pipeline built-ins: `agentic_prompt_version` (v1) and hash, `agentic_step_tokens`, `agentic_step_cost_usd`, and model metadata. Two risks: the filters match `text == "medium"/"high"` exactly, and Filter's schema lists no `dynamic` partition type, so check with `dg check defs`. Snowflake and S3 are not used in this flow.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_per_event_branching_demo.sh -o setup_dcc_per_event_branching_demo.sh
bash setup_dcc_per_event_branching_demo.sh            # or: bash setup_dcc_per_event_branching_demo.sh my_project_name
cd per_event_branching && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `OPENAI_API_KEY` | Agentic Pipeline | yes |
| `SLACK_BOT_TOKEN` | Slack Message Send | yes |
| `SLACK_ALERT_CHANNEL_ID` | Slack Message Send |  |
| `PAGERDUTY_API_KEY` | PagerDuty Resource | yes |
| `PAGERDUTY_FROM_EMAIL` | PagerDuty Resource |  |
| `PAGERDUTY_SERVICE_ID` | PagerDuty Incident Upsert |  |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Webhook Inbox Sensor** (`webhook_inbox_sensor`)

```yaml
type: dagster_community_components.WebhookInboxSensorComponent
attributes:
  sensor_name: fast_lane_webhook_sensor
  inbox_path: /tmp/fast_lane/inbox.jsonl
  job_name: webhook_event_job
  partition_mode: dynamic_partition
  dynamic_partitions_name: webhook_events
  event_id_field: event_id
  minimum_interval_seconds: 5
  max_events_per_tick: 100
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: risk
  group_name: fast_lane
  partition_type: dynamic
  dynamic_partition_name: webhook_events
  source:
    kind: file
    path: /tmp/fast_lane/events/{partition_key}.json
  steps:
    - id: classify
      op: llm_call
      version: v1
      model: gpt-4o-mini
      api_key_env_var: OPENAI_API_KEY
      temperature: 0
      max_tokens: 50
      system_prompt: "You classify webhook events by risk. Rules: order_placed = low; order_cancelled = medium; payment_failed = high. Reply with exactly one lowercase word: low, medium or high. No punctuation."
      prompt_template: "Webhook event JSON:\n{text}"
  outputs:
    assets: [classify]
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: risk_row
  upstream_asset_key: risk_classify
  mode: one_row
  group_name: fast_lane
  partition_type: dynamic
  dynamic_partition_name: webhook_events
  extra_columns:
    incident_title: "High-risk webhook event {partition_key}"
```

**Filter** (`filter`)

```yaml
type: dagster_community_components.FilterComponent
attributes:
  asset_name: risk_medium
  upstream_asset_key: risk_row
  condition: 'text == "medium"'
  group_name: fast_lane
  partition_type: dynamic
  dynamic_partition_name: webhook_events
---
type: dagster_community_components.FilterComponent
attributes:
  asset_name: risk_high
  upstream_asset_key: risk_row
  condition: 'text == "high"'
  group_name: fast_lane
  partition_type: dynamic
  dynamic_partition_name: webhook_events
```

**Slack Message Send** (`slack_message_send`)

```yaml
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: medium_slack_alert
  upstream_asset_key: risk_medium
  token_env_var: SLACK_BOT_TOKEN
  mode: per_row
  channel_template: '{{ env.SLACK_ALERT_CHANNEL_ID }}'
  message_template: ":large_orange_circle: Medium-risk webhook event `{partition_key}` (run `{run_id}`)"
  group_name: fast_lane
  partition_type: dynamic
  dynamic_partition_name: webhook_events
```

**Human Approval Gate** (`human_approval_gate`)

```yaml
type: dagster_community_components.HumanApprovalGateComponent
attributes:
  asset_name: high_approval_gate
  upstream_asset_key: risk_high
  approval_dir: /tmp/fast_lane/approvals
  group_name: fast_lane
  partition_type: dynamic
  dynamic_partition_name: webhook_events
```

**Filesystem Monitor** (`filesystem_monitor`)

```yaml
type: dagster_community_components.FilesystemMonitorSensorComponent
attributes:
  sensor_name: fast_lane_approval_watcher
  directory_path: /tmp/fast_lane/approvals
  file_pattern: '.*\.json$'
  job_name: high_risk_approved_job
  partition_mode: dynamic_partition
  dynamic_partitions_name: webhook_events
  partition_key_template: '{file_stem}'
  minimum_interval_seconds: 5
```

**PagerDuty Resource** (`pagerduty_resource`)

```yaml
type: dagster_community_components.PagerDutyResourceComponent
attributes:
  resource_key: pagerduty_resource
  api_token_env_var: PAGERDUTY_API_KEY
  from_email_env_var: PAGERDUTY_FROM_EMAIL
```

**PagerDuty Incident Upsert** (`pagerduty_incident_upsert`)

```yaml
type: dagster_community_components.PagerDutyIncidentUpsertComponent
attributes:
  asset_name: high_pagerduty_incident
  upstream_asset_key: high_approval_gate
  service_id: '{{ env.PAGERDUTY_SERVICE_ID }}'
  resource_key: pagerduty_resource
  key_column: partition_key
  title_column: incident_title
  default_urgency: high
  group_name: fast_lane
  partition_type: dynamic
  dynamic_partition_name: webhook_events
```

**AssetJob** (`asset_job`)

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: webhook_event_job
  asset_keys: [risk_classify, risk_row, risk_medium, risk_high, medium_slack_alert, high_approval_gate]
---
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: high_risk_approved_job
  asset_keys: [high_approval_gate, high_pagerduty_incident]
```

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: fast_lane_load_test_report
  group_name: fast_lane_loadtest
  timeout_seconds: 1500
  params:
    base_dir: /tmp/fast_lane
    n_events: 500
    duration_seconds: 300
    drain_timeout_seconds: 600
  code: |
    import json, pathlib, statistics, threading, time
    from datetime import datetime, timezone
    import psutil
    from dagster import DagsterInstance, DagsterRunStatus, RunsFilter

    base = pathlib.Path(params["base_dir"])
    (base / "events").mkdir(parents=True, exist_ok=True)
    inbox = base / "inbox.jsonl"
    n, secs = params["n_events"], params["duration_seconds"]
    types = ["order_placed", "order_placed", "order_placed", "order_cancelled", "payment_failed"]

    def code_server_procs():
        out = []
        for p in psutil.process_iter(["cmdline"]):
            c = " ".join(p.info["cmdline"] or [])
            if "dagster" in c and ("api grpc" in c or "code-server" in c):
                out.append(p)
        return out

    mem, stop = [], threading.Event()
    def sample():
        while not stop.is_set():
            try:
                mem.append(sum(p.memory_info().rss for p in code_server_procs()) / 1e6)
            except psutil.Error:
                pass
            stop.wait(2)
    threading.Thread(target=sample, daemon=True).start()

    sent, t0 = {}, time.time()
    for i in range(n):
        wait = t0 + i * secs / n - time.time()
        if wait > 0:
            time.sleep(wait)
        eid = f"evt-{int(t0)}-{i:04d}"
        ev = {"event_id": eid, "type": types[i % 5], "amount": 20 + (i * 7) % 480, "sent_at": time.time()}
        (base / "events" / f"{eid}.json").write_text(json.dumps(ev))
        with inbox.open("a") as f:
            f.write(json.dumps(ev) + "\n")
        sent[eid] = ev["sent_at"]

    inst = DagsterInstance.get()
    since = datetime.fromtimestamp(t0, tz=timezone.utc)
    deadline = time.time() + params["drain_timeout_seconds"]
    while True:
        recs = inst.get_run_records(RunsFilter(job_name="webhook_event_job", created_after=since), limit=2000)
        done = [r for r in recs if r.dagster_run.is_finished]
        if len(done) >= n or time.time() > deadline:
            break
        time.sleep(5)
    stop.set()

    lat = [r.end_time - sent[r.dagster_run.tags.get("dagster/partition")] for r in done
           if r.end_time and r.dagster_run.tags.get("dagster/partition") in sent]
    failures = sum(1 for r in done if r.dagster_run.status == DagsterRunStatus.FAILURE)
    span = (max(r.end_time for r in done if r.end_time) - t0) if done else None
    result = {
        "events_sent": n, "runs_finished": len(done), "failures": failures,
        "throughput_runs_per_s": round(len(done) / span, 3) if span else None,
        "median_latency_s": round(statistics.median(lat), 2) if lat else None,
        "p95_latency_s": round(sorted(lat)[int(len(lat) * 0.95) - 1], 2) if lat else None,
        "code_server_rss_mb_peak": round(max(mem), 1) if mem else None,
        "code_server_rss_mb_avg": round(sum(mem) / len(mem), 1) if mem else None,
    }
    print(json.dumps(result, indent=2))
```

</details>

## How it was tested

- Agent time: 170s over 2 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 124s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
