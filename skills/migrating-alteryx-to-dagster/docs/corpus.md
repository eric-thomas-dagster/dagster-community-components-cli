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

**Conversion of all 58 public workflows (1,822 tools that compute; 3,155 UI/comment/interface tools dropped):**

| Status | Tools |
|---|---|
| component | 668 |
| component-with-todo | 215 |
| python | 513 |
| python-with-todo | 119 |
| stub | 109 |
| unsupported | 198 |

- **48.5%** of tools are registry components, and **83.2%** are converted (component or python).
- No converter errors.
- `dg check defs` on the generated 58-workflow project: "All definitions loaded successfully".

**Why tools are stubs:**
- 47 of the 109 are downstream of a tool that produces no asset, usually an interface or Macro Input tool in an app or macro run alone.
- The rest are untranslated functions (`EscapeXMLMetacharacters`, `ST_Area`), shapefile or `.sql` inputs, Dynamic Select by type without saved types, and batch/iterative macros.

**Why tools are unsupported:**
- Portfolio Composer reporting (117 tools).
- Charts.
- Spatial.
- Predictive.
- Packt's `Transformation` / `Unknown` plugins.

**Materialization (harness, Weekly Challenge workflows, data from the packages, kept local):**
- 22 files; 138 asset steps succeeded and 42 failed.
- Every failure is one of:
  - a loud `ALTERYX-CAVEAT` stub (unsupported tool or batch/iterative macro);
  - an input missing from the package (`.yxdb`/`.shp` not shipped);
  - an analytic-app question with no value (flagged as a TODO by the converter).

**Comparison with Alteryx's expected output:**
- Four solutions carry an expected-answer Text Input. Their assets were compared with every computed asset with the same columns, values normalized and rows unordered.
- **WeeklyChallenge140** matches exactly: 49 rows, ordered and unordered, at its Join and Sort.
- WC39, WC115 and WC133 do not reach the comparison point, because stubs upstream (a batch macro, a report tool) stop the run.
- Four other packages carry an `Output.yxdb`. Each is a report-layout or iterative-macro result, not a table any converted asset produces, so there is no meaningful comparison for them.

**Committed tests (CI-safe):**
- `tests/test_end_to_end.py` materializes the synthetic and prior-art fixtures and checks hand-worked expected values, including an In-DB chain run against SQLite.
- The prior project's `region_summary.csv` expectations (North 55.0/10, South 218.5/22) match.
