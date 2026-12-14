# dbt Cloud Admin API fixtures (synthetic)

Built by hand from the field names in dbt's public Administrative API reference (v2 jobs, projects,
environments, accounts; v3 connections and environment variables). **No real account data and no tokens.**
Every name, host, id and value is invented; `**********` stands for the masked value dbt Cloud returns for
secret environment variables, and `fixture-value-must-not-be-copied` is a planted non-secret-prefixed value
under a credential-looking name that the converter must never copy (the tests check both).

Layout = the directory form `dbt-cloud-to-dagster` reads (`fetch` writes the same files):

| File | API call it stands for |
|---|---|
| `account.json` | `GET /api/v2/accounts/{account_id}/` |
| `projects.json` | `GET /api/v2/accounts/{account_id}/projects/` |
| `environments.json` | `GET /api/v3/accounts/{account_id}/projects/{project_id}/environments/{id}/` for each, with credentials, connection and extended attributes inlined |
| `connections.json` | `GET /api/v3/accounts/{account_id}/connections/` |
| `jobs.json` | `GET /api/v2/accounts/{account_id}/jobs/` |
| `environment_variables/<project_id>.json` | `GET /api/v3/accounts/{account_id}/projects/{project_id}/environment-variables/environment/` |
| `job_environment_variables/<job_id>.json` | `GET /api/v3/accounts/{account_id}/projects/{project_id}/environment-variables/job/?job_definition_id={job_id}` |

What the jobs exercise: a scheduled multi-step job with docs and source freshness (2001), a weekly
`--full-refresh --vars` job with a job-level env var override (2002), a job-completion trigger on success or
error (2003), a test-only job with a non-default target name and threads (2004), a CI job with deferral (2005),
a merge job (2006), a `run-operation` step (2007), a deleted job (2008), a job in a second deployment
environment (2009) and a cross-project trigger into a BigQuery project whose repository is not supplied (2010).
