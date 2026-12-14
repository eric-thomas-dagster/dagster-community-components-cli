# `output_parameters`: values passed through job parameters

**Detected by** `setJobOutputParameter`, `setOutValue...`, `getOutValue...`.

**RunMyJobs** (ScripingPartTwo_ResilientProcessTrack, `howto-webinar-scripting-part2`): the script stores how many iterations it ran in the output parameter
`RanIterations` and reads it back after a restart to continue from there.

**Dagster** (`output_parameters.py`):
- a value a later step needs is the asset's return value; the downstream asset takes it as an input (through the IO manager: use a persistent one, such as
  the registry's `local_parquet_io_manager` or a cloud store, when runs are not in one process);
- a value to show, or to read back next time, is materialization metadata (`MaterializeResult(metadata={"RanIterations": n})`); the next run reads
  `context.instance.get_latest_materialization_event(context.asset_key)`. The test runs twice and reads it back.

**Header line:** `<call id>: replaced by `<key>` (reimplemented: output_parameters; RanIterations is materialization metadata)`.

**What is lost:** nothing material; a RunMyJobs output parameter read by another job by job id has no direct counterpart (read the asset instead).
