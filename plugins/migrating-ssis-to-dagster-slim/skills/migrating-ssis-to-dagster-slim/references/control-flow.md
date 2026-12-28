# Control flow, outcomes and event handlers

How SSIS decides what runs and whether a package failed, and the Dagster shapes that keep it. Check every Dagster name with `dagster-expert` for your version.

## Contents

- [Precedence constraints](#precedence-constraints)
- [The package's outcome](#the-packages-outcome)
- [Event handlers](#event-handlers)
- [Across assets: which constraints survive a cut](#across-assets-which-constraints-survive-a-cut)
- [Keeping SSIS statuses inside one asset](#keeping-ssis-statuses-inside-one-asset)
- [Containers and loops](#containers-and-loops)
- [Execute Package](#execute-package)
- [Transactions, checkpoints, logging, parallelism](#transactions-checkpoints-logging-parallelism)

## Precedence constraints

Each `DTS:PrecedenceConstraint` in a container joins `DTS:From` to `DTS:To`:

- `DTS:Value`: `0` Success (the default when absent), `1` Failure, `2` Completion (Success or Failure).
- `DTS:EvalOp`: `2` Constraint only (the default), `1` Expression only, `3` Expression **and** Constraint, `4` Expression **or** Constraint; `DTS:Expression` holds the expression.
- `DTS:LogicalAnd`: `True` means a task with several incoming constraints runs only when **all** are satisfied; `False` means **any** one. SSDT writes it on every constraint; when it is absent, treat it as `True` (the designer's default) and mark it *inferred*.

Rules to keep:

- A task whose incoming constraints are not satisfied does not run: its status is **NotRun**, and a NotRun task satisfies no constraint, so everything that depends only on it is NotRun too.
- A constraint expression that evaluates to NULL fails the package.
- A **disabled** task (`DTS:Disabled="True"`) does not run and counts as **Success** for its constraints.
- Tasks with no incoming constraint start when their container starts. SSIS runs independent tasks in parallel (up to `MaxConcurrentExecutables`); a rewrite in one asset runs them one after another in package order unless you add a thread pool: declare it.

## The package's outcome

Every container (the package, a Sequence, a loop iteration) counts errors against its `MaximumErrorCount` (`DTS:MaxErrorCount`, default 1):

- **Every task failure counts, even one a Failure constraint goes on to handle.** So with the default of 1, a package whose task fails and whose Failure path runs and succeeds still **fails** at the end. Packages that "handle" errors this way set MaximumErrorCount higher (on the package and every container in between, since errors count against each ancestor).
- When the count reaches MaximumErrorCount the container fails (SSIS logs warning `DTS_W_MAXIMUMERRORCOUNTREACHED`); a container that fails is one more failure for its parent.
- A task that fails a constraint expression's NULL check, or a cycle in the constraints, fails the container regardless.
- SSIS counts error *events*, and one task can raise several; the runner below counts one per failed task. Declare it when a package relies on a count above 1.
- `MaximumErrorCount` 0: *unverified* (commonly described as unlimited); ask, or read the execution history.
- `FailPackageOnFailure` / `FailParentOnFailure` on a task fail the package or parent at once: model them by raising out of the runner.

Write these cases into the expected-behaviour table. The commonest mistake is a Failure path rewritten as `try/except` that makes the package succeed.

| Pattern | Shape | A fails, MaxErrorCount 1: package |
|---|---|---|
| Plain | A →(Success) B | **Failure** (B NotRun) |
| Failure path | A →(Success) B; A →(Failure) Alert | **Failure** (Alert runs; the error still counts) |
| Failure path, MaxErrorCount 2 | same | **Success** if Alert succeeded |
| Always | A →(Completion) Cleanup | **Failure** (Cleanup runs) |
| Disabled | A disabled →(Success) B | **Success** (A counts as success; B runs) |

## Event handlers

`DTS:EventHandlers` hang on the package, a container or a task. The events that matter: `OnError` (each error, with `System::ErrorCode`, `System::ErrorDescription`, `System::SourceName` = the failing task), `OnTaskFailed`, `OnWarning`, `OnPreExecute` and `OnPostExecute` (around every executable, including containers and the package itself), `OnInformation`, `OnVariableValueChanged`.

- **Bubbling.** An event raised by a task runs the handlers of that task, then of each enclosing container, then of the package: innermost out. A handler that sets `System::Propagate` to False stops the bubbling at its level.
- An `OnPreExecute` / `OnPostExecute` handler on the package fires for the package **and for every task and container inside it** (`System::SourceName` tells them apart). Rewrites that run it only once are wrong; check `SourceName` the way the handler does.
- A handler is itself a container: its tasks have their own constraints, and a failing handler task is an error too.
- A failing container: the runner below fires `OnError` / `OnTaskFailed` for the failing task, then again for each container that fails because of it (a container is a task in its parent's runner), and `run_package` once more for the package, which is what the full edition's runtime does. Whether SSIS itself raises that second event is *unverified*: read `catalog.event_messages` for a failed run when a handler's count matters, and when it must fire once per task error, have the handler skip a `source` that is a container or the package. Declare which.

In Dagster, keep handlers inside the asset or op with the task runner. A package-level `OnError` or `OnTaskFailed` handler that only notifies can instead be a run-failure sensor (`@dg.run_failure_sensor(monitored_jobs=[...])`, or `event_automation` with a `run_status` FAILURE trigger and an `email` action) when its output is not needed by the package and its once-per-run firing (not once per error) is acceptable: declare it.

## Across assets: which constraints survive a cut

| SSIS | Between two assets | Inside one asset or op |
|---|---|---|
| Success, no expression | `deps=[upstream]`: the downstream asset does not run when the upstream fails (SSIS's NotRun) | Sequential code |
| Failure | Not as an asset dependency. A run-failure sensor or `event_automation` when the target only notifies and the package still fails | The task runner |
| Completion | Not as an asset dependency | The task runner (`try` / `finally` for a single pair) |
| Any constraint with an expression | Not as an asset dependency | The task runner |
| Package or container event handlers | Not across assets | The task runner |

## Keeping SSIS statuses inside one asset

When a package (or the part of it inside one asset or op) has Failure or Completion constraints, constraint expressions, event handlers or a MaximumErrorCount above 1, run its tasks through a small runner that applies these rules. Each task is a plain function of the package variables (`v`, a dict). Copy this into the project (for example `defs/shared/ssis_flow.py`) and test it with the package's cases:

```python
"""SSIS precedence constraints, MaximumErrorCount and event handlers for tasks run inside one asset or op."""
from typing import Callable

SUCCESS, FAILURE, COMPLETION = 0, 1, 2                                         # DTS:Value
EXPRESSION, CONSTRAINT, EXPRESSION_AND_CONSTRAINT, EXPRESSION_OR_CONSTRAINT = 1, 2, 3, 4   # DTS:EvalOp


def constraint(frm: str, to: str, value: int = SUCCESS, eval_op: int = CONSTRAINT, expr: Callable = None, logical_and: bool = True) -> dict:
    return {"from": frm, "to": to, "value": value, "eval_op": eval_op, "expr": expr, "and": logical_and}


def _satisfied(c: dict, status: str, v: dict) -> bool:
    if status == "NotRun":
        return False
    by_status = {SUCCESS: status == "Success", FAILURE: status == "Failure", COMPLETION: True}[c["value"]]
    if c["eval_op"] == CONSTRAINT:
        return by_status
    ev = c["expr"](v)
    if ev is None:
        raise RuntimeError(f"precedence constraint {c['from']} -> {c['to']}: the expression evaluated to NULL")
    return {EXPRESSION: bool(ev), EXPRESSION_AND_CONSTRAINT: by_status and bool(ev), EXPRESSION_OR_CONSTRAINT: by_status or bool(ev)}[c["eval_op"]]


def fire(handlers: list, event: str, source: str, v: dict, error: Exception = None) -> None:
    """Run the event's handlers from the innermost container out. A handler is fn(source, error, v);
    returning False stops the bubbling (System::Propagate = False)."""
    for hs in reversed(handlers):
        h = hs.get(event)
        if h is not None and h(source, error, v) is False:
            break


def run_tasks(tasks: list, constraints: list, v: dict, max_errors: int = 1, handlers: list = (), disabled: set = frozenset(),
              log: Callable = print, status: dict = None, own: dict = None) -> dict:
    """tasks: [(name, fn)] in package order, fn(v) does the work. handlers: the enclosing containers' handler dicts, outermost first
    ({"OnError": fn, "OnTaskFailed": fn, ...}). own: {task: handler dict} for handlers on a task or container itself, which also see
    its own events. Fills and returns `status` ({task: "Success" | "Failure" | "NotRun"}); raises the first error at the end when the
    container's error count reaches max_errors (a failure a Failure constraint handled still counts)."""
    status = {} if status is None else status
    own = own or {}
    errors, first = 0, None
    incoming = {}
    for c in constraints:
        incoming.setdefault(c["to"], []).append(c)
    fns, pending = dict(tasks), [n for n, _ in tasks]
    while pending:
        ready = [n for n in pending if all(c["from"] in status for c in incoming.get(n, []))]
        if not ready:
            raise RuntimeError(f"precedence constraints form a cycle among {pending}")
        n = ready[0]
        pending.remove(n)
        ins = incoming.get(n, [])
        if ins:
            oks = [_satisfied(c, status[c["from"]], v) for c in ins]
            if not (all(oks) if all(c["and"] for c in ins) else any(oks)):
                status[n] = "NotRun"
                log(f"{n}: NotRun")
                continue
        if n in disabled:
            status[n] = "Success"
            log(f"{n}: disabled (counts as success)")
            continue
        hs = [*handlers, own[n]] if n in own else handlers
        fire(hs, "OnPreExecute", n, v)
        try:
            fns[n](v)
            status[n] = "Success"
        except Exception as e:                       # a task failure is a status, as in SSIS
            status[n], errors, first = "Failure", errors + 1, first or e
            log(f"{n}: Failure: {e}")
            fire(hs, "OnError", n, v, e)
            fire(hs, "OnTaskFailed", n, v, e)
        fire(hs, "OnPostExecute", n, v)
    if first is not None and errors >= max_errors:
        raise first
    return status


def run_package(name: str, body: Callable, v: dict, handlers: dict = None):
    """The package is an executable too: its handlers see its own OnPreExecute / OnPostExecute (and OnError / OnTaskFailed when it
    fails), besides every event inside it. body() runs the top-level run_tasks with handlers=[handlers]."""
    hs = [handlers] if handlers else []
    fire(hs, "OnPreExecute", name, v)
    try:
        return body()
    except Exception as e:
        fire(hs, "OnError", name, v, e)
        fire(hs, "OnTaskFailed", name, v, e)
        raise
    finally:
        fire(hs, "OnPostExecute", name, v)
```

The asset or op calls it, records the statuses, and fails exactly when SSIS's package would:

```python
v = {"User::FilePath": config.file_path, "User::HeaderOk": False, "System::StartTime": start}
statuses = {}
try:
    run_tasks([...], [constraint("Check File Header", "Mail Operator", FAILURE)], v,
              handlers=[{"OnError": log_error}], log=context.log.info, status=statuses)
except Exception as e:
    raise dg.Failure(description=f"package failed: {e}", metadata={"tasks": dg.MetadataValue.json(statuses)}) from e
context.add_output_metadata({"tasks": dg.MetadataValue.json(statuses)})
```

Passing `status` in keeps the statuses when the package fails, so the failure carries them; [examples.md](examples.md) tests both cases.

A container (Sequence, a loop body) is a task whose function calls `run_tasks` for its children with its own `max_errors` and its handlers appended to the parent's list (`handlers=[*parent_handlers, {...}]`); pass the same dict as `own={"<container>": {...}}` in the parent's call so the container's handlers also see the container's own events. When the child raises, the container counts as one failed task in its parent. Use `run_package` when a package-level handler reacts to the package's own `OnPreExecute` / `OnPostExecute` (`System::SourceName` is the package name).

Fallback to plain Python (`try` / `except` / `finally`) is fine for a single Failure or Completion pair with no handlers; say `fallback to plain Python: <reason>` in the decision record, and make sure the package still fails where SSIS's would.

## Containers and loops

- **Sequence.** A group of tasks with its own constraints, MaximumErrorCount and handlers: `run_tasks` for its children. A disabled container disables everything inside.
- **For Loop.** `InitExpression` once; then while `EvalExpression` is true: the body, then `AssignExpression`. A NULL `EvalExpression` fails. Expressions are SSIS expressions ([expressions.md](expressions.md)).
- **Foreach Loop.** The enumerator gives the items; `ForEachVariableMappings` assign item values to variables by `ValueIndex` (0-based) before each iteration.
  - *File enumerator:* folder, file spec (`*.csv`), retrieve full path / name and extension / name only, traverse subfolders. SSIS takes the file system's order; sort by path and declare it.
  - *ADO enumerator:* the rows of an object variable a full-result-set Execute SQL filled (first table), each row a list of values. Only `EnumType` EnumerateRowsInFirstTable is this simple; other modes (all tables, a table's rows per table): JUDG.
  - *From Variable* / *Item* enumerators: a list (Item rows are typed by their columns' data types).
  - A `ValueIndex` past the end of a row fails the loop.
  - Property expressions on the enumerator (a folder from a parameter) are evaluated before the loop.
  - NodeList, SMO, Azure Blob and other enumerators: JUDG (rewrite the listing by hand) or REDESIGN.
- A loop body's failure counts against the loop container's MaximumErrorCount; whether the loop continues after a failed iteration follows that count (the full edition stops the loop when one iteration's errors reach it). When each item is its own data product, consider dynamic partitions or a fan-out instead, and say so.

## Execute Package

| SSIS | Dagster | Notes |
|---|---|---|
| Project reference to a package in the same project, parameters assigned from the parent's variables | Call the child's function inline (`from ..child import run_child`) with the assigned values | Same process and run, as SSIS runs it in the parent's process by default. `ExecuteOutOfProcess` is not reproduced |
| The child writes a data product the parent's later tasks read, and is also run on its own | The child is its own unit; the parent's later assets depend on the child's assets | A parameter that changes what the child does keeps it inline instead |
| A reference to a package outside the project (package path, SQL Server msdb) | Migrate that project too, or keep it on SSISDB through `ssis_workspace` | JUDG |

Migrate a child before its parents. A child that fails fails the Execute Package task in the parent, which then follows the parent's constraints and MaximumErrorCount.

## Transactions, checkpoints, logging, parallelism

- **Transactions** (`TransactionOption` Required / Supported on containers, MSDTC): not reproduced. When a package relies on one (a Sequence of SQL tasks that must commit together), put those statements in one database transaction in one asset, or declare the loss.
- **Checkpoints** (`SaveCheckpoints`, restart from the failed task): not reproduced; Dagster's re-execution from failure covers assets, not tasks inside one asset. Declare it.
- **Logging providers** and custom `OnPreExecute` / `OnPostExecute` logging to tables: the run's events replace them; keep the handler only when something reads the log table.
- **Parallelism** (`MaxConcurrentExecutables`, independent branches): one asset runs tasks one after another; separate assets run in parallel under Dagster's executor.

## A job of ops on `task_graph_job`

A package that persists nothing, has only Success constraints (`LogicalAnd` true) and Completion constraints without expressions, no event handlers and MaximumErrorCount 1 on every container, can be a `task_graph_job` instead of one op through the runner: one step per task (`type: command` for Execute Process, `type: python` with `callable_path` for the rest), `depends_on` from the constraints, `trigger_rule: all_success` for Success and `all_done` for Completion (only where the Completion constraint's upstream always runs: `all_done` also runs after a step that never started because its own upstream failed, where SSIS's NotRun satisfies nothing). It runs independent tasks in parallel, as SSIS does, and the job fails when any step fails, as the package does. It has no rule for a Failure constraint, an expression or `LogicalAnd` false (OR): those packages stay on the runner. `cron_schedule` / `execution_timezone` and the `partition_*` fields are on the component.
