# Compliance audit trail: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Canvas-hard (prompt 29 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_compliance_audit_trail_demo.sh`](./setup_dcc_compliance_audit_trail_demo.sh)  
**Components:** `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_s3`, `approval_audit_asset`, `python_asset`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> For every output of the refund_decision agent asset, store: prompt version, model name and version, input data asset versions, retrieved context IDs, tool calls made, token cost, the final decision, and the human approver if any. Build an audit asset that, given any refund ID from the past 90 days, returns that full record. Retention is 7 years in s3://audit/refunds/.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

The plan has five components: `refund_decision` as an agentic pipeline with a human approval step, one S3 audit record per refund ID, the approval token audit, and a lookup asset that returns the full record. Two gaps need checking before you rely on it for compliance. The prompt version and model are written as static columns, and the token, cost, retrieved-context and tool-call fields are only captured if the upstream step result carries them. Also, the 7-year retention has to be set on the bucket with S3 Object Lock, which no component here does.

| Component | Why |
|---|---|
| `agentic_pipeline` | Builds refund_decision with one dynamic partition per refund ID. It carries per-step cost, token and model metadata, and an in-pipeline human approve step. |
| `agent_result_to_dataframe` | Turns each refund_decision result into one row. It stamps the refund ID, run ID, materialization time and static prompt version and model columns. |
| `dataframe_to_s3` | Writes one JSON audit record per refund ID under the audit bucket's refunds/records/ prefix. |
| `approval_audit_asset` | Reads every approval token in S3 and records who approved or rejected, when and why. |
| `python_asset` | Given a refund ID, returns the stored audit record joined with its approver. It only returns records from the last 90 days. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: the pipeline source text (it should load the refund request, policy and context), the `input_asset_versions` column, and `refund_id` in the lookup. For a different refund ID, edit the `refund_id` param and re-materialize. Refund IDs are registered as dynamic partitions named `refunds`.
- Retention is not enforced by these components. Create s3://audit with Object Lock in compliance mode (7 years), versioning and a lifecycle rule. The same bucket holds the records and the approval tokens, and the Dagster role needs read and write access.
- The approval is the pipeline's own `approve` step in park mode: the run ends at the gate and a generated sensor resumes it. An approver drops a JSON token (approved, approver, reason) in s3://audit/refunds/approvals/<refund_id>.json. `refund_approval_audit` then tabulates who approved and when.
- Prompt version and model are static columns. Token cost, retrieved context IDs and tool calls are captured only if the step result dict carries them. Check the audit rows after a first run. If they are missing, add `receipts:` with a `context_receipt_store` resource, or a `tool_use_loop` step whose result carries the tool calls, and add those fields to `include_columns`.
- The model is `anthropic/claude-sonnet-5-5`, read from ANTHROPIC_API_KEY. AWS credentials come from the default chain or IAM role. Snowflake is not used by these five components. Add `snowflake_resource` and a `database` source if the refund data lives there.
- The approve step in park mode raises a `pending_approvals` warn check. Slack alerting is left out. `failure_alert_sensor` could notify Slack of overdue approvals if you want it.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_compliance_audit_trail_demo.sh -o setup_dcc_compliance_audit_trail_demo.sh
bash setup_dcc_compliance_audit_trail_demo.sh            # or: bash setup_dcc_compliance_audit_trail_demo.sh my_project_name
cd compliance_audit_trail && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: refund
  group_name: refunds
  partition_type: dynamic
  dynamic_partition_name: refunds
  per_step_ops: true
  source:
    kind: literal
    text: "Refund request {partition_key}. REPLACE with order, policy and context lookup."
  steps:
    - id: decision
      op: extract
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      strict: false
      max_tokens: 4000
      prompt_template: |
        Decide on this refund per policy v1. Return decision, amount and reason.
        {text}
      output_schema:
        type: object
        properties:
          decision: {type: string}
          amount: {type: number}
          reason: {type: string}
    - id: approval
      op: approve
      source: decision
      approval_dir: s3://audit/refunds/approvals
      key: "{partition_key}"
      summary: "Approve refund decision for {partition_key}"
      mode: park
  outputs:
    assets: [decision, approval]
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: refund_audit_rows
  upstream_asset_key: refund_decision
  deps: [refund_approval]
  mode: one_row
  partition_type: dynamic
  dynamic_partition_name: refunds
  extra_columns:
    refund_id: "{partition_key}"
    prompt_version: refund-v1
    model: anthropic/claude-sonnet-5-5
    input_asset_versions: "REPLACE: refund_requests@<version>"
  group_name: refunds
```

**DataFrame to S3** (`dataframe_to_s3`)

```yaml
type: dagster_community_components.DataframeToS3Component
attributes:
  asset_name: refund_audit_store
  upstream_asset_key: refund_audit_rows
  bucket: audit
  key: "refunds/records/{row.refund_id}.json"
  format: json
  partition_type: dynamic
  dynamic_partition_name: refunds
  group_name: refunds
```

**Approval Audit Asset** (`approval_audit_asset`)

```yaml
type: dagster_community_components.ApprovalAuditAssetComponent
attributes:
  asset_name: refund_approval_audit
  approval_dir: s3://audit/refunds/approvals
  group_name: refunds
  schedule_cron: "0 * * * *"
```

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: refund_audit_lookup
  group_name: refunds
  kinds: [python, audit]
  deps: [refund_audit_store, refund_approval_audit]
  params:
    refund_id: REPLACE_WITH_REFUND_ID
    max_age_days: 90
  code: |
    import json, fsspec, datetime as dt
    fs = fsspec.filesystem('s3')
    rid = params['refund_id']
    with fs.open(f's3://audit/refunds/records/{rid}.json') as f:
        rec = json.load(f)
    rec = rec[0] if isinstance(rec, list) else rec
    ts = dt.datetime.fromisoformat(str(rec['materialized_at']))
    age = (dt.datetime.now(ts.tzinfo) - ts).days
    if age > params['max_age_days']:
        raise ValueError(f'{rid} older than {params["max_age_days"]} days')
    try:
        with fs.open(f's3://audit/refunds/approvals/{rid}.json') as f:
            rec['approval'] = json.load(f)
    except FileNotFoundError:
        rec['approval'] = None
    result = rec
```

</details>

## How it was tested

- Agent time: 53s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 152s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
