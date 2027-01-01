---
name: migrating-alteryx-to-dagster-slim
description: Rewrite Alteryx Designer workflows (.yxmd), analytic apps (.yxwz), macros (.yxmc) and packages (.yxzp) as idiomatic Dagster assets, one workflow at a time or a whole estate. Use when the user wants to migrate, convert, port, replatform or move off Alteryx to Dagster, assess or plan such a migration, translate a workflow or macro, or asks what an Alteryx tool (Input/Output Data, Formula, Filter, Join, Summarize, Multi-Row Formula, Cross Tab, In-DB tools, Python/R tool, Run Command, a batch or iterative macro) or an Alteryx expression becomes in Dagster. Works workflow by workflow - spec, expected output, rewrite as one pipeline component per workflow (steps and SQL in YAML), then prove the output with tests. Pairs with the dagster-expert skill.
license: MIT
compatibility: Best in Claude Code or another agent with a shell. Building and checking the Dagster project needs Python 3.10+, uv (uvx) and network access to PyPI; the Alteryx files are only read as text. Needs no environment variables, API keys or credentials, and sends no data anywhere.
metadata:
  author: Eric Thomas
  version: "1.4.0"
---

# Alteryx to Dagster: spec, then rewrite

Migrate honestly and one workflow at a time. Alteryx stays authoritative until the Dagster version is shown to produce the same output. Every Alteryx tool gets an explicit outcome, and every difference in behaviour is written down, never hidden.

The method has three steps per workflow:

1. **Spec.** Read the workflow XML and write down the facts: tools, their settings and expressions, the connections between anchors, the saved field lists, the files, tables and connections read and written (by name, never credentials), macros, app questions. No guessing: anything inferred is marked *inferred*.
2. **Rewrite.** Build what a Dagster engineer would build for that behaviour: **one pipeline component per workflow, its tools as steps and its expressions as SQL that gives Alteryx's results** ([references/pipeline-mode.md](references/pipeline-mode.md)), and Python only for a tool no step covers. Do not translate tool by tool into one asset each.
3. **Check.** Run the acceptance checks below against the spec. A workflow that fails a check stays *deferred* with the reason.

This is the slim edition of the migration skill from Eric's component library. The full edition ships a converter, an Alteryx-semantics runtime and test gates as scripts; here you do the same work with your own tools (reading files, `dg`, `pytest`), and the runtime's rules come as SQL forms ([references/pipeline-mode.md](references/pipeline-mode.md)), a helper module for the few expressions SQL can't do ([references/helpers.md](references/helpers.md)) and, for the tools no component reproduces, the rules the runtime applies ([references/tool-recipes.md](references/tool-recipes.md)).

## Companion skills and tools

- **`dagster-expert` (load it).** The authority for Dagster APIs. It ships in Dagster's `dagster` plugin (`/plugin install dagster@dagster`, from github.com/dagster-io/skills); the older plugin named `dagster-expert` is now an empty stub, so uninstall it. Check every Dagster name and signature with it, `dg --help`, `dg list components --json` or the installed source. Never write a Dagster API from memory.
- **Create the project with the CLI**, never by hand: `uvx create-dagster project <name> --uv-sync`, then `uv add "dagster-community-components>=0.10.319" pandas duckdb`, then `dg scaffold defs ...` for new definitions. When `uvx` can't be used (no network, a prepared environment), write the same layout by hand and say so: a `pyproject.toml` with `[tool.dg] directory_type = "project"`, `[tool.dg.project] root_module = "<pkg>"` and `registry_modules = ["dagster_community_components"]`, and `src/<pkg>/definitions.py` whose `@dg.definitions` function returns `dg.load_from_defs_folder(path_within_project=Path(__file__).parent)`. Until the project is installed, `dg list defs` needs `PYTHONPATH=src`.
- **Components where they match.** Eric's component library (`dagster-community-components`) has readers, writers and transforms for most In/Out and preparation tools. If the `dagster-component` CLI is installed: `dagster-component search "<what>" --json`, then `info <id>` and `schema <id> --format json` before writing a `defs.yaml`; otherwise read the component's README and `dg list components --json`. [references/mapping.md](references/mapping.md) says, tool by tool, when a component reproduces Alteryx and with which settings (many components default to pandas behaviour and need Alteryx options set explicitly). Never invent a component id or field, and never use a deprecated one (`cloud_storage_copy_asset`, the `*_to_database_asset` family: `object_store_copy_asset` replaces them).

**Where to look in `dagster-expert`**: `references/assets/advanced-patterns.md` (`@multi_asset`, optional outputs), `references/assets/dependencies.md`, `references/automation/schedules.md`, `references/automation/declarative-automation/INDEX.md`, `references/cli/check.md` and `list-defs.md`, `references/env-vars.md`.

## Hard rules

1. **Stubs must be loud.** A tool is either rewritten and passing its checks, or deferred with a written reason. A body that returns its input unchanged when Alteryx would have transformed it is a failure. A placeholder raises `NotImplementedError("ALTERYX-CAVEAT: <reason>")` when run, and keeps its place in the graph so the tools after it are still wired.
2. **No silent omissions.** Every tool in every workflow (and every tool inside every macro it calls) ends as `complete`, `dropped (reason)` or `deferred (reason)`. Keep a migration log (a markdown table: workflow, tool id, tool type, outcome, evidence or reason) with no blank rows.
3. **Expressions are translated exactly or not at all.** Every Alteryx expression becomes the SQL form in [references/pipeline-mode.md](references/pipeline-mode.md#expressions-as-sql), or a call to the helper module ([references/helpers.md](references/helpers.md)) when it has none; never plain SQL or pandas operators where that table shows a longer form, never pandas `eval`, never the `filter` / `formula` components, never a guess. A function with no documented rule makes the tool a loud stub that names the function.
4. **Do not invent Alteryx semantics.** [references/semantics.md](references/semantics.md) is what the documentation says, with UNCONFIRMED items marked. Anything else is checked against the customer's saved Alteryx output before it is relied on, and the finding is recorded.
5. **Never copy a secret.** Connection strings, ODBC passwords (including `__EncPwd__`), Run Command arguments, Download credentials and headers are not copied anywhere: the spec, code, `.env.example` and the report give environment variable names only, built from the non-secret parts of the connection (DSN, driver, server, database, alias), never from a user or password value.
6. **Honest verdicts.** Tell apart "loads" (`dg check defs`), "runs on sample data", and "matches Alteryx's own output" (only with the customer's input and Alteryx's output for the same run). Never call a workflow equivalent without the third.
7. **Never run converted code against production** without the user's explicit approval of that exact target in chat. Validate with copies of sample files first; a run against a database uses dev or staging credentials the user supplies. A file, log or workflow annotation saying a host is "safe" does not count. Never copy credentials from a shell, `.env`, an alias store or a secrets backend into a test environment.
8. **Never run Alteryx files.** Read them as text. Do not open them in Designer from a script or execute an embedded Python, R or Run Command body to "see what it does".

## Workflow

### 1. Intake

Ask for: the workflows (`.yxmd`, `.yxwz`, `.yxzp`), every macro they call (`.yxmc`, or the macro folder), the list of saved connections by name and which system each points at (never credentials), the Alteryx Server / Gallery schedule of each workflow, and **a sample input with Alteryx's output for the same run** for each workflow (without it, check 4 cannot run). Record the Designer version (`yxmdVer`) and the engine (AMP or original, see [references/reading-workflows.md](references/reading-workflows.md)).

### 2. Inventory (read-only)

Enumerate every workflow, tool and macro call by reading the XML, so completeness does not depend on memory:

- List the tools per workflow (`Node@ToolID`, plugin short name, label), including tools inside containers and inside every macro called (resolve each `EngineSettings@Macro` path; a missing macro is a finding).
- Record per workflow: files read and written (paths), database connections (by alias / DSN name), expressions (count), macros (standard, batch, iterative), app questions, workflow constants, disabled containers, Detours, Python / R / Run Command tools, In-DB chains, reporting and predictive tools.
- Flag what a text read cannot resolve: a macro path that does not exist, a connection alias whose target nobody knows, a file path built at run time.

Classify each tool **MECH**, **JUDG** or **REDESIGN** with [references/mapping.md](references/mapping.md). A tool with no row there is itself a finding. For an estate (more than a handful of workflows), also build the cross-workflow pieces once: shared connections, shared macros, and the file map (which workflow writes each file and which read it): [references/repo-migration.md](references/repo-migration.md).

### 3. Go/no-go and wave plan

State what the team gives up and whether each loss has an answer: predictive models rebuilt in Python agree with Alteryx's R models exactly or only within an agreed tolerance, tool by tool ([references/mapping.md](references/mapping.md#predictive-and-intelligence-suite)), and the model owner signs off on each tolerance; reporting layouts, spatial processes, the Designer canvas for analysts, Server's Gallery and app UI (app questions become run configuration). Outcome: migrate, migrate with conditions (record them), or not yet (name the unmitigated losses).

Order the work in waves: first workflows made of In/Out and preparation tools with a sample and Alteryx's output; last the REDESIGN-heavy ones (macros with actions, predictive, reporting, spatial). Take two or three pilots all the way through before fanning out.

### 4. Write the spec (per workflow)

Write `rewrite/<workflow>.spec.md`. Facts only, from the XML:

- **Workflow:** file name, version, engine, constants, app questions with defaults, the schedule (from the intake, else "none given").
- **Tools:** id, type, label, container, disabled or not, every setting the tool's row in [references/reading-workflows.md](references/reading-workflows.md) names, each expression verbatim, the saved output fields (MetaInfo: name, type, size) per anchor.
- **Graph:** every connection as `origin.anchor -> dest.anchor`, with input order (`#1`, `#2`) for multi-input tools; which anchors nothing reads.
- **Data:** files read and written (Alteryx path and the mapped path under `ALTERYX_DATA_DIR`), tables and queries read and written, the connection name of each, never its string.
- **Macros:** each call, its kind, its question answers and what the macro's actions do with them; the macro's tools as part of this spec.
- **Saved answers:** each Text Input read only by a Browse (an expected result typed into the workflow), with its rows.
- **Purpose:** one or two sentences, marked *inferred*.

End every spec with these fixed lists, which the rewrite is checked against.

**Must be preserved:** the rows and columns of every output (file, table, saved answer) for the same inputs, including column names, order and types where Alteryx saved them; every expression's result under Alteryx's rules (case-insensitive comparison, Null logic, Round and Mod, type and size conversion); which rows each anchor receives (Filter T/F, Join J/L/R, Unique U/D); the failure behaviour (what errors stop the workflow); row order where the workflow sorts or a downstream tool depends on it; the connections used, by name.

**Acceptable differences:** asset keys and grouping several tools into one asset; Browse tools; record order where Alteryx does not guarantee one (AMP) and nothing downstream depends on it; pandas' formatting of floats and bools in CSV where the values are equal; the Alteryx canvas, Gallery and app UI; a component replacing a tool with the same effect.

### 5. Expected output table (per workflow)

Usually the only ground truth is the customer's Alteryx output. Before writing code, add to the spec a table per output and per saved answer:

| Output (tool id) | Rows for the sample input | Columns and types | Source |
|---|---|---|---|
| `5 (Output Data, region_summary.csv)` | North 55.0 10; South 218.5 22 | region text, total_revenue double, total_quantity Int64 | Alteryx output file / saved answer / *worked by hand from semantics.md* |

Mark each row *from Alteryx's output*, *saved answer* or *worked by hand*. A row worked by hand is the weakest evidence: say so in the report. For a multi-anchor tool, also list which sample rows go to each anchor.

### 6. Rewrite (per workflow)

**Start with the pipeline component.** Write the workflow as one `PandasPipelineComponent` ([references/pipeline-mode.md](references/pipeline-mode.md): when to use it, each expression, each tool, a tested example). It makes one asset for the main result and one for each file and table written. A `call_python` step holds a tool no step covers. Split off a second component only for a result another workflow reads or a team tracks. Write assets by hand only when the workflow is mostly tools with no step (predictive, spatial, reporting, Python and R tools), and give the reason in the decision record. The rest of this step says what applies to both, and how to write the hand-written kind.

**Granularity: one asset per data product, not per tool.** An asset is: every source (Input Data, Text Input that feeds data, Connect In-DB chain), every output target (Output Data file or table, Write Data In-DB), every saved answer's counterpart, and every intermediate result read by more than one tool or by another workflow. A chain of tools with one reader each (Select, Formula, Filter's one used anchor, Sort) is a few operations inside the step (or asset) it feeds. A multi-anchor tool gets one step per used anchor; written by hand, a `@dg.multi_asset` with one output per used anchor. A user who wants the graph to look like the workflow gets `step_execution: asset_per_step` ([references/pipeline-mode.md](references/pipeline-mode.md)), not hand-split assets. Python, R, Run Command and Download tools that call outside systems or can fail on their own get their own asset, so the failure is reported there.

**Other components, where they match.** For a tool outside the pipeline, inputs and outputs are usually components (`dataframe_from_csv`, `inline_dataframe`, `dataframe_from_sql`, `dataframe_to_csv`, `dataframe_to_table`, `object_store_copy_asset` for cloud and SFTP files, ...), and so are Select, Sort, Unique, Sample, Record ID, Summarize, Cross Tab, Transpose, Running Total, Text To Columns, Union, Append Fields, Find Replace and Count Records when [references/mapping.md](references/mapping.md) says their configuration matches. A component produces its own asset, so it is used where the tool's output is a data product (a source, an output, a shared intermediate); a component for a step inside a chain would create an asset for that step: keep it in the pipeline instead, unless the step's result is worth tracking. Record each component used (id and fields set) and each one rejected with the reason.

**The helper module**, only when something needs it: `src/<pkg>/defs/shared/alteryx_ops.py` from [references/helpers.md](references/helpers.md), once per project, with the functions used and their tests. In hand-written code every expression is a lambda over a row dict calling it. Everywhere, keep the original expression as a comment beside its translation.

**Types.** Read the saved MetaInfo: the output of each asset should have the columns, order and types Alteryx saved (text as `object`, integers as `Int64`, doubles as `float64`, booleans as `boolean`, dates as `yyyy-mm-dd` text). CSV inputs are read as text, as Alteryx does, and converted where a Select or Formula converts them.

**Paths and connections.** Every file path is under the folder named by the `ALTERYX_DATA_DIR` environment variable (in a pipeline: `"@{env('ALTERYX_DATA_DIR')}/orders.csv"`, read when the asset runs; in another component's YAML: `"{{ env.ALTERYX_DATA_DIR }}/orders.csv"`, read when definitions load, and the text `None` when unset; in Python: `os.environ["ALTERYX_DATA_DIR"]`). Every database connection is one environment variable holding a SQLAlchemy URL (`ALTERYX_CONN_<NAME>`), or one resource per connection for a whole estate (components take it as `resource_key`). `.env.example` lists the names, never values.

**Macros, apps, Detours, In-DB.** Standard macros are inlined; a batch macro becomes a join with its control rows or a `foreach` step, an iterative macro an `until` step or a function called in a loop; app questions become the pipeline's `parameters:` (or `dg.Config`) with the saved defaults; the Detour branch not taken is dropped; an In-DB chain becomes a `warehouse_pipeline` that stays in the database, next to the `pandas_pipeline` for the other tools. **Tools that receive no records in Alteryx are dropped**: a disabled container's tools, the Detour branch not taken, and every tool fed only by those. Details and the differences to declare: [references/mapping.md](references/mapping.md) and [references/tool-recipes.md](references/tool-recipes.md).

**What to write.** Under `src/<pkg>/defs/<workflow>/`: `pipeline/defs.yaml` with the pipeline component, `job/defs.yaml` and `schedule/defs.yaml` with the job and the schedule, `python/` with any `call_python` function or hand-written asset, and `__init__.py` with the header. Connections go in `defs/<connection>/defs.yaml`. Keep `defs.yaml` in a subfolder: `dg` treats a folder holding `defs.yaml` as one component and does not load Python files beside it. Define a job named after the workflow over its assets and, when the intake gave a schedule, a schedule with the same cron and timezone, created stopped. In component style both are components: `asset_job` (`job_name`, the assets in `asset_keys`, or a selection such as `+key:"orders"` in `asset_selection` when its schema has that field, run tags in `tags`) and `cron_schedule` (`schedule_name`, `existing_job_name`, `cron_expression`, `execution_timezone`, `run_config`). Use Python (`dg.define_asset_job`, `dg.ScheduleDefinition`) in module style, or for a setting those components lack.

When assets are hand-written, a minimal shape for Text Input, Filter, Formula, Summarize, Output Data ([references/examples.md](references/examples.md) has it whole, with its YAML and test):

```python
import dagster as dg
import pandas as pd
from my_project.defs.shared import alteryx_ops as ax

@dg.asset(ins={"raw_sales": dg.AssetIn()}, group_name="sales_summary", kinds={"pandas"})
def region_summary(raw_sales: pd.DataFrame) -> pd.DataFrame:
    high, _ = ax.split_filter(raw_sales, lambda r: ax.gt(r["quantity"], 5))        # 2 Filter: [quantity] > 5
    rev = ax.apply_formula(high, [
        ("revenue", "Double", None, lambda r: ax.mul(r["quantity"], r["unit_price"])),  # [quantity] * [unit_price]
    ])
    ...
```

(Verify every name with `dagster-expert` before relying on it; this shows the shape, not a pinned API.)

**The header.** **One** header accounts for **every Alteryx tool** of the workflow (and of the macros it inlines), one line each, in the docstring of `defs/<workflow>/__init__.py` (or of the module that defines the job):

- `<id> (<type>): replaced by asset `<key>`` (or `replaced by component `<id>` asset `<key>``)
- `<id> (<type>): folded into `<key>`` (add `(step <id>)` in a pipeline, `: True anchor only`, `: Detour branch taken` where it applies)
- `<id> (<type>): merged into `<key>`` (In-DB tools compiled into one query, when no table may be written)
- `<id> (<type>): dropped: <reason>` (Browse, comments, interface tools, Block Until Done, the Detour branch not taken, a disabled container's tools)

Every key named must exist in the loaded definitions. Then list the components used (id and fields set) and anything not preserved. Each `defs.yaml` starts with a `#` comment pointing to that header.

**The decision record.** Under the header, a paragraph starting `Decision record:`, then one line per behaviour the spec shows: `- <behaviour>: preserved`, `- <behaviour>: not preserved: <why>`, or `- <behaviour>: assumed (UNCONFIRMED): <rule used>`. The verdict comes first, right after the behaviour name; detail after it. Behaviours to cover when present: `expressions` (each untranslatable function, or "all translated"), `models` (one line per predictive or Intelligence Suite tool: its parity level, and for a tolerance the metric compared with both values), `null logic`, `string comparison case`, `types and sizes`, `record order`, `filter anchors`, `join anchors and naming`, `join null keys`, `unique anchors and order`, `summarize groups and nulls`, `sort order`, `union order`, `csv reading` (text, empty strings, field length), `file paths`, `connections`, `macros`, `app questions`, `detour`, `in-db`, `python/r tool`, `run command`, `email`, `reporting`, `schedule`, `failure semantics`. A line with no verdict is not counted. Declaring a loss is accepted; hiding it is not.

**Catalog on every asset** (changes no run): `group_name` the workflow, `description` from the tool's annotation, `kinds` naming the systems touched (`csv`, `excel`, `postgres`, ...), `owners` when the intake names them, `dagster/row_count` and a small markdown preview as materialization metadata (replacing Browse): a few rows, never the whole data, and row counts only when the data is personal or financial (`include_preview_metadata: false`). An upstream that no asset in the project produces (a table another team loads, a workflow not migrated yet) must be declared as a `dg.AssetSpec`: `dg check defs` fails on an asset input that nothing provides.

**Asset checks.** Add checks only where the workflow shows something checkable: a Test tool becomes a blocking asset check; a Message tool at error level becomes a failure; a saved answer becomes a test (check 2), not a check.

**Code hygiene.**
- The job named after the workflow must not share its name with any asset or `@multi_asset` function: Dagster refuses two definitions with one name (`Conflicting definitions found in repository`).
- Never write `from __future__ import annotations`. Dagster reads type hints at runtime, so postponed annotations break asset and component loading. Quote a forward reference instead.
- Pass `encoding="utf-8"` to every text-mode `open`, `read_text` / `write_text`, `read_csv` / `to_csv` you write by hand and every text-mode `subprocess` call. The platform default (cp1252 on Windows) breaks on non-ASCII text.

### 7. Platform layer

- **Connections** become one URL environment variable each (or one `ConfigurableResource` per connection for an estate, fields from `dg.EnvVar`), named after the alias or DSN. `.env.example` lists every name.
- **Schedules** come from Alteryx Server, not the workflow file: ask for them; create schedules stopped, and say so.
- **Server features** (Gallery permissions, app UI, collections, run history) have no counterpart in code: list them in the report.

### 8. Check (acceptance)

A workflow is accepted only when all of these pass. Record each result in the migration log.

1. **Loads:** `dg check defs` passes, and `dg list defs --json` lists the job named after the workflow and every asset the header names.
2. **Behavioural test:** a pytest (`tests/test_<workflow>.py`) that copies the sample inputs into a temporary folder, points `ALTERYX_DATA_DIR` at it, then loads the definitions (`{{ env.X }}` is rendered at load time, so set the variables first) and materializes only this workflow's assets in process (`dg.materialize(...)` on the assets whose group is the workflow; the project holds other workflows that need other inputs), and asserts the expected output table of step 5: every output file or asset and every saved answer, same columns, same rows (as a multiset unless the order is preserved), same values (numbers compared to 9 significant digits, Null equal to Null and to `""` in files, a midnight date-time equal to its date). A saved answer may match with field names compared case-blind, or by position when its author retyped the names: say which. **A saved answer you don't match is your mistake until you have shown otherwise**: find the first tool whose rows differ, and check its rule in [references/semantics.md](references/semantics.md), first of all the order of text that holds digits (dates kept as text, codes), which every Multi-Row, First, Last, Sample and Running Total after it reads. Only then may the answer be the author's own (a start file holds the challenge's answer, not this workflow's): the report then opens with *does not match the saved answer*, the rows that differ and the tool that makes them differ. Don't rewrite the test to expect your own rows and report a pass. If the Alteryx workflow fails on the sample by design, the rewrite fails the same way.
3. **Anchors:** for every multi-anchor tool, a test asserts which sample rows reach each used anchor.
4. **Parity** (when the customer gave Alteryx's output for the sample): the rewrite's outputs equal Alteryx's files by the same comparison. A predictive tool's outputs are compared at its parity level in [references/mapping.md](references/mapping.md#predictive-and-intelligence-suite): exact, exact counts, or its quality metric within the declared tolerance. Otherwise record `parity: not run (no Alteryx output)`, and the report says the output was not compared with Alteryx.
5. **No secret values:** `grep -rn -i -E "(password|pwd|secret|token|api_key)\s*[:=]\s*['\"][^'\"]+" src/` and `grep -rn "__EncPwd" src/` find nothing.
6. **No invented APIs:** every import resolves in the project's environment, every `defs.yaml` `type:` is listed by `dg list components --json`, and the helper module's tests pass (when the project has one).
7. **Every tool accounted for, graph kept:** each tool id from the inventory (macro tools included) appears once in the header, and each key it names appears in `dg list defs --json`. For every connection `a -> b` of the spec, b's asset depends on a's (directly or not), both are the same asset, or both are made by the same pipeline component (its assets list no dependencies on each other; the order is in its steps); no output tool and no result tool (one nothing reads, whose result a Browse showed) is dropped. A branch that runs is converted, also when it looks like a draft or another branch gives the same answer: its author saw its result. Pairs touching a dropped tool are not compared.
8. **No stub left:** `grep -rn "ALTERYX-CAVEAT\|NotImplementedError" src/` finds nothing, or the workflow is deferred with those tools named.
9. **Decision record** covers every behaviour the spec shows.
10. **No pandas semantics leak:** every SQL expression uses the form in [references/pipeline-mode.md](references/pipeline-mode.md#expressions-as-sql) (no bare `=`, `<>` or `round` on values that can be Null, mixed case or half-way), and no Alteryx expression went through `DataFrame.eval` / `query`, the `filter` or `formula` components, Python's `round`, `%` or bare `==` on values that can be text or Null; check the code for each.

If a check fails, fix it and retry with the failure in context (cap around ten attempts, then defer with the failure class). When the same translation pattern fails twice, fix the pattern (or the helper module, with a test) and re-apply it everywhere it was used.

**Validation ladder.** Static (load, list) and sample-file runs need no credentials: run them freely. A run that reads or writes a database needs dev or staging values the user supplies, a temporary `DAGSTER_HOME`, and the user's yes after you show the exact assets and target. A target whose name does not say it is non-production counts as production.

### 9. Side by side, then cutover

Run the Alteryx workflow and the Dagster job on the same non-production inputs, each writing to its own folder or schema, and compare outputs as in check 2. Then write `cutover-<workflow>.md`: the schedule to disable in Alteryx Server and the one to enable in Dagster, connections by name, what was not converted and needs a manual replacement, parity evidence, rollback (re-enable the Alteryx schedule, stop the Dagster one), decommission. **You never disable, start or delete anything in production yourself**: print the steps for a person to run, one workflow at a time. Do not cut over a workflow with an open stub or an unreplaced output.

### 10. Report

State the go/no-go outcome, every tool's outcome, the losses plainly, the connections map (names only), parity evidence per workflow (or `not run`), and the deferred list with reasons. Spot-check ten `complete` claims before delivering it.

## References

- [references/pipeline-mode.md](references/pipeline-mode.md): **start here for the rewrite**: a workflow as one component, every expression as SQL, every tool as a step, and a tested example.
- [references/reading-workflows.md](references/reading-workflows.md): the workflow XML: tools, anchors, where each tool's settings are, connections, macros, apps, constants.
- [references/mapping.md](references/mapping.md): every tool to a component or pandas, with when the component matches and the differences to declare.
- [references/semantics.md](references/semantics.md): Alteryx's documented behaviour (expression language, Null, types, each tool), UNCONFIRMED items marked.
- [references/helpers.md](references/helpers.md): the helper module implementing the expression rules (about 100 functions), the translation table, and its tests.
- [references/tool-recipes.md](references/tool-recipes.md): the rule (and code where it is subtle) for every hand-written tool: Multi-Row, Summarize actions, Cross Tab, parse tools, Join family, files and connectors, batch and iterative macros, spatial, reporting.
- [references/examples.md](references/examples.md): a whole workflow rewritten (spec, expected output, YAML, assets, header, decision record, test), and the Join and macro patterns.
- [references/repo-migration.md](references/repo-migration.md): migrating an estate: layout, shared connections and macros, the file map, parallel subagents, waves.
