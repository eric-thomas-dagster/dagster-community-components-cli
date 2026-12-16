# PII tagging: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Easy (prompt 5 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_pii_tagging_demo.sh`](./setup_dcc_pii_tagging_demo.sh)  
**Components:** `python_asset`, `cron_schedule`, `failure_alert_sensor`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Scan every table in the Snowflake RAW database created or altered in the last 24 hours. For each column, sample 50 non-null values and use an LLM to decide whether it likely contains PII (email, phone, name, address, SSN, payment info). Write the result as metadata on the matching Dagster assets with tag pii=true and the PII type. Never send more than 50 values per column to the model, and mask anything that looks like a full card number before sending.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

I planned this as one `python_asset` that does the scan, sampling, masking and LLM classification, with a schedule and a failure alert around it. No registry component covers a per-column PII scan with row-level masking, so the control logic is inline Python. I haven't run this, and the Dagster-side metadata write (an `AssetObservation` per matching asset) is the part most likely to need adjusting.

| Component | Why |
|---|---|
| `python_asset` | Holds the guardrail logic (24h table filter, 50-value cap, card masking, LLM call, cost logging) and writes the PII metadata onto the matching assets. |
| `cron_schedule` | Runs the scan daily so the 24-hour lookback window is covered without gaps. |
| `failure_alert_sensor` | Posts to Slack if the scan fails, so a missed day isn't silent. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Placeholders to replace: the Slack channel ID (C0123ABCDEF) and the asset key prefix [snowflake, raw]. The prefix must match how your existing RAW table assets are keyed, as prefix + lowercase schema + lowercase table.
- Credentials come from env vars: SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, SNOWFLAKE_WAREHOUSE, SNOWFLAKE_ROLE (optional), ANTHROPIC_API_KEY and SLACK_BOT_TOKEN. The project also needs `snowflake-connector-python` and `litellm`.
- Metadata is written as an AssetObservation on each matching asset, with `pii=true`, `pii_types`, `pii_columns`, `pii_prompt_version` and `pii_model`. It uses `report_runless_asset_event`, which needs `DAGSTER_HOME` or a Dagster+ instance inside the python_asset subprocess, so test it. If it fails, I'd move that block into a small custom asset that emits the observation through its context.
- The 50-value cap is enforced in two places: the SQL `LIMIT` and a slice in Python. Any 13-19 digit run, with optional spaces or dashes, becomes `[MASKED_CARD]` before the model sees it. Each value is truncated to 200 characters. Nothing else is masked, so emails and names do reach the model.
- LLM prompt version, model, token counts and cost are in the asset's result and in the printed summary. The model is `anthropic/claude-haiku-5-5` through LiteLLM, and there is one call per column. `max_columns` (500) caps cost per run. Surfacing these as native asset metadata would need a custom asset.
- 'Last 24 hours' means `greatest(created, last_altered)` from RAW.INFORMATION_SCHEMA.TABLES, base tables only, run daily at 06:00. No human approval step is included because the scan only records metadata and changes nothing in Snowflake.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_pii_tagging_demo.sh -o setup_dcc_pii_tagging_demo.sh
bash setup_dcc_pii_tagging_demo.sh            # or: bash setup_dcc_pii_tagging_demo.sh my_project_name
cd pii_tagging && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SLACK_BOT_TOKEN` | Failure Alert Sensor | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Python Asset** (`python_asset`)

```yaml
type: dagster_community_components.PythonAssetComponent
attributes:
  asset_name: governance/raw_pii_scan
  group_name: governance
  description: Classifies columns in recently changed RAW tables for PII using an LLM and records findings as metadata on the matching assets.
  kinds: [python, snowflake]
  timeout_seconds: 3600
  params:
    database: RAW
    lookback_hours: 24
    sample_size: 50
    max_columns: 500
    asset_key_prefix: [snowflake, raw]
    model: anthropic/claude-haiku-5-5
    prompt_version: pii-v1
  code: |
    import os, re, json
    import snowflake.connector, litellm
    from dagster import DagsterInstance, AssetObservation, AssetKey

    DB = params['database']; N = min(int(params['sample_size']), 50)
    MODEL = params['model']; PV = params['prompt_version']
    PREFIX = list(params['asset_key_prefix'])
    CARD = re.compile(r'\b(?:\d[ -]?){13,19}\b')
    TYPES = ['email','phone','name','address','ssn','payment','none']
    SYSTEM = ('You classify database columns for PII. Given a column name and up to 50 sample values, '
              'answer ONLY JSON: {"pii": true|false, "types": [subset of ' + ','.join(TYPES[:-1]) + '], "confidence": 0-1}. '
              'Values like [MASKED_CARD] indicate payment data.')

    def mask(v):
        return CARD.sub('[MASKED_CARD]', str(v)[:200])

    conn = snowflake.connector.connect(
        account=os.environ['SNOWFLAKE_ACCOUNT'], user=os.environ['SNOWFLAKE_USER'],
        password=os.environ['SNOWFLAKE_PASSWORD'], warehouse=os.environ['SNOWFLAKE_WAREHOUSE'],
        role=os.environ.get('SNOWFLAKE_ROLE'), database=DB)
    cur = conn.cursor()
    cur.execute(f"select table_schema, table_name from {DB}.information_schema.tables "
                f"where table_schema <> 'INFORMATION_SCHEMA' and table_type = 'BASE TABLE' "
                f"and greatest(created, last_altered) >= dateadd(hour, -{int(params['lookback_hours'])}, current_timestamp())")
    tables = cur.fetchall()
    instance = DagsterInstance.get()
    findings, n_cols, tok_in, tok_out, cost = [], 0, 0, 0, 0.0
    for schema, table in tables:
        cur.execute(f"select column_name from {DB}.information_schema.columns where table_schema=%s and table_name=%s order by ordinal_position", (schema, table))
        table_hits = {}
        for (col,) in cur.fetchall():
            if n_cols >= int(params['max_columns']):
                break
            n_cols += 1
            cur.execute(f'select to_varchar("{col}") from {DB}."{schema}"."{table}" where "{col}" is not null limit {N}')
            vals = [mask(r[0]) for r in cur.fetchall()][:N]
            if not vals:
                continue
            resp = litellm.completion(model=MODEL, max_tokens=300, messages=[
                {'role': 'system', 'content': SYSTEM},
                {'role': 'user', 'content': json.dumps({'column': col, 'values': vals})}])
            tok_in += resp.usage.prompt_tokens; tok_out += resp.usage.completion_tokens
            try:
                cost += litellm.completion_cost(completion_response=resp)
            except Exception:
                pass
            try:
                txt = resp.choices[0].message.content
                out = json.loads(txt[txt.index('{'):txt.rindex('}') + 1])
            except Exception:
                continue
            if out.get('pii'):
                table_hits[col] = out.get('types', [])
                findings.append({'schema': schema, 'table': table, 'column': col, **out})
        if table_hits:
            key = AssetKey(PREFIX + [schema.lower(), table.lower()])
            types = sorted({t for v in table_hits.values() for t in v})
            md = {'pii': 'true', 'pii_types': ', '.join(types),
                  'pii_columns': json.dumps(table_hits), 'pii_prompt_version': PV, 'pii_model': MODEL}
            try:
                ev = AssetObservation(asset_key=key, metadata=md, tags={'pii': 'true'})
            except TypeError:
                ev = AssetObservation(asset_key=key, metadata=md)
            instance.report_runless_asset_event(ev)
    result = {'tables_scanned': len(tables), 'columns_scanned': n_cols, 'pii_columns': len(findings),
              'prompt_version': PV, 'model': MODEL, 'input_tokens': tok_in, 'output_tokens': tok_out,
              'cost_usd': round(cost, 6), 'findings': findings}
    print(json.dumps({k: v for k, v in result.items() if k != 'findings'}))
```

**CronSchedule** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: raw_pii_scan_daily
  cron_expression: '0 6 * * *'
  asset_keys: [governance/raw_pii_scan]
  default_status: RUNNING
  if_running: skip
```

**Failure Alert Sensor** (`failure_alert_sensor`)

```yaml
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: notify_raw_pii_scan_failures
  assets: [governance/raw_pii_scan]
  label: RAW PII scan
  notify_on_recovery: true
  slack:
    bot_token_env_var: SLACK_BOT_TOKEN
    channel: C0123ABCDEF
```

</details>

## How it was tested

- Agent time: 47s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 91s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
