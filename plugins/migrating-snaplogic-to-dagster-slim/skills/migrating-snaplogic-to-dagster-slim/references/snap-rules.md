# Snap rules

The exact behaviour to write for each snap, as the full edition's converter and runtime implement it and test it. These are the rules where SnapLogic's documentation or a public export settled the question; where it did not, the rule is marked *assumed* and goes in the decision record as `assumed: <rule>`. A setting holding an expression where a rule needs a literal (a count, a size, a path, a codec) makes the snap a loud stub. "Stub" below means: raise `SnapLogicCaveat("<snap>: <setting> is not converted")` and list it.

## Contents

- [Defaults](#defaults)
- [Parsers and formatters](#parsers-and-formatters)
- [Flow and shaping](#flow-and-shaping)
- [Pass-through and empty results](#pass-through-and-empty-results)
- [HTTP output](#http-output)
- [HTTP pagination](#http-pagination)
- [Catalog extras](#catalog-extras)

## Defaults

When the setting is absent from the export:

| Snap | Defaults |
|---|---|
| CSV Parser | `delimiter` `,`, `quoteCharacter` `"`, `containsHeader` true, `skipLines` 0, `ignoreEmptyData` true |
| CSV Formatter | `delimiter` `,`, `quoteCharacter` `"`, `quoteMode` `ALL`, `writeHeader` true, `newlineCharacter` LF |
| JSON Parser / JSON Generator | `arrayElementsAsDocuments` true; Generator `passThroughProp` true |
| JSON Formatter | `contentPath` `$`, `formatSingleDocument` false, `jsonLines` false, `prettyPrint` false |
| Mapper / Filter / Conditional / JSON Splitter | `passThrough` false, `nullSafeAccess` false |
| Router | `firstMatch` false (documented): every matching route gets the document |
| Head, Tail | `numberOfDocs` / `numOfDocs` 1, `offset` 0 |
| Sequence | initial value 1, step 1, number of documents 1 |
| JSON / Excel Formatter | `ignoreEmptyStream` false: an empty stream still writes a file |
| File Writer, `writeEmptyFile` | false: zero bytes are not written, so a CSV with no documents gives no file |
| Sort | `sortOrder` ascending; `sortOrderInd` `global` = the snap's `sortOrder`; `nullGreater` false |
| Group By Fields | `targetField` `group` |
| Group By N (`transform-groupbyn`) | `groupSize` 0 (all), `minGroupSize` 1, `targetField` `group` |
| Group By N (`grouper`) | `group_size` 10 (0 = all), `target_field` `group` |
| Multi Join | `joinType` Inner |
| Structural Transform | `passThrough` `None - new map` |
| Gate | `outputDocContent` `All input documents`, `ignoreEmptyStream` false |
| Binary to Document / Document to Binary | codec `ENCODE_BASE64` (documented); an export normally holds it |
| Directory Browser | `Filter` `*`, `ignoreEmptyResult` true |
| File Writer | `fileAction` `OVERWRITE`, `createDir` false |
| Excel Parser | sheet 0, `containsHeaderProp` true, `headerRowProp` 1 |
| Pipeline Loop | `iterationLimit` 10 |
| REST Get / Post | `timeout` 900 s |
| Salesforce Create | Bulk API |

## Parsers and formatters

- **CSV Parser.** Decode `utf-8-sig`. Drop `skipLines` rows, then the header row names the columns; without a header the `columnList` names them (none: stub). A short row fills the missing cells with `None`; cells past the last name are dropped (documented: with `errorPolicy` `Both` or the larger-than-header policy the row also goes to the error view, so a linked error view gets it; with an unlinked one and error behaviour `fail`, raise); a row whose cells are all blank is skipped. `preserveSurroundingSpaces` false (the default) strips spaces around **unquoted** values (documented); Python's `csv` cannot tell them apart, `sl_docs.csv_parse` does. `escapeChar` (exports hold `\`) puts the next character in as it is: not applied by the helper, so when the data has that character, handle it or stub. Every value is a string. `ignoreEmptyData: false`: stub.
- **CSV Formatter.** No documents: with `ignoreEmptyStream` false (the default) the writer gets a zero-byte binary, and writes the file only when its `writeEmptyFile` is on (*assumed* from the two settings' documentation); otherwise there is no new file and an old one stays. Every row ends with a newline, the last one too. Header = the first document's keys in order; later documents' extra keys are dropped and missing ones written empty. `None` -> empty; booleans `true` / `false`; **a number keeps the decimals it came with** (`62.0` from an API is written `62.0`, seen in SnapLogic's output), so parse JSON with `sl_docs.json_load`; the text of a number the pipeline calculated was not compared: declare; objects and lists -> JSON text. LF line ends, UTF-8 without BOM. `useDefinedHeader`, `writeBOM`, a non-LF newline, `quoteMode` other than ALL / MINIMAL: stub.
- **JSON Parser.** Decode `utf-8-sig`; a top-level array gives one document per element when `arrayElementsAsDocuments`, otherwise one document. `jsonFilterPath`, `jsonLines`: stub.
- **JSON Formatter.** No documents: `ignoreEmptyStream` false (the default) writes `[]`; true writes nothing (documented). Default: one binary holding the JSON array of all documents, compact, with no newline at the end: `json.dumps(docs, separators=(",", ":"), ensure_ascii=False)` (byte-identical to SnapLogic's own files). `formatSingleDocument`: one binary per document. `jsonLines`: one binary, one compact document per line (`prettyPrint` ignored). `prettyPrint`: indent 2 with a space on **both** sides of the colon and no newline at the end (seen in SnapLogic's output): `json.dumps(docs, indent=2, separators=(",", " : "), ensure_ascii=False)`. Nested arrays, empty objects and `jsonLines` were not compared: declare `json framing`. `header` rows set binary headers, not content; a row with an empty expression or target is ignored. `contentPath` other than `$`: write the value at that path instead of the whole document.
- **JSON Generator.** First drop the Velocity comments: lines that start with `##` (new snaps are created with a few of them). The rest parsed as JSON: a list with `arrayElementsAsDocuments` is one document per element, anything else one document. With an input view: the same documents once per input document, with the input under `original` when `passThroughProp` is true (documented). Content with real Velocity references (`$name`, `${...}`, `#if`, `#foreach`): `$name` alone is replaced by that field or parameter; anything more: stub.
- **Binary to Document.** `NONE` -> `{"content": <UTF-8 text>}`; `ENCODE_BASE64` -> `{"content": <base64 text>}`; `DECODE_BASE64` -> `{"content": <the binary base64-decoded, as text>}`; `BYTE_ARRAY` -> `{"content": <bytes>}`; `DOCUMENT` -> the parsed JSON. Binary headers are documented to appear under `original`; an expression that reads one (`$['content-location']`): carry that value yourself. Other codecs: stub.
- **Document to Binary.** `DOCUMENT` -> the document as JSON (SnapLogic's own encoding not compared: declare); `NONE` -> `$content` as is; `DECODE_BASE64` -> `$content` base64-decoded; `ENCODE_BASE64` -> `$content` base64-encoded; no `$content`: raise. `binaryHeaderProps` stay with the binary (only an HTTP response uses them). Other codecs: stub.
- **Excel Parser.** `openpyxl`; sheet by `sheetNameProp`, else `sheetIndexOrNameProp`; header row `headerRowProp`; `startRowProp` / `endRowProp`. Values keep their cell types (dates as ISO strings), formulas give their cached value, empty rows are skipped; `cellFormatting: Formatted` display strings are not reproduced (declare). `columnNamesProp`: stub.
- **Excel Formatter.** One sheet, named `sheetNameProp` or `Sheet0`; header row unless `writeHeaderProp` is false; columns = the first document's keys (`includeAllColumns` not applied), objects and lists as JSON; `convertNumericString` turns numeric text into number cells, other text (dates too, unless they are date values and `translateDateTimeTypes` is on) stays text. No documents: a workbook with an empty sheet and no header row (seen in SnapLogic's output) unless `ignoreEmptyStream`. `convertFormulas`: stub.
- **XML Parser.** An element becomes an object: attributes under `@name`, text under `$` when the element also has attributes or children, a text-only element its string, repeated children a list. `SplitterExpression`: a name matches the element anywhere, a `/path` from the root; one document per match, keyed by its name. Every value is a string (`schema`, `validate`, `matchDataTypes` not applied: declare). `namespaceContext`: stub.
- **XML Formatter.** One XML document per input document; its single top-level key is the root element (or the `root` setting wraps it); `@name` keys become attributes, `$` text, lists repeated elements. Schema, canonical and strict-XSD output: not applied.

## Flow and shaping

- **Mapper.** Per document: `copy.deepcopy(doc)` with `passThrough`, else `{}`; then each `mappingTable` row in order sets its target. Targets `$a.b`, `$.a.b`, `$['k']`, `a.b`: a target field written as an expression (`expression: true`) is a computed target name; when it is a plain path such as `$author` read it as that path and declare it. **Target `$`**: the value (an object) becomes the whole document, over whatever earlier rows set; later rows add to it (*assumed* from how exports use it: `$original` -> `$`, `$a.merge($b)` -> `$`). Target `$content.*`: every field of the value goes under `content` (*assumed*). **An empty target path deletes the field its expression names**; it needs pass-through (documented). `mappingRoot` `$items[*]`: the rows run against, and write to, each element of that list, the rest of the document kept only with `passThrough`. Array-index targets and other wildcards: stub. A row with no expression and no target is skipped. A non-expression constant is written as the literal string even when it reads `12` or `true` (*assumed*). No input view: runs once on `{}` (*assumed*).
- **Filter.** Keep documents where `sl.b(<expr>)`; `filterExpression` absent or empty: stub.
- **Router.** A route writes to the output view whose **label** is its `outputViewName` (not `output<i>`). `firstMatch` true: first matching route only; false: every matching route, each view with its own copy. A route with an empty expression is false; when **no** route has an expression the documents are spread evenly over the output views (documented), which splits the work and not the data: treat the branches as one stream when they do the same thing, otherwise stub. A document no route matches: raise unless every such document is clearly meant to be dropped (a pair of tests on one value, with no `true` route), and say so (*assumed*: ask the owner).
- **Copy** deep-copies the documents to every output view. **Union** concatenates in link order (order across inputs undocumented: compare as a multiset).
- **Sort.** Stable, keys applied last to first. `sortOrderInd` `global` means the snap's own `sortOrder`. Per key, a null or missing value sorts first in ascending order and last in descending; `nullGreater` swaps that. Values of different types under one key: raise.
- **Aggregate.** Groups keyed by the group-by values compared as JSON (so `1` and `"1"` are different groups), in first-seen order. Output document: each group field under its `fieldName`, then each `resultField`. `COUNT` counts non-null values; `COUNT_DISTINCT` distinct non-null values; `FIRST` / `LAST` the first / last value, null included; `CONCAT` / `UNIQUE_CONCAT` the non-null values as text joined with `,` (*assumed*); `SUM` / `AVG` / `MIN` / `MAX` skip nulls and read numeric strings as numbers (a boolean, object or non-numeric string raises); `SUM` of nothing is 0, `AVG` / `MIN` / `MAX` of nothing null; `integerMode` makes `SUM` an integer. No group-by fields and no documents: one document with the results over nothing (*assumed*). Not compared: declare `aggregate order`.
- **Group By Fields.** One document per distinct key, first-seen: `{"groupBy": {<last path segment>: value, ...}, <targetField>: [documents]}`.
- **Group By N.** `transform-groupbyn`: chunks of `groupSize` (0 = one chunk of all) as `{<targetField>: [documents]}`; a last chunk smaller than `minGroupSize` is dropped (documented). `grouper`: chunks of `group_size` at `target_field`, the last partial chunk kept (documented). Flush timeouts and memory settings mean nothing in a batch run.
- **Multi Join.** The left input is `input0`; each right input, named in `joinPaths.rightInputView` by its view **label**, is joined in turn (labels missing from the export: match them to the other inputs in order and declare it). Key values compared as JSON; a missing field reads as null, so it matches null and missing. **A clash is not overwritten**: left fields keep their names, and a right field whose name the left document already has becomes `<input view label>_<name>`, such as `input1_id` (documented, and seen in SnapLogic's output). The join keys clash too when they share a name. Order: left order, matches in right order (*assumed*: with `sortedStreams` `Unsorted` SnapLogic sorts both inputs by the key first, so its output is in key order; sort when a writer's order matters). `sortedStreams` `Ascending` / `Descending` on inputs that are **not** sorted gives wrong matches in SnapLogic: report it, and expect parity to differ. Inner: matched pairs; Left outer: plus unmatched left documents; Outer: plus unmatched right documents at the end; Merge: join paths are ignored (often empty), document *i* of each input is merged, and when one input is longer its extra documents pass alone (*assumed*; checked against one pipeline with a known result). Both paths the same constant (`=1` and `=1`): every pair matches, a cross join. `noMatchData`, other join paths that are not plain paths: stub.
- **JSON Splitter.** Path forms `$.a[*]`, `$a[*]`, `jsonPath($, "a[*]")` name the list at `a`. Each element (an object) becomes a document; each `includePaths` row copies that parent value in under its last segment. A missing list is skipped with `nullSafeAccess`, otherwise raises. `includeParents`: the scalar fields of every object from the root to the list are copied in, the element winning a clash (only the root case is documented: *assumed* for nested). A path `outer[*].inner` splits each outer element's inner list (an inner object gives one document, an inner scalar raises: *assumed*). An element that is not an object (text, number) gives `{"splitValue": <element>}` (seen in SnapLogic's output). `excludeList` true leaves the split list out of what `includeParents` / `includePaths` copy (a list is never a scalar, so with only `includeParents` it changes nothing). `showNullValues` off (the default): an include path whose value is null is left out (documented). An include path wins over an element's key of the same name (documented). A path with no `[*]` (`$catalog.book`) names the list the same way. JSONPath filters `[?(...)]`: stub.
- **Structural Transform.** Rows `move` / `copy` between plain paths (a missing source is skipped). `passThrough` starting `None`: a new document with only what the rows set; otherwise the input is kept and a `move` removes its source. A `move` to `$` makes that value the whole document. Other operations: stub.
- **Conditional.** The input document is kept. Rows are tried in order: without `evaluateAll` it stops at the **first true row, for all targets**; with it every true row writes its `returnValue` to its `targetPath`. When **no** row is true, `defaultValue` is written to `defaultValuePath` (documented).
- **Gate.** After every input completes: one document `{<input view label>: [documents], ...}`; with `ignoreEmptyStream` and every input empty, nothing. The two "Document count and ..." modes: field names not documented, so stub when a later snap reads the Gate's fields; when it only starts something afterwards, order is all that matters.
- **Head.** `docs[offset:offset + numberOfDocs]`. **Tail.** The last `numOfDocs` documents; an `offset` other than 0: stub. **Sequence.** Numbers from the initial value by the step, one per input document (or the set number with no input); the output field name is not documented: ask, or read it from the next snap's expressions. **Exit.** Raise `KeyErrorMsg` plus the count when more than `KeyThresholdLimit` documents arrive; outputs nothing. **Document consumer.** Outputs nothing.
- **Data Validator.** `Required`: the path exists (its constraint value is ignored: documented); null counts as missing (*assumed*). The others are checked only when the value is present: `Type` (`string`, `boolean`, `array`, `object`, `number` (a boolean is not a number), `integer`, `null`; `any` always passes; `date`, `time`, `date-time`, `local-date-time`: declare), `Pattern` (a regular expression), `Minimum` / `Maximum` (numbers), `MinLength` / `MaxLength` (text length). A `jsonPath(...)` source with `[*]`: `Type array` applies to the list of matches, `[0]` picks the first; anything else on several matches: stub. An invalid document becomes `{"error": "Data validation failed", "reason": "<each failure joined by '; '>", "original": doc}` on the error view (fields not compared with SnapLogic's: declare). Other constraint kinds, or a path that is not plain: stub.

## Pass-through and empty results

Salesforce Read and SOQL, and every database Select (documented): with `passThrough`, each result row gets the input document under `original`. With no result rows: `ignoreEmptyResult` true writes nothing; false writes `{"original": <input>}` with pass-through, or one empty document `{}` without. A Select with no input view has no document to pass through: `{}` as well, so a Filter after it that reads a field fails on an empty table; say so.

## HTTP output

- **HTTP Client, `extractEntity` false**: `{"entity": <parsed body, decimals kept: sl_docs.json_load(res.body)>, "statusCode": ..., "original": <input>}`; later snaps read `$entity...` (matches SnapLogic's output for a real pipeline; the other field names are not documented).
- **HTTP Client, `extractEntity` true** (the documented default): the body itself is the output, one document per element when it is a list, with no `entity` wrapper. A later snap that still reads `$entity` then gets nothing or fails: that pipeline is broken in SnapLogic (one public pipeline of this shape wrote empty files). Say so in the report and ask; do not add the wrapper silently.
- Setting absent (older exports): decide by what the next snap reads (`$entity...` = wrapper) and declare it.
- With no input document the call runs once.

## HTTP pagination

HTTP Client (`pagination.hasNext`, `pagination.nextUrl`, `pagination.maxPage`, `pagination.reuseParamsForPagination`) and REST Get (`hasNext`, `nextUrl`):

- No Has next: one page (documented).
- After each page, evaluate Has next on the page's output document: `false` or `null` stops (documented); any other non-boolean raises. True with an empty or non-string Next URL raises.
- The next request goes to Next URL, with the query parameters only when `reuseParamsForPagination` is set.
- One output document per page, each with its own status code. A non-2xx page is the last document (or raises, with `errorRespToErrorview` on, and always on REST Get); Has next true on a non-2xx page raises rather than paging past it.
- Cap at `maxPage`; with none, raise after 1000 pages instead of looping forever.
- When Has next and Next URL are both `$entity.<dotted path>`, the request has no entity and parameters are not reused, `paginate(method, uri, has_next_field="<path>", next_url_field="<path>", max_pages=maxPage, raise_on_failure=False, flatten=False)` does this; apply the checks above to its `.pages`. Otherwise loop `request()`.
- Override headers, parameters or URI on pagination, or a pagination interval: stub.

## Catalog extras

Beyond SKILL.md's catalog list (none of these change a run):

- `code_version` on every asset of a pipeline: `v` plus the first 12 hex characters of the SHA-256 of its `.slp` (the letter matters: Dagster reads YAML text such as `78621705e122` as a number, and the asset does not load), so a re-export that changes the pipeline shows as a code change.
- A table write fed directly by a Mapper (no pass-through, root `$`, every target a plain top-level field): `dagster/column_schema` with the Mapper's targets as columns (type `unknown`: the Mapper does not type them); when that Mapper reads a Select of a source table, `dagster/column_lineage` for each column copied from a field (`$x`).
- `dagster/table_name` for table targets and sources, `dagster/uri` for locations with a scheme; neither for a location known only from an expression's template.
- `kinds`: the systems the pipeline touches (not `snaplogic`, since nothing runs there any more); `group_name` may be the SnapLogic project from `path_id` instead of the pipeline when the team prefers; `migrated_from` metadata naming the `.slp`.
