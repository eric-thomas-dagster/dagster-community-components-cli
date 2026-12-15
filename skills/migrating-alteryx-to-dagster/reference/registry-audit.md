# dagster-community-components 0.10.231 (0.10.232 changes noted per component): can each component reproduce an Alteryx tool?

Read-only audit of the installed package. Paths are relative to
`venv-reg/Lib/site-packages/dagster_community_components/`.

**Environment note: pandas is 3.1.2.** String columns now have dtype `str` (`StringDtype(na_value=nan)`), not `object`. Several components gate logic on `dtype == "object"`, and that gate is now silently skipped. Those cases are flagged below and were confirmed by running the same pandas calls in the venv.

## Common boilerplate (same in nearly every component; not repeated per section)

- **(c) asset_name.** Every component builds its key with `AssetKey.from_user_string(asset_name)`, which splits on `/`. So `a/b` becomes the two-part key `["a","b"]`. No component has a `key_prefix` field.
  - `PythonCallableAssetComponent` names its field `asset_key` instead and calls `.split("/")` itself (python_callable_asset/component.py:562).
  - `WarehousePipelineComponent`'s single-sink path uses `name=asset_name` instead (warehouse_pipeline/component.py:1389), so a `/` there is invalid. See its section.
- **(d) upstream_asset_key.** Always `AssetIn(key=AssetKey.from_user_string(k))`, which splits on `/`.
  - A shared `coerce_upstream_input` validator (for example summarize/component.py:284-306) merges `upstream_asset_key` and `upstream_asset_keys`.
  - In "single" mode it raises if more than one key is given.
- **(e) Common fields.** `deps`, `group_name`, `kinds`, `owners` and `description` exist on **every** component audited (checked through `model_fields`).
  - `group_name` defaults to `None`, except: Pivot, Unpivot and WindowCalculation (`"transforms"`), PipesPythonAsset and PythonCallableAsset (`"infrastructure"`), ShellCommandAsset (`"shell"`).
  - In the `assets/transforms/*` family, `kinds` becomes `dagster/kind/*` tags. If unset, a kind is inferred from keywords in the asset name, falling back to `python` (for example summarize/component.py:650-666).
- **Exception handling shared by most transforms:**
  - `_ingest_warehouse_query` has `try/except ImportError` around psycopg2. This is harmless.
  - A polars-import `try/except Exception` sets `pl = None`.
  - Column-lineage inference is wrapped in `try/except Exception: pass`. It affects metadata only.
  - The preview builder is wrapped in `try/except Exception`. It affects metadata only.
- **Partition filter block (most transforms).** Rows are selected by position, `_pk_base.iloc[sorted(_pk_keep)]`, so order is preserved. The index is **not** reset after filtering.
- **Polars input** is converted to pandas first. A dict input (partition fan-in) is `pd.concat(..., ignore_index=True)`.

---

## SummarizeComponent (assets/transforms/summarize/component.py)

**Fields:**
- `group_by` is required. It is a `_StrList` with no default (line 390), so it must be given, but `[]` is allowed.
- `aggregations: Dict` (line 400).
- `group_by_rename`, `backend` (pandas or polars), and `source` (SQL instead of an upstream asset).

**Aggregation strings.** First they go through `_ALTERYX_TO_PANDAS_AGG` (lines 767-801):

| Input string(s) | Becomes |
|---|---|
| `avg`, `average` | mean |
| `countdistinct`, `count_distinct`, `distinct_count`, `nuniq` | nunique |
| `stddev` | std |
| `variance` | var |
| `concat`, `groupconcat` | concat |
| `concat_unique` | concat_unique |
| `list` | list |
| `mode` | mode |
| `rptvertical`, `rpttext` | `"\n".join` |
| `rpthorizontal` | `", ".join` |
| `shortest`, `longest` | shortest / longest string by length |
| `spatialobj*` | spatial aggregations |
| `groupby`, `sort` | left unchanged (that is, an invalid aggregation) |

Then `_to_callable` (lines 882-930) handles:
- `concat`: `", ".join(str(v) for v in s.dropna())`. **The separator is fixed at `", "` and cannot be configured** (line 886).
- `concat_unique`: sorted and de-duplicated, joined with `", "`.
- `mode`: first mode.
- `list`.
- `countnull`, `count_null`, `null_count`, `countnulls`: `isna().sum()` (line 894).
- `countnonnull`, `count_non_null`, `non_null_count`: `notna().sum()`.
- `nunique`, `first`, `last`, `spatialobjcombine`.

Anything else, such as `sum`, `mean`, `min`, `max`, `count`, `median`, `std`, `var` or `size`, is passed straight to pandas. `size` is special-cased as the per-group row count (lines 990-1027).

**Named form.** `out: {col: src, agg: f}` produces `_named[out] = (src, f)` and calls `groupby.agg(**named)`. The simple form `out: f` uses `out` as both the source and output column. If both forms are used, the two results are merged on `group_by` (lines 1010-1012).

**groupby settings.** `upstream.groupby(group_by)` (line 987) uses pandas defaults, `sort=True, dropna=True`:
- **Groups with a NaN key are dropped.** Verified: the `None` group disappears.
- **Output is sorted by the group keys** (case-sensitive), not in first-appearance order as Alteryx outputs it.
- The polars path also sorts: `.sort(group_by)` (line 852).

**Behaviour verified with pandas 3.1.2:**

| Case | Result |
|---|---|
| `count` | Excludes NaN (pandas `count`). Alteryx "Count" counts every record, which is `size` here. "Count Non Null" is `count` or `count_non_null`. |
| `sum` of an all-NaN group | **0.0**, not null (pandas `min_count=0`). |
| `sum` on a numeric-looking **`str`** column | **String concatenation** (`'1','5'` gives `'15'`). The numeric coercion at lines 945/948 only fires for `dtype == "object"`, which pandas-3 `str` columns are not. |
| `mean` on a `str` column | Raises `dtype 'str' does not support operation 'mean'`. |
| `min` / `max` on a true `object` column | Coerced with `pd.to_numeric(errors="coerce")` (line 954). Non-numeric strings become NaN instead of being compared as text. `str`-dtype columns escape the coercion and compare lexically. |

**Empty `group_by` (whole frame).** This runs `upstream[col].agg(func)` (lines 974/979) and returns one row.
- Verified: **`first` and `last` raise `AttributeError: 'first' is not a valid function for 'Series' object`** in this mode.
- `size` is handled.
- With empty `group_by` and empty `aggregations`, it returns `{row_count: N}` (lines 869-877).
- With non-empty `group_by` and empty `aggregations`, it returns `drop_duplicates()` (line 860).

**group_by_rename.** Applied after aggregation; keys that are missing are ignored (lines 1031-1037).

**Polars backend.** Only sum, mean, min, max, count, median, std, var, first, last and nunique are supported; anything else raises (line 844). The callable aliases (`rptvertical` and so on) crash on `.lower()`.

**General questions:**
- (a) The result is `reset_index()`. Row order is group-key sorted, not input order.
- (b) Not much is swallowed:
  - Unparseable WKT inside spatial combine is skipped (lines 918-921).
  - Object columns are coerced to numeric, with a warning log (line 954).
  - Missing columns are **not** tolerated; pandas raises KeyError.

---

## SortComponent (assets/transforms/sort/component.py)

> **0.10.232:** a `stable` field (default `true`, line 385) makes the default path `sort_values(..., kind="stable")` (line 623, :787). The instability described below applies to 0.10.231 and earlier; the converter now sets `stable: true` and `na_position: first` instead of the `na_position_per_column` workaround.

**Fields:** `by` (line 344), `ascending`, `ascending_per_column` (a list of bools), `na_position` (default `last`), `na_position_per_column`, `reset_index` (default True), `limit`.

**Sort algorithm:**
- The default path is `upstream.sort_values(by=by, ascending=asc, na_position=na_position)` (line 752) with **no `kind=`**.
  - Multi-column sorts go through lexsort, which is stable.
  - **A single-column sort uses quicksort and is not stable.** Verified: ties are reordered. Alteryx Sort is stable.
- When `na_position_per_column` is set, the code instead does repeated stable `kind="mergesort"` passes, last key first (`_sort_with_per_column_na_position`, lines 199-216).
  - **Workaround for stability:** set `na_position_per_column` (for example `[last]`) to force the stable path.

**Other details:**
- No case-insensitive option and no key function. Python code-point order is used, so `"B" < "a"`.
- Pre-processing:
  - Duplicate column names are dropped, keeping the first (line 718).
  - An unordered Categorical key is cast to object (line 733).
  - An object column whose first 50 values mix Python types is cast with `astype(str)` (line 738). That turns numbers into strings, giving lexical order; NaN stays NaN.
- (a) Index reset when `reset_index=True` (line 753). `limit` is applied afterwards (line 756).
- (b) Nothing is swallowed. Missing `by` columns raise.

---

## UniqueDedupComponent (assets/transforms/unique_dedup/component.py)

**Fields:** `subset` (line 335), `keep` (`first`/`last`/`none`, default first), `output_mode` (`unique`/`duplicates`/`all`), `flag_column`.

**Semantics:**
- `drop_duplicates(subset, keep)` (line 728).
- Case-sensitive; no option to change it.
- NaN equals NaN for de-duplication. Verified: two NaNs collapse to one. `"X"` and `"x"` are kept apart.
- Which row is kept: the first occurrence by default. Alteryx Unique also keeps the first.

**`duplicates` mode** is `df[df.duplicated(subset, keep)]` (line 730). With `keep=first` this is exactly the complement of `unique`, matching Alteryx's D output. With `keep=none`, both outputs drop every copy, so they are no longer complements.

**General questions:**
- (a) **The index is not reset.** Order is preserved.
- (b) **Missing `subset` columns are silently dropped from the subset**, with a warning (lines 692-699).
  - If every subset column is missing, `subset=[]` is passed. Verified: pandas 3 raises `ValueError: not enough values to unpack`.

---

## DataframeJoin (assets/transforms/dataframe_join/component.py)

**Fields:**
- `left_asset_key`, `right_asset_key` (optional; unset means self-join), `additional_asset_keys`.
- `how` (inner, left, right, outer, cross, semi, anti), `on`, `left_on`, `right_on`.
- `suffixes` (default `["_x","_y"]`), `right_prefix`, `rename`, `drop_columns`, `keep_only_columns`.

**Merge call** (lines 914-921):

```python
left.merge(_right_in, how=how, on=on, left_on=left_on, right_on=_right_on_in, suffixes=tuple(suffixes))
```

If that raises, the code pre-renames overlapping right columns to `<c>__r` and retries (lines 922-960).

**Semi and anti** (`_semi_anti_join`, lines 218-247):
- Right keys are de-duplicated, then `left.merge(right_keys, how="left", indicator=True)`, keeping `both` or `left_only`.
- **Only the left columns survive**, and the index is reset.
- Anti on the left gives Alteryx's L output. Alteryx's R output needs the inputs swapped.

**Key columns in the output:**

| Join keys | Output (verified) |
|---|---|
| `on=[k]`, or `left_on=[k], right_on=[k]` with the **same** name | One collapsed `k` column. Overlapping non-key columns get `_x` / `_y`. Alteryx would also emit `Right_k`. |
| Differently named `left_on` / `right_on` | Both key columns are kept, for example `k` and `rk`. |

**right_prefix (Alteryx's `Right_` naming).** When `right_prefix` is set, before merging (lines 892-912) the code renames, on the right side:
- every right column that overlaps a left column and is **not** a join key, to `prefix+col`;
- every right key whose name differs from its left key.

Same-name keys are never prefixed, so they collapse. Verified with a pandas replay of that code path:
- `right_prefix='Right_'` with `on=[k]` gives `k, v, x, Right_v, y`.
- With `left_on=k, right_on=rk` it gives `k, v, x, Right_rk, Right_v, y`.

Non-overlapping right columns keep their bare names, which also matches Alteryx. `right_prefix` also changes how `rename` and `drop_columns` keys are resolved (`_resolve`, lines 605-632).

**NaN keys.** Not prevented. Verified: pandas matches NaN to NaN.

**Key dtype alignment** (`_align_join_dtypes`, lines 812-834):
- If the dtype strings differ and one of them is **exactly** `"object"` or `"string"`, both keys are cast with `astype(str)`.
- Otherwise both are cast with `astype(float)`, falling back to `astype(str)`.
- A pandas-3 `str` column is neither `"object"` nor `"string"`, so `int64` against `str` takes the float path. `'1'` matches `1`, and the **output key column becomes float64**.
- The cast is written back into `left`, so the output's key dtype changes.

**Row order:**
- Inner and left joins keep the left order.
- Outer joins come out **sorted by key**. Verified: `[1,2,3,4]`.
- Alteryx Join's J output is ordered by the join key.

**additional_asset_keys:**
- An N-way merge, applied one after another with the same `how`, `on` and `suffixes` (lines 961-972). It requires `on`; `left_on`/`right_on` raise (line 512).
- The inputs become `extra_{i}_<key>` slots. Dagster sorts input names, so with 10 or more extras the merge order becomes `extra_0, extra_1, extra_10, ..., extra_2`. See the DataframeUnion test below.

**Self-join** (lines 1024-1051):
- Triggered when `right_asset_key` is unset or equal to the left key.
- Right is a clone of left with **every** column prefixed (`right_prefix` or `Right_`).
- `right_on` is rewritten to the prefixed names, so self-join works **only with `left_on`/`right_on`**.
- With `on=[k]`, the right side has no `k`, so the missing-key fallback below fires and you get a positional concat. **This is wrong output and happens silently.**

**General questions:**
- (a) `merge` returns a fresh RangeIndex.
- (b) Swallowed or silent paths:
  - **Missing join keys:** log a warning, then do a **row-positional `concat(axis=1)` truncated to the shorter frame** (lines 858-876).
  - A merge failure is retried with renamed columns (lines 922-960).
  - A polars `maintain_order` TypeError is retried (lines 207-213).
  - Lineage `try/except` (lines 778/985).
  - `rename`, `drop_columns` and `keep_only_columns` ignore missing keys (lines 634-654). If no `keep_only_columns` entry exists, everything is kept.

---

## DataframeUnion (assets/transforms/dataframe_union/component.py)

**Fields:** `upstream_asset_keys` (line 242), `mode` (`by_name`/`by_position`, default by_name), `join` (`outer`/`inner`), `ignore_index` (default True).

**Modes:**
- `by_name`: `pd.concat(dfs, ignore_index=True, join=join)` (line 571).
  - Column order is first-appearance order: first input's columns, then new ones. Verified.
  - Missing columns become NaN, and int columns turn into float.
  - With `join=inner`, only the common columns are kept.
- `by_position` (lines 554-568): column names come from the first input.
  - **Extra columns in later inputs are silently truncated** (line 559).
  - Short inputs are padded with `pd.NA`.

**Input order** is `dfs = list(kwargs.values())` (line 540), with ins `input_{i}` (lines 468-471).
- **Verified: Dagster passes kwargs in sorted input-name order.** With 12 inputs the order is `[0,1,10,11,2,...,9]`.
- So with 11 or more upstreams, **the union order does not follow `upstream_asset_keys`**.

**General questions:**
- (a) Index reset (`ignore_index`).
- (b) **Duplicate column names inside an input are silently dropped**, keeping the first (lines 547-550). Lineage `try/except` (lines 610/629).

---

## AppendFields (assets/transforms/append_fields/component.py)

**Fields:** `source_asset_key` (line 307), `fields`.

**This is not a cartesian product.** `source_df = source_df.iloc[0:1]` keeps **only the first source row** (line 629) before a cross-merge on a constant key (lines 644-647). Alteryx Append Fields emits targets × sources.

**Name collisions.** Source columns already present in the target are **silently dropped**, with only an info log (lines 635-642). Alteryx keeps them with a prefix.

**General questions:**
- (a) `merge` resets the index. Target order is preserved.
- (b) Only the duplicate-column drop above; nothing else is swallowed.

---

## SampleComponent (assets/transforms/sample/component.py)

**Fields:** `method`, `sample_size`, `frac`, `random_state` (default 42), `replace`, `weights`, `range_start`, `range_end`.

**Methods** (lines 686-732):

| Method | Behaviour |
|---|---|
| `random` | `df.sample(n` or `frac)`. An oversized `n` is silently clipped, with a warning (lines 697-702). |
| `range` | `iloc[range_start-1 : range_end]`, 1-based and inclusive. |
| `head` | `head(n)` |
| `tail` | `tail(n)` |
| `every_nth` | `iloc[::n]`. **The first row is included**: 1-based records 1, n+1, 2n+1. |
| `skip_head` | `iloc[n:]` |

**Not handled:**
- No `group_by`, so Alteryx's grouped First N / Last N / 1-of-N cannot be expressed.
- No deterministic "first N%".

**General questions:**
- (a) Every branch does `reset_index(drop=True)`.
- (b) Only the oversized-sample clipping.

---

## RecordIdComponent (assets/transforms/record_id/component.py)

**Fields:** `output_column`, `start` (1), `step` (1), `sort_by`, `sort_ascending`, `group_by`, `id_prefix`.

**Behaviour:**
- **The column is appended last** (`df[output_column] = ...`, lines 687/689). Alteryx puts RecordID first by default.
- dtype is int64, from `range` / `cumcount`. With `id_prefix` it becomes str.
- If `sort_by` is set: `sort_values` (single column, so not stable) plus a reset (line 684).
- If `group_by` is set: `groupby().cumcount()` (line 687). **Rows with a NaN group key get NaN**, which also changes the dtype to float. Verified.

**General questions:**
- (a) The index is reset only when `sort_by` is set; order is otherwise preserved.
- (b) Nothing swallowed.

---

## RunningTotalComponent (assets/transforms/running_total/component.py)

**Fields:** `value_column` (one column only), `output_column` (default `running_<col>`; Alteryx uses `RunTot_<col>`), `group_by`, `sort_by`, `agg_function` (sum, count or mean).

**Behaviour:**
- Sum uses `cumsum()`, or `groupby().cumsum()` (lines 706-710). **A NaN row outputs NaN**, and the total carries on afterwards. Verified: `[1, NaN, NaN, 5]`. Alteryx treats null as 0 and emits the running value.
- NaN group keys give NaN.
- Mean is computed with `expanding().mean()`.

**General questions:**
- (a) The index is reset only when `sort_by` is set.
- (b) **A missing `value_column` returns the upstream unchanged**, with a warning (lines 679-684).
  - Object columns are coerced to numeric (line 690). That gate never fires for pandas-3 `str` columns, so `cumsum` on a numeric-looking `str` column would concatenate strings.

---

## CrossTabComponent (assets/transforms/cross_tab/component.py)

> **0.10.232:** `concat` now joins the cell's non-Null values with `concat_separator` (default `,`, lines 361, 735-741); `merge_case_insensitive_headers` and `sanitize_headers` exist (365, 373); `fill_value` accepts null. Still as below: Null group keys are dropped and headers sort by code point.

**Fields:**
- `index_column` (str or list; multiple group fields are fine), `pivot_column`, `value_column` (str or list).
- `agg_func` (str or `{col: func}`, default `sum`), `fill_value` (**default 0**), `pivot_values`.

**Implementation:** `pd.pivot_table(index, columns, values, aggfunc, fill_value).reset_index()` (line 738), so group columns become regular columns.

**Behaviour:**
- **Headers are sorted** case-sensitively (`'B','Z','a b'`).
- The index is sorted.
- **NaN group keys are dropped** (`dropna=True`).
- Header names are `str(value)` (lines 746-750). A float header comes out as `'1.0'`.
- **Spaces and special characters are not sanitized.** Alteryx replaces them with `_`.
- Multiple values are flattened to `value_header`.
- A cell whose only value is NaN gets `fill_value`, so a sum shows 0. Verified.

**Aggregations:** any pandas name, plus the aliases avg, average, stddev, variance, countdistinct and distinct_count (lines 704-708). **`concat` is mapped to `first`** (line 707), so concatenation is silently wrong.

**pivot_values** turns the column into a Categorical with `observed=False` (lines 721-734).

**General questions:**
- (a) The output is reset and sorted.
- (b) **Any missing column returns the upstream unchanged**, with a warning (lines 695-702).

---

## PivotComponent (transforms/pivot/component.py)

**Fields:**
- `index_columns` (list), `pivot_column`, `value_column`, `agg_func` (default sum), `fill_value` (**default None**, that is NaN).
- `column_prefix`, `value_columns` (`[{column, agg_func, alias}]`), `pivot_values`, `column_naming_pattern` (`$V` / `$N`).

**Implementation:** `df.pivot_table(...)` (lines 440 and 460), then `.reset_index()`.

**Behaviour:**
- Header and index ordering are sorted and NaN keys are dropped, exactly as in CrossTab.
- Header names are `str(c)` (line 465), optionally with `column_prefix` or the naming pattern.
- `concat` is mapped to `first` (line 416).
- `pivot_values` filters out rows whose value is not declared (line 428), then reindexes (line 467).

**General questions:**
- (a) Reset.
- (b) Missing columns return the upstream unchanged (lines 370-376). Preview `except: pass` (lines 485-489).

The asset decorator passes `kinds=` directly (line 345).

---

## TransposeComponent (assets/transforms/transpose/component.py)

**This is a true matrix transpose (`DataFrame.T`), not Alteryx Transpose.**

**Fields:** `index_column`, `reset_column_name`.

**Implementation:** `upstream.set_index(index_column).T.reset_index()`, or `upstream.T.reset_index()` with no index column (lines 641-650). Rows become columns.

**For Alteryx Transpose (key fields plus Name/Value) use UnpivotComponent.**

**General questions:**
- (a) Reset.
- (b) Nothing swallowed.

---

## UnpivotComponent (transforms/unpivot/component.py)

**Fields:** `id_columns`, `value_columns` (None means all others), `var_name` (`variable`), `value_name` (`value`), `drop_null_values`.

**Implementation:** `df.melt(id_vars, value_vars, var_name, value_name)` (lines 401-406).

**Behaviour:**
- **Row order is column-major**: all rows for the first value column, then the next. Alteryx Transpose is row-major (each input row's fields together). Reproducing it needs a record ID first, then a **stable** sort on that ID.
- The output column order is the id columns, then var, then value.
- The value column dtype is inferred. Mixed types become object, not Alteryx's forced string.
- Columns that are neither id nor value columns are dropped.

**General questions:**
- (a) melt resets the index.
- (b) Swallowed or silent paths:
  - **Missing id or value columns are skipped**, with a warning (lines 333-344).
  - Name collisions are auto-renamed (lines 358-395).
  - `drop_null_values` uses `self.value_name` even after a rename (line 408), which raises KeyError if `value_name` had to be renamed.
  - Preview `except: pass`.

---

## TextToColumns (assets/transforms/text_to_columns/component.py)

**Fields:** `column`, `separator` (`,`), `max_splits`, `output_columns`, `expand_to_rows`, `keep_source`, `strip_whitespace` (default True), `on_insufficient_parts` (`pad` or `error`).

**Splitting:**
- `str.split(separator, expand=True, n=max_splits)` (line 719).
- **A separator longer than one character is treated as a regex** (pandas `regex=None` rule). Verified: `'.'` is literal, `'[0-9]+'` acts as a regex.
- Alteryx treats every character of the delimiter string as a separate delimiter. That is not handled.

**max_splits.** It is the number of **splits**, so you get `max_splits+1` columns, with the remainder in the last one. Verified: `n=2` on `'a b c d'` gives `a | b | c d`. To match Alteryx "N columns", set `max_splits = N-1`.

**Column naming:**
- `output_columns[i]`, or else `{column}_{i}`, **0-based** (lines 741-751). Alteryx uses `{column}1..N`.
- New columns are appended at the end of the frame (line 760).

**Bugs and gaps:**
- **`strip_whitespace` is a no-op in column mode on pandas 3.** It checks `col.dtype == object` (line 738), and the split columns are `str` dtype. Verified.
- `on_insufficient_parts=pad` fills missing parts with NaN.

**NaN handling:**
- Non-object source columns are cast with `astype(str)` (line 708). A pandas-3 `str` column is recast, which keeps NaN.
- A NaN value gives NaN in every part.
- In row mode it gives one NaN row.

**Split to rows:** `str.split` then `explode` (lines 711-717). Empty tokens are kept; there is no "skip empty" option.

**General questions:**
- (a) Split-to-rows resets the index. Column mode keeps it.
- (b) **Duplicate column names after the concat are silently dropped**, keeping the first (lines 761-762). If a split column's name collides with an existing column, the split values are lost.

---

## MultiRowFormulaComponent (assets/transforms/multi_row_formula/component.py)

**Fields:** `operations: [{column, output_column, operation, periods, window, min_periods}]`, `sort_by`, `group_by`.

**Operations** (lines 692-715): lag, lead, rolling_mean, rolling_sum, rolling_min, rolling_max, rolling_std, diff, pct_change, cumsum, cummax, cummin.

**No arbitrary expression.** It cannot refer to the previously computed value of the row being built (no `[Row-1:NewField]` recursion).

**Bug: grouped rolling operations silently return all NaN.** `df.groupby(g)[col].rolling(...)` returns a MultiIndex Series, and assigning it misaligns (lines 696-705). Verified: `[NaN, NaN, NaN]`.

**General questions:**
- (a) The index is reset only when `sort_by` is set (single-column, unstable sort).
- (b) **An unknown operation is skipped with a warning** (line 717).

---

## WindowCalculationComponent (transforms/window_calculation/component.py)

**Fields:** `partition_by`, `order_by` (`"col desc"` suffix allowed), `operations: [{output, func, column, periods, window, n}]`.

**Functions:** row_number, rank (method=min), dense_rank, lag, lead, cumsum, cummax, cummin, moving_avg, moving_sum, ntile and cume_dist (lines 379-428). Unknown functions raise.

**No arbitrary or recursive expression.**

**General questions:**
- (a) **The output is re-sorted by `order_by` and the index reset** (line 371), so the input order is lost. Groups use `sort=False`.
- (b) Only preview `except: pass` (lines 433-437).

---

## MultiFieldFormulaComponent (assets/transforms/multi_field_formula/component.py)

**Fields:** `expression` (with `{col}`), `columns`, `output_prefix`, `output_suffix`.

**Evaluation:**
- `{col}` is replaced textually with `upstream['<col>']` (line 669). A column name containing `'` breaks this.
- It is then evaluated with Python `eval` (lines 672-675), with globals `{"upstream": df, "df": df, "pd": pd, "np": np, <col>: df[col]}`. Builtins are available implicitly.
- `upstream` is the frame being mutated, so later columns see earlier outputs.
- The output name is prefix + col + suffix. With no prefix or suffix the column is overwritten in place.

**General questions:**
- (a) Index kept.
- (b) **Missing columns are skipped with a warning** (lines 666-668). Eval errors are logged and **re-raised** (lines 677-679).

---

## GenerateRowsComponent (assets/transforms/generate_rows/component.py)

**Fields:**
- `mode` (`repeat`/`append`/`cross_join`/`loop_expression`), `n`, `new_rows`.
- `create_column`, `init_expression`, `condition_expression`, `loop_expression`, `loop_max_iterations` (default 100000), `reset_index`.

**loop_expression mode** (lines 691-738):
- Evaluated with Python `eval`. The scope is `{"pd", "np", "row": <row dict>}`, plus `value` and `<create_column>` for the condition and loop expressions.
- **Upstream columns are not bound as bare names**; use `row['Col']`.
- Upstream columns are kept, and rows are emitted row by row (input row, then loop iterations).

**No upstream.** `build_defs` raises unless exactly one of `upstream_asset_key` or `source` is set (line 523). It **cannot create rows from scratch**; feed it a one-row InlineDataframe, or a `source` SQL such as `SELECT 1`.

**General questions:**
- (a) Index reset by default.
- (b) Swallowed or silent paths:
  - **An init error skips the row** (lines 713-717).
  - **A condition error silently ends the loop** (lines 721-725).
  - A loop-expression error ends the loop with a warning (lines 727-731).
  - Hitting `loop_max_iterations` truncates silently.
  - **An unknown mode, or `append`/`cross_join` without `new_rows`, passes the data through unchanged** with a warning (lines 740-744).

---

## DataCleansingComponent (assets/transforms/data_cleansing/component.py)

**Fields:** `null_handling` (`drop`/`fill`/…), `null_fill_value`, `trim_whitespace`, `normalize_case` (`upper`/`lower`/`title`), `remove_punctuation`, `columns`.

**Default columns.** If `columns` is not set, it uses `select_dtypes(include="object")` (line 684). Pandas 3 includes `str` columns in this; verified.

**Null replacement:**
- `fill` with `null_fill_value=None` fills string columns with `""` and **every numeric column** with 0 (lines 696-703). This is Alteryx's "blanks for strings, 0 for numbers".
- The numeric fill ignores `columns` and applies to all numeric columns.
- Setting `null_fill_value` uses that value for string columns only.

**Text cleanup:**
- `trim_whitespace`: `astype(str).str.strip()` (line 710). This **casts numeric columns listed in `columns` to strings**.
- `remove_punctuation`: `string.punctuation` (line 718).
- **Not handled:** removing tabs, line breaks or duplicate whitespace (only leading and trailing whitespace is stripped), and removing letters or numbers.

**General questions:**
- (a) Index kept.
- (b) Missing columns are skipped with a warning (lines 706-708).

---

## FindReplace (assets/transforms/find_replace/component.py)

**Fields:** `lookup_asset_key`, `lookup_key_column`, `lookup_value_column`, `target_column`, `output_column`, `default_value`.

**Implementation:** `dict(zip(lookup keys, lookup values))` then `.map()` (lines 649-654).

**Behaviour:**
- **Exact whole-value match only.** No substring ("any part of field") or starts-with matching.
- **Case-sensitive**, with no option to change it.
- Duplicate lookup keys: the last one wins.
- Without `default_value`, the original value is kept when there is no match. A matched key whose replacement is NaN also falls back to the original.
- **No "append field(s) to record" mode**; only one replacement column is written.

**General questions:**
- (a) Index kept.
- (b) **A missing target or lookup column returns the upstream unchanged** (lines 635-647).

---

## RegexParser, DatetimeParser, TileBinning, DynamicRename, CountRecords

**RegexParser** (assets/transforms/regex_parser/component.py). Modes: extract, match, replace, split.
- Python `re`. `flags` is an int (2 means IGNORECASE). The default is case-sensitive; Alteryx defaults to case-insensitive.
- **extract**: `str.extract`. A pattern with no groups is auto-wrapped in parentheses (lines 755-760). Output names are `output_columns`, or `{col}_extracted_{i}` (0-based); collisions get `_2` and so on.
- **match**: `str.match` (line 789). **Anchored at the start only, not a full match** (Alteryx Match is a full match).
- **replace**: `str.replace(regex=True)` (line 793). Back-references use `\1`, not `$1`.
- **split**: always splits to rows (line 796); there is no tokenize-to-columns option.
- Swallowed: a missing column returns the upstream unchanged (lines 726-732), and `re.error` during the group probe is ignored (lines 756-760).

**DatetimeParser:**
- `pd.to_datetime(src, format=input_format, errors=...)` (line 662). Uses strptime format codes, not Alteryx's.
- The output overwrites `date_column` by default and is datetime64 unless `output_format` is set.
- Default `on_parse_error="coerce"`: **bad values silently become NaT**.
- **`on_parse_error="ignore"` crashes on pandas 3**. Verified: `errors must be one of 'raise', or 'coerce'`.
- A missing column returns the upstream unchanged (lines 648-653).

**TileBinningComponent:**
- `pd.cut` for equal_width or custom, `pd.qcut(duplicates="drop")` for equal_freq (lines 666-673).
- The output is an **Interval categorical** in `{col}_bin`, not Alteryx's integer `Tile_Num`.
- `include_numeric_label` always uses **equal-width** `pd.cut(labels=False)` (line 678), even when `method=equal_freq`. This is a bug.

**DynamicRename:**
- Modes: `first_row` (takes headers from row 0 and drops it), `add_prefix`, `add_suffix`, `replace` (regex on names), `mapping`, `mapping_from_column` (lines 451-492).
- Missing columns are ignored.

**CountRecords:**
- `groupby(group_by).size()` (line 661). Groups are sorted and **NaN keys dropped**.
- Without `group_by`, returns `{count: len}`. The default column is `count` (Alteryx uses `Count`).
- No swallowing.

---

## InlineDataframeComponent (assets/sources/inline_dataframe/component.py)

**Construction:** `pd.DataFrame(rows, columns=columns)` (line 206).
- **No coercion of numeric-looking strings**: quoted `"10"` stays a `str` column. Unquoted YAML numbers stay int or float.
- **`""` stays `""`**. Only YAML `null`/`~` becomes NaN. Verified.

**Dtypes:**
- `Int64`, `Int32`, `Int16`, `Int8`, `float64` and `float32` go through `pd.to_numeric(errors="coerce")`, then `astype` (line 217). `""` and non-numeric values **silently become NaN**.
- Any other dtype uses `astype(dtype)` (line 219). Lowercase `int64` on data containing `""` fails here.
- **On a cast failure, the column is silently converted to str**, with a warning (lines 220-225).

**Fields:** `asset_name`, `columns`, `rows`, `dtypes`, `group_name`, `description`, `owners`, `asset_tags`, `kinds`, `deps`, `freshness_*`. Key built at line 191.

---

## File and database I/O

**DataframeFromCsvComponent:**
- Reads with `pd.read_csv(delimiter, encoding, parse_dates, dtype=dtype, skiprows, nrows)` (lines 695-703).
- **Types are inferred.** `dtype` is a per-column `Dict[str,str]` only, so "read everything as string" means listing every column.
- `keep_default_na` is pandas' default, so `""`, `NA` and `null` become NaN. Alteryx reads them as empty strings.
- `delimiter` and `encoding` default to `auto` (csv.Sniffer and charset-normalizer). Encoding errors fall back silently to cp1252, then latin-1 (line 689).
- Globs use `glob.glob` (line 632), **unsorted**.
- **A missing file returns an empty DataFrame** with only a warning (lines 735-739).

**DataframeToCsvComponent:**
- Writes with `df.to_csv(path, sep, index=include_index (default False), encoding="utf-8")` (lines 860-865).
- The header is always written. There are no quoting or `na_rep` options, and the line terminator is the OS default (`\r\n` on Windows).
- Returns a `MaterializeResult` (sink).
- Silent path: `try/except ValueError/KeyError` around legacy `{partition_date}` formatting (lines 837-848).

**DataframeFromExcelComponent:**
- `pd.read_excel(sheet_name (default 0), header=header_row, skiprows, nrows, usecols, dtype, parse_dates)` (lines 570-579). Types are inferred.

**DataframeToExcelComponent:**
- `df.to_excel(path, sheet_name="Sheet1", index=False)` (lines 739-744).
- **It always rewrites the whole workbook.** There is no append-sheet or overwrite-sheet-only mode.

**DataframeFromYxdbComponent:**
- Uses `import_yxdb`, falling back to `yxdb.YxdbReader` (lines 302-341).
- `if_missing` defaults to `raise`; `empty` returns an empty frame (lines 92-100 and 278-287).

**DataframeToTableComponent:**
- `to_sql(..., index=False)` (lines 833, 891, 893).
- **`if_exists` defaults to `replace`**, which drops the whole table.
- Supports insert, update, delete and upsert.
- Connection: `resource_key` (`get_engine()` or `.connection_string`, lines 745-755) **or** `database_url` / `database_url_env_var`.

**DataframeFromSqlComponent:**
- **Env-var URL only**: `database_url_env_var` is required (line 258); no resource support.
- Runs `pd.read_sql(query, create_engine(env))` (lines 565-571).

**DatabaseQueryComponent:**
- `database_url` or `database_url_env_var` only (lines 251-261, 676).
- **No resource for reading**; `resource_key` exists only on the optional `sinks`.
- Errors are logged and re-raised (lines 917-919).

---

## FilterComponent (assets/transforms/filter/component.py)

**Fields:** `condition` (line 317), `negate` (line 320), `backend`.

**There is a single output only.** Alteryx's False output needs a second Filter with `negate: true`.

**pandas path:**
- Column names containing `.`, `-` or spaces, or starting with a digit, are auto-backtick-quoted (lines 660-679).
- First try: `upstream.query(expr)` (line 682).
- **Fallback scope** (lines 697-711): `eval(flat_condition, {"df": upstream, "pd": pd, "np": np, "context": context, **{c: upstream[c] for c in columns}})`. Every column is bound as a bare name, and builtins are implicit.
- A scalar bool result is broadcast to every row (lines 715-716).

**polars path:** a SQL `WHERE` clause (lines 644-652).

**Comparisons:** string comparisons are case-sensitive (Alteryx `=` on strings is case-insensitive). Null comparisons are False.

**General questions:**
- (a) **Index not reset.** Order preserved.
- (b) Swallowed paths:
  - Any `query()` exception falls through to `eval`, with a warning (lines 683-688).
  - **A KeyError while applying the mask passes the upstream through unchanged** (lines 719-726).
  - Preview `try/except`.

---

## FormulaComponent (assets/transforms/formula/component.py)

**Fields:** `expressions: Dict[out_col, expr]` (line 313), applied in order; `drop_source_columns`.

**Evaluation:**
- A new column is first created as `pd.NA` (line 656).
- First try: `df.eval(expr)` (line 658).
- **Fallback scope** (lines 679-692): `eval(flat_expr, {"df": df, "pd": pd, "np": np, "context": context, **{c: df[c] for c in df.columns}})`. This includes earlier outputs and the just-created NA column.

**General questions:**
- (a) Index kept.
- (b) Swallowed paths:
  - Any `df.eval` exception falls back, with a warning (lines 660-663).
  - **A KeyError, NameError, ValueError, TypeError or AttributeError in the fallback sets the whole column to NaN and continues** (lines 693-706). Only other exception types re-raise (lines 707-709).

---

## WarehousePipelineComponent (assets/transforms/warehouse_pipeline/component.py)

**What it is.** It compiles CTE SQL that runs **in a warehouse**: duckdb, postgres, snowflake, bigquery, redshift, databricks, mssql or mysql (line 138). It does not take upstream DataFrames.

**YAML shapes:**
- Flat shape: `source` + `operations` + `output_table` (+ `mode`).
- Multi shape: `steps: [{id, source, operations}]` + `sinks` (lines 1282-1313).

**Source kinds** (lines 685-716): `table` (or flat `upstream_table`), `ref` (an earlier step), and `sql` (an inline SELECT).

**Operations** (`_VALID_OPS`, line 141). Field names:

| Op | Fields |
|---|---|
| `filter` | `predicate` (raw SQL) |
| `with_columns` | `expressions: {out: sql_expr}` |
| `select` | `columns` (`'a AS b'` allowed) |
| `drop` | `columns`; duckdb, snowflake, bigquery and databricks only |
| `rename` | Always raises; use `select` with aliases |
| `group_by` | `group_by`, `aggregations` (simple or `{col, agg}`) |
| `sort` | `by`, `descending`, `nulls_last` |
| `limit` | `n` |
| `top_n` | `sort_by`, `n`, `ascending` |
| `top_n_per_group` | `group_by`, `sort_by`, `n`, `ascending` |
| `dedup` | `subset`, `order_by`, `descending` |
| `distinct` | (none) |
| `union` | `other` (table or `{ref}`), `distinct`, `select_cols` |
| `join` | `right`, `how` (inner/left/right/outer/cross/semi/anti), `on_columns` or `on`, or `left_on` + `right_on`, `select_cols` |
| `pivot` | `index`, `pivot_column`, `value_columns`, `pivot_values` (**required**), `agg_func`, `fill_value` |
| `lookup` | `right`, `on_*`, `output_mode` (columns/is_match), `match_sort_by` |
| `window_calculation` | `function` (ntile or cume_dist), `order_by`, `group_by`, `n` |
| `unpivot` | `id_columns`, `value_columns`, `var_column`, `value_column` |
| `rank` | `order_by`, `method` (rank/dense_rank/row_number/ntile/cume_dist), `group_by` |
| `sql` | `sql` (**a raw SQL step**, using `<<self>>` / `<<step_id>>` templating, lines 321-331) |

**Aggregations:** sum, mean/avg, min, max, count, nunique, median, stddev, variance (line 158). No concat, first or last.

**Caveats:**
- An `ORDER BY` inside a CTE does not guarantee the order of later steps.
- A join's default `_l.*, _r.*` produces duplicate column names on overlap.

**Asset key:**
- The single-sink asset uses `name=asset_name` (line 1389), so a `/` in it is invalid.
- In the multi-sink path, one place builds the key as `AssetKey([name])` without splitting (line 1679) while another uses `from_user_string` (line 1776). The two are inconsistent.

**Other fields:** `return_dataframe` (selects the sink back into pandas), `dry_run`.

---

## Python and shell components

**PythonAssetComponent** (assets/infrastructure/python_asset/component.py).

Fields:
- `asset_name` (`/` path allowed), `code`.
- `inputs: {name: upstream_key}` (names must be identifiers, line 188), `params`, `timeout_seconds` (60).
- `deps`, `group_name`, `description`, `owners`, `asset_tags`, `kinds`.

How it runs:
- Upstream values are loaded by the IO manager and pickled to a subprocess: `[sys.executable, this_file, "--python-asset-worker"]` (lines 101-106). **This works on Windows; no bash is involved.**
- The code runs with `exec`. Each input is bound under its own name and in `inputs`, along with `params`. **You must assign `result`**, which becomes the output (lines 131-138).
- Gotcha: the result travels back as pickle over **stdout**. **Any `print()` in the user code corrupts the pickle** and fails with "unreadable output" (lines 112-118, 138).
- Errors are re-raised as RuntimeError.

**PipesPythonAssetComponent:**
- Fields: `script_path` or `callable_path`, `mode` (virtualenv or external_python), `requirements`, `venv_path`, `python_executable`, `args`, `env_vars`, `cwd`, `extras`, `config_schema`, `check_specs`, `timeout_seconds`, `group_name` (default "infrastructure").
- Uses `dg.PipesSubprocessClient` (line 491). **Upstream DataFrames are not passed in**; data must be exchanged through files, a database or Pipes `extras`.

**PythonCallableAssetComponent:**
- Fields: `asset_key` (split on `/`, line 562), `callable_path`, `args`, `kwargs`, `inputs` (upstream values passed as keyword arguments, line 520), `input_defaults`, `context_mode`, `params`.

**ShellCommandAssetComponent** (assets/infrastructure/shell_command_asset/component.py).

Fields:
- `command`, `command_asset_key`, `interpreter`, `script`, `cwd`, `env_vars`, `template_vars`.
- `success_exit_codes`, `skip_on_exit_code`, `timeout_seconds`, `fail_on_output_pattern`, `continue_on_failure`, `return_last_stdout_line`, `parse_json_output`, `cron_schedule`, `run_window*`, `group_name` ("shell").

Behaviour:
- The upstream (`command_asset_key`) value **is the command string** (lines 1252-1254). DataFrames are not passed in.
- On Windows the default interpreter is Git for Windows' bash if present, else cmd (lines 685-697). pwsh, powershell, cmd and others can be selected.
- `continue_on_failure=True` turns failures into a successful materialization with `failed: true` metadata (lines 941-950).

---

## Top 10 gaps for reproducing typical Alteryx behaviour

1. **AppendFields is not cartesian.** It keeps only the first source row (append_fields/component.py:629) and silently drops colliding source columns (lines 635-642).
2. **TransposeComponent is a matrix `.T`, not Alteryx Transpose** (transpose/component.py:641-650). UnpivotComponent is the substitute, but `melt` comes out column-major (unpivot/component.py:401-406), so you need a record ID plus a stable sort to get Alteryx's row-major order.
3. **Summarize on pandas 3:**
   - sum on numeric-looking `str` columns concatenates strings, because the coercion is gated on `dtype == "object"` (summarize/component.py:945-954);
   - whole-frame `first`/`last` raise (line 974);
   - NaN group keys are dropped and the output is key-sorted (line 987);
   - `concat` has a fixed `", "` separator (line 886);
   - `count` excludes nulls.
4. **DataframeJoin has silent wrong-output paths:**
   - missing join keys fall back to a positional row concat (dataframe_join/component.py:867-876);
   - a self-join using `on=` always hits that fallback (lines 1029-1051);
   - NaN keys match NaN;
   - key dtypes are coerced to float or str in place (lines 812-834);
   - same-name keys collapse, so there is no `Right_<key>` (lines 892-912);
   - only one output, so L, J and R need separate assets.
5. **SortComponent is not stable for single-column sorts.** The default `sort_values` has no `kind=` (sort/component.py:752). The only stable path is setting `na_position_per_column` (line 213). RecordId, RunningTotal and MultiRowFormula's `sort_by` share the same problem.
6. **Formula and Filter swallow errors:**
   - Formula sets the whole column to NaN on KeyError, NameError, TypeError and similar (formula/component.py:693-706).
   - Filter passes all rows through on a KeyError (filter/component.py:719-726).
   - Both evaluate Python or pandas semantics, not Alteryx expressions, so string `=` is case-sensitive.
7. **TextToColumns:**
   - a multi-character delimiter is a regex, not a character set (text_to_columns/component.py:719);
   - output names are 0-based `{col}_{i}` (line 751);
   - `max_splits` counts splits, not columns;
   - `strip_whitespace` is a no-op on pandas 3 (line 738);
   - colliding columns are silently dropped (lines 761-762).
8. **DataframeUnion input order breaks with 11 or more inputs.** Dagster sorts the `input_{i}` names, so input_10 comes before input_2 (dataframe_union/component.py:468-471, 540; verified). `by_position` also truncates extra columns silently (line 559). The same sorting affects Join's `additional_asset_keys` slots (dataframe_join/component.py:537-540).
9. **MultiRowFormula has no expression or recursion support**, and **grouped rolling operations return all NaN** (multi_row_formula/component.py:696-705). Unknown operations are skipped silently (line 717). WindowCalculation also re-sorts the output (window_calculation/component.py:371).
10. **Many components pass data through unchanged, or return empty, on a missing column or file:**
    - RunningTotal (running_total/component.py:679-684), CrossTab (cross_tab/component.py:695-702), Pivot (pivot/component.py:370-376), FindReplace (find_replace/component.py:635-647), RegexParser (regex_parser/component.py:726-732), DatetimeParser (datetime_parser/component.py:648-653);
    - CSV reader on a missing file returns an empty frame (dataframe_from_csv/component.py:735-739);
    - GenerateRows with an unknown mode (generate_rows/component.py:740-744).

    Related: CrossTab and Pivot map `concat` to `first` (cross_tab:707, pivot:416), and DataCleansing cannot remove tabs, line breaks, duplicate whitespace, letters or numbers (data_cleansing/component.py:705-718).

Smaller items:
- FindReplace is exact-match only, with no substring or append mode (find_replace:649-654).
- Sample has no group_by (sample:686-732).
- RecordId is appended as the last column (record_id:687-689).
- RunningTotal outputs NaN on null rows (running_total:706-710).
- DatetimeParser `on_parse_error='ignore'` crashes on pandas 3 (datetime_parser:661-662).
- PythonAsset breaks if the user code calls `print()` (python_asset:113, 138).
