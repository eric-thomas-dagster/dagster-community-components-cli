# `submit_and_wait`: submit a definition and wait for it

**Detected by** `jcsSession.waitForJob(...)`.

**RunMyJobs** (ScripingIntro_SubmitJobAndWait, `tests/fixtures/redwood_public/howto-webinar-scripting-introduction`): the script looks up System_Sleep,
prepares a job, sets `MilliSeconds` to 60000, persists (which submits it) and waits for it. The script finishes after the sleep, and fails if it failed.

**Dagster** (`submit_and_wait.py`): the submitted definition is an asset (`system_sleep`) upstream of the script's asset (`submit_job_and_wait`). Waiting is
the dependency: the script's asset runs after the sleep succeeds and is skipped if it fails. The parameter the script set becomes a `dg.Config` field with the
script's value as its default. Both are in one job, so one run does what the script did.

When the submitted definition is already a unit of its own (another chain or definition in the export), depend on that unit's asset instead of writing a new
one; the spec says whether the looked-up name is in the export, a built-in, or missing.

**Header line:** `<call id>: replaced by `submit_job_and_wait` (reimplemented: submit_and_wait; <name> is the upstream asset `<key>`)`.

**What is lost:** the RunMyJobs job id of the child and its parent/child link (Dagster shows the two steps in one run instead).
