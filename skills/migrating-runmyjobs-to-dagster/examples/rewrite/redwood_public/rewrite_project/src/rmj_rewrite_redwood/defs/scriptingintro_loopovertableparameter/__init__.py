"""RunMyJobs chain ScriptingIntro_LoopOverTableParameter, rewritten from its spec (rewrite route).

The chain's first step looped its second step over the rows of Table ScriptingIntro_LoopOverTable; the second step printed the row's value. Here each row is a
static partition and the step logs the partition key (reference/rewrite-patterns/table-loop.md and README.md, plain logic).

- ScriptingIntro_LoopOverTableParameter/loop process: replaced by `loop_process` (reimplemented: plain; jcsOut.println becomes context.log.info, parameter p1 is the partition key)
- ScriptingIntro_LoopOverTableParameter#partitions: replaced by `loop_process` (static partitions entry 1, entry 2, entry 3: the rows of ScriptingIntro_LoopOverTable)
- ScriptingIntro_LoopOverTableParameter#note1: folded into `loop_process` (the loop is the partitions; the loop driver step is dropped, it only drove the loop)

Registry components: none (one Python asset; the registry's shell component would need a shell command, and this step is two lines of logic).
Not preserved: a run materializes one row; backfill all three partitions to run every row, as the loop did.
"""
import dagster as dg

ROWS = dg.StaticPartitionsDefinition(["entry 1", "entry 2", "entry 3"])        # Table ScriptingIntro_LoopOverTable, column value


@dg.asset(partitions_def=ROWS, group_name="scriptingintro_loopovertableparameter", kinds={"python"})
def loop_process(context: dg.AssetExecutionContext) -> None:
    p1 = context.partition_key
    context.log.info("Output from parameter: " + p1)


scriptingintro_loopovertableparameter = dg.define_asset_job("scriptingintro_loopovertableparameter", selection=[loop_process])
