# Building a project from the catalog, end to end

The repeatable loop for "build me a pipeline/demo that ...", where most or all stages come from the registry. It ends with a project that passes `uv run dg check defs` and a report of what's left for the user.

## 0. Check for an existing walkthrough or quickstart

Before composing components yourself, check whether this shape is already a validated demo:
- `dagster-community-components-cli`'s `examples/` directory: its `README.md` index lists walkthroughs by slug, each with working `defs.yaml`, a setup script and expected output.
- The registry repo's `quickstarts/` folder (e.g. `quickstarts/docs_chatbot/defs/01_docs_pages.yaml` ... `10_docs_refresh.yaml`): a numbered defs folder per demo.

Reusing or lightly adapting one is faster and safer than composing from scratch. "Do you have an example of X" asks are answered from these first.

## 1. Clarify (only what changes the design)

See `design-rules.md` § Clarifying questions. Short version: ask about blocking gaps only (values only the user knows, required fields with no default), give options and a default for each, and don't ask at all when the user said to pick defaults.

## 2. Decompose into stages, search each one

Name each stage explicitly ("pull Salesforce contacts" → "dedupe" → "load into BigQuery" → "score churn" → "write predictions back"), then search per stage. Several targeted searches beat one combined query under this registry's field-weighted ranking (`catalog.md`).

```bash
dagster-component search "<stage keywords>" --json
```

Check `playbooks.md` first: when the ask matches a pattern there, it names the components to search for.

Prefer one component that covers several stages over several smaller ones: many ingestion components have a `destination` field that writes straight to a warehouse. Check the schema before assuming you need two components.

## 3. Verify the stages chain

Every asset a component reads (`upstream_asset_key`, `deps`, `content_asset_key`, a check's `asset_key`, an `asset_selection`) must be produced by some component in the project, and every `server_resource_key` / `resource_key` a component uses must be defined by one. When components declare `produces`/`consumes` in the manifest, check they're compatible; otherwise read the README's `## Pairs with` section.

## 4. Read the real schema for every component

```bash
dagster-component info <id>      # right component? vendor, tags, URLs (example_url has a working example.yaml with its type:)
dagster-component schema <id>    # field names, types, required flags, enums, defaults
```

Do it for every component, including ones you've used before. For fields whose type is a union (anyOf / a list of steps keyed by `op`), read the JSON schema from `library_snapshot.json` too (`writing-yaml.md` § Union-typed fields).

## 5. Scaffold the project

The same steps the hosted DCC agent's scaffold script runs:

```bash
uvx create-dagster@latest project <project_name> --uv-sync
cd <project_name>
uv add dagster-community-components <each component's pip deps>
DEFS=$(ls -d src/*/defs | head -1)
mkdir -p "$DEFS/<component_folder>"     # one folder per component instance
# write "$DEFS/<component_folder>/defs.yaml"
```

- Pip deps per component: the manifest's `dependencies.pip` (shown by `dagster-component info <id>` URLs / `requirements_url`, or `requirements.txt` next to the component). Don't rely on `dagster-component sync-deps` run through `uvx`: it inspects the uvx tool environment, not your project, and can miss components. Skip `dagster` itself; the project already pins it.
- Also add `protobuf>=6,<7` if the project will deploy to Dagster+ Serverless (`design-rules.md` § Deploying), and `psycopg[binary]>=3.1` if any database URL uses `postgresql+psycopg://`.
- The project name must start with a letter. Folder names: the component id, with `_2`, `_3` for a second instance.
- Package mode (above) means `type: dagster_community_components.<Name>Component` in each `defs.yaml`, no copied code. Use `dagster-component add <id>` (copy mode) only when the user wants to own and edit the component's code.

### dlt verified sources

Some dlt-based ingestion components (as of this writing: airtable, asana, facebook_ads, freshdesk, github, google_ads, google_analytics, hubspot, jira, matomo, mongodb, notion, personio, pipedrive, salesforce, shopify, slack, stripe, workable, zendesk and a few more `*_ingestion` components) import one of dlt's *verified sources*, which are not in the `dlt` pip package. In the project root:

```bash
uv run dlt init <source> duckdb          # copies the source into ./<source>/
uv add -r <source>/requirements.txt
```

If `dlt init` wrote no `requirements.txt`, install the packages it printed instead; it can exit 1 even when it worked.

If this was skipped, these components fail at run time with an error naming the `dlt init` command (`dg check defs` can still pass, so do it up front). To tell whether a component needs it, look in its `component.py` for `_import_dlt_verified_source` or its README for "verified source".

## 6. Write each defs.yaml

```yaml
type: dagster_community_components.SitemapCrawlerIngestionComponent
attributes:
  asset_name: docs_pages
  sitemap_url: "https://dagster.io/docs/sitemap.xml"
  group_name: docs_chatbot
```

- Required fields from the schema, fields the user's answers fill, and fields whose value differs from the default. Leave defaults out unless the user would need to see them (a sensor's `default_status: RUNNING` counts).
- One `group_name` across the pipeline so it reads as one pipeline in the UI.
- Secrets through `*_env_var` fields or `'{{ env.VAR }}'` only. See `pitfalls.md` for the YAML traps (`on:` keys, numeric strings, flow-mapping commas).

## 7. Env vars

Collect every env var the YAML names (values of `*_env` / `*_env_var(s)` fields, `{{ env.X }}` templates). Write them to `.env` in the project root (keep it out of git), with real values if the user gave them, otherwise an obvious placeholder value, so loading doesn't fail on a missing variable. In Dagster+, the same names go under Deployment → Environment variables.

## 8. `uv run dg check defs`, iterate

```bash
uv run dg check defs
```

It validates every `defs.yaml` against its component's JSON schema (the one in `library_snapshot.json`) and loads the definitions. For each error:
1. Find the field it names; re-read that field in the schema (for a step list, the shape for that `op`).
2. Fix the YAML. Don't delete a field the user asked for to make the error go away; find the right shape.
3. Rerun. Repeat until it passes.

Then confirm the graph:

```bash
uv run dg list defs            # assets, checks, schedules, sensors, resources
```

Every asset the narrative mentions should be there, and the dependencies should be the ones you intended. If a component ships a `demo_mode` / `dry_run` and the user has no account yet, prefer it for a first run and say so.

Materializing (`uv run dg launch --assets ...`) needs real credentials and costs money for LLM/API components; do it only when the user asked and the credentials exist.

## 9. Report

- What was built: components, their asset keys, schedule/sensor, how they connect.
- Defaults you chose (schedule, model, storage, group names), so the user can correct them.
- What's left: every placeholder, every env var with the account it comes from (Slack app, Postgres URL, API keys), and anything that must be set in Dagster+.
- What was verified and what wasn't: "`dg check defs` passes" is not "the pipeline ran". Say which assets were never materialized and which external systems were never contacted.

## If a stage doesn't exist in the catalog

Don't force-fit the nearest wrong component. Try a vendor-name or synonym search (`catalog.md` § search ranking); if nothing fits, use the official `dagster-<vendor>` integration or a hand-written asset via `dagster-expert`, and say plainly that this one stage isn't a catalog component. If you point a `*_module` field at Python code, write that module too.
