# Worked examples

**A whole workflow as one pipeline component is in [pipeline-mode.md](pipeline-mode.md#a-worked-example): copy that one first.** The examples here are the older shape, with hand-written pandas and the helper module, for the workflows a pipeline can't hold. Example 1 also shows the spec, the header and the decision record, which every workflow needs.

A whole workflow rewritten with its spec excerpt, expected output, YAML, module, header, decision record and test; then the Join, macro and In-DB patterns. The workflow example and the Join pattern were run on Dagster 1.13.35 with `dagster-community-components` 0.10.280 (`dg check defs` and `pytest` passing): copy the shapes, then check names with `dagster-expert` and the component schemas for your versions. The package is called `my_project` here.

## Contents

- [1. Text Input, Filter, Formula, Summarize, Output Data](#1-text-input-filter-formula-summarize-output-data)
- [2. Join with all three anchors](#2-join-with-all-three-anchors)
- [3. Batch and iterative macros](#3-batch-and-iterative-macros)
- [4. An In-DB chain](#4-an-in-db-chain)
- [5. Python tool](#5-python-tool)

## 1. Text Input, Filter, Formula, Summarize, Output Data

The workflow (`sample_workflow.yxmd`): tool 1 Text Input (region, product, quantity Int32, unit_price Double; 4 rows), tool 2 Filter `[quantity] > 5` (True anchor read, False not connected), tool 3 Formula (`revenue` Double = `[quantity] * [unit_price]`; `bulk_tier` V_String 20 = `IIF([quantity] > 10, "bulk", "standard")`), tool 4 Summarize (GroupBy region; Sum revenue as `total_revenue`; Sum quantity as `total_quantity`), tool 5 Output Data `/tmp/alteryx-test/region_summary.csv`.

**Spec excerpt** (`rewrite/sample_workflow.spec.md`):

```markdown
## Tools
| id | type | label | settings |
|---|---|---|---|
| 1 | TextInput | raw_sales | fields region V_String 50, product V_String 50, quantity Int32, unit_price Double; 4 rows |
| 2 | Filter | high_volume_orders | Custom: `[quantity] > 5` |
| 3 | Formula | orders_with_revenue | revenue Double = `[quantity] * [unit_price]`; bulk_tier V_String 20 = `IIF([quantity] > 10, "bulk", "standard")` |
| 4 | Summarize | region_summary | GroupBy region; Sum revenue -> total_revenue; Sum quantity -> total_quantity |
| 5 | DbFileOutput | output_csv | File /tmp/alteryx-test/region_summary.csv -> $ALTERYX_DATA_DIR/region_summary.csv |

## Graph
1.Output -> 2.Input; 2.True -> 3.Input; 3.Output -> 4.Input; 4.Output -> 5.Input. Unread: 2.False.

## Expected output
| Output | Rows for the sample input | Columns | Source |
|---|---|---|---|
| 5 region_summary.csv | North 55.0 10; South 218.5 22 | region, total_revenue, total_quantity | worked by hand |
| 2 True anchor | quantities 10, 7, 15 | as input | worked by hand |
```

Data products: `raw_sales` (source), `region_summary` (the aggregate written out) and `region_summary_csv` (the file). The Filter and Formula have one reader each, so they fold into one pandas asset, `orders_with_revenue`; it is an asset because the `summarize` component reads an upstream asset key.

**`src/my_project/defs/sample_workflow/components/defs.yaml`**:

```yaml
# Alteryx workflow `sample_workflow`: the header is in ../sample_workflow.py
type: dagster_community_components.InlineDataframeComponent
attributes:
  asset_name: raw_sales                     # 1 (Text Input)
  group_name: sample_workflow
  columns: [region, product, quantity, unit_price]
  dtypes: {quantity: Int64, unit_price: float64}
  rows:
    - [North, Widget, 10, 5.50]
    - [North, Gadget, 3, 12.00]
    - [South, Widget, 7, 5.50]
    - [South, Gadget, 15, 12.00]
---
type: dagster_community_components.SummarizeComponent
attributes:
  asset_name: region_summary                # 4 (Summarize)
  group_name: sample_workflow
  upstream_asset_key: orders_with_revenue
  group_by: [region]
  aggregations:
    total_revenue: {col: revenue, agg: sum}
    total_quantity: {col: quantity, agg: sum}
  dropna_groups: false
  sum_all_null: "null"
---
type: dagster_community_components.DataframeToCsvComponent
attributes:
  asset_name: region_summary_csv            # 5 (Output Data)
  group_name: sample_workflow
  upstream_asset_key: region_summary
  file_path: "{{ env.ALTERYX_DATA_DIR }}/region_summary.csv"
```

`file_path` is rendered when the definitions load, so `ALTERYX_DATA_DIR` must be set before they load (the test sets it first).

**`src/my_project/defs/sample_workflow/sample_workflow.py`**:

```python
"""Alteryx workflow `sample_workflow` (sample_workflow.yxmd).

1 (TextInput): replaced by component `inline_dataframe` asset `raw_sales`
2 (Filter): folded into `orders_with_revenue`: True anchor only (False is not connected)
3 (Formula): folded into `orders_with_revenue`
4 (Summarize): replaced by component `summarize` asset `region_summary`
5 (DbFileOutput): replaced by component `dataframe_to_csv` asset `region_summary_csv`

Components: inline_dataframe (asset_name, columns, dtypes, rows); summarize (group_by, aggregations,
dropna_groups: false, sum_all_null: "null"); dataframe_to_csv (upstream_asset_key, file_path).

Decision record:
- expressions: preserved: all translated through alteryx_ops
- null logic: preserved (alteryx_ops)
- types and sizes: preserved: revenue Double, bulk_tier V_String size 20 (alteryx_ops.to_type)
- filter anchors: preserved: True rows only; False anchor unread
- summarize groups and nulls: preserved: groups sorted by key, Null group kept, Sum of only Nulls is Null
- file paths: preserved: /tmp/alteryx-test/region_summary.csv becomes $ALTERYX_DATA_DIR/region_summary.csv
- schedule: not preserved: none given at intake; no schedule
- failure semantics: preserved: an expression error fails orders_with_revenue
"""
import dagster as dg
import pandas as pd

from my_project.defs.shared import alteryx_ops as ax


@dg.asset(group_name="sample_workflow", kinds={"pandas"}, description="high_volume_orders, orders_with_revenue")
def orders_with_revenue(context: dg.AssetExecutionContext, raw_sales: pd.DataFrame) -> pd.DataFrame:
    # 2 Filter: [quantity] > 5
    high, _ = ax.split_filter(raw_sales, lambda r: ax.gt(r["quantity"], 5))
    out = ax.apply_formula(high, [
        # [quantity] * [unit_price]
        ("revenue", "Double", "0", lambda r: ax.mul(r["quantity"], r["unit_price"])),
        # IIF([quantity] > 10, "bulk", "standard")
        ("bulk_tier", "V_String", "20", lambda r: ax.iif(ax.gt(r["quantity"], 10), "bulk", "standard")),
    ])
    context.add_output_metadata({"dagster/row_count": len(out), "preview": dg.MetadataValue.md(out.head(10).to_markdown())})
    return out


sample_workflow_job = dg.define_asset_job(
    "sample_workflow", selection=["raw_sales", "orders_with_revenue", "region_summary", "region_summary_csv"]
)
```

**`tests/test_sample_workflow.py`**:

```python
import pandas as pd
import dagster as dg

from my_project.definitions import defs as load_defs


def _defs():
    return load_defs() if callable(load_defs) else load_defs


def test_job_and_assets_load(monkeypatch, tmp_path):
    monkeypatch.setenv("ALTERYX_DATA_DIR", str(tmp_path))
    d = _defs()
    assert d.resolve_job_def("sample_workflow") is not None


def test_output_matches_expected_table(monkeypatch, tmp_path):
    monkeypatch.setenv("ALTERYX_DATA_DIR", str(tmp_path))
    d = _defs()
    # only this workflow's assets: the project holds other workflows too
    assets = [a for a in d.assets if isinstance(a, dg.AssetsDefinition) and "sample_workflow" in a.group_names_by_key.values()]
    res = dg.materialize(assets, instance=dg.DagsterInstance.ephemeral())
    assert res.success
    out = pd.read_csv(tmp_path / "region_summary.csv", encoding="utf-8")
    assert list(out.columns) == ["region", "total_revenue", "total_quantity"]
    assert out.to_dict("records") == [
        {"region": "North", "total_revenue": 55.0, "total_quantity": 10},
        {"region": "South", "total_revenue": 218.5, "total_quantity": 22},
    ]
    # 2 Filter True anchor: quantity > 5 keeps 3 of 4 rows
    filtered = res.output_for_node("orders_with_revenue")
    assert sorted(filtered["quantity"].tolist()) == [7, 10, 15]
```

## 2. Join with all three anchors

A Join whose J, L and R anchors are all read becomes one `@dg.multi_asset` with an output per anchor. The two functions below go in the helper module (or `defs/shared/alteryx_join.py`); they follow semantics.md, Join.

```python
import pandas as pd
from my_project.defs.shared import alteryx_ops as ax


def alteryx_join(left: pd.DataFrame, right: pd.DataFrame, left_keys: list, right_keys: list) -> dict:
    """Alteryx Join (original Engine): {"Join": J, "Left": L, "Right": R}.

    Right fields whose name a left field uses become Right_<name> (keys included). J is sorted by the left keys
    in dictionary order (ax.dict_key, Nulls first), ties in left then right order. Null keys match each other and keys compare
    case-sensitively (both UNCONFIRMED). L and R keep input order."""
    rename = {c: (f"Right_{c}" if c in left.columns else c) for c in right.columns}
    r = right.rename(columns=rename)
    rk = [rename[k] for k in right_keys]

    def key(row, cols):
        return tuple("\0null" if ax.isnull(row[c]) else row[c] for c in cols)

    lrows, rrows = left.to_dict("records"), r.to_dict("records")
    index = {}
    for j, row in enumerate(rrows):
        index.setdefault(key(row, rk), []).append(j)
    pairs = [(i, j) for i, row in enumerate(lrows) for j in index.get(key(row, left_keys), [])]

    pairs.sort(key=lambda p: (tuple(ax.dict_key(lrows[p[0]][k]) for k in left_keys), p[0], p[1]))
    joined = pd.DataFrame([{**lrows[i], **rrows[j]} for i, j in pairs], columns=list(left.columns) + list(r.columns))
    lm, rm = {i for i, _ in pairs}, {j for _, j in pairs}
    return {
        "Join": joined,
        "Left": left.iloc[[i for i in range(len(left)) if i not in lm]].reset_index(drop=True),
        "Right": right.iloc[[j for j in range(len(right)) if j not in rm]].reset_index(drop=True),
    }


def apply_select_grid(df: pd.DataFrame, deselect=(), rename=None, right_names=()) -> pd.DataFrame:
    """The Join's select grid: drop deselected fields, rename, and give Right_<name> back its plain name when the
    clashing left field was dropped (observed in saved workflows)."""
    out = df.drop(columns=[c for c in deselect if c in df.columns]).rename(columns=rename or {})
    back = {f"Right_{c}": c for c in right_names if f"Right_{c}" in out.columns and c not in out.columns}
    return out.rename(columns=back)

```

The asset:

```python
@dg.multi_asset(
    outs={"orders_regions_join": dg.AssetOut(), "orders_regions_left": dg.AssetOut(), "orders_regions_right": dg.AssetOut()},
    ins={"orders": dg.AssetIn(), "regions": dg.AssetIn()},
    group_name="weekly_sales",
)
def orders_regions(orders: pd.DataFrame, regions: pd.DataFrame):
    # 7 Join on region = region; grid: Right_region deselected
    res = alteryx_join(orders, regions, ["region"], ["region"])
    joined = apply_select_grid(res["Join"], deselect=["Right_region"], right_names=list(regions.columns))
    return joined, res["Left"], res["Right"]
```

When only J is read, fold the join into the asset that reads it. Its test:

```python
def test_join_pattern():
    orders = pd.DataFrame({"region": ["South", "North", "East", None], "qty": [1, 2, 3, 4]})
    regions = pd.DataFrame({"region": ["North", "South", "Central", None], "manager": ["Ann", "Bob", "Cy", "Dee"]})
    res = alteryx_join(orders, regions, ["region"], ["region"])
    assert list(res["Join"].columns) == ["region", "qty", "Right_region", "manager"]
    assert res["Join"]["region"].tolist()[1:] == ["North", "South"] and ax.isnull(res["Join"]["region"][0])
    assert res["Left"]["region"].tolist() == ["East"] and res["Right"]["region"].tolist() == ["Central"]
    j = apply_select_grid(res["Join"], deselect=["region"], right_names=["region"])
    assert list(j.columns) == ["qty", "region", "manager"]

```

Header lines: `7 (Join): replaced by asset `orders_regions_join``, and the decision record says `- join anchors and naming: preserved`, `- join null keys: assumed (UNCONFIRMED): Null keys match each other`, `- record order: preserved: J sorted by key as on the original Engine`.

## 3. Batch and iterative macros

In a pipeline a batch macro is usually a join with its control rows ([pipeline-mode.md](pipeline-mode.md#tool-to-step)). Written by hand:

A batch macro runs its body once per control record; the control record's fields replace settings in the macro's tools (the macro's Action tools say which). Write the body as a plain function whose parameters are those settings, and call it in the calling asset:

```python
def tag_region(df: pd.DataFrame, region: str, label: str) -> pd.DataFrame:
    """Macro `tag_region.yxmc`: 3 (Filter) `[region] = "<region>"` and 4 (Formula) tag = "<label>"; the control
    parameters fill <region> and <label> through Update Value actions 5 and 6."""
    kept, _ = ax.split_filter(df, lambda r: ax.eq(r["region"], region))
    return ax.apply_formula(kept, [("tag", "V_String", "20", lambda r: label)])


@dg.asset(group_name="weekly_sales")
def tagged_orders(orders: pd.DataFrame, region_labels: pd.DataFrame) -> pd.DataFrame:
    # 9 (batch macro tag_region.yxmc): once per control record of region_labels, outputs unioned by name
    parts = [tag_region(orders, row["region"], row["label"]) for row in region_labels.to_dict("records")]
    return pd.concat(parts, ignore_index=True) if parts else orders.iloc[0:0].assign(tag=pd.Series(dtype=object))
```

As pipeline steps: [pipeline-mode.md](pipeline-mode.md#iterative-macro-as-a-loop). An iterative macro feeds its Iteration output back until it is empty or the iteration limit is reached (`[Engine.IterationNumber]` counts from 0); write the loop with the limit and the limit behaviour (error, warn, or stop) the macro saved. Header lines name each macro tool as `<macro tool id>@<call id>` (`3@9 (Filter): folded into `tagged_orders``).

## 4. An In-DB chain

Connect In-DB (alias `aka:Warehouse`, table `sales`) -> Filter In-DB (`"amount" > 100`) -> Formula In-DB (`net`) -> Join In-DB (`stores`) -> Summarize In-DB -> Write Data In-DB, and a Data Stream Out into a Formula and a Sort. The chain is a warehouse pipeline, and the tools after it a pandas pipeline that reads its result. (Run on DuckDB with `dialect: duckdb`; not run against a hosted warehouse.)

```yaml
# Alteryx workflow `regional_sales`: the header is in ../regional_sales.py
type: dagster_community_components.WarehousePipelineComponent
attributes:
  asset_name: sales_by_store
  database_url_env_var: ALTERYX_CONN_WAREHOUSE
  dialect: snowflake                   # the warehouse's own dialect
  step_previews: true
  return_dataframe: true               # Data Stream Out (8): the pandas pipeline reads it
  steps:
    - id: big_sales                    # Connect In-DB, Filter In-DB, Formula In-DB
      source: {kind: table, table: sales}
      operations:
        - {op: filter, predicate: '"amount" > 100', label: Filter In-DB (3)}
        - {op: with_columns, expressions: {net: '"amount" * 0.9'}, label: Formula In-DB (4)}
    - id: by_store                     # Join In-DB, Summarize In-DB
      source: {kind: ref, ref: big_sales}
      operations:
        - {op: join, right: stores, on_columns: [store_id], how: left}
        - {op: group_by, group_by: [store], aggregations: {Sum_net: {col: net, agg: sum}}}
  sinks:
    - {from: by_store, table: sales_by_store, mode: replace}      # Write Data In-DB
```

```yaml
type: dagster_community_components.PandasPipelineComponent
attributes:
  asset_name: sales_by_store_banded
  upstream_asset_key: sales_by_store   # Data Stream Out
  operations:
    - {op: with_columns, expressions: {band: "CASE WHEN Sum_net > 200 THEN 'high' ELSE 'low' END"}}
    - {op: sort, by: [Sum_net]}
```

Header: `3 (LockInFilter): folded into `sales_by_store``, and so on for the others; `8 (LockInStreamOut): replaced by component `pandas_pipeline` asset `sales_by_store_banded``. The decision record says `- in-db: preserved: runs in the warehouse, the database's own SQL; order not guaranteed (no ORDER BY in Data Stream Out)`.

## 5. Python tool

A Python tool's notebook reads `Alteryx.read("#1")` and writes `Alteryx.write(df, 1)`. Keep its code unchanged behind a small shim:

```python
class _AlteryxShim:
    def __init__(self, inputs: dict):
        self.inputs, self.outputs = inputs, {}

    def read(self, name: str) -> pd.DataFrame:
        return self.inputs[name].copy()

    def write(self, df: pd.DataFrame, n: int, metadata=None) -> None:
        self.outputs[n] = df


@dg.asset(group_name="scoring")
def scored_customers(customers: pd.DataFrame) -> pd.DataFrame:
    # 6 (JupyterCode): the notebook's code cells, unchanged except the `from ayx import Alteryx` import
    Alteryx = _AlteryxShim({"#1": customers})
    df = Alteryx.read("#1")
    df["score"] = df["spend"] / df["visits"]
    Alteryx.write(df, 1)
    return Alteryx.outputs[1]
```

Packages the notebook installs (`Package.installPackages([...])`) go in the project's dependencies with `uv add`; the decision record names them.
