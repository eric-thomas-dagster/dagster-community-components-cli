# SnapLogic to Dagster migration (slim)

A skill that helps Claude migrate SnapLogic pipelines (`.slp` exports), their tasks and accounts to Dagster. It works one pipeline at a time: Claude reads the export as JSON, writes a short spec and the output the pipeline produces for a sample input, rewrites the pipeline as Dagster assets (each target an asset, each account a resource from Eric's component library, the snaps between as plain Python over documents), and checks the result against ten acceptance checks before calling a pipeline done. Every snap gets an explicit outcome, and every behaviour that changes is written down.

Pipelines that cannot be rewritten yet can be bridged instead: Dagster observes SnapLogic's runs, or triggers the SnapLogic task, through the `SnapLogicProjectComponent`, so Dagster owns lineage and scheduling while SnapLogic still does the work.

SnapLogic expressions are JavaScript-like, and JavaScript's coercion rules (`"1" == 1`, `"a" + null`) are not something the skill can show SnapLogic shares. So the skill has Claude write one small strict helper module into your project and translate every expression through it: a comparison across types or a missing field raises instead of guessing.

```
SnapLogic                                    Dagster
File Writer out/urgent.csv                   asset files/out/urgent_csv
Account "Warehouse" (PostgreSQL)             PostgresResourceComponent, password by env var name
$status == 'priority' || _flag_all == 'yes'  sl.b(sl.eq(sl.get(doc, "$status"), "priority")) or sl.b(sl.eq(params["flag_all"], "yes"))
Router route 0 / route 1                     two lists in the asset, one per output, tested
error_pipeline                               a stopped run-failure sensor
```

It scales from one pipeline to an estate: `/migrate-snaplogic exports/` inventories every export, maps which pipeline calls and feeds which, chooses observe, bridge or rewrite per pipeline, builds one resource per account, and hands pipelines to parallel `snaplogic-pipeline-migrator` subagents.

This is the slim, markdown-only edition of the migration skill from Eric's component library. The full edition, with a converter, a runtime and test gates, lives in `skills/migrating-snaplogic-to-dagster/` of the same repository.

## Install

In Claude Code:

```
/plugin install migrating-snaplogic-to-dagster-slim --marketplace eric-thomas-dagster/dagster-community-components-cli
```

Or upload the `skills/migrating-snaplogic-to-dagster-slim/` folder as a skill on claude.ai.

The skill checks every Dagster API against the `dagster-expert` skill, which ships in Dagster's own `dagster` plugin:

```
/plugin marketplace add dagster-io/skills
/plugin install dagster@dagster
```

## What it contains

- `skills/migrating-snaplogic-to-dagster-slim/SKILL.md`: the workflow, hard rules and acceptance checks.
- `skills/migrating-snaplogic-to-dagster-slim/references/reading-pipelines.md`: the `.slp` JSON and the settings keys of each snap, with unconfirmed keys marked.
- `skills/migrating-snaplogic-to-dagster-slim/references/mapping.md`: every snap and construct to Dagster, and each account kind to a resource component with its methods.
- `skills/migrating-snaplogic-to-dagster-slim/references/snap-rules.md`: the exact rule per snap (defaults, parsers and formatters, shaping, pass-through, HTTP pagination, catalog extras).
- `skills/migrating-snaplogic-to-dagster-slim/references/expressions.md`: the strict helper module, the translation table and its tests.
- `skills/migrating-snaplogic-to-dagster-slim/references/examples.md`: a whole pipeline rewritten and tested, and the account, Pipeline Execute and error pipeline patterns.
- `skills/migrating-snaplogic-to-dagster-slim/references/repo-migration.md`: tiers (observe, bridge, rewrite) and migrating an estate.
- `commands/migrate-snaplogic.md`: the `/migrate-snaplogic [path]` command.
- `agents/snaplogic-pipeline-migrator.md`: a subagent that migrates one pipeline and reports back.

## What it runs, sends and needs

The plugin ships only markdown (a skill, a slash command and a subagent definition): no scripts, hooks, MCP servers or binaries. Following the skill, Claude runs ordinary developer commands in your own project with your approval: `uvx create-dagster` and `uv add` (which download packages from PyPI), `dg check defs`, `dg list defs` and `pytest`. It reads the exports as JSON, needs no environment variables, API keys or credentials, collects no data and sends nothing to any server. `.slp` files hold no credentials, and the skill only ever writes environment variable names. Tests replace accounts with fakes. The skill forbids running converted code against production, or calling a real SnapLogic task, without your explicit approval of the exact target.

It works best in Claude Code or another agent with a shell; on claude.ai it can plan a migration and draft code, but cannot run the checks.

## What it will not do

- Claim a pipeline matches SnapLogic without SnapLogic's own output for the same input: without it, the report says the output was not compared.
- Guess what a setting does when its key is not confirmed (for example Salesforce Read's WHERE clause, Redshift Delete's condition): the snap stays a loud placeholder naming the key.
- Translate expressions outside its strict subset (`JSON.parse` without review, `pipe.*`, `lib.*`, `jsonPath`, arrow functions): they stay loud and listed.
- Pause or disable SnapLogic tasks or start Dagster schedules: it prints the cutover steps for a person to run.

## Example prompts

- "Migrate `exports/split_orders.slp` to Dagster. Sample input and SnapLogic's output are in `samples/split_orders/`."
- `/migrate-snaplogic exports/`
- "We want SnapLogic runs to show up in Dagster before we migrate anything. Set that up for the tasks in `tasks.csv`."
- "What does a Pipeline Execute whose child is not in the export become in Dagster?"

## License

MIT, see `LICENSE`.
