# Agent outputs feeding other pipelines: a pipeline built from one prompt

**Built by:** Claude Code with the [dagster-community-components skill](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills/dagster-community-components), from the prompt below, taking sensible defaults instead of asking.  
**Tier:** Canvas-hard (prompt 27 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_agent_outputs_feeding_pipelines_demo.sh`](./setup_dcc_agent_outputs_feeding_pipelines_demo.sh)  
**Components:** `database_query`, `litellm_batch_completion`, `pandas_dataframe_check`, `dataframe_to_snowflake`, `enriched_dbt_project`, `html_dashboard`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> The ticket_classification asset (LLM-generated, daily) should feed a support_cost_model asset in dbt, which feeds the finance_dashboard asset. support_cost_model must only run after classification for the same day succeeds and passes its checks, and finance_dashboard must be no older than 24 hours by 8am. Set up the dependencies, freshness policies and declarative automation so this happens without a fixed schedule.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

A daily-partitioned chain driven only by declarative automation, with no schedule: raw_support_tickets (Snowflake) -> ticket_classification (LiteLLM, with a blocking schema check) -> ticket_classification_snowflake -> support_cost_model (dbt, daily-partitioned incremental) -> support_cost_daily -> finance_dashboard (HTML). When a new day's partition appears, the root asset materializes. Every later asset is eager, and the Snowflake load and the dbt model also require all upstream blocking checks to pass, so support_cost_model builds a given day only after that day's classification succeeds and passes its checks. finance_dashboard has a cron FreshnessPolicy (deadline 08:00 America/New_York, lower bound 24h), so Dagster flags it if it hasn't refreshed in the 24 hours before 8am.

| Component | Why |
|---|---|
| `database_query` | Pulls each day's new tickets from Snowflake as a daily-partitioned DataFrame; eager automation starts the chain when a new day's partition appears, so no schedule is needed. |
| `litellm_batch_completion` | Produces ticket_classification: one LLM category per ticket, per daily partition, logging llm/model, llm/prompt_version, tokens and cost as metadata. |
| `pandas_dataframe_check` | Blocking, partitioned check on ticket_classification (required columns and category dtype); downstream automation waits for it to pass for the same day. |
| `dataframe_to_snowflake` | Upserts the day's classifications into ANALYTICS.SUPPORT.TICKET_CLASSIFICATION (the dbt source); runs only after ticket_classification's blocking checks pass. |
| `enriched_dbt_project` | Runs support_cost_model as a daily-partitioned incremental dbt model (run_date var = partition key). It depends on ticket_classification and its Snowflake table, and its automation condition is eager AND all_deps_blocking_checks_passed, so a day builds only after that day's classification succeeds and passes its checks. |
| `html_dashboard` | Builds finance_dashboard; eager automation plus FreshnessPolicy.cron(deadline 08:00 America/New_York, lower bound 24h), so it is flagged if not refreshed within the 24 hours before 8am. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Warehouse is Snowflake (database ANALYTICS, schema SUPPORT, warehouse TRANSFORMING). Raw tickets are read from SUPPORT.RAW_TICKETS (ticket_id, subject, body, created_at). Replace these with your real table and columns.
- The dbt project at ./dbt is a minimal stand-in, so `dg check defs` passes in a fresh project. Swap in your real dbt project and point `project:` at it. It is not a defs.yaml, so it is not in the snippets. It has: dbt_project.yml (name/profile support_finance, var run_date); profiles.yml (Snowflake target, every value from env_var('SNOWFLAKE_*', '<dummy default>')); models/sources.yml (source support.ticket_classification with meta.dagster.asset_key [ticket_classification_snowflake], so the dbt source maps onto the Dagster asset that loads it); models/support_cost_model.sql (incremental, delete+insert on classified_date, selecting from source('support','ticket_classification') where to_date(created_at) = var('run_date'), joined to a placeholder cost-per-ticket VALUES table). Replace that table with your real cost rates.
- Installed packages: dagster-community-components==0.10.239, dagster-dbt, dbt-snowflake, litellm, pandas, sqlalchemy, pyarrow, snowflake-connector-python[pandas], snowflake-sqlalchemy, jinja2, dagster-pandas.
- 'Same day' is enforced by giving every asset up to support_cost_model the same daily partitions (start 2026-12-01, America/New_York). Eager only considers the latest partition, so a day's dbt partition waits for that day's classification partition and its blocking check (AutomationCondition.eager() AND all_deps_blocking_checks_passed()). Backfills of older days must be launched by hand.
- No schedule: raw_support_tickets is eager, so it materializes when a new daily partition appears (just after midnight America/New_York), and everything downstream cascades from there. To get finance_dashboard by 08:00, the whole chain must finish within about 8 hours of midnight. If ticket data lands late, add hour_offset to the partitions or a delay.
- Automation conditions and the freshness policy are set with Dagster's post_processing / dbt translation templates (`{{ dg.AutomationCondition... }}`, `{{ dg.FreshnessPolicy.cron(...) }}`). These are deliberate templates that Dagster resolves; the YAML contains no literal `{{ }}` text. Jinja has no `&` operator, so the AND is written as `.__and__(...)`.
- Freshness: finance_dashboard uses FreshnessPolicy.cron(deadline_cron='0 8 * * *', lower_bound_delta=24h, timezone America/New_York). Add a Slack alert policy on freshness failure in Dagster+ if you want to be notified (not built here).
- LLM: model anthropic/claude-haiku-5-5 via LiteLLM, prompt_version ticket-classify-v1, key from ANTHROPIC_API_KEY. The component logs model, prompt version, tokens and cost as asset metadata. Categories are billing, technical, account, bug and other; edit the system prompt and the dbt cost table together.
- Checks: ticket_classification_schema (pandas_dataframe_check, blocking) only checks that ticket_id, created_at and category exist and that category is a string. Possible component gap: no registry check validates DataFrame values (category in an allowed set, non-empty partition) AND supports blocking. great_expectations_check and sql_check have no blocking field. For stricter gating, add a blocking value check in code.
- finance_dashboard is an html_dashboard written to the local folder finance_dashboard_site. On Dagster+ Serverless, add static_site_publish (s3 target) to host it. If your finance dashboard lives in a BI tool (Sigma, Tableau, Looker), replace support_cost_daily and finance_dashboard with that tool's refresh component, and keep the same eager condition and freshness policy.
- Env vars (dummy values in .env locally; set real ones in Dagster+ Deployment > Environment variables): SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, SNOWFLAKE_SQLALCHEMY_URL (snowflake://user:pass@account/ANALYTICS/SUPPORT?warehouse=TRANSFORMING), ANTHROPIC_API_KEY. Optional dbt profile overrides: SNOWFLAKE_ROLE, SNOWFLAKE_WAREHOUSE, SNOWFLAKE_DATABASE, SNOWFLAKE_SCHEMA.
- The declarative automation sensor (default_automation_condition_sensor) must be turned on in the Dagster UI. Nothing was materialized or run against Snowflake or the LLM. Only `dg check defs` and `dg list defs` were run.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_agent_outputs_feeding_pipelines_demo.sh -o setup_dcc_agent_outputs_feeding_pipelines_demo.sh
bash setup_dcc_agent_outputs_feeding_pipelines_demo.sh            # or: bash setup_dcc_agent_outputs_feeding_pipelines_demo.sh my_project_name
cd agent_outputs_feeding_pipelines && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SNOWFLAKE_SQLALCHEMY_URL` | Database Query | yes |
| `ANTHROPIC_API_KEY` | LiteLLM Batch Completion | yes |
| `SNOWFLAKE_ACCOUNT` | DataFrame to Snowflake |  |
| `SNOWFLAKE_USER` | DataFrame to Snowflake |  |
| `SNOWFLAKE_PASSWORD` | DataFrame to Snowflake | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: raw_support_tickets
  description: One day of new support tickets from Snowflake (one daily partition = one created_at date).
  group_name: support
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  query: >-
    SELECT ticket_id, subject, body, created_at
    FROM SUPPORT.RAW_TICKETS
    WHERE TO_DATE(created_at) = :partition_date
  partition_type: daily
  partition_start: "2026-12-01"
  partition_timezone: America/New_York
  kinds: [snowflake]
post_processing:
  assets:
    - target: "*"
      attributes:
        automation_condition: "{{ dg.AutomationCondition.eager() }}"
```

**LiteLLM Batch Completion** (`litellm_batch_completion`)

```yaml
type: dagster_community_components.LitellmBatchCompletionComponent
attributes:
  asset_name: ticket_classification
  description: LLM-generated category for each ticket of the day. Logs llm/model, llm/prompt_version, tokens and cost as metadata.
  group_name: support
  upstream_asset_key: raw_support_tickets
  text_column: body
  output_column: category
  model: anthropic/claude-haiku-5-5
  api_key_env_var: ANTHROPIC_API_KEY
  prompt_version: ticket-classify-v1
  system_prompt: >-
    You classify customer support tickets. Answer with exactly one lowercase word from this list:
    billing, technical, account, bug, other. No punctuation, no explanation.
  prompt_template: "Subject: {subject}\nBody: {body}"
  max_tokens: 5
  temperature: 0.0
  max_workers: 8
  partition_type: daily
  partition_start: "2026-12-01"
  partition_timezone: America/New_York
  retry_policy_max_retries: 2
  retry_policy_delay_seconds: 30
post_processing:
  assets:
    - target: "*"
      attributes:
        automation_condition: "{{ dg.AutomationCondition.eager() }}"
```

**Pandas DataFrame Check** (`pandas_dataframe_check`)

```yaml
type: dagster_community_components.PandasDataframeCheckComponent
attributes:
  asset_key: ticket_classification
  check_name: ticket_classification_schema
  required_columns: [ticket_id, created_at, category]
  column_types:
    category: object
  blocking: true
  partition_type: daily
  partition_start: "2026-12-01"
  partition_timezone: America/New_York
```

**DataFrame to Snowflake** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: ticket_classification_snowflake
  description: Loads the day's ticket classifications into ANALYTICS.SUPPORT.TICKET_CLASSIFICATION, the dbt source for support_cost_model.
  group_name: support
  upstream_asset_key: ticket_classification
  table: TICKET_CLASSIFICATION
  database: ANALYTICS
  schema: SUPPORT
  warehouse: TRANSFORMING
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  if_exists: upsert
  upsert_key_columns: [ticket_id]
  merge_schema: true
  partition_type: daily
  partition_start: "2026-12-01"
  partition_timezone: America/New_York
post_processing:
  assets:
    - target: "*"
      attributes:
        automation_condition: "{{ dg.AutomationCondition.eager().__and__(dg.AutomationCondition.all_deps_blocking_checks_passed()).with_label('eager_after_upstream_checks_pass') }}"
```

**Enriched dbt Project** (`enriched_dbt_project`)

```yaml
type: dagster_community_components.EnrichedDbtProjectComponent
attributes:
  project: "{{ project_root }}/dbt"
  select: support_cost_model
  cli_args:
    - build
    - --vars:
        run_date: "{{ partition_key }}"
  translation:
    group_name: finance
    partitions_def:
      type: daily
      start_date: "2026-12-01"
      timezone: America/New_York
    automation_condition: "{{ dg.AutomationCondition.eager().__and__(dg.AutomationCondition.all_deps_blocking_checks_passed()).with_label('eager_after_upstream_checks_pass') }}"
  asset_overrides:
    model.support_finance.support_cost_model:
      depends_on: [ticket_classification]
```

**Database Query** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: support_cost_daily
  description: Last 30 days of support_cost_model, read back as a DataFrame for the finance dashboard.
  group_name: finance
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  query: >-
    SELECT classified_date, category, ticket_count, support_cost_usd
    FROM ANALYTICS.SUPPORT.SUPPORT_COST_MODEL
    WHERE classified_date >= DATEADD(day, -30, CURRENT_DATE())
    ORDER BY classified_date DESC, support_cost_usd DESC
  deps: [support_cost_model]
  kinds: [snowflake]
post_processing:
  assets:
    - target: "*"
      attributes:
        automation_condition: "{{ dg.AutomationCondition.eager() }}"
```

**HTML Dashboard** (`html_dashboard`)

```yaml
type: dagster_community_components.HtmlDashboardComponent
attributes:
  asset_name: finance_dashboard
  description: Finance view of support cost by ticket category, rebuilt whenever support_cost_model lands a new day.
  group_name: finance
  output_dir: finance_dashboard_site
  title: Support cost
  subtitle: Daily support cost by LLM-classified ticket category (last 30 days)
  theme: light
  timezone: America/New_York
  tables:
    - upstream_asset_key: support_cost_daily
      title: Support cost by day and category
      max_rows: 200
post_processing:
  assets:
    - target: "*"
      attributes:
        automation_condition: "{{ dg.AutomationCondition.eager() }}"
        freshness_policy: "{{ dg.FreshnessPolicy.cron(deadline_cron='0 8 * * *', lower_bound_delta=datetime.timedelta(hours=24), timezone='America/New_York') }}"
```

</details>

## How it was tested

- Build time: 949s (Claude Code + skill, including its own `dg check defs` loop).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 148s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
