---
name: migrating-snaplogic-to-dagster
description: Guide for migrating SnapLogic pipelines (.slp exports), triggered and scheduled tasks and accounts to Dagster. Use when the user mentions migrating, porting, converting or moving off SnapLogic to Dagster, wants to assess such a migration, or asks what a SnapLogic snap (Mapper, Router, Pipeline Execute, HTTP Client, an ELT or database snap) maps to in Dagster. Load dagster-expert alongside this skill for Dagster specifics.
---

# SnapLogic to Dagster migration

Migrate honestly and incrementally: SnapLogic stays authoritative until parity is shown, every source object gets an explicit disposition, and semantic differences are documented, never papered over.

**Status: deterministic converter, converted and tested against documented behavior only.** The tool loads `.slp` files, inventories snap classes, converts pipelines to a Dagster project (tier 3) and writes a cutover pack. No SnapLogic engine was available, so never present output as equivalent to SnapLogic: say "converted and tested against documented behavior only", report each pipeline's component coverage (native, native-with-todo, stub, unsupported) and name the stubs and TODOs.

## Install first

```
uv sync --extra dev                 # loader, inventory, tests (click, pytest)
uv sync --extra registry            # dagster, dg and dagster-community-components>=0.10.237: needed to load the tier 1 component and to validate generated projects. The generated project's own pyproject lists what its code needs (dagster-aws + psycopg2 for Redshift, sqlalchemy + pymssql for SQL Server, dagster-aws + boto3 for an S3 account, paramiko for SFTP, boto3 for s3:// without an account)
```

Check component names and fields against the installed package (`python -c "import dagster_community_components"`), never from memory.

## Pick a tier first

| Tier | What it is | Use when |
|---|---|---|
| 1. Observe | Registry `SnapLogicProjectComponent` with `polling_sensor: true`: Dagster observes completed runs through the runtime API; SnapLogic still runs everything | You want SnapLogic runs in Dagster's lineage and alerting now |
| 2. Bridge | Same component, `tasks:` declared with `invoke_url`: Dagster invokes triggered tasks (sync, or poll to a terminal state) | Dagster should own the schedule and dependencies while SnapLogic still does the work |
| 3. Native | `snaplogic-to-dagster convert`: each pipeline becomes a `graph_multi_asset` in its own folder `defs/<pipeline>/` (snap = op, link = dependency; its sources are external assets in YAML, a pipeline reading another's output depends on that pipeline's asset and runs when it updates (`eager()` automation condition, a YAML applicator rule), each terminal sink's target is an asset (named from the literal location or the expression's template) with row-count metadata and a WARN check, and a root pipeline has a stopped YAML schedule beside it; plus per-snap document counts, `code_version`, column metadata from Mappers, a concurrency pool per Account, a blocking check for Data Validators, daily partitions from a date parameter and error pipelines as run-failure sensors), Accounts become registry `*ResourceComponent` defs called from the op (HTTP Client and REST Get through `HTTPResource.request()`/`paginate()`, Salesforce Read/SOQL/Create through `SalesforceResourceComponent` (Bulk API through its Bulk 2.0 `bulk_query()`/`bulk_insert()`), Redshift and SQL Server selects through the database resources, File Reader/Writer through the HTTP, S3 and SFTP resources), a Pipeline Execute whose child is not in the export becomes a `SnapLogicProjectComponent` task (once per input document with that document's parameters, through `for_each_upstream_row`), unconverted snaps stay as loud stubs | You want to retire the SnapLogic pipeline and every snap has a verdict. Coverage on the public corpus (training set) was 20% native, 55% native or native-with-todo before the resource handlers above (not re-run: the corpus is local-only) |

Tiers 1 and 2 need no `.slp`: they need the task list and invocation URLs (`docs/migration-intake.md`). The component README says the URL cannot be derived and the runtime API shape should be checked against the customer's own tenant; this skill ran only that the component imports and a one-task config validates.

## Hard rules

1. **Stubs must be loud, never quiet.** Every unit (pipeline, snap) is translated, translated with a stated caveat, or a stub that fails with `SNAPLOGIC-CAVEAT: <reason>`, keeping its place in the graph. A body that returns success is never acceptable.
2. **No silent omissions.** Every pipeline, snap and account ends complete or deferred(reason). Unknown snap classes are listed, never dropped.
3. **Do not invent SnapLogic semantics.** `reference/mapping.md` says what was read from samples and what was verified. Anything else (expression language, error views, batching, ordering, Snaplex behavior) is checked against SnapLogic's documentation or a real export first, and the finding recorded.
4. **Resource-first.** A snap that calls a service (database, HTTP, cloud storage, SaaS API) becomes a Dagster resource for its Account (a `*_resource` component from the registry, or an integration library) and the call is plain Python inside an asset. Registry components first, integration libraries next, a small shim or a loud stub last. Search for an existing resource before writing one.
5. **Never copy a secret.** `.slp` account references carry a label and class only. Generate names in a `.env.example`, never values, and a table of SnapLogic Account to Dagster resource. Say "your deployment's environment configuration or secret store"; do not assume a hosted product.
6. **Honest verdicts.** Separate equivalent, equivalent with differences, fails the same way as the source, source could not run, not comparable. Never count an unrunnable original as a pass or fail; say what a pass did not observe.
7. **Held-out discipline.** State which corpus is training data and which is held out; report the held-out number; cap files per source repository so one repository cannot dominate a percentage (`docs/corpus.md`).
8. **Check the harness first.** Before blaming the mapping, check missing env vars, tasks that never ran, and baselines that ran nothing.
9. **Keep the wishlist.** One gaps-only file, `reference/component-wishlist-open.md`, each line run or read against the installed registry version.
10. **Cutover only with approval.** Per-pipeline checklist; pause or disable a SnapLogic task only with the user's explicit approval, one domain at a time.

## Workflow

### Phase 0: Input
Ask for `.slp` exports and the task list (`docs/migration-intake.md`). Check the file loads: `snaplogic-to-dagster show pipeline.slp`. Invalid JSON and files without `snap_map` are reported, not skipped silently.

### Phase 1: Inventory (read-only)
```
snaplogic-to-dagster inventory path/to/exports --out snap-frequency.md
```
Counts snap classes, accounts, parameters, goto links and expression-bearing snaps. Compare each class with `reference/mapping.md`; classes not listed there are unmapped.

### Phase 1.5: Go/no-go
Choose the tier per pipeline. Tier 1 or 2 for everything is the safe start; tier 3 only where every snap has a verdict and the JUDG and manual units have an owner. Record: migrate, migrate with conditions, or not yet with the gaps named.

### Phase 2: Convert
```
snaplogic-to-dagster convert path/to/exports --out build/project --pkg my_project
```
Put the tasks' `.slt` files in the same folder: their cron schedules, time zones and parameters become stopped schedules (without them the schedule is a placeholder). Snaps disabled in SnapLogic, and what only they feed, are dropped and listed. Prints each pipeline's coverage and writes the project, `coverage.json`, `CUTOVER.md`, `CONNECTIONS.md`, `.env.example` and `DEFERRED.md`. Statuses: native, native-with-todo (an unverified assumption, or an expression that raises `SNAPLOGIC-CAVEAT` when evaluated), stub (known class, not converted), unsupported (unknown class). Expressions are translated only for a small strict subset (`reference/mapping.md`); the rest is a loud TODO carrying the original text. A setting whose `.slp` key is not confirmed from SnapLogic's docs or a public export (for example Salesforce Read's WHERE clause, Redshift Delete's condition) is never guessed: if it holds a value, the op is a stub that names it. Pipeline Execute bridges need `SNAPLOGIC_ORG`, `SNAPLOGIC_EMAIL`, `SNAPLOGIC_PASSWORD`, and for a child named without its full `/org/space/project/name` path the task's `invoke_url` in `SL_TASK_<CHILD>_INVOKE_URL` (`.env.example` lists them; with the full path the URL is derived from SnapLogic's documented pattern, inferred upstream for triggered tasks: check it on the org). Never loosen the translator by guessing SnapLogic semantics: read the documentation or a real export, add the case with a test, record it in `reference/mapping.md`.

### Phase 3: Validate
`dg list defs` (or loading `definitions.defs()`) in an environment with dagster and the registry package. Then run the assets in a non-production environment. Load success shows the structure is valid, not that behavior matches SnapLogic. Regression guard over a corpus: `python tools/verdict_snapshot.py check DIR`.

### Phase 4 onward
Resolve every row of `DEFERRED.md` (owner and decision), run side by side with the SnapLogic task, then cut over one pipeline at a time per `CUTOVER.md` and only with explicit approval. Tier 1 (`SnapLogicProjectComponent`) can observe or invoke the existing task meanwhile; it needs the task's `invoke_url`, or its project space and project to derive it (0.10.227); neither is in the export for a pipeline's own task.

## Two routes: convert (default) and rewrite

| | `convert` (default) | `rewrite` (opt-in, per pipeline) |
|---|---|---|
| What it does | transforms each snap into an op, deterministically | `analyze` writes a facts-only spec per pipeline, `prompt` writes instructions, a Claude worker writes the pipeline's Dagster code from scratch (with `dagster-expert` and `dagster-community-components`), `accept` runs gates that accept or reject it |
| Use it for | every pipeline, as the first pass and the fallback | pipelines whose snaps the converter **stubs or leaves unsupported**: Script (JavaScript / Python ScriptHook), Task Execute, Pipeline Execute with a run-time child (an expression or a parameter), ELT Load and ELT SCD2, the Syndigo and OpenAI snaps; pilots where idiomatic output matters |
| Cost | none per pipeline (no model) | model effort per pipeline (a spec plus prompt is about 11 to 26 KB of text for the 5 fixture pipelines; output and iterations were not measured) and two Dagster loads per `accept` run |
| Fallback | | the converter's project stays the read-only reference and the fallback; a rewrite that fails a gate leaves the pipeline on `route: converter` |

```
snaplogic-to-dagster convert exports/ --out out --pkg my_project                           # the default route, and the reference draft (writes out/coverage.json)
snaplogic-to-dagster analyze exports/ --out-dir rewrite --manifest out/coverage.json        # <pipeline>.spec.md/.json + ESTATE.md, deterministic
snaplogic-to-dagster prompt rewrite --project my_rewrite --package my_rewrite --converter-dir out   # <pipeline>.prompt.md + ESTATE.prompt.md
# ... a worker loads dagster-expert and dagster-community-components, follows rewrite/<pipeline>.prompt.md, writes src/my_rewrite/defs/<pipeline>/ ...
snaplogic-to-dagster accept rewrite/<pipeline>.spec.json --project my_rewrite --python <python with dagster> --manifest out/coverage.json   # exit 0 only when every gate passes
snaplogic-to-dagster equivalence rewrite/<pipeline>.spec.json --converter-project out --rewrite-project my_rewrite --python <python with dagster> --inputs <input files>   # both routes on the same inputs
```

Units are pipelines, named by the converter's slug so both routes use the same folder names. The spec holds only facts: every snap (class, label, settings verbatim with expressions marked), the link graph and open views, parameters and defaults, accounts by label and class (never values; a literal whose name looks like a credential is replaced with `<redacted>`), child pipelines (Pipeline Execute / Pipeline Loop targets, including run-time ones) and the error pipeline, and what the converter does with each snap today (status, TODO texts). `ESTATE.md` relates pipelines: who calls whom, shared accounts. The gates are `dg check defs` (`not run` when `dg` is not installed), the project loads, the header names existing assets and keeps every link's order, every snap is accounted for in a header docstring, no `SNAPLOGIC-CAVEAT` stub left, no secret values, no invented APIs. On success the pipeline's entry in `coverage.json` gets `route: rewrite` and `rewrite_gates`; on failure `route: converter` and `rewrite_attempt` with the failures. `equivalence` materializes both routes' assets for the pipeline on copies of the same input folder (as `SNAPLOGIC_FILE_ROOT`) and compares the files each writes: equivalent, differs, fails the same way, one side failed, or not comparable (an account, an external child, or no File Writer). It compares the two Dagster routes with each other, never with SnapLogic. Details and limits: `reference/rewrite-route.md`.

## Progress reporting

Every step reports progress two ways, so whatever runs the skill (a Dagster job, CI, a person) sees it in either place:
- **stderr**: one line per update, `MIGRATION_STATUS {"skill": "snaplogic", "state": "running", "phase": "convert", "units_done": 5, "units_total": 10, "percent": 50.0, "message": "convert: 5/10 complete", ...}`. This line always appears, even when no file is set.
- **a file**: set `MIGRATION_STATUS_FILE=/path/status.json`. The same JSON is rewritten atomically on each update.

`convert` reports each pipeline on its own (units are pipelines; one with a stub or unsupported snap counts as stubbed); `analyze` and `accept` report too. A long step is re-sent every 30 s (`MIGRATION_STATUS_INTERVAL`). The last line says `state` `done`, or `failed` with the error. Fields: `skill`, `state` (running/done/failed), `phase` (inventory/convert/validate/run/report), `phase_index`/`phase_total`, `units_total`, `units_done`, `units_deferred`, `units_stubbed`, `percent`, `current`, `message`, `started_at`, `updated_at`. `MIGRATION_STATUS=off` turns off the stderr lines; the file is still written.

**Report your own steps too.** Between the commands, when you are working through units by hand (writing judgment code, reviewing stubs, running a unit's tests), call:

    python src/snaplogic_to_dagster/migration_status.py set --skill snaplogic --phase <phase> --done <n> --total <m> [--current "<unit>"] [--message "<text>"]

At the end, call it with `--state done`, or with `--state failed --message "<why>"`. The command merges into the current file and prints the stderr line. Use the same unit count as the manifest (`status summary` reports it) so the numbers stay consistent.

## Files

| Path | What |
|---|---|
| `src/snaplogic_to_dagster/` | `loader.py` (.slp to typed model), `inventory.py`, `expr.py` (translator), `runtime.py` (becomes `snaplogic_rt.py` in generated projects), `convert.py`, `cutover.py`, `cli.py` (`show`, `inventory`, `convert`, `analyze`, `prompt`, `accept`, `equivalence`), `rewrite/` (spec, prompt, gates of the rewrite route) |
| `tools/verdict_snapshot.py`, `reference/verdict-snapshot.json` | corpus regression snapshot with coverage numbers (keyed by file hash) |
| `reference/rewrite-route.md` | the rewrite route: files, gates, manifest record, what was and was not measured |
| `reference/mapping.md` | snap class to target, tier, verdict, run-versus-read marking |
| `reference/snap-frequency.md` | generated from the corpus |
| `reference/component-wishlist-open.md` | open asks for the components registry (gaps only) |
| `docs/DESIGN.md`, `docs/corpus.md`, `docs/migration-intake.md` | observed file shape, corpus provenance, customer asks |
