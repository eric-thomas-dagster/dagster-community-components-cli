# Incremental entity resolution: a pipeline built from one prompt

**Built by:** Claude Code with the [dagster-community-components skill](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills/dagster-community-components), from the prompt below, taking sensible defaults instead of asking.  
**Tier:** Hard (prompt 18 of the [DCC agent test prompts](dcc_agent_prompts.md))  
**Script:** [`setup_dcc_entity_resolution_demo.sh`](./setup_dcc_entity_resolution_demo.sh)  
**Components:** `salesforce_ingestion`, `stripe_ingestion`, `zendesk_ingestion`, `snowflake_sql_asset`, `database_query`, `agentic_pipeline`, `agent_result_to_dataframe`, `dataframe_to_snowflake`, `approval_audit_asset`, `asset_to_job_trigger_sensor`, `cron_schedule`  
**Validated:** 2026-12-16 against `dagster-community-components` 0.10.239 from PyPI. The script builds the project and `dg check defs` passes: every component's YAML validates and the definitions load. It has **not** been run against live systems; you supply the credentials and run it.

## The prompt

> Every day, match new customer records from Salesforce, Stripe and Zendesk against the existing golden customer table. Use deterministic rules first (email, domain), then an LLM for fuzzy matches on name and address. Auto-merge matches above 0.95 confidence, send 0.75 to 0.95 to human review, and leave the rest unmatched. Keep a merge history table so any merge can be audited or reversed. State must build up across runs, not recompute from scratch.
>
> *Assumptions given to the agent:* Snowflake, S3 and Slack unless the prompt says otherwise; secrets come from env vars; every LLM step logs prompt version, model, tokens and cost as asset metadata; "human approval" means Dagster's human-in-the-loop step.

## What the agent built

A daily Dagster pipeline loads new Salesforce, Stripe and Zendesk customer records into Snowflake incrementally and stages only records never processed before. Deterministic email and corporate-domain rules match first, then Claude scores name and address against blocked golden candidates. SQL applies the thresholds: 0.95 or more merges automatically, 0.75 to 0.95 waits for a Dagster human approval gate, and the rest is recorded as unmatched. Every merge writes a MERGE_HISTORY row with a before-image of the golden record, so merges can be audited and reversed through a reversal-request table. All state (decisions, xref, review queue, processed records) builds up across runs.

| Component | Why |
|---|---|
| `salesforce_ingestion` | Loads Salesforce Contacts and Accounts into Snowflake incrementally (SystemModstamp cursor, merge), so each day only changed records arrive. |
| `stripe_ingestion` | Loads Stripe customers into Snowflake incrementally. |
| `zendesk_ingestion` | Loads Zendesk end users and organizations into Snowflake with merge, giving the third customer source. |
| `snowflake_sql_asset` | Applies requested merge reversals first each run, restoring the golden record from the before-image kept in MERGE_HISTORY and logging who reversed it and why. |
| `database_query` | Blocks the remaining records against the golden table (country plus postal or name prefix, Jaro-Winkler top 3) so the LLM only sees plausible candidates. |
| `agentic_pipeline` | One Claude call per unmatched record scores name and address against its candidates and returns golden_id, confidence and reasoning; it logs prompt version, model, tokens and cost as asset metadata, with a budget cap. |
| `agent_result_to_dataframe` | Turns the LLM scores into rows stamped with run_id, prompt version and model for the audit trail. |
| `dataframe_to_snowflake` | Appends every LLM score to ER.FUZZY_MATCH_SCORES, an append-only record of what the model said. |
| `approval_audit_asset` | Records who approved or rejected each review batch, when and why, from the approval tokens. |
| `asset_to_job_trigger_sensor` | Starts the review-apply job as soon as the review gate materializes after an approval. |
| `cron_schedule` | Runs the whole matching pipeline every day at 06:00 America/New_York. |

## Check before the first run

The agent's own notes on placeholders and on what it couldn't confirm:

- Warehouse is Snowflake: database ANALYTICS, raw schemas RAW_SALESFORCE / RAW_STRIPE / RAW_ZENDESK, entity-resolution state in schema ER, warehouse TRANSFORMING, role ER_ROLE. Replace these to match your account.
- The golden customer table is ANALYTICS.ER.GOLDEN_CUSTOMERS (golden_id, name, email, email_domain, address_line, city, postal_code, country, created_at, updated_at, last_merge_id). It is created if missing. Point the SQL at your real golden table, or map it to that shape.
- Golden customers are at company/account level, so a corporate email domain counts as a deterministic match. A domain only matches if exactly one golden record owns it, and free-mail domains (ER.FREE_EMAIL_DOMAINS, seeded with gmail, outlook and the like) never match. If golden customers are individual people, drop the domain rule from deterministic_matches.
- A merge links the source record to the golden record (ER.GOLDEN_CUSTOMER_XREF) and fills only empty golden attributes (COALESCE). It never overwrites a golden value. Each merge writes an ER.MERGE_HISTORY row holding the source record and a before-image of the golden row.
- To reverse a merge, insert (merge_id, requested_by, reason) into ER.MERGE_REVERSAL_REQUESTS. reverse_merges runs at the start of the next daily run (or materialize it on demand). It restores the before-image only when that merge was the last one applied to the golden record; otherwise it unlinks the record without touching golden attributes. It then marks the history row reversed and puts the source record in ER.UNMATCHED_RECORDS (reason merge_reversed), where it is not re-matched automatically.
- Incremental state: a source record is staged once, the first time it shows up and is missing from ER.PROCESSED_SOURCE_RECORDS / ER.MATCH_DECISIONS. Later edits to an already-processed record are not re-matched. Two new records for the same unknown customer arriving together are both left unmatched; no new golden records are created, as asked ('leave the rest unmatched').
- Raw column names follow dlt's snake_case normalization (Salesforce: first_name, last_name, email, mailing_street, mailing_city, mailing_postal_code, mailing_country, account_id, system_modstamp; Stripe: name, email, address__line1, address__city, address__postal_code, address__country, created; Zendesk users: name, email, role, organization_id, updated_at). Check them against the first load and adjust stg_new_customer_records.
- Fuzzy blocking: a golden candidate must share the country (or have one missing) and either the first 3 postal-code characters or the first 2 name letters. The top 3 by Jaro-Winkler name similarity are kept, with 70 or more required. Records with no candidate skip the LLM and are recorded as unmatched (reason no_candidate).
- Thresholds sit in SQL, not in the model's output: 0.95 or more means auto_merge, 0.75 to 0.95 means review, below 0.75 or an empty golden_id means unmatched. Unreviewed pairs expire to unmatched (review_expired) after 14 days.
- LLM: anthropic/claude-sonnet-5-5 via LiteLLM (ANTHROPIC_API_KEY), temperature 0, prompt version er_match_v1, 8 concurrent calls, budget cap $25 and 5000 calls per run. agentic_pipeline writes agentic_prompt_version, agentic_prompt_hash, model, agentic_step_tokens and agentic_step_cost_usd as asset metadata. fuzzy_scores repeats prompt_version and model in each row as literals (extra_columns); keep them in step with the map step's version and model.
- Human review is batch-level: one approval covers every pending pair in ER.REVIEW_QUEUE at that moment (approve token under s3://acme-dagster-er/approvals/entity_resolution, written from the pending record's approve_by_writing JSON). A rejection stops the batch and its pairs stay pending until they expire. Per-pair decisions would need the dynamic-partition-per-record design (sql_monitor plus a partitioned pipeline). That is a possible improvement, and no registry component offers a per-row review queue that writes back to a warehouse.
- The approval gate uses mode: park. The daily run ends at the gate, and the generated er_review_approval_resume_sensor resumes it after approval. The entity_resolution_review_approved sensor then starts entity_resolution_review_apply_job, which writes the approved pairs and merges them (apply_review_decisions). The gate expires after 336 hours with on_timeout: reject.
- S3 bucket s3://acme-dagster-er (approvals and checkpoints) is a placeholder. It needs AWS credentials (AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / AWS_DEFAULT_REGION) and s3fs.
- Env vars to set (.env locally holds dummy values; in Dagster+ use Deployment > Environment variables): SALESFORCE_USERNAME, SALESFORCE_PASSWORD, SALESFORCE_SECURITY_TOKEN, STRIPE_API_KEY, ZENDESK_SUBDOMAIN, ZENDESK_EMAIL, ZENDESK_API_TOKEN, SNOWFLAKE_DLT_CREDENTIALS (dlt connection string), SNOWFLAKE_SQLALCHEMY_URL (snowflake-sqlalchemy URL), SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER, SNOWFLAKE_PASSWORD, SNOWFLAKE_WAREHOUSE, SNOWFLAKE_ROLE, ANTHROPIC_API_KEY, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_DEFAULT_REGION.
- The Stripe and Zendesk components use dlt verified sources: `uv run dlt init stripe_analytics duckdb` and `uv run dlt init zendesk duckdb` were run in the project root, and stripe was added. The Salesforce component uses simple-salesforce and needs no dlt init. Extra pip deps: dlt[snowflake,duckdb], simple-salesforce, snowflake-connector-python[pandas], snowflake-sqlalchemy, litellm, mcp, jsonschema, anyio<4.15, tabulate, s3fs, stripe.
- Possible component gap: no registry component does entity resolution, golden-record maintenance or a reversible merge history. Search found nothing for entity resolution, identity resolution, golden record or merge history. Those steps are snowflake_sql_asset SQL. precision_match (LLM fuzzy matching) was rejected: it maps one column to a canonical list sent in full on every call and does not log tokens, cost or prompt version.
- apply_review_decisions uses the same SQL as apply_match_decisions, with its own staging table, because a shared asset would create a dependency cycle (apply -> review queue -> gate -> review decisions -> apply). Keep the two in sync when editing.
- Schedule: daily at 06:00 America/New_York, RUNNING, if_running: skip. The approval audit runs hourly.
- Not verified live: nothing was materialized and no outside service was contacted. Only `dg check defs` and `dg list defs` were run. The SQL has never run against Snowflake. Behaviour with an empty day (no new records, so an empty fuzzy batch reaches the DataFrame sink) is unverified.

## Run

You need [`uv`](https://docs.astral.sh/uv/). The script creates a Dagster project, installs `dagster-community-components` plus each component's dependencies, writes one `defs.yaml` per component, asks for each env var below (secrets are read hidden) and saves them to `.env`, then runs `dg check defs`.

```bash
curl -fsSL https://raw.githubusercontent.com/eric-thomas-dagster/dagster-community-components-cli/main/examples/setup_dcc_entity_resolution_demo.sh -o setup_dcc_entity_resolution_demo.sh
bash setup_dcc_entity_resolution_demo.sh            # or: bash setup_dcc_entity_resolution_demo.sh my_project_name
cd entity_resolution && uv run dg dev    # Dagster UI at http://localhost:3000
```

Set `DCC_NO_PROMPT=1` to skip the questions, for example in CI, and fill `.env` yourself.

| Env var | Used by | Secret |
|---|---|---|
| `SALESFORCE_PASSWORD` | Salesforce Ingestion | yes |
| `SALESFORCE_SECURITY_TOKEN` | Salesforce Ingestion | yes |
| `SNOWFLAKE_DLT_CREDENTIALS` | Salesforce Ingestion | yes |
| `SALESFORCE_USERNAME` | Salesforce Ingestion |  |
| `STRIPE_API_KEY` | Stripe Ingestion | yes |
| `ZENDESK_API_TOKEN` | Zendesk Ingestion | yes |
| `ZENDESK_SUBDOMAIN` | Zendesk Ingestion |  |
| `ZENDESK_EMAIL` | Zendesk Ingestion |  |
| `SNOWFLAKE_ACCOUNT` | Snowflake SQL Asset (reverse merges) |  |
| `SNOWFLAKE_USER` | Snowflake SQL Asset (reverse merges) |  |
| `SNOWFLAKE_PASSWORD` | Snowflake SQL Asset (reverse merges) | yes |
| `SNOWFLAKE_WAREHOUSE` | Snowflake SQL Asset (reverse merges) |  |
| `SNOWFLAKE_ROLE` | Snowflake SQL Asset (reverse merges) |  |
| `SNOWFLAKE_SQLALCHEMY_URL` | Database Query (fuzzy candidates) | yes |
| `ANTHROPIC_API_KEY` | Agentic Pipeline (LLM fuzzy match) | yes |

## The YAML

<details><summary>Every component's <code>defs.yaml</code>, as the script writes it</summary>

**Salesforce Ingestion** (`salesforce_ingestion`)

```yaml
type: dagster_community_components.SalesforceIngestionComponent
attributes:
  asset_name: salesforce_customers
  username: "{{ env.SALESFORCE_USERNAME }}"
  password_env_var: SALESFORCE_PASSWORD
  security_token_env_var: SALESFORCE_SECURITY_TOKEN
  sf_objects: [Contact, Account]
  incremental_field: SystemModstamp
  write_disposition: merge
  destination: snowflake
  destination_credentials_env_var: SNOWFLAKE_DLT_CREDENTIALS
  dataset_name: raw_salesforce
  table_name_map:
    Contact: sf_contact
    Account: sf_account
  persist_only: true
  group_name: entity_resolution
  description: Salesforce Contacts and Accounts, loaded incrementally (SystemModstamp cursor) into Snowflake RAW_SALESFORCE.
```

**Stripe Ingestion** (`stripe_ingestion`)

```yaml
type: dagster_community_components.StripeIngestionComponent
attributes:
  asset_name: stripe_customers
  api_key_env_var: STRIPE_API_KEY
  resources: customers
  incremental: true
  destination: snowflake
  destination_credentials_env_var: SNOWFLAKE_DLT_CREDENTIALS
  dataset_name: raw_stripe
  table_name_map:
    customers: stripe_customers
  persist_only: true
  group_name: entity_resolution
  description: Stripe customers, loaded incrementally into Snowflake RAW_STRIPE.
```

**Zendesk Ingestion** (`zendesk_ingestion`)

```yaml
type: dagster_community_components.ZendeskIngestionComponent
attributes:
  asset_name: zendesk_customers
  subdomain: "{{ env.ZENDESK_SUBDOMAIN }}"
  email: "{{ env.ZENDESK_EMAIL }}"
  api_token_env_var: ZENDESK_API_TOKEN
  resources: [users, organizations]
  write_disposition: merge
  destination: snowflake
  destination_credentials_env_var: SNOWFLAKE_DLT_CREDENTIALS
  dataset_name: raw_zendesk
  table_name_map:
    users: zendesk_users
    organizations: zendesk_organizations
  persist_only: true
  group_name: entity_resolution
  description: Zendesk end users and organizations, merged into Snowflake RAW_ZENDESK.
```

**Snowflake SQL Asset (reverse merges)** (`snowflake_sql_asset`)

```yaml
type: dagster_community_components.SnowflakeSqlAssetComponent
attributes:
  asset_key: reverse_merges
  description: >-
    Reverses merges requested in ER.MERGE_REVERSAL_REQUESTS (insert a merge_id, requested_by, reason). Restores the
    golden record's before-image when that merge was the latest applied to it, unlinks the XREF row, marks the
    MERGE_HISTORY row reversed (who, when, why) and parks the source record in UNMATCHED_RECORDS.
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse_env_var: SNOWFLAKE_WAREHOUSE
  role_env_var: SNOWFLAKE_ROLE
  session_database: ANALYTICS
  group_name: entity_resolution
  sql_statements:
    - CREATE SCHEMA IF NOT EXISTS ER
    - >-
      CREATE TABLE IF NOT EXISTS ER.MERGE_REVERSAL_REQUESTS (request_id STRING DEFAULT UUID_STRING(),
      merge_id STRING, requested_by STRING, reason STRING, requested_at TIMESTAMP_TZ DEFAULT CURRENT_TIMESTAMP(),
      processed_at TIMESTAMP_TZ, outcome STRING)
    - >-
      CREATE TABLE IF NOT EXISTS ER.MERGE_HISTORY (merge_id STRING PRIMARY KEY, merged_at TIMESTAMP_TZ,
      source STRING, source_id STRING, golden_id STRING, match_rule STRING, confidence FLOAT, decided_by STRING,
      prompt_version STRING, model STRING, run_id STRING, source_record VARIANT, golden_before VARIANT,
      status STRING, reversed_at TIMESTAMP_TZ, reversed_by STRING, reversal_reason STRING)
    - >-
      CREATE TRANSIENT TABLE IF NOT EXISTS ER.STG_REVERSALS (request_id STRING, merge_id STRING, requested_by STRING,
      reason STRING, golden_id STRING, source STRING, source_id STRING, golden_before VARIANT)
    - BEGIN
    - DELETE FROM ER.STG_REVERSALS
    - >-
      INSERT INTO ER.STG_REVERSALS
      SELECT r.request_id, r.merge_id, r.requested_by, r.reason, h.golden_id, h.source, h.source_id, h.golden_before
      FROM ER.MERGE_REVERSAL_REQUESTS r
      JOIN ER.MERGE_HISTORY h ON h.merge_id = r.merge_id AND h.status = 'active'
      WHERE r.processed_at IS NULL
    - >-
      UPDATE ER.GOLDEN_CUSTOMERS g SET
        email = s.golden_before:EMAIL::STRING,
        email_domain = s.golden_before:EMAIL_DOMAIN::STRING,
        address_line = s.golden_before:ADDRESS_LINE::STRING,
        city = s.golden_before:CITY::STRING,
        postal_code = s.golden_before:POSTAL_CODE::STRING,
        country = s.golden_before:COUNTRY::STRING,
        last_merge_id = s.golden_before:LAST_MERGE_ID::STRING,
        updated_at = CURRENT_TIMESTAMP()
      FROM ER.STG_REVERSALS s
      WHERE g.golden_id = s.golden_id AND g.last_merge_id = s.merge_id
    - >-
      UPDATE ER.GOLDEN_CUSTOMER_XREF x SET active = FALSE, unlinked_at = CURRENT_TIMESTAMP()
      FROM ER.STG_REVERSALS s WHERE x.merge_id = s.merge_id
    - >-
      UPDATE ER.MERGE_HISTORY h
      SET status = 'reversed', reversed_at = CURRENT_TIMESTAMP(), reversed_by = s.requested_by, reversal_reason = s.reason
      FROM ER.STG_REVERSALS s WHERE h.merge_id = s.merge_id
    - >-
      INSERT INTO ER.UNMATCHED_RECORDS (source, source_id, reason, best_golden_id, best_confidence, source_record, recorded_at)
      SELECT s.source, s.source_id, 'merge_reversed', s.golden_id, NULL, h.source_record, CURRENT_TIMESTAMP()
      FROM ER.STG_REVERSALS s JOIN ER.MERGE_HISTORY h ON h.merge_id = s.merge_id
    - >-
      UPDATE ER.PROCESSED_SOURCE_RECORDS p SET outcome = 'reversed', processed_at = CURRENT_TIMESTAMP()
      FROM ER.STG_REVERSALS s WHERE p.source = s.source AND p.source_id = s.source_id
    - >-
      UPDATE ER.MERGE_REVERSAL_REQUESTS r
      SET processed_at = CURRENT_TIMESTAMP(),
          outcome = IFF(r.merge_id IN (SELECT merge_id FROM ER.STG_REVERSALS), 'reversed', 'not_found_or_already_reversed')
      WHERE r.processed_at IS NULL
    - COMMIT
```

**Snowflake SQL Asset (stage new records)** (`snowflake_sql_asset`)

```yaml
type: dagster_community_components.SnowflakeSqlAssetComponent
attributes:
  asset_key: stg_new_customer_records
  description: >-
    Creates the entity-resolution state tables on first run (CREATE IF NOT EXISTS), then stages only the source
    records never processed before (anti-join on ER.PROCESSED_SOURCE_RECORDS), normalized to one shape.
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse_env_var: SNOWFLAKE_WAREHOUSE
  role_env_var: SNOWFLAKE_ROLE
  session_database: ANALYTICS
  deps: [salesforce_customers, stripe_customers, zendesk_customers, reverse_merges]
  group_name: entity_resolution
  sql_statements:
    - CREATE SCHEMA IF NOT EXISTS ER
    - >-
      CREATE TABLE IF NOT EXISTS ER.GOLDEN_CUSTOMERS (golden_id STRING PRIMARY KEY, name STRING, email STRING,
      email_domain STRING, address_line STRING, city STRING, postal_code STRING, country STRING,
      created_at TIMESTAMP_TZ, updated_at TIMESTAMP_TZ, last_merge_id STRING)
    - >-
      CREATE TABLE IF NOT EXISTS ER.GOLDEN_CUSTOMER_XREF (golden_id STRING, source STRING, source_id STRING,
      merge_id STRING, linked_at TIMESTAMP_TZ, active BOOLEAN, unlinked_at TIMESTAMP_TZ)
    - >-
      CREATE TABLE IF NOT EXISTS ER.MATCH_DECISIONS (source STRING, source_id STRING, golden_id STRING,
      match_rule STRING, confidence FLOAT, decision STRING, decided_by STRING, prompt_version STRING, model STRING,
      reasoning STRING, run_id STRING, source_record VARIANT, decided_at TIMESTAMP_TZ, applied_at TIMESTAMP_TZ)
    - >-
      CREATE TABLE IF NOT EXISTS ER.MERGE_HISTORY (merge_id STRING PRIMARY KEY, merged_at TIMESTAMP_TZ,
      source STRING, source_id STRING, golden_id STRING, match_rule STRING, confidence FLOAT, decided_by STRING,
      prompt_version STRING, model STRING, run_id STRING, source_record VARIANT, golden_before VARIANT,
      status STRING, reversed_at TIMESTAMP_TZ, reversed_by STRING, reversal_reason STRING)
    - >-
      CREATE TABLE IF NOT EXISTS ER.REVIEW_QUEUE (source STRING, source_id STRING, golden_id STRING,
      confidence FLOAT, reasoning STRING, source_record VARIANT, queued_at TIMESTAMP_TZ, status STRING,
      decided_at TIMESTAMP_TZ)
    - >-
      CREATE TABLE IF NOT EXISTS ER.UNMATCHED_RECORDS (source STRING, source_id STRING, reason STRING,
      best_golden_id STRING, best_confidence FLOAT, source_record VARIANT, recorded_at TIMESTAMP_TZ)
    - >-
      CREATE TABLE IF NOT EXISTS ER.PROCESSED_SOURCE_RECORDS (source STRING, source_id STRING, outcome STRING,
      processed_at TIMESTAMP_TZ)
    - >-
      CREATE TABLE IF NOT EXISTS ER.MERGE_REVERSAL_REQUESTS (request_id STRING DEFAULT UUID_STRING(),
      merge_id STRING, requested_by STRING, reason STRING, requested_at TIMESTAMP_TZ DEFAULT CURRENT_TIMESTAMP(),
      processed_at TIMESTAMP_TZ, outcome STRING)
    - CREATE TABLE IF NOT EXISTS ER.FREE_EMAIL_DOMAINS (domain STRING)
    - >-
      MERGE INTO ER.FREE_EMAIL_DOMAINS t USING (SELECT column1 AS domain FROM VALUES ('gmail.com'), ('googlemail.com'),
      ('yahoo.com'), ('hotmail.com'), ('outlook.com'), ('live.com'), ('icloud.com'), ('me.com'), ('aol.com'),
      ('proton.me'), ('protonmail.com'), ('gmx.com'), ('mail.com')) s ON t.domain = s.domain
      WHEN NOT MATCHED THEN INSERT (domain) VALUES (s.domain)
    - >-
      CREATE OR REPLACE TRANSIENT TABLE ER.STG_NEW_CUSTOMER_RECORDS AS
      WITH src AS (
        SELECT 'salesforce' AS source, c.id AS source_id,
               TRIM(COALESCE(c.first_name, '') || ' ' || COALESCE(c.last_name, '')) AS person_name,
               a.name AS company_name, LOWER(TRIM(c.email)) AS email,
               c.mailing_street AS address_line, c.mailing_city AS city,
               c.mailing_postal_code AS postal_code, c.mailing_country AS country,
               c.system_modstamp::TIMESTAMP_TZ AS source_updated_at
        FROM RAW_SALESFORCE.SF_CONTACT c LEFT JOIN RAW_SALESFORCE.SF_ACCOUNT a ON a.id = c.account_id
        UNION ALL
        SELECT 'stripe', s.id, s.name, NULL, LOWER(TRIM(s.email)),
               s.address__line1, s.address__city, s.address__postal_code, s.address__country,
               TO_TIMESTAMP_TZ(s.created)
        FROM RAW_STRIPE.STRIPE_CUSTOMERS s
        UNION ALL
        SELECT 'zendesk', u.id::STRING, u.name, o.name, LOWER(TRIM(u.email)), NULL, NULL, NULL, NULL,
               u.updated_at::TIMESTAMP_TZ
        FROM RAW_ZENDESK.ZENDESK_USERS u LEFT JOIN RAW_ZENDESK.ZENDESK_ORGANIZATIONS o ON o.id = u.organization_id
        WHERE u.role = 'end-user'
      )
      SELECT s.*, NULLIF(SPLIT_PART(s.email, '@', 2), '') AS email_domain, CURRENT_TIMESTAMP() AS staged_at
      FROM src s
      WHERE NOT EXISTS (SELECT 1 FROM ER.PROCESSED_SOURCE_RECORDS p
                        WHERE p.source = s.source AND p.source_id = s.source_id)
        AND NOT EXISTS (SELECT 1 FROM ER.MATCH_DECISIONS d
                        WHERE d.source = s.source AND d.source_id = s.source_id)
      QUALIFY ROW_NUMBER() OVER (PARTITION BY s.source, s.source_id ORDER BY s.source_updated_at DESC) = 1
```

**Snowflake SQL Asset (deterministic rules)** (`snowflake_sql_asset`)

```yaml
type: dagster_community_components.SnowflakeSqlAssetComponent
attributes:
  asset_key: deterministic_matches
  description: >-
    Rule-based matching first: exact normalized email, then corporate email domain owned by exactly one golden
    customer (free-mail domains excluded). Writes auto_merge decisions (confidence 1.0) to ER.MATCH_DECISIONS.
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse_env_var: SNOWFLAKE_WAREHOUSE
  role_env_var: SNOWFLAKE_ROLE
  session_database: ANALYTICS
  deps: [stg_new_customer_records]
  group_name: entity_resolution
  sql: |
    INSERT INTO ER.MATCH_DECISIONS (source, source_id, golden_id, match_rule, confidence, decision, decided_by,
                                    reasoning, source_record, decided_at)
    WITH email_match AS (
      SELECT n.source, n.source_id, g.golden_id, 'email' AS match_rule
      FROM ER.STG_NEW_CUSTOMER_RECORDS n
      JOIN ER.GOLDEN_CUSTOMERS g ON LOWER(g.email) = n.email
      WHERE n.email IS NOT NULL
      QUALIFY COUNT(*) OVER (PARTITION BY n.source, n.source_id) = 1
    ),
    domain_owner AS (
      SELECT email_domain, MIN(golden_id) AS golden_id
      FROM ER.GOLDEN_CUSTOMERS
      WHERE email_domain IS NOT NULL
        AND email_domain NOT IN (SELECT domain FROM ER.FREE_EMAIL_DOMAINS)
      GROUP BY email_domain
      HAVING COUNT(*) = 1
    ),
    domain_match AS (
      SELECT n.source, n.source_id, d.golden_id, 'email_domain' AS match_rule
      FROM ER.STG_NEW_CUSTOMER_RECORDS n
      JOIN domain_owner d ON d.email_domain = n.email_domain
      WHERE NOT EXISTS (SELECT 1 FROM email_match e WHERE e.source = n.source AND e.source_id = n.source_id)
    ),
    matches AS (
      SELECT * FROM email_match
      UNION ALL
      SELECT * FROM domain_match
    )
    SELECT m.source, m.source_id, m.golden_id, m.match_rule, 1.0, 'auto_merge', 'rules',
           'deterministic ' || m.match_rule || ' match', OBJECT_CONSTRUCT(n.*), CURRENT_TIMESTAMP()
    FROM matches m
    JOIN ER.STG_NEW_CUSTOMER_RECORDS n ON n.source = m.source AND n.source_id = m.source_id
    WHERE NOT EXISTS (SELECT 1 FROM ER.MATCH_DECISIONS d WHERE d.source = m.source AND d.source_id = m.source_id)
```

**Database Query (fuzzy candidates)** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: fuzzy_candidates
  description: >-
    New records with no deterministic match, each with its top 3 golden candidates (blocked on country plus postal
    prefix or name prefix, ranked by Jaro-Winkler on name). Records with no candidate at 70+ similarity never reach
    the LLM and are recorded as unmatched by apply_match_decisions.
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  deps: [deterministic_matches]
  group_name: entity_resolution
  query: |
    WITH pending AS (
      SELECT n.*, COALESCE(n.company_name, n.person_name) AS match_name
      FROM ANALYTICS.ER.STG_NEW_CUSTOMER_RECORDS n
      WHERE NOT EXISTS (SELECT 1 FROM ANALYTICS.ER.MATCH_DECISIONS d
                        WHERE d.source = n.source AND d.source_id = n.source_id)
    ),
    cand AS (
      SELECT p.source, p.source_id, g.golden_id, g.name AS golden_name, g.email AS golden_email,
             g.address_line AS golden_address, g.city AS golden_city, g.postal_code AS golden_postal_code,
             g.country AS golden_country,
             JAROWINKLER_SIMILARITY(UPPER(p.match_name), UPPER(g.name)) AS name_similarity
      FROM pending p
      JOIN ANALYTICS.ER.GOLDEN_CUSTOMERS g
        ON (g.country = p.country OR p.country IS NULL OR g.country IS NULL)
       AND (LEFT(g.postal_code, 3) = LEFT(p.postal_code, 3)
            OR LEFT(UPPER(g.name), 2) = LEFT(UPPER(p.match_name), 2))
      QUALIFY ROW_NUMBER() OVER (PARTITION BY p.source, p.source_id ORDER BY name_similarity DESC) <= 3
    )
    SELECT p.source, p.source_id, p.person_name, p.company_name, p.email, p.address_line, p.city,
           p.postal_code, p.country,
           TO_JSON(ARRAY_AGG(OBJECT_CONSTRUCT('golden_id', c.golden_id, 'name', c.golden_name,
                                              'email', c.golden_email, 'address', c.golden_address,
                                              'city', c.golden_city, 'postal_code', c.golden_postal_code,
                                              'country', c.golden_country,
                                              'name_similarity', c.name_similarity))) AS candidates_json
    FROM pending p
    JOIN cand c ON c.source = p.source AND c.source_id = p.source_id
    WHERE c.name_similarity >= 70
    GROUP BY p.source, p.source_id, p.person_name, p.company_name, p.email, p.address_line, p.city,
             p.postal_code, p.country
```

**Agentic Pipeline (LLM fuzzy match)** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: er_fuzzy
  description: LLM fuzzy matching on name and address for records the deterministic rules could not match.
  group_name: entity_resolution
  source:
    kind: upstream_asset
    upstream_asset_key: fuzzy_candidates
  policy:
    on_violation: fail
    budget:
      max_cost_usd: 25
      max_llm_calls: 5000
  steps:
    - id: score
      op: map
      version: er_match_v1
      description: One LLM call per unmatched record, scoring it against its blocked golden candidates.
      model: anthropic/claude-sonnet-5-5
      api_key_env_var: ANTHROPIC_API_KEY
      max_concurrent: 8
      max_tokens: 4000
      temperature: 0
      output_join: records
      on_missing_field: retry_once
      system_prompt: >-
        You are a customer entity-resolution judge. Decide whether a new customer record from Salesforce, Stripe
        or Zendesk is the same real-world customer as one of the candidate golden records. Compare person and
        company names (abbreviations, legal suffixes, nicknames, typos, transliteration) and addresses (street
        abbreviations, unit numbers, postal codes). Email and domain were already checked by exact rules and did
        not match, so do not treat a different email as evidence against a match. Be conservative: confidence
        above 0.95 means you would merge without a human; 0.75 to 0.95 means likely but a human should check.
      prompt_template: |-
        New record (with its candidates in candidates_json):
        {item}

        Return the golden_id of the single best candidate (empty string if none is plausible), your confidence
        from 0 to 1 that it is the same customer, which attributes matched, and a one-sentence reason.
      output_schema:
        type: object
        properties:
          golden_id:
            type: string
            description: golden_id of the best candidate, or an empty string when none is plausible
          confidence:
            type: number
            minimum: 0
            maximum: 1
          matched_on:
            type: string
            description: comma-separated attributes that agree, e.g. name,street,postal_code
          reasoning:
            type: string
        required: [golden_id, confidence, matched_on, reasoning]
  outputs:
    assets: [score]
```

**Agent Result to DataFrame (scores)** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: fuzzy_scores
  upstream_asset_key: er_fuzzy_score
  mode: extract
  include_columns: [source, source_id, golden_id, confidence, matched_on, reasoning]
  extra_columns:
    prompt_version: er_match_v1
    model: anthropic/claude-sonnet-5-5
  group_name: entity_resolution
  description: One row per LLM-scored record, stamped with run_id, prompt version and model for the audit trail.
```

**DataFrame to Snowflake (score log)** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: fuzzy_scores_to_snowflake
  upstream_asset_key: fuzzy_scores
  table: FUZZY_MATCH_SCORES
  database: ANALYTICS
  schema: ER
  warehouse: TRANSFORMING
  role: ER_ROLE
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  if_exists: append
  merge_schema: true
  group_name: entity_resolution
  description: Appends every LLM score to ANALYTICS.ER.FUZZY_MATCH_SCORES (raw, never overwritten).
```

**Snowflake SQL Asset (apply decisions)** (`snowflake_sql_asset`)

```yaml
type: dagster_community_components.SnowflakeSqlAssetComponent
attributes:
  asset_key: apply_match_decisions
  description: >-
    Bands LLM scores (>= 0.95 auto-merge, 0.75-0.95 human review, below 0.75 unmatched), folds in approved reviews,
    then applies every unapplied decision in one transaction (staging DDL runs before BEGIN): MERGE_HISTORY row with a before-image of the golden
    record, XREF link, golden attribute fill, review queue, unmatched table, processed-record state. Idempotent.
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse_env_var: SNOWFLAKE_WAREHOUSE
  role_env_var: SNOWFLAKE_ROLE
  session_database: ANALYTICS
  deps: [deterministic_matches, fuzzy_scores_to_snowflake]
  group_name: entity_resolution
  sql_statements:
    - CREATE TABLE IF NOT EXISTS ER.FUZZY_MATCH_SCORES (source STRING, source_id STRING, golden_id STRING, confidence FLOAT, matched_on STRING, reasoning STRING, prompt_version STRING, model STRING, run_id STRING, materialized_at STRING)
    - CREATE TABLE IF NOT EXISTS ER.REVIEW_DECISIONS (source STRING, source_id STRING, golden_id STRING, run_id STRING, materialized_at STRING)
    - CREATE TRANSIENT TABLE IF NOT EXISTS ER.STG_TO_APPLY (merge_id STRING, source STRING, source_id STRING, golden_id STRING, match_rule STRING, confidence FLOAT, decision STRING, decided_by STRING, prompt_version STRING, model STRING, reasoning STRING, run_id STRING, source_record VARIANT, decided_at TIMESTAMP_TZ, applied_at TIMESTAMP_TZ)
    - BEGIN
    - >-
      INSERT INTO ER.MATCH_DECISIONS (source, source_id, golden_id, match_rule, confidence, decision, decided_by,
                                      prompt_version, model, reasoning, run_id, source_record, decided_at)
      SELECT f.source, f.source_id, NULLIF(f.golden_id, ''), 'llm_name_address', f.confidence,
             CASE WHEN NULLIF(f.golden_id, '') IS NULL THEN 'unmatched'
                  WHEN f.confidence >= 0.95 THEN 'auto_merge'
                  WHEN f.confidence >= 0.75 THEN 'review'
                  ELSE 'unmatched' END,
             'llm', f.prompt_version, f.model, f.reasoning, f.run_id, OBJECT_CONSTRUCT(n.*), CURRENT_TIMESTAMP()
      FROM ER.FUZZY_MATCH_SCORES f
      JOIN ER.STG_NEW_CUSTOMER_RECORDS n ON n.source = f.source AND n.source_id = f.source_id
      WHERE NOT EXISTS (SELECT 1 FROM ER.MATCH_DECISIONS d WHERE d.source = f.source AND d.source_id = f.source_id)
      QUALIFY ROW_NUMBER() OVER (PARTITION BY f.source, f.source_id ORDER BY f.materialized_at DESC) = 1
    - >-
      INSERT INTO ER.MATCH_DECISIONS (source, source_id, golden_id, match_rule, confidence, decision, decided_by,
                                      reasoning, source_record, decided_at)
      SELECT n.source, n.source_id, NULL, 'no_candidate', 0, 'unmatched', 'rules',
             'no golden candidate passed blocking', OBJECT_CONSTRUCT(n.*), CURRENT_TIMESTAMP()
      FROM ER.STG_NEW_CUSTOMER_RECORDS n
      WHERE NOT EXISTS (SELECT 1 FROM ER.MATCH_DECISIONS d WHERE d.source = n.source AND d.source_id = n.source_id)
        AND NOT EXISTS (SELECT 1 FROM ER.FUZZY_MATCH_SCORES f WHERE f.source = n.source AND f.source_id = n.source_id)
    - >-
      UPDATE ER.MATCH_DECISIONS d
      SET decision = 'review_approved', decided_by = 'human_review', decided_at = CURRENT_TIMESTAMP(), applied_at = NULL
      FROM (SELECT DISTINCT source, source_id, golden_id FROM ER.REVIEW_DECISIONS) r
      WHERE d.source = r.source AND d.source_id = r.source_id AND d.golden_id = r.golden_id AND d.decision = 'review'
    - >-
      UPDATE ER.MATCH_DECISIONS
      SET decision = 'unmatched', match_rule = 'review_expired', applied_at = NULL
      WHERE decision = 'review' AND decided_at < DATEADD(day, -14, CURRENT_TIMESTAMP())
    - DELETE FROM ER.STG_TO_APPLY
    - >-
      INSERT INTO ER.STG_TO_APPLY (merge_id, source, source_id, golden_id, match_rule, confidence, decision, decided_by,
                                   prompt_version, model, reasoning, run_id, source_record, decided_at, applied_at)
      SELECT UUID_STRING(), source, source_id, golden_id, match_rule, confidence, decision, decided_by,
             prompt_version, model, reasoning, run_id, source_record, decided_at, applied_at
      FROM ER.MATCH_DECISIONS WHERE applied_at IS NULL
    - >-
      INSERT INTO ER.MERGE_HISTORY (merge_id, merged_at, source, source_id, golden_id, match_rule, confidence,
                                    decided_by, prompt_version, model, run_id, source_record, golden_before, status)
      SELECT a.merge_id, CURRENT_TIMESTAMP(), a.source, a.source_id, a.golden_id, a.match_rule, a.confidence,
             a.decided_by, a.prompt_version, a.model, a.run_id, a.source_record, OBJECT_CONSTRUCT_KEEP_NULL(g.*), 'active'
      FROM ER.STG_TO_APPLY a JOIN ER.GOLDEN_CUSTOMERS g ON g.golden_id = a.golden_id
      WHERE a.decision IN ('auto_merge', 'review_approved')
    - >-
      INSERT INTO ER.GOLDEN_CUSTOMER_XREF (golden_id, source, source_id, merge_id, linked_at, active)
      SELECT golden_id, source, source_id, merge_id, CURRENT_TIMESTAMP(), TRUE
      FROM ER.STG_TO_APPLY WHERE decision IN ('auto_merge', 'review_approved')
    - >-
      MERGE INTO ER.GOLDEN_CUSTOMERS g
      USING (SELECT golden_id, merge_id, source_record AS r FROM ER.STG_TO_APPLY
             WHERE decision IN ('auto_merge', 'review_approved')
             QUALIFY ROW_NUMBER() OVER (PARTITION BY golden_id ORDER BY confidence DESC, merge_id) = 1) a
      ON g.golden_id = a.golden_id
      WHEN MATCHED THEN UPDATE SET
        email = COALESCE(g.email, a.r:EMAIL::STRING),
        email_domain = COALESCE(g.email_domain, a.r:EMAIL_DOMAIN::STRING),
        address_line = COALESCE(g.address_line, a.r:ADDRESS_LINE::STRING),
        city = COALESCE(g.city, a.r:CITY::STRING),
        postal_code = COALESCE(g.postal_code, a.r:POSTAL_CODE::STRING),
        country = COALESCE(g.country, a.r:COUNTRY::STRING),
        updated_at = CURRENT_TIMESTAMP(),
        last_merge_id = a.merge_id
    - >-
      INSERT INTO ER.REVIEW_QUEUE (source, source_id, golden_id, confidence, reasoning, source_record, queued_at, status)
      SELECT source, source_id, golden_id, confidence, reasoning, source_record, CURRENT_TIMESTAMP(), 'pending'
      FROM ER.STG_TO_APPLY WHERE decision = 'review'
    - >-
      UPDATE ER.REVIEW_QUEUE q
      SET status = CASE WHEN a.decision = 'review_approved' THEN 'approved' ELSE 'expired' END,
          decided_at = CURRENT_TIMESTAMP()
      FROM ER.STG_TO_APPLY a
      WHERE q.source = a.source AND q.source_id = a.source_id AND q.status = 'pending'
        AND a.decision IN ('review_approved', 'unmatched')
    - >-
      INSERT INTO ER.UNMATCHED_RECORDS (source, source_id, reason, best_golden_id, best_confidence, source_record, recorded_at)
      SELECT source, source_id, match_rule, golden_id, confidence, source_record, CURRENT_TIMESTAMP()
      FROM ER.STG_TO_APPLY WHERE decision = 'unmatched'
    - >-
      MERGE INTO ER.PROCESSED_SOURCE_RECORDS p
      USING (SELECT source, source_id, ANY_VALUE(decision) AS decision FROM ER.STG_TO_APPLY GROUP BY source, source_id) a
      ON p.source = a.source AND p.source_id = a.source_id
      WHEN MATCHED THEN UPDATE SET outcome = a.decision, processed_at = CURRENT_TIMESTAMP()
      WHEN NOT MATCHED THEN INSERT (source, source_id, outcome, processed_at)
        VALUES (a.source, a.source_id, a.decision, CURRENT_TIMESTAMP())
    - >-
      UPDATE ER.MATCH_DECISIONS d SET applied_at = CURRENT_TIMESTAMP()
      FROM ER.STG_TO_APPLY a
      WHERE d.source = a.source AND d.source_id = a.source_id AND d.applied_at IS NULL
    - COMMIT
```

**Database Query (pending reviews)** (`database_query`)

```yaml
type: dagster_community_components.DatabaseQueryComponent
attributes:
  asset_name: review_queue_pending
  description: Every pair still waiting for a human (0.75 to 0.95 confidence), oldest first.
  database_url_env_var: SNOWFLAKE_SQLALCHEMY_URL
  deps: [apply_match_decisions]
  group_name: entity_resolution
  query: |
    SELECT q.source, q.source_id, q.golden_id, ROUND(q.confidence, 3) AS confidence, q.reasoning,
           q.source_record:PERSON_NAME::STRING AS new_person_name,
           q.source_record:COMPANY_NAME::STRING AS new_company_name,
           q.source_record:ADDRESS_LINE::STRING AS new_address,
           g.name AS golden_name, g.address_line AS golden_address, q.queued_at
    FROM ANALYTICS.ER.REVIEW_QUEUE q
    JOIN ANALYTICS.ER.GOLDEN_CUSTOMERS g ON g.golden_id = q.golden_id
    WHERE q.status = 'pending'
    ORDER BY q.queued_at
```

**Agentic Pipeline (human review gate)** (`agentic_pipeline`)

```yaml
type: dagster_community_components.AgenticPipelineComponent
attributes:
  asset_name_prefix: er_review
  description: Human-in-the-loop gate for the 0.75 to 0.95 confidence merges.
  group_name: entity_resolution
  source:
    kind: upstream_asset
    upstream_asset_key: review_queue_pending
  steps:
    - id: pending
      op: filter
      description: The pending review pairs (skips the gate when the queue is empty).
      condition: confidence >= 0.75
    - id: gate
      op: approve
      description: Approved batch of review pairs; materializes only after a reviewer approves.
      source: pending
      when:
        source: pending
        field: n_items
        gt: 0
        on_skip: marker
      approval_dir: s3://acme-dagster-er/approvals/entity_resolution
      mode: park
      bind_to: [text]
      park_expires_hours: 336
      on_timeout: reject
      on_reject: stop
      summary: >-
        Customer merges with 0.75 to 0.95 LLM confidence are waiting for review. Each row pairs a new
        Salesforce/Stripe/Zendesk record with a golden customer. Approve to merge all listed pairs.
  outputs:
    assets: [pending, gate]
```

**Agent Result to DataFrame (approved pairs)** (`agent_result_to_dataframe`)

```yaml
type: dagster_community_components.AgentResultToDataFrameComponent
attributes:
  asset_name: review_decisions
  upstream_asset_key: er_review_gate
  mode: extract
  on_parse_error: keep_raw
  include_columns: [source, source_id, golden_id]
  group_name: entity_resolution
  description: The approved review pairs as rows (run_id and materialized_at added).
```

**DataFrame to Snowflake (review decisions)** (`dataframe_to_snowflake`)

```yaml
type: dagster_community_components.DataframeToSnowflakeComponent
attributes:
  asset_name: review_decisions_to_snowflake
  upstream_asset_key: review_decisions
  table: REVIEW_DECISIONS
  database: ANALYTICS
  schema: ER
  warehouse: TRANSFORMING
  role: ER_ROLE
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  if_exists: append
  merge_schema: true
  group_name: entity_resolution
  description: Appends approved review pairs to ANALYTICS.ER.REVIEW_DECISIONS.
```

**Snowflake SQL Asset (apply approved reviews)** (`snowflake_sql_asset`)

```yaml
type: dagster_community_components.SnowflakeSqlAssetComponent
attributes:
  asset_key: apply_review_decisions
  description: >-
    Runs after a reviewer approves a batch: the same idempotent apply as apply_match_decisions (same SQL), so the
    approved pairs in ER.REVIEW_DECISIONS become review_approved decisions and are merged, with MERGE_HISTORY rows
    and before-images, in one transaction.
  account_env_var: SNOWFLAKE_ACCOUNT
  user_env_var: SNOWFLAKE_USER
  password_env_var: SNOWFLAKE_PASSWORD
  warehouse_env_var: SNOWFLAKE_WAREHOUSE
  role_env_var: SNOWFLAKE_ROLE
  session_database: ANALYTICS
  deps: [review_decisions_to_snowflake]
  group_name: entity_resolution
  sql_statements:
    - CREATE TABLE IF NOT EXISTS ER.FUZZY_MATCH_SCORES (source STRING, source_id STRING, golden_id STRING, confidence FLOAT, matched_on STRING, reasoning STRING, prompt_version STRING, model STRING, run_id STRING, materialized_at STRING)
    - CREATE TABLE IF NOT EXISTS ER.REVIEW_DECISIONS (source STRING, source_id STRING, golden_id STRING, run_id STRING, materialized_at STRING)
    - CREATE TRANSIENT TABLE IF NOT EXISTS ER.STG_TO_APPLY_REVIEW (merge_id STRING, source STRING, source_id STRING, golden_id STRING, match_rule STRING, confidence FLOAT, decision STRING, decided_by STRING, prompt_version STRING, model STRING, reasoning STRING, run_id STRING, source_record VARIANT, decided_at TIMESTAMP_TZ, applied_at TIMESTAMP_TZ)
    - BEGIN
    - >-
      INSERT INTO ER.MATCH_DECISIONS (source, source_id, golden_id, match_rule, confidence, decision, decided_by,
                                      prompt_version, model, reasoning, run_id, source_record, decided_at)
      SELECT f.source, f.source_id, NULLIF(f.golden_id, ''), 'llm_name_address', f.confidence,
             CASE WHEN NULLIF(f.golden_id, '') IS NULL THEN 'unmatched'
                  WHEN f.confidence >= 0.95 THEN 'auto_merge'
                  WHEN f.confidence >= 0.75 THEN 'review'
                  ELSE 'unmatched' END,
             'llm', f.prompt_version, f.model, f.reasoning, f.run_id, OBJECT_CONSTRUCT(n.*), CURRENT_TIMESTAMP()
      FROM ER.FUZZY_MATCH_SCORES f
      JOIN ER.STG_NEW_CUSTOMER_RECORDS n ON n.source = f.source AND n.source_id = f.source_id
      WHERE NOT EXISTS (SELECT 1 FROM ER.MATCH_DECISIONS d WHERE d.source = f.source AND d.source_id = f.source_id)
      QUALIFY ROW_NUMBER() OVER (PARTITION BY f.source, f.source_id ORDER BY f.materialized_at DESC) = 1
    - >-
      INSERT INTO ER.MATCH_DECISIONS (source, source_id, golden_id, match_rule, confidence, decision, decided_by,
                                      reasoning, source_record, decided_at)
      SELECT n.source, n.source_id, NULL, 'no_candidate', 0, 'unmatched', 'rules',
             'no golden candidate passed blocking', OBJECT_CONSTRUCT(n.*), CURRENT_TIMESTAMP()
      FROM ER.STG_NEW_CUSTOMER_RECORDS n
      WHERE NOT EXISTS (SELECT 1 FROM ER.MATCH_DECISIONS d WHERE d.source = n.source AND d.source_id = n.source_id)
        AND NOT EXISTS (SELECT 1 FROM ER.FUZZY_MATCH_SCORES f WHERE f.source = n.source AND f.source_id = n.source_id)
    - >-
      UPDATE ER.MATCH_DECISIONS d
      SET decision = 'review_approved', decided_by = 'human_review', decided_at = CURRENT_TIMESTAMP(), applied_at = NULL
      FROM (SELECT DISTINCT source, source_id, golden_id FROM ER.REVIEW_DECISIONS) r
      WHERE d.source = r.source AND d.source_id = r.source_id AND d.golden_id = r.golden_id AND d.decision = 'review'
    - >-
      UPDATE ER.MATCH_DECISIONS
      SET decision = 'unmatched', match_rule = 'review_expired', applied_at = NULL
      WHERE decision = 'review' AND decided_at < DATEADD(day, -14, CURRENT_TIMESTAMP())
    - DELETE FROM ER.STG_TO_APPLY_REVIEW
    - >-
      INSERT INTO ER.STG_TO_APPLY_REVIEW (merge_id, source, source_id, golden_id, match_rule, confidence, decision, decided_by,
                                   prompt_version, model, reasoning, run_id, source_record, decided_at, applied_at)
      SELECT UUID_STRING(), source, source_id, golden_id, match_rule, confidence, decision, decided_by,
             prompt_version, model, reasoning, run_id, source_record, decided_at, applied_at
      FROM ER.MATCH_DECISIONS WHERE applied_at IS NULL
    - >-
      INSERT INTO ER.MERGE_HISTORY (merge_id, merged_at, source, source_id, golden_id, match_rule, confidence,
                                    decided_by, prompt_version, model, run_id, source_record, golden_before, status)
      SELECT a.merge_id, CURRENT_TIMESTAMP(), a.source, a.source_id, a.golden_id, a.match_rule, a.confidence,
             a.decided_by, a.prompt_version, a.model, a.run_id, a.source_record, OBJECT_CONSTRUCT_KEEP_NULL(g.*), 'active'
      FROM ER.STG_TO_APPLY_REVIEW a JOIN ER.GOLDEN_CUSTOMERS g ON g.golden_id = a.golden_id
      WHERE a.decision IN ('auto_merge', 'review_approved')
    - >-
      INSERT INTO ER.GOLDEN_CUSTOMER_XREF (golden_id, source, source_id, merge_id, linked_at, active)
      SELECT golden_id, source, source_id, merge_id, CURRENT_TIMESTAMP(), TRUE
      FROM ER.STG_TO_APPLY_REVIEW WHERE decision IN ('auto_merge', 'review_approved')
    - >-
      MERGE INTO ER.GOLDEN_CUSTOMERS g
      USING (SELECT golden_id, merge_id, source_record AS r FROM ER.STG_TO_APPLY_REVIEW
             WHERE decision IN ('auto_merge', 'review_approved')
             QUALIFY ROW_NUMBER() OVER (PARTITION BY golden_id ORDER BY confidence DESC, merge_id) = 1) a
      ON g.golden_id = a.golden_id
      WHEN MATCHED THEN UPDATE SET
        email = COALESCE(g.email, a.r:EMAIL::STRING),
        email_domain = COALESCE(g.email_domain, a.r:EMAIL_DOMAIN::STRING),
        address_line = COALESCE(g.address_line, a.r:ADDRESS_LINE::STRING),
        city = COALESCE(g.city, a.r:CITY::STRING),
        postal_code = COALESCE(g.postal_code, a.r:POSTAL_CODE::STRING),
        country = COALESCE(g.country, a.r:COUNTRY::STRING),
        updated_at = CURRENT_TIMESTAMP(),
        last_merge_id = a.merge_id
    - >-
      INSERT INTO ER.REVIEW_QUEUE (source, source_id, golden_id, confidence, reasoning, source_record, queued_at, status)
      SELECT source, source_id, golden_id, confidence, reasoning, source_record, CURRENT_TIMESTAMP(), 'pending'
      FROM ER.STG_TO_APPLY_REVIEW WHERE decision = 'review'
    - >-
      UPDATE ER.REVIEW_QUEUE q
      SET status = CASE WHEN a.decision = 'review_approved' THEN 'approved' ELSE 'expired' END,
          decided_at = CURRENT_TIMESTAMP()
      FROM ER.STG_TO_APPLY_REVIEW a
      WHERE q.source = a.source AND q.source_id = a.source_id AND q.status = 'pending'
        AND a.decision IN ('review_approved', 'unmatched')
    - >-
      INSERT INTO ER.UNMATCHED_RECORDS (source, source_id, reason, best_golden_id, best_confidence, source_record, recorded_at)
      SELECT source, source_id, match_rule, golden_id, confidence, source_record, CURRENT_TIMESTAMP()
      FROM ER.STG_TO_APPLY_REVIEW WHERE decision = 'unmatched'
    - >-
      MERGE INTO ER.PROCESSED_SOURCE_RECORDS p
      USING (SELECT source, source_id, ANY_VALUE(decision) AS decision FROM ER.STG_TO_APPLY_REVIEW GROUP BY source, source_id) a
      ON p.source = a.source AND p.source_id = a.source_id
      WHEN MATCHED THEN UPDATE SET outcome = a.decision, processed_at = CURRENT_TIMESTAMP()
      WHEN NOT MATCHED THEN INSERT (source, source_id, outcome, processed_at)
        VALUES (a.source, a.source_id, a.decision, CURRENT_TIMESTAMP())
    - >-
      UPDATE ER.MATCH_DECISIONS d SET applied_at = CURRENT_TIMESTAMP()
      FROM ER.STG_TO_APPLY_REVIEW a
      WHERE d.source = a.source AND d.source_id = a.source_id AND d.applied_at IS NULL
    - COMMIT
```

**Approval Audit Asset** (`approval_audit_asset`)

```yaml
type: dagster_community_components.ApprovalAuditAssetComponent
attributes:
  asset_name: er_review_approval_audit
  approval_dir: s3://acme-dagster-er/approvals/entity_resolution
  schedule_cron: "0 * * * *"
  group_name: entity_resolution
  description: Who approved or rejected each review batch, when and why (from the approval tokens).
```

**Asset to Job Trigger Sensor** (`asset_to_job_trigger_sensor`)

```yaml
type: dagster_community_components.AssetToJobTriggerSensorComponent
attributes:
  sensor_name: entity_resolution_review_approved
  monitored_selection: [er_review_gate]
  job_name: entity_resolution_review_apply_job
  minimum_interval_seconds: 60
  default_status: running
```

**Cron Schedule (daily)** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: entity_resolution_daily
  cron_expression: "0 6 * * *"
  execution_timezone: America/New_York
  default_status: RUNNING
  if_running: skip
  asset_keys:
    - reverse_merges
    - salesforce_customers
    - stripe_customers
    - zendesk_customers
    - stg_new_customer_records
    - deterministic_matches
    - fuzzy_candidates
    - er_fuzzy_score
    - fuzzy_scores
    - fuzzy_scores_to_snowflake
    - apply_match_decisions
    - review_queue_pending
    - er_review_pending
    - er_review_gate
```

**Cron Schedule (review apply job)** (`cron_schedule`)

```yaml
type: dagster_community_components.CronScheduleComponent
attributes:
  schedule_name: entity_resolution_review_apply
  job_name: entity_resolution_review_apply_job
  cron_expression: "0 18 * * *"
  execution_timezone: America/New_York
  default_status: STOPPED
  if_running: skip
  asset_keys:
    - review_decisions
    - review_decisions_to_snowflake
    - apply_review_decisions
```

</details>

## How it was tested

- Build time: 1303s (Claude Code + skill, including its own `dg check defs` loop).
- The generated script ran without prompts (dummy env values) against `dagster-community-components` 0.10.239 from PyPI and finished `dg check defs` in 139s.
- Not done: a materialization against real accounts (warehouse, Slack, LLM provider and the rest). Expect to adjust placeholders (channel IDs, table names) on the first run.
