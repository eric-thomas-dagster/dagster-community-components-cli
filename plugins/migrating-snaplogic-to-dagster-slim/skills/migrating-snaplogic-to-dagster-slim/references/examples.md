# Worked examples

A whole pipeline rewritten with its spec excerpt, expected output, module, header, decision record and test; then the account, Pipeline Execute and error pipeline patterns. Example 1 was run on Dagster 1.13.35 (`dg check defs` and `pytest` passing); check every name with `dagster-expert` and the component schemas for your versions. The package is called `my_project` here.

## Contents

- [1. File Reader, CSV Parser, Mapper, Router, two File Writers](#1-file-reader-csv-parser-mapper-router-two-file-writers)
- [2. An account: HTTP Client to a table](#2-an-account-http-client-to-a-table)
- [3. Pipeline Execute](#3-pipeline-execute)
- [4. Error pipeline](#4-error-pipeline)

## 1. File Reader, CSV Parser, Mapper, Router, two File Writers

The pipeline (`split_orders.slp`, path `/acme/shared/orders`): `r` File Reader `orders.csv` (no scheme: SnapLogic's file store) -> `p` CSV Parser (header row) -> `m` Mapper (`order_id` = `$id`, `region` = `$region.toUpperCase()`, `ref` = `'ORD-' + $id`, `urgent` = `$status == 'priority' || _flag_all == 'yes'`) -> `x` Router (`firstMatch`; route 0 `$urgent`, route 1 `!$urgent`) -> `f1`/`f2` CSV Formatter (MINIMAL) -> `w1`/`w2` File Writer `out/urgent.csv`, `out/normal.csv`. Parameter `flag_all`, default `no`. No account.

**Spec excerpt** (`rewrite/split_orders.spec.md`):

```markdown
## Snaps
| id | class | label | settings |
|---|---|---|---|
| r | binary-simpleread | Read orders | filePath "orders.csv" (SnapLogic file store) |
| p | transform-csvparser | Parse | delimiter ",", quoteCharacter '"', containsHeader true, skipLines 0, ignoreEmptyData true |
| m | transform-datatransform | Shape | passThrough false, nullSafeAccess false; $order_id = `$id`; $region = `$region.toUpperCase()`; $ref = `'ORD-' + $id`; $urgent = `$status == 'priority' \|\| _flag_all == 'yes'` |
| x | flow-router | Split | firstMatch true; output0 `$urgent`; output1 `!$urgent` |
| f1, f2 | transform-csvformatter | Format urgent / normal | quoteMode MINIMAL, writeHeader true |
| w1, w2 | binary-write | Write urgent / normal | filename "out/urgent.csv" / "out/normal.csv", fileAction OVERWRITE, createDir true |

## Links
r.output0 -> p.input0; p.output0 -> m.input0; m.output0 -> x.input0; x.output0 -> f1.input0; f1.output0 -> w1.input0; x.output1 -> f2.input0; f2.output0 -> w2.input0

## Expected output (sample orders.csv: 1 north priority; 2 south normal; 3 east priority)
| Output | Content | Source |
|---|---|---|
| out/urgent.csv | header order_id,region,ref,urgent; 1,NORTH,ORD-1,true; 3,EAST,ORD-3,true | worked by hand |
| out/normal.csv | 2,SOUTH,ORD-2,false | worked by hand |
| with flag_all = yes | all three in urgent.csv, normal.csv empty | worked by hand |
```

Data products: the two files written (one `@dg.multi_asset`, since the parse and map run once for both) and the file read (an `AssetSpec`, lineage only). Everything between is plain Python. No component fits documents (lists of dicts), so none is used.

**`src/my_project/defs/split_orders/split_orders.py`**:

```python
"""SnapLogic pipeline `split_orders` (split_orders.slp, /acme/shared/orders).

r (binary-simpleread, Read orders): replaced by asset `files/orders_csv`
p (transform-csvparser, Parse): folded into `files/out/urgent_csv`
m (transform-datatransform, Shape): folded into `files/out/urgent_csv`
x (flow-router, Split): folded into `files/out/urgent_csv`: route 0 to urgent, route 1 to normal
f1 (transform-csvformatter, Format urgent): folded into `files/out/urgent_csv`
w1 (binary-write, Write urgent): replaced by asset `files/out/urgent_csv`
f2 (transform-csvformatter, Format normal): folded into `files/out/normal_csv`
w2 (binary-write, Write normal): replaced by asset `files/out/normal_csv`

Components: none (documents are lists of dicts; no component works on them).

Decision record:
- expressions: preserved: all four translated through sl_ops (strict)
- csv parsing: preserved: every value a string, empty rows skipped
- router unmatched documents: not preserved: raises (SnapLogic's handling undocumented); routes are exhaustive here
- csv formatting: preserved: MINIMAL quoting, header from the first document's keys, LF
- file paths: preserved: scheme-less paths resolved under $SNAPLOGIC_FILE_ROOT
- parameters: preserved: flag_all as run config, default "no"
- schedule: not preserved: no task schedule given; none created
- failure semantics: preserved: every snap error_behavior fail; any error fails the asset
"""
import copy
import csv
import io
import os
from pathlib import Path

import dagster as dg

from my_project.defs.shared import sl_ops as sl

orders_csv = dg.AssetSpec(key=["files", "orders_csv"], description="orders.csv in the SnapLogic file store", kinds={"csv"}, group_name="split_orders")


class SplitOrdersConfig(dg.Config):
    flag_all: str = "no"  # mark every order urgent


def _path(p: str) -> Path:
    return Path(os.environ["SNAPLOGIC_FILE_ROOT"]) / p.lstrip("/")


def _csv_parse(data: bytes) -> list:
    # p Parse: delimiter ",", quote '"', header row, skipLines 0, empty rows skipped
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig")), delimiter=",", quotechar='"'))
    names, body = rows[0], rows[1:]
    return [{n: (r[i] if i < len(r) else None) for i, n in enumerate(names)} for r in body if any(c.strip() for c in r)]


def _shape(doc: dict, params: dict) -> dict:
    # m Shape: passThrough false, nullSafeAccess false
    out = {}
    sl.set_path(out, "$order_id", sl.get(doc, "$id"))                                  # $id
    sl.set_path(out, "$region", sl.upper(sl.get(doc, "$region")))                      # $region.toUpperCase()
    sl.set_path(out, "$ref", sl.concat("ORD-", sl.get(doc, "$id")))                     # 'ORD-' + $id
    sl.set_path(out, "$urgent", (sl.b(sl.eq(sl.get(doc, "$status"), "priority"))      # $status == 'priority' || _flag_all == 'yes'
                                 or sl.b(sl.eq(params["flag_all"], "yes"))))
    return out


def _csv_format(docs: list) -> bytes:
    # quoteMode MINIMAL, writeHeader true, LF
    if not docs:
        return b""
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=",", quotechar='"', quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
    names = list(docs[0])
    w.writerow(names)
    for d in docs:
        w.writerow(["" if d.get(n) is None else str(d[n]).lower() if isinstance(d[n], bool) else d[n] for n in names])
    return buf.getvalue().encode("utf-8")


@dg.multi_asset(
    specs=[
        dg.AssetSpec(["files", "out", "urgent_csv"], deps=[orders_csv], kinds={"csv"}, group_name="split_orders"),
        dg.AssetSpec(["files", "out", "normal_csv"], deps=[orders_csv], kinds={"csv"}, group_name="split_orders"),
    ],
)
def split_orders_files(context: dg.AssetExecutionContext, config: SplitOrdersConfig):
    params = {"flag_all": config.flag_all}
    docs = [_shape(d, params) for d in _csv_parse(_path("orders.csv").read_bytes())]
    routes = {"urgent": [], "normal": []}
    for doc in docs:                                                                  # x Split, firstMatch true
        if sl.b(sl.get(doc, "$urgent")):
            routes["urgent"].append(doc)
        elif not sl.b(sl.get(doc, "$urgent")):
            routes["normal"].append(doc)
        else:
            raise sl.SnapLogicCaveat("Router: a document matched no route")
    for name in ("urgent", "normal"):                                                 # w1 / w2: OVERWRITE, createDir
        target = _path(f"out/{name}.csv")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_csv_format(routes[name]))
        yield dg.MaterializeResult(asset_key=["files", "out", f"{name}_csv"],
                                   metadata={"dagster/row_count": len(routes[name]), "path": str(target)})


split_orders_job = dg.define_asset_job("split_orders", selection=dg.AssetSelection.assets(split_orders_files))
```

The `@dg.multi_asset` function is named `split_orders_files`, not `split_orders`: the job already has that name, and Dagster refuses an op and a job with one name.

How SnapLogic writes `true` in CSV was worked by hand, not observed: the module lower-cases booleans. Compare with a real output file before relying on it.

**`tests/test_split_orders.py`** (the samples are in `samples/` at the project root):

```python
import shutil
from pathlib import Path

import dagster as dg

from my_project.defs.split_orders.split_orders import split_orders_files

SAMPLES = Path(__file__).resolve().parents[2] / "samples"


def _run(tmp_path, monkeypatch, flag_all="no"):
    shutil.copy(SAMPLES / "orders.csv", tmp_path / "orders.csv")
    monkeypatch.setenv("SNAPLOGIC_FILE_ROOT", str(tmp_path))
    res = dg.materialize([split_orders_files], run_config={"ops": {"split_orders_files": {"config": {"flag_all": flag_all}}}})
    assert res.success
    return (tmp_path / "out/urgent.csv").read_text(encoding="utf-8"), (tmp_path / "out/normal.csv").read_text(encoding="utf-8")


def test_routes(tmp_path, monkeypatch):
    urgent, normal = _run(tmp_path, monkeypatch)
    assert urgent == "order_id,region,ref,urgent\n1,NORTH,ORD-1,true\n3,EAST,ORD-3,true\n"
    assert normal == "order_id,region,ref,urgent\n2,SOUTH,ORD-2,false\n"


def test_parameter(tmp_path, monkeypatch):
    urgent, normal = _run(tmp_path, monkeypatch, flag_all="yes")
    assert urgent.count("\n") == 4 and normal == ""
```

## 2. An account: HTTP Client to a table

HTTP Client `GET https://api.example.com/v1/orders` with account `Orders API` (`headerauth`), then a Mapper, then PostgreSQL Insert with account `Warehouse` into `staging.orders`. Two resources, one per account, in `defs/resources/<account>/defs.yaml`:

```yaml
type: dagster_community_components.HTTPResourceComponent
attributes:
  resource_key: orders_api            # SnapLogic account "Orders API" (headerauth)
  base_url: https://api.example.com
  auth_type: none
  auth_header_env_var: SL_HTTP_ORDERS_API_AUTH_HEADER
---
type: dagster_community_components.PostgresResourceComponent
attributes:
  resource_key: warehouse             # SnapLogic account "Warehouse"
  host: warehouse.internal.example.com
  database: analytics
  username: etl_user
  password_env_var: SL_PG_WAREHOUSE_PASSWORD
```

Check the fields with `dagster-component schema http_resource --format json` (and the Postgres one) first; `auth_header_env_var` holds the whole header value. The asset:

```python
orders_api_source = dg.AssetSpec(["http", "api_example_com", "v1_orders"], kinds={"http"}, group_name="load_orders")


@dg.asset(key=["postgres", "staging", "orders"], deps=[orders_api_source], required_resource_keys={"orders_api", "warehouse"},
          group_name="load_orders", kinds={"postgres"}, pool="warehouse")
def load_orders(context: dg.AssetExecutionContext) -> dg.MaterializeResult:
    res = context.resources.orders_api.request("GET", "/v1/orders", timeout_seconds=900, raise_on_failure=False)
    docs = [{"entity": res.json, "statusCode": res.status_code, "original": {}}]     # HTTP Client output document (inferred shape)
    rows = [{"order_id": sl.get(d, "$entity.id")} for d in docs]                      # Mapper ...
    context.resources.warehouse.insert_rows("staging", "orders", rows)
    return dg.MaterializeResult(metadata={"dagster/row_count": len(rows)})
```

`.env.example` lists `SL_HTTP_ORDERS_API_AUTH_HEADER` and `SL_PG_WAREHOUSE_PASSWORD`, no values. A run against the real API or warehouse needs the user's yes for that exact target.

## 3. Pipeline Execute

Child in the export, called once per input document with parameters, its output used: write the child's logic as a function and call it.

```python
def enrich_customer(doc: dict, params: dict) -> list:
    """Child pipeline `enrich_customer` (in the export): its snaps folded here; header lines in its own module."""
    ...


# in the parent's asset: f (flow-pipeexec, Enrich) with params [customer_id = $id]
enriched = [out for d in docs for out in enrich_customer(d, {"customer_id": sl.get(d, "$id")})]
```

Child not in the export: a tier 2 bridge task, one invocation per document of the asset that holds the parameters:

```yaml
type: dagster_community_components.SnapLogicProjectComponent
attributes:
  org: "{{ env.SNAPLOGIC_ORG }}"
  demo_mode: false
  default_execution_mode: poll
  tasks:
    - name: enrich_customer
      invoke_url: "{{ env.SL_TASK_ENRICH_CUSTOMER_INVOKE_URL }}"
      for_each_upstream_row: true
      upstream_asset_key: load_customers__enrich_params
      max_concurrency: 1              # one invocation at a time, in document order
      fail_fast: true
```

Read `dagster-component schema snaplogic_project --format json` for the credential fields (`email_env_var`, `password_env_var` or `jwt_token_env_var`) and the row-to-parameter fields before writing it.

## 4. Error pipeline

`error_pipeline` `notify_failure` (in the export) on pipeline `load_orders`:

```python
@dg.run_failure_sensor(monitored_jobs=[load_orders_job], request_job=notify_failure_job,
                       default_status=dg.DefaultSensorStatus.STOPPED)
def load_orders_error_pipeline(context: dg.RunFailureSensorContext):
    run = context.dagster_run
    return dg.RunRequest(run_key=run.run_id, tags={"failed_run_id": run.run_id})
```

Header line: `error_pipeline (notify_failure): replaced by sensor `load_orders_error_pipeline``. Decision record: `- error pipeline: preserved: runs on failure; error_param_table not passed (the failed run's id is in the tags)`.
