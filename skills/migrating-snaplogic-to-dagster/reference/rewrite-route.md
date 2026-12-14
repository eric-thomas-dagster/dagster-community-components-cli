# The rewrite route: files, gates, manifest record, limits

The second route of the skill (`SKILL.md`, "Two routes"): `analyze` writes a facts-only spec per pipeline, `prompt` writes the instructions, a Claude worker writes the pipeline's Dagster code from scratch with `dagster-expert` and `dagster-community-components`, `accept` runs the gates. The converter stays the default and the fallback. Ported from the RunMyJobs skill's rewrite route (`skills/migrating-runmyjobs-to-dagster/src/runmyjobs_to_dagster/rewrite/`, read only) and aligned with it and with the Airflow skill's (`dag_spec.py`, `rewrite_prompt.py`, `accept_rewrite.py`). **Nothing here shows the rewrite route is better than the converter**: no rewrite of a real pipeline has been written and gated yet (see "What was measured").

## When to use it

For a pipeline whose snaps the converter stubs or leaves unsupported, and whose owner wants it native rather than bridged:

- **Script** (JavaScript / Python ScriptHook): the converter has no translation for script bodies; the worker reads the script in the spec and reimplements it (header says `reimplemented`).
- **Task Execute**: no mapping in the converter.
- **Pipeline Execute with a run-time child** (an expression, or a pipeline parameter that a run may change): the converter stubs the expression case and converts the parameter case with its default only; a rewrite needs an explicit dispatch (parameter value to asset or task) stated in the header.
- **ELT Load and ELT SCD2**: stubbed by the converter.
- **Syndigo and OpenAI snaps**: not converted.

`analyze` lists these per pipeline as `rewrite_reasons` (matched on the snap class, so a class outside this list still shows up as a stubbed or unsupported snap in the spec's converter section). Everything the converter converts natively stays on the converter.

## Files

| File | Written by | What |
|---|---|---|
| `rewrite/<unit>.spec.json`, `.spec.md` | `analyze` | the facts of one pipeline (below); `<unit>` is the converter's slug for the pipeline, so both routes use the same `defs/<unit>/` folder name |
| `rewrite/estate.json`, `ESTATE.md` | `analyze` | pipelines, roots (no parent in the export), who calls whom (Pipeline Execute, Pipeline Loop, error pipelines), shared accounts, files not loaded |
| `rewrite/<unit>.prompt.md`, `ESTATE.prompt.md` | `prompt` | the worker's instructions: load both skills, search the registry (`dagster-component search "..." --json`) before hand-writing, treat the converter project as a read-only reference, the target idioms, the header grammar, the gates |
| `rewrite/<unit>.gates.json` | `accept` | every gate's result and detail |
| `coverage.json` (the converter's manifest) | `convert`; stamped by `analyze --manifest`, recorded by `accept --manifest` | per pipeline: `route: converter | rewrite`, `rewrite_spec`, `rewrite_gates` (passed) or `rewrite_attempt` (failed, with the failures); top-level `rewrite_passed` |

Spec contents: every snap (instance id, class and version, label, settings verbatim as `{value, expression}`, account label and class, input and output views, view labels, error behavior), the converter's status for it (`native`, `native-with-todo`, `stub`, `unsupported`) with its TODO texts and notes and the registry component it used, the link graph (with goto links marked), open views (where SnapLogic takes documents in from, or hands them back to, a parent), pipeline parameters with defaults, accounts (label and class only), child pipelines (literal, via a parameter with its default, or chosen at run time; in the export or not; the parameters passed), the error pipeline (in the export or not), loader and converter warnings, what must be preserved, what differences are acceptable, and the accounting list the header must cover (every snap, plus `error_pipeline` when set).

Determinism: the same files give byte-identical specs (sorted lists, no timestamps, file names without directories). `analyze` runs the converter into a throw-away folder to read its outcomes, so the statuses are the converter's own, not a re-implementation.

Secrets: a `.slp` holds no account credentials. A literal setting or parameter default whose name looks like a credential (`password`, `secret`, `token`, `api_key`, `client_secret`, ...) is still replaced with `<redacted>`, and the spec says how many were.

## The gates (`accept`)

| Gate | What it checks | Notes |
|---|---|---|
| `dg_check_defs` | `dg check defs` in the project | `not run` (recorded as such) when `dg` is neither next to `--python` nor on PATH; then `project_loads` is the load check |
| `project_loads` | `dg.load_from_defs_folder` on `src/<pkg>` in the interpreter given by `--python`, and the definitions are introspected | a gate that cannot run fails |
| `matches_spec` | every asset or sensor the header names exists in the loaded definitions; every link between two snaps mapped to different assets is kept (the later asset is downstream of the earlier one, or both are one asset) | goto links, dropped snaps and snaps mapped to a sensor only are counted and not compared |
| `completeness` | every snap (and the error pipeline) of the spec has a header-docstring line `<id>: replaced by `<asset>`` / `folded into` / `merged into` / `dropped: <reason>` (`reimplemented` where the logic was rewritten) | the same grammar as the RunMyJobs and Airflow routes |
| `no_stub_left` | no `SNAPLOGIC-CAVEAT` outside a docstring and no `caveat(...)` call in the unit's code or YAML | a stub means the pipeline is not ported |
| `no_secret_values` | no credential-looking literal or URL with credentials in the unit's files | a pattern scan, not a proof |
| `no_invented_apis` | every import resolves and every component `type:` is a real class, in `--python` | |

Not ported from the RunMyJobs gates: a generated pytest that materializes the unit (SnapLogic pipelines almost always read or write an external system, so it would mostly report "not materialized"), schedule and pool comparison (a `.slp` carries no schedule; tasks live outside the export), and command preservation (a snap's settings are not a command; the header's `reimplemented` marks rewritten logic instead). `equivalence` (comparing the converter's and the rewrite's behavior on the same input documents) is not built yet.

Passing the gates means the pipeline's structure is accounted for, its link order is kept, it loads, and nothing is left stubbed. It does not mean behavior matches SnapLogic: nothing here ran a SnapLogic engine. Run both side by side before cutover (`CUTOVER.md`).

Manifest rule: all gates passed sets `route: rewrite` with `rewrite_gates`; any failure sets `route: converter` with `rewrite_attempt` (the converter's project stays what ships). The worker never edits the manifest or the gate results.

## What was measured

- Tests (`tests/test_rewrite.py`, synthetic pipelines only): the spec lists every snap with settings verbatim and expressions marked, redacts a credential-named literal, records the converter's statuses, the link graph, open views, parameters, a literal child in the export, a run-time child, the error pipeline, and the estate's calls and shared accounts; output is deterministic; prompts name both skills, the registry search, the read-only converter and the gate command; `accept` accepts a minimal correct rewrite (and records `route: rewrite`), and rejects a leftover `SNAPLOGIC-CAVEAT`, a snap missing from the header and a lost link order (each keeping `route: converter`).
- `analyze` on the local corpus (226 pipelines loaded, 19 files not loaded; training set, aggregates only, `docs/corpus.md`): converter dispositions 114 stubbed, 109 converted with TODOs, 3 native; 35 pipelines have at least one rewrite reason: Script 9, run-time Pipeline Execute child 8, OpenAI 7, Task Execute 5, Syndigo 5, ELT Load 3, ELT SCD2 1. 97 child-pipeline or error-pipeline calls, 62 of them to a pipeline in the export, 17 chosen at run time; 33 accounts shared by more than one pipeline; 2 literal values redacted.
- Prompt sizes for the 5 fixture pipelines: 11 to 26 KB each (spec included), `ESTATE.prompt.md` 8 KB.

Not measured: a worker actually following a prompt and passing the gates on a real pipeline, the token cost of doing so, and `dg check defs` on a rewrite (the test interpreter has no `dg`, so that gate was `not run` in every test).
