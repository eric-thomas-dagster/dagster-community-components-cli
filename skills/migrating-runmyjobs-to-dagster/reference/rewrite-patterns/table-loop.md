# `table_loop`: loop the next chain step over a Table's rows

**Detected by** `jcsJobContext.loopOverNextJobChainStep`, `getTableByName`.

**RunMyJobs** (`howto-webinar-scripting-introduction`): a RedwoodScript step loops the next step over the rows of a Table parameter; the looped step reads the
current row's columns as `=Loop.getString('<column>')`. ScriptingIntro_LoopOverTableParameter reads one column of ScriptingIntro_LoopOverTable;
ScriptingIntro_LoopOverSAPJobsTable runs SAP_AbapRun over ScriptingIntro_LoopOverSAPJobs, reading three columns (`jobname`, `abap`, `variant`), and each of
its two drivers keeps only the rows whose `jobname` matches its own parameter (a `row -> ...` filter).

**What the converter does:** one column, no filter, distinct values, no schedule: static partitions keyed by that column's values (the driver step goes).
Anything else (several columns, a column used inside an expression, a row filter, a schedule) is named on the chain, not converted.

**Dagster** (`table_loop.py`): static partitions keyed by the row key; the rows (key -> columns) live in code next to the asset, and the asset reads its row
from `context.partition_key`. A row filter becomes the set of keys (one partitioned asset per filtered set, or one asset whose job backfills the filtered keys).
A run materializes one row; backfill every partition to run all rows, as the loop did. The test checks that the rows in the example are the export's rows.

**Header line:** `<chain id>#partitions: replaced by `sap_abaprun` (static partitions, one per row of ScriptingIntro_LoopOverSAPJobs; the loop driver is dropped)`.

**What is lost:** a Table edited in RunMyJobs at run time; here a change to the rows is a code change (reviewed). Component ask E (row-valued partitions)
would let the components carry the columns.
