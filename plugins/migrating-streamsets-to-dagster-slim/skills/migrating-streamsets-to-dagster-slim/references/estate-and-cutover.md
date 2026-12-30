# Intake, estate migration and cutover

## Contents

- [Intake](#intake)
- [Migrating a whole estate](#migrating-a-whole-estate)
- [Cutover](#cutover)

## Intake

Ask the customer for:

1. **Pipeline exports.** Data Collector: select pipelines, Export (a JSON file each, or a `.zip`). Control Hub: Pipelines, select, Export (a `.zip`). With or without library definitions; both read the same. The Python SDK's `export_pipelines()` also works.
2. **A note on secrets.** Exports can carry credentials in runtime parameters (`constants`) and stage properties. Ask them to send the archive through their approved channel, and tell them what it may contain. You never copy those values.
3. **Which pipelines are continuous** (CDC, Kafka, HTTP server, directory spooling, file tail), and whether lag matters.
4. **What starts each batch pipeline**: a Control Hub schedule (cron and time zone), an external scheduler, manual. The export holds none of it.
5. **Control Hub job ids** for pipelines that stay in StreamSets (tier 1).
6. **Which pipelines are retired or duplicated** (estates accumulate copies).
7. **Which databases** the JDBC stages point at (SQLAlchemy URLs derive automatically only for MySQL, MariaDB, PostgreSQL and Redshift).
8. **The Data Collector or Transformer version**: expression functions, defaults and property names differ between versions.
9. **Scripting stages** (Groovy, Jython, JavaScript): those are rewritten by hand.
10. **Encryption and hashing**: which pipelines encrypt, decrypt, hash or mask fields; the key provider (AWS KMS key ARN, or a user-supplied key and who holds it); the encryption context; and whether data StreamSets already encrypted must still be decrypted after the move.
11. **Error destinations** other than Discard, and who reads them.
12. **Scratch destinations** for the side-by-side run: a schema, bucket prefix or topic both systems may write to.

## Migrating a whole estate

1. **Inventory** every export into `rewrite/inventory.md`: title, id, shape, tier, MECH / JUDG / REDESIGN, stage classes, scripting and encryption stages, parameter names, fixed sources and destinations, and which pipelines read what another writes (same table, bucket prefix, topic). That last column gives the order: upstream pipelines first.
2. **Tier 1 first.** Put every Control Hub job in one `StreamSetsWorkspaceComponent` (`action: noop`) so the whole estate is visible in Dagster before anything moves.
3. **Shared pieces once**, by the coordinator: the Dagster project, `pyproject.toml` dependencies (drivers, `dagster-community-components>=0.10.321`, `dagster-aws` when S3 is used), shared resources (one per connection, named after its pool), `.env.example` with every name from export-format.md (names only), and the external lineage assets that several pipelines share.
4. **One pipeline per subagent** (the `streamsets-pipeline-migrator` agent), about five at a time. Give each the export file, the unit name, the shared resource keys and pool names it may use, the asset keys of upstream pipelines, and its scratch folder `tmp/<unit>/`. Agents write only `src/<pkg>/defs/<unit>/`, `tests/test_<unit>_behavior.py`, `rewrite/<unit>.spec.md` and files under `tmp/<unit>/`; changes to shared files are requested in their reports.
5. **Merge and check** after each batch: `dg check defs`, `dg list defs`, the whole test suite; fix asset-key or name collisions in the coordinator.
6. **Log** each unit in `rewrite/migration-log.md`: tier, shape, status (accepted, deferred with the failing check, tier 1), MECH / JUDG / REDESIGN, the differences, environment variable names, open questions.

Pipelines that write the same destination share a pool; set its limit with `dagster instance concurrency set <pool> <n>` when the database needs it.

## Cutover

One pipeline at a time, by a person, with the owner's approval. Write `cutover/<unit>.md`:

1. **Blockers first**: any `SDC-CAVEAT` left, open JUDG items, deferred stages.
2. **Evidence**: acceptance checks 1 to 10, and the side-by-side comparison (both systems on the same bounded input into scratch destinations, destination rows compared), with what it did **not** observe (types, ordering, null handling, volume, error records). Loading definitions proves structure, not data.
3. **Before**: every variable in `.env.example` that the unit reads is set in the Dagster deployment (secret store for `SDC_SECRET_*`); the pool limit if needed.
4. **Offsets**: decide where Dagster starts. StreamSets' stored offset is not in the export: set the asset's initial offset (an `SDC_PARAM_*` or a first-run config value) to where StreamSets stopped, or accept a full re-read into an idempotent destination. Write the decision down.
5. **Switch**: confirm no StreamSets run of the pipeline is in flight and note its last offset or last processed key; stop the StreamSets job in Control Hub (or the pipeline in Data Collector) and wait until it is inactive; materialize the Dagster asset once by hand and compare with the evidence; then start the Dagster schedule or sensor (or enable the automation condition sensor for eager assets; a CDC monitor gets its start position first). Upstream pipelines switch before, or together with, the pipelines that read their output.
6. **Watch** the first runs: rows written, `no_error_records`, the offset advancing, no duplicate rows.
7. **Re-point** alerts, SLAs and downstream consumers that watched the StreamSets job at the Dagster asset (notifications in the export become `event_automation` or alert policies; nothing else carries over).
8. **Rollback**: stop the Dagster schedule or sensor, restart the StreamSets job from the offset noted at the switch. Rows Dagster wrote stay: name who reconciles rows written twice, and whether the destination tolerates a re-read.
9. **Decommission** the StreamSets pipeline only after an agreed period with no rollback and the owner's confirmation, and keep the export. Rotate any credential from the export that was pasted anywhere on the way.

You print these steps; you never stop a StreamSets job, start a Dagster schedule or write to a production destination yourself.
