# Open registry gaps for Alteryx migration

Only gaps that force a tool to Python or a stub. Updated 2026-12-15: templates PRs #236, #238, #241, #242 and #243 are released in 0.10.234 (on PyPI 2026-12-15), and the converter now pins it.

Every item of the earlier list (37 behaviour items and most of the missing-components table) is now delivered by the registry. `component-wishlist.md` lists each one with its templates PR and whether the converter uses it. The converter switches that needed 0.10.234 (written behind `registry_version.REGISTRY_NEXT`) are on: `REGISTRY_MIN` is 0.10.234.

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
- ~~Raising `REGISTRY_MIN` to 0.10.234 once it is on PyPI~~ ADOPTED 2026-12-15: `REGISTRY_MIN = "0.10.234"`, and generated projects and the skill's `registry` extra pin `dagster-community-components>=0.10.234`. Text sort (`dictionary_order_style: by_character`), Summarize (`dropna_groups: false`, `sum_all_null: null`), headerless / no-delimiter CSV read (`has_header`, `read_mode: lines`), CSV write (`header`, `line_terminator`, empty `delimiter`) and per-value output file names (`file_name_from_field`) now go to registry components. **Run**: `tests/test_registry_next.py` (each plan, and `test_gated_components_materialize_on_the_released_registry`, which materializes headerless CSV in -> text sort -> CSV out and a per-value split on the released 0.10.234 and checks the files; the sort order equals `rt.sort`'s), and the whole skill suite with the gate on (`tests/test_end_to_end.py` materializes the synthetic workflow's Summarize and Sort on the components). The gate stays in `registry_version.py` for the next release.
- Predictive / Intelligence Suite models.
- Report Map, Table pivot mode, Render batch mode, and the spatial options that raise a stub (drive time, eliminate overlap).
- Batch macros with a group-by mapping, and control parameters that drive actions other than Update Value.
- Non-English DateTime languages.
- Null-key matching in Join and other UNCONFIRMED semantics (`reference/semantics.md`).
