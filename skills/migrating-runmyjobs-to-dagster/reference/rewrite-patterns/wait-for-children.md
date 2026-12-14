# `wait_for_children`: wait for the jobs the script submitted

**Detected by** `waitForAllChildren`, `setCompletionStrategy(...)`, `waitForAllChildJobs...`, `getNumChildJobs`, `killJobWithParent`.

**RunMyJobs** (`howto-webinar-scripting-part2`, the ScripingPartTwo_ResilientProcess* family): the script submits `Iterations` sleeps, waits for them, and on
a restart skips the ones already submitted (`getNumChildJobs`, or the `RanIterations` output parameter). The KillChildren variant kills the children when
the parent is killed.

**Dagster** (`wait_for_children.py`): a `graph_asset` whose first op yields one `DynamicOutput` per iteration, `.map()` runs a child op per item and
`.collect()` waits for all of them; the last op completes the asset. In the run view every child is its own step.
- **Resume after a restart:** re-execute the run *from failure*: the children that succeeded are not run again. A `RetryPolicy` on the child op retries a
  failed child in place.
- **Kill the children with the parent:** terminating the run stops every step in it. A failed child fails the asset; the other children are not killed by
  that (say so in the header if the script relied on it).
- When the children are different definitions rather than N of one, make each an asset upstream of the parent instead of a fan-out.

**Header line:** `<call id>: replaced by `resilient_process` (reimplemented: wait_for_children; the children are the mapped op `sleep_once`)`.

**What is lost:** a child running on after its parent died has no counterpart (children are steps of the run).
