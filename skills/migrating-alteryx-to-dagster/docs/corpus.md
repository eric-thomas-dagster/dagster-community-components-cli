# Test corpus: where every sample comes from

No proprietary or customer content is used or committed.

## Committed (in `tests/fixtures/`)

| File | Source | Licence |
|---|---|---|
| `prior_art/sample_workflow.yxmd`, `prior_art/sample_with_iif.yxmd` | Copied unchanged from [eric-thomas-dagster/alteryx-to-dagster](https://github.com/eric-thomas-dagster/alteryx-to-dagster) `src/alteryx_to_dagster/samples/` | MIT |
| `synthetic_core.yxmd`, `synthetic_indb.yxmd` | Written for these tests by `make_fixtures.py`. The XML follows the element names of the public workflows below, and the expected values were worked out by hand from `reference/semantics.md`. | this repository |

## Local only (not committed; used for the corpus run and the harness)

| Corpus | Source | Licence / why not committed |
|---|---|---|
| Alteryx Weekly Challenges solutions: 22 files (7 `.yxmd`, 3 `.yxwz`, 12 `.yxzp`) holding 24 workflows | [Szymon-Czuszek/Alteryx-Weekly-Challenges](https://github.com/Szymon-Czuszek/Alteryx-Weekly-Challenges) | MIT for the solutions. The challenge **input data inside the packages belongs to Alteryx's Community challenges**, so the packages are not committed. |
| Data Engineering with Alteryx (Packt): 34 workflows (plus their macros) | [PacktPublishing/Data-Engineering-with-Alteryx](https://github.com/PacktPublishing/Data-Engineering-with-Alteryx) | MIT. Not committed, to keep the repository small. Most of these workflows need external systems (Snowflake, REST APIs, MongoDB, Alteryx Server), so they were converted and loaded but not materialized. |

To reproduce, clone both repositories into one folder and run:

```
ALTERYX_CORPUS=<folder> pytest tests/test_convert.py -k corpus     # every workflow converts with no converter error
alteryx-to-dagster convert <folder> --out build/corpus --pkg corpus_proj
cd build/corpus && dg check defs                                   # all 58 workflows load
```

## Training vs held-out

Development looked at all 58 public workflows, so **there is no held-out set**: the coverage figures are training numbers.

The two sources come from different authors and purposes:
- Weekly Challenges: puzzles, apps and reporting.
- Packt: data engineering, In-DB, APIs and Server.

The Packt Chapter 10 Server-usage workflows are large (423 and 429 tools) and dominate tool-level percentages. `MIGRATION.md` and `coverage.json` give per-workflow figures as well.

## Results (2026-12-14, dagster 1.13.33, dagster-community-components 0.10.231)

**Conversion of all 58 public workflows (1,664 tools that compute; 3,311 UI/comment/interface tools and tools that receive no records dropped):**

| Status | Tools | First run (same day, before closing gaps) |
|---|---|---|
| component | 780 | 668 |
| component-with-todo | 2 | 215 |
| python | 716 | 513 |
| python-with-todo | 80 | 119 |
| stub | 38 | 109 |
| unsupported | 23 | 198 |

- **47.9%** of tools are registry components, and **96.2%** are converted (component or python). The first run: 48.5% and 83.2% of 1,822 tools.
- Fewer tools compute now: tools in disabled containers, on the Detour branch not taken, or fed only by those are dropped, as Alteryx does not run them.
- Most TODOs became notes (with evidence) or setup steps (a connection env var is a setup step, not a decision). 91 TODOs remain on 84 tools; the largest group is Find Replace's first-match rule (17).
- No converter errors. `dg check defs` on the generated project: "All component YAML validated successfully. All definitions loaded successfully."

**Why tools are still stubs or unsupported (61):**
- Predictive and Intelligence Suite models (`Transformation`, `Insights`, `Regression`, `Fit`, `Predict`, `Optimization`, `Modeling`) and the Predictive Tools macros that are not in the corpus (`TS_Forecast`, `ARIMA`, `ETS`, `TimeSeriesFiller`).
- Macros missing from the corpus (`Drop Down Feeder`, `FooterMacro`).
- Join with nothing connected on one side (4, as saved).
- Report Map (2), Report Table pivot mode, Image with no file saved.
- An iterative macro whose body uses Poly-Split (WC246).
- A `.sql` file input and a Connect In-DB with no query.
- Batch macros whose control parameter drives an Update Value with Formula on a tool's Disabled flag (9 calls of the Server Usage `CollectionExists_*` macros): turning tools on and off per control record is not converted. Earlier runs skipped such actions without saying so; the converter now reads every action through its Action tool.

**Materialization (harness, all 56 public files, data from the packages, kept local):**
- 517 asset steps succeeded and 127 failed (the first run: 22 Weekly Challenge files, 138 and 42).
- The failures need something the corpus does not ship:
  - a server or credentials (MongoDB on localhost 27017/27018: 29; Snowflake DSNs: 8);
  - input files not in the packages (`.yxdb` written by another workflow, shapefiles, Excel files);
  - a model or macro that is not converted (Optimization, Predictive Tools macros, Drop Down Feeder, Report Map);
  - a few remaining conversion gaps, listed in `MIGRATION.md` per tool (an analytic-app question used as a field name, Layout fields from an unconverted branch).
- The five Weekly Challenge workflows that call a batch or iterative macro (WC003, WC039, WC118, WC133, WC240) materialize with no failure: 60 steps.

**Comparison with Alteryx's expected output:**
- Four solutions carry an expected-answer Text Input. Their assets were compared with every computed asset with the same columns, values normalized and rows unordered.
- **WeeklyChallenge140** matches exactly: 49 rows, ordered and unordered, at its Join and Sort.
- **WeeklyChallenge39** matches exactly: 9 rows, from the batch macro run once per month (a Dynamic `{{INPUT}}` action fills a Text Input cell).
- **WeeklyChallenge133** matches exactly: 1 row, after a batch macro with Find Nearest and a spatial Summarize.
- WC115 computes its assets but no asset with the expected columns matches (2,410 rows against 23); not yet investigated.
- Four other packages carry an `Output.yxdb`. Each is a report-layout or iterative-macro result, not a table any converted asset produces, so there is no meaningful comparison for them.

**Committed tests (CI-safe):**
- `tests/test_end_to_end.py` materializes the synthetic and prior-art fixtures and checks hand-worked expected values, including an In-DB chain run against SQLite.
- The prior project's `region_summary.csv` expectations (North 55.0/10, South 218.5/22) match.
