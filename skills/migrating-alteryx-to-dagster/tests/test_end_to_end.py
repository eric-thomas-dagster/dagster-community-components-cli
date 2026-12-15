"""Convert the synthetic workflow, load the generated project with Dagster and materialize every asset in-process.
Expected values are worked out by hand from Alteryx's documented behaviour (see make_fixtures.py), not observed in
Designer. Needs the registry extra: pip install -e .[registry]"""
import importlib
import math
import os
import sys
from pathlib import Path

import pandas as pd
import pytest

dg = pytest.importorskip("dagster")
pytest.importorskip("dagster_community_components")

from alteryx_to_dagster.convert import convert_paths  # noqa: E402

FIX = Path(__file__).parent / "fixtures"
SAMPLES = FIX / "prior_art"


def _materialize(tmp_path, sources, pkg):
    out = tmp_path / "proj"
    results = convert_paths(sources, out, pkg, [])
    data = tmp_path / "data"
    (data / "out").mkdir(parents=True)
    (data / "tmp" / "alteryx-test").mkdir(parents=True)
    os.environ["ALTERYX_DATA_DIR"] = str(data)
    sys.path.insert(0, str(out / "src"))
    try:
        for m in [m for m in sys.modules if m == pkg or m.startswith(pkg + ".")]:
            del sys.modules[m]
        defs_mod = importlib.import_module(f"{pkg}.definitions")
        defs = defs_mod.defs() if callable(defs_mod.defs) else defs_mod.defs
        if not isinstance(defs, dg.Definitions):
            defs = dg.Definitions.merge(defs)
        job = defs.resolve_implicit_global_asset_job_def()
        res = job.execute_in_process(instance=dg.DagsterInstance.ephemeral())
        assert res.success
        return results, res, data
    finally:
        sys.path.remove(str(out / "src"))


def val(res, name):
    return res.asset_value(dg.AssetKey(name))


@pytest.fixture(scope="module")
def core(tmp_path_factory):
    return _materialize(tmp_path_factory.mktemp("core"), [FIX / "synthetic_core.yxmd"], "synth_core")


def test_core_converts_everything(core):
    results, _, _ = core
    c = results[0].counts()
    assert c.get("stub", 0) == 0 and c.get("unsupported", 0) == 0


def test_filter_true_false(core):
    _, res, _ = core
    assert val(res, "synthetic_core__tn3_filter")["id"].tolist() == [1, 2, 4, 6]
    assert val(res, "synthetic_core__tn3_filter_false")["id"].tolist() == [3, 5]  # Null qty goes to False


def test_formula_chain_and_types(core):
    _, res, _ = core
    df = val(res, "synthetic_core__tn4_formula")
    assert df["revenue"].tolist() == [55.0, 36.0, 180.0, 80.0]
    assert df["tier"].tolist() == ["mid", "small", "big", "mid"]
    assert df["month"].tolist() == ["2024-01", "2024-01", "2024-02", "2024-03"]
    # case-insensitive "=" and left-to-right AND/OR: ("NORTH" || "west") && qty > 100 is False everywhere
    assert df["is_north"].tolist() == [False, False, False, False]


def test_join_anchors_sorted_by_key(core):
    _, res, _ = core
    j = val(res, "synthetic_core__tn5_join")
    assert j["id"].tolist() == [1, 2, 4] and j["manager"].tolist() == ["Ann", "Ann", "Bob"]
    assert "Right_region" not in j.columns
    assert val(res, "synthetic_core__tn5_join_left")["id"].tolist() == [6]


def test_summarize_and_sort(core):
    _, res, data = core
    s = val(res, "synthetic_core__tn7_sort")
    assert s["region"].tolist() == ["South", "North"]
    assert s["Sum_revenue"].tolist() == [180.0, 91.0] and s["Count"].tolist() == [1, 2]
    csv = pd.read_csv(data / "out" / "region_totals.csv")
    assert csv["region"].tolist() == ["South", "North"]


def test_union_by_name(core):
    _, res, _ = core
    u = val(res, "synthetic_core__tn8_union")
    assert u["id"].tolist() == [3, 5, 6]
    assert pd.isna(u.loc[u.id == 3, "revenue"]).all() and u.loc[u.id == 6, "revenue"].tolist() == [80.0]


def test_unique_recordid_sample(core):
    _, res, _ = core
    r = val(res, "synthetic_core__tn10_recordid")
    assert list(r.columns)[0] == "RecordID" and r["RecordID"].tolist() == [1, 2, 3]
    assert r["product"].tolist() == ["Widget", "Gadget", "Gizmo"]
    assert val(res, "synthetic_core__tn11_sample")["id"].tolist() == [1, 2]


def test_crosstab_transpose_multirow_select(core):
    _, res, _ = core
    ct = val(res, "synthetic_core__tn12_crosstab").set_index("region")
    assert ct.loc["North", "Widget"] == 55 and ct.loc["South", "Gadget"] == 180 and ct.loc["West", "Gizmo"] == 80
    tr = val(res, "synthetic_core__tn13_transpose")
    assert list(tr.columns) == ["id", "Name", "Value"] and len(tr) == 12
    assert tr.iloc[:2]["Name"].tolist() == ["qty", "price"]
    assert val(res, "synthetic_core__tn14_multirowformula")["running"].tolist() == [10, 13, 14, 29, 29, 33]
    sel = val(res, "synthetic_core__tn15_alteryxselect")
    assert "price" not in sel.columns and "quantity" in sel.columns and list(sel.columns)[0] == "id"


def test_prior_art_samples(tmp_path):
    """The two sample workflows that ship with the old alteryx-to-dagster project (MIT), materialized."""
    results, res, data = _materialize(tmp_path, sorted(SAMPLES.glob("*.yxmd")), "prior_samples")
    summ = pd.read_csv(data / "tmp" / "alteryx-test" / "region_summary.csv")
    assert summ.to_dict("list") == {"region": ["North", "South"], "total_revenue": [55.0, 218.5], "total_quantity": [10, 22]}
    out = pd.read_csv(data / "tmp" / "alteryx-test" / "v15_output.csv")
    assert out["row_num"].tolist() == [1, 2, 3, 4, 5]
    assert out["bulk_tier"].tolist() == ["standard", "standard", "standard", "bulk", "bulk"]
    assert out["is_widget"].tolist() == [True, False, True, False, True]
    assert math.isclose(out["revenue"].sum(), 55 + 36 + 38.5 + 180 + 110)


def test_indb_chain_runs_in_sqlite(tmp_path):
    """The In-DB chain becomes one SQL query per Data Stream Out, run by dataframe_from_sql (here against SQLite)."""
    import sqlite3
    db = tmp_path / "orders.db"
    con = sqlite3.connect(db)
    con.execute("create table orders (id int, region text, qty int, price real)")
    con.executemany("insert into orders values (?,?,?,?)", [(1, "North", 10, 5.5), (2, "North", 3, 12), (3, "South", 1, 5.5), (4, "South", 15, 12), (5, "East", None, 5.5)])
    con.execute("create table regions (region text, manager text)")
    con.executemany("insert into regions values (?,?)", [("North", "Ann"), ("South", "Bob")])
    con.commit()
    con.close()
    os.environ["ALTERYX_CONN_LOCAL_ORDERS_DB"] = f"sqlite:///{db.as_posix()}"
    results, res, _ = _materialize(tmp_path, [FIX / "synthetic_indb.yxmd"], "synth_indb")
    summ = val(res, "synthetic_indb__tn5_lockinstreamout").sort_values("region").reset_index(drop=True)
    assert summ["region"].tolist() == ["North", "South"]
    assert summ["Sum_revenue"].tolist() == [91.0, 180.0] and summ["Count"].tolist() == [2, 1]
    joined = val(res, "synthetic_indb__tn8_lockinstreamout").sort_values("region")
    assert joined["manager"].tolist() == ["Ann", "Bob"]
    # False side of Filter In-DB is NOT (condition): a Null qty is in neither output (SQL three-valued logic; reported)
    assert sorted(val(res, "synthetic_indb__tn9_lockinstreamout")["id"].tolist()) == [3]
    plans = results[0].ctx.plans
    assert plans["2"].status == "inlined" and plans["5"].status == "component" and plans["5"].setup  # connection env var: a setup step, not a TODO


def test_self_join_one_upstream_two_inputs(tmp_path):
    """One Text Input wired to both sides of a Join: Dagster cannot take two inputs with one key, so the converter emits one
    AssetIn and copies it (found on Weekly Challenge 12, where one asset feeds two macro inputs)."""
    wf = (SAMPLES / "sample_workflow.yxmd").read_text(encoding="utf-8")
    join = """    <Node ToolID="9">
      <GuiSettings Plugin="AlteryxBasePluginsGui.Join.Join"><Position x="300" y="300"/></GuiSettings>
      <Properties><Configuration joinByRecordPos="False">
        <JoinInfo connection="Left"><Field field="region"/></JoinInfo>
        <JoinInfo connection="Right"><Field field="region"/></JoinInfo>
        <SelectConfiguration><Configuration outputConnection="Join"><OrderChanged value="False"/>
          <SelectFields><SelectField field="*Unknown" selected="True"/></SelectFields></Configuration></SelectConfiguration>
      </Configuration></Properties>
    </Node>
  </Nodes>"""
    conns = """    <Connection><Origin ToolID="1" Connection="Output"/><Destination ToolID="9" Connection="Left"/></Connection>
    <Connection><Origin ToolID="1" Connection="Output"/><Destination ToolID="9" Connection="Right"/></Connection>
  </Connections>"""
    p = tmp_path / "selfjoin.yxmd"
    p.write_text(wf.replace("  </Nodes>", join, 1).replace("  </Connections>", conns, 1), encoding="utf-8")
    results, res, _ = _materialize(tmp_path, [p], "selfjoin_pkg")
    j = val(res, "selfjoin__tn9_join")
    assert len(j) == 8 and "Right_product" in j.columns  # 2 rows per region on each side: 2x2 per region
