# StreamSets expression language (EL): coverage, column-wise vs record-wise, and the component question

## How this was measured, and what was not

- Source of the function list: **the StreamSets documentation could not be fetched** (docs.streamsets.com returned HTTP 403 to automated requests; the public source repository was not reachable either). The "documented" column below is the author's recollection of the Data Collector function reference (string, math, time, record, pipeline, runtime, file, job, miscellaneous, field-mapper namespaces), not a re-read of the pages. Treat any function not seen in a fixture as "probably documented as listed"; check it before relying on it.
- Occurrence counts are exact, over the six fixtures in `tests/fixtures/sdc` (160 `${...}` bodies, 74 distinct). They include config properties that are never evaluated by the converter (for example the Databricks `str:unescapeJava('\n')` newline default).
- The rules in this file come from the **open-source Data Collector code** (Apache 2.0, the 3.x line) and the JSP 2.0 expression language it evaluates, read in December 2026, and are held by `tests/test_sdc_source_rules.py`. They were read, not run: no engine was started for them. An IBM 5.x/6.x release can differ.

## Correction to the premise of this task

The component-coverage audit says 13 of 37 stages are "blocked by EL". Re-measured: **they are not blocked by el.py.** Every EL expression inside those 13 stages (Expression Evaluator, Field Mapper, Stream Selector) already translates to Python, and those stages already run in the record graph. What the audit meant is that they cannot become a registry component, because components take DataFrame columns and the converter had no EL-to-DataFrame form. That form exists for the column-wise subset (`el.translate_polars`) and is now wired into `components_plan.stage_ops` (see "Wiring into the planner" below). It changes what the plan and `--dataframe-route` can emit; it still changes no emission on the six fixtures, because every fixture pipeline that holds one of the 13 stages also holds stages that only the record graph can run.

## Per function table

Status key: **T** translated and tested (record-wise `translate`); **T+V** also has a column-wise polars form (`translate_polars`); **D** deterministic and translatable, not done; **E** needs engine semantics (loud TODO carrying the original expression). "Fixture count" is occurrences.

| Function / form | Fixture count | Status | Notes |
|---|---|---|---|
| `record:value(path)` | 16 | T+V (top-level path only) | missing field is null record-wise; a missing DataFrame column raises, so the column must exist |
| `record:valueOrDefault`, `record:exists` | 0 | T | |
| `record:attribute(name)` | 19 | T | header attribute: record-wise only, no column |
| `record:attributeOrDefault` | 0 | T | |
| `record:eventType()` | 2 | T | |
| `record:fieldAttribute*`, `record:type`, `record:id` | 0 | E | field attributes, StreamSets type names, engine record ids have no representation. Loud TODO |
| `str:toUpper`, `str:toLower`, `str:trim` | 2 (toLower) | T+V | a null argument is `""`, so the result is `""`, never null. `trim` removes characters up to U+0020 only (a no-break space stays) |
| `str:length`, `str:isNullOrEmpty` | 0 | T+V | |
| `str:concat` | 14 | T+V | null treated as empty (matches `interp`) |
| `str:replace` (literal) | 5 | T+V | |
| `str:replaceAll` | 3 | T+V (literal pattern, replacement without `$`/`\`) | the replacement is Java's: `$1`, `${name}`, `\$`. Java vs Rust regex: lookaround, backreferences, possessive, `\p` refused column-wise |
| `str:contains`, `startsWith`, `endsWith`, `indexOf` | 0 | T (V for the first three) | |
| `str:matches` | 2 | T+V | whole-string match |
| `str:regExCapture` | 8 | T+V | the **first match anywhere** in the text (`Matcher.find`), and **null** when nothing matches. Not a whole-string match, unlike `str:matches` |
| `str:substring` | 3 | T+V (literal non-negative bounds) | positions past the end are cut to the text; a negative position, or an end before the start, is a record error |
| `str:truncate` | 0 | T | a negative length is a record error |
| `str:unescapeJava` | 7 | **T (new)** | commons-lang unescapeJava; null gives null |
| `str:substringBefore`, `substringAfter`, `lastIndexOf` | 0 | **T (new)** | commons-lang / Java String semantics |
| `str:split`, `str:splitKV` | 0 | E (refused) | separator semantics not verifiable |
| `str:urlEncode`, `str:urlDecode` | 0 | E (refused) | Java `URLEncoder` is not Python `quote_plus` |
| `math:abs`, `ceil`, `floor`, `round`, `max`, `min` | 0 | T; **not** V | null gives null. `ceil`, `floor` and `round` of a **whole number are a record error** (they take a double); `ceil` and `floor` give a double, `round` a whole number, half up. `max` and `min` need two numbers of one type. Text is a double when it has a `.`, else a whole number (`1e3` and ` 3` are errors) |
| `math:sqrt`, `pow`, `log`, `log10`, `exp` | 0 | **T (new)** | Java edge cases (NaN, -Infinity) |
| other `math:` (trig, `cbrt`, `hypot`, ...) | 0 | D | not done: no fixture or request |
| `time:now()` | 2 | T | per-record in StreamSets; not vectorizable (would change the value) |
| `time:createDateFromString*`, `extractStringFromDate`, `dateTimeToMilliseconds`, `millisecondsToDateTime`, `dateTimeZoneOffset` | 0 | T | empty or null text gives null; a wrong text is an error, except in `createDateFromStringTZ` (null). `SSS` writes milliseconds. Java date pattern to strptime is a subset (`_JAVA` table); AMBIGUOUS beyond it |
| `time:extractStringFromDateTZ`, `extractLongFromDate`, other `time:` | 0 | E / D | refused or not done |
| `YYYY()`, `MM()`, `DD()`, `hh()`, `mm()`, `ss()` | 2, 2, 2, 1, 0, 0 | T | datetime helpers of the Hive/HDFS path templates; UTC |
| `uuid()` | 1 | T | per-record; not vectorizable |
| `pipeline:id`, `title`, `name` | 6 (title) | T+V | values from `fx.PIPELINE` |
| `pipeline:version` | 0 | **T (new)** | needs `fx.PIPELINE['version']`, else a loud KeyError |
| `pipeline:user` | 0 | E | |
| `runtime:conf(name)` | 0 | T+V | env var `SDC_RUNTIME_CONF_<NAME>`; |
| `runtime:resourcesDirPath`, `loadResource`, `availableProcessors` | 0 | E | |
| `sdc:id()` | 3 | **T (new)** | env var `SDC_ID`, loud if unset |
| `sdc:hostname()` | 0 | **T (new)** | |
| `file:fileName`, `parentPath`, `pathElement`, `removeExtension` | 1 (pathElement) | T | null or empty gives null; a negative `pathElement` counts from the end, one outside the path gives null |
| `f:name`, `f:value`, `f:path`, `f:type`, `f:index`, `f:parentPath` | 2 name, 4 value | T; f:name and f:value in Field Mapper also T+V | `f:type` returns the Python type name, not the StreamSets type: AMBIGUOUS |
| `field:field()` | 2 | E (refused) | exists only in the Hive Metadata column-info context |
| `emptyMap()`, `emptyList()` | 0 | T | |
| runtime parameter reference (`${NAME}`) | ~101 | T (V as `pl.lit(C[...])`) | |
| time units `SECONDS`..`DAYS` | 25 | T | |
| `==`, `!=` (and `eq`, `ne`) | 7 | T; V for string/string and any-vs-non-numeric-literal | null equals only null. With a number on one side a text is read as a number, and a text that is not one is a record error; column-wise refuses numeric comparison of unknown types |
| `<` `>` `<=` `>=` | 2 | T; V | null on one side gives false, on both sides true for `<=` and `>=` |
| `&&` `\|\|` `!` (and `and`, `or`, `not`), `?:` | 0 | T; V for boolean operands | |
| `+` `-` `*` | 2 (+), 25 (* with units) | T; V (strict float cast, null as 0) | null and `""` are 0; a boolean or a text that is not a number is an error; a double when either side is a double or a text with `.`, `e` or `E`, else a whole number (record-wise). Column-wise gives doubles |
| `/` `%` (`div`, `mod`) | 0 | T; **not** V | `/` is always a double (by zero: Infinity or NaN); `%` takes the sign of the left side, and by a whole zero is an error |
| `empty` | 0 | T; V | |

"Needs engine semantics" proper, in the sense of values only the Data Collector holds: `sdc:id` (env-configurable here), `pipeline:user`, `runtime:*` host properties, record ids, field attributes, StreamSets type names. Everything else on the list is deterministic.

## Null and coercion policy

As in JSP EL, which Data Collector uses: a null (or missing field) passed to a text parameter is `""`, and in arithmetic it is 0. So `str:toUpper(null)` is `""`, `str:length(null)` is 0, `${null}` inside a longer text writes nothing, and a header attribute set to null is `""`. Never the text `None`. Functions that take a number object (`math:*`) and the `file:*` functions give null for null. `str:unescapeJava`, `substringBefore` and `substringAfter` keep null as null (not re-checked in this pass). Numbers become text as Java writes them (`1.0E10`, `true`): `runtime.java_text`. An expression that raises makes the record an error record; in a Stream Selector too, and lanes before the failing condition keep their copy. An Expression Evaluator sets its fields first, then its header attributes, which see the changed record.

Earlier versions of this file said the opposite for null text and called `str:regExCapture` a whole-string match "confirmed on 3.18.1". That confirmation was empty: one expression in the same parity case sent every record to error on both sides, so nothing was compared.

## What changed in the code

- `el.py`: added `sdc:id`, `sdc:hostname`, `pipeline:version`, `str:unescapeJava`, `str:substringBefore`, `str:substringAfter`, `str:lastIndexOf`, `math:sqrt/pow/log/log10/exp`; added `REFUSED` (functions that are known but refused with a TODO carrying the original expression); added `translate_polars` and `NotColumnwise` (column-wise form).
- `runtime.py` (`fx`): the new functions; **fixed** `math:round` (Java `Math.round` is half-up: 2.5 gives 3, Python's `round` gave 2); `math:abs/max/min` now coerce numeric strings (previously `abs("7")` raised).
- `tests/test_el_functions.py`: 57 tests; docstrings mark each AMBIGUOUS assumption.

## Column-wise vs record-wise: classification of the fixtures

Rule. **(a) column-wise**: the stage's effect on each record depends only on that record's field values (and run constants), so it can be a vectorized DataFrame op or registry component with no change to results. **(b) record-wise**: it depends on header attributes, event lanes, per-record routing or ordering, per-record side effects, or per-record error handling.

### Stages (37)

| Stage type | Count | Class | Why |
|---|---|---|---|
| Field Mapper (names: 2; values: 2) | 4 | (a) | rename by expression is computed once per column name; value expression is per cell |
| Expression Evaluator, field expressions only | 2 | (a) | |
| Expression Evaluator with a header attribute (reading `record:attribute` or writing one) | 4 | (b) | header attributes ride on the record, not in a column |
| Stream Selector | 3 | (b) | predicates read header attributes (`table`, `sdc.operation.type`, `sdc.event.type`); lanes route records |
| Field Remover | 2 | (a) | |
| Field Flattener | 2 | (a) | |
| Databricks Delta Lake destination | 3 | (a) | sink of a table |
| JDBC Producer | 2 | (a) | with the "drop unmatched fields" difference already listed |
| Trash (Null) | 1 | (a) | |
| Salesforce origin (bounded query) | 1 | (a) | |
| Amazon S3 origin | 2 | (b) | per-object order, offsets, `finished-file` events |
| Table JDBC origin | 2 | (b) | per-table offsets, `no-more-data` events |
| JDBC Query executor | 2 | (b) | one query per event record |
| Pipeline Finisher | 1 | (b) | event driven |
| Groovy evaluator | 1 | (b) | record-level script |
| Hive Metadata, HDFS, Hive Metastore, Hive Query | 4 | (b) | schema-drift records and event lanes |
| MySQL binlog origin | 1 | (b) | unbounded stream |
| **Total** | **37** | **(a) 17, (b) 20** | |

### EL uses inside the 13 expression stages (25 expressions)

| Use | Count | Class | Vectorized form emitted by `translate_polars` |
|---|---|---|---|
| Expression field expression | 11 | (a) 9, (b) 2 | yes for the 9 (substring, regExCapture with a parameter-built regex, concat, constant); the 2 read `record:attribute('Name')` |
| Expression header attribute | 4 | (b) | no |
| Field Mapper name mapping | 2 | (a) | evaluated per column name with the scalar translator (no DataFrame needed) |
| Field Mapper value mapping and condition | 2 + 2 | (a) | yes (`str:matches(f:value(), ...)`, `0.0 + f:value()`) |
| Stream Selector lane predicate | 4 | (b) | no (header attributes) |

Totals: of 25 EL uses in the blocked stages, **15 column-wise** (13 vectorized by `translate_polars`, plus the 2 name mappings that need no vectorization) and **10 record-wise**.

## Results on the fixtures

- (Earlier pass.) Re-ran the converter on the six fixtures after the changes: the generated project differs only in `runtime.py` (the new functions). `migration_manifest.json`, `MIGRATION.md` and all stage emissions are byte-identical, so `regression-snapshot.json` and `component-coverage.md` numbers are **deliberately unchanged**: 0 of the 13 "blocked" stages changed emission, because (1) they were never blocked in the record graph and (2) the vectorized translator is not yet connected to the emitter that would turn them into a `polars_pipeline`/component.
- Fixture EL that did not translate before: `sdc:id` (3, now translated), `str:unescapeJava` (7, now translated), `field:field` (2, refused deliberately: Hive Metadata context, in stubbed stages). None of them sat in a stage that ran.
- Even if wired, a vectorized route can take at most the 6 stages classed (a) among the 13 (4 Field Mappers, 2 Expression Evaluators), and only when the whole pipeline is a DataFrame pipeline; every fixture pipeline also contains (b) stages (origins with events, selectors, executors), which is why no pipeline qualifies today.
- Tests: 178 passed, 3 failed (the 3 pre-existing registry-import failures), 41 skipped.

## Wiring into the planner (this pass)

- `components_plan.stage_ops(stage, consts, attrs)`: Expression Evaluator becomes `with_columns` ops carrying `python_expressions` (polars source, `pl` only in scope: runtime parameters are inlined as literals and anything needing `fx` is refused, because the component evaluates with no builtins). Each field expression is its own op so a later expression sees an earlier one, then the header attributes, which see the changed record, as in the record graph. On `NotColumnwise` the stage keeps today's behavior (no op, a gap with the reason and the original expression).
- Header attributes are carried as ordinary string columns `__attr_<name>`, but only when the writer is in the same DataFrame segment and the expression is string-typed (a numeric or boolean value would need Java's string form). Reading `record:attribute('x')` maps only when an earlier mapped stage wrote `x`; origin and event attributes (`Name`, `sdc.operation.type`, `sdc.event.type`) are not columns, so those stages stay record-wise. Sinks need no component change: the planner appends an explicit `drop` of the `__attr_*` names before the sink (`drop` takes a column list; read in `polars_pipeline/component.py`). `select` (Field Remover KEEP) gets the carried attribute names added, and an all-fields Dedup is refused while attributes ride (the attribute columns would count as fields).
- Stream Selector maps to a `route` op only when every lane predicate translates to a boolean column expression. Each lane condition is computed as a boolean column `__lane_<i>` (python_expressions; still needed because `route` predicates are polars-SQL), and the route predicates are those plain columns. Since 0.10.206 the default lane is `NOT COALESCE((p), FALSE)` per lane, so a NULL predicate lands in the default lane, as in the record graph (RUN: `test_selector_null_predicate_goes_to_default_lane_without_a_fill_null_workaround`); the `.fill_null(False)` the converter used to add is removed. A row matching several lanes goes to each (same as the record graph; differential test). Selector ops are planned only: `sdc_frame` refuses fan-out, so no Selector is emitted.
- Field Mapper (0.10.206, RUN): FIELD_NAMES maps to `rename.name_expression` (an EL string of `f:name()`: toLower, toUpper, trim, concat, replace; `name` is bound per column); FIELD_VALUES maps to `with_columns.bulk_python_expressions` over `pl.col(pl.String)` only with the condition `f:type() == 'STRING'` and a string-valued expression (every string column keeps its name). Kept record-wise, with the reason in the plan: a condition that selects fields by name or value (a value-dependent condition gives one column values of two types, so the fixtures' `str:matches(f:value(), ...)` then `0.0 + f:value()` mappers stay), an aggregation expression, FIELD_PATHS, and any Field Mapper while header attributes ride as `__attr_*` columns (they would be renamed or mapped too).
- Expression Evaluators with stage preconditions or required fields stay record-wise (record filtering has no op); that is what keeps both AWS `ExpressionEvaluator_02` (event-type preconditions) out.

### Result on the fixtures (13 stages)

| Stage | Maps to ops? | Why not |
|---|---|---|
| AWS (x2 pipelines) `FieldMapper_01`, `FieldMapper_02`/`_03` (4 total) | no | every-column op does not exist |
| `ExpressionEvaluator_01` (x2) | no | reads `record:attribute('Name')`, an origin attribute |
| `ExpressionEvaluator_02` (x2) | no | event-type and record-count preconditions (record filtering) |
| `StreamSelector_01` (x3) | no | predicates read origin/event attributes (`table` is derived from `Name`; `sdc.operation.type`; `sdc.event.type`) |
| `ExpressionEvaluator_03`, `_04` (AWS Marketplace Data) | **yes** (2 of 13) | constant header attribute; `_04` also three `str:substring` field expressions |

**2 of the 13 now map to ops; 0 of the 13 emit a component**: both live in a pipeline with an S3 origin, event lanes, a JDBC executor, a Groovy evaluator and a JDBC destination. `--dataframe-route` still refuses all six fixtures (event lanes/branching, or an origin with expressions). `regression-snapshot.json` is unchanged (it records classification, stubs and shapes, none of which moved); `MIGRATION.md` and `migration_manifest.json` change only in the advisory "registry components cover part of this pipeline" text (new gap reasons, and `ops [...]` for the AWS pipeline). Generated Python and `defs.yaml` files are byte-identical.

Evidence that the mapped form runs: `tests/test_dataframe_wiring.py` runs the ops through the installed `polars_pipeline._apply_op` and compares with `runtime.expression` / `runtime.selector` on sample rows (field values, header attributes, evaluation order, null and multi-lane Selector semantics), plus one end-to-end `--dataframe-route` materialization (Expression Evaluator with a header attribute, KEEP remover, Local FS JSON sink; the attribute column is dropped). Run against registry 0.10.200 (reg200 interpreter, polars 2.2.0); the tests skip on 0.10.186 (no `python_expressions`, no `route`, no inline source). NaN is not covered: polars (and its SQL) treats `NaN > 1` as true where Python says false; the Selector's translated comparisons use polars `>` on a Float64 cast, so a NaN would differ. Not checked against a Data Collector.

## Pandas

There is **no pandas translation** in `el.py` (only `translate` and `translate_polars`). `pandas_pipeline` has `with_columns.python_expressions` (pd and df in scope, vectorized) but, read in 0.10.200, no `route` op, so a pandas form could cover Expression Evaluators only, not Stream Selectors. It is not worth adding: `polars_pipeline` already takes everything `translate_polars` emits, and a pandas twin would double the translator (and its AMBIGUOUS null/NaN rules) for the half of the cases that pandas can express.

## Is a registry component for EL warranted?

Counts from above: 17 of 37 stages (46%) are column-wise, 20 (54%) record-wise; inside the expression stages 15 of 25 EL uses are column-wise. But **in none of the six pipelines are all stages column-wise**, and the column-wise stages sit between record-wise origins and event consumers. A DataFrame component covers a pipeline only if every stage is column-wise or the (b) stages stay outside it, so the marginal value of components is concentrated in the middle segment of a pipeline (field expressions, renames, removals, flattening, sinks).

Decision:

1. **Keep EL translation in the converter** for the record graph (the translation already exists and is tested), and **use `translate_polars` to emit a vectorized step** for the (a) subset: the translated column expressions are plain polars and can run inside an existing `polars_pipeline` `with_columns`/`filter`/`rename` step, so no EL interpreter is needed at run time. Done in this pass for Expression Evaluator and Stream Selector (see "Wiring into the planner"); Field Mapper has no op.
2. **A registry `el_expression` component is not warranted for the column-wise 46%**: it would re-implement a translator per component (components share no helpers) to do what polars expressions already do. Evidence: 13 of 15 column-wise EL uses in the fixtures are covered by `str:`, `math:`, concat/constant and comparison forms that map one-to-one onto polars.
3. **A record-stream component is the only thing that would close the (b) 54%, and the fixtures do not justify asking for a general one.** Of the 20 record-wise stages, 12 (origins, executors, finisher, Hive) are not expression problems at all; the expression-related (b) stages are the 4 Expression Evaluators with header attributes and the 3 Stream Selectors (7 stages), all driven by header attributes and event type. That is a header-attribute model, not an EL model.

Asks for the components session: see `component-wishlist-open.md`. An earlier version of this file asked for a `route` step, an `expr` field on `with_columns`, and a reserved-column convention for header attributes. **Those were wrong**: `polars_pipeline` 0.10.200 already has `route` (`routes: [{name, predicate}]`, `default:`) and `with_columns.python_expressions` (and `expressions` for polars-SQL), and `__attr_<name>` columns need no component change because an explicit `drop` op before the sink removes them. What is still missing is verified there (an every-column op for Field Mapper; null-safe default lane in `route`). No EL evaluator component is recommended.

Evidence limit: six public sample pipelines. The 27 public and 14 trial exports described in `corpus-results.md` are not in this repository and were not re-counted, so the (a)/(b) split is a sample, not an estate figure.

## Open verification (needs a Data Collector)

The rules above were read in the source, not run. Worth one run on the customer's version:

1. Null text arguments, `str:regExCapture` without a match, and `math:round` of a whole number (`tests/test_sdc_parity.py` has cases for the first two groups; its text-arithmetic expression is now a case of its own).
2. `f:type()`: the converter gives the Python type name, not the StreamSets type.
