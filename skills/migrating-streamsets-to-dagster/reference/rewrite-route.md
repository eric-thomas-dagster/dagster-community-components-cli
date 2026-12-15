# The rewrite route: gates, measured evidence, limits

The second route of the skill (`SKILL.md`, "Phase 4b"). `analyze` writes a facts-only spec per pipeline, and `prompt` writes the instructions. Claude then writes the pipeline's Dagster code from scratch, with `dagster-expert` and `dagster-community-components`. `accept` runs the gates. The converter stays the default and the fallback. This file says what was measured. **Nothing here shows the rewrite route is better than the converter.** All 6 samples were rewritten once each. One was rewritten by the session that built the route; 5 by fresh agents that had only their generated prompt. All 6 passed the gates, and none was run against a real system.

## File and manifest formats

The layout is aligned with the Airflow and RunMyJobs skills' rewrite routes:

- `rewrite/<unit_id>.spec.json` and `.spec.md`, where the unit is a pipeline and `unit_id` is its slug.
- `ESTATE.md` and `estate.json`.
- `<unit_id>.prompt.md` and `ESTATE.prompt.md`.
- `<unit_id>.gates.json`.

In the manifest, each unit gets `route: converter | rewrite`, `gates` (pass, FAIL or not run per gate) and `rewrite_attempt` (a rewrite that failed on a unit the converter had already completed).

The header docstring grammar is shared with those skills: `<id>: replaced by `<asset or sensor>``, `folded into`, `merged into`, `dropped: <reason>`, plus `reimplemented` on a stage whose query or script was not kept verbatim. The accounting ids are:

- the stage instances (`JDBCProducer_01`);
- `error_handling`;
- `trigger`, when the converter gives the pipeline one;
- `retry`, when Retry Pipeline on Error is on;
- `start_event` and `stop_event`, when the pipeline has a real event stage (not a Null one).

The spec states what the converter does with each stage today (translated or stubbed, with its caveats and component-plan gaps). It also states the output asset key the converter uses, which downstream pipelines, their automation rules and the declared lineage depend on.

## The gates (`accept`)

| Gate | What it checks | Notes |
|---|---|---|
| `definitions_load` | The project's definitions load, through `src/<pkg>/definitions.py` when it exists (as `dg` does), else `defs/`. | Run in the project's own Python (`<project>/.venv`, or `--python`). |
| `matches_spec` | Behavioral, because a rewrite picks its own asset boundaries. The output asset key exists. Every stage the header maps names an existing asset or sensor. Every earlier-to-later stage pair (data lanes and event lanes) is kept: the later stage is in the same asset or downstream. The output asset's ancestors include every declared input (external lineage and upstream pipeline assets). The trigger is kept: an automation condition after upstream pipelines, a sensor on the origin, or a schedule. Retries: at least 1 where StreamSets retries forever, otherwise equal. | Pairs that involve a dropped stage, or a stage mapped only to a sensor, are counted and not compared. Pools are not checked, because StreamSets has none (the converter derives one per connection). |
| `texts_preserved` | Each query and script in the stage configuration appears in the unit's code, YAML or a `.sql`/`.groovy`/`.js`/`.hql` file in its folder, or the stage's header line says `reimplemented`. Whitespace and parameter references (`${...}`) are normalised. | Expressions are not compared: Expression Evaluator and Field Mapper ELs are usually reimplemented, and the behavior test covers them. |
| `completeness` | Every accounting id has a header line. | Dropped objects are listed in the detail. |
| `behavior_test` | `tests/test_<unit_id>_behavior.py` exists, names the output asset, and passes. | **Written by the rewrite's author.** It proves what it asserts, not that it asserts everything. The prompt asks it to exercise every lane, a precondition failure, a record sent to error, and a second incremental run. |
| `no_stub_left` | No `SDC-CAVEAT` string outside docstrings in the unit's code. | |
| `no_secret_values` | No credential-looking literal or URL with credentials in the unit's code, YAML or tests. | A pattern scan, not a proof. |
| `no_invented_apis` | Every import resolves, and every component `type:` is a real class (registry classes are loaded, not only looked up). | |

A gate that cannot run fails. Passing all of them means the structure, record paths (as far as the author's test covers them), lineage, trigger, retries, queries and accounting match the source, and the pipeline loads and runs on local stand-ins. It does not mean the behavior matches a Data Collector's; run both on the same input before cutover (`docs/PARITY.md`).

Manifest rules:

- **All gates pass:** every unit of the pipeline is advanced with `route: rewrite`.
- **Any gate fails:** units not yet complete are deferred with the failures, and the converter's output stays the fallback.
- **The converter already completed a unit:** it keeps `route: converter` and gets a `rewrite_attempt` note.

## Sample: what was run

Sample size, stated plainly:

- **Spec and prompt:** 6 pipelines, the committed samples in `tests/fixtures/sdc`, generated for all 6.
- **Rewrite:** **1** pipeline, "AWS Marketplace Data - Disbursed", written and gated. The author was Claude, following the generated prompt in the same session that built the route: one author, one attempt, no variance estimate.

The rewrite is committed as `tests/fixtures/rewrite/aws_marketplace_data_disbursed/`. `tests/test_rewrite.py` runs all 8 gates on it. It also breaks a copy of it 10 ways and checks that the gate that owns each break rejects it: key renamed, lineage lost, retry removed, sensor removed, query changed, a stage not accounted for, a stub left, a secret literal, an invented import, no behavior test.

| Pipeline | Converter | Rewrite | Gates | Same input, same rows? |
|---|---|---|---|---|
| AWS Marketplace Data - Disbursed (7 stages, an S3 event lane into a JDBC Query executor) | 7 of 7 stages translated (record graph, 0 components), status review, 5 caveats | 1 asset (official `dagster_aws` S3Resource, SQLAlchemy), a sensor, a `no_error_records` check, an s3 cursor in materialization metadata | **8 of 8 passed** (first run: 2 failures, both fixed in the route or the prompt, below) | Yes, for the input of `tests/test_end_to_end.py::test_disbursed_pipeline_moves_the_data_and_retires_older_rows`. Both routes give `A1 12.5`, `A2 7.0` and the older row retired (`current = 0`), and a second run inserts nothing. Compared by reading the two tests, not by one harness that runs both. |

What the rewrite did differently from the converter:

- It reimplemented the Field Mapper and Expression Evaluator ELs in Python (regexes); the converter interprets the EL.
- It keeps the S3 cursor as `(LastModified, key)` in materialization metadata; the converter keeps its own cursor in metadata too.
- It counts an UPDATE that fails (no such table) as a JDBC Query executor error record. The converter's handling of that case was not compared.
- Retry forever became 3 retries. This is stated in the header; the converter writes its own retry policy, and the two were not compared.

## Five more pipelines, written blind (2026-12-14)

Each of the other 5 samples went to a fresh agent. It had only its generated prompt, a new `create-dagster` project, the converter's project as a read-only reference, and the `accept` command. It was told not to edit the skill, the spec or the gates, and to report every defect it found in them. These agents were not the session that wrote the route. They were the same model, though, so they are not independent authors.

| Pipeline | Converter today | Rewrite | Accept runs | Agent time |
|---|---|---|---|---|
| AWS Marketplace Data (14 objects, a Stream Selector, a Groovy evaluator) | translated, 0 stubs | 1 asset and a sensor; registry `aws_s3_resource` and `sql_url_resource` (both `code`); Groovy forward-fill reimplemented in Python; moto S3 and SQLite in the test | 1 | 18 min |
| Drift Synchronization for Hive | **4 stubs** (Hive Metadata, Hive Metastore, Hadoop FS, Hive Query) | 3 assets and a schedule; registry `sql_url_resource`, `hdfs_resource`, `hive_table_sync` (DDL planned with its `plan()`); Impala through impyla | 2 | 86 min (59 of them were the author's own test waiting out production retry delays) |
| MySQL CDC to Delta Lake | **stubbed origin** (continuous binlog) | registry `mysql_cdc_monitor` sensor (STOPPED: the source has no trigger), then `cdc_events_to_dataframe`, then a hand-written CDC apply by key | 2 | 19 min |
| MySQL Schema replication to Delta Lake | translated | 1 asset and a schedule; incremental by primary key, resuming after a STOP_PIPELINE | 1 | 20 min |
| Salesforce Accounts to Databricks Delta Lake | translated | 1 asset and a schedule; `salesforce_resource` (`code`) built in Python because its YAML rejects `api_version: "43.0"` (registry ask R1) | 1 | 15 min |

All 5 were accepted. Both failed first runs were false positives in `no_secret_values`: an environment variable name in a constant, and an f-string URL template. Neither held a secret, and both cases are now fixed in the gate (below). Every agent used 200,000 to 255,000 tokens.

The 5 reports listed 56 defects or missing facts in total. Several reports found the same ones. What changed because of them:

- **Spec:**
  - Lane predicates were cut at 400 characters ("predi ..."), so a reader had to rebuild lane-to-consumer routing from the JSON. Values are now printed in full (up to 4,000 characters), with a per-lane table: lane, predicate, the stages that read it.
  - Connections listed only the converter's per-stage names. They now list the secret and plain parameters each stage references (`SDC_SECRET_salesforce_pwd`, `SDC_PARAM_...`), every name the converter's `.env.example` holds for the pipeline, and the naming and precedence rules. One environment then serves both routes during cutover.
  - An unset On Record Error now says `TO_ERROR` (the Data Collector default). Custom CSV delimiter settings that the selected format ignores are dropped. An empty list (no partitions) is kept as a fact. The schedule says it is the converter's default cron. Converter caveats are labelled gaps to close, not behavior to copy.
- **Prompt:**
  - The test paths are generated from the pipeline: its lanes, the stages that reject records, DISCARD and STOP_PIPELINE stages, preconditions (tested directly where the graph cannot reach them), event lanes, and incremental reads. They replace a generic list that asked for things the pipeline did not have.
  - The header lives only in the unit's `__init__.py`. It may name schedules and asset checks. Only the ids in the accounting list need a line.
  - `dagster-expert` and `dg scaffold` are optional, with a fallback. The prompt states the real spec path, the minimum registry release (0.10.232), the full set of tier names, and the plain-package layout.
  - Pool, STOPPED by default for a sensor or schedule the source does not have, idempotent retried writes, `allow_retries=False` for errors a retry cannot fix, and a retry delay the test can set to 0.
- **Gates:**
  - `matches_spec` now checks the pool. It checks that every name in every header line exists (trigger, error handling and retry included, against assets, sensors, schedules and checks). It also checks that a sensor or schedule defaults to STOPPED when the source has no trigger.
  - `no_secret_values` judges the matched value, not the whole line. Environment variable names, templates and placeholders pass. A literal on a line that merely contains "test" no longer does.
  - `accept --out-dir` writes the gate record somewhere other than next to the spec.
- **Converter runtime** (found by reading it as a reference draft). Each fix has a regression test in `tests/test_rewrite_trial_fixes.py`:
  - `str:substring` on a missing field gave the text "None".
  - The JDBC Producer failed the whole run on a missing table instead of sending those records to error.
  - The S3 origin's offset was LastModified alone, so an object sharing the last timestamp was skipped. The offset is now `<LastModified>|<key>`, and an older offset still reads as before.
  - Field Flattener ignored name collisions (the default is TO_ERROR).
- **Registry:** asks R1 to R3 in `component-wishlist-open.md` (Salesforce `api_version`, `cdc_events_to_dataframe` dtypes and table union, undocumented tier names).

The tightened gates were re-run on all 6 rewrites, with the regenerated specs:

- The 5 blind rewrites still passed.
- The committed Disbursed fixture failed the new pool check: the rewrite written in this session had never set `pool`. It has since been fixed.

Not run: the estate prompt followed end to end, a second model or a person as author, repeat runs (no variance estimate), and any comparison against a real Data Collector, S3, MySQL, Hive or Databricks.

Not acted on: these defects need facts the export does not hold. Each rewrite stated its assumption in its header.

- the newline replacement character when it is left at its default;
- whether an S3 batch can span objects;
- the lane order at a CDC destination;
- schema scope for a binlog origin that reads all schemas;
- a WebHDFS address for Hadoop FS.

## Failure patterns found and fixed

The fixes went into the generator, the gate or the prompt, not into the pipeline:

- **The error and event stages are classes, not stages.** The export's `badRecordsHandling`, `startEventStage` and `stopEventStage` hold a stage class (`ToErrorNullDTarget`), so the first spec asked the header to account for an id that no stage has. The spec now states the error destination (class and meaning), and lists only real event stages (`start_event` / `stop_event`, Null ones excluded) as accounting ids.
- **A module that defines `dg.Definitions` hides its other objects.** With `defs = dg.Definitions(resources=...)` in the module, `load_from_defs_folder` loaded 0 assets, because the asset and sensor defined next to it at module level were ignored. `definitions_load` passed (the project loaded) and `matches_spec` failed. Confirmed by moving the asset and sensor into that `Definitions`, the only change, after which they loaded. The rule is now in the prompt.
- **Spec noise.** The export carries every data format's defaults (Avro, XML, NetFlow settings on a CSV origin). The spec keeps only the selected format's settings and the common ones (charset, compression).

## Cost, measured and not measured

Measured on the 6 samples:

- **Size:** after the trial fixes, a spec is 11.2 to 20.0 KB of markdown (it was 9.6 to 17.7 KB) and a prompt about 10 KB more. That is roughly 6,000 to 8,000 tokens at 4 characters per token, an estimate.
- **Agent effort:** 15 to 86 minutes and 200,000 to 255,000 tokens for each blind rewrite, 1 or 2 accept runs.
- **Time:** `accept` takes about 45 seconds on this machine, mostly loading definitions and the behavior test.

Not measured: the output tokens and iterations the rewrite took. The one rewrite passed its behavior test on the first run and the gates on the second; the first gate failures were route and prompt defects, not rewrite iterations.
