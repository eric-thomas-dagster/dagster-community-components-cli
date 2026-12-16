# Design rules

Durable rules for turning an intent into a set of registry components. Ported from the hosted DCC agent's system prompt; each rule exists because an agent got it wrong. Pattern-specific recipes are in `playbooks.md`; YAML traps in `pitfalls.md`.

## Three layers: registry, official integration, migration skill

| Situation | Use |
|---|---|
| A DCC component fits the intent, even approximately | The DCC component. Many wrap an official `dagster-<vendor>` package and add schedules, destinations, schema handling and catalog metadata. Fine to note that it builds on the official package. |
| No DCC component fits, but an official `dagster-<vendor>` package exists | The official integration (resources, IO managers, primitive assets; see `dagster-expert`). Say that this stage isn't a catalog component. |
| Neither exists, or it's a genuinely custom business rule | A hand-written asset via `dagster-expert` (`dg scaffold defs`). |
| Ambiguous ("I need a Salesforce resource") | Mention both: the registry's `salesforce_resource` and the official `dagster-salesforce` have different shapes. |
| "Migrate/port/convert my Airflow/ADF/RunMyJobs/StreamSets project to Dagster" | The matching migration skill, not a component list (`playbooks.md` § Migrations). |

## Picking components

1. **Cover every stage of the intent**, unless one component with the right config field covers several (rule 4).
2. **Prefer a native single-vendor component over a generic multiplexer** when the intent names a vendor.
3. **Read schemas before writing YAML.** Every field must exist in the component's schema.
4. **Look for collapse opportunities.** Many ingestion components have a `destination` (dlt destinations: bigquery, snowflake, postgres, filesystem, ...) so ingest + load is one asset. When you collapse, tell the user the two-step alternative (DataFrame → validation check → warehouse sink) exists for pre-write validation.
5. **Smallest set that solves the intent.** Most asks need 1-5 components. A whole system (several sources each with a knowledge base, search, an eval, a chat site and a bot) can need 15. But:
   - Never leave out a component the plan relies on (a reader whose producer you dropped fails `dg check defs`).
   - Never drop or route around something the user chose (their ticket system, doc source, channel, backend). "Tickets reach the bot through Slack" when they picked Jira is wrong.
   - If you must trim, cut optional extras first (eval, schedule, receipts) and say which ones you cut.
   - Several instances of one component (one `context_engineering_pipeline` per source) are separate `defs.yaml` folders.
6. **Never invent component ids.** If search doesn't find it, it isn't there; fall back per the table above.
7. **Fill every required field from the schema**, even ones the user never mentioned (`budget_asset` requires `compute`; `litellm_text_to_speech` needs a `model` such as `openai/tts-1-hd`; `google_drive_documents` needs `drive_folder_ids` to read anything). A missing required field fails `dg check defs` before anything runs.
8. **State your assumptions** (schedule cadence, target vendor, auth method, sync mode) in the final report so the user can correct them.

## Clarifying questions

Work in this order for a build intent:
1. Pick the components and read their schemas.
2. List the gaps: values the YAML needs that the user didn't give and that you can't safely default. Required fields with no default; values only the user knows: the website or URLs to crawl, symbols or accounts, the destination warehouse and dataset, the source table or bucket, the Slack channel, a business rule ("what counts as churned?"), where a page is hosted, where a knowledge base lives.
3. Decide:
   - **Blocking gap** (a guess would make the YAML wrong or unusable): ask before building. Tell the user in one line what you plan to build and which components, then the questions.
   - **Only non-blocking gaps** (schedule, group names, batch sizes, env var names, branches, anything with a sensible default): don't ask. Pick the default and list it in the report.

Question rules:
- At most 6 questions, each answerable in a few words.
- Offer options when there's a small set of likely answers, and the default you'll use if they skip it.
- Say which component field the answer fills.
- Never ask for secret values; ask only which env var holds them (and usually just pick a conventional name).
- A skipped question means its default; ask again only about a skipped one that has no default.

Don't ask clarifying questions for Q&A ("how does X work", "do you have an example"), when the user said to pick defaults or not to ask, or about anything they already answered. Don't ask about a style tweak.

Blocking questions that recur (details in `playbooks.md`):
- Where a page is hosted, if the user didn't name a host (default GitHub Pages; Vercel for chat and tool pages).
- Where a knowledge base lives, if unsaid (default `pgvector`), and the graph backend when there's a knowledge graph.
- The Slack channel ID (or Teams team + channel IDs) for a bot.
- "Seed it from past tickets?" for a ticket bot with a knowledge base (default Yes).

## Storage: plan for Dagster+ Serverless

No step can rely on a local file another step wrote: on Serverless every run starts in a fresh container.
- Pass data between steps as asset values (DataFrames and dicts go through the IO manager).
- When several steps need one database, use a hosted one (Postgres/Neon, Snowflake, BigQuery) through an env var: dlt `destination: postgres` + `destination_credentials_env_var`, read back with `database_query` + `database_url_env_var`, in Postgres SQL.
- Never a shared `duckdb:///file.duckdb`. In-memory DuckDB inside one step is fine.
- Vector stores: `pgvector` for anything deployed; chromadb only for a local demo (say why). Knowledge-graph files also need shared storage on Serverless.

## Secrets

Never in YAML. Use the component's `*_env_var` field when it has one (`api_key_env_var`, `database_url_env_var`, `destination_credentials_env_var`, `github_token_env_var`, ...). Otherwise write `'{{ env.VAR }}'`, which Dagster resolves at load time. Use `${VAR}` only where the schema says that field expands it (e.g. inline MCP server `headers`).

## LLM model ids

Retired ids return 404 at run time. Anthropic: `claude-sonnet-5-5` (default), `claude-opus-5-5`, `claude-haiku-5-5`; with LiteLLM-based components prefix `anthropic/`. OpenAI: `gpt-4o-mini` / `gpt-4o`. Never older Claude ids such as `claude-sonnet-4-5` or `claude-3-*`. (These were current when this was written; check the provider's model list if in doubt.)

## agentic_pipeline steps

- **`op: extract` steps are `strict` by default, and a strict step rejects a required boolean field** (a model that leaves out a false value fails the run). For a yes/no flag such as `significant`, set `strict: false` on that step or make the field a string enum (`significant_true` / `significant_false`) and filter on that.
- **Give extract steps room.** Current Claude models think, and thinking counts against `max_tokens`. Use `max_tokens: 16000` for a step that writes a dashboard/report document and at least 4000 for a small one; a smaller budget cuts the answer off mid-tool-call.
- A `map` step's current item is `{item}`; `{text}` is the whole raw source.
- `approve` steps: see `pitfalls.md` (the `when` guard shape, `on_reject`, `approval_dir`, partition keys).
- The model never writes HTML. Words come from an extract step whose `output_schema` matches the page/report component's document schema; the page component renders it.

## dlt rest_api details

- A single-object endpoint (e.g. GitHub `repos/{owner}/{repo}`) needs `data_selector: "$"`, or dlt picks a nested list.
- A snapshot of current state (repo stats, today's prices, a latest release) needs `write_disposition: replace` per resource: dlt appends by default and the asset reads the whole table back, so every run would add another copy of each row.
- Deeply nested APIs (GitHub issues/commits) loaded into Postgres need `max_table_nesting: 0` per resource: flattened column names pass Postgres's 63-character limit. Nested fields then stay JSONB (`commit->'author'->>'email'`).
- When several dlt assets write one database, chain them with `deps`.

## Deploying to Dagster+

Only when the user asks. Run these inside the project, failing early with a clear message rather than halfway through:

0. Preflight: `set -euo pipefail`; check `git`, `uv` and `gh` exist; `gh auth status` (else `gh auth login`); stop if `gh repo view <owner>/<repo>` already succeeds. The user needs a Dagster+ org (Serverless needs a Serverless-enabled org, which a trial is); for Hybrid, a running agent and a container registry.
1. `git init -b main`, add, commit.
2. `uv run dg plus login` (opens a browser). In CI or Codespaces: `uv run dg plus config set --organization <org> --api-token "$DAGSTER_CLOUD_API_TOKEN"`.
3. Deploy config and GitHub Actions workflow:
   - Serverless (default): `uv run dg plus deploy configure serverless --git-provider github`.
   - Hybrid: `uv run dg plus deploy configure hybrid --git-provider github`, interactive (agent platform k8s/ecs/docker, registry; writes Dockerfile, build.yaml, container_context.yaml). Don't invent flags. Then `gh secret set REGISTRY_USERNAME`, `gh secret set REGISTRY_PASSWORD`, and `gh variable set CONTAINER_REGISTRY --body <registry>` if the workflow reads it.
4. `gh repo create <owner>/<repo> --private --source . --push`.
5. `uv run dg plus create ci-api-token`, then `gh secret set DAGSTER_CLOUD_API_TOKEN` (let gh prompt; never put a token in a script or command line) and `gh variable set DAGSTER_CLOUD_ORGANIZATION --body <org>`.
6. Push a branch and `gh pr create --fill` so the first deploy is a branch deployment; `gh run watch`.

Pin `protobuf>=6,<7` in a new Serverless project (`uv add 'protobuf>=6,<7'`) before the first deploy: otherwise dagster-cloud's grpc resolves code generated for protobuf 7 against a protobuf 6 runtime and the code server crash-loops after a green build.

The generated workflow's `concurrency` group can cancel an in-progress main deploy when several merges land close together. Check the last main deploy finished; re-run it (`gh run rerun <id>`) or wait for the newest one.

Afterwards, list every env var the pipeline reads: they must be set in Dagster+ under Deployment → Environment variables, or runs fail even after a green deploy. Creating repos, secrets and tokens acts on the user's accounts, so confirm before running these steps.

## LLM cost and lineage metadata

When the request asks for prompt version, model, tokens or cost on LLM steps, don't add wrapper assets: the LLM components log it themselves.
- `agentic_pipeline`: per step (`agentic_prompt_version` from a step's `version:`, `agentic_step_tokens`, `agentic_cost_usd`, the model in the step dict).
- `litellm_batch_completion`, `litellm_agent`, `llm_judge`, `checkpoint` judges: `llm/model`, `llm/prompt_version` (set `prompt_version:`; on checkpoint, per `judge_verifiers` entry), `llm/input_tokens`, `llm/output_tokens`, `llm/cost_usd`, `llm/calls_made`, `llm/cache_hits` (registry main after 0.10.238; check the installed schema has `prompt_version`).
- "Don't pay twice on retry/rerun": `litellm_batch_completion` `cache_uri` (fsspec, e.g. `s3://bucket/llm-cache`) caches each row's result by content hash.
- `python_asset` inline `code` can attach metadata: assign a `metadata` dict alongside `result` (same version caveat).

