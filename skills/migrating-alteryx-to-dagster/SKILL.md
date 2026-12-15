---
name: migrating-alteryx-to-dagster
description: Guide for migrating Alteryx Designer workflows (.yxmd), analytic apps (.yxwz), macros (.yxmc) and packages (.yxzp) to Dagster. Use when the user mentions migrating, porting, converting or moving off Alteryx to Dagster, wants to assess such a migration, or asks what an Alteryx tool (Formula, Filter, Join, Summarize, Multi-Row Formula, In-DB tools, Python/R tool, Run Command, a macro) or an Alteryx expression maps to in Dagster. Load dagster-expert alongside this skill for Dagster specifics.
---

# Alteryx to Dagster migration

Migrate honestly and incrementally. Three rules shape the work:

- Alteryx stays authoritative until parity is shown.
- Every tool gets an explicit status.
- Semantic differences are written down, never papered over.

**Status: deterministic converter, tested against documented Alteryx behaviour only.** The tool loads workflows, inventories tools and converts them to a Dagster project. It also translates the expression language. No Alteryx engine was available, so never present output as equivalent to Alteryx. Say "converted and tested against documented behaviour only", give each workflow's coverage, and name its stubs and TODOs.

## Install first

```
uv sync --extra dev        # converter and tests (click, pyyaml, pandas, pytest)
uv sync --extra registry   # dagster, dg, dagster-community-components>=0.10.237: needed to load and run generated projects
```

Check component names and fields against the installed package (`dagster-component schema <id>`, or the component source), never from memory. `reference/registry-audit.md` records what each component used here actually does, read from source at 0.10.232.

## Hard rules

1. **Registry components first, verified.**
   - Search with `dagster-component search "<query>" --json` before declaring a gap, and record the search (`reference/registry-search-evidence.tsv`).
   - Use a component only where its behaviour matches Alteryx for that configuration (`reference/mapping.md` says when).
   - Otherwise write a Python asset calling `alteryx_rt`, and give the reason in `MIGRATION.md`.
2. **Stubs are loud.** A tool that is not converted becomes an asset that raises `ALTERYX-CAVEAT: <reason>`, keeping its place in the graph. Never write a body that returns success.
3. **Expressions are translated strictly or not at all.** `formula.py` translates the subset in `reference/formula-coverage.md`. Anything else makes the tool a stub that names the function. Never fall back to guessing or to pandas `eval`.
4. **Do not invent Alteryx semantics.** `reference/semantics.md` tags every claim with its official help page and marks UNCONFIRMED items. To add behaviour, cite the documentation or a public workflow, add a test, and record it.
5. **Never copy a secret.** Connection strings, ODBC passwords (including `__EncPwd`), Run Command arguments and credential headers are not copied. `CONNECTIONS.md` and `.env.example` give environment variable names only, and a name is built from the non-credential parts of the connection string (DSN, driver, server, database, alias), never from a user or password value.
6. **Honest verdicts.** Tell apart:
   - "loads" (`dg check defs`);
   - "materializes on local data";
   - "matches Alteryx's saved output".

   Without the customer's input and output pair, the third is not shown.
7. **Keep the wishlist.** `reference/component-wishlist-open.md` lists gaps only, each one checked against the installed registry version.
8. **Cutover only with approval.** Do it one workflow at a time, after a side-by-side run.

## Workflow

### Phase 0: Intake
Ask for the workflows, the macros, the connection list, and a sample input with Alteryx's output for each workflow (`docs/migration-intake.md`). Check that a file loads: `alteryx-to-dagster show workflow.yxmd` (tools, anchors, connections).

### Phase 1: Inventory
```
alteryx-to-dagster inventory path/to/workflows --out tool-frequency.md
```
Counts plugins and marks each as component, python, stub, dropped or unknown, so the go/no-go is made per workflow before converting.

### Phase 2: Convert
```
alteryx-to-dagster convert path/to/workflows --out build/project --pkg my_project [--macro-dir shared/macros]
```
It writes:
- one folder per workflow under `src/<pkg>/defs/<workflow>/`, holding `components/defs.yaml` (registry components) and `python_assets.py`;
- `alteryx_rt.py`, the runtime with Alteryx semantics;
- `MIGRATION.md` (per tool: status, component or reason for Python, notes, TODOs, the original and translated formulas), `coverage.json`, `CONNECTIONS.md` and `.env.example`.

**Statuses:**

| Status | Meaning |
|---|---|
| component | |
| component-with-todo | |
| python | |
| python-with-todo | |
| stub | known tool, not converted |
| unsupported | unknown plugin |
| dropped | UI, comments, Browse, interface tools |
| passthrough | |
| inlined | In-DB chain links, spliced macros |

**What the converter handles:**
- Multi-anchor tools become one asset per used anchor: Filter T/F, Join J/L/R, Unique U/D.
- Standard macros are spliced inline. Batch and iterative macros become a module beside the workflow's assets (`macro_<id>_<name>.py`); the calling asset runs it once per control record or per iteration (`rt.run_batch_macro` / `rt.run_iterative_macro`).
- In-DB chains are compiled to one SQL query per Data Stream Out.
- Analytic-app questions referenced in formulas read `ALTERYX_APP_<NAME>`, falling back to the default saved with the app; a TODO only when no default was saved.
- Reporting tools (Table, Text, Layout, Render, charts) produce HTML snippet columns and an HTML document; spatial tools use GeoJSON text with geodesic measures (shapely, pyproj); Email sends only with `ALTERYX_EMAIL_ENABLED=1`.
- Tools that receive no records in Alteryx (disabled containers, the Detour branch not taken, and what only they feed) are dropped.

### Phase 3: Validate
```
cd build/project && uv sync && dg check defs     # structure loads
dg dev                                          # browse and materialize; set ALTERYX_DATA_DIR to the folder holding the inputs
```
Point `ALTERYX_DATA_DIR` at a copy of the inputs, materialize, and compare each output with the file Alteryx wrote from the same inputs. Record which workflows were compared and how; a workflow that only loads is not "verified".

### Two routes: convert (default) and rewrite

| | `convert` (default) | `rewrite` (opt-in, per workflow) |
|---|---|---|
| What it does | translates every tool on its own, deterministically | writes a facts-only spec per workflow and a prompt; you write the Dagster code from scratch (with `dagster-expert` and `dagster-community-components`); gates accept or reject it |
| Use it for | every workflow first; the whole estate | workflows the converter stubs (predictive or optimization tools, a missing macro) or leaves TODOs in, redesign-heavy workflows, pilots where idiomatic output matters |
| Cost | none per workflow | model effort per workflow: the WC213 prompt is about 20 KB (roughly 5,000 tokens, an estimate), plus registry searches, writing and gate runs (about 30 s each) |
| Fallback | | the converter's output stays the reference draft and what ships when a rewrite fails a gate |

```
alteryx-to-dagster convert workflows/ --out build/project --pkg my_project                     # the reference draft
alteryx-to-dagster analyze workflows/ --out-dir rewrite                                          # <unit>.spec.md/.json + ESTATE.md (facts only, redacted)
alteryx-to-dagster prompt rewrite --package my_rewrite --converter-dir build/project              # <unit>.prompt.md + ESTATE.prompt.md
# ... load dagster-expert and dagster-community-components, follow rewrite/<unit>.prompt.md, write src/my_rewrite/defs/<unit>/ ...
alteryx-to-dagster accept rewrite/<unit>.spec.json --project my_rewrite --pkg my_rewrite --data-dir samples/ [--expected alteryx_out/]   # exit 0 only when every gate passes
alteryx-to-dagster equivalence rewrite/<unit>.spec.json --converter-project build/project --converter-pkg my_project --rewrite-project my_rewrite --rewrite-pkg my_rewrite --data-dir samples/
```

The spec holds every computing tool with its configuration (redacted), expressions, inputs and saved output fields, the graph, the files and tables read and written, macros, app questions, and the converter's status, notes and TODOs per tool. The rewrite's header docstring accounts for every tool (`<id> (<type>): replaced by / folded into / merged into / dropped:`). Gates: `definitions_load`, `completeness`, `matches_spec` (assets exist, graph order kept, no output or result dropped), `no_stub_left`, `no_secret_values`, `materializes` (on a copy of the sample inputs), `matches_saved_answer` (when the workflow keeps its expected result as a Text Input that only a Browse reads), and `outputs_match_alteryx` when the files Alteryx wrote are given (otherwise it says `not run`, and the acceptance says behaviour was not compared with Alteryx). Results go to `<unit>.gates.json`. Detail, the measured trial and what was not run: `reference/rewrite-route.md`.

### Phase 4: Resolve and cut over
For each workflow:
1. Clear every TODO and stub in `MIGRATION.md` (owner and decision).
2. Set the environment variables from `.env.example`.
3. Run it side by side with the Alteryx schedule.
4. Retire the Alteryx schedule only with the user's approval.

## Progress reporting

Every command reports progress in two places:
- **stderr:** one line per update, `MIGRATION_STATUS {"skill": "alteryx", "state": ..., "phase": ..., "units_done": ..., "units_total": ..., "percent": ...}`. Units are workflows.
- **A file:** set `MIGRATION_STATUS_FILE=/path/status.json` to also write the same JSON there, rewritten atomically on each update.

The last line has `state` set to `done`, or to `failed` with the error. `MIGRATION_STATUS=off` silences the stderr lines; the file is still written.

When working through units by hand, report your own steps:

    python src/alteryx_to_dagster/migration_status.py set --skill alteryx --phase <phase> --done <n> --total <m> [--current "<workflow>"] [--message "<text>"]

## Reference

- `reference/mapping.md`: every tool, what it becomes, and the differences.
- `reference/formula-coverage.md`: the functions and operators translated.
- `reference/semantics.md`: Alteryx behaviour with sources.
- `reference/registry-audit.md`: what the registry components actually do (file and line).
- `reference/component-wishlist-open.md`: open gaps, with search evidence.
- `reference/component-wishlist.md`: asks the registry delivered (templates PR) and whether the converter uses them; `registry_version.py` pins 0.10.234 and holds the gate for options in a later release.
- `docs/DESIGN.md`: design decisions, and what was kept from and fixed in the prior project.
- `docs/corpus.md`: where every test sample comes from, and the results.
- `reference/rewrite-route.md`: the rewrite route's gates, the measured trial and its limits.
