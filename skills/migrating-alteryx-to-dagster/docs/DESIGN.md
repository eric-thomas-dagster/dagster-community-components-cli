# Design

The converter has four layers:

- **Loader** (`loader.py`, `model.py`). Parses `.yxmd` / `.yxwz` / `.yxmc` XML and opens `.yxzp` / `.yxmz` packages.
  - It reads tools (plugin, config, annotation, container, disabled flag), connections (origin and destination anchor, connection name `#n`, wireless), saved field metadata (`MetaInfo` per output anchor) and workflow constants.
  - Tools inside a disabled container are marked.
- **Formula translator** (`formula.py`). Tokenizer, then parser (AST), then emitter. It turns an Alteryx expression into a Python expression over `df` that calls `alteryx_rt` (`rt.eq`, `rt.add`, `rt.iif`, ...).
  - It is strict: an unknown function, `%`, a misplaced row reference, or a non-English date language raises `Untranslatable`, and the tool becomes a stub naming it.
- **Planner** (`convert.py`, `tools.py`, `tools_more.py`, `indb.py`). It works in four steps:
  1. Macros are spliced in place.
  2. Tools are visited in topological order.
  3. Each handler fills a `ToolPlan`: status, registry components (YAML documents), Python assets, notes, TODOs, the formulas translated, and the reason for Python.
  4. Handler errors become stubs (a converter bug on one tool never loses the rest of the workflow). Credentials are redacted from every plan.
- **Writer** (`convert.write_project`, `report.py`). Writes one folder per workflow:
  - `defs/<workflow>/components/defs.yaml`: registry components, multi-document;
  - `defs/<workflow>/python_assets.py`: `@dg.asset` functions;
  - `alteryx_rt.py`: the runtime, copied in;
  - `MIGRATION.md`, `coverage.json`, `CONNECTIONS.md` and `.env.example`.

## Decisions

- **Registry first, but only where the component reproduces Alteryx.** The audit (`reference/registry-audit.md`) read each candidate component's source. A tool goes to a component when the component's behaviour matches Alteryx for that configuration. Two examples:
  - Sort goes to `sort` only when every key is numeric or a date, because the component is unstable and uses code-point order on text.
  - Append Fields goes to `cross_join` only when no field names clash.

  Otherwise the tool is a Python asset calling `alteryx_rt`, and the report says why.
- **Expressions never go to pandas `eval`.** The `formula` and `filter` components evaluate Python with pandas semantics: case-sensitive `==`, NaN propagation, and errors swallowed into NaN. So their expressions are wrapped as `__import__("<pkg>.alteryx_rt").formula(df, lambda df, rt: <translated>)`. The component still owns the asset (registry first), while Alteryx semantics and loud failure come from the runtime.
- **One asset per used output anchor.**
  - Filter True/False: two `filter` components, the second with `negate: true`.
  - Join J/L/R: one `@multi_asset` with an output per used anchor.
  - Unique U/D: two `unique_dedup` components.
- **Stubs keep their place.** An unsupported tool is an asset that raises `ALTERYX-CAVEAT: <reason>`. Tools after it are converted against it, so replacing the stub makes the rest run.
- **No secrets, ever.** Connection strings, Run Command arguments and Download credentials are not copied, and `plan.redact_plan` scrubs PWD=/Password=/token=/`__EncPwd__` values from every note, YAML attribute and Python source. A test checks that no generated file contains them.
- **`components/` subfolder.** `dg` treats a folder that holds `defs.yaml` as one component folder and ignores Python files beside it. The YAML goes one level down, so `python_assets.py` in the workflow folder still loads.
- **In-DB stays in the database.** The chain is compiled to one SQL query per Data Stream Out and read with `dataframe_from_sql`. `WarehousePipelineComponent` was considered and rejected for reads: it always writes an output table.

## What was kept from, and fixed in, the prior project

The prior project is [eric-thomas-dagster/alteryx-to-dagster](https://github.com/eric-thomas-dagster/alteryx-to-dagster) (v0.5.0, MIT).

**Kept:**
- The idea of a tool-by-tool mapping onto registry components.
- Its two sample workflows, now in the tests.
- The plugin-name catalogue as a starting list.

**Fixed:**
- **Multi-output anchors.** The prior project emitted one asset per tool, so Filter's False output, Join's L/R and Unique's D were lost.
- **In-DB plugin names.** It matched `AlteryxConnectorsGui.InDb*`. Real workflows use `LockInGui.LockIn*`.
- **Expressions.** It translated to pandas syntax, which loses case-insensitive comparison and Null logic and inherits the components' silent NaN.
- **AND/OR precedence.** It rewrote `AND`/`OR` to pandas `&`/`|`, so AND bound tighter. Alteryx evaluates them at equal precedence, left to right.
- **No tests.** This skill has unit, conversion and end-to-end tests.
- **Untranslated expressions.** The prior project had an LLM fallback (`llm_translator.py`) for expressions its regex translator missed. This skill is deterministic: an untranslated expression is a stub that names the function, never a guess.

Its approach to macro splicing and to environment variables for connection names is kept.
