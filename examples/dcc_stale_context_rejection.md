# Stale context rejection: a pipeline built from one prompt

**Built by:** the [DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) from the prompt below, answering its clarifying questions with their defaults.  
**Tier:** Checkpoint gate (prompt 39 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_stale_context_rejection_demo.sh`](./setup_dcc_stale_context_rejection_demo.sh)  
**Components:** `checkpoint`, `litellm_agent`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Configure the verified metric agent so each artifact records the context commit it used (the materialization of the upstream metric assets at answer time). Add a rule that checkpoint rejects an artifact if the upstream asset has been re-materialized since that commit with changed data. Test it by answering a question, then re-materializing the upstream asset with a corrected partition, then resubmitting the old artifact. It should be rejected with a stale-context reason.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

I'm using `checkpoint`'s built-in `context_is_current` verifier for the stale-context rule. I'm pointing its `context_sha_source` at a digest of the latest materialization data version per partition of the upstream metric assets. Re-materializing a partition with corrected data changes the digest, so an old artifact is rejected as stale. The verified metric agent is a `litellm_agent` wired to `submit_artifact`. The test sequence is in the assumptions.

| Component | Why |
|---|---|
| `checkpoint` | Gates answers on a submitted artifact and re-verifies it against live context. The context_is_current verifier is the stale-context rule. |
| `litellm_agent` | The verified metric agent. It calls submit_artifact with the context commit it used, and its asset is gated by the checkpoint check. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Test sequence: (1) ask the agent a question, so it submits an artifact with context_commit = the current digest and the artifact is accepted. (2) Re-materialize one partition of the upstream metric asset with corrected data. (3) Re-materialize the old artifact partition, or resubmit it. `context_is_current` recomputes the digest, so it no longer matches and the artifact is rejected with a stale-context reason. Because the check is blocking, `metric_answer_accepted` does not materialize.
- Re-materializing with unchanged data keeps the digest only if the upstream assets emit a stable `dagster/data_version` tag or a `content_hash` metadata key. Without either, the script falls back to the event id, so any re-materialization counts as a change. Add a content hash to the metric assets for the 'changed data' behavior.
- Upstream asset keys `metrics/weekly_active_users` and `metrics/revenue`, the S3 ledger bucket, and the `SNOWFLAKE_SQLALCHEMY_URL` env var (Snowflake SQLAlchemy URL) are placeholders to replace. Credentials come from env vars only.
- The command-based sha runs `DagsterInstance.get()` in a subprocess, so DAGSTER_HOME or instance config must be visible to it. If that is awkward on Dagster+, switch `context_sha_source` to `kind: file` and write the digest to S3 from a small post-materialization step.
- The agent must obtain the digest for `context_commit` itself. The prompt tells it to use the current context digest, but nothing in this config exposes that value as a tool. Expose it via the metric tool's response or a small tool, otherwise the agent has no way to supply it. Checkpoint compares only the first 7 characters.
- Logging prompt version, model, tokens and cost as asset metadata is only partly covered here: prompt version is an asset tag and the model is in the YAML. I did not verify that litellm_agent emits token and cost metadata, so check this. The judge verifier's cost is not logged by this config.
- Alerts to Slack on gate failures, and a human-in-the-loop approval step, are not included. If you want them, add `failure_alert_sensor` and `slack_approval_gate`. Install the Slack app with `SLACK_BOT_TOKEN`.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_stale_context_rejection_demo.sh -o setup_dcc_stale_context_rejection_demo.sh
bash setup_dcc_stale_context_rejection_demo.sh            # or: bash setup_dcc_stale_context_rejection_demo.sh my_project_name
cd stale_context_rejection && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_SQLALCHEMY_URL` | Checkpoint | yes |
| `ANTHROPIC_API_KEY` | Checkpoint | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Checkpoint** (`checkpoint`)

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: metric_answer
  upstream_asset_key: metrics/weekly_active_users
  gated_asset_keys: [verified_metric_agent]
  gate_mode_overrides:
    verified_metric_agent: always_require_artifact
  ledger: s3://my-bucket/checkpoints
  group_name: verified_answers
  mcp_server_resource_key: checkpoint_tools
  metric_definitions:
    weekly_active_users: metrics/wau.sql
    revenue: metrics/revenue.sql
  reproduction_source:
    kind: sql
    database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
    sql: "SELECT * FROM ANALYTICS.METRICS.{metric}"
  # context commit = digest of the latest materialization (data_version / content_hash)
  # of every partition of the upstream metric assets, resolved live on every verify
  context_sha_source:
    kind: command
    command:
      - python
      - -c
      - |
        import hashlib
        from dagster import DagsterInstance, AssetKey, EventRecordsFilter, DagsterEventType
        i = DagsterInstance.get()
        h = hashlib.sha256()
        for k in ['metrics/weekly_active_users', 'metrics/revenue']:
            latest = {}
            flt = EventRecordsFilter(event_type=DagsterEventType.ASSET_MATERIALIZATION, asset_key=AssetKey.from_user_string(k))
            for r in i.get_event_records(flt, ascending=True):
                m = r.asset_materialization
                ch = m.metadata.get('content_hash')
                latest[m.partition or ''] = (m.tags or {}).get('dagster/data_version') or (str(ch.value) if ch else str(r.storage_id))
            for p in sorted(latest):
                h.update(f'{k}|{p}|{latest[p]}'.encode())
        print(h.hexdigest())
  judge_verifiers:
    - name: answer_supported_by_data
      criterion: The answer makes no claim beyond the cited metric rows and columns.
      minimum_score: 0.7
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      severity: warning
```

**LiteLLM Agent** (`litellm_agent`)

```yaml
type: dagster_community_components.LiteLLMAgentComponent
attributes:
  asset_name: verified_metric_agent
  model: anthropic/claude-sonnet-5-5
  api_key_env_var: ANTHROPIC_API_KEY
  prompt: "Answer the user's metric question from the governed metrics."
  system_prompt: |
    Prompt version: metric-agent-v1.
    Answer only from governed metrics; never state a number you did not query.
    Before replying, call checkpoint_tools__submit_artifact with question, answer, metric,
    definition_from, numbers_cited and context_commit (the current context digest).
    If it returns accepted=false, read the feedback (e.g. stale context), re-query and resubmit.
  max_iterations: 14
  max_tokens: 4000
  deps: [metrics/weekly_active_users, metrics/revenue]
  asset_tags:
    prompt_version: metric-agent-v1
  mcp_servers:
    - server_resource_key: checkpoint_tools
```

</details>

## How it was tested

- Agent time: 39s over 1 turn(s).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 123s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
