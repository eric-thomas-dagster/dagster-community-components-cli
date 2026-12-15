# Formula language coverage

Generated from `formula.py`'s `FUNCTIONS` table (104 functions). Functions are matched case-insensitively, as Designer does. Every translated expression is evaluated by `alteryx_rt`, never by pandas.

## Language

- **Operators.** `+ - * /` (`/` is always a double; division by zero gives Null), comparisons `= == != <> < > <= >=`, `AND`/`&&`, `OR`/`||` (equal precedence, left to right [OPS]), `NOT`/`!`, `IN (...)`, `NOT IN (...)`.
- **String comparison** ignores case [OPS].
- **Null logic.** Null = Null is True, and `<`/`>` with a Null is False [NULL]. Number + Null = Null, string + Null = the string.
- **`IF c THEN a ELSEIF ... ELSE b ENDIF`.** No ELSE gives Null. `IIF`, `Switch`.
- **Field references.** `[Field]`, a bare simple name, `[Row-1:Field]` / `[Row+1:Field]` (Multi-Row only), `[_CurrentField_]` / `[_CurrentFieldName_]` (Multi-Field), and `[Name]`/`[Type]`/`[_CurrentField_]` over field metadata (Dynamic Select/Rename).
- **Constants.** `[User.X]` and `[Engine.*]` workflow constants are inlined (noted).
- **Comments.** `//` line comments and `/* block */` comments.
- **`%` is not an operator** in Alteryx. It is rejected (use `Mod`).
- **Results** are converted to the Formula field's Alteryx type and size.

## Functions

| Function | Arguments | Runtime | Caveat |
|---|---|---|---|
| abs | 1 | `rt.abs_` |  |
| average | 1-n | `rt.average` |  |
| averagenonnull | 1-n | `rt.averagenonnull` |  |
| between | 3 | `rt.between` |  |
| bitand | 2 | `rt.bitand` |  |
| bitor | 2 | `rt.bitor` |  |
| bitxor | 2 | `rt.bitxor` |  |
| bound | 3 | `rt.bound` |  |
| ceil | 1-2 | `rt.ceil` |  |
| chartochar | 1 | `rt.chartochar` |  |
| chartoint | 1 | `rt.chartoint` |  |
| contains | 2-3 | `rt.contains` |  |
| countwords | 1 | `rt.countwords` |  |
| datetimeadd | 3 | `rt.datetimeadd` |  |
| datetimeday | 1 | `rt.datetimeday` |  |
| datetimediff | 3 | `rt.datetimediff` |  |
| datetimefirstofmonth | 0 | `rt.datetimefirstofmonth` |  |
| datetimeformat | 2-3 | `rt.datetimeformat` | English month/day names only (language argument other than English not supported) |
| datetimehour | 1 | `rt.datetimehour` |  |
| datetimelastofmonth | 0 | `rt.datetimelastofmonth` |  |
| datetimeminutes | 1 | `rt.datetimeminutes` |  |
| datetimemonth | 1 | `rt.datetimemonth` |  |
| datetimenow | 0 | `rt.datetimenow` | the time the asset runs, in the run host's local time zone |
| datetimeparse | 2-3 | `rt.datetimeparse` | English month/day names only (language argument other than English not supported) |
| datetimeseconds | 1 | `rt.datetimeseconds` |  |
| datetimetoday | 0 | `rt.datetimetoday` | the run host's local date |
| datetimetrim | 2 | `rt.datetimetrim` |  |
| datetimeyear | 1 | `rt.datetimeyear` |  |
| decomposeunicodeformatch | 1 | `rt.decomposeunicodeformatch` | accents removed by Unicode NFKD decomposition, then lower case |
| endswith | 2-3 | `rt.endswith` |  |
| escapexmlmetacharacters | 1 | `rt.escapexmlmetacharacters` |  |
| exp | 1 | `rt.exp` |  |
| fileexists | 1 | `rt.fileexists` | checked on the machine running the asset; relative paths are read from ALTERYX_DATA_DIR |
| filegetdir | 1 | `rt.filegetdir` | the trailing backslash is assumed (Alteryx's docs show no example) |
| filegetext | 1 | `rt.filegetext` |  |
| filegetfilename | 1 | `rt.filegetfilename` |  |
| findstring | 2 | `rt.findstring` |  |
| floor | 1-2 | `rt.floor` |  |
| getword | 2 | `rt.getword` |  |
| iif | 3 | `rt.iif` |  |
| isempty | 1 | `rt.isempty` |  |
| isnull | 1 | `rt.isnull` |  |
| isnumber | 1 | `rt.isnumber` | true for numeric columns only; a numeric-looking string is not a number |
| isstring | 1 | `rt.isstring` |  |
| left | 2 | `rt.left` |  |
| length | 1 | `rt.length` |  |
| log | 1 | `rt.log` |  |
| log10 | 1 | `rt.log10` |  |
| lowercase | 1 | `rt.lowercase` |  |
| max | 1-n | `rt.max_` | Null arguments are ignored (Alteryx's documentation does not say) |
| md5_ascii | 1 | `rt.md5_ascii` | text is encoded as Latin-1 before hashing |
| min | 1-n | `rt.min_` | Null arguments are ignored (Alteryx's documentation does not say) |
| mod | 2 | `rt.mod` |  |
| null | 0 | `rt.null` |  |
| padleft | 3 | `rt.padleft` |  |
| padright | 3 | `rt.padright` |  |
| pi | 0 | `rt.pi` |  |
| pow | 2 | `rt.pow_` |  |
| rand | 0 | `rt.rand` | numpy's generator, not Alteryx's: values differ run to run and from Alteryx |
| randint | 1 | `rt.randint` | numpy's generator, not Alteryx's |
| regex_countmatches | 2-3 | `rt.regex_countmatches` | Python `re` syntax |
| regex_match | 2-3 | `rt.regex_match` | Python `re` syntax; Alteryx uses Boost/Perl syntax (most patterns are the same) |
| regex_replace | 3-4 | `rt.regex_replace` | Python `re` syntax; $1 back-references are rewritten to \1 |
| replace | 3 | `rt.replace` |  |
| replacechar | 3 | `rt.replacechar` |  |
| replacefirst | 3 | `rt.replacefirst` |  |
| reversestring | 1 | `rt.reversestring` |  |
| right | 2 | `rt.right` |  |
| round | 2 | `rt.round_` |  |
| sign | 1 | `rt.sign` |  |
| sqrt | 1 | `rt.sqrt` |  |
| st_area | 1-2 | `rt.st_area` | geodesic area on WGS84 (pyproj), square miles unless a unit is given; spatial objects are GeoJSON text |
| st_centroid | 1 | `rt.st_centroid` | planar centroid in longitude/latitude, as a GeoJSON point |
| st_centroidx | 1 | `rt.st_centroidx` | longitude of the planar centroid |
| st_centroidy | 1 | `rt.st_centroidy` | latitude of the planar centroid |
| st_contains | 2 | `rt.st_contains` | planar test in longitude/latitude |
| st_convexhull | 1-n | `rt.st_convexhull` | planar convex hull in longitude/latitude |
| st_createline | 2-n | `rt.st_createline` | line through the points and lines in order; a polygon adds its outer ring (UNCONFIRMED) |
| st_createpoint | 2 | `rt.st_createpoint` | point at (longitude, latitude), GeoJSON text |
| st_cut | 2 | `rt.st_cut` | read as object2 minus object1 (UNCONFIRMED: the help's wording leaves the direction open) |
| st_distance | 2-3 | `rt.st_distance` | shortest geodesic distance (pyproj), miles unless a unit is given; 0 when the objects touch |
| st_intersection | 2 | `rt.st_intersection` | planar, in longitude/latitude |
| st_intersects | 2 | `rt.st_intersects` | planar test in longitude/latitude |
| st_length | 1-2 | `rt.st_length` | geodesic length (pyproj), miles unless a unit is given; a polygon gives its perimeter |
| st_maxx | 1 | `rt.st_maxx` |  |
| st_maxy | 1 | `rt.st_maxy` |  |
| st_minx | 1 | `rt.st_minx` |  |
| st_miny | 1 | `rt.st_miny` |  |
| st_numparts | 1 | `rt.st_numparts` |  |
| st_numpoints | 1 | `rt.st_numpoints` | a polygon ring's closing vertex is counted |
| st_touches | 2 | `rt.st_touches` | planar test in longitude/latitude |
| st_within | 2 | `rt.st_within` | planar test in longitude/latitude |
| startswith | 2-3 | `rt.startswith` |  |
| substring | 2-3 | `rt.substring` |  |
| switch | 2-n | `rt.switch` |  |
| titlecase | 1 | `rt.titlecase` | Python str.title() rules: letters after an apostrophe are capitalised |
| todate | 1 | `rt.todate` |  |
| todatetime | 1 | `rt.todatetime` |  |
| tonumber | 1-4 | `rt.tonumber` |  |
| tostring | 1-4 | `rt.tostring` |  |
| trim | 1-2 | `rt.trim` |  |
| trimleft | 1-2 | `rt.trimleft` |  |
| trimright | 1-2 | `rt.trimright` |  |
| uppercase | 1 | `rt.uppercase` |  |

## Not translated (the tool becomes a stub naming the function)

- Spatial functions not in the table above (ST_Buffer, ST_Union and others), and `SmartRound` (its rounding rule is not documented; community posts only guess at it). The Weekly Challenge corpus has 3 SmartRound expressions.
- `GetVal`, `GetEnvironmentVariable`, `Message`.
- `ConvertFromCodePage`.
- `DateTimeFormat` / `DateTimeParse` with a language other than English.
- `MD5_UNICODE`. `IsInteger` (removed: its documented behaviour could not be pinned down).
- Any function not in the table above.

The corpus run lists every untranslated call per tool in `MIGRATION.md`.
