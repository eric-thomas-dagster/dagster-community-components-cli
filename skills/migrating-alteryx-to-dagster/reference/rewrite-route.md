# The rewrite route: gates, measured evidence, limits

The second route of the skill (`SKILL.md`, "Two routes"): `analyze` writes a facts-only spec per workflow, `prompt` writes the
instructions, Claude (or a person) writes the Dagster code from scratch with `dagster-expert` and `dagster-community-components`,
`accept` runs the gates, `equivalence` compares the result with the converter's. The converter stays the default and the fallback.
This file says what was measured. **Nothing here shows the rewrite route is better than the converter**; where they differ, the
differences are listed.

## Files

Aligned with the Airflow and RunMyJobs skills' rewrite routes: per workflow `rewrite/<unit>.spec.md` and `.spec.json`, a
`<unit>.prompt.md`, the gate results in `<unit>.gates.json` (with `route: rewrite`), the comparison in `<unit>.equivalence.json`;
for the estate `ESTATE.md` / `ESTATE.json` (a file one workflow writes and another reads, macros several call) and
`ESTATE.prompt.md`. Differences: the unit is a workflow; the header lines name Alteryx tool ids; the gates run the unit on sample
inputs instead of comparing command texts (Alteryx tools carry configuration, not commands); there is no migration manifest in this
skill, so the gate file is the record.

The spec takes each tool's configuration from the workflow file through the converter's redaction (`PWD=***`, `__EncPwd__`), and
connection strings appear only as the environment variable names the converter uses. Configurations over 4,000 characters are
truncated, and the spec says so.

## The gates (`accept`)

| Gate | What it checks | Notes |
|---|---|---|
| `definitions_load` | `dg check defs` in the project | fails when `dg` is not next to the project's Python or on PATH |
| `completeness` | every computing tool of the spec has a header line (`<id> (<type>): replaced by / folded into / merged into / dropped: <reason>`) | read from the docstrings of the unit's modules |
| `matches_spec` | every asset named in the header exists (or a sensor); every earlier-to-later pair of the graph is kept (the later asset depends, directly or not, on the earlier one, or both are the same asset); no output tool and no result tool (a tool nothing reads: what a Browse shows) is dropped | pairs touching a dropped tool or a sensor are counted and not compared |
| `no_stub_left` | no `ALTERYX-CAVEAT` and no `NotImplementedError` in the unit's files | |
| `no_secret_values` | credential-looking literals, `__EncPwd`, URLs with credentials | pattern scan, not a proof |
| `materializes` | every asset named in the header materializes in process, on a copy of `--data-dir` with `ALTERYX_DATA_DIR` pointing at it | without `--data-dir` the gate fails: sample inputs are part of the intake |
| `matches_saved_answer` | each saved answer in the spec (a Text Input nothing but a Browse reads: the expected result typed into the workflow, as in Weekly Challenge solutions and many hand-checked workflows) equals some asset of the rewrite other than the one the Text Input itself became: its fields (case ignored), same rows as a multiset, values normalised | `not run` when the workflow holds none |
| `outputs_match_alteryx` | each output file the rewrite writes equals the file Alteryx wrote (`--expected`), by file name: same fields, same rows as a multiset, values normalised (Null = "", numbers to 9 digits, midnight datetimes as dates) | the only gate that may say `not run`; the acceptance line then says behaviour was not compared with Alteryx |

The materialization runs through `rewrite/runner.py` with the project's own Python (`--python`), so the gates see the project as it
would run, not the skill's environment. Passing the gates means the structure, order and accounting match the workflow and the unit
runs on the samples; with `--expected`, that its output files match Alteryx's. Without `--expected` it does not mean the results
match Alteryx: run both side by side before cutover.

`equivalence` runs the converter's project (the unit's group) and the rewrite on separate copies of the same inputs and compares
every output file and every tool the rewrite `replaced by` one asset against the converter's asset for the same tool. A tool the
converter stubs is listed as `not compared` with what the rewrite made of it. The converter's result is not Alteryx's either; a
difference says which side to check, against the spec or against Alteryx's files.

## Sample: what was run

Stated plainly: **three workflows**, rewritten in this session by Claude following each generated prompt; one author, one attempt each,
no variance estimate.

| Workflow | Converter | Rewrite gates | Rewrite vs Alteryx | Equivalence with the converter |
|---|---|---|---|---|
| WeeklyChallenge213 (public corpus; Optimization tool, integer programme) | 6 of 7 tools converted; the Optimization tool is unsupported (a loud stub) | first accepted (6 of 6 gates then in place); **not accepted** once `matches_saved_answer` was added: 6 gates pass, `matches_saved_answer` fails; `outputs_match_alteryx` not run (the workflow writes no file) | objective value 417, equal to the answer saved in the workflow (tool 44). The solution differs on a tie: two optimal solutions buy 417 flowers; the rewrite (SciPy `milp`, HiGHS) buys 57 White Daisies and 40 Red Roses ($949.05), Alteryx's glpk 57 Red Roses and 40 White Daisies ($949.90). The new gate reports exactly that. No tie-break rule reproduces glpk's choice from the workflow's facts, so the rewrite stays not accepted and the difference is for a person to accept or not | 4 tools equal (three Text Inputs and the constraint matrix); the Optimization tool not compared (the converter stubs it) |
| Weekly Challenge 30 (WillHolbrook corpus; Pearson Correlation, Summarize "Average - Ignore 0's", Cross Tab, Join; 17 tools, 4 saved answers) | 16 of 17 tools converted; Pearson Correlation unsupported (a loud stub) | **accepted**: all 7 gates that ran pass, first attempt; `matches_saved_answer` passes on all 4 answers (one by position: the author retyped `AvgNo0_Age` as `Avg_Age`); 7 of 7 assets materialize; about 2 minutes for the gate run | all 4 saved answers equal, including the correlation -0.0180529 the converter cannot produce. Finding: that value is the correlation with Null counted as 0 (dropping Nulls gives -0.0337); recorded in `semantics.md` | 5 tools equal (Text Input, Cross Tab, both Samples, the final Sort); the Pearson Correlation not compared (the converter stubs it) |
| prior-art `sample_workflow` (tests/fixtures; Text Input, Filter, Formula, Summarize, CSV output) | fully converted | accepted in the test suite, `outputs_match_alteryx` against the hand-worked expected file passes | equal (North 55.0/10, South 218.5/22) | not run in the tests |

The test suite also checks that the gates reject a broken rewrite of the sample: a missing header line (`completeness`), an output
that no longer depends on its upstream (`matches_spec`), a stub left in (`no_stub_left`), and a run that fails (`materializes`).

Found while writing the WC213 rewrite, now in `component-wishlist-open.md`: the registry's `optimization` component (live) cannot
hold the problem. It always calls `linprog` (integer variables are ignored although `method: milp` is documented) and reads the
right-hand side from a per-variable column, which has the wrong shape whenever the number of constraints differs from the number of
variables. The rewrite used SciPy directly and says why in its header. Fixed in the registry by templates #241 (next release, 0.10.234):
`method: milp` calls `scipy.optimize.milp` with `variable_type_column`, constraints come from a second upstream (`constraints_asset_key`),
and `objective_value_column` returns the objective; see `component-wishlist.md` row 34.

## Cost, measured and not measured

Measured: the WC213 spec is 12 KB and its prompt 20 KB (about 5,000 tokens at 4 characters per token, an estimate). The prompt grows
with the workflow (each tool's configuration is in it): a 50-tool workflow would be several times that. Each `accept` run took about
30 to 60 seconds (`dg check defs` and the in-process run). Not measured: the output tokens and iterations per workflow.

## Not run

The estate prompt was followed as far as the converter goes (`docs/corpus.md`, "Estate trial"): `analyze` over WC302-305 and the 34 Packt workflows, then the Packt world-data chain converted together and run, with the reader depending on the writer and the hand-off file byte-identical to the book's. A *rewrite* of an estate was not run. Also not run: the rewrite of a workflow with an Output tool and files Alteryx wrote (`--expected` against a
real Alteryx run); a batch or iterative macro, a predictive tool, an In-DB chain or a reporting workflow rewritten; a second author;
repeat runs for variance; `create-dagster` scaffolding (the trial project reused the converter's project layout).
