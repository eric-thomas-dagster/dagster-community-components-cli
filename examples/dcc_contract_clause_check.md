# Contract clause check: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Easy (prompt 7 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_contract_clause_check_demo.sh`](./setup_dcc_contract_clause_check_demo.sh)  
**Components:** `s3_monitor`, `asset_job`, `cloud_documents`, `file_ingestion`, `append_fields`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `slack_message_send`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> When a contract PDF is added to s3://legal/contracts/incoming/, compare it against our standard MSA clause list stored in s3://legal/templates/msa_clauses.json. Flag missing clauses, clauses with materially different terms (liability cap, indemnification, termination, auto-renewal), and anything unusual. Output a review table per contract and send a Slack message to #legal-review with the contract name and flag count.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

Pipeline: an S3 sensor registers each new PDF in contracts/incoming/ as a dynamic partition, which extracts the contract text and joins it to the MSA clause list. Claude then returns structured findings (missing clauses, materially different terms, unusual language) to a Snowflake review table and a Slack summary to #legal-review. I couldn't verify a few config fields (listed in the assumptions), so run `dg check defs` and fix any that fail.

| Component | Why |
|---|---|
| `s3_monitor` | Detects new PDFs under contracts/incoming/ and registers each as a dynamic partition so every contract gets its own review run. |
| `asset_job` | Defines contract_review_job, which the sensor launches for the new partition. |
| `cloud_documents` | Extracts real text from PDFs in S3 (pdfplumber) into the shared document row format; filtered to the sensor's partition by doc_id. |
| `file_ingestion` | Reads the standard MSA clause list from s3://legal/templates/msa_clauses.json. |
| `append_fields` | Attaches the clause list columns to the contract row so the LLM sees both in one input. |
| `agentic_pipeline` | One extract step compares the contract to the clause list and returns structured flags; prompt version, model, tokens and cost are emitted as asset metadata automatically. |
| `agent_result_to_dataframe` | Explodes the findings list into one row per flag, stamped with the contract key and run id. |
| `dataframe_to_snowflake` | Persists the per-contract review table in Snowflake, appending each contract's rows. |
| `slack_message_send` | Posts one summary per contract to #legal-review with the contract name and flag count. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Unverified fields: the Agentic Pipeline `source: {kind: upstream_asset, asset_key}` shape, the extract-step field names, and the Agent Result to DataFrame `explode` output. `dg check defs` will flag any that are wrong; adjust them from agentic_pipeline's ops_schema.json.
- msa_clauses.json is assumed to be tabular JSON that pandas can read (e.g. an array of {clause, standard_text, ...}). Append Fields attaches it to the contract row as extra columns, and the whole row is serialized into the prompt as {text}.
- Cloud Documents walks the whole incoming/ prefix and then filters to the partition's doc_id, so keep the folder small by moving processed PDFs elsewhere. The partition key is the full s3:// URI so it matches doc_id; if your IO manager rejects '://', register an S3 or Parquet IO manager.
- Only flagged items (missing, different, unusual) become rows, so the Slack flag count is the row count. The contract name appears in the table, not the header. A contract with zero flags gives an empty table.
- Snowflake credentials use the SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER and SNOWFLAKE_PASSWORD env vars; the database LEGAL and table CONTRACT_REVIEW_FINDINGS are placeholders to replace. The model is claude-sonnet-5-5 with a $1 per-run budget cap. Prompt version `msa-review-v1`, tokens and cost are logged as step metadata. Bump `version` whenever you edit the prompt.
- No approval step is included since you didn't ask for one. To gate sending, add an `approve` step in the pipeline or a human_approval_gate before the Slack asset.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_contract_clause_check_demo.sh -o setup_dcc_contract_clause_check_demo.sh
bash setup_dcc_contract_clause_check_demo.sh            # or: bash setup_dcc_contract_clause_check_demo.sh my_project_name
cd contract_clause_check && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `ANTHROPIC_API_KEY` | Agentic Pipeline | yes |
| `SLACK_BOT_TOKEN` | Slack Message Send | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**S3 Monitor** (`s3_monitor`)

```yaml
type: dagster_community_components.S3MonitorSensorComponent
attributes:
  sensor_name: new_contract_sensor
  bucket_name: legal
  prefix: contracts/incoming/
  key_pattern: '.*\.pdf$'
  job_name: contract_review_job
  partition_mode: dynamic_partition
  dynamic_partitions_name: contracts
  partition_key_template: 's3://{bucket}/{key}'
```

**AssetJob** (`asset_job`)

```yaml
type: dagster_community_components.AssetJobComponent
attributes:
  job_name: contract_review_job
  asset_keys:
    - contract_documents
    - msa_clauses
    - contract_with_clauses
    - contract_review_review
    - contract_review_findings
    - contract_review_snowflake
    - contract_review_slack
```

**Cloud Documents** (`cloud_documents`)

```yaml
type: dagster_community_components.CloudDocumentsComponent
attributes:
  asset_name: contract_documents
  provider: s3
  source_path: s3://legal/contracts/incoming/
  partition_type: dynamic
  dynamic_partition_name: contracts
  partition_static_column: doc_id
  group_name: contract_review
```

**File Ingestion** (`file_ingestion`)

```yaml
type: dagster_community_components.FileIngestionComponent
attributes:
  asset_name: msa_clauses
  file_path: s3://legal/templates/msa_clauses.json
  format: json
  partition_type: dynamic
  dynamic_partition_name: contracts
  group_name: contract_review
```

**Append Fields** (`append_fields`)

```yaml
type: dagster_community_components.AppendFields
attributes:
  asset_name: contract_with_clauses
  upstream_asset_key: contract_documents
  source_asset_key: msa_clauses
  partition_type: dynamic
  dynamic_partition_name: contracts
  group_name: contract_review
```

**Agentic Pipeline** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: contract_review
  group_name: contract_review
  partition_type: dynamic
  dynamic_partition_name: contracts
  source:
    kind: upstream_asset
    asset_key: contract_with_clauses
  personas:
    legal_reviewer:
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      temperature: 0
      system_prompt: You are a careful commercial-contracts reviewer. Compare the contract only against the supplied standard MSA clauses. Quote contract language; never invent terms.
  steps:
    - id: review
      op: extract
      persona: legal_reviewer
      version: msa-review-v1
      strict: false
      max_tokens: 16000
      prompt_template: |
        Input (JSON; contract text is in `content`, standard MSA clauses in `clauses`):
        {text}
        For every standard clause decide: present_ok, missing, or different. Pay special attention to liability cap, indemnification, termination and auto-renewal; call out materially different terms. Also list unusual clauses not in the standard list. Return ONLY flagged items (missing, different, unusual), not present_ok ones.
      output_schema:
        type: object
        properties:
          findings:
            type: array
            items:
              type: object
              properties:
                clause: {type: string}
                status: {type: string, enum: [missing, different, unusual]}
                standard_term: {type: string}
                contract_term: {type: string}
                risk: {type: string, enum: [low, medium, high]}
                notes: {type: string}
              required: [clause, status, risk, notes]
        required: [findings]
  outputs:
    assets: [review]
  policy:
    env: {allow: [ANTHROPIC_API_KEY]}
    budget: {max_cost_usd: 1.0}
```

**Agent Result to DataFrame** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: contract_review_findings
  upstream_asset_key: contract_review_review
  mode: explode
  explode_field: findings
  extra_columns:
    contract: '{partition_key}'
  partition_type: dynamic
  dynamic_partition_name: contracts
  group_name: contract_review
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: contract_review_snowflake
  upstream_asset_key: contract_review_findings
  table: CONTRACT_REVIEW_FINDINGS
  database: LEGAL
  if_exists: append
  partition_type: dynamic
  dynamic_partition_name: contracts
  group_name: contract_review
```

**Slack Message Send** (`slack_message_send`)

```yaml
type: dagster_community_components.SlackMessageSendComponent
attributes:
  asset_name: contract_review_slack
  upstream_asset_key: contract_review_findings
  token_env_var: SLACK_BOT_TOKEN
  mode: summary
  channel_template: '#legal-review'
  summary_template: ':page_facing_up: Contract review complete - {row_count} flag(s)\n{table_md}'
  partition_type: dynamic
  dynamic_partition_name: contracts
  group_name: contract_review
```

</details>

## How it was tested

- Agent time: 74s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 109s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
