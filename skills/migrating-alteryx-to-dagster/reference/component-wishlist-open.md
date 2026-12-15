# Open registry gaps for Alteryx migration

Only gaps that force a tool to Python or a stub. Updated 2026-12-14 after templates PRs #236, #238, #241, #242 and #243 (next release, 0.10.234) on top of 0.10.232/0.10.233.

Every item of the earlier list (37 behaviour items and most of the missing-components table) is now delivered by the registry. `component-wishlist.md` lists each one with its templates PR and whether the converter uses it. The converter switches that need 0.10.234 are written behind `registry_version.REGISTRY_NEXT` and turn on when `REGISTRY_MIN` is raised to that release.

## Missing components (still open)

| Need | Searches run | Why it is still open |
|---|---|---|
| yxdb writer | "yxdb" | Proprietary binary format with no public writer to check output against. Output goes to Parquet (a note, not a TODO); inputs in the same conversion that read that .yxdb are switched to the Parquet file. |
| Dynamic Input: SQL modified per row | "dynamic input" | `dataframe_from_file_list` (#242) reads a list of files from a column. Rewriting a SQL query per control row (Modify SQL Query) has no component; it stays in the runtime. |
| Batch macro runner (one sub-graph of components per control record) | "batch macro", "iterative", "loop" | An orchestration feature, not a component: it would need a sub-graph of components with the control value bound into their fields. `loop_gate_asset` `feedback_mode` (#241) covers the iterative case for a Python callable. The converter writes the macro body as a module run by `rt.run_batch_macro` / `rt.run_iterative_macro`. |
| HTML report snippets: table per group, layout concatenation, document writer | "html report", "html table", "report" | `html_dashboard` and `static_site` render their own design from a whole DataFrame; Alteryx's report objects (Table / Text / Layout / Render) are a layout model of their own. About 100 tools in the corpus go to `runtime_report.py`. `pdf_report` `template: html_rows` (#242) covers Render to PDF from an HTML column. |
| Chart per group (plotly / PNG) | "chart", "plotly" | No chart component. 12 chart tools go to `rt.plotly_chart` / `rt.report_chart`. |
| Analytic app questions and Action tools | n/a | No component. App questions map to Dagster run config. |

## Not registry gaps

- Data Stream Out without a table write: `dataframe_from_sql` is used instead of `warehouse_pipeline`.

## Converter-side gaps (not the registry's)

These are not registry asks. They are listed here so the gap list is complete.
- Adopting the delivered options: most rows of `component-wishlist.md` say "not switched yet". Each switch needs the converter's output compared with the runtime's on the corpus before the runtime path is retired.
- Raising `REGISTRY_MIN` to 0.10.234 once it is on PyPI (turns on the gated sort, summarize, CSV read/write and per-value file switches).
- Predictive / Intelligence Suite models.
- Report Map, Table pivot mode, Render batch mode, and the spatial options that raise a stub (drive time, eliminate overlap).
- Batch macros with a group-by mapping, and control parameters that drive actions other than Update Value.
- Non-English DateTime languages.
- Null-key matching in Join and other UNCONFIRMED semantics (`reference/semantics.md`).
