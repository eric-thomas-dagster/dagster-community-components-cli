"""Removal safety: when may the converter elide a task, and the Dataproc cluster-lifecycle collapse built on it.

A task is elided (not emitted as its own asset) only when nothing in the DAG can observe that it is gone. `removal_verdict` is the general gate, usable for any elided task:
it returns the reasons the task must stay (blockers) and the differences that are acceptable but must be said (flags). It never decides silently: the caller keeps the task and
puts the blockers in the report, or elides it and puts the flags in the report.

A task may be removed only if, outside the group of tasks removed or folded together with it:
  1. no other task reads its output (an XCom reference, `.output`, a `task_ids=` pull, or its task id named in any argument),
  2. it has no outlets or inlets (an asset it publishes is a data product),
  3. its trigger rule is one of `ok_rules` (default `all_success`; a delete step may also use `all_done`, `flag_rules` are allowed with a caveat),
  4. no downstream task has a trigger rule that depends on its state (`one_failed`, `all_done`, `none_failed`, ... would run differently without it),
  5. it has no callbacks, SLA, pool or mapping that would be dropped,
  6. no names it owns (a cluster name) are referenced by a task outside the group,
  7. no task outside the group runs between it and the other members of the group (a side effect inside the lifecycle), and no task is downstream of the first member but outside
     the group and not downstream of the last (a task that runs while the resource exists).

`collapse_dataproc` applies the gate to create-cluster -> job submit(s) -> delete-cluster. The result is not "the cluster is assumed to exist": the cluster is still created and
deleted, inside the same asset step as the jobs (create before the first job, delete in a `finally` after the last, which is what an ALL_DONE delete does), so there is no
cross-task cluster state left to lose. Where any condition fails the three kinds of task stay as they are and the reason is in the report.
"""
from __future__ import annotations

import copy
import re
from typing import Any

CLUSTER_CREATE = "DataprocCreateClusterOperator"
CLUSTER_DELETE = "DataprocDeleteClusterOperator"
JOB_SUBMIT = "DataprocSubmitJobOperator"
_BOOKKEEPING = {"task_id", "upstream", "downstream"}
_DROPPED_FIELDS = ("callback_fns", "callbacks", "sla_s", "pool")


def _strings(v: Any):
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield from _strings(k)
            yield from _strings(x)
    elif isinstance(v, (list, tuple, set)):
        for x in v:
            yield from _strings(x)


def _mentions(t: dict[str, Any], word: str, *, exact_token: bool) -> bool:
    """Does any value of task t (other than its own id and edges) hold `word`? A task id is matched as a whole token, a name as a substring."""
    rx = re.compile(rf"(?<![\w-]){re.escape(word)}(?![\w-])") if exact_token else None
    for k, v in t.items():
        if k in _BOOKKEEPING:
            continue
        for s in _strings(v):
            if (rx.search(s) if rx else word in s):
                return True
    return False


def _graph(dag: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]]]:
    tasks = {t["task_id"]: t for t in dag["tasks"]}
    down: dict[str, set[str]] = {k: set() for k in tasks}
    for k, t in tasks.items():
        for u in t.get("upstream") or []:
            if u in down:
                down[u].add(k)
    return tasks, down


def _reach(start: str, edges: dict[str, set[str]]) -> set[str]:
    seen, stack = set(), list(edges.get(start, ()))
    while stack:
        x = stack.pop()
        if x not in seen:
            seen.add(x)
            stack += list(edges.get(x, ()))
    return seen


def removal_verdict(dag: dict[str, Any], tid: str, group: set[str], *, names: tuple[str, ...] = (), first: str | None = None, last: str | None = None,
                    ok_rules: tuple[str, ...] = ("all_success",), flag_rules: tuple[str, ...] = ()) -> tuple[list[str], list[str]]:
    """(blockers, flags) for removing task `tid` together with the other tasks of `group` (see the module text for the conditions).
    `first` / `last`: the group members that open and close the region the task belongs to (condition 7); omitted, that condition is not checked."""
    tasks, down = _graph(dag)
    t = tasks[tid]
    blockers: list[str] = []
    flags: list[str] = []
    others = [o for k, o in tasks.items() if k not in group]
    readers = [o["task_id"] for o in others if _mentions(o, tid, exact_token=True)]
    if readers:
        blockers.append(f"task(s) {', '.join(readers)} read the output of `{tid}` or name it")
    if t.get("outlets") or t.get("inlets"):
        blockers.append(f"`{tid}` declares outlets or inlets (an asset it publishes or reads)")
    rule = t.get("trigger_rule") or "all_success"
    if rule in flag_rules:
        flags.append(f"`{tid}` has trigger_rule={rule}")
    elif rule not in ok_rules:
        blockers.append(f"`{tid}` has trigger_rule={rule}, which other tasks may depend on")
    dependent = [d for d in sorted(down.get(tid, ())) if d not in group and (tasks[d].get("trigger_rule") or "all_success") != "all_success"]
    if dependent:
        blockers.append(f"downstream task(s) {', '.join(dependent)} have a trigger rule that depends on the state of `{tid}`")
    dropped = [f for f in _DROPPED_FIELDS if t.get(f)] + (["mapping"] if t.get("is_mapped") else [])
    if dropped:
        blockers.append(f"`{tid}` has {', '.join(dropped)}, which would be dropped")
    for nm in names:
        users = [o["task_id"] for o in others if _mentions(o, nm, exact_token=False)]
        if users:
            blockers.append(f"`{nm}` is also named by task(s) {', '.join(users)}")
    if first and last:
        region = _reach(first, down) & ({last} | {k for k in tasks if last in _reach(k, down)})
        outside = sorted(k for k in region if k not in group)
        if outside:
            blockers.append(f"task(s) {', '.join(outside)} run between `{first}` and `{last}` and are not part of the lifecycle")
        after_last = _reach(last, down)
        parallel = sorted(k for k in _reach(first, down) if k not in group and k not in region and k not in after_last)
        if parallel:
            blockers.append(f"task(s) {', '.join(parallel)} run while the resource exists but are not upstream of `{last}`")
    return blockers, flags


def _dp_ident(t: dict[str, Any]) -> tuple[Any, Any, Any, Any]:
    a = t.get("args") or {}
    name = a.get("cluster_name") if t["type"] != JOB_SUBMIT else ((a.get("job") or {}).get("placement") or {}).get("cluster_name") if isinstance(a.get("job"), dict) else None
    return a.get("project_id"), a.get("region"), a.get("gcp_conn_id") or "google_cloud_default", name


def collapse_dataproc(dag: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """Fold create-cluster -> job submit(s) -> delete-cluster lifecycles into their job steps where the removal gate allows it.

    Returns (dag, collapsed, kept). The returned DAG has the create and delete tasks removed (edges rewired) and the first / last job task marked with `_dp_fold`:
    {"create": <task>, "delete": <task>, "flags": [...]} on the first job (create) and the last (delete). `collapsed` / `kept` are report rows:
    {"cluster", "tasks", "reason"|"flags"}. A DAG with no create-cluster task is returned unchanged."""
    tasks, down = _graph(dag)
    creates = [t for t in dag["tasks"] if t["type"] == CLUSTER_CREATE]
    collapsed: list[dict[str, Any]] = []
    kept: list[dict[str, Any]] = []
    removed: dict[str, dict[str, Any]] = {}
    marks: dict[str, dict[str, Any]] = {}
    for c in creates:
        ident = _dp_ident(c)
        cname = ident[3]
        label = {"cluster": cname if isinstance(cname, str) else None, "tasks": [c["task_id"]]}
        if not (isinstance(cname, str) and cname and all(isinstance(x, str) and x for x in ident[:2])):
            kept.append({**label, "reason": "the cluster name, project or region is not a literal string on the create task"})
            continue
        same = [t for t in dag["tasks"] if t["type"] in (JOB_SUBMIT, CLUSTER_DELETE) and _dp_ident(t) == ident]
        deletes = [t for t in same if t["type"] == CLUSTER_DELETE]
        jobs = [t for t in same if t["type"] == JOB_SUBMIT]
        label["tasks"] = [c["task_id"], *[j["task_id"] for j in jobs], *[d["task_id"] for d in deletes]]
        if len(deletes) != 1 or not jobs:
            kept.append({**label, "reason": f"expected one create, at least one job submit and one delete for the cluster `{cname}` (found {len(jobs)} job(s), {len(deletes)} delete(s))"})
            continue
        if len([x for x in creates if _dp_ident(x) == ident]) != 1:
            kept.append({**label, "reason": f"the cluster `{cname}` is created by more than one task"})
            continue
        d = deletes[0]
        cid, did = c["task_id"], d["task_id"]
        jids = [j["task_id"] for j in jobs]
        group = {cid, did, *jids}
        why: list[str] = []
        flags: list[str] = []
        order = sorted(jids, key=lambda j: len(_reach(j, down)), reverse=True)
        if not all(j in _reach(cid, down) for j in jids) or did not in _reach(order[-1], down) or any(did not in _reach(j, down) for j in jids):
            why.append("the jobs are not all downstream of the create and upstream of the delete")
        if any(order[i + 1] not in _reach(order[i], down) for i in range(len(order) - 1)):
            why.append("the jobs on the cluster do not run one after another (parallel jobs: the delete cannot be folded into one step)")
        if cid in removed or did in removed:
            why.append("the task already belongs to another collapsed lifecycle")
        bc, fc = removal_verdict(dag, cid, group, names=(cname,), first=cid, last=did)
        bd, fd = removal_verdict(dag, did, group, names=(cname,), ok_rules=("all_done",), flag_rules=("all_success",))
        why += bc + bd
        flags += fc + fd
        if any(t.get("is_setup") or t.get("is_teardown") for t in (c, d)):
            flags.append("setup/teardown markers on the create/delete are replaced by the try/finally of the folded step")
        if c.get("retries") or d.get("retries"):
            flags.append("retries on the create or delete task are dropped (create is idempotent; delete succeeds when the cluster is absent)")
        if any(j.get("retries") for j in jobs):
            flags.append("a job retry re-runs the whole folded step: the cluster is deleted after a failed attempt and created again for the retry")
        if "{{" in cname or "{%" in cname:
            flags.append("the cluster name is a template: it is rendered once per step, so create, job and delete agree only if the template does not change within the run")
        if why:
            kept.append({**label, "reason": "; ".join(dict.fromkeys(why))})
            continue
        removed[cid], removed[did] = c, d
        marks.setdefault(order[0], {})["create"] = c
        marks.setdefault(order[-1], {})["delete"] = d
        marks[order[0]].setdefault("flags", [])
        marks[order[-1]].setdefault("flags", [])
        for k in (order[0], order[-1]):
            marks[k]["flags"] = list(dict.fromkeys([*marks[k]["flags"], *flags]))
        collapsed.append({**label, "flags": flags})
    if not removed:
        return dag, collapsed, kept
    new = copy.deepcopy(dag)
    gone = set(removed)
    for t in new["tasks"]:
        up: list[str] = []
        for u in t.get("upstream") or []:
            up += (removed[u].get("upstream") or []) if u in gone else [u]
        t["upstream"] = [u for u in dict.fromkeys(up) if u not in gone and u != t["task_id"]]
    new["tasks"] = [t for t in new["tasks"] if t["task_id"] not in gone]
    ids = {t["task_id"] for t in new["tasks"]}
    for t in new["tasks"]:
        t["downstream"] = [o["task_id"] for o in new["tasks"] if t["task_id"] in o["upstream"]]
        if t["task_id"] in marks:
            t["_dp_fold"] = {k: copy.deepcopy(v) for k, v in marks[t["task_id"]].items()}
    assert all(u in ids for t in new["tasks"] for u in t["upstream"])
    return new, collapsed, kept
