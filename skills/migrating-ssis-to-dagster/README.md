# ssis-to-dagster

Converts SQL Server Integration Services projects (`.dtsx`, `.ispac`, `.dtproj`, SSISDB environment scripts) into a Dagster project. Each task that a registry component covers runs on that component; the rest runs on a generated runtime (control flow, SSIS expressions, data flows in pandas). Every task is listed in `MIGRATION.md` with what it became and what differs.

```
uv sync --extra dev
uv run ssis-to-dagster inventory tests/fixtures/cookbook
uv run ssis-to-dagster convert tests/fixtures/cookbook --out-dir ../out/cookbook --pkg cookbook_demo
uv run ssis-to-dagster validate ../out/cookbook --execute
```

- `SKILL.md`: the migration workflow.
- `reference/mapping.md`: SSIS construct to Dagster, with differences.
- `reference/component-wishlist-open.md`: what the components repo could add so more tasks run on components.
- `src/ssis_to_dagster/`:
  - `parser.py`: SSIS XML to the model; secrets are dropped here.
  - `expr.py`: SSIS expressions to Python.
  - `convert.py`: the code generator, the per-task split onto registry components, the report and the manifest.
  - `runtime.py`: copied into each generated project.
  - `validate.py`: the gates. Gates 1-3 come from the ADF skill's `adf_to_dagster.validate`.
  - `rewrite/ssis_spec.py`: the rewrite route's spec builder and idioms; the commands, gates and prompt come from the ADF skill's `adf_to_dagster.rewrite`. `examples/rewrite/` is a worked example.
- `tools/make_samples.py`: writes `tests/fixtures/`. The fixtures README says where each sample's shape comes from.
- `tests/`: 71 tests (70 pass, 1 skip; 11 in `tests/test_rewrite.py` cover the rewrite route) (`uv run --extra dev pytest`; the gate and `dg check defs` test takes a few minutes).

On the samples, 27 tasks across 10 packages in two projects become:

- 6 registry components: `sql_asset` x3, `sql_to_database_asset`, `email_send_asset`;
- 33 generated Python tasks (18 cookbook, 15 WWI);
- 2 stubs: a C# Script Task and a Pivot data flow;
- 1 disabled task.
