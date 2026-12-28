# StreamSets to Dagster migration (slim)

A skill that helps Claude migrate StreamSets Data Collector and Transformer pipelines (including IBM StreamSets and Control Hub jobs) to Dagster. It works one pipeline at a time: Claude reads the pipeline export as JSON, writes a short fact sheet (the spec) with every stage, lane, event lane, error policy and query, rewrites the pipeline as Dagster assets, components, schedules and sensors, and checks the result against ten acceptance checks before calling a pipeline done. Every stage gets an explicit outcome, record errors keep their routing, and every behaviour that changes (offsets, error destinations, retry forever, post-processing) is written down.

StreamSets pipelines are record streams and a Dagster run is a batch, so each pipeline is classified first: batch and polling pipelines are rewritten as assets that resume from a stored offset; unbounded ones (CDC, servers, queues) stay in StreamSets and are observed from Dagster with a registry component, so the whole estate is visible before anything moves.

```python
# StreamSets: S3 origin -> processors -> JDBC Producer; the origin's finished-file event -> JDBC Query executor
@dg.asset(
    name="ss_aws_marketplace_data_disbursed",
    group_name="streamsets",
    retry_policy=dg.RetryPolicy(max_retries=3),       # StreamSets retried forever; Dagster needs a number
    pool="mysql_database",                             # one pool per connection
    check_specs=[dg.AssetCheckSpec("no_error_records", asset="ss_aws_marketplace_data_disbursed")],
)
def ss_aws_marketplace_data_disbursed(context, config: DisbursedConfig, s3: S3Resource):
    ...  # objects after the stored (LastModified, key) cursor; a failed insert counts as a JDBCProducer_01 error record;
         # the finished-file UPDATE runs after that file's rows; the new cursor goes in the materialization metadata
```

It scales from one pipeline to a whole estate: `/migrate-streamsets exports/` inventories every pipeline, observes the estate first, builds shared resources once, and hands pipelines to parallel `streamsets-pipeline-migrator` subagents. Origins and destinations map to ready-made components and resources from Eric's component library where their conditions hold.

This is the slim, markdown-only edition of the migration skill from Eric's component library. The full edition, with a converter, spec generator, gates and parity harnesses, lives in `skills/migrating-streamsets-to-dagster/` of the same repository.

## Install

In Claude Code:

```
/plugin install migrating-streamsets-to-dagster-slim --marketplace eric-thomas-dagster/dagster-community-components-cli
```

Or upload the `skills/migrating-streamsets-to-dagster-slim/` folder as a skill on claude.ai.

The skill checks every Dagster API against the `dagster-expert` skill, which ships in Dagster's own `dagster` plugin:

```
/plugin marketplace add dagster-io/skills
/plugin install dagster@dagster
```

If you have the older `dagster-expert` plugin installed, uninstall it (`/plugin uninstall dagster-expert`): it is now a stub with no Dagster guidance, and with both installed the stub may load instead.

## What it contains

- `skills/migrating-streamsets-to-dagster-slim/SKILL.md`: the workflow, hard rules and acceptance checks.
- `skills/migrating-streamsets-to-dagster-slim/references/export-format.md`: reading a pipeline export, property names across Data Collector versions, secrets, environment variable names.
- `skills/migrating-streamsets-to-dagster-slim/references/stage-mapping.md`: what each stage does (verified against a real Data Collector where stated), registry components and their conditions, Transformer pipelines.
- `skills/migrating-streamsets-to-dagster-slim/references/registry-components.md`: when a stage fits a registry component and how to fill its fields (sinks, readers, CDC monitors, file movers, orchestration), and the deprecated components to avoid.
- `skills/migrating-streamsets-to-dagster-slim/references/el-and-scripting.md`: the expression language function by function, scripting evaluators, encryption and hashing compatibility.
- `skills/migrating-streamsets-to-dagster-slim/references/examples.md`: two public sample pipelines and one registry-sink pipeline, rewritten with tested pytests, plus tier 1 YAML.
- `skills/migrating-streamsets-to-dagster-slim/references/estate-and-cutover.md`: intake questions, migrating an estate, cutover.
- `commands/migrate-streamsets.md`: the `/migrate-streamsets [path]` command.
- `agents/streamsets-pipeline-migrator.md`: a subagent that migrates one pipeline and reports back.

## What it runs, sends and needs

The plugin ships only markdown (a skill, a slash command and a subagent definition): no scripts, hooks, MCP servers or binaries. Following the skill, Claude runs ordinary developer commands in your own project with your approval: `uvx create-dagster` and `uv add` (which download packages from PyPI), `dg check defs`, `dg list defs` and `pytest` with local stand-ins (SQLite, fake clients, temp files). It reads the pipeline exports as JSON and never runs them, never copies the credentials an export may hold, needs no environment variables, API keys or credentials, collects no data and sends nothing to any server. The skill forbids running converted code against production without your explicit approval of the exact target, and never stops a StreamSets job or starts a Dagster schedule itself.

It works best in Claude Code or another agent with a shell; on claude.ai it can plan a migration and draft code, but cannot run the checks.

## Example prompts

- "Migrate the StreamSets pipeline in `exports/orders_to_postgres.json` to Dagster."
- `/migrate-streamsets exports/`
- "Which of our StreamSets pipelines can run as Dagster batches, and which must stay in StreamSets?"
- "What does a Stream Selector feeding a Pipeline Finisher on `no-more-data` become in Dagster?"

## License

MIT, see `LICENSE`.
