# `lock`: work under a job lock

**Detected by** `createJobLock`, `getJobLockByName`, `JobLock`.

**RunMyJobs** (`howto-webinar-scripting-part2`): ScripingPartTwo_TemporaryLock creates a lock for this job's children so they run one at a time;
ScripingPartTwo_TemporaryCountedLock makes it a counted lock (`LockType.Counted`, `setMaxCount(MaxParallel)`) so at most `MaxParallel` run at once. Both
register the lock as temporary, so it disappears with the job.

**Dagster** (`locks.py`):
- **a temporary lock over one run's children** (both examples): the run's executor limit, `dg.multiprocess_executor.configured({"max_concurrent": N})` on the
  job; other runs are unaffected, as with a temporary lock;
- **a named lock shared by several definitions or chains** (a permanent RunMyJobs lock): a pool on the ops or assets (`pool="sleep_lock"`) limited on the
  instance with `dagster instance concurrency set sleep_lock 1` (or N). List the command in the header: a pool has no limit until it is set.

**Header line:** `<call id>: replaced by `<key>` (reimplemented: lock; MaxParallel is the job's executor max_concurrent)`.

**What is lost:** a lock held across unrelated jobs *and* released mid-step has no counterpart; pools are per step.
