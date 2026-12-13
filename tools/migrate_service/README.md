# migrate_service: the runner behind the "Migrate to Dagster" page

`runner.py` is the glue between an upload and the migration skills in `skills/`. It does not change how a skill
converts; it calls each skill's own converter as a person following the skill would:

| Tool | Skill | Converter called |
|---|---|---|
| `airflow` | `migrating-airflow-to-dagster` | `scripts/static_ir.py` (reads DAG files without executing them), then `scripts/convert_ir.py` |
| `adf` | `migrating-adf-to-dagster` | `adf-to-dagster convert` |
| `streamsets` | `migrating-streamsets-to-dagster` | `streamsets-to-dagster convert` |
| `snaplogic` | `migrating-snaplogic-to-dagster` | `snaplogic-to-dagster convert` |
| `runmyjobs` | `migrating-runmyjobs-to-dagster` | `runmyjobs-to-dagster extract` + `convert` |

Two phases, each writing `WORK/status.json` (`{phase, message, progress, log}`):

```bash
python tools/migrate_service/runner.py prepare --tool airflow --input IN_DIR --work WORK [--pkg my_project]
python tools/migrate_service/runner.py check --work WORK
```

- **`prepare`** unzips the input, refusing paths that escape the folder. Without `--tool` (or with `--tool auto`) it
  detects the tool from the files. It then converts into `WORK/project` and writes `WORK/report.json`: one row per
  pipeline, marked converted, stubbed or failed, with reasons, plus the skill's commit. Finally it installs the
  project's requirements without letting an old pin downgrade Dagster's own requirements.
- **`check`** runs `dg check defs` with every variable the project reads set to an inert placeholder (hosts under
  `.invalid`). It uses the Airflow skill's `safe_validate.validation_env` and removes credentials. It then writes
  `REPORT.md`, `MIGRATION_REPORT.json` and `.env` (the placeholders) into the project and zips it as `WORK/result.zip`.
  For Airflow, the requirements it installed go into `pyproject.toml`, pinned, so `uv sync && uv run dg check defs`
  passes in the unzipped download.

It runs inside a Dagster run through the registry's `skill_run` component: one asset per skill, launched by a
static_site `site_type: tool` page. The page uploads the file, the run fetches this repo at its latest commit, and the
page hands back `result.zip`.
