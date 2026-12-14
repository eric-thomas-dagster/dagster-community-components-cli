# `repository_admin`: scripts that edit RunMyJobs itself

**Detected by** `createJobDefinition`, `createJobChain`, `createScript`, `createSchedulerSession`, `executeObjectQuery` over JobDefinition / Queue /
ProcessServer / JobChain, `duplicate()`, `setDefaultExpression`, `Queue.hold()` / `release()`.

**RunMyJobs** (`howto-webinar-scripting-introduction`, `utility-scripts`): scripts that create definitions and chains (from code or a CSV), duplicate a
definition, mass-update parameter defaults, hold and release queues, maintain process servers, or set promotion exclusions.

**Dagster:** there is nothing to port. Definitions, chains, defaults and pools are code in the Dagster project, changed by a commit and reviewed:
- creating or duplicating definitions and chains: write the assets (or generate them from data with a component or a factory in code);
- mass-updating a default: change it in code or YAML;
- holding or releasing a queue: stop the schedules and sensors that start its work, or change the pool's limit (`dagster instance concurrency set <pool> <n>`);
- process servers: code locations and agents (Dagster+), outside the project;
- promotion settings: branch deployments and the deploy pipeline.

Leave the converter's stub (it fails with `RMJ-CAVEAT`), say in the header that the script administers RunMyJobs and is retired, and defer the unit in the
manifest (`runmyjobs-to-dagster status defer <id> --reason "administers RunMyJobs; retired"`) so a person confirms nothing else depended on it.
