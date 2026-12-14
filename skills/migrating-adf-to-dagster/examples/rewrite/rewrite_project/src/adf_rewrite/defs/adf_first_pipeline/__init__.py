"""Azure Data Factory pipeline `adf_First_Pipeline` (Microsoft's Azure-DataFactory sample), rewritten from its spec (rewrite route).

Wait for an input folder on a file server, then copy the folder's files to Blob storage, once per daily window.

- `Validate_adf_FileSystemInput_activity`: replaced by `first_pipeline_input_ready` (polls every 60 s for up to 10 minutes until folder FTFData\\conduent\\ exists on the file server; minimumSize 0 adds no condition)
- `FileSystemtoBlob`: replaced by `first_pipeline_files_in_blob` (copies every file in FTFData\\conduent\\ to container test-new; reimplemented: the files are copied byte for byte, where ADF parses and rewrites them as text with \\n row delimiters and no header; 1 h timeout; depends on first_pipeline_input_ready)
- `LS_FileServer`: replaced by `ADF_CONN_LS_FILESERVER` (env var with the share root, a UNC path such as \\\\server\\share or a mounted folder; the account the code runs as needs read access)
- `LS_Storage`: replaced by `ADF_CONN_LS_STORAGE` (env var with the storage account connection string)
- `adf_First_Pipeline_Trigger`: replaced by `first_pipeline_daily` (the tumbling window trigger's windows are daily time-window partitions starting 2021-08-26 19:15 UTC; a schedule built from the partitioned job runs at 15 19 * * * UTC, stopped by default; maxConcurrency 1 is pool first_pipeline: run `dagster instance concurrency set first_pipeline 1`)

Registry: none fit. cloud_storage_copy_asset copies between blob, ADLS and S3, not from a file share; the copy is hand-written with fsspec (adlfs for Blob).
Not preserved or not verified: the converter stubs both activities because the input dataset names no file; this rewrite copies the whole folder, which is what a Copy
with a folder-only FileShare source does in ADF, but nothing ran against a file share or Blob storage. Text re-encoding by ADF is not reproduced (see above).
"""
import os
import time

import dagster as dg

FOLDER = "FTFData\\conduent\\"
CONTAINER = "test-new/"
windows = dg.TimeWindowPartitionsDefinition(cron_schedule="15 19 * * *", start="2021-08-26-19:15", fmt="%Y-%m-%d-%H:%M", timezone="UTC")


def _share_folder() -> str:
    root = os.environ.get("ADF_CONN_LS_FILESERVER", "")
    if not root:
        raise dg.Failure("set ADF_CONN_LS_FILESERVER to the file share root")
    return os.path.join(root, FOLDER)


@dg.asset(group_name="adf_first_pipeline", partitions_def=windows, pool="first_pipeline", kinds={"fileshare"})
def first_pipeline_input_ready(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    folder, waited = _share_folder(), 0
    while not os.path.isdir(folder):
        if waited >= 600:
            raise dg.Failure(f"{folder} did not appear within 10 minutes")
        time.sleep(60)
        waited += 60
    return dg.MaterializeResult(metadata={"folder": folder, "waited_seconds": waited})


@dg.asset(group_name="adf_first_pipeline", partitions_def=windows, pool="first_pipeline", kinds={"fileshare", "azure_blob"}, deps=[first_pipeline_input_ready],
          op_tags={"dagster/max_runtime": 3600})
def first_pipeline_files_in_blob(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    import fsspec
    conn = os.environ.get("ADF_CONN_LS_STORAGE", "")
    if not conn:
        raise dg.Failure("set ADF_CONN_LS_STORAGE to the storage account connection string")
    blob = fsspec.filesystem("az", connection_string=conn)
    folder, copied = _share_folder(), []
    for name in sorted(os.listdir(folder)):
        src = os.path.join(folder, name)
        if os.path.isfile(src):
            with open(src, "rb") as f, blob.open(CONTAINER + name, "wb") as out:
                out.write(f.read())
            copied.append(name)
    return dg.MaterializeResult(metadata={"files": len(copied), "names": copied[:50]})


adf_first_pipeline = dg.define_asset_job("adf_first_pipeline", selection=[first_pipeline_input_ready, first_pipeline_files_in_blob], partitions_def=windows)
first_pipeline_daily = dg.build_schedule_from_partitioned_job(adf_first_pipeline, name="first_pipeline_daily", default_status=dg.DefaultScheduleStatus.STOPPED)
