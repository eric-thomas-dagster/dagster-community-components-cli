"""The notebook step of the rewritten Synapse pipeline `Ingest Sales` (see the unit's __init__.py for the accounting)."""
import dagster as dg

from adf_rewrite.azure_runs import required_env, run_synapse_notebook


@dg.asset(group_name="ingest_sales", kinds={"synapse", "notebook"}, deps=["ingest_sales_raw_orders"], description="Synapse notebook 'Transform Sales' (region emea)")
def ingest_sales_transformed(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    out = run_synapse_notebook(context, required_env("SYNAPSE_WORKSPACE"), "Transform Sales", {"region": ("string", "emea")})
    return dg.MaterializeResult(metadata=out)
