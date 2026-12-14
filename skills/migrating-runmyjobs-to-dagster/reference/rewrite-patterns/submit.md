# `submit`: submit a definition without waiting

**Detected by** `getJobDefinitionByName(...)` then `.prepare(` with no `waitForJob`.

**RunMyJobs** (`howto-webinar-scripting-introduction`): ScripingIntro_SubmitJob submits System_Sleep and ends; ScripingIntro_SubmitJobStandalone also
detaches it (`aJob.setParentJob(null)`) and puts it on queue System_Maintenance; ScripingIntro_SubmitJobStandaloneInTheFuture also delays it an hour
(`setRequestedStartTime(DateTimeZone.expressionNow("add 1 hour"))`).

**Dagster** (`submit.py`):
- the submitted definition is an asset downstream of the script's asset with `automation_condition=dg.AutomationCondition.eager()`: it starts in its own
  run after each new materialization of the submitter, and the submitter does not wait for it (enable the automation condition sensor);
- the queue is a pool (`pool="system_maintenance"`; set its limit with `dagster instance concurrency set system_maintenance <n>`);
- "an hour later" is a sensor that reads the submitter's latest materialization and requests the run once the hour has passed (`an_hour_after_submit_job`,
  one run per materialization through the cursor). Its test checks that it skips before the hour.

**Header line:** `<call id>: replaced by `submit_job` (reimplemented: submit; <name> is the downstream asset `<key>`, started by its automation condition)`.

**What is lost:** the exact requested start time is approximated by the sensor's interval (60 s here).
