---
title: "Agentic work in Dagster"
date: 2026-12-16
author: Eric Thomas
description: "Describe it, build it, ship it: agents build Dagster projects from tested components, run inside them as assets, and operate the platform, with the proof, live sites and 71 tested requests you can open today."
html: agentic-work-in-dagster/index.html
---

# Agentic work in Dagster

**Eric Thomas · December 2026**

*This is an independent project, not an official Dagster Labs position. The components are mine, in Eric's component library, and so are the opinions.*

*Drafted by an agent (Claude) from the components, tests and live projects it describes. Eric reviewed and edited it.*

---

## Agentic work in Dagster is built, tested and running

Every data team is being asked to deliver AI. The hard part is not the model: it is fresh knowledge, answers you can prove, people in control and reliable operations. That is the job Dagster already does for data.

**Describe it to an agent, or write it as code. Build it. Ship it. Knowledge, agents and their answers become ordinary Dagster assets.**

1. **Describe it:** "Triage new support tickets with AI, hold the risky ones for a person, and load everything into Snowflake"
2. **Build it from tested blocks:** Ticket source · AI triage · Approval in Slack · Answer check · Snowflake · Schedule
3. **Ship it to Dagster+:** Tickets → AI triage → Review and Checks → Snowflake

## Describe it however you work

Ask an agent, convert pipelines you already have, or write it as code. All three produce the same thing: the same tested building blocks, saved as config in git, running as the same Dagster assets and shipped the same way.

### With an agent

*For anyone who can say what they want.*

> "Every morning, pull new Zendesk tickets, triage them with AI, hold billing issues for a person and load everything into Snowflake."

- [The DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) (web assistant), or Claude Code with [the component library skill](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills/dagster-community-components)
- Asks only what it can't guess; the rest becomes a short to-do list
- Every test request builds and loads

### From what you already run

*For teams moving off another orchestrator.*

> Convert our Airflow DAGs to Dagster, keeping schedules and connections.

- [Migration skills](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills) for Airflow, Azure Data Factory, StreamSets, SnapLogic, RunMyJobs, Control-M and more
- Keeps schedules and dependencies; flags what needs a person
- Old and new can run side by side while you cut over

### In code

*For engineers who live in git.*

```yaml
type: ingestion
source: salesforce
destination: snowflake
schedule: "0 6 * * *"
```

- A few lines of YAML per building block, or Python when you need it
- Reviewed in pull requests like any other code
- The agent and the migration skills write this same kind of config (example simplified)

**Describe it → Build it from tested blocks → Ship it to Dagster+ → Run, check and watch it as assets**

**Watch it: two minutes, start to finish.** I describe a pipeline to the DCC agent, it builds the project from tested components, the real deploy is replayed, and the assets show up in Dagster+. [Watch the video](https://cdn.jsdelivr.net/gh/eric-thomas-dagster/dagster-community-components-cli@824f6578468e7f992d67ca6e34c9decd76b5cd5d/blog/agentic-work-in-dagster/video/describe_build_ship.mp4).

## Where agents come in: everywhere

Describe it, build it, ship it is the whole story. Agents show up at every step, and all of this works today. Read more: [Agents are assets](https://dagster-component-ui.vercel.app/blog/agents-are-assets) and [Verified agent answers](https://dagster-component-ui.vercel.app/blog/verified-agent-answers).

| Step | What agents do |
|---|---|
| **Describe it and build it** | **Agents write the project.** The DCC agent or the Claude Code skill turns a request into a Dagster project built from tested components. |
| **Inside the pipeline** | **Agents are steps.** Agents run as assets, with schedules, checks, lineage, cost and receipts like any other data. |
| **Ship it and run it** | **Agents operate Dagster.** Through the Dagster+ MCP server, any agent can find assets, launch runs and backfills, read logs and check health. |

## Why it matters now

- **Teams are building AI on their data now.** It has to be dependable, auditable and cheap to run, the same things you need from any data pipeline.
- **One platform, not another tool.** No separate AI stack: the orchestrator you run for data runs your agents too.
- **Minutes, not weeks.** A sentence becomes a deployed pipeline, so new teams get value without a learning curve.
- **A clear difference.** Knowledge, agents and verified answers are first-class assets, with lineage, checks and history built in.
- **Easy to move over.** Skills convert pipelines from Airflow, Azure Data Factory, StreamSets, SnapLogic, RunMyJobs, Control-M and more into Dagster.

## Why Dagster

Agents are judged by what they produce: a knowledge base, an answer, a number in a report. Dagster is built around exactly that. The thing you schedule, check, trace and improve is the data a step produces, not just the fact that a step ran. That is what keeps agentic work honest.

- **Answers have lineage.** Every answer, chunk and knowledge base is an asset with a history, so you can trace an answer back to the exact documents and versions it used.
- **Stale means something.** When a source document changes, Dagster knows which knowledge bases and answers depend on it, and can rebuild or flag only those.
- **Checks stop bad data moving.** Asset checks sit on the data itself and can block everything downstream, so a wrong number never reaches an agent or an executive.
- **Work by slice, not by run.** Partitions let an agent handle one ticket, day or customer at a time, rerun just that slice, and backfill history safely.
- **Cost and quality per asset.** Model, prompt version, tokens and cost are recorded on each result over time, so you can compare versions and prove improvement.
- **One graph for data and AI.** Ingestion, dbt, knowledge bases and agents sit in one lineage graph and one platform, not a separate AI tool bolted on.

## The art of the possible

Twelve things you can do with agents in Dagster today. Each is made from tested building blocks in Eric's component library, not one-off code, and each card says where to see it working.

### Knowledge engineering

**Turn documents into a searchable knowledge base that rebuilds itself on a schedule.**

- Reads websites, file buckets, Notion, Google Drive and warehouse tables
- Cleans, chunks, de-duplicates and embeds, reusing work that hasn't changed
- Stores in pgvector, Chroma, S3 Vectors or LanceDB, plus a knowledge graph
- Any agent can search it as a tool

*Built from: context engineering pipeline · knowledge search server · sitemap crawler*

See it: [the DCC agent building a Confluence knowledge base](https://dagster-component-ui.vercel.app/dcc-agent/share/o5SJjyK8sxu1u4V3kP-B7A) · [demo: knowledge base refresh](https://ethomasii.github.io/dcc-demos/10-knowledge-base-refresh/)

### Context that learns

**Every answer leaves a receipt, and feedback changes what gets used next time.**

- Records which passages, which versions and which model produced each answer
- Thumbs, CSAT scores, reopened tickets and verification results become outcomes
- Passages that keep failing are flagged or set aside; good ones rank higher
- Answers built on a changed source are flagged as stale

*Built from: context receipts · outcome ingestion · receipt sync to Snowflake*

See it: [a closed learning loop for a support bot](https://dagster-component-ui.vercel.app/dcc-agent/share/DSYIi7YzrqAQf7AqHymIVA) · [A/B test of two context recipes](https://dagster-component-ui.vercel.app/dcc-agent/share/9IAnIYjxKYR9NCYX5t404Q) · [live: what the bot learned this week](https://ethomasii.github.io/bot-learning/) · [demo: learning loop](https://ethomasii.github.io/dcc-demos/44-closed-learning-loop-for-a-support-bot/)

### Knowledge graphs: find the relationships

**Turn documents and records into a graph of who and what is connected, so agents follow relationships instead of only matching text.**

- Extracts facts as subject, relation, object, and merges different names for the same person, company or product
- Resolves the same customer or entity across sources, updated incrementally
- Stored in Neo4j or next to the vectors; agents search it as a tool and can add facts live
- Dagster's own lineage as a graph, for impact questions

*Built from: knowledge graph builder · graph search server · Neo4j · entity extractor*

See it: [incremental entity resolution](https://dagster-component-ui.vercel.app/dcc-agent/share/IhQ0OEnx_8ykh9RFFsjICA) · [demo: entity resolution](https://ethomasii.github.io/dcc-demos/18-incremental-entity-resolution/)

### Agents you can write in YAML

**An agent is a model plus the tools you choose, run as a Dagster asset.**

- Multi-step agents: call a model, extract, classify and route, use tools, wait for approval
- Each step is its own asset you can open and rerun
- Tools from any MCP server, governed SQL, Slack or Dagster+ itself
- Model, prompt version, tokens and cost logged on every run

*Built from: agentic pipeline · durable agent · MCP tools*

See it: [a multi-source research agent](https://dagster-component-ui.vercel.app/dcc-agent/share/nmiyhRMPPjeT39FJsukf8A) · [per-event branching](https://dagster-component-ui.vercel.app/dcc-agent/share/Scs5FUBgPdoS78aPrTSaUg) · [demo: research briefs](https://ethomasii.github.io/dcc-demos/13-multi-source-research-brief/) · [demo: per-event branching](https://ethomasii.github.io/dcc-demos/33-high-volume-per-event-branching/)

### Trust and guardrails

**Nothing reaches a customer or an executive unless it checks out.**

- The agent submits its numbers and Dagster re-runs them in the warehouse
- An AI judge scores answers for correctness and grounding
- A blocking check stops everything downstream if something is wrong
- A/B test two knowledge recipes on real feedback

*Built from: checkpoint · AI judge · grounding check*

See it: [a verified metric answer](https://dagster-component-ui.vercel.app/dcc-agent/share/cqicfH5LTMig9c4-og5H1A) · [checks that block an agent](https://dagster-component-ui.vercel.app/dcc-agent/share/ahRTUk7m1mapABuaAM-l8A) · [live: verified taxi answers](https://ethomasii.github.io/verified-answers/) · [demo: verified metrics](https://ethomasii.github.io/dcc-demos/35-verified-metric-answer/) · [demo: hallucination trap](https://ethomasii.github.io/dcc-demos/36-hallucination-trap/)

### People in the loop

**Agents ask before they act, in the tools people already use.**

- Approve or reject from Slack or Teams
- A review page where people edit before approving
- A queue of what's waiting, with an overdue alert
- Every decision recorded on the asset

*Built from: approval gates · review site · review queue*

See it: [ticket triage with approval](https://dagster-component-ui.vercel.app/dcc-agent/share/wivsDwxO0XYK0dXCVvfoUA) · [an exec brief with verified numbers](https://dagster-component-ui.vercel.app/dcc-agent/share/1_FzpN-5_AYmiH37qz9wnQ) · [live: ticket triage feed](https://ethomasii.github.io/triage-feed/) · [demo: ticket triage](https://ethomasii.github.io/dcc-demos/01-ticket-triage/) · [demo: approval mid-backfill](https://ethomasii.github.io/dcc-demos/21-human-approval-mid-backfill/)

### Agents where people work

**Slack bots, web chat and embeds, answered by Dagster runs.**

- A Slack bot that reads the thread, answers and learns from reactions
- Web chat on the same knowledge, embeddable on any site with one line
- Fast answers from lightweight runs

*Built from: Slack bot · web chat · embed*

See it: [a Slack data bot that posts only verified answers](https://dagster-component-ui.vercel.app/dcc-agent/share/sK3ZqAdLWn4pR60NTWkwyg) · [demo: Slack data bot](https://ethomasii.github.io/dcc-demos/41-slack-data-bot-that-only-posts-verified-answers/) · [demo: bot that learns from reactions](https://ethomasii.github.io/dcc-demos/46-slack-bot-that-learns-from-reactions/)

### Sites built and kept up by agents

**Describe a page and it rebuilds itself on a schedule.**

- Dashboards, workbooks, blogs, maps and videos on GitHub Pages or Vercel
- An AI-written summary on every refresh
- Can sit behind your company login when it shouldn't be public

*Built from: static site · publish to Pages or Vercel*

See it: [live earthquake map](https://ethomasii.github.io/quake-map/) · [NYC taxi dashboard](https://nyc-taxi-workbook.vercel.app) · [55 demo sites](https://ethomasii.github.io/dcc-demos/)

### Agents that run Dagster

**Agents that watch, fix and report on the platform.**

- Investigate failed runs and recurring failures
- Watch for stale data and estimate the blast radius
- Draft a fix as a pull request for a person to approve
- A daily brief of what needs attention

*Built from: agent templates · failure triggers · Dagster+ evidence tools*

See it: [demo: ingestion monitor](https://ethomasii.github.io/dcc-demos/53-ingestion-monitor-site/) · [demo: blocking checks](https://ethomasii.github.io/dcc-demos/55-asset-checks-that-block-downstream/)

### Agents that build Dagster

**From a sentence, or another orchestrator, to a deployed project.**

- The DCC agent and the Claude Code skill turn a request into a project
- Migration skills for Airflow, Azure Data Factory, StreamSets, SnapLogic, RunMyJobs, Control-M and more
- One-command deploy to Dagster+, switched off until setup is complete

*Built from: web assistant · coding-assistant skill · migration skills*

See it: [try the DCC agent](https://dagster-component-ui.vercel.app/dcc-agent) · [a real 5-minute deploy](https://github.com/ethomasii/dagster_project) · [the 2-minute video](https://cdn.jsdelivr.net/gh/eric-thomas-dagster/dagster-community-components-cli@824f6578468e7f992d67ca6e34c9decd76b5cd5d/blog/agentic-work-in-dagster/video/describe_build_ship.mp4)

### Migrate from any orchestrator

**Skills read existing pipelines and rebuild them as Dagster projects built from components.**

- Airflow, Azure Data Factory, StreamSets, SnapLogic, RunMyJobs, Control-M and more
- Keeps schedules, dependencies and connections; flags what needs a person
- Output loads cleanly and deploys like any other project
- Old and new can run side by side while teams cut over

*Built from: migration skills · upload site · dg check*

See it: [the migration skills on GitHub](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills)

### Prove what got better

**Measure every change to an agent, then rebuild only what it affects.**

- Weekly report: which sources, documents and passages got better or worse
- Quality trend, cost per answer and A/B results in one place
- Change a prompt or model and only the affected results rerun
- The report can post itself to Slack or a site

*Built from: improvement report · A/B analysis · changed-partition rerun*

See it: [A/B test of two context recipes](https://dagster-component-ui.vercel.app/dcc-agent/share/9IAnIYjxKYR9NCYX5t404Q) · [demo: A/B results](https://ethomasii.github.io/dcc-demos/50-ab-test-two-context-recipes/) · [demo: evals as data](https://ethomasii.github.io/dcc-demos/23-evals-as-data-products/)

## Possible today

All of this works now, built from components in Eric's component library. Each line links to a place to see it.

- [A sentence becomes a working Dagster project, deployed in about 5 minutes](https://cdn.jsdelivr.net/gh/eric-thomas-dagster/dagster-community-components-cli@824f6578468e7f992d67ca6e34c9decd76b5cd5d/blog/agentic-work-in-dagster/video/describe_build_ship.mp4)
- [Knowledge bases and knowledge graphs that rebuild themselves](https://ethomasii.github.io/dcc-demos/10-knowledge-base-refresh/)
- [Slack bots and web chat that learn from feedback](https://ethomasii.github.io/bot-learning/)
- [Agents whose numbers are re-checked before anyone sees them](https://ethomasii.github.io/dcc-demos/35-verified-metric-answer/)
- [Agents started by every ticket, message or webhook, replying in Zendesk and Jira](https://ethomasii.github.io/dcc-demos/01-ticket-triage/)
- [Approvals in Slack, Teams or a review page](https://ethomasii.github.io/dcc-demos/21-human-approval-mid-backfill/)
- [Self-updating dashboards, maps, blogs and videos](https://ethomasii.github.io/quake-map/)
- [Migrating from Airflow, Azure Data Factory, StreamSets, SnapLogic, RunMyJobs, Control-M and more](https://github.com/eric-thomas-dagster/dagster-community-components-cli/tree/main/skills)

## The proof

| **100%** | **1 prompt** | **70+** | **Minutes** |
|---|---|---|---|
| of requests become working projects, from pipelines to live sites | is all it takes to describe one | sites built and kept fresh by agents | from push to running in Dagster+ |

- Every gap testing found became a fix in the library, so every request builds and loads. Each request, its answer and its site are in the appendix.
- Agents keep the live sites in [the gallery](https://dagster-component-ui.vercel.app/gallery) fresh on their schedules, and anyone can open them.

## Open these today

Each one began as a single paragraph and keeps itself up to date on a schedule. Anyone with the link can open them.

| | |
|---|---|
| [![Live earthquake map](https://cdn.jsdelivr.net/gh/eric-thomas-dagster/dagster-community-components-cli@main/blog/agentic-work-in-dagster/img/quake.png)](https://ethomasii.github.io/quake-map/) | **[Live earthquake map](https://ethomasii.github.io/quake-map/)**<br>Every M2.5+ quake this week from USGS, with an AI summary. Hourly. |
| [![NYC taxi dashboard](https://cdn.jsdelivr.net/gh/eric-thomas-dagster/dagster-community-components-cli@main/blog/agentic-work-in-dagster/img/taxi.png)](https://nyc-taxi-workbook.vercel.app) | **[NYC taxi dashboard](https://nyc-taxi-workbook.vercel.app)**<br>4.4 million October cab trips you can drill into in the browser. |
| [![Daily market briefing](https://cdn.jsdelivr.net/gh/eric-thomas-dagster/dagster-community-components-cli@main/blog/agentic-work-in-dagster/img/stocks.png)](https://ethomasii.github.io/data-stack-stocks/) | **[Daily market briefing](https://ethomasii.github.io/data-stack-stocks/)**<br>Six data and AI stocks: price, RSI, moving averages and an AI read on the news, every morning. |
| [![Competitive intel](https://cdn.jsdelivr.net/gh/eric-thomas-dagster/dagster-community-components-cli@main/blog/agentic-work-in-dagster/img/intel.png)](https://ethomasii.github.io/competitive-intel/) | **[Competitive intel](https://ethomasii.github.io/competitive-intel/)**<br>Every morning: what the market shipped, blogged or repriced, with an AI summary. |

## What is proven, and what is not

- The tests prove each project builds and loads; they were not run against live customer systems.
- Some showcase pages were built with hands-on guidance, not from a single request.
- Demo sites use sample data.
- I keep a running list of gaps found in testing and work through it.

## Appendix: see it for yourself

Every card is a real request to [the DCC agent](https://dagster-component-ui.vercel.app/dcc-agent). Each card links to the agent's saved answer and, where there is one, the live site. Every tested request is in [the prompt library](https://dagster-component-ui.vercel.app/prompts), and everything agents built is in [the gallery](https://dagster-component-ui.vercel.app/gallery).

### Sites agents built and keep up to date

**Open the live site** shows the real, running result, rebuilt on its schedule.

| Site | The request | Links |
|---|---|---|
| **Live earthquake map** | Build a live earthquake map website: every magnitude 2.5+ earthquake in the past week from the USGS GeoJSON feed (earthquake.usgs.gov), plotted on a map with magnitude, place and time on each marker, and an… | [Open the live site](https://ethomasii.github.io/quake-map/) · [See the agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/mE95CLK4ZlfD8JA0QXoPHg) |
| **Daily market briefing** | Build a daily briefing on the public companies in our ecosystem: Snowflake (SNOW), Datadog (DDOG), MongoDB (MDB), Microsoft (MSFT), Amazon (AMZN) and Alphabet (GOOGL). Include price, RSI and moving averages,… | [Open the live site](https://ethomasii.github.io/data-stack-stocks/) · [See the agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/JGlFiwNuB0GsGUov-OctWQ) |
| **A weekly blog that writes itself** | Run a weekly data engineering blog on GitHub Pages (ethomasii/data-eng-weekly): every Monday, pull the past week's top Hacker News stories about data engineering, orchestration, dbt, Spark, DuckDB and Postgres… | [Open the live site](https://ethomasii.github.io/data-eng-weekly/) · [See the agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/dVb_IEvkOJr984JcYqeR9w) |
| **A changelog site for every release** | Publish a changelog website for Dagster on GitHub Pages (ethomasii/dagster-changelog): every release of dagster-io/dagster from the GitHub releases API, newest first, each with an LLM-written plain-English… | [Open the live site](https://ethomasii.github.io/dagster-changelog/) · [See the agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/xEPdJNX0d1713R-jvOLBLQ) |
| **NYC taxi workbook** | A dashboard and notebook-style workbook over NYC taxi trips, rebuilt by Dagster: charts, filters and drill-down to individual trips. | [Open the live site](https://nyc-taxi-workbook.vercel.app) |

### Pipelines and agents

These run inside Dagster; three also publish a live page that agents keep up to date. **See the agent's answer** shows what it built: the components, the YAML and the setup script.

| Pipeline | The request | Links |
|---|---|---|
| **Ticket triage with human approval** | Build a Dagster pipeline that pulls new Zendesk tickets every 10 minutes. For each ticket, use an LLM to classify it into one of: billing, bug, how-to, account, other, with a confidence score from 0 to 1. Draft a reply… | [Open the live site](https://ethomasii.github.io/triage-feed/) · [See the agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/wivsDwxO0XYK0dXCVvfoUA) |
| **Keep a knowledge base in sync with Confluence** | Keep a vector index of our Confluence space ENG in sync. Detect pages created, updated or deleted since the last run. Re-chunk and re-embed only changed pages, delete vectors for removed pages, and leave unchanged pages… | [See the agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/o5SJjyK8sxu1u4V3kP-B7A) |
| **Checks that block an agent** | Add blocking asset checks to raw_orders: no null order IDs, amounts between 0 and 100,000, and row count within 30% of the 7-day average. If any check fails, the downstream order_risk_agent asset must not run for that… | [See the agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/ahRTUk7m1mapABuaAM-l8A) |
| **An agent whose numbers are verified** | Build a data-answering agent that takes questions from Snowflake table analytics.questions, such as "What was net revenue retention for Q3 2026?". The agent must compute numbers from the canonical metric definitions in… | [Open the live site](https://ethomasii.github.io/verified-answers/) · [See the agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/cqicfH5LTMig9c4-og5H1A) |
| **A support bot that learns from feedback** | Build a context engineering pipeline over our support docs in Snowflake table support.docs: chunk, dedupe, embed into Chroma, with receipts enabled. Build a RAG pipeline that answers questions from support.questions,… | [Open the live site](https://ethomasii.github.io/bot-learning/) · [See the agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/DSYIi7YzrqAQf7AqHymIVA) |
| **Entity resolution across sources** | Every day, match new customer records from Salesforce, Stripe and Zendesk against the existing golden customer table. Use deterministic rules first (email, domain), then an LLM for fuzzy matches on name and address.… | [See the agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/IhQ0OEnx_8ykh9RFFsjICA) |

### All 71 requests

The agent's answer for each, and a site to open (demo sites use sample data).

| # | Use case | Kind | Answer | Live |
|---|---|---|---|---|
| 1 | Ticket triage | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/wivsDwxO0XYK0dXCVvfoUA) | [Demo site](https://ethomasii.github.io/dcc-demos/01-ticket-triage/) |
| 2 | Lead enrichment | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/pQG6ekPo19DL0EYknx3gTg) | [Demo site](https://ethomasii.github.io/dcc-demos/02-lead-enrichment/) |
| 3 | Invoice extraction | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/lmM1Kpe4VV8tkItvXdhtSA) | [Demo site](https://ethomasii.github.io/dcc-demos/03-invoice-extraction/) |
| 4 | Review sentiment | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/V7eamiNdH3iOiCmfvm6ZZQ) | [Demo site](https://ethomasii.github.io/dcc-demos/04-review-sentiment/) |
| 5 | PII tagging | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/6muQUBvSh-dFwKjnDLXkLg) | [Demo site](https://ethomasii.github.io/dcc-demos/05-pii-tagging/) |
| 6 | Meeting notes to tasks | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/8jghAVqGv-VzC7YnbsOgsw) | [Demo site](https://ethomasii.github.io/dcc-demos/06-meeting-notes-to-tasks/) |
| 7 | Contract clause check | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/dgyjrgEcqu4Ivo_toDVHCA) | [Demo site](https://ethomasii.github.io/dcc-demos/07-contract-clause-check/) |
| 8 | RAG answer with citations | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/B0RJCldPmVn6DK4yhq1LdA) | [Demo site](https://ethomasii.github.io/dcc-demos/08-rag-answer-with-citations/) |
| 9 | Refund approval | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/PddQ1CAEuS-Q8BCumd14Pw) | [Demo site](https://ethomasii.github.io/dcc-demos/09-refund-approval/) |
| 10 | Knowledge base refresh | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/o5SJjyK8sxu1u4V3kP-B7A) | [Demo site](https://ethomasii.github.io/dcc-demos/10-knowledge-base-refresh/) |
| 11 | Data-quality triage | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/Nnh1spg55mbGWhdsUswF3g) | [Demo site](https://ethomasii.github.io/dcc-demos/11-data-quality-triage/) |
| 12 | Schema-change review | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/Iki-yDGP5TKBq6BLuC7n1w) | [Demo site](https://ethomasii.github.io/dcc-demos/12-schema-change-review/) |
| 13 | Multi-source research brief | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/nmiyhRMPPjeT39FJsukf8A) | [Demo site](https://ethomasii.github.io/dcc-demos/13-multi-source-research-brief/) |
| 14 | SQL generation with guardrails | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/UogJdCKnkPcEqXSZb1-vig) | [Demo site](https://ethomasii.github.io/dcc-demos/14-sql-generation-with-guardrails/) |
| 15 | Agent through MCP | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/cm9N5-1EnDUteODLIGhnqw) | [Demo site](https://ethomasii.github.io/dcc-demos/15-agent-through-mcp/) |
| 16 | Daily partitioned classification with model backfill | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/6SCK0R29akv2edHjgiSOJQ) | [Demo site](https://ethomasii.github.io/dcc-demos/16-daily-partitioned-classification-with-model-backfill/) |
| 17 | Model swap with a rollback check | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/dYzGz9ICDQ29BB4xQ_cdIQ) | [Demo site](https://ethomasii.github.io/dcc-demos/17-model-swap-with-a-rollback-check/) |
| 18 | Incremental entity resolution | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/IhQ0OEnx_8ykh9RFFsjICA) | [Demo site](https://ethomasii.github.io/dcc-demos/18-incremental-entity-resolution/) |
| 19 | Freshness-aware agent | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/zSdnrh9egem82PCQjfX__g) | [Demo site](https://ethomasii.github.io/dcc-demos/19-freshness-aware-agent/) |
| 20 | Cost-capped batch | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/5od8xX2dd92_Egk9m3Ha1w) | [Demo site](https://ethomasii.github.io/dcc-demos/20-cost-capped-batch/) |
| 21 | Human approval mid-backfill | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/8VG5lZRberkrOuomD4EnMQ) | [Demo site](https://ethomasii.github.io/dcc-demos/21-human-approval-mid-backfill/) |
| 22 | Lineage-driven reprocessing | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/oryNyQ7cBaM4nJeiPvsL9w) | [Demo site](https://ethomasii.github.io/dcc-demos/22-lineage-driven-reprocessing/) |
| 23 | Evals as data products | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/MxTNS_bkgWfzQCR51fH6Ew) | [Demo site](https://ethomasii.github.io/dcc-demos/23-evals-as-data-products/) |
| 24 | Agent writing a pipeline | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/_jxdlQ-ZNfGRyvfVSrIygg) | [Demo site](https://ethomasii.github.io/dcc-demos/24-agent-writing-a-pipeline/) |
| 25 | Selective backfill after a prompt change | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/b9lChR2_TpEDVk4N1u6xoQ) | [Demo site](https://ethomasii.github.io/dcc-demos/25-selective-backfill-after-a-prompt-change/) |
| 26 | Which agent decisions used stale or bad data? | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/-sn0RnCA5A5SBxrxuHgIuA) | [Demo site](https://ethomasii.github.io/dcc-demos/26-which-agent-decisions-used-stale-or-bad-data/) |
| 27 | Agent outputs feeding other pipelines | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/D51fwpCOC2oEdWPE8IsRig) | [Demo site](https://ethomasii.github.io/dcc-demos/27-agent-outputs-feeding-other-pipelines/) |
| 28 | Checks that block downstream agents | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/ahRTUk7m1mapABuaAM-l8A) | [Demo site](https://ethomasii.github.io/dcc-demos/28-checks-that-block-downstream-agents/) |
| 29 | Compliance audit trail | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/pOx1ncX2O2Q9qRBshBWxSw) | [Demo site](https://ethomasii.github.io/dcc-demos/29-compliance-audit-trail/) |
| 30 | Scheduled and event-driven at once | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/r57f61r0F1fEZcGyBilK-w) | [Demo site](https://ethomasii.github.io/dcc-demos/30-scheduled-and-event-driven-at-once/) |
| 31 | Resume a failed run without paying twice | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/i6WnjFoZXIqVxq71eJaXCw) | [Demo site](https://ethomasii.github.io/dcc-demos/31-resume-a-failed-run-without-paying-twice/) |
| 32 | Real-time agent reply | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/xzl43YnPHHe-vC0PhGbWfg) | [Demo site](https://ethomasii.github.io/dcc-demos/32-real-time-agent-reply/) |
| 33 | High-volume, per-event branching | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/Scs5FUBgPdoS78aPrTSaUg) | [Demo site](https://ethomasii.github.io/dcc-demos/33-high-volume-per-event-branching/) |
| 34 | Multi-turn conversation with memory | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/p7BqzWPlQDi46XKhuCMtbQ) | [Demo site](https://ethomasii.github.io/dcc-demos/34-multi-turn-conversation-with-memory/) |
| 35 | Verified metric answer | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/cqicfH5LTMig9c4-og5H1A) | [Demo site](https://ethomasii.github.io/dcc-demos/35-verified-metric-answer/) |
| 36 | Hallucination trap | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/9rPAxjBmc62sAqkgtZ8Otg) | [Demo site](https://ethomasii.github.io/dcc-demos/36-hallucination-trap/) |
| 37 | Weekly exec brief with verified numbers only | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/1_FzpN-5_AYmiH37qz9wnQ) | [Demo site](https://ethomasii.github.io/dcc-demos/37-weekly-exec-brief-with-verified-numbers-only/) |
| 38 | KPI pack that blocks until all numbers pass | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/xnU6ir21sZWBn_-q9kHBFw) | [Demo site](https://ethomasii.github.io/dcc-demos/38-kpi-pack-that-blocks-until-all-numbers-pass/) |
| 39 | Stale context rejection | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/7g1RfWYcqzROI1ebk8ZwGA) | [Demo site](https://ethomasii.github.io/dcc-demos/39-stale-context-rejection/) |
| 40 | Custom judge verifiers with a cost off-switch | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/_wdFN1XY_oBWiOPnwVRqmQ) | [Demo site](https://ethomasii.github.io/dcc-demos/40-custom-judge-verifiers-with-a-cost-off-switch/) |
| 41 | Slack data bot that only posts verified answers | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/sK3ZqAdLWn4pR60NTWkwyg) | [Demo site](https://ethomasii.github.io/dcc-demos/41-slack-data-bot-that-only-posts-verified-answers/) |
| 42 | Acceptance rate as a data product | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/qWY3B6NZ6PZfr9ysuf4Lkw) | [Demo site](https://ethomasii.github.io/dcc-demos/42-acceptance-rate-as-a-data-product/) |
| 43 | Durable agent with a parked approval and a gate | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/A27FuKrhc3jsAPvfVh3k5w) | [Demo site](https://ethomasii.github.io/dcc-demos/43-durable-agent-with-a-parked-approval-and-a-gate/) |
| 44 | Closed learning loop for a support bot | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/DSYIi7YzrqAQf7AqHymIVA) | [Demo site](https://ethomasii.github.io/dcc-demos/44-closed-learning-loop-for-a-support-bot/) |
| 45 | Quarantine bad chunks automatically | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/n0nZxIlzRwgH5GIjea3zOw) | [Demo site](https://ethomasii.github.io/dcc-demos/45-quarantine-bad-chunks/) |
| 46 | Slack bot that learns from reactions | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/EqC0RjTkIUiLJOZaWmTHjA) | [Demo site](https://ethomasii.github.io/dcc-demos/46-slack-bot-that-learns-from-reactions/) |
| 47 | Learn from real customer outcomes, not just thumbs | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/1MvODhlc4kBUXmLAPlgU1A) | [Demo site](https://ethomasii.github.io/dcc-demos/47-learn-from-real-customer-outcomes-not-just-thumbs/) |
| 48 | Stale-read detection and automatic rebuild | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/zrRd14G8FALK32cbkT4Lag) | [Demo site](https://ethomasii.github.io/dcc-demos/48-stale-read-detection-and-automatic-rebuild/) |
| 49 | Receipts in the warehouse for analytics | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/PV3lkEtdL3S4wdNULIGljg) | [Demo site](https://ethomasii.github.io/dcc-demos/49-receipts-in-the-warehouse-for-analytics/) |
| 50 | A/B test two context recipes | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/9IAnIYjxKYR9NCYX5t404Q) | [Demo site](https://ethomasii.github.io/dcc-demos/50-ab-test-two-context-recipes/) |
| 51 | Audit what an agent knew | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/456EMQMis0X6vr3NIY8hyw) | [Demo site](https://ethomasii.github.io/dcc-demos/51-audit-what-an-agent-knew/) |
| 52 | Receipts plus checkpoint: the trust layer | Pipeline | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/MBZETkwTIcp_8AmvDnTOtQ) | [Demo site](https://ethomasii.github.io/dcc-demos/52-receipts-plus-checkpoint-the-trust-layer/) |
| 53 | Ingestion monitor site | Monitoring page | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/RnRlYF6s11uyA4EW-cXrgw) | [Demo site](https://ethomasii.github.io/dcc-demos/53-ingestion-monitor-site/) |
| 54 | Data quality site | Monitoring page | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/ioERj_9kZpMPD9Fk3bxIsg) | [Demo site](https://ethomasii.github.io/dcc-demos/54-data-quality-site/) |
| 55 | Asset checks that block downstream | Monitoring page | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/z7IW_danhaOuHQ7Hma3ZAQ) | [Demo site](https://ethomasii.github.io/dcc-demos/55-asset-checks-that-block-downstream/) |
| 56 | ask_dagster_bot (Slack bot) | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/sDqtl1Pfn_Nl8oZj1r5gxQ) |  |
| 57 | ask_dagster_bot (web chat) | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/Ulpo4o2T3WXi-yPzDVWOcg) |  |
| 58 | monitors (ingestion monitor) | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/Bb6lj4iX6j9a1XH9P9L07g) |  |
| 59 | monitors (data quality monitor) | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/pcNsVKYNy7vYAGIX0OCXKg) |  |
| 60 | ask_dagster_bot (run history site) | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/BECAeMX_0CyPDFOcLKnogg) | [Open](https://ethomasii.github.io/ask-dagster-run-history/) |
| 61 | ask_dagster_bot (HITL review site) | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/JpOMSDaZ5w0kQISX69vhOg) |  |
| 62 | competitive_intel | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/xQYSFE8aBxjHTbNWWyMxgw) | [Open](https://ethomasii.github.io/competitive-intel/) |
| 63 | data_stack_stocks | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/JGlFiwNuB0GsGUov-OctWQ) | [Open](https://ethomasii.github.io/data-stack-stocks/) |
| 64 | orchestration_adoption | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/jXvcwyUOzLZSvk79GG8osw) | [Open](https://ethomasii.github.io/orchestration-pulse/) |
| 65 | release_video | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/YAUBs79blrMmPJeFX64MMQ) | [Open](https://ethomasii.github.io/release-video/) |
| 66 | dagster_changelog | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/xEPdJNX0d1713R-jvOLBLQ) | [Open](https://ethomasii.github.io/dagster-changelog/) |
| 67 | quake_map | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/mE95CLK4ZlfD8JA0QXoPHg) | [Open](https://ethomasii.github.io/quake-map/) |
| 68 | dcc_landing | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/H3Z8LhptqgKnuUbxVn5bSw) | [Open](https://ethomasii.github.io/dcc-landing/) |
| 69 | data_eng_weekly | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/dVb_IEvkOJr984JcYqeR9w) | [Open](https://ethomasii.github.io/data-eng-weekly/) |
| 70 | dcc_directory | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/37xWSHtfx81DOSqQzojyew) | [Open](https://ethomasii.github.io/dcc-directory/) |
| 71 | orchestrator_leaderboard | Site | [Agent's answer](https://dagster-component-ui.vercel.app/dcc-agent/share/dHfw3YIVHU3Uo-MD5kuPcw) | [Open](https://ethomasii.github.io/orchestrator-leaderboard/) |

---

*Describe it. Build it. Ship it. [Try the DCC agent](https://dagster-component-ui.vercel.app/dcc-agent), browse [Eric's component library](https://dagster-component-ui.vercel.app), or read [more posts](https://dagster-component-ui.vercel.app/blog).*
