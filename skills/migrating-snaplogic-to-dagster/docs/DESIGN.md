# Design notes

## Observed `.slp` shape (from 65 real exports)

JSON. Top level: `snap_map` (instance id to snap), `link_map`, `property_map` (`info` with `label`/`author`, `error`, `input`, `output`, `settings`), `render_map` (canvas layout, ignored). Two flavours: classic (`class_id: com-snaplogic-pipeline`, `class_version`) and a newer one with `class_fqid` ("com-snaplogic-pipeline_9"), `snode_id`, `path_id`, `target_runtime`. Some files also carry `ai_map` or `flow_map`; the loader ignores them.

Pipeline `settings`: `param_table` (parameters: `key`, `value`, `data_type`, `required`, `capture`, `description`), `imports`, `error_pipeline`, `error_param_table`, `suspendable`, `cache_pipelines`, `test_pipeline`, `tags`. The pipeline's own name is not always in `info.label` (one real sample has it empty).

Snap: `class_id`, `class_version`, `instance_id`, `property_map` with `info.label`, `settings` (leaves are `{value, expression}`; `expression: true` means an expression), `input`/`output`/`error` views, `account.account_ref.value` (`label`, `ref_class_id`; no credentials). Link: `src_id`, `src_view_id`, `dst_id`, `dst_view_id`, optional `isGoto`, `link_label`.

## Decisions

- The loader models only what was seen; unknown top-level keys are ignored, dangling links become warnings, a file without `snap_map` or with invalid JSON raises `SlpError`.
- Account references keep the label and class only. Never copy a secret; none were seen in `.slp` account refs.
- The converter (`convert.py`) emits one `graph_multi_asset` per pipeline in `defs/<pipeline>/` (snap = op, link = dependency; sources as external assets, terminal sink targets as assets, pipeline-to-pipeline deps with eager automation (YAML applicator rules), a stopped schedule for root pipelines, Data Validator checks, date-parameter partitions, error-pipeline sensors; YAML registry components wherever one fits), registry resource components per Account, and loud stubs for what it cannot convert. Its own design decisions: strict runtime (no guessed coercion), a small translated expression subset, every unconverted unit fails with `SNAPLOGIC-CAVEAT`. See `SKILL.md` and `reference/mapping.md`.

Data Validator `.slp` keys (`constraintMappings` rows of `sourcePath`, `constraint`, `constraintValue`; constraints `Required` and `Type` seen) were confirmed from a public export, SnapLogic/PetStore `PostPetPipeline.slp` (read only; nothing copied into the fixtures). Other constraint kinds fail loudly.

Setting keys of JSON Splitter, Multi Join, Gate, Head, Structural Transform, Group By N, Conditional, Document to Binary, Excel Parser and Excel Formatter were read from public exports on GitHub (planview-gis/training_naresh, danieloseguin67/snaplogictemplateandutilities, ddellsperger/aoc2021, chandrasnaplogic/gitDiscardExample, JohnSamuels/snaplogic_dev, JohnSamuels/CICD_Demo, SnapLogic/PetStore, SnapLogic/GitTest; read only, nothing copied into the fixtures). Multi Join's `rightInputView` is the input view's label (e.g. `target`, `input2`), not its id, so the loader keeps view labels. Record Replay and Pipeline Loop have no public export: they stay stubs.

The 2026-12-14 corpus rebuild (235 pipelines, `docs/corpus.md`) confirmed the keys of Sort, Aggregate, Group By Fields, Binary to Document, Exit, File Delete, Directory Browser, Email Sender, SQL Server Execute / Delete and the Document Consumer (no settings), and the JSON Splitter path forms `$.a[*]`, `$a[*]` and `jsonPath($, "a[*]")`. Pipeline Execute of a child in the same export with parameters or per input document runs the child's job in-process (`sl.run_child`: the project's `definitions.defs()`, a job over the child's asset, cached per process, `execute_in_process` with the parameters as run config); a nested in-process run is not recorded on the parent's instance, which is said in the op's TODO.

A snap whose account is an expression (`account_ref` exported as a plain string, usually a pipeline parameter such as `_ORACLE_ACCT`) used to lose its account; the loader now keeps it and the converter picks the resource kind from the snap's family. Database snaps outside SQL Server / Redshift go through `sl.sql_run` on the registry resource that fits (engine, SQL URL, or DB-API connection). The JDBC path is tested end to end against SQLite.

Pipeline Execute now handles two more child shapes. A child named by a bare pipeline parameter is converted with that parameter's default. A child with an open input view gets the parent's documents: `sl.run_child` pushes them on a stack that the child's first op reads through `sl.child_input()`, which works because `execute_in_process` runs the child's ops in the same process. ELT Select and ELT Transform only build SQL text, as a document `{"SQL": ...}`; ELT Load, which would run it, is still a stub.

Pipeline Loop reuses the in-process child run of Pipeline Execute: the child's first output document is fed back as the next input until the stop condition holds or the iteration limit is reached. Where SnapLogic's docs are silent (what Pipeline Loop emits, how Include scalar parents treats nested ancestors), the converter picks one reading and says so in the op's TODO.
