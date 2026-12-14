"""Assets of the rewritten Synapse pipeline `Score Sales` (see the unit's __init__.py for the accounting)."""
import dagster as dg

from adf_rewrite.azure_runs import required_env, run_spark_job_definition

DEFINITION = "Score Sales"


class ScoreConfig(dg.Config):
    fileName: str = "orders.parquet"


@dg.asset(group_name="score_sales", kinds={"synapse", "spark"}, description="Spark job definition 'Score Sales', as saved")
def score_sales_job(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    out = run_spark_job_definition(context, required_env("SYNAPSE_WORKSPACE"), DEFINITION)
    return dg.MaterializeResult(metadata=out)


@dg.asset(group_name="score_sales", kinds={"synapse", "spark"}, deps=[score_sales_job], description="Spark job definition 'Score Sales' with the pipeline's overrides")
def score_sales_job_override(context: dg.AssetExecutionContext, config: ScoreConfig) -> dg.MaterializeResult:
    out = run_spark_job_definition(context, required_env("SYNAPSE_WORKSPACE"), DEFINITION, args=["--input", config.fileName], pool="sparkpool01",
                                   executor_size="Medium", driver_size="Medium", num_executors=2)
    return dg.MaterializeResult(metadata=out)


score_sales = dg.define_asset_job("score_sales", selection=[score_sales_job, score_sales_job_override])
