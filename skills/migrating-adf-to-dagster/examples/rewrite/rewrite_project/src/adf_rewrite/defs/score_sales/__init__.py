"""Azure Synapse pipeline `Score Sales`, rewritten from its spec (rewrite route).

The pipeline runs one Spark job definition twice: as saved, then with the second activity's overrides. Both become assets in order; the event trigger becomes a sensor.

- `Score`: replaced by `score_sales_job` (Spark job definition "Score Sales" run as saved through azure-synapse-artifacts begin_execute_spark_job_definition)
- `Score with override`: replaced by `score_sales_job_override` (same definition, read and submitted without saving it, with the activity's overrides: args --input <fileName>, pool sparkpool01, executor and driver size Medium mapped to 8 cores / 56g, 2 executors; depends on score_sales_job)
- `New scoring file`: replaced by `score_sales_new_scoring_file` (ADLSMonitorSensorComponent: account contosodl, container scoring, folder incoming/, files ending .parquet, empty files ignored; runs job score_sales with the file name as fileName; stopped by default)

Parameter fileName (default orders.parquet) is run config of score_sales_job_override (ScoreConfig), set by the sensor from the new file's name.
Registry: ADLSMonitorSensorComponent (adls_monitor, live). The Spark runs are hand-written: AzureSynapseComponent runs a definition as saved under an asset named after it, and
"Score Sales" is not a valid asset name and the overrides cannot be passed (the converter stubs both for that reason).
Not preserved or not verified: the Synapse node-size mapping (Medium = 8 cores, 56g) follows the documented pool sizes but was not run against a workspace; the blob trigger's
"BlobCreated" events become polling by the sensor (every 30 s), not an Event Grid subscription; the workspace name is read from SYNAPSE_WORKSPACE.
"""
