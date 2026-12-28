# Snap rules

The exact behaviour to write for each snap, as the full edition's converter and runtime implement it and test it. These are the rules where SnapLogic's documentation or a public export settled the question; where it did not, the rule is marked *assumed* and goes in the decision record as `assumed: <rule>`. A setting holding an expression where a rule needs a literal (a count, a size, a path, a codec) makes the snap a loud stub. "Stub" below means: raise `SnapLogicCaveat("<snap>: <setting> is not converted")` and list it.

## Contents

- [Defaults](#defaults)
- [Parsers and formatters](#parsers-and-formatters)
- [Flow and shaping](#flow-and-shaping)
- [Pass-through and empty results](#pass-through-and-empty-results)
- [HTTP pagination](#http-pagination)
- [Catalog extras](#catalog-extras)

## Defaults

When the setting is absent from the export:

| Snap | Defaults |
|---|---|
| CSV Parser | `delimiter` `,`, `quoteCharacter` `"`, `containsHeader` true, `skipLines` 0, `ignoreEmptyData` true |
| CSV Formatter | `delimiter` `,`, `quoteCharacter` `"`, `quoteMode` `ALL`, `writeHeader` true, `newlineCharacter` LF |
| JSON Parser / JSON Generator | `arrayElementsAsDocuments` true |
| JSON Formatter | `contentPath` `$`, `formatSingleDocument` false, `jsonLines` false, `prettyPrint` false |
| Mapper / Filter / Conditional / JSON Splitter | `passThrough` false, `nullSafeAccess` false |
| Router | `firstMatch` true |
| Head | `numberOfDocs` 1, `offset` 0 |
| Sort | `sortOrderInd` ascending, `nullGreater` false |
| Group By Fields | `targetField` `group` |
| Group By N (`transform-groupbyn`) | `groupSize` 0 (all), `minGroupSize` 1, `targetField` `group` |
| Group By N (`grouper`) | `group_size` 10 (0 = all), `target_field` `group` |
| Multi Join | `joinType` Inner |
| Structural Transform | `passThrough` `None - new map` |
| Gate | `outputDocContent` `All input documents`, `ignoreEmptyStream` false |
| Binary to Document / Document to Binary | codec `NONE` / `DOCUMENT` |
| Directory Browser | `Filter` `*`, `ignoreEmptyResult` true |
| File Writer | `fileAction` `OVERWRITE`, `createDir` false |
| Excel Parser | sheet 0, `containsHeaderProp` true, `headerRowProp` 1 |
| Pipeline Loop | `iterationLimit` 10 |
| REST Get / Post | `timeout` 900 s |
| Salesforce Create | Bulk API |

## Parsers and formatters

- **CSV Parser.** Decode `utf-8-sig`. Drop `skipLines` rows, then the header row names the columns; without a header the `columnList` names them (none: stub). A short row fills the missing cells with `None`; cells past the last name are dropped; a row whose cells are all blank is skipped. Every value is a string. `ignoreEmptyData: false`: stub.
- **CSV Formatter.** No documents in, no binary out (so the writer writes no file). Header = the first document's keys in order; later documents' extra keys are dropped and missing ones written empty. `None` -> empty; booleans `true` / `false`; a float that is whole -> its integer text; objects and lists -> JSON text. LF line ends, UTF-8 without BOM. `useDefinedHeader`, `writeBOM`, a non-LF newline, `quoteMode` other than ALL / MINIMAL: stub.
- **JSON Parser.** Decode `utf-8-sig`; a top-level array gives one document per element when `arrayElementsAsDocuments`, otherwise one document. `jsonFilterPath`, `jsonLines`: stub.
- **JSON Formatter.** Default: one binary holding the JSON array of all documents. `formatSingleDocument`: one binary per document. `jsonLines`: one binary, one compact document per line (`prettyPrint` ignored). `prettyPrint`: indent 2. Framing not compared with SnapLogic: declare `json framing`. `contentPath` other than `$`: stub.
- **JSON Generator.** `editable_content` parsed as plain JSON: a list with `arrayElementsAsDocuments` is one document per element, anything else one document. Content that is not plain JSON (a Velocity template), or the snap has an input view: stub.
- **Binary to Document.** `NONE` -> `{"content": <UTF-8 text>}`; `ENCODE_BASE64` -> `{"content": <base64 text>}`; `BYTE_ARRAY` -> `{"content": <bytes>}`; `DOCUMENT` -> the parsed JSON. Binary headers are not carried. Other codecs: stub.
- **Document to Binary.** `DOCUMENT` -> the document as JSON (SnapLogic's own encoding not compared: declare); `NONE` -> `$content` as is; `BASE64` -> `$content` base64-decoded; no `$content`: raise. `binaryHeaderProps` stay with the binary (only an HTTP response uses them). Other codecs: stub.
- **Excel Parser.** `openpyxl`; sheet by `sheetNameProp`, else `sheetIndexOrNameProp`; header row `headerRowProp`; `startRowProp` / `endRowProp`. Values keep their cell types (dates as ISO strings), formulas give their cached value, empty rows are skipped; `cellFormatting: Formatted` display strings are not reproduced (declare). `columnNamesProp`: stub.
- **Excel Formatter.** One sheet (`sheetNameProp`), columns = the first document's keys (`includeAllColumns` not applied), objects and lists as JSON, `convertNumericString` applied. `convertFormulas`: stub.
- **XML Parser.** An element becomes an object: attributes under `@name`, text under `$` when the element also has attributes or children, a text-only element its string, repeated children a list. `SplitterExpression`: a name matches the element anywhere, a `/path` from the root; one document per match, keyed by its name. Every value is a string (`schema`, `validate`, `matchDataTypes` not applied: declare). `namespaceContext`: stub.
- **XML Formatter.** One XML document per input document; its single top-level key is the root element (or the `root` setting wraps it); `@name` keys become attributes, `$` text, lists repeated elements. Schema, canonical and strict-XSD output: not applied.

## Flow and shaping

- **Mapper.** Per document: `copy.deepcopy(doc)` with `passThrough`, else `{}`; then each `mappingTable` row in order sets its target. Targets `$a.b`, `$.a.b`, `$['k']`, `a.b` only; any other form (array index, wildcard) or `mappingRoot` other than `$`: stub. A row with an empty expression is skipped. A non-expression constant is written as the literal string even when it reads `12` or `true` (*assumed*). No input view: runs once on `{}` (*assumed*).
- **Filter.** Keep documents where `sl.b(<expr>)`; `filterExpression` absent or empty: stub.
- **Router.** Route *i* writes to `output<i>` in table order; a route with an empty expression always matches. `firstMatch` true: first matching route only; false: every matching route. A document no route matches: raise (*assumed*: ask the owner).
- **Copy** deep-copies the documents to every output view. **Union** concatenates in link order (order across inputs undocumented: compare as a multiset).
- **Sort.** Stable, keys applied last to first. Per key, a null or missing value sorts first in ascending order and last in descending; `nullGreater` swaps that. Values of different types under one key: raise.
- **Aggregate.** Groups keyed by the group-by values compared as JSON (so `1` and `"1"` are different groups), in first-seen order. Output document: each group field under its `fieldName`, then each `resultField`. `COUNT` counts non-null values; `COUNT_DISTINCT` distinct non-null values; `FIRST` / `LAST` the first / last value, null included; `CONCAT` / `UNIQUE_CONCAT` the non-null values as text joined with `,` (*assumed*); `SUM` / `AVG` / `MIN` / `MAX` skip nulls and read numeric strings as numbers (a boolean, object or non-numeric string raises); `SUM` of nothing is 0, `AVG` / `MIN` / `MAX` of nothing null; `integerMode` makes `SUM` an integer. No group-by fields and no documents: one document with the results over nothing (*assumed*). Not compared: declare `aggregate order`.
- **Group By Fields.** One document per distinct key, first-seen: `{"groupBy": {<last path segment>: value, ...}, <targetField>: [documents]}`.
- **Group By N.** `transform-groupbyn`: chunks of `groupSize` (0 = one chunk of all) as `{<targetField>: [documents]}`; a last chunk smaller than `minGroupSize` is dropped (documented). `grouper`: chunks of `group_size` at `target_field`, the last partial chunk kept (documented). Flush timeouts and memory settings mean nothing in a batch run.
- **Multi Join.** The left input is `input0`; each right input, named in `joinPaths.rightInputView` by its view **label**, is joined in turn (labels missing from the export: match them to the other inputs in order and declare it). Key values compared as JSON; a missing field reads as null, so it matches null and missing. Merged document = `{**left, **right}` (right wins a clash), in left order, matches in right order. Inner: matched pairs; Left outer: plus unmatched left documents; Outer: plus unmatched right documents at the end; Merge: document *i* of each input merged, the shorter padded. `noMatchData`, join paths that are not plain paths: stub.
- **JSON Splitter.** Path forms `$.a[*]`, `$a[*]`, `jsonPath($, "a[*]")` name the list at `a`. Each element (an object) becomes a document; each `includePaths` row copies that parent value in under its last segment. A missing list is skipped with `nullSafeAccess`, otherwise raises. `includeParents`: the scalar fields of every object from the root to the list are copied in, the element winning a clash (only the root case is documented: *assumed* for nested). A path `outer[*].inner` splits each outer element's inner list (an inner object gives one document, an inner scalar raises: *assumed*). Non-object elements, `showNullValues`, JSONPath filters `[?(...)]`: stub.
- **Structural Transform.** Rows `move` / `copy` between plain paths (a missing source is skipped). `passThrough` starting `None`: a new document with only what the rows set; otherwise the input is kept and a `move` removes its source. Other operations: stub.
- **Conditional.** The input document is kept; for each `conditionalTable` row whose condition is true, `returnValue` is written to `targetPath`; without `evaluateAll` only the first true row per target counts. A target no row set gets its `defaultValueTable` value.
- **Gate.** After every input completes: one document `{<input view>: [documents], ...}`; with `ignoreEmptyStream` and every input empty, nothing.
- **Head.** `docs[offset:offset + numberOfDocs]`. **Exit.** Raise `KeyErrorMsg` plus the count when more than `KeyThresholdLimit` documents arrive; outputs nothing. **Document consumer.** Outputs nothing.
- **Data Validator.** `Required` with value `true`: the path exists and is not null. `Type` (checked only when the value is present): `string`, `boolean`, `array`, `object`, `number` (a boolean is not a number), `integer`, `null`. An invalid document becomes `{"error": "Data validation failed", "reason": "<each failure joined by '; '>", "original": doc}` on the error view (fields not compared with SnapLogic's: declare). Other constraint kinds, or a path that is not plain: stub.

## Pass-through and empty results

Salesforce Read and SOQL, and every database Select (documented): with `passThrough`, each result row gets the input document under `original`. With no result rows: `ignoreEmptyResult` true writes nothing; false writes `{"original": <input>}` with pass-through, or one empty document `{}` without.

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

- `code_version` on every asset of a pipeline: the first 12 hex characters of the SHA-256 of its `.slp`, so a re-export that changes the pipeline shows as a code change.
- A table write fed directly by a Mapper (no pass-through, root `$`, every target a plain top-level field): `dagster/column_schema` with the Mapper's targets as columns (type `unknown`: the Mapper does not type them); when that Mapper reads a Select of a source table, `dagster/column_lineage` for each column copied from a field (`$x`).
- `dagster/table_name` for table targets and sources, `dagster/uri` for locations with a scheme; neither for a location known only from an expression's template.
- `kinds`: the systems the pipeline touches (not `snaplogic`, since nothing runs there any more); `group_name` may be the SnapLogic project from `path_id` instead of the pipeline when the team prefers; `migrated_from` metadata naming the `.slp`.
