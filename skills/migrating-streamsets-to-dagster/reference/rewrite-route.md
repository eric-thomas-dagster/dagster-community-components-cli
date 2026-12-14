# The rewrite route: gates, measured evidence, limits

The second route of the skill (`SKILL.md`, "Phase 4b"). `analyze` writes a facts-only spec per pipeline, and `prompt` writes the instructions. Claude then writes the pipeline's Dagster code from scratch, with `dagster-expert` and `dagster-community-components`. `accept` runs the gates. The converter stays the default and the fallback. This file says what was measured. **Nothing here shows the rewrite route is better than the converter**: one pipeline was rewritten, by one author, once.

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

Not run: the rewrite of the 5 other samples. That includes the 2 pipelines where the route should earn its keep: "Drift Synchronization for Hive" (4 stubs) and "MySQL CDC to Delta Lake" (a stubbed continuous origin). Also not run: the estate prompt followed end to end, a second author, any comparison against a real Data Collector or real S3 or MySQL, and repeat runs.

## Failure patterns found and fixed

The fixes went into the generator, the gate or the prompt, not into the pipeline:

- **The error and event stages are classes, not stages.** The export's `badRecordsHandling`, `startEventStage` and `stopEventStage` hold a stage class (`ToErrorNullDTarget`), so the first spec asked the header to account for an id that no stage has. The spec now states the error destination (class and meaning), and lists only real event stages (`start_event` / `stop_event`, Null ones excluded) as accounting ids.
- **A module that defines `dg.Definitions` hides its other objects.** With `defs = dg.Definitions(resources=...)` in the module, `load_from_defs_folder` loaded 0 assets, because the asset and sensor defined next to it at module level were ignored. `definitions_load` passed (the project loaded) and `matches_spec` failed. Confirmed by moving the asset and sensor into that `Definitions`, the only change, after which they loaded. The rule is now in the prompt.
- **Spec noise.** The export carries every data format's defaults (Avro, XML, NetFlow settings on a CSV origin). The spec keeps only the selected format's settings and the common ones (charset, compression).

## Cost, measured and not measured

Measured on the 6 samples:

- **Size:** a spec is 9.6 to 17.7 KB of markdown and a prompt 19.7 to 27.6 KB (roughly 5,000 to 7,000 tokens at 4 characters per token, an estimate).
- **Time:** `accept` takes about 45 seconds on this machine, mostly loading definitions and the behavior test.

Not measured: the output tokens and iterations the rewrite took. The one rewrite passed its behavior test on the first run and the gates on the second; the first gate failures were route and prompt defects, not rewrite iterations.
