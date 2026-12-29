# Alteryx to Dagster migration (slim)

A skill that helps Claude migrate Alteryx Designer workflows (`.yxmd`), analytic apps (`.yxwz`), macros (`.yxmc`) and packages (`.yxzp`) to Dagster. It works one workflow at a time: Claude reads the workflow XML as text, writes a short spec and the output Alteryx produces for a sample input, rewrites the workflow as Dagster assets (components from Eric's component library where they reproduce Alteryx exactly, pandas where they do not), and checks the result against ten acceptance checks before calling a workflow done. Every Alteryx tool gets an explicit outcome, and every behaviour that changes is written down.

Alteryx's expression language does not behave like pandas: string comparison ignores case, `Null = Null` is true, `AND` and `OR` share one precedence level, `Round(x, 0.1)` rounds to a multiple and `Mod` follows the dividend's sign. The skill turns a workflow into one pipeline component in YAML: its tools are steps, and each expression is SQL that follows those documented rules. A helper module covers the few expressions SQL can't, with tests built from Alteryx's own documentation examples.

```
Alteryx                                      Dagster
[region] = "NORTH" || [qty] > 100            lower(region) IS NOT DISTINCT FROM 'north' OR COALESCE(qty > 100, FALSE)
Round([price], 0.05)                         round(floor(round(price / 0.05, 9) + 0.5) * 0.05, 10)
Filter (True/False), Join (J/L/R)            one step per anchor that something reads
Input Data CSV, Output Data CSV              a file source and a write step of the pipeline component
```

It scales from one workflow to a whole estate: `/migrate-alteryx workflows/` inventories every workflow and macro, maps every file one workflow hands to another, builds one connection per saved alias, and hands workflows to parallel `alteryx-workflow-migrator` subagents.

This is the slim, markdown-only edition of the migration skill from Eric's component library. The full edition, with a converter, an Alteryx-semantics runtime and test gates, lives in `skills/migrating-alteryx-to-dagster/` of the same repository.

## Install

In Claude Code:

```
/plugin install migrating-alteryx-to-dagster-slim --marketplace eric-thomas-dagster/dagster-community-components-cli
```

Or upload the `skills/migrating-alteryx-to-dagster-slim/` folder as a skill on claude.ai.

The skill checks every Dagster API against the `dagster-expert` skill, which ships in Dagster's own `dagster` plugin:

```
/plugin marketplace add dagster-io/skills
/plugin install dagster@dagster
```

## What it contains

- `skills/migrating-alteryx-to-dagster-slim/SKILL.md`: the workflow, hard rules and acceptance checks.
- `skills/migrating-alteryx-to-dagster-slim/references/pipeline-mode.md`: a whole workflow as one pipeline component: each tool as a step, each expression as SQL, a tested example.
- `skills/migrating-alteryx-to-dagster-slim/references/reading-workflows.md`: the workflow XML: tools, anchors, settings, connections, macros, apps.
- `skills/migrating-alteryx-to-dagster-slim/references/mapping.md`: every Alteryx tool to a component or pandas, with when the component matches.
- `skills/migrating-alteryx-to-dagster-slim/references/semantics.md`: Alteryx's documented behaviour, with unconfirmed items marked.
- `skills/migrating-alteryx-to-dagster-slim/references/helpers.md`: the helper module for the expression language, and its tests.
- `skills/migrating-alteryx-to-dagster-slim/references/tool-recipes.md`: the rule each hand-written tool follows (Multi-Row, Summarize, Cross Tab, parse tools, joins, files, macros, spatial, reporting).
- `skills/migrating-alteryx-to-dagster-slim/references/examples.md`: a whole workflow rewritten and tested, and the Join, macro, In-DB and Python tool patterns.
- `skills/migrating-alteryx-to-dagster-slim/references/repo-migration.md`: migrating an estate.
- `commands/migrate-alteryx.md`: the `/migrate-alteryx [path]` command.
- `agents/alteryx-workflow-migrator.md`: a subagent that migrates one workflow and reports back.

## What it runs, sends and needs

The plugin ships only markdown (a skill, a slash command and a subagent definition): no scripts, hooks, MCP servers or binaries. Following the skill, Claude runs ordinary developer commands in your own project with your approval: `uvx create-dagster` and `uv add` (which download packages from PyPI), `dg check defs`, `dg list defs` and `pytest`. It never runs the Alteryx files or the Python, R or Run Command code inside them, needs no environment variables, API keys or credentials, collects no data and sends nothing to any server. It never copies connection strings or passwords out of a workflow. The skill forbids running converted code against production without your explicit approval of the exact target.

It works best in Claude Code or another agent with a shell; on claude.ai it can plan a migration and draft code, but cannot run the checks.

## What it will not do

- Claim a workflow matches Alteryx without Alteryx's own output for the same input: without it, the report says the output was not compared.
- Guess at undocumented behaviour (`SmartRound`, a connector with no reader, some spatial processes): those stay as loud placeholders with the decision named.
- Promise identical numbers from predictive models. They are rewritten on the machine learning components of Eric's component library and compared on model quality within a tolerance; Alteryx's own models run in R.
- Disable Alteryx Server schedules or enable Dagster ones: it prints the cutover steps for a person to run.

## Example prompts

- "Migrate `workflows/weekly_sales.yxmd` to Dagster. The sample input and Alteryx's output are in `samples/weekly_sales/`."
- `/migrate-alteryx workflows/`
- "Assess what it would take to move our Alteryx workflows in `alteryx/` to Dagster, and which to do first."
- "What does a Join with all three anchors connected become in Dagster?"

## License

MIT, see `LICENSE`.
