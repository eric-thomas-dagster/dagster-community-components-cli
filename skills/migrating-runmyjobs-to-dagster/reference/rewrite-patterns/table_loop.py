"""RedwoodScript pattern `table_loop`: a chain step loops the next step over the rows of a RunMyJobs Table (`jcsJobContext.loopOverNextJobChainStep`), and the
looped step reads columns of the current row (`=Loop.getString('abap')`).

Sources (tests/fixtures/redwood_public/howto-webinar-scripting-introduction, Redwood Software, Apache-2.0): ScriptingIntro_LoopOverTableParameter (one column:
the converter already makes it static partitions) and ScriptingIntro_LoopOverSAPJobsTable (three columns, jobname, abap and variant, into SAP_AbapRun: the converter
leaves a note, component ask E).

In Dagster each row is a static partition keyed by the table's Key; the row's other columns are looked up from the key in code (the components cannot carry
row-valued partitions yet). The loop driver is not a step.
"""
import dagster as dg

# The Table's rows, as the export holds them (Key -> columns). Keep them in code (or a YAML file next to it) so a change is reviewed.
SAP_JOBS = {                                                       # Table ScriptingIntro_LoopOverSAPJobs in the export
    "1": {"jobname": "demo1", "abap": "RSUSR000", "variant": ""},
    "2": {"jobname": "demo1", "abap": "RSUSR000", "variant": ""},
    "3": {"jobname": "demo2", "abap": "RSUSR000", "variant": ""},
    "4": {"jobname": "demo2", "abap": "RSUSR000", "variant": ""},
    "5": {"jobname": "demo2", "abap": "RSUSR000", "variant": ""},
}
rows = dg.StaticPartitionsDefinition(list(SAP_JOBS))


@dg.asset(partitions_def=rows, kinds={"sap"})
def sap_abaprun(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    row = SAP_JOBS[context.partition_key]
    context.log.info(f"would start SAP job {row['jobname']}: ABAP {row['abap']} variant {row['variant'] or '(none)'}")   # replace with the SAP call
    return dg.MaterializeResult(metadata={"jobname": row["jobname"], "abap": row["abap"], "variant": row["variant"]})


loop_job = dg.define_asset_job("scriptingintro_loopoversapjobstable", selection=[sap_abaprun])
defs = dg.Definitions(assets=[sap_abaprun], jobs=[loop_job])
