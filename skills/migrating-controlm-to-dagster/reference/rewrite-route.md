# The rewrite route: files, gates, what was measured

The second route of the skill (`SKILL.md`, "Two routes"): `analyze` writes a facts-only spec per top-level folder, `prompt rewrite`
writes the instructions, Claude writes the folder's Dagster code from scratch with `dagster-expert` and `dagster-community-components`,
`accept` runs the gates and records the result in the converter's manifest. The converter stays the default and the fallback. Shaped
after the RunMyJobs skill's rewrite route (`skills/migrating-runmyjobs-to-dagster/reference/rewrite-route.md`): same spec / prompt /
gates split, same header-docstring grammar, same "a gate that cannot run fails" rule. **Nothing here shows the rewrite is better than
the converter**; it shows the gates accept a correct rewrite and reject the converter's stub.

## Files

| File | Written by | What it holds |
|---|---|---|
| `rewrite/<unit>.spec.json` / `.spec.md` | `analyze` | one top-level folder: jobs (type, text verbatim, fields with secret-looking keys redacted, variables, When, derived crons, schedule caveats, upstream jobs, conditions, resources, cyclic, rerun, Confirm, On-Do, Notify), the in-folder order pairs, waits on other folders, connection profiles (name and type), calendars, the converter's schedules, what the converter does with each job, `expected` (what the gates compare), `accounting` (what the header must cover) |
| `rewrite/ESTATE.md` / `.json` | `analyze` | how folders relate: cross-folder waits, resources shared by several folders |
| `rewrite/<unit>.prompt.md` | `prompt rewrite` | the self-contained instructions: skills to load, the wishlist to read, Control-M idioms, the header rule, the gates with this folder's numbers |
| `rewrite/<unit>.gates.json` | `accept` | per gate: passed, ran, detail |
| `migration_manifest.json` | `analyze --manifest`, `accept --manifest` | per unit `route: converter | rewrite`, `rewrite_unit`, `gates`, `rewrite_attempt` (a failed rewrite of work the converter had already completed) |

Unit ids in the header: `job:<FOLDER>/<JOB>`, `on:<FOLDER>/<JOB>#<n>`, `notify:...#<n>`, `cyclic:...`, `confirm:...`, `cond:<condition>`
(conditions crossing the folder boundary), `res:<resource>`, `calendar:<name>`, `profile:<connection profile>`. Each header line:
`<id>: replaced by `<asset or sensor>`` / `folded into` / `merged into` / `dropped: <reason>`, plus `reimplemented` when a job's text was
not kept verbatim.

## The gates (`accept`)

| Gate | What it checks | Limits |
|---|---|---|
| `definitions_load` | `dg check defs` in the project (the `dg` next to `--python`, `--use-active-venv`), then the definitions are read in a subprocess | falls back to loading with dagster, and says so, when `dg` is missing |
| `matches_spec` | every job has a header line naming existing assets or sensors (only a Dummy may be `dropped`); every in-folder order pair is kept (later asset downstream of the earlier, or the same asset); the converter's schedule crons and time zones are present; every resource is a pool on some asset; rerun limits equal the asset's retries | pairs involving a job replaced by a sensor are counted, not compared; schedules the converter drives through the shared automation rules (rule-driven folders) are not compared: their crons are in the spec per job |
| `commands_preserved` | each command, script, SQL text or path appears in the folder's YAML strings or Python string constants after normalising whitespace and variable references (`%%X`, `%%$X`, `%%\X`, `{x}`, `${X}`, `{{ ... }}`), unless the job's header says `reimplemented` | text in a description counts as present (the stub gate catches a stub that keeps its source in its description) |
| `completeness` | every object in the accounting list has a header line | |
| `materialize` | assets whose jobs only echo / sleep / exit 0, and Dummy-backed assets, are materialized in an ephemeral instance (partitioned assets on their last partition); `--run-commands` materializes all of the folder's assets (with `CTM_DRY_RUN=1` the components take their dry-run path) | not run (and says why, per asset) when nothing is safe; SQL is not run against a stand-in database |
| `no_stub_left` | no `CTM-CAVEAT` string outside docstrings and comments | |
| `no_secret_values` | credential-looking literals and URLs with credentials in the folder's files | pattern scan, not a proof |
| `no_invented_apis` | every import resolves; every component `type:` is a real class (registry classes are loaded, not only looked up) | |

Manifest rule (`--manifest`): all gates passed advances the folder's job units and its folder unit to `complete` with `route: rewrite`;
any failure defers them, except units the converter already completed, which keep `route: converter` and get a `rewrite_attempt` record.

## What was run

Sample size, stated plainly: **one folder rewritten** (FIN_REPORTING of `tests/fixtures/json/eod_finance.json`, 3 jobs), written by
Claude in this session following the generated prompt, in the converter's project (the hybrid: the other folders stay converter output).
One session, no repetition.

| | Converter output for FIN_REPORTING | Rewrite (`tests/fixtures/rewrite/fin_reporting/`) |
|---|---|---|
| BuildRiskCube (Spark) | `spark_submit_asset` | the same component (no better fit found: `dagster-component search "spark submit"`) |
| RefreshBO (BusinessObjects plug-in) | bridged through `controlm_integration` | still bridged: `search "business objects"`, `"sap bo"`, `"report refresh"` found no component |
| PublishReport (`/apps/risk/publish.sh %%\REPORT_BUCKET %%RUNCOUNT %%$PREV`) | **loud stub** (`%%$PREV`, the job's previous order date in its calendar, has no token; `%%RUNCOUNT` alone would convert to `{try_number}` since 0.10.232) | a Python asset: `%%RUNCOUNT` = attempt number (`context.retry_number + 1`), `%%$PREV` = the previous Mon-Fri date (the folder's WeekDays), `%%\REPORT_BUCKET` from `CTM_VAR_REPORT_BUCKET`, honours `CTM_DRY_RUN` |
| gates | **rejected**: `no_stub_left` and `completeness` fail (the converter writes no header) | **accepted**: 8 of 8 gates pass; with `--run-commands` and `CTM_DRY_RUN=1` all 3 assets materialize (dry run) |

`tests/test_rewrite.py` runs this end to end (convert, analyze, prompt, swap the folder in, accept with `--manifest`) and checks the
manifest: the 4 FIN_REPORTING units become `complete` / `rewrite`, FIN_EOD stays `converter`.

Not run: rewrites of FIN_EOD, FIN_RECOVERY or any XML folder; the estate prompt is generated but was never followed; there is no
`equivalence` command (the RunMyJobs skill has one) comparing the two routes' definitions; PublishReport's real command was not run (no
agent). `%%$PREV` as the previous weekday ignores holidays, and `%%RUNCOUNT` as an attempt counter is a semantic change, stated in the rewrite's header: Control-M counts runs of the order,
including manual reruns.

## Failure patterns found while building it

- **Header ids contain a colon** (`job:FIN_REPORTING/BuildRiskCube`): the first parser split on the first colon and read every line as
  having no asset. Fixed in `parse_accounting` (the rest of the line starts after the id), with a unit test.
- **A spec condition named after the Dummy it went through** (`FIN_EOD_COMPLETE (via Dummy FIN_EOD/EodComplete)`) made a header line for
  `cond:FIN_EOD_COMPLETE` impossible to match; the spec now records the plain condition name and keeps the path in `via`.
