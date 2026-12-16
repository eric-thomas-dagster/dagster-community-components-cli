---
name: dagster-community-components
description: Design and build Dagster pipelines from Dagster Community Components (DCC), a registry of 1,600+ ready-made Dagster components at https://dagster-component-ui.vercel.app (PyPI: dagster-community-components). Use whenever building a Dagster demo, pipeline or project from scratch; whenever deciding whether to hand-write an asset/resource/sensor/IO manager or reuse a component; whenever asked which component exists for a vendor, pattern or capability (Snowflake, Salesforce, Kafka, reverse-ETL, agentic pipelines, docs chatbots, dashboards, static sites, approval gates, dbt, ML scoring, etc.); and whenever writing a defs.yaml for a registry component. Covers the end-to-end build loop (clarify, search, read schema, write defs, `dg check defs`, report), the `dagster-component` CLI, pattern playbooks, and the YAML mistakes that fail `dg check defs`. Load dagster-expert alongside it for core Dagster APIs and the `dg` CLI.
---

# Dagster Community Components (DCC)

A catalog of 1,600+ higher-level Dagster building blocks (ingestion with baked-in destinations, agentic pipelines, sensors, reverse-ETL sinks, knowledge bases and chat bots, dashboards and static sites, approval gates, ML scoring...). Each is a `component.py` + `schema.json` + `example.yaml` in the registry repo, and also a class in the `dagster-community-components` PyPI package, referenced from YAML as `type: dagster_community_components.<Name>Component`. Source: `eric-thomas-dagster/dagster-component-templates`, maintained by one person. The count grows; verify it (`dagster-component list --available`, or the manifest) before stating a number.

**You can do something the hosted DCC agent can't: run `dg check defs`.** Use it. The goal is a project that loads, not YAML that looks plausible.

Load `dagster-expert` alongside this skill for the asset/component model, the `dg` CLI and project layout.

## Hard rules

1. **Never invent a component id, field or CLI flag.** Every id comes from `dagster-component search`; every field from `dagster-component schema <id>` (or the package's `library_snapshot.json`). A guessed field fails `dg check defs`, because components reject unknown keys.
2. **Search before concluding nothing exists**, by capability and by vendor (`reference/catalog.md` explains ranking).
3. **Registry component first, official `dagster-<vendor>` integration as fallback, hand-written code last.** When a step really has no component, write it as `python_asset` with the code inline in YAML (it loads in a fresh project), not as a module the user must still write, and name that step in your report as a possible component gap. Migration asks (Airflow, ADF, RunMyJobs, StreamSets) get the matching migration skill instead (`reference/playbooks.md`).
4. **Secrets never go in YAML.** Use the component's `*_env_var` / `*_env` field, else `'{{ env.VAR }}'`.
5. **Not done until `uv run dg check defs` passes**, or you say exactly why it couldn't be run.
6. **Never write a believable fake for a value only the user knows** (`C0INCIDENTS`, `s3://my-bucket`, `your-org/repo`, `https://your-company.atlassian.net`): it passes `dg check defs` and fails on the first run. If they skipped it or don't know yet, write a quoted token, `slack_channel_id: "__ASK_SLACK_CHANNEL_ID__"`, the same token everywhere that value appears, and list each one under **Fill in before running** in your report with what it is and where to find it. Tokens only for free-text values (IDs, URLs, names); defaults stay defaults and secrets stay env-var names. Before you finish, `grep -rn __ASK_ src/` and name every hit.

## The workflow

1. **Clarify, briefly.** Ask only what changes the design or what the YAML can't be written without: the source URL/account/table, the destination, the Slack channel ID, a business rule, where a page is hosted, where a knowledge base lives. Give each question options and the default you'll use. Don't ask about anything with a sensible default (schedule, group names, env var names, batch sizes): pick it and list it in the report. Ask nothing for Q&A or when the user said to pick defaults. Details: `reference/design-rules.md` § Clarifying questions.
2. **Match a playbook, then search per stage.** Check `reference/playbooks.md` for the pattern (docs chatbot, tool page, dashboard, static site, approval flow, ingestion to warehouse...). Then `dagster-component search "<stage>" --json` for each stage. Look for a component that collapses stages (an ingestion component with a `destination` field). Search is multi-term AND, so long phrases miss: drop the vendor and table words and try the family name too (any data quality check, e.g. referential integrity, volume anomaly, null or row-count checks on a Snowflake table: `enhanced data quality checks`, `sql_check`).
3. **Read the schema of every component you'll use.** `dagster-component schema <id> --format json` (the default pretty output truncates descriptions at normal terminal widths): required fields, enums, defaults. Take the YAML `type:` class name from the component's `example.yaml` or from `library_snapshot.json`, never by guessing: casing is irregular (`SQLMonitorSensorComponent`, `AgentResultToDataFrameComponent`) and some lack the `Component` suffix (`EnhancedDataQualityChecks`). For union-typed fields (agentic_pipeline `steps`), read the JSON schema in `library_snapshot.json` (`reference/writing-yaml.md`).
4. **Scaffold and write defs.** `uvx create-dagster@latest project <name> --uv-sync`, `uv add dagster-community-components` plus each component's pip deps, one folder per component under `src/<pkg>/defs/` holding a `defs.yaml`, env vars in `.env`. Commands: `reference/demo-workflow.md`.
5. **`uv run dg check defs`, fix, repeat.** Read each error, fix the YAML against the schema, rerun until it passes. Then `uv run dg list defs` to confirm the asset graph matches the plan. Common errors and fixes: `reference/pitfalls.md`.
6. **Self-check, then report.** Run the checklist at the end of `reference/pitfalls.md`. Report what was built (components, asset graph), the defaults you chose, every `__ASK_` token (under **Fill in before running**, loudly: the project can't run until they're filled) and credential still to fill (env var, which account, where to set it in Dagster+), and what was not run live.

## CLI quick reference

```bash
dagster-component search "<term>" --json    # ranked search (the table view truncates; prefer --json)
dagster-component info <id>                 # description, tags, URLs (readme/component/schema/example)
dagster-component schema <id> --format json # the attribute schema: read before writing YAML
dagster-component add <id> [--as-package]   # copy files into the project, or write a package-mode defs.yaml stub
dagster-component list --available          # the whole registry (plain `list` = what's INSTALLED)
```

Run it with `uvx --from dagster-community-components-cli dagster-component ...` if it isn't installed. On Windows, set `PYTHONUTF8=1` before piping `--json` output and before `uv run dg check defs`: without it a defs.yaml with non-cp1252 characters fails with `UnicodeDecodeError`, and a failing check can crash in logging instead of printing the error (`PYTHONIOENCODING=utf-8` is not enough).

**Every component's README ships inside the installed package:** `.venv/Lib/site-packages/dagster_community_components/<category>/.../<id>/README.md` (`find .venv -path "*/<id>/README.md"`). Read it for anything the schema can't tell you: step semantics, approval and partition behavior, worked examples. The big ones (agentic_pipeline) are long; grep them. `<id>@<ref>` pins `info`/`schema`/`add`/`update` to a tag, branch or commit. Full surface: `reference/cli.md`.

## Reference index

| Need | Read |
|---|---|
| Scaffolding a project, dlt verified sources, `.env`, the `dg check defs` loop, the final report | `reference/demo-workflow.md` |
| Which components to combine for a pattern: docs chatbots, tool pages, dashboards, static sites, monitoring and HITL review sites, media, approval and remediation flows, ticket bots, verified agent answers (checkpoint), context receipts, ingestion to warehouse, migrations | `reference/playbooks.md` |
| Design rules: registry vs official vs hand-written, picking components, clarifying questions, Serverless-safe storage, LLM model ids, extract steps, dlt rest_api, deploying to Dagster+ | `reference/design-rules.md` |
| Mistakes that fail `dg check defs` or break at run time, and the self-check before you finish | `reference/pitfalls.md` |
| Reading a README correctly, shared field conventions, union-typed fields and `library_snapshot.json` | `reference/writing-yaml.md` |
| Every `dagster-component` subcommand and flag, `@ref` pinning, copy vs package install | `reference/cli.md` |
| Categories, validation tiers, manifest schema, how search ranking works | `reference/catalog.md` |

## Verify, don't recall

Counts, categories, tiers, field names and enum values in these files can go stale. When precision matters, re-check against `dagster-component search --json` / `schema`, the installed package's `library_snapshot.json`, or `https://raw.githubusercontent.com/eric-thomas-dagster/dagster-component-templates/main/manifest.json`. When a reference file and a schema disagree, the schema wins.
