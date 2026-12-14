# Control-M to Dagster

A skill (see `SKILL.md`) and a deterministic converter for BMC Control-M job definitions:

```
uv sync --extra dev
uv run controlm-to-dagster extract tests/fixtures/json/eod_finance.json
uv run controlm-to-dagster convert tests/fixtures/xml/deftable_ops.xml tests/fixtures/xml/calendars.xml -o /tmp/ops_project
cd /tmp/ops_project && uv sync && dg check defs
```

Input: Automation API JSON (`ctm deploy jobs::get`, or the files in git) and/or the XML DEFTABLE export, plus the
DEFCAL calendars export. Output: a Dagster project of `dagster-community-components` registry components (no Python
steps), `MIGRATION.md` (per job: component, status, every semantic difference) and `migration_manifest.json`.

For folders the converter stubs or bridges, a second route writes a facts-only spec and a prompt per folder, and
`accept` gates the code Claude writes from them (`analyze`, `prompt rewrite`, `accept`; see `reference/rewrite-route.md`).

- `reference/rewrite-route.md` - the rewrite route: files, gates, what was measured
- `reference/mapping.md` - what maps to what, and how sure we are of each Control-M key
- `reference/component-wishlist-open.md` - registry gaps the samples hit
- `tests/fixtures/SOURCES.md` - where the samples come from
