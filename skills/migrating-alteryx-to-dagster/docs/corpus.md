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

| Alteryx Weekly Challenges 1-322 (310 challenge folders; 276 with an official solution package) | [WillHolbrook/alteryx-weekly-challenges](https://github.com/WillHolbrook/alteryx-weekly-challenges) (2022) | MIT for the repository. The packages are Alteryx's own challenge files: **their data and the official solutions belong to Alteryx**, so nothing from them is committed, quoted or copied into tests. Only the solution and start files were fetched (sparse clone, 874 MB). |

Other public sets were checked and not used: petersilv (MIT, 19 files, mostly the same challenges), tpandiang (CC BY-NC-SA) and several repositories with no licence.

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

## Weekly Challenges, whole set (2026-12-30, dagster 1.13.35, dagster-community-components 0.10.328)

**Conversion of 481 files (484 workflows, 4,294 tools that compute):**

| | Before this round | After |
|---|---|---|
| workflows with no stub or unsupported tool | 345 | 415 |
| unsupported tools | 85 | 20 |
| stubs | 114 | 99 |

97.2% of the tools are converted. No converter errors. What is left: Report Map, Distance by drive time, images and other reporting tools, R, macros that are not in the packages, Optimization.

**Run and compared:** the 47 solution workflows that need no network, macro engine, spatial or R tool were run, and every table the author saved as the answer was compared with the computed tables (values normalized, rows unordered).
- 39 of the 47 run with no failed step. 35 of the 54 saved answers match exactly (28 before this round).
- The 8 with a failed step need a missing macro or input file, a tool that is not converted (Optimization, JSON Build, an output file name mode), `shapely`, or compare text with a number.
- The 19 answers that do not match: some have only another column name or order, depend on the current time, or were saved from other input data; some have no table to compare because a step above failed. WC2, WC50, WC195 and WC38 give other rows and are not explained.
- These workflows were used to find the faults, so this is a training number, not a held-out one.
- The new spatial tools (Buffer, Distance, Poly-Build, Poly-Split, Spatial Info, Map Input) were converted but **not run**: `shapely` and `pyproj` were not installed. Their tests are skipped without them.

## Weekly Challenge harness (2026-12-14, dagster-community-components 0.10.232)

A scratch harness (not committed) converts each challenge's official solution, materializes it with `execute_in_process`,
and compares every table it computes with the challenge's answer. The answer is taken from what the author saved:
- a Text Input labelled output / expected / answer / result / solution / desired;
- a Text Input that feeds only Browse tools, or nothing;
- a start-file Text Input that the solution does not read;
- a `.yxdb`, `.csv` or `.xlsx` file with one of those labels.

The comparison:
- skips Text Inputs whose fields equal an input's;
- matches columns case-blind, then by position when the headers differ;
- ignores input assets as candidates.

| Measure | Run 1 | Run 2 (after the fixes below) |
|---|---|---|
| Challenges run | 246 | 273 |
| Converter or run errors | 28 | 0 |
| A computed table equals the saved answer | 44 | 60 (3 of them by position) |
| Every step materialized | 86 | 103 |
| Matches lost from run 1 | | 0 |

34 challenges have no official solution in the set, 2 packages hold no workflow, and 1 timed out.

**Fixes from run 1, each with a test:**
- a tool wired twice to the same upstream got two AssetIns (Dagster: "Input 'in1' … has no way of being resolved"; 14 challenges);
- a batch macro seed overwrote its input with None through the second name;
- Summarize "… - Ignore 0's" (AvgNo0);
- an empty `<Separator />` element means no separator, in Summarize Concat and Cross Tab;
- Text Input values with a leading zero stay text;
- DateTime `yyyy` reads two-digit years;
- spatial functions ST_CreatePoint, ST_CreateLine, ST_ConvexHull, ST_Cut and the ST_* accessors.

**Fixes made after run 2 started, so not reflected in its numbers:**
- Text To Columns split to rows (decoded from the config shape: 28 corpus tools had been split to columns);
- Boost regular expressions (`\<`, `\>`, POSIX classes, `\Q…\E`);
- whitespace inside expression strings that the registry collapses;
- no-delimiter and header-less text files;
- connection env var names.

**What the misses are:**
- tools with no converter mapping yet: Report Map 13, Distance 11, Poly-Build 8, Poly-Split 7, Map Input 7, Header macro 6, Spatial Info, Blob Convert, Overlay, and the predictive macros not in the set;
- reporting HTML that cannot equal a saved table;
- 25 same-shape mismatches, not yet investigated: WC010 seconds, WC015 sums, WC016 newline, WC081 and WC222 empty fields, WC289 counts, WC072.

## Estate trial (prompt followed, 2026-12-14)

1. **WC302-305** (International Bank of Awesome Data, parts I-IV): `analyze` on the four solutions finds no file one part writes and another reads, and no shared macro. Each part ships its own copy of its inputs, so there is no chain to order.
2. **Packt, 34 workflows:** `analyze` finds two real chains:
   - `World_data_prep` writes `world_data.txt` and `Import_World_Information` reads it;
   - `Transforming and Profiling Places` writes `places.csv` and `Destination Examples` reads it.
   - It also finds 10 shared macros.
   - The first run also matched 9 "links" between workflows that only share a Snowflake DSN. Links are now matched by table, and a connection string never is. That run showed the DSN user name in the estate view and in the specs, so user names are now masked too, and env var names no longer include connection-string credentials (a short connection string used to put its password in the name; a test now checks every generated file).
3. **World chain converted together and run:**
   - the reader now depends on the writer (`deps`), and the writer ran first;
   - 73 of 73 steps materialize;
   - the `world_data.txt` it writes is byte-identical to the one the book ships (BOM, CRLF, 5,330 lines).
   - Getting there needed four fixes: the cross-workflow dependency, reading a `.sql` file as delimited text with no delimiter, writing a header-less file with no delimiter, and the registry whitespace collapse.
   - The second workflow had two more bugs, now fixed: Text To Columns split to rows, and Boost `\<\>` anchors. It has no saved output to compare with.
