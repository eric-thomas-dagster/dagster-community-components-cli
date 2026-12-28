# Expression language, scripting, encryption

## Contents

- [The expression language](#the-expression-language)
- [Functions](#functions)
- [Refused functions](#refused-functions)
- [Null and coercion](#null-and-coercion)
- [Scripting evaluators](#scripting-evaluators)
- [Encryption, hashing, masking](#encryption-hashing-masking)

## The expression language

StreamSets EL is JSP EL inside `${...}`. A property may mix text and expressions (`${db}.${record:attribute('jdbc.tables')}`): concatenate the parts, null as empty. Write each expression as a small Python function next to the asset and test it; keep the original text in the function's docstring.

Operators: `== != < > <= >= && || ! ?:`, `+ - * / %`, and the word forms `eq ne lt gt le ge and or not div mod empty`. `true false null` are `True False None`. Time units `SECONDS MINUTES HOURS DAYS` are 1, 60, 3600, 86400 (used in durations: `${10 * SECONDS}`). A bare name (`${mysql_database}`) is a runtime parameter.

Column-wise or record-wise: an expression that reads only the record's own fields and run constants can be a vectorised DataFrame column; one that reads header attributes, events, per-record routing or side effects stays per record.

## Functions

Semantics as implemented and tested in the full edition; "verified" means checked against a Data Collector. Anything marked AMBIGUOUS should be checked on the customer's engine before relying on an edge case.

| Function | Semantics |
|---|---|
| `record:value('/path')` | Field value; missing field gives null. Paths: `/a/b`, `/list[0]`, `/'quoted name'` |
| `record:valueOrDefault(path, d)`, `record:exists(path)` | As named |
| `record:attribute(name)`, `record:attributeOrDefault(name, d)` | Header attribute (string). Common ones: `jdbc.tables`, `Name` (S3 key), `sdc.event.type`, `sdc.operation.type`, `filename`, `file`, `offset` |
| `record:eventType()` | The event type of an event record |
| `str:toUpper`, `str:toLower` | Null propagates (AMBIGUOUS, see below) |
| `str:trim` | Java trims characters <= U+0020; Python's `strip()` also strips Unicode spaces: use `strip(''.join(map(chr, range(33))))` when it matters |
| `str:length`, `str:isNullOrEmpty`, `str:contains`, `str:startsWith`, `str:endsWith`, `str:indexOf`, `str:lastIndexOf` | Java String semantics (`indexOf` gives -1 when absent) |
| `str:concat(a, b)` | Null treated as empty |
| `str:replace(s, old, new)` | Literal replacement, all occurrences |
| `str:replaceAll(s, regex, repl)` | Java regex; replacement uses `$1` groups (Python `\1`); lookaround and possessive quantifiers differ between engines: test them |
| `str:matches(s, regex)` | **Whole-string** match (verified): `re.fullmatch` |
| `str:regExCapture(s, regex, group)` | **Whole-string** match (verified); no match gives `""` (AMBIGUOUS) |
| `str:substring(s, begin, end)` | Java throws on out-of-range bounds; Python slices clamp (AMBIGUOUS): guard explicitly. A missing field must not become the text "None" |
| `str:truncate(s, n)` | First n characters |
| `str:substringBefore`, `str:substringAfter` | commons-lang semantics (no separator: the whole string / empty) |
| `str:unescapeJava(s)` | commons-lang `unescapeJava` (`\\n` to newline); null gives null |
| `math:abs`, `ceil`, `floor`, `max`, `min` | Numeric strings are coerced |
| `math:round` | Java `Math.round`: **half up** (2.5 gives 3; Python's `round` gives 2): use `math.floor(x + 0.5)` |
| `math:sqrt`, `pow`, `log`, `log10`, `exp` | Java edge cases (NaN, -Infinity) |
| `time:now()` | Per record, not per run |
| `time:createDateFromString`, `createDateFromStringTZ`, `extractStringFromDate`, `dateTimeToMilliseconds`, `millisecondsToDateTime`, `dateTimeZoneOffset` | Java date patterns (`yyyy-MM-dd HH:mm:ss`) map to strftime only for the common letters; check others |
| `YYYY() MM() DD() hh() mm() ss()` | Date parts of the record time (Hive / HDFS path templates); UTC |
| `uuid()` | A random UUID per record |
| `pipeline:id()`, `title()`, `name()`, `version()` | From the export (`pipeline:name()` is the pipeline id, not the title) |
| `runtime:conf(name)` | A Data Collector property: carry it as an environment variable and say which |
| `sdc:id()`, `sdc:hostname()` | Engine identity: an environment variable or the host name |
| `file:fileName`, `parentPath`, `pathElement`, `removeExtension` | Path helpers |
| `f:name()`, `f:value()`, `f:path()`, `f:type()`, `f:index()`, `f:parentPath()` | Field Mapper context: the field being mapped. `f:type()` returns StreamSets type names (STRING, INTEGER, ...) |
| `emptyMap()`, `emptyList()` | `{}`, `[]` |
| `==` / `!=` | A numeric string compared with a number compares as numbers |
| `+ - *` | Null as 0; integer or double result type is AMBIGUOUS |
| `/` `%` (`div`, `mod`) | Division by zero and the result type are not verified |

## Refused functions

These have no safe automatic translation; port by hand with a test, or ask the owner:

| Function | Why |
|---|---|
| `str:split`, `str:splitKV` | Separator semantics (character set or string) and duplicate keys not documented |
| `str:urlEncode`, `str:urlDecode` | Java `URLEncoder` differs from Python quoting (space, `~`, `*`) |
| `record:fieldAttribute`, `record:fieldAttributeOrDefault` | Field attributes have no representation outside the engine |
| `record:type`, `record:id` | Engine type names and record ids |
| `pipeline:user` | Who started the pipeline (engine state) |
| `runtime:resourcesDirPath`, `runtime:loadResource`, `runtime:availableProcessors` | Engine paths and host properties |
| `time:extractStringFromDateTZ` | Time-zone pattern handling not verified |
| `field:field` | Only inside the Hive Metadata processor's column-info context |
| `str:isEmpty` | Not a documented StreamSets function (`str:isNullOrEmpty` is): ask what the customer's engine does |

An expression that uses a refused function makes its stage a port by hand. Column-wise expressions (only the record's own fields and run constants, no preconditions, no origin or event attributes) can become DataFrame columns, for example `polars_pipeline` `with_columns`; in the full edition's six samples only 17 of 37 stages were column-wise, so expect record-wise code for most Expression Evaluators, Field Mappers and Stream Selectors.

## Null and coercion

JSP EL coerces a null string argument to `""` and a null number to 0 in arithmetic. The full edition's functions propagate null for string functions (`str:toUpper(null)` is null), treat null as empty in `concat` and interpolation, and as 0 in arithmetic. Whether Data Collector follows the specification for null strings was not checked. When a pipeline depends on it (a field that may be missing), check `${str:toUpper(record:value('/missing'))}` in the customer's Data Collector preview and record the answer.

## Scripting evaluators

Order of preference: reimplement in plain Python (or a DataFrame expression) with a test, then a registry component (`script_evaluator`), then run the script in its engine. Keep the original script verbatim in a file next to the code (`<stage>.js`, `.groovy`, `.py`) and mark the stage `reimplemented`.

The scripting objects all three evaluators share: `records` (the batch), `output.write(record)` (and `output.write(record, lane)`), `error.write(record, message)`, `state` (a dict kept across batches within a run), `log`, `sdc.userParams` (script parameters, verified on all three), `sdcFunctions.createRecord` / `sdc.createRecord`, `sdc.createEvent` / `sdc.toEvent` (events to the stage's event lane). Modes: RECORD (the script runs once per record, `record` bound) or BATCH. Init and destroy scripts run once.

| Evaluator | What to know |
|---|---|
| Jython | Python 2.7 on the JVM. The globals are `records`, `output`, `error`, `log`, `state` (and `record` in RECORD mode) plus the `sdc.*` forms (`sdc.records`, `sdc.output.write`, `sdc.error.write`, `sdc.state`, `sdc.log`). Most scripts run under CPython after small changes: `print` statements, `unicode`, `dict.iteritems`, **`/` on two integers is integer division** (verified; use `//`), Java imports (`from java.util import ...`) have no CPython equivalent. Records are Java-backed maps: `record.value['field']`, `record.attributes`. |
| JavaScript | Nashorn (ES5.1) on the JVM. **Record lists and maps are Java collections** (verified): `list.add`, `size()`, `get(i)`, `map.put`, `get`, `containsKey`; `list.push` does not exist. `Java.type` and `new java.*` call Java. Watch JavaScript semantics when porting: truthiness, `+` on strings and numbers, `==` versus `===`, `undefined` versus `null`, string and array methods. Constructs the full edition's transpiler refused, so port them with extra care: `this`, getters, destructuring and spread, labelled `break` / `continue`, `switch` fall-through, `new Date`, `x++` inside an expression, computed callees, `for-in` over non-variables. Running a script in another engine (QuickJS, ES2020) instead of Nashorn changes behaviour: records cross as JSON (dates, decimals and bytes become strings) and Java objects do not exist. In a 27-pipeline public sample, all 25 JavaScript scripts were translated to Python and matched a JavaScript engine on random inputs (evidence, not proof); review the ported code like inherited code. |
| Groovy | Groovy on the JVM. No safe automatic translation: read it, port it to Python with a test, and if you can, run the original under `groovy` on the same input to compare. `script_evaluator` with `language: groovy` runs it on a system `groovy` (needs a JDK and Apache Groovy on the code location's image). |
| Custom Java stages | Not translatable: rebuild from their documentation, or keep in StreamSets. |

A script that errors on a record follows the stage's On Record Error unless the script writes to `error` itself.

## Encryption, hashing, masking

**Encrypt and Decrypt Fields** produce standard **AWS Encryption SDK** messages, so ciphertext is compatible in both directions given the same key (verified against Data Collector 6.4.1 with a user-supplied key):

- default suite `AES_256_GCM_IV12_TAG16_HKDF_SHA384_ECDSA_P384` (non-committing);
- user-supplied key: master key provider id `JceMasterKeyProvider`, key id = the stage's Key ID, key = the Base64 AES key (16, 24 or 32 bytes);
- plaintext = the value's text in UTF-8 (`42`, `2.5`, `true`), with the field type in the encryption context as `SDC_FIELD_TYPE` (STRING, INTEGER, LONG, DOUBLE, BOOLEAN, DECIMAL, BYTE_ARRAY), next to user context entries; decryption restores the type from it;
- the Python SDK refuses non-committing suites by default: reading or writing StreamSets-compatible data needs `CommitmentPolicy.FORBID_ENCRYPT_ALLOW_DECRYPT`, a deliberate weakening for compatibility only; a project that only writes new data can keep the SDK default.

The key is removed from the export: read it from `SDC_SECRET_<STAGE>_KEY`. The AWS KMS provider is interoperable by design but was not exercised; date and time fields were not checked; the `cipher` setting, data-key caching and frame size have no effect.

**Field Hasher**: hashes the field's native bytes (integer: 4 little-endian bytes, 8 past 32 bits; double: 8 bytes; string: UTF-8; verified on 3.18.1 and 6.4.1), lower-case hex; MD5, SHA1, SHA256, SHA512. Whole-record hashing and MURMUR3_128 need their own check.

**Field Masker**: variable length (every character `x`), fixed length (ten `x`), custom (`#` shows the original character), regex with groups to show; a non-matching value is left as it is (verified).
