# Resume a failed run without paying twice: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Canvas-hard (prompt 31 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_resume_without_paying_twice_demo.sh`](./setup_dcc_resume_without_paying_twice_demo.sh)  
**Components:** `python_asset`, `failure_alert_sensor`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> The document_summaries job processes 10,000 documents with an LLM. Make it so that if a run fails partway through, re-running it skips documents already summarized successfully, reuses their stored outputs, and only calls the LLM for the rest. Show the number of LLM calls saved on the retry as run metadata.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

No registry component resumes an LLM job per document. `litellm_batch_completion`, `document_summarizer` and `cached_asset` only cache or retry a whole asset, so a failure at document 6,000 would still redo everything. I'm recommending one `python_asset` that stores each summary in a Snowflake ledger table, commits per batch, and skips any document already summarized with the same content hash and prompt version. It reports the LLM calls saved as run metadata, and a `failure_alert_sensor` posts failures to Slack.

| Component | Why |
|---|---|
| `python_asset` | Runs the resumable summarizer: ledger anti-join, per-batch commits, and prompt version, model, tokens, cost and calls-saved reported as result metadata. |
| `failure_alert_sensor` | Posts to Slack when document_summaries fails, and when it recovers after a re-run. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Source documents are in Snowflake `RAW.DOCUMENTS(doc_id, text)` and summaries go to `ANALYTICS.DOC_SUMMARIES`; change both in `params`. The Slack channel ID `C0123ABCDEF` is a placeholder to replace.
- A document counts as already summarized only if the ledger holds the same doc_id, content hash, model and prompt_version. Editing a document or bumping `prompt_version` re-summarizes it.
- Each batch of 100 is committed as it finishes, so a mid-run failure keeps everything before it. The retry reports `llm_calls_saved` as the number of documents reused from the ledger.
- The code's `result` dict also carries prompt_version, model, tokens_in, tokens_out and cost_usd. I haven't confirmed that python_asset turns the dict into asset metadata. If it doesn't, move this code into a small custom asset that returns `dg.MaterializeResult(metadata=...)`.
- I haven't run the code. The 4-hour timeout, 8 worker threads and `anthropic/claude-haiku-5-5` model are my defaults. Plan for LLM rate limits at 8 threads, and ledger writes are not deduplicated if two runs overlap.
- Env vars are `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`, `SNOWFLAKE_PASSWORD`, `SNOWFLAKE_WAREHOUSE`, `SNOWFLAKE_DATABASE`, `SNOWFLAKE_ROLE`, `ANTHROPIC_API_KEY` and `SLACK_BOT_TOKEN`. The project also needs `snowflake-connector-python` and `litellm` installed.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_resume_without_paying_twice_demo.sh -o setup_dcc_resume_without_paying_twice_demo.sh
bash setup_dcc_resume_without_paying_twice_demo.sh            # or: bash setup_dcc_resume_without_paying_twice_demo.sh my_project_name
cd resume_without_paying_twice && uv run dg dev    # Dagster UI at http://localhost:3000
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
  asset_name: document_summaries
  group_name: llm_summaries
  kinds: [python, snowflake, anthropic]
  timeout_seconds: 14400
  description: Summarize RAW.DOCUMENTS with an LLM; resumable via the ANALYTICS.DOC_SUMMARIES ledger.
  params:
    source_table: RAW.DOCUMENTS
    ledger_table: ANALYTICS.DOC_SUMMARIES
    model: anthropic/claude-haiku-5-5
    prompt_version: summarize_v1
    prompt: "Summarize the document in 3 concise sentences.\n\n{text}"
    max_tokens: 400
    batch_size: 100
    max_workers: 8
  code: |
    import os, hashlib, concurrent.futures as cf
    import snowflake.connector, litellm
    p = params
    conn = snowflake.connector.connect(
        account=os.environ["SNOWFLAKE_ACCOUNT"], user=os.environ["SNOWFLAKE_USER"],
        password=os.environ["SNOWFLAKE_PASSWORD"], warehouse=os.environ["SNOWFLAKE_WAREHOUSE"],
        database=os.environ["SNOWFLAKE_DATABASE"], role=os.environ.get("SNOWFLAKE_ROLE"))
    cur = conn.cursor()
    cur.execute(f"""CREATE TABLE IF NOT EXISTS {p['ledger_table']} (
        doc_id STRING, content_hash STRING, prompt_version STRING, model STRING,
        summary STRING, tokens_in NUMBER, tokens_out NUMBER, cost_usd FLOAT,
        created_at TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP())""")
    cur.execute(f"SELECT doc_id, text FROM {p['source_table']}")
    docs = [(d, t, hashlib.sha256((t or '').encode()).hexdigest()) for d, t in cur.fetchall()]
    cur.execute(f"SELECT doc_id, content_hash FROM {p['ledger_table']} WHERE prompt_version=%s AND model=%s",
                (p['prompt_version'], p['model']))
    done = set(cur.fetchall())
    pending = [x for x in docs if (x[0], x[2]) not in done]
    reused = len(docs) - len(pending)
    def call(x):
        d, t, h = x
        r = litellm.completion(model=p['model'], max_tokens=p['max_tokens'], temperature=0,
            messages=[{"role": "user", "content": p['prompt'].format(text=t)}])
        u = r.usage
        return (d, h, p['prompt_version'], p['model'], r.choices[0].message.content,
                u.prompt_tokens, u.completion_tokens, float(litellm.completion_cost(r) or 0))
    called = tin = tout = 0
    cost = 0.0
    bs = p['batch_size']
    for i in range(0, len(pending), bs):
        with cf.ThreadPoolExecutor(p['max_workers']) as ex:
            rows = list(ex.map(call, pending[i:i+bs]))
        cur.executemany(f"INSERT INTO {p['ledger_table']} (doc_id, content_hash, prompt_version, model, summary, tokens_in, tokens_out, cost_usd) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", rows)
        conn.commit()  # progress survives a later failure
        called += len(rows); tin += sum(r[5] for r in rows); tout += sum(r[6] for r in rows); cost += sum(r[7] for r in rows)
    conn.close()
    result = {"documents_total": len(docs), "llm_calls_made": called, "llm_calls_saved": reused,
              "prompt_version": p['prompt_version'], "model": p['model'],
              "tokens_in": tin, "tokens_out": tout, "cost_usd": round(cost, 4)}
```

**Failure Alert Sensor** (`failure_alert_sensor`)

```yaml
type: dagster_community_components.FailureAlertSensorComponent
attributes:
  sensor_name: notify_document_summaries_failures
  assets: [document_summaries]
  label: Document summaries
  notify_on_recovery: true
  slack:
    bot_token_env_var: SLACK_BOT_TOKEN
    channel: C0123ABCDEF
```

</details>

## How it was tested

- Agent time: 37s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 150s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
