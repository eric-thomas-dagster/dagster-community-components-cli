# Control flow, outcomes and expressions

How ADF decides what runs and whether a pipeline failed, and the Dagster shapes that keep it. Check every Dagster name with `dagster-expert` for your version.

**Pipeline mode does all of this for you**: [pipeline-mode.md](pipeline-mode.md) runs these rules, loops and expressions from YAML. Use the runner and the Python forms below only for a pipeline it can't hold (say why in the decision record).

## Contents

- [Dependency conditions](#dependency-conditions)
- [The pipeline's outcome](#the-pipelines-outcome)
- [Across assets: which edges survive a cut](#across-assets-which-edges-survive-a-cut)
- [Keeping ADF statuses inside one asset](#keeping-adf-statuses-inside-one-asset)
- [ForEach, Until, If Condition, Switch, Filter](#foreach-until-if-condition-switch-filter)
- [Execute Pipeline](#execute-pipeline)
- [Policies: retries, timeouts, inactive activities](#policies-retries-timeouts-inactive-activities)
- [Expressions](#expressions)

## Dependency conditions

Each `dependsOn` entry names an upstream activity and one or more `dependencyConditions`: `Succeeded`, `Failed`, `Skipped`, `Completed` (= Succeeded or Failed). *Documented* rules:

- An activity runs only if **every** upstream it depends on finished with **one of** the conditions listed for it (AND across upstreams, OR within one entry's list).
- Otherwise it is **Skipped**, and a Skipped activity satisfies only a `Skipped` condition downstream. So skips propagate down `Succeeded` chains.
- An activity with no `dependsOn` starts with the pipeline. Independent activities run in parallel in ADF.

## The pipeline's outcome

*Documented* ("How pipeline failures are determined"): look at every **leaf** activity (one nothing depends on). A leaf that **succeeded** is fine; a leaf that **failed** fails the pipeline; a leaf that was **skipped** is judged by its parent instead, and so on up. The pipeline succeeds only if every judged node succeeded. The same rule decides whether a container scope failed (the body of a ForEach iteration, an If Condition branch, a Switch case, an Until iteration). With several parents, judge all of them (*inferred*: the page shows one parent).

| Pattern | Shape | A fails: pipeline |
|---|---|---|
| Try-catch | A →(Failed) Handler | **Succeeded** (the leaf Handler succeeded) |
| Do-if-else | A →(Succeeded) Next; A →(Failed) Handler | **Failed** (Next is a skipped leaf, judged by A, which failed) |
| Do-if-skip-else | A →(Succeeded) Next →(Skipped) Noop; A →(Failed) Handler | **Succeeded** (Noop ran) |
| Plain | A →(Succeeded) Next | **Failed** |
| Always | A →(Completed) Cleanup | **Succeeded** if Cleanup succeeded (Cleanup is the leaf) |

Write these cases into the expected-behaviour table. Most outcome mistakes are a try-catch rewritten as an asset that fails, or a do-if-else rewritten as one that succeeds.

## Across assets: which edges survive a cut

| ADF edge | Between two assets | Inside one asset |
|---|---|---|
| `Succeeded` | `deps=[upstream]`: the downstream asset does not run when the upstream fails (ADF's Skipped) | Sequential code |
| `Failed` | Not as an asset dependency. When the handler is an alert and the pipeline must still show as failed (do-if-else): `event_automation` (`when: run_status FAILURE` on the pipeline's job, `then: teams` / `email` / `webhook`), `failure_alert_sensor` (per asset), or a hand-written `@dg.run_failure_sensor`; otherwise keep both in one asset | `try` / `except`, through the activity runner below |
| `Completed` | Not as an asset dependency | `try` / `finally`, through the activity runner |
| `Skipped` | Not as an asset dependency | The activity runner |

A run-failure sensor changes the outcome only in one way: the run is failed and the handler runs afterwards, in its own sensor tick. That matches a do-if-else whose handler is a notification. It does not match a try-catch (the pipeline succeeded): keep a try-catch inside one asset that catches, runs the handler and returns success, and record what was caught as metadata.

## Keeping ADF statuses inside one asset

When a pipeline (or the part of it inside one asset) has `Failed`, `Skipped` or `Completed` edges, run its activities through a small runner that applies the dependency rule and the leaf rule. Each activity is a plain function that takes the outputs so far and returns its own output (ADF's `activity('X').output`). Copy this into the project (for example `defs/shared/adf_flow.py`) and test it with the pipeline's cases:

```python
"""ADF dependency conditions and the leaf rule for activities run inside one asset."""
from typing import Callable

SUCCEEDED, FAILED, SKIPPED = "Succeeded", "Failed", "Skipped"


def _met(status: str, conditions: list) -> bool:
    return any(status == c or (c == "Completed" and status in (SUCCEEDED, FAILED)) for c in conditions)


def run_activities(activities: list, log: Callable = print, status: dict = None, errors: dict = None) -> tuple:
    """activities: [(name, fn, {upstream: [conditions]})] in dependency order; fn(outputs) returns the activity's output.
    Returns (statuses, outputs, errors, failed): `failed` is the scope's outcome by ADF's leaf rule. Pass your own empty
    `status` and `errors` dicts when an activity reads another's status or error message."""
    status, errors = {} if status is None else status, {} if errors is None else errors
    outputs, parents = {}, {}
    for name, fn, deps in activities:
        parents[name] = list(deps)
        if not all(_met(status[u], conds) for u, conds in deps.items()):
            status[name] = SKIPPED
            log(f"{name}: Skipped")
            continue
        try:
            outputs[name] = fn(outputs)
            status[name] = SUCCEEDED
        except Exception as e:                      # an activity failure is a status, as in ADF
            status[name], errors[name] = FAILED, e
            log(f"{name}: Failed: {e}")
    used = {u for p in parents.values() for u in p}

    def judged_failed(n: str) -> bool:
        if status[n] == SKIPPED:
            return any(judged_failed(p) for p in parents[n])
        return status[n] == FAILED

    failed = any(judged_failed(n) for n in status if n not in used)
    return status, outputs, errors, failed
```

The asset calls it, records the statuses, and fails exactly when ADF's pipeline would:

```python
status, outputs, errors, failed = run_activities([...], log=context.log.info)
context.add_output_metadata({"activities": dg.MetadataValue.json(status)})
if failed:
    first = next(iter(errors.values()), None)
    raise dg.Failure(description=f"pipeline failed (leaf rule): {first}", metadata={"activities": dg.MetadataValue.json(status)})
```

Retries per activity: wrap the function (`for attempt in range(retry + 1)`, sleeping `retryIntervalInSeconds` between tries), since the asset's own `RetryPolicy` would rerun every activity. Say which in the decision record.

Fallback to plain Python (`if`, `try`/`except`) is fine for a two-activity try-catch; say `fallback to plain Python: <reason>` in the decision record.

## ForEach, Until, If Condition, Switch, Filter

- **ForEach.** `items` is an expression evaluated once; `item()` is the current element. `isSequential: true`: a `for` loop. Otherwise (the *documented* default) a `concurrent.futures.ThreadPoolExecutor(max_workers=min(batchCount or 20, 50))`. The body is its own scope: run its activities with `run_activities` and treat the iteration as failed by the leaf rule. Run every iteration and fail the ForEach after if any failed (*unverified*; declare it). Variables set inside a parallel ForEach race in ADF too; do not "fix" that silently.
  - When each item is its own data product (a table per item), use a fan-out instead: `dynamic_fanout_asset`, `DynamicOut` ops with `.map()` in a `graph_asset`, or dynamic partitions with one partition per item. Say which.
- **Until.** Do-until: run the body, then evaluate `expression`; stop when it is true. `timeout` defaults to 7 days (*documented*); fail at the timeout. An inner activity failure does not stop the loop (*documented*).
- **If Condition.** Evaluate `expression` (must be a boolean); run `ifTrueActivities` or `ifFalseActivities` as a scope. The If activity fails when the chosen scope fails by the leaf rule. An empty branch succeeds.
- **Switch.** Evaluate `on` (a string); run the first case whose `value` equals it, else `defaultActivities`.
- **Filter.** `items` and `condition` (with `item()`): output `{"ItemsCount": n, "FilteredItemsCount": k, "Value": [...]}`.
- **Wait.** `time.sleep(waitTimeInSeconds)`. In tests, patch `time.sleep`.
- **Fail.** `raise dg.Failure(description=message, metadata={"errorCode": errorCode})` inside the runner, so the leaf rule decides the outcome.
- **SetVariable / AppendVariable.** A dict of variables local to the run (`vars["v"] = ...`, `vars["log"].append(...)`); defaults from the pipeline's `variables`. `pipelineReturnValue` is the asset's return value or metadata.

## Execute Pipeline

| ADF | Dagster | Notes |
|---|---|---|
| `waitOnCompletion: true`, the child is also triggered on its own or is a data product | The child pipeline is its own unit; the parent's later assets depend on the child's assets (`deps`), and the job selects both | The child runs once per parent run, upstream; its failure stops the parent's dependents, as ADF's Succeeded edge does |
| The parent passes `parameters` from its own run, or reads `@activity('X').output.pipelineReturnValue` | Call the child's activity function directly inside the parent's asset (`from ..child import run_child`), passing the parameters | Shared code, one asset |
| `waitOnCompletion: false` | A separate run: a sensor requests the child's job, or `event_automation` with `when: run_status STARTED` (or `SUCCESS`) on the parent's job and `then: launch_job` | The parent does not see the child's outcome: declare it. The child starts when the parent's run starts or ends, not at the activity's place in the order: declare it |

A pipeline called from several parents with different parameters: one child function, called by each.

## Policies: retries, timeouts, inactive activities

- `policy.retry`, `policy.retryIntervalInSeconds` (default 30): `dg.RetryPolicy(max_retries=retry, delay=retryIntervalInSeconds)` on the asset when the activity is its own asset; per-activity retries inside the runner otherwise.
- `policy.timeout` (`d.hh:mm:ss`, default 12 hours): `op_tags={"dagster/max_runtime": seconds}` (enforced only with run monitoring), or a deadline checked in poll loops. The full edition enforces timeouts under 12 hours per activity (the attempt fails and its retries apply) and leaves the 12-hour default unenforced. A Python call cannot be stopped mid-way, so work it started may still finish: declare it.
- `state: Inactive` with `onInactiveMarkAs` (Succeeded by default, Failed, Skipped): the activity does not run; in the runner give it a function that returns `None` (Succeeded), raises (Failed), or put it in the list with a condition that cannot be met (Skipped). Its header line is `dropped: inactive in ADF (marked <status>)`.
- `secureInput` / `secureOutput`: never log or record those values in metadata.

## Expressions

A string that starts with `@` (not `@@`) or contains `@{...}` is an expression, with or without the `{"value": ..., "type": "Expression"}` wrapper; `@@` is a literal `@`. Parameter, variable and activity names match ignoring case. Evaluate every expression in Python, in the asset (never leave `@...` in code or YAML).

| ADF | Python |
|---|---|
| `pipeline().parameters.x` | `config.x` (a `dg.Config` field with the same name and default) |
| `pipeline().globalParameters.x` | `os.environ["ADF_GLOBAL_X"]`, typed like the factory's value |
| `pipeline().Pipeline`, `pipeline().DataFactory` | the pipeline name, the factory name (literals) |
| `pipeline().RunId` | `context.run_id` |
| `pipeline().TriggerTime`, `trigger().scheduledTime`, `trigger().startTime` | the `dagster/scheduled_execution_time` run tag when a schedule started the run, else now (UTC) |
| `pipeline().TriggerType`, `pipeline().TriggerName` | `"ScheduleTrigger"` and the schedule name when `context.run.tags` has `dagster/schedule_name`, else `"Manual"` |
| `trigger().outputs.windowStartTime` / `windowEndTime` | `context.partition_time_window.start` / `.end` |
| `triggerBody().fileName` / `.folderPath` | run config set by the sensor's `run_config_template` |
| `variables('v')` | `vars["v"]` |
| `activity('A').output.x` | `outputs["A"]["x"]` (the value A's function returned); `activity('A').status` → `status["A"]`; `.error.message` → `str(errors["A"])` |
| `item()` | the loop variable |
| `@{expr}` inside text | an f-string over `adf_str(value)` (a bare f-string writes `None` and a Python repr where ADF writes an empty string and JSON; ADF does write `True`: expressions.md) |
| `concat`, `replace`, `split`, `join`, `toLower`, `toUpper`, `trim`, `substring(s, start, len)`, `indexOf`, `length`, `empty`, `first`, `last`, `coalesce`, `createArray`, `union`, `take`, `skip`, `range(start, count)` | the Python equivalents. *Documented*: `contains` and `replace` are case-sensitive; `startsWith`, `endsWith` and `indexOf` are not |
| `equals`, `not`, `and`, `or`, `if`, `greater`, `greaterOrEquals`, `less`, `lessOrEquals` | operators |
| `add`, `sub`, `mul`, `div` (integer division on integers), `mod`, `min`, `max` | operators; `div(7, 2)` is 3, and negatives cut toward zero: `div(-7, 2)` is -3 and `mod(-7, 3)` is -1 (not `//` and `%`) |
| `string`, `int`, `float`, `bool`, `json`, `base64`, `base64ToString`, `uriComponent`, `guid` | `adf_str` (not `str`), `int`, `float`, a bool parse (`'true'` / `'false'` ignoring case, else an error), `json.loads`, `base64`, `urllib.parse.quote(s, safe="")`, `uuid.uuid4()` |
| `utcnow()` | `datetime.now(timezone.utc)` (better: the trigger time above, so reruns are stable) |
| `formatDateTime(t, 'yyyy-MM-dd')` | `adf_date(t, 'yyyy-MM-dd')` from expressions.md (.NET custom and standard formats; the default `o` has seven fractional digits). Date functions return text, not datetimes |
| `addDays`, `addHours`, `addMinutes`, `addSeconds`, `addToTime`, `subtractFromTime`, `startOfDay`, `startOfHour`, `startOfMonth`, `dayOfMonth`, `dayOfYear` | `timedelta` / `replace`; `dayOfWeek` counts Sunday as 0 (`(d.weekday() + 1) % 7`) |
| `convertFromUtc`, `convertTimeZone` with a Windows zone | `zoneinfo.ZoneInfo` after mapping the name (mapping.md); JUDG |
| `xml`, `xpath`, binary conversions | JUDG: no stub-free translation; defer or port by hand |

Date functions in ADF work in UTC; keep it.

**More detail** in [expressions.md](expressions.md): each activity's output shape (what `activity('X').output...` reads), how ADF turns `null`, numbers and objects into text (unlike Python's `str()`), the functions and system variables not listed here, .NET date formats, and a copy-in helper module (`adf_str`, `parse_dt`, `net_format`, `adf_date`).
