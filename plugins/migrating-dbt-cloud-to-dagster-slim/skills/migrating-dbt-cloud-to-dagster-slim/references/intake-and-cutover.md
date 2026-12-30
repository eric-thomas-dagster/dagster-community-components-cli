# Intake, whole-account migration and cutover

## Contents

- [The Admin API export](#the-admin-api-export)
- [The repositories](#the-repositories)
- [Questions the export cannot answer](#questions-the-export-cannot-answer)
- [Migrating a whole account](#migrating-a-whole-account)
- [Cutover](#cutover)

## The Admin API export

The user creates a read-only service token (permission sets **Account Viewer** and **Job Viewer**), exports it in their own shell as `DBT_CLOUD_API_TOKEN`, and runs the calls. Print the commands for them; never ask for the token and never put it in a file. `<base>` is the account's access URL (for example `https://cloud.getdbt.com`, `https://emea.dbt.com`, `https://au.dbt.com`, or a cell-based `https://<prefix>.us1.dbt.com`).

```bash
B=<base>; A=<account_id>; H="Authorization: Token $DBT_CLOUD_API_TOKEN"
mkdir -p export/environment_variables export/job_environment_variables
curl -sfH "$H" "$B/api/v2/accounts/$A/"              > export/account.json
curl -sfH "$H" "$B/api/v2/accounts/$A/projects/"     > export/projects.json
curl -sfH "$H" "$B/api/v2/accounts/$A/environments/" > export/environments.json
curl -sfH "$H" "$B/api/v3/accounts/$A/connections/"  > export/connections.json
curl -sfH "$H" "$B/api/v2/accounts/$A/jobs/"         > export/jobs.json
# per project P:
curl -sfH "$H" "$B/api/v3/accounts/$A/projects/$P/environment-variables/environment/" > export/environment_variables/$P.json
# per job J of project P:
curl -sfH "$H" "$B/api/v3/accounts/$A/projects/$P/environment-variables/job/?job_definition_id=$J" > export/job_environment_variables/$J.json
```

List endpoints page with `?offset=N&limit=100`; ask for every page when `extra.pagination.total_count` exceeds the page. For credentials, connection and extended attributes of an environment, the v3 detail call is richer: `GET /api/v3/accounts/{A}/projects/{P}/environments/{id}/` (save over the matching entry of `environments.json`). For a project whose repository cannot be shared, `GET /api/v2/accounts/{A}/jobs/{job_id}/artifacts/manifest.json` gives its manifest (save as `manifests/<project_id>.json`); you can read selections from it but cannot run the project.

dbt Cloud masks secret values in these responses. Tell the user not to edit secrets into the files. If a file holds a value that looks like a credential, use the name only and record `CLEAR_TEXT_SECRET`.

## The repositories

For each project: the git URL (`repository.remote_url`), the branch production deploys (the environment's `custom_branch` when `use_custom_branch`, else the default branch) and the subdirectory (`dbt_project_subdirectory`). The user clones; you copy the dbt project folder. Private packages in `packages.yml` need git access from wherever Dagster runs.

## Questions the export cannot answer

- **Who calls the manual jobs?** The UI, or an external system through the API (another orchestrator, a script, a webhook relay). Those callers must call Dagster after cutover.
- **Notifications.** Who gets job emails and Slack messages, on which events. They become Dagster+ alert policies or `event_automation` actions.
- **CI.** Which git provider runs PR checks, and is a production `manifest.json` published anywhere (the CI template needs one).
- **Semantic Layer and Explorer users.** Who queries the Semantic Layer or relies on Explorer. No Dagster replacement: plan for it or keep that part of dbt Cloud.
- **Secrets.** Where warehouse credentials will live for Dagster (Dagster+ environment variables, a cloud secret manager, Kubernetes secrets). The names are in `.env.example`.
- **Object storage for dbt artifacts and docs** (optional): a folder (S3, GCS, ADLS) for the production `manifest.json`, needed to keep deferral, state selection and the CI template, and one for the docs site. Without them those stay deferred or lost.
- **Code locations**: one for the account, or one per dbt Cloud project. With several, a completion trigger across them needs `monitored_jobs`.
- **A scratch target for validation**, or agreement to validate on DuckDB only.
- **The cutover window**, and who turns dbt Cloud schedules off.
- **When the jobs come from Terraform or YAML**: what [job-files.md](job-files.md#what-the-files-leave-out) lists as missing.
- **Does a pull request build write to production?** When `generate_schema_name` ignores the target schema for some models and CI uses the production database, it does (`CI_WRITES_PRODUCTION`). Check the macro; ask which database CI uses.

## Checking without the warehouse

The local DuckDB run proves the wiring: the job starts, builds the right nodes in the right order, runs the tests and applies the flags. It does not prove warehouse-specific SQL.

1. Load the definitions and compare selections first. These need no database at all (`dbt parse`, `dbt ls`).
2. Run the job on DuckDB. If models fail only because DuckDB lacks a function or a statement (`MERGE` in a run-operation, `QUALIFY` variants, `dateadd`, a warehouse's own types), list them and stop there: `LOCAL_RUN_PARTIAL`.
3. Then ask for a scratch schema on the real warehouse, by name, and run there once approved (hard rule 7). This is the real check for those models.
4. A set of DuckDB macros that imitate the warehouse is optional. If you write one, keep it outside the project's code and call its results a wiring check, not parity.

## Migrating a whole account

1. **Inventory** every project and job (SKILL.md step 2) into `rewrite/inventory.md`: kind, environment, MECH / JUDG / NONE, upstream job for triggered jobs.
2. **Project-level pieces once** (SKILL.md step 3), by the coordinator, before any job: the Dagster project, each dbt project copy, `profiles.yml`, the subclass, each project's `dbt/defs.yaml`, the shared `freshness/defs.yaml`, `.env.example`. Run `dg check defs` once on the empty jobs tree. Pin one dbt minor version for the whole Dagster project (the newest in use; `DBT_VERSION_UNIFIED` for the others).
3. **One job per subagent** (the `dbt-cloud-job-migrator` agent). Order: upstream jobs before the jobs they trigger, so the trigger can name a real Dagster job. Give each agent the job id, the export folder, the project folder and the job folder it may write. Agents write only `defs/<project>/jobs/<slug>_<id>/`, `defs/<project>/triggers/<slug>_<id>/`, `rewrite/job_<id>.md` and their test file; changes to shared files (`profiles.yml`, the subclass, `freshness/defs.yaml`, `.env.example`) are proposed in the agent's report and applied by the coordinator.
4. **Merge and check**: after each batch, `dg check defs` and the selection test over all jobs; a job name or asset key that collides is fixed by the coordinator.
5. **Log** each unit in `rewrite/migration-log.md`: job, status (converted, deferred, skipped), MECH / JUDG, differences, acceptance results, what the user must confirm.

A deferred job still gets a fact sheet and a log line with its reason and the way forward (a second deployment for a staging environment, the CI template, the deploy pipeline for merge jobs, a published manifest for state selection).

## Cutover

One job at a time, by a person. For each job write `cutover-<job>.md`:

1. **Evidence**: the acceptance results (checks 1 to 10), the DuckDB or scratch run.
2. **Before**: the Dagster deployment has every variable in `.env.example` set, `DBT_TARGET` set to the production output, and the instance run-queue limit for `NO_OVERLAP`:
   ```yaml
   run_queue:
     tag_concurrency_limits:
       - key: if_running/job
         value: {applyLimitPerUniqueValue: true}
         limit: 1
   ```
   (Dagster+: deployment settings; OSS: `dagster.yaml`). Run monitoring is on if the job has a timeout.
3. **Switch**: turn the dbt Cloud job's schedule or trigger off in dbt Cloud; then start the Dagster schedule or sensor. A triggered job is switched together with, or after, its upstream job.
4. **Watch** the first run: the same nodes and tests as the last dbt Cloud run (compare with the dbt Cloud run's step list), the same tables updated, freshness checks evaluated.
5. **Rollback**: stop the Dagster schedule or sensor, turn the dbt Cloud job back on. Nothing in the dbt project changed, so there is nothing else to undo.

CI jobs move to the git provider's CI (the template), merge jobs to the deploy pipeline, and the dbt Cloud account stays read-only until every job has moved and run history is no longer needed.
