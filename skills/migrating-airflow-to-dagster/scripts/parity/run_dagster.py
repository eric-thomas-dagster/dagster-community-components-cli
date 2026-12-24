"""Run ONE route's Dagster output (the converter's module, or a rewrite's project) inside the shared sandbox and record each asset's outcome and value, the structure, and what it left behind.

    python run_dagster.py CONFIG.json
      CONFIG: kind ("converter" | "rewrite"), dag_id, out, timeout_s, sandbox {root, connections, variables, sleep_cap}, repo_root,
              converter: src (the directory that holds the package), pkg (default "pkg")
              rewrite:   project (a Dagster project root), module (optional dotted module that defines the DAG; default: the project's `definitions` module, which is what `dg check defs` loads)

The converter's output is loaded as one code location (its `definitions.py`, or its whole `defs/` folder of DAG folders and `defs.yaml` components; the older one-module-per-DAG
layout is loaded module by module) and the DAG's assets are materialized, as `parity_dg.py` does. A rewrite is loaded the way `dg` loads the project, and its job named after the DAG is executed when there is one
(otherwise every asset is materialized and that is recorded); a rewrite with no asset (a job of ops, for a DAG that persists nothing) runs that job. Besides each asset's outcome, every op's STEP is recorded
(`steps`: state, yielded output values, the steps it reads from) and the ops the route defines (`structure.ops`), so a task mapped to an op is judged by its step. Runs in the interpreter given by the caller: for a rewrite, the project's own virtualenv when it has one.
"""
import importlib
import json
import os
import re
import signal
import sys
import time
import traceback
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
sys.path.insert(0, str(Path(__file__).parent))
import exec_guard as _EG  # noqa: E402  the safety guard: non-loopback network blocked in this process (parity/exec_guard.py)
try:
    _EG.install_from_env()
except _EG.GuardError as _e:
    print(f"refused by the safety guard: {_e}", file=sys.stderr)
    raise SystemExit(4)
from sandbox import Sandbox  # noqa: E402

for _k, _v in (cfg["sandbox"].get("env") or {}).items():          # placeholder values for the variables the converted code reads (safe_eval / run_converted): never a real credential
    os.environ.setdefault(_k, str(_v).replace("{root}", cfg["sandbox"]["root"]))

sb = Sandbox(Path(cfg["sandbox"]["root"]), cfg["sandbox"].get("connections"), cfg["sandbox"].get("variables"), cfg["sandbox"].get("sleep_cap", 0.05), seed=cfg["sandbox"].get("seed"), http_shapes=cfg["sandbox"].get("http_shapes"), plugins=cfg["sandbox"].get("plugins"), moto_server=cfg["sandbox"].get("moto_server"), s3_buckets=cfg["sandbox"].get("s3_buckets"), trace=cfg["sandbox"].get("trace"), environment=cfg["sandbox"].get("environment")).install()          # the project files the DAG reads (`include/...`) are in the route's working directory too, as in Airflow's
for p in cfg.get("pythonpath", []) + cfg["sandbox"].get("pythonpath", []):
    sys.path.insert(0, p)
if cfg.get("repo_root"):
    sys.path.append(cfg["repo_root"])
import dagster as dg  # noqa: E402

if (cfg.get("profile") or {}).get("retry_cap"):
    # profile `retry_cap`, converter route: the same cap Airflow gets (retry delay 0, the retry count kept). Only the WAIT is capped, at execution time: the policies keep their declared `delay`/`backoff`,
    # so the structure recorded below (and compared on the declared retries and delay) is the converter's real output.
    from dagster._core.definitions.policy import RetryPolicy as _RP  # noqa: E402
    _RP.calculate_delay = lambda self, attempt_num: 0                                   # type: ignore[method-assign]
    _rr_init = dg.RetryRequested.__init__

    def _rr_capped(self, max_retries=1, seconds_to_wait=None):
        _rr_init(self, max_retries=max_retries, seconds_to_wait=0 if seconds_to_wait else seconds_to_wait)
    dg.RetryRequested.__init__ = _rr_capped                                             # type: ignore[method-assign]

safe = lambda n: re.sub(r"\W", "_", n) if not re.sub(r"\W", "_", n)[:1].isdigit() else "_" + re.sub(r"\W", "_", n)  # noqa: E731
res = {"dag_id": cfg["dag_id"], "kind": cfg["kind"], "dagster_version": dg.__version__, "state": None, "assets": {}, "error": None, "notes": [], "structure": {}, "checks": [], "observed": None, "load": None}


trace_data = None


def own_executor(job) -> bool:
    """A job that brings its own executor (not one of Dagster's: its creation function is defined outside the `dagster` package), e.g. the registry task_graph_job's wrapper that calls the
    Airflow DAG-level on_success / on_failure callbacks when the run ends. `execute_in_process` always swaps in Dagster's in-process executor, so that executor would never run here although
    it runs in every real deployment (`dg launch`, the UI, a schedule)."""
    fn = getattr(getattr(job, "executor_def", None), "executor_creation_fn", None)
    mod = getattr(fn, "__module__", "") or ""
    return bool(fn) and not (mod == "dagster" or mod.startswith("dagster."))


def run_with_own_executor(job, inst, pk, kwargs):
    """Run the job through `dagster.execute_job` with its own executor, configured in-process (same process, so the sandbox and the trace see every step, as with `execute_in_process`).
    Returns a result with the same reading surface (`success`, `all_events`, `dagster_run`, materialization events) as `execute_in_process`'s."""
    import held_job
    from dagster._core.definitions.reconstruct import build_reconstructable_job
    held_job.JOBS[job.name] = job
    tags = dict(kwargs.get("tags") or {})
    if pk.get("partition_key"):
        tags["dagster/partition"] = pk["partition_key"]
    run_config = dict(kwargs.get("run_config") or {})
    run_config["execution"] = {"config": {"in_process": {}}}
    res["notes"].append("the job has its own executor: ran it with dagster.execute_job (in-process), as a deployment would, so that executor runs")
    with dg.execute_job(build_reconstructable_job("held_job", "get", reconstructable_args=(job.name,)), instance=inst, run_config=run_config, tags=tags,
                        raise_on_error=kwargs.get("raise_on_error", False)) as r_:
        r_.all_events                                                       # read inside the context (the result's output-loading context closes with it)
        # Step outputs load through the IO manager only while the context is open: read them all now and
        # serve later output_for_node calls from that copy (a closed context returns nothing).
        cache = {}
        for e in r_.all_events:
            if e.event_type_value == "STEP_OUTPUT" and e.step_key:
                h = re.sub(r"\[[^\]]*\]$", "", e.step_key)
                name = e.event_specific_data.step_output_handle.output_name
                if (h, name) not in cache:
                    try:
                        cache[(h, name)] = r_.output_for_node(h, name)
                    except Exception as e_:  # noqa: BLE001
                        cache[(h, name)] = e_

        def output_for_node(node_str, output_name="result"):
            v = cache.get((node_str, output_name), KeyError(f"{node_str}.{output_name}"))
            if isinstance(v, Exception):
                raise v
            return v
        r_.output_for_node = output_for_node
        return r_


def fire_run_status_sensors(r_):
    """Airflow's `dag.test()` runs a DAG's `on_success_callback` / `on_failure_callback` when the run ends; the converter writes them as Dagster run-status sensors, which a sensor daemon would fire after the run.
    There is no daemon here, so each run-status sensor whose status is the run's final status is called once with the run's own end event (Dagster's documented test API), inside the traced call, so its calls
    are observed like Airflow's. A sensor that raises is noted, not fatal."""
    try:
        from dagster._core.definitions.run_status_sensor_definition import RunStatusSensorDefinition
    except ImportError:
        return
    final = dg.DagsterRunStatus.SUCCESS if r_.success else dg.DagsterRunStatus.FAILURE
    end = next((e for e in reversed(r_.all_events) if e.event_type_value in ("PIPELINE_SUCCESS", "PIPELINE_FAILURE", "RUN_SUCCESS", "RUN_FAILURE")), None)
    if end is None:
        return
    run = r_.dagster_run
    res["notes"].append("run-status sensors: " + ", ".join(f"{x.name}:{getattr(x, '_run_status', None)}" for x in sensors) + f"; run ended {final.value}") if sensors else None
    for s_ in [x for x in sensors if isinstance(x, RunStatusSensorDefinition) and getattr(x, "_run_status", None) == final]:
        try:
            s_(dg.build_run_status_sensor_context(sensor_name=s_.name, dagster_event=end, dagster_instance=inst, dagster_run=run))
            res["notes"].append(f"fired the run-status sensor `{s_.name}` ({final.value}) after the run, as the daemon would")
        except Exception as e_:  # noqa: BLE001
            res["notes"].append(f"the run-status sensor `{s_.name}` raised {type(e_).__name__}: {str(e_)[:100]}")


def ident(key):
    return key.to_user_string()


def nodes_of(nd):
    """every op definition under a node definition (a graph-backed asset has several)."""
    sub = getattr(nd, "node_defs", None)
    if sub is None:
        return [nd]
    out = []
    for n in sub:
        out += nodes_of(n)
    return out


def ops_of(a, key):
    """the ops that belong to ONE asset key: a graph-backed asset holds one op per task (named `<dag>__<task>`, the task named by the output's `airflow_task` metadata), so retries and pools are read from that
    task's op, not aggregated over the graph. An asset without the metadata (a plain asset, a rewrite) keeps every op of its node."""
    nodes = nodes_of(a.node_def)
    md = (getattr(a, "metadata_by_key", None) or {}).get(key) or {}
    task = md.get("airflow_task")
    task = getattr(task, "value", task)
    if len(nodes) == 1 or not task:
        return nodes
    want = f"{safe(cfg['dag_id'])}__{safe(str(task))}"
    return [op for op in nodes if op.name == want]


def retry_of(a, key):
    pol = []
    try:
        for op in ops_of(a, key):
            rp = getattr(op, "retry_policy", None)
            if rp is not None:
                pol.append({"max_retries": rp.max_retries, "delay_s": rp.delay, "backoff": str(rp.backoff) if rp.backoff else None})
    except Exception:
        pass
    return pol


def pool_of(a, key):
    pools = set()
    try:
        for op in ops_of(a, key):
            p = getattr(op, "pool", None) or (getattr(op, "tags", None) or {}).get("dagster/concurrency_key")
            if p:
                pools.add(str(p))
    except Exception:
        pass
    return sorted(pools)


def converter_layout():
    """How the converter laid out its output. "location": the current converter writes a folder `defs/<dag>/` per DAG (Python modules and/or `defs.yaml` components), or the
    package has a `definitions.py`: the run loads the whole code location, as `dg` does. "module": the older layout, one module `defs/<dag>.py` per DAG."""
    src, pkgname = Path(cfg["converter"]["src"]).resolve(), cfg["converter"].get("pkg", "pkg")
    if (src / pkgname / "defs" / safe(cfg["dag_id"])).is_dir() or (src / pkgname / "definitions.py").exists():
        return "location"
    return "module"


def load_defs_folder(modname, src):
    """A defs folder (a package under defs/) loaded as `dg` loads it: every Python module and every `defs.yaml` component in it."""
    from dagster.components import load_defs
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return load_defs(importlib.import_module(modname), project_root=src)


def defs_of_module(m):
    """The Definitions a `definitions` module declares: a `Definitions` object, or a `@definitions` function (a LazyDefinitions, called as `dg` calls it)."""
    d = getattr(m, "defs", None) or next((v for v in vars(m).values() if isinstance(v, dg.Definitions)), None)
    if d is not None and not isinstance(d, dg.Definitions) and callable(d):
        d = d()
    if d is None and callable(getattr(m, "definitions", None)):
        d = m.definitions()
    return d if isinstance(d, dg.Definitions) else None


def load_converter_location():
    """The converter's output loaded as ONE code location: the package's `definitions.py` when it has one, else its whole `defs/` folder (DAG folders, `defs.yaml` components,
    the resources modules). The DAG under test is what its own folder `defs/<dag>/` defines (without a folder: the assets whose group or `airflow_dag` metadata names the DAG);
    the resources are the whole location's. When the whole location fails to load, the DAG's own folder is loaded alone and the failure is recorded (`location_error`)."""
    src, pkgname, dag = Path(cfg["converter"]["src"]).resolve(), cfg["converter"].get("pkg", "pkg"), cfg["dag_id"]
    sys.path.insert(0, str(src))
    dag_dir = src / pkgname / "defs" / safe(dag)
    own = None
    if dag_dir.is_dir():
        try:
            own = load_defs_folder(f"{pkgname}.defs.{safe(dag)}", src)
        except BaseException as e:  # noqa: BLE001
            raise RuntimeError(f"the DAG's folder defs/{dag_dir.name}/ failed to load: {type(e).__name__}: {str(e)[:300]}") from e
    whole, how = None, None
    try:
        if (src / pkgname / "definitions.py").exists():
            whole, how = defs_of_module(importlib.import_module(f"{pkgname}.definitions")), f"{pkgname}.definitions"
        if whole is None:
            whole, how = load_defs_folder(f"{pkgname}.defs", src), f"{pkgname}.defs (defs folder)"
    except BaseException as e:  # noqa: BLE001
        if own is None:
            raise RuntimeError(f"the code location failed to load: {type(e).__name__}: {str(e)[:300]}") from e
        res["location_error"] = f"{type(e).__name__}: {str(e)[:300]}"
        res["notes"].append(f"the whole code location failed to load ({type(e).__name__}); ran the DAG's folder defs/{dag_dir.name}/ alone")
        whole, how = own, f"{pkgname}.defs.{safe(dag)} (the DAG's folder alone)"
    is_asset = lambda v: isinstance(v, dg.AssetsDefinition) and not isinstance(v, dg.AssetChecksDefinition)  # noqa: E731
    is_check = lambda v: isinstance(v, dg.AssetChecksDefinition)  # noqa: E731
    pool = list(whole.assets or []) + list(whole.asset_checks or [])
    if own is not None:
        mine = list(own.assets or []) + list(own.asset_checks or [])
        akeys = {k for v in mine if is_asset(v) for k in v.keys}
        ckeys = {k for v in mine if is_check(v) for k in v.check_keys}
        names = {"jobs": {j.name for j in own.jobs or []}, "schedules": {x.name for x in own.schedules or []}, "sensors": {x.name for x in own.sensors or []}}
    else:
        def ours(v):
            if not is_asset(v):
                return False
            md = [v.metadata_by_key.get(k) or {} for k in v.keys]
            return dag in set(v.group_names_by_key.values()) or any(str(m.get("airflow_dag")) == dag for m in md)
        akeys = {k for v in pool if ours(v) for k in v.keys}
        ckeys = {k for v in pool if is_check(v) and any(ak in akeys for ak in (c.asset_key for c in v.check_keys)) for k in v.check_keys}
        names = None
    assets_ = [v for v in pool if is_asset(v) and set(v.keys) & akeys]
    checks_ = [v for v in pool if is_check(v) and set(v.check_keys) & ckeys]
    pick = lambda xs, kind: [x for x in (xs or []) if names is None or x.name in names[kind]]  # noqa: E731
    jobs_ = pick(whole.jobs, "jobs") if names is not None else [j for j in whole.jobs or [] if j.name == dag]
    schedules_ = pick(whole.schedules, "schedules") if names is not None else [x for x in whole.schedules or [] if getattr(x, "job_name", None) == dag]
    sensors_ = pick(whole.sensors, "sensors") if names is not None else []
    res["load"] = f"code location {how}" + (f", DAG folder defs/{dag_dir.name}/" if own is not None else f", assets of DAG {dag} by group/metadata")
    return assets_, checks_, jobs_, schedules_, sensors_, dict(whole.resources or {})


def converter_dag_assets(dag_id):
    """A (partner) DAG's converted assets, in either layout."""
    src, pkgname = Path(cfg["converter"]["src"]).resolve(), cfg["converter"].get("pkg", "pkg")
    if (src / pkgname / "defs" / safe(dag_id)).is_dir():
        vals = list(load_defs_folder(f"{pkgname}.defs.{safe(dag_id)}", src).assets or [])
    else:
        vals = list(vars(importlib.import_module(f"{pkgname}.defs.{safe(dag_id)}")).values())
    return [v for v in vals if isinstance(v, dg.AssetsDefinition) and not isinstance(v, dg.AssetChecksDefinition)]


def producer(a, k):
    """(node name inside the graph or None, the graph's closure of upstream node names) for the asset key k."""
    gd = a.node_def
    if getattr(gd, "node_defs", None) is None:
        return None, set()
    out_name = next((o for o, kk in a.keys_by_output_name.items() if kk == dg.AssetKey.from_user_string(k)), None)
    node = next((m.maps_from.node_name for m in gd.output_mappings if m.graph_output_name == out_name), None)
    anc, stack = set(), [node] if node else []
    try:
        while stack:
            n = stack.pop()
            for ups in gd.dependency_structure.input_to_upstream_outputs_for_node(n).values():
                for oh in ups:
                    if oh.node_name not in anc:
                        anc.add(oh.node_name)
                        stack.append(oh.node_name)
    except Exception:
        pass
    return node, anc


def producer_step(a, k):
    """the step (node handle) that yields the asset key k: `<graph>.<op>` inside a graph-backed asset, the asset's own node otherwise."""
    try:
        node, _ = producer(a, k)
        return f"{a.node_def.name}.{node}" if node else a.node_def.name
    except Exception:
        return None


def op_nodes(gd, prefix=""):
    """{node handle: op definition} of every op under a graph definition, by the handle its step key carries (`graph.op`, nested graphs joined with dots)."""
    out = {}
    for n in getattr(gd, "nodes", None) or []:
        h = prefix + n.name
        if getattr(n.definition, "node_defs", None) is not None:
            out.update(op_nodes(n.definition, h + "."))
        else:
            out[h] = n.definition
    return out


def op_policy(op):
    rp = getattr(op, "retry_policy", None)
    pool = getattr(op, "pool", None) or (getattr(op, "tags", None) or {}).get("dagster/concurrency_key")
    return ([{"max_retries": rp.max_retries, "delay_s": rp.delay, "backoff": str(rp.backoff) if rp.backoff else None}] if rp is not None else []), ([str(pool)] if pool else [])


def op_structure(assets_, jobs_):
    """{node handle: {op, asset_node, retry, pool}} of every op the route defines: the ops inside graph-backed assets (handle `<asset node>.<op>`), a plain asset's own op (handle = its node, asset_node = itself)
    and the ops of a job of ops (`@dg.job`, handle = the node name). An Airflow task the header maps to an op is judged by that op's step."""
    out = {}
    try:
        for a in assets_:
            nd = a.node_def
            if getattr(nd, "node_defs", None) is not None:
                for h, op in op_nodes(nd, nd.name + ".").items():
                    r_, p_ = op_policy(op)
                    out[h] = {"op": op.name, "asset_node": nd.name, "retry": r_, "pool": p_}
            else:
                r_, p_ = op_policy(nd)
                out[nd.name] = {"op": nd.name, "asset_node": nd.name, "retry": r_, "pool": p_, "asset_op": True}
        for j in jobs_:
            if isinstance(j, dg.JobDefinition):                                     # an asset job's ops are already listed under their assets (same handles); only a job of ops adds any
                for h, op in op_nodes(j.graph).items():
                    if h not in out:
                        r_, p_ = op_policy(op)
                        out[h] = {"op": op.name, "asset_node": None, "retry": r_, "pool": p_, "job": j.name}
    except Exception as e_:  # noqa: BLE001
        res["notes"].append(f"the op structure could not be read: {type(e_).__name__}: {str(e_)[:120]}")
    return out


MAPPED = re.compile(r"\[[^\]]*\]$")
STATE_MARKER = re.compile(r"airflow/state\s*[:=]\s*['\"]?(success|failed|skipped|upstream_failed)\b")


def _meta_state(md):
    """the `airflow/state` value of an event's metadata (a MetadataValue or a plain value), or None."""
    v = (md or {}).get("airflow/state")
    v = getattr(v, "value", v)
    return v if isinstance(v, str) else None


def step_record(r_, inst_):
    """{node handle: {state, errors, outputs, upstream, mapped}} from the run's step events: success (the step ran and succeeded), failed, skipped (STEP_SKIPPED: an optional input was not yielded), not_run (never started:
    the comparison resolves it to upstream_failed behind a failed step, else skipped). A mapped op's instances (`op[0]`, `op[1]`) are one node: failed when any instance failed. `outputs` holds each yielded output's value (JSON):
    a mapped op's or a dynamic output's values are a list in mapping-key order (Airflow's map_index order). `upstream` is the node handles each step reads from, from the run's execution plan (across graph-backed assets too).
    `state_markers` is what the step itself says about its Airflow state: `metadata` (output name -> the `airflow/state` metadata of that yielded output) and `log` (each `airflow/state: X` / `airflow/state=X` its own
    log messages carry); the comparison (`behavior_compare.declared_state`) decides whether they declare a state."""
    out = {}
    fails_ = {}
    for e in r_.all_events:
        if not e.step_key:
            continue
        h = MAPPED.sub("", e.step_key)
        s = out.setdefault(h, {"started": 0, "succeeded": 0, "failed": 0, "skipped": 0, "mapped": 0, "outputs": {}, "dynamic": set(), "errors": [], "meta": {}})
        t = e.event_type_value
        if t == "STEP_START":
            s["started"] += 1
            s["mapped"] += e.step_key != h
        elif t == "STEP_SUCCESS":
            s["succeeded"] += 1
        elif t == "STEP_SKIPPED":
            s["skipped"] += 1
        elif t == "STEP_FAILURE":
            s["failed"] += 1
            err = e.event_specific_data.error
            while err is not None and getattr(err, "cause", None) is not None:
                err = err.cause
            s["errors"].append(f"{err.cls_name}: {(err.message or '').strip().splitlines()[-1][:300] if err.message else ''}" if err else "failed")
        elif t == "STEP_OUTPUT":
            soh = e.event_specific_data.step_output_handle
            s["outputs"].setdefault(soh.output_name, None)
            ms_ = _meta_state(getattr(e.event_specific_data, "metadata", None))
            if ms_ is not None:
                s["meta"][soh.output_name] = ms_
            if soh.mapping_key is not None:
                s["dynamic"].add(soh.output_name)
    logs_ = {}
    try:
        for le in inst_.all_logs(r_.run_id):
            if le.step_key and le.dagster_event is None:                 # a message the step's own code logged (context.log), not a framework event
                for m_ in STATE_MARKER.finditer(le.user_message or ""):
                    logs_.setdefault(MAPPED.sub("", le.step_key), set()).add(m_.group(1))
    except Exception as e_:  # noqa: BLE001
        res["notes"].append(f"the step log messages could not be read: {type(e_).__name__}")
    ups = {}
    try:
        snap = inst_.get_execution_plan_snapshot(r_.dagster_run.execution_plan_snapshot_id)
        for st in snap.steps:
            h = MAPPED.sub("", st.key)
            ups.setdefault(h, set()).update(MAPPED.sub("", x.step_key) for i in st.inputs for x in i.upstream_output_handles)
    except Exception as e_:  # noqa: BLE001
        res["notes"].append(f"the step dependencies could not be read: {type(e_).__name__}")

    def keyed(d):
        ks = list(d)
        ks.sort(key=lambda x: (0, int(x), "") if str(x).isdigit() else (1, 0, str(x)))
        return [d[k] for k in ks]
    rec = {}
    for h in sorted(set(out) | set(ups)):
        s = out.get(h) or {"started": 0, "succeeded": 0, "failed": 0, "skipped": 0, "mapped": 0, "outputs": {}, "dynamic": set(), "errors": [], "meta": {}}
        state = "failed" if s["failed"] else "success" if s["succeeded"] else "skipped" if s["skipped"] and not s["started"] else "not_run"
        vals = {}
        for name in s["outputs"]:
            try:
                v = r_.output_for_node(h, name)
                if isinstance(v, dict) and (s["mapped"] or name in s["dynamic"]):
                    v = keyed(v)
                vals[name] = json.dumps(v, sort_keys=True, default=repr)[:200000]
            except Exception:
                vals[name] = None
        rec[h] = {"state": state, "errors": s["errors"], "outputs": vals, "upstream": sorted(ups.get(h, set()) - {h}), "mapped": s["mapped"]}
        if s["meta"] or logs_.get(h):
            rec[h]["state_markers"] = {"metadata": dict(s["meta"]), "log": sorted(logs_.get(h, set()))}
    return rec


try:
    assets, checks, jobs, schedules, sensors, resources, defs = [], [], [], [], [], {}, None
    if cfg["kind"] == "converter" and converter_layout() == "location":
        assets, checks, jobs, schedules, sensors, resources = load_converter_location()
    elif cfg["kind"] == "converter":
        sys.path.insert(0, cfg["converter"]["src"])
        mod = importlib.import_module(f"{cfg['converter'].get('pkg', 'pkg')}.defs.{safe(cfg['dag_id'])}")
        vals = list(vars(mod).values())
        assets = [v for v in vals if isinstance(v, dg.AssetsDefinition) and not isinstance(v, dg.AssetChecksDefinition)]
        checks = [v for v in vals if isinstance(v, dg.AssetChecksDefinition)]
        jobs = [v for v in vals if type(v).__name__ in ("UnresolvedAssetJobDefinition", "JobDefinition")]
        schedules = [v for v in vals if isinstance(v, dg.ScheduleDefinition)]
        sensors = [v for v in vals if isinstance(v, dg.SensorDefinition)]
        res["load"] = "module " + mod.__name__
        res["code_paths"] = {"module_files": [str(Path(mod.__file__).resolve())], "roots": [str(Path(cfg["converter"]["src"]).resolve())]}
        # `dg` loads EVERY module under defs/: the converter emits `defs/resources.py` (the connections as resources) and `defs/sources.py` as `@dg.definitions` modules beside the DAG modules.
        # The DAG's own module supplies the assets under test; the definitions modules supply the resources, exactly as the merged project would. A definitions module that fails to import
        # fails the load, as it would for `dg`.
        pkgname = cfg["converter"].get("pkg", "pkg")
        own_stem = mod.__name__.rsplit(".", 1)[-1]
        loaded_mods = []
        for f in sorted(Path(mod.__file__).parent.glob("*.py")):
            if f.stem == "__init__":
                continue
            if f.stem != own_stem and not re.search(r"^\s*@(?:dg\.|dagster\.)?definitions\b|=\s*(?:dg\.|dagster\.)?Definitions\(", f.read_text(encoding="utf-8", errors="replace"), re.M):
                continue                                                 # a sibling DAG module: not part of this DAG's run (its assets would collide and run)
            try:
                m = mod if f.stem == own_stem else importlib.import_module(f"{pkgname}.defs.{f.stem}")
            except BaseException as e:  # noqa: BLE001
                raise RuntimeError(f"the project's definitions module defs/{f.name} failed to load: {type(e).__name__}: {str(e)[:300]}") from e
            loaded_mods.append(f.stem)
            for v in list(vars(m).values()):
                d = v if isinstance(v, dg.Definitions) else (v() if type(v).__name__ == "LazyDefinitions" else None)
                if isinstance(d, dg.Definitions):
                    resources.update(dict(d.resources or {}))
        reg = Path(mod.__file__).parent / "registry_resources"
        if (reg / "defs.yaml").exists():                                 # registry resources (YAML components): `dg` loads them with the rest of defs/, so the run gets them too
            try:
                from dagster.components import load_defs
                d = load_defs(importlib.import_module(f"{pkgname}.defs.registry_resources"), project_root=Path(cfg["converter"]["src"]).resolve())
            except BaseException as e:  # noqa: BLE001
                raise RuntimeError(f"the project's defs/registry_resources/defs.yaml failed to load: {type(e).__name__}: {str(e)[:300]}") from e
            resources.update(dict(d.resources or {}))
            loaded_mods.append("registry_resources")
        if len(loaded_mods) > 1:
            res["load"] += " + definitions modules " + ", ".join(s for s in loaded_mods if s != own_stem)
    else:
        project = Path(cfg["rewrite"]["project"]).resolve()
        for p in (project / "src", project):
            sys.path.insert(0, str(p))
        os.chdir(project)
        loaded = False
        if not cfg["rewrite"].get("module"):
            for d in sorted((project / "src").glob("*/definitions.py")):
                try:
                    m = importlib.import_module(f"{d.parent.name}.definitions")
                    defs = getattr(m, "defs", None) or next((v for v in vars(m).values() if isinstance(v, dg.Definitions)), None)
                    if defs is not None and not isinstance(defs, dg.Definitions) and callable(defs):          # `@definitions def defs()` is a LazyDefinitions: call it, as `dg` does
                        defs = defs()
                    if defs is None and hasattr(m, "definitions"):
                        defs = m.definitions()
                    if defs is not None:
                        res["load"] = f"project definitions ({d.parent.name}.definitions)"
                        loaded = True
                        break
                except BaseException as e:  # noqa: BLE001
                    res["notes"].append(f"{d.parent.name}.definitions failed: {type(e).__name__}: {str(e)[:200]}")
        if not loaded:
            mods = [cfg["rewrite"]["module"]] if cfg["rewrite"].get("module") else [f"{d.parent.parent.name}.defs.{d.stem}" for d in sorted((project / "src").glob("*/defs/*.py")) if d.stem != "__init__"]
            vals = []
            for mn in mods:
                try:
                    vals += list(vars(importlib.import_module(mn)).values())
                except BaseException as e:  # noqa: BLE001
                    res["notes"].append(f"{mn} failed to import: {type(e).__name__}: {str(e)[:200]}")
            assets = [v for v in vals if isinstance(v, dg.AssetsDefinition) and not isinstance(v, dg.AssetChecksDefinition)]
            checks = [v for v in vals if isinstance(v, dg.AssetChecksDefinition)]
            jobs = [v for v in vals if type(v).__name__ in ("UnresolvedAssetJobDefinition", "JobDefinition")]
            schedules = [v for v in vals if isinstance(v, dg.ScheduleDefinition)]
            sensors = [v for v in vals if isinstance(v, dg.SensorDefinition)]
            res["load"] = "modules " + ", ".join(mods)
        os.chdir(sb.cwd)
        res["code_paths"] = {"module_files": sorted(str(f) for f in (project / "src").rglob("*.py") if "defs" in f.relative_to(project / "src").parts[:-1] and ".venv" not in f.parts),
                             "roots": [str(project)]}                    # the calls comparison reads the project's own paths (a function returning `__file__`) as placeholders
        if cfg.get("dag_file") and Path(cfg["dag_file"]).is_file():          # an unchanged copy of the source DAG file in the project (a task that stats or reads its own DAG file) is that file
            src_bytes = Path(cfg["dag_file"]).read_bytes()
            res["code_paths"]["dag_copies"] = sorted(str(f) for f in project.rglob(Path(cfg["dag_file"]).name)
                                                     if ".venv" not in f.parts and f.is_file() and f.read_bytes() == src_bytes)
        if defs is not None:
            assets = [a for a in (defs.assets or []) if isinstance(a, dg.AssetsDefinition) and not isinstance(a, dg.AssetChecksDefinition)]
            checks = [a for a in (defs.asset_checks or []) if isinstance(a, dg.AssetChecksDefinition)]
            jobs = list(defs.jobs or [])
            schedules = list(defs.schedules or [])
            # build_schedule_from_partitioned_job over assets gives an UnresolvedPartitionedAssetScheduleDefinition: it has no cron until resolved against its job
            schedules = [s if hasattr(s, "cron_schedule") else defs.get_schedule_def(s.name) for s in schedules]
            sensors = list(defs.sensors or [])
            resources = dict(defs.resources or {})
    if not assets:
        if cfg["kind"] == "rewrite" and cfg["dag_id"] in [j.name for j in jobs]:
            res["notes"].append("no asset: the project is a job of ops (a DAG that persists nothing); its job named after the DAG is run and judged by its steps")
        else:
            raise RuntimeError("no asset was found in the route's output" + (", and no job named after the DAG" if cfg["kind"] == "rewrite" else ""))
    sk = {ident(k): a for a in assets for k in a.keys}
    key_of = {ident(k): k for a in assets for k in a.keys}
    cron = lambda s: s.cron_schedule if isinstance(s.cron_schedule, str) else list(s.cron_schedule)  # noqa: E731
    res["structure"] = {
        "jobs": sorted(j.name for j in jobs),
        "schedules": [{"name": s.name, "cron": cron(s), "timezone": s.execution_timezone or "UTC", "job": getattr(s, "job_name", None)} for s in schedules],
        "sensors": sorted(s.name for s in sensors),
        "assets": {k: {"deps": sorted(ident(d) for d in a.asset_deps.get(dg.AssetKey.from_user_string(k), [])), "node": a.node_def.name, "step": producer_step(a, k), "retry": retry_of(a, key_of[k]), "pool": pool_of(a, key_of[k]), "group": next(iter(a.group_names_by_key.values()), None)} for k, a in sk.items()},
        "ops": op_structure(assets, jobs),
    }

    class TO(Exception):
        pass

    def alarm(*_):   # it can fire inside a step, where the step's guard records it as the step's error: say what it is
        raise TO(f"the harness's {cfg.get('timeout_s', 300)} s limit for the whole run ran out (a sensor still waiting, or a long sleep)")
    signal.signal(signal.SIGALRM, alarm)
    signal.alarm(int(cfg.get("timeout_s", 300)))
    kwargs = {"raise_on_error": False}
    if cfg["kind"] == "converter" and cfg.get("airflow_logical_date_file"):          # the logical date the Airflow side runs at (a window that excludes now puts it inside): the same one, as the schedule's tick would carry it
        ld_, done_ = None, False
        t0_ = time.monotonic()
        while time.monotonic() - t0_ < 120:                                         # the Airflow run writes it right after loading the DAG, or its result file (which can carry it) ends the wait
            for f_ in (cfg["airflow_logical_date_file"], cfg["airflow_logical_date_file"].replace(".ld.json", ".json")):
                try:
                    d_ = json.loads(Path(f_).read_text(encoding="utf-8"))
                    ld_, done_ = d_.get("logical_date"), True
                    break
                except (OSError, ValueError):
                    pass
            if done_:
                break
            time.sleep(0.5)
        if ld_:
            kwargs["tags"] = {"airflow/logical_date": ld_}
    HARNESS_KEY = "harness_partition"

    def pick_partition(pdef, inst):
        """The partition key to run: the last of a static or time-window set. A dynamic set is empty on a fresh instance (and listing its keys needs an instance), so one key is registered first; a multi-partition set
        takes one key per dimension, the same way. `dag.test()` has no partition key, so the comparison reads this key as `None` in printed lines (behavior_compare.printed_lines)."""
        for d in ([x.partitions_def for x in pdef.partitions_defs] if hasattr(pdef, "partitions_defs") else [pdef]):
            if type(d).__name__ == "DynamicPartitionsDefinition" and not inst.get_dynamic_partitions(d.name):
                inst.add_dynamic_partitions(d.name, [HARNESS_KEY])
        ks = pdef.get_partition_keys(dynamic_partitions_store=inst)
        return ks[-1] if ks else None

    def traced(fn):
        """run the job or the materialization with the observation layer on (the module is already imported: only run-time calls and commands are recorded)."""
        global trace_data
        sb.trace_start()
        try:
            return fn()
        finally:
            trace_data = sb.trace_stop()

    with dg.DagsterInstance.ephemeral() as inst:
        try:
            for pd_ in ((cfg.get("profile") or {}).get("partners") or []) if cfg["kind"] == "converter" else []:
                # profile `partners`: the partner DAG's converted assets are materialized first in the same instance (what the Airflow side did with the partner DAG), so a reader of what it produces finds it
                if pd_.get("mode") == "sync":
                    continue
                try:
                    pa = converter_dag_assets(pd_["dag_id"])
                    pr_ = dg.materialize(pa, instance=inst, resources=resources or None, raise_on_error=False)
                    res.setdefault("partners", {})[pd_["dag_id"]] = "success" if pr_.success else "failed"
                except BaseException as e:  # noqa: BLE001
                    res.setdefault("partners", {})[pd_["dag_id"]] = f"{type(e).__name__}: {str(e)[:200]}"
            job = None
            if cfg["kind"] == "rewrite" and cfg["dag_id"] in [j.name for j in jobs]:
                d2 = defs if defs is not None else dg.Definitions(assets=assets, asset_checks=checks, jobs=jobs, schedules=schedules, sensors=sensors, resources=resources or None)
                job = d2.get_job_def(cfg["dag_id"]) if hasattr(d2, "get_job_def") else d2.resolve_job_def(cfg["dag_id"])
                res["notes"].append(f"executed the job `{cfg['dag_id']}`")
                pk = {}
                if job.partitions_def is not None:
                    k_ = pick_partition(job.partitions_def, inst)
                    pk = {"partition_key": k_} if k_ else {}
                    res["notes"].append(f"the job is partitioned: ran partition {pk.get('partition_key')}")
                res["partition_key"] = pk.get("partition_key")
                def _run_job_and_fire():
                    if own_executor(job):
                        r_ = run_with_own_executor(job, inst, pk, kwargs)
                    else:
                        r_ = job.execute_in_process(instance=inst, **pk, **kwargs)
                    fire_run_status_sensors(r_)
                    return r_
                r = traced(_run_job_and_fire)
            else:
                if cfg["kind"] == "rewrite":
                    res["notes"].append(f"no job named `{cfg['dag_id']}`: every asset was materialized")
                pk = {}
                pds = [a.partitions_def for a in assets if a.partitions_def is not None]
                if pds:
                    k_ = pick_partition(pds[0], inst)
                    pk = {"partition_key": k_} if k_ else {}
                    res["notes"].append(f"assets are partitioned: ran partition {pk.get('partition_key')}")
                res["partition_key"] = pk.get("partition_key")
                def _materialize_and_fire():
                    r_ = dg.materialize(assets + checks, instance=inst, resources=resources or None, **pk, **kwargs)
                    fire_run_status_sensors(r_)
                    return r_
                r = traced(_materialize_and_fire)
            res["state"] = "success" if r.success else "failed"
            ev = r.all_events
            mat = {e.asset_key.to_user_string() for e in r.get_asset_materialization_events()}
            meta_state = {}
            meta_err = {}
            for e in r.get_asset_materialization_events():
                v = e.materialization.metadata.get("airflow/state")
                if v is not None:
                    meta_state[e.asset_key.to_user_string()] = getattr(v, "value", None)
                er_ = e.materialization.metadata.get("error")                  # a failure the converted step caught (af_guard) so later steps could react: its message
                if er_ is not None and getattr(v, "value", None) == "failed":
                    meta_err[e.asset_key.to_user_string()] = str(getattr(er_, "value", er_))
            fails = {}
            for e in ev:
                if e.event_type_value == "STEP_FAILURE":
                    err = e.event_specific_data.error
                    while err is not None and getattr(err, "cause", None) is not None:          # the root cause, not Dagster's wrapper
                        err = err.cause
                    fails[e.step_key] = f"{err.cls_name}: {(err.message or '').strip().splitlines()[-1][:300] if err.message else ''}" if err else "failed"
            # per-STEP states from the step events (not the run's overall state): which step produced each asset, whether that step failed, succeeded without yielding the output
            # (an optional output not yielded: skipped), was skipped, or never ran because something upstream of it failed (upstream_failed)
            started, succeeded, skipped_steps = set(), set(), set()
            for e in ev:
                if e.step_key:
                    if e.event_type_value == "STEP_START":
                        started.add(e.step_key)
                    elif e.event_type_value == "STEP_SUCCESS":
                        succeeded.add(e.step_key)
                    elif e.event_type_value == "STEP_SKIPPED":
                        skipped_steps.add(e.step_key)

            def in_node(step, graph_name, node):
                base = f"{graph_name}.{node}"
                return step == base or step.startswith(base + ".") or step.startswith(base + "[")

            for k, a in sk.items():
                nm = a.node_def.name
                node, anc = producer(a, k)
                if node:
                    own = [s for s in fails if in_node(s, nm, node)]
                    up_failed = any(in_node(s, nm, n) for s in fails for n in anc)
                    ran = any(in_node(s, nm, node) for s in started)
                    done = any(in_node(s, nm, node) for s in succeeded)
                else:
                    own = [s for s in fails if s == nm or s.startswith(nm + ".")]
                    up_failed = False
                    ran = nm in started
                    done = nm in succeeded
                if own:
                    res["assets"][k] = {"state": "failed", "errors": [fails[s] for s in own]}
                elif k in mat:
                    ms = meta_state.get(k)
                    res["assets"][k] = {"state": ms if ms in ("skipped", "failed", "upstream_failed") else "success", "errors": [meta_err[k]] if ms == "failed" and meta_err.get(k) else []}
                elif up_failed:
                    res["assets"][k] = {"state": "upstream_failed", "errors": []}
                elif done or any(s in skipped_steps for s in ([nm] if not node else [x for x in skipped_steps if in_node(x, nm, node)])):
                    res["assets"][k] = {"state": "skipped", "errors": [], "step": "ran without yielding this output" if done else "step skipped"}
                else:
                    res["assets"][k] = {"state": "not_run", "errors": []}      # resolved by the comparison from the asset graph: upstream_failed behind a failed asset, else skipped
                try:
                    v = r.asset_value(dg.AssetKey.from_user_string(k))
                    res["assets"][k]["value"] = None if (isinstance(v, type) and v.__name__ == "NoValueSentinel") else json.dumps(v, sort_keys=True, default=repr)   # a MaterializeResult without a value is no value
                except Exception:
                    res["assets"][k]["value"] = None
            for e in ev:
                if e.event_type_value == "ASSET_CHECK_EVALUATION":
                    d = e.event_specific_data
                    res["checks"].append({"check": d.check_name, "asset": d.asset_key.to_user_string(), "passed": bool(d.passed)})
            try:
                res["steps"] = step_record(r, inst)
            except Exception as e_:  # noqa: BLE001
                res["notes"].append(f"the step states could not be recorded: {type(e_).__name__}: {str(e_)[:160]}")
        except TO:
            res["error"] = f"timeout {cfg.get('timeout_s', 300)}s"
        finally:
            signal.alarm(0)
except BaseException as e:  # noqa: BLE001
    res["error"] = f"{type(e).__name__}: {str(e)[:400]}"
    res["trace"] = traceback.format_exc()[-1200:]
try:
    res["observed"] = sb.snapshot()
    res["stand_ins"] = {"fake_run": True, "network": "loopback only (parity/exec_guard.py)", "connections": sb.standins(), "network_blocked": _EG.blocked()}      # what this run talked to: stand-ins, never the real systems
finally:
    sb.stop()
Path(cfg["out"]).write_text(json.dumps(res, indent=1, default=str), encoding="utf-8")
sb.write_trace(trace_data, Path(cfg["out"]))
