# snaplogic-to-dagster

Migrate SnapLogic pipelines (`.slp` exports) to a Dagster project. **Status: deterministic converter, converted and tested against documented behavior only.** No SnapLogic engine was available (it needs a control-plane org), so no output is claimed equivalent to SnapLogic; every unit is native, native-with-todo, a loud stub, or unsupported, and nothing is dropped silently.

What exists:

- `loader`, `inventory`: parse `.slp` into a typed model; count snap classes (`reference/snap-frequency.md`).
- `convert`: one `graph_multi_asset` per pipeline, one op per snap, one dependency per link, with sources no pipeline writes as external assets, a pipeline that reads another's output depending on that pipeline's asset (pipeline → pipeline: downstream pipelines run on an `eager()` automation condition from a YAML `AutomationConditionApplicatorComponent` rule, root pipelines on a stopped placeholder schedule), and each terminal sink snap's target as an asset of its own, named from the literal location or from an expression's template (`out/{day}.json` → `files/out/day_json`) (lineage, kinds of the systems touched, project groups, owners, row-count metadata, a WARN check when nothing is written, read retries, typed parameters, per-snap document counts, `code_version` from the `.slp`, table/URI and Mapper column metadata, a concurrency pool per Account, Data Validator as a blocking check, daily partitions from a date parameter, error pipelines as run-failure sensors; see `reference/mapping.md`). Project layout (YAML where a registry component fits, Python only for the snap logic): `defs/<pipeline>/<pipeline>.py` (the pipeline's graph) with `defs/<pipeline>/schedule/defs.yaml` beside it (registry `CronScheduleComponent`, STOPPED, placeholder cron: the SnapLogic task's schedule is not in the export); shared YAML in `defs/resources/<key>/defs.yaml` (one registry resource per Account), `defs/external_sources/defs.yaml` (registry `ExternalAssetCatalogComponent`: what the pipelines read and no pipeline writes) and `defs/snaplogic_tasks/defs.yaml` (Pipeline Execute bridges). Service-calling snaps use a registry `*ResourceComponent` per Account (emitted as `defs.yaml`) with the call as plain Python in the op. Snaps it cannot convert faithfully stay in the graph as ops that fail with `SNAPLOGIC-CAVEAT: <reason>`.
- `expr`: a small, strict translator for SnapLogic expressions; whatever it cannot prove safe becomes a loud TODO carrying the original text.
- Cutover pack written next to the project: `coverage.json`, `CUTOVER.md` (with each pipeline's coverage line), `CONNECTIONS.md`, `.env.example` (names only), `DEFERRED.md`.
- `tools/verdict_snapshot.py` and `reference/verdict-snapshot.json`: regression guard over the corpus with coverage numbers.

```bash
uv run --extra dev pytest -q                                              # tests; load/run tests need SNAPLOGIC_TEST_PY (default: ~/airflow-eval-scratch/venvs/reg206, Scripts/python.exe on Windows, bin/python elsewhere)
uv run snaplogic-to-dagster show path/to/pipeline.slp
uv run snaplogic-to-dagster convert path/to/exports --out build/project   # prints per-pipeline component coverage
uv run snaplogic-to-dagster inventory ~/snaplogic-corpus/files --out reference/snap-frequency.md
uv run python tools/verdict_snapshot.py check ~/snaplogic-corpus/files    # exit 1 on a regression
```

Coverage statuses per snap: **native**, **native-with-todo**, **stub**, **unsupported** (definitions in `reference/mapping.md`). Corpus result (63 convertible pipelines, 487 snaps; public demo data that the mapper was built from, so these are training-set numbers): 20.3% native, 54.8% native or native-with-todo, 114 stubs, 106 unsupported. All 63 generated pipelines load with `dagster-community-components` 0.10.206 (run then: the corpus test loads them in the reg206 venv, which has no `dagster-aws`; before 0.10.206 the two Redshift pipelines needed it to load). A real Redshift call still needs `dagster-aws` and `psycopg2`. Those corpus numbers predate the HTTP Client / REST Get / Salesforce / SQL select / Pipeline Execute handlers and the JSON Splitter, Multi Join, Gate, Head, Structural Transform, Group By N, Conditional, Document to Binary, Excel Parser / Formatter and Data Validator handlers (the corpus is not on the machine that added them, so the corpus run and `reference/verdict-snapshot.json` were not refreshed; rerun `tools/verdict_snapshot.py save` on the corpus). The generated `pyproject.toml` lists exactly what the generated code imports (tested), and pins `dagster-community-components>=0.10.230` (the applicator's `preset` + `allow_selection` rules, used for downstream pipelines' automation); 0.10.227 is the release whose `paginate(raise_on_failure=False, flatten=False)`, `request().content`, Salesforce Bulk 2.0, Redshift `fetch_dicts` and `SnapLogicProjectComponent` `for_each_upstream_row` / derived `invoke_url` the converter now emits (`tests/test_registry_227.py`).

The corpus is NOT in this directory (most sources declare no license); `docs/corpus.md` says how it was gathered. Two Apache-2.0 exports and one synthetic file are committed under `tests/fixtures`; `tests/synthetic` holds two hand-written pipelines whose setting keys are copied from public exports (Salesforce, Redshift, SQL Server; see `tests/fixtures/NOTICE.md`).

## Layout

| Path | What |
|---|---|
| `SKILL.md` | the skill |
| `src/snaplogic_to_dagster/` | `model.py`, `loader.py`, `inventory.py`, `expr.py` (translator), `runtime.py` (copied into generated projects as `snaplogic_rt.py`), `convert.py`, `cutover.py`, `cli.py` |
| `tests/` | loader, translator, converter, snapshot tests; `fixtures/` (see `fixtures/NOTICE.md`) |
| `tools/verdict_snapshot.py` | corpus regression snapshot (`save`, `check`) |
| `docs/DESIGN.md` | observed `.slp` shape, design decisions, what is not modelled |
| `docs/corpus.md` | how the corpus was gathered, caps, licensing, split plan |
| `docs/migration-intake.md` | what to ask a customer for |
| `reference/mapping.md` | snap class to what the converter emits, status counts, translator subset |
| `reference/snap-frequency.md` | generated frequency table |
| `reference/verdict-snapshot.json` | per-pipeline status counts, keyed by file hash |
| `reference/component-wishlist-open.md` | open asks for the components registry (gaps only) |
