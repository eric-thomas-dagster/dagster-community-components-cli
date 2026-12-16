---
title: "Verified agent answers"
date: 2026-12-16
author: Eric Thomas
description: "An agent answer someone acts on should come with a receipt: which passages, which versions, which model. Then outcomes come back (thumbs, CSAT, reopens), a checkpoint re-checks every number against the source before anyone sees it, bad passages are quarantined, answers built on a changed source are flagged, and a weekly report shows what got better. A tour of the components in Eric's component library that do each step."
---

# Verified agent answers

**Eric Thomas · December 2026**

*This is an independent project, not an official Dagster Labs position. The components are mine, in Eric's component library, and so are the opinions. This is the companion to [Agents are assets](https://dagster-component-ui.vercel.app/blog/agents-are-assets).*

*Drafted by an agent (Claude) from the components, tests and live projects it describes. Eric is still editing it, so expect some tweaks.*

---

A support agent tells a customer their plan includes priority support. It doesn't. The customer forwards the answer to their account manager, and now someone has to work out what happened.

The questions are always the same. What did the agent read? Which version of that page? Which model wrote the answer? Was it wrong because the source was wrong, or because the model got it wrong? And the question nobody can answer from a chat transcript: how many other answers used the same passage?

This post is about making those questions answerable, and then using the answers to make the next ones better. It's a loop with six parts, and each part is a component.

## 1. Every answer leaves a receipt

The gateway that serves the agent (a `rag_pipeline` asset, a knowledge search server, or your own MCP tool) records a **receipt** each time it retrieves context. The store is `context_receipt_store`:

```yaml
type: dagster_community_components.ContextReceiptStoreComponent
attributes:
  resource_key: context_receipts
  database_path: ./var/context-receipts.sqlite3
```

A receipt holds the passages that were retrieved, as stable ids, each with the asset it came from, that asset's data version, its partition, its rank and score. It also holds what was *withheld* and why (`pii`, `stale`, `out_of_scope`, `over_budget`, `policy`). When the agent produces its answer, `attach_output` links the output to the receipt with the `model` and `model_version`, and the receipt carries a `policy_version` you can use as the prompt version.

What a receipt does *not* hold matters just as much: no query text, no passage text, no answer text. It stores a hash of the query and ids for everything else. The store is append-only through its API, but it's not tamper-evident or encrypted, and the README is clear that it isn't a compliance-grade audit ledger.

SQLite is the default for a single host. `backend: sql` keeps receipts in Postgres, MySQL, Snowflake, Databricks or DuckDB, and `backend: bigquery` in BigQuery. If you'd rather keep receipts local and analyze them in the warehouse, `context_receipt_sync` ships them there on a schedule, idempotently, with its cursor stored in the destination:

```yaml
type: dagster_community_components.ContextReceiptSyncComponent
attributes:
  asset_name: context_receipt_sync
  store_resource_key: context_receipts
  bigquery_resource_key: bigquery
  dataset: my-project.context_receipts
  cron_schedule: "*/10 * * * *"
```

Now the support-plan question has an answer: open the receipt and you have the passage ids, the version of the pricing page that was served, and the model. And because receipts index passages, `find_by_item` answers the other question: every receipt that used the same passage.

## 2. Outcomes feed back

A receipt tells you what happened. It doesn't tell you whether the answer was any good. That comes later, from people: a thumbs-down, a low CSAT score, a ticket reopened a week after the agent closed it.

`receipt_outcome_ingestion` reads that feedback from wherever it already lives (a warehouse table, files, or an HTTP JSON API) and records each row as an outcome on its receipt:

```yaml
type: dagster_community_components.ReceiptOutcomeIngestionComponent
attributes:
  asset_name: receipt_outcome_ingestion
  store_resource_key: context_receipts
  source:
    kind: sql
    resource_key: warehouse
    query: >
      SELECT receipt_id, rating, user_id, created_at
      FROM feedback
      WHERE created_at >= {since}
  mapping:
    receipt_id: receipt_id
    value: rating
    scale: {min: 1, max: 5}            # CSAT 1-5 -> -1..1
    signal_value: csat
    outcome_ref: user_id               # a user changing their rating supersedes the old one
    occurred_at: created_at
    source: support_csat
  cron_schedule: "*/30 * * * *"
```

The store understands `thumbs_up`, `thumbs_down`, `accepted`, `edited`, `escalated`, `reopened`, `closed_won` and `closed_lost`, or any value between -1 and 1. Ingestion is incremental and idempotent: rerunning it never counts a rating twice, and a user who changes their rating replaces the old one instead of adding to it.

There's one requirement it can't work around: the feedback row has to carry the `receipt_id`. The app that shows the answer has to keep the id with it, as a hidden field on the thumbs widget, a ticket's `external_id`, or a Slack message's metadata. There's no fuzzy matching.

## 3. A checkpoint re-checks the numbers before anyone sees them

Feedback arrives after the fact. For answers that cite numbers, I want a check *before* the answer is accepted.

That's the `checkpoint` component. A data-answering agent submits its answer as an artifact through a `submit_artifact` MCP tool: the question, the answer, the metric it used, its definition, the numbers it cited, and the commit of the business context it read. The artifact becomes its own partitioned asset, and five deterministic verifiers run against it as blocking asset checks:

| Verifier | Passes when |
|---|---|
| `uses_a_defined_metric` | the answer names a metric, or explains why there isn't one |
| `definition_file_matches` | the definition it cites is the registered one for that metric |
| `numbers_reproduce` | every cited number comes back within 0.01 from a fresh query against the source |
| `answer_states_the_numbers` | every cited number actually appears in the answer text |
| `context_is_current` | the context commit it read matches the live one |

Trimmed from its example:

```yaml
type: dagster_community_components.CheckpointComponent
attributes:
  asset_name: metric_answer
  upstream_asset_key: context_analyst_corpus
  gated_asset_key: context_analyst_agent
  gated_tool_patterns: [run_query, run_metric]
  ledger: s3://my-bucket/checkpoints
  metric_definitions:
    weekly_active_users: metrics/wau.sql
  reproduction_source:
    database_url_env_var: WAREHOUSE_URL
    sql: "SELECT value FROM metric_values WHERE metric = '{metric}'"
  context_sha_source:
    kind: command
    command: ["git", "rev-parse", "HEAD"]
    cwd: /opt/dagster/context
  mcp_server_resource_key: checkpoint_tools
```

Three details I care about. Nothing is trusted from the submission: each time the artifact materializes, the verifiers re-run against the current source, so drift since submission shows up. A failed blocking check means the `metric_answer_accepted` asset never materializes; that's Dagster's blocking-check behavior, not extra logic. And a gate check on the agent's own asset fails if the run used a gated tool (`run_query`, `run_metric`) without getting an accepted artifact, so the agent can't skip the checkpoint.

You can add LLM-judge verifiers for things a rule can't check ("draws no unsupported conclusions"). They run only after the deterministic checks pass, they fail closed on an API error, and the example marks them `severity: warning` so a soft judge score doesn't block on its own. Two caveats: `numbers_reproduce` and `context_is_current` pass when they aren't configured, so set `reproduction_source` and `context_sha_source` if you want them to mean something.

## 4. Bad passages get quarantined

Back to the knowledge base. Once outcomes are attached to receipts, each passage has a record: how often it was retrieved, how often it was rated, its mean outcome, how often it was cited.

`context_engineering_pipeline` reads that record when it rebuilds the knowledge base. Add a `receipts:` block:

```yaml
attributes:
  asset_name: support_kb
  receipts:
    resource_key: context_receipts
    window_days: 30
    min_retrievals: 5
    min_outcomes: 3
    quarantine: {mean_outcome_below: -0.3, mode: exclude}     # flag | exclude
    rewrite_below: -0.3
```

A passage retrieved at least 5 times and rated at least 3 times, with a mean outcome at or below -0.3, is quarantined. `flag` keeps it in the index with `feedback_quarantined: true` so the search side can filter it; `exclude` removes it from the index. It isn't banned forever: once its old ratings age out of the window it's judged again, and fixing the source text brings it back sooner. The build's metadata lists `rewrite_candidates`, worst first, each with the document it came from, so someone knows which page to fix.

The pricing page passage that told the customer about priority support would end up on that list once enough people rated answers built from it.

## 5. Answers built on a changed source get flagged

Some answers go bad without anyone rating them, because the source changed after they were written.

Every receipt item records the data version of the asset it came from. `context_engineering_pipeline` makes that version content-derived, so when the pricing page's text changes and the knowledge base is rebuilt, the version changes (and a rebuild with no change leaves it alone), and every receipt that used the old version is now a stale read. The receipt store turns that into asset checks: `check_asset_keys` attaches `context_staleness` (ERROR when the share of stale reads goes over `max_stale_share`), `context_outcome_quality`, `context_verified_share` and `context_grounding` to the source asset. The usage sensor can also request a rebuild once stale reads pass a threshold, but only for assets you list in `rebuild_asset_keys`.

For a known bad source, `receipts_impacted_by` walks the asset graph from it: "partition 2026-10-08 of `tickets` was wrong; which answers used it, or anything built from it?" It translates partitions across each edge and returns the receipt ids. It reports them; it doesn't notify anyone.

The other kind of change is to the agent itself: a new prompt or model. That's what `stale_partition_rerun` is for. It compares the `llm/prompt_version` (or `agentic_prompt_version`, or `dagster/code_version`) recorded on each partition with the current value, and reruns only the partitions that differ:

```yaml
type: dagster_community_components.StalePartitionRerunComponent
attributes:
  sensor_name: rerun_stale_ticket_summaries
  asset_keys: [ticket_summaries]
  metadata_keys: [llm/prompt_version]
  current_value_source: env_var
  current_value_env_var: SUMMARY_PROMPT_VERSION
  mode: runs
  dry_run: true
  default_status: stopped
```

## 6. A report that shows what got better

All of this produces a lot of signal. The last piece turns it into something you can read on a Monday morning. `context_improvement_report` is new: it compares the last `window_days` of receipts and outcomes with the window before, at the source, document and passage level.

```yaml
type: dagster_community_components.ContextImprovementReportComponent
attributes:
  asset_name: context_improvement_report
  store_resource_key: context_receipts
  window_days: 7
  knowledge_asset_keys: [support_kb]
  deps: [receipt_outcome_ingestion]
  model_cost_per_answer_usd: {"*": 0.004}
  ab_arm_source: shadow
  ab_minimum_sample_size: 100
  summary_asset_name: context_improvement_summary
  cron_schedule: "0 7 * * 1"
```

Each row gets a trend label (`improved`, `worsened`, `unchanged`, `new`, `no_longer_used`, or `insufficient_data` when either window has too few rated answers) and a status (`quarantined`, `at_risk` or `ok`). The metadata has the headline numbers, the top improved and worsened documents, a quality trend by day or week, and cost by model and prompt version. The optional summary asset is one row of title, date and body, which `static_site` can publish as a weekly post or `slack_message_send` can post to a channel.

On cost, the report is honest about a gap: receipts don't record cost or tokens. Cost comes either from an upstream asset with one row per answer keyed by receipt id, or from a flat estimate per model that's reported separately. With neither, the cost columns are empty, not zero.

**A/B tests.** If you're trying a new recipe or prompt, the report can split receipts into arms: by a shadow label, by a column such as `policy_version`, or by recomputing the same hash assignment `ab_treatments` uses for users. It compares each arm with the control using `ab_test_analysis`'s two-proportion z-test, where a conversion is a rated answer with a positive outcome. Both are copied from those components and tested against them, so the report and the standalone components agree. It won't name a winner until each arm has `ab_minimum_sample_size` rated answers and the lift clears `ab_minimum_detectable_effect`. `ab_treatments` and `ab_test_analysis` also work on their own for any experiment:

```yaml
type: dagster_community_components.ABTreatmentsComponent
attributes:
  asset_name: checkout_button_assignments
  upstream_asset_key: eligible_users
  user_id_column: user_id
  experiment_id: checkout_button_v2
  variants: [control, treatment]
  weights: [0.5, 0.5]
```

## What this is and isn't

This loop improves the context and the checks around a fixed model. It isn't training anything. The learning is only as good as the outcome signal: if nobody rates answers, nothing moves. Credit goes to each passage a bad answer used, which is a useful heuristic and not a causal estimate. And I've been specific in the READMEs about what was run where: the SQLite and DuckDB paths run for real in tests, while the Snowflake, Databricks, Postgres, MySQL and BigQuery receipt backends were exercised against stand-ins, not live servers. Each README says which.

What you do get is an answer you can trace back to its sources, a number that was re-checked before anyone saw it, a passage that stops being served once it keeps producing bad answers, a flag when the source moves underneath an answer, and a report that says whether last week's change helped.

## Try it

The closed loop runs locally, with nothing to pay for:

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_context_engineering_demo.sh | bash
cd context-engineering-demo
uv run dg dev
```

It builds a knowledge base with `context_engineering_pipeline`, serves it with `rag_pipeline` while recording receipts, records negative feedback, and rebuilds with the same recipe to show the failing passages left out. The walkthrough is [here](https://dagster-component-ui.vercel.app/examples/context_engineering). For the checkpoint and receipts together, see [receipts plus checkpoint](https://dagster-component-ui.vercel.app/examples/dcc_receipts_plus_checkpoint), built by the DCC agent from one prompt (its YAML passes `dg check defs`; it hasn't been run against live systems).

*Components referenced above are in the [registry](https://dagster-component-ui.vercel.app): [`context_receipt_store`](https://dagster-component-ui.vercel.app/c/context_receipt_store), [`context_receipt_sync`](https://dagster-component-ui.vercel.app/c/context_receipt_sync), [`receipt_outcome_ingestion`](https://dagster-component-ui.vercel.app/c/receipt_outcome_ingestion), [`checkpoint`](https://dagster-component-ui.vercel.app/c/checkpoint), [`context_engineering_pipeline`](https://dagster-component-ui.vercel.app/c/context_engineering_pipeline), [`stale_partition_rerun`](https://dagster-component-ui.vercel.app/c/stale_partition_rerun), [`context_improvement_report`](https://dagster-component-ui.vercel.app/c/context_improvement_report), [`ab_treatments`](https://dagster-component-ui.vercel.app/c/ab_treatments), [`ab_test_analysis`](https://dagster-component-ui.vercel.app/c/ab_test_analysis).*
