# alteryx-to-dagster

Converts Alteryx Designer workflows (`.yxmd`), analytic apps (`.yxwz`), macros (`.yxmc`) and packages (`.yxzp`, `.yxmz`) into a Dagster project. Each tool becomes a dagster-community-components registry component where one matches Alteryx's behaviour; otherwise it becomes a Python asset calling `alteryx_rt`, a runtime that implements Alteryx semantics. Each workflow gets a per-tool report.

See `SKILL.md` for the migration workflow, and `reference/mapping.md` for what each tool becomes.

```
uv sync --extra dev --extra registry
uv run alteryx-to-dagster inventory path/to/workflows
uv run alteryx-to-dagster convert path/to/workflows --out build/project --pkg my_project
cd build/project && uv sync && dg check defs && dg dev
uv run pytest            # unit, conversion and end-to-end tests; set ALTERYX_CORPUS to also convert a local corpus
```

## What it covers

- **Workflow graph.** Tools, connections, wireless connections, multi-anchor tools (Filter T/F, Join J/L/R, Unique U/D, Find Replace and Dynamic Rename Targets/Source), connection order on Union, disabled containers, and saved field metadata.
- **Expressions.** 104 functions, the operators, IF/IIF/Switch, `[Row-1:]` references and Null logic. Untranslated pieces are reported by name and the tool becomes a stub.
- **Tools.** About 45 Designer tools, In-DB chains (compiled to SQL), the Python and R tools, Run Command, standard macros (spliced inline), and the stock Cleanse / Select Records / Count Records macros.
- **Rewrite route.** For workflows the converter stubs or leaves TODOs in: a facts-only spec and a prompt per workflow, acceptance gates for the hand- or Claude-written Dagster code, and an equivalence run against the converter (`SKILL.md`, "Two routes").
- **Connections.** Files are resolved against `ALTERYX_DATA_DIR`. ODBC, OLE DB, native drivers and `aka:` aliases become environment variables. Secrets are never copied.

## Results on public workflows

From 58 public workflows (`docs/corpus.md`):
- 47.9% of tools become registry components, and 96.2% are converted (component or Python); 61 of 1,664 tools are still stubs, mostly predictive models.
- The generated project passes `dg check defs`.
- Three of the four solutions with an expected answer match it exactly (WeeklyChallenge140, 39 and 133; the last two through batch macros).

## Credit and comparison

This skill started from [eric-thomas-dagster/alteryx-to-dagster](https://github.com/eric-thomas-dagster/alteryx-to-dagster) (MIT, v0.5.0). From it, this skill keeps:
- the approach: registry components per tool, macro splicing, env-var connections;
- its plugin catalogue as a starting list;
- its two sample workflows (`tests/fixtures/prior_art/`, unchanged).

What changed, measured on the same public corpus (the prior parser reads it as 56 files; this loader as 58 workflows):

| | prior project | this skill |
|---|---|---|
| Tools mapped to a registry component | 845 | 782 (780, plus 2 with a TODO) |
| Tools as Python | 14 | 796 |
| Tools left unmapped | 104 | 61 stub or unsupported, each failing loudly in place |
| Multi-output anchors (Filter False, Join L/R, Unique D) | one output per tool | one asset per used anchor |
| Expressions | regex rewrite to pandas syntax (AND binds tighter, case-sensitive `=`, NaN propagation), plus an optional LLM fallback | parser with Alteryx precedence, Null logic and case rules; no LLM |
| Component expression errors | swallowed into NaN by the `formula`/`filter` components | raised (wrapped in `alteryx_rt`) |
| In-DB | matched `AlteryxConnectorsGui.InDb*`, which the corpus does not use | `LockInGui.LockIn*`, compiled to SQL and run against SQLite in tests |
| Tests | none | 158 passed, 1 skipped (unit, conversion, end-to-end, reporting, spatial, rewrite route) |

How to read the comparison:
- The prior project's 845 is not a like-for-like count. Many of its mappings used a component whose behaviour differs from Alteryx (Join through `dataframe_join`, for example), so it scores higher on "component" and lower on fidelity.
- The prior project made batch macros into static partitions. This skill runs the macro body once per control record (or per iteration, for iterative macros) inside the calling asset.
- The totals differ. The prior parser saw 1,588 tools. This loader sees 4,986, of which 3,311 are dropped (UI, comment and interface tools, and tools that receive no records). The gap comes from this loader also counting tools inside spliced macros, once per call. So compare the rows above as orders of magnitude, not exact ratios.
