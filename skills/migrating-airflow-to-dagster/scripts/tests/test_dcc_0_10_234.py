"""Adoption of dagster-community-components 0.10.234 (component-wishlist-open.md, open rows 18 and 2). One section per row:

18. `teradata_resource`: a BTEQ `.IMPORT VARTEXT` block is read by the registry's own `parse_bteq_import` and runs on the session's `import_bteq`; the script stays attached only when
    `parse_bteq_import` raises (DATA / INDICDATA / REPORT, a field that is not VARCHAR, another dot-command), with the registry's reason. `.EXPORT` and TPT stay attached.
2.  `soda_check` `strict_outcomes`: a checks file with an `attributes:` block (e.g. `severity: warn`) is the component with `strict_outcomes: true` instead of the shell command.

Everything runs against the installed 0.10.234 wheel with stand-ins: a fake teradatasql driver (no Teradata system), and real soda-core 3.5.6 on DuckDB for the soda run (skipped when
soda-core is not installed)."""
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))
import bteq as BQ  # noqa: E402
import registry_map as RM  # noqa: E402
import soda_shell as S  # noqa: E402
from test_converter_207 import call, put, scan_task  # noqa: E402
from test_provider_ops import op, ir_of  # noqa: E402
from test_registry_resources import _convert, _load  # noqa: E402
from test_registry_resources_194 import _fake_module, _reason, _steps  # noqa: E402

dg = pytest.importorskip("dagster")


@pytest.fixture(autouse=True)
def reg234(monkeypatch):
    """The installed registry must be 0.10.234 or later (parse_bteq_import, import_bteq and strict_outcomes were read from that wheel); conversions use registry service calls."""
    import importlib.metadata as md
    try:
        v = tuple(int(x) for x in md.version("dagster-community-components").split(".")[:3])
    except Exception:  # noqa: BLE001
        pytest.skip("dagster-community-components is not installed")
    if v < (0, 10, 234):
        pytest.skip(f"dagster-community-components {v} is older than 0.10.234")
    monkeypatch.setenv("AIRFLOW_MIGRATION_SERVICE_CALLS", "registry")


def test_the_released_wheel_has_what_the_converter_calls():
    from dagster_community_components.resources.teradata_resource import parse_bteq_import
    from dagster_community_components.resources.teradata_resource.component import TeradataResource, TeradataSession
    from dagster_community_components.asset_checks.soda_check.component import SodaCheckComponent
    assert callable(parse_bteq_import) and hasattr(TeradataSession, "import_bteq") and hasattr(TeradataResource, "import_vartext")
    assert "strict_outcomes" in SodaCheckComponent.model_fields
    assert '"dagster-community-components>=0.10.237",' in (HERE.parent / "convert_ir.py").read_text(encoding="utf-8")


# ---- row 18: BTEQ .IMPORT VARTEXT -------------------------------------------------------------------------------------------------------------------------------
def _script(data: str) -> str:
    return f""".LOGON tdhost/etl_user,S3cretPw!
DATABASE edw_stage;
.IF ERRORCODE <> 0 THEN .QUIT 8
.IMPORT VARTEXT ',' FILE={data}, SKIP=1
.QUIET ON
.REPEAT *
USING (id VARCHAR(10), name VARCHAR(50))
INSERT INTO stage_t (id, name) VALUES (:id, :name);
.IMPORT RESET
.IF ACTIVITYCOUNT = 0 THEN .QUIT 4
INSERT INTO target_t SELECT * FROM stage_t;
.IF ERRORCODE <> 0 THEN .QUIT 8
.LOGOFF
.QUIT 0
"""


def test_bteq_program_hands_an_import_block_to_parse_bteq_import_and_run_program_counts_its_records():
    prog, why = BQ.bteq_program(_script("/data/in.csv"))
    assert why is None and prog["imports"] == 1 and prog["statements"] == 2
    (block,) = [o[1] for o in prog["ops"] if o[0] == "import"]
    spec = BQ.parse_import(block)
    assert spec == {"delimiter": ",", "skip": 1, "max_rows": None, "path": "/data/in.csv", "columns": ["id", "name"],
                    "sql": "INSERT INTO stage_t (id, name) VALUES (:id, :name)"}
    assert BQ.run_program(lambda sql: (0, 0), prog["ops"], import_bteq=lambda b: {"rows": 3, "batches": 1}) == 0
    assert BQ.run_program(lambda sql: (0, 0), prog["ops"], import_bteq=lambda b: {"rows": 0, "batches": 0}) == 4     # ACTIVITYCOUNT = records loaded


@pytest.mark.parametrize("block,needle", [
    (".IMPORT DATA FILE=in.dat\nUSING (a INTEGER)\ninsert into t values (:a);\n", "DATA"),                     # binary record layout
    (".IMPORT REPORT FILE=in.txt\nUSING (a VARCHAR(5))\ninsert into t values (:a);\n", "REPORT"),
    (".IMPORT VARTEXT FILE=in.txt\nUSING (a INTEGER)\ninsert into t values (:a);\n", "VARCHAR"),               # VARTEXT fields are character data
    (".IMPORT VARTEXT FILE=in.txt\nUSING (a VARCHAR(5))\ninsert into t values (:b);\n", ":b"),                # a placeholder that is no USING field
    (".IMPORT VARTEXT FILE=${IN_DIR}/in.txt\nUSING (a VARCHAR(5))\ninsert into t values (:a);\n", "shell variable"),
])
def test_an_import_block_the_registry_does_not_map_keeps_the_script_attached_with_the_registrys_reason(block, needle):
    prog, why = BQ.bteq_program("select 1;\n" + block)
    assert prog is None and needle in why and "line 2" in why
    t = op("bt", "BteqOperator", args={"bteq": "select 1;\n" + block, "ttu_conn_id": "td_main"}, tf={"bteq": "select 1;\n" + block})
    reason = RM.plan_or_reason(t, repr)[1]
    assert reason.startswith("BTEQ constructs with no conversion") and "`.IMPORT`" in reason
    if needle != "shell variable":
        assert "parse_bteq_import" in reason and needle in reason


def test_export_and_tpt_still_keep_the_script_attached():
    prog, why = BQ.bteq_program(".EXPORT REPORT FILE=out.txt\nselect * from t;\n.EXPORT RESET\n")
    assert prog is None and ".EXPORT" in why
    assert BQ.parse_tpt("DEFINE JOB j ( DEFINE OPERATOR l TYPE LOAD ATTRIBUTES (VARCHAR x); APPLY ('ins') TO OPERATOR (l); );")["convertible"] is False


def _fake_teradatasql(monkeypatch):
    """teradatasql as teradata_resource uses it; records every statement with its parameters (a batch insert passes a list of rows)."""
    seen = {"sql": [], "connect": []}

    class DatabaseError(Exception):
        pass

    class Cur:
        rowcount = -1

        def execute(self, sql, params=None):
            seen["sql"].append((sql.strip(), params))
            s = sql.strip().upper()
            self.rowcount = len(params) if params is not None else 3 if s.startswith("INSERT") else 0

        def close(self):
            pass

    class Con:
        autocommit = True

        def cursor(self):
            return Cur()

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    def connect(**kw):
        seen["connect"].append(kw)
        return Con()
    _fake_module(monkeypatch, "teradatasql", connect=connect, DatabaseError=DatabaseError)
    return seen


def test_a_bteq_script_with_an_import_block_converts_and_loads_the_file_on_one_teradata_session(tmp_path, monkeypatch):
    data = tmp_path / "in.csv"
    data.write_text("id,name\n1,a\n2,\n3,c\n", encoding="utf-8")
    script = _script(data.as_posix())
    t = op("bt", "BteqOperator", args={"bteq": script, "ttu_conn_id": "td_main"}, tf={"bteq": script})
    rep = _convert(tmp_path, ir_of(t), "pkgtd234")["dags"]["d1"]
    assert rep["output"] == "components" and rep["registry_resources"] == ["td_main__teradata"]
    assert {"teradatasql", RM.DCC_234} <= set(rep["requirements"])
    assert _reason(rep, "`.IMPORT VARTEXT` block(s) run on the session's import_bteq") and _reason(rep, data.as_posix())
    steps = _steps(tmp_path, "pkgtd234")
    assert "_td.import_bteq)" in steps and "S3cretPw" not in steps + json.dumps(rep)
    for k, v in (("TD_MAIN_HOST", "td.local"), ("TD_MAIN_USER", "etl"), ("TD_MAIN_PASSWORD", "pw-from-env")):
        monkeypatch.setenv(k, v)
    seen = _fake_teradatasql(monkeypatch)
    defs = _load(tmp_path, "pkgtd234")
    res = dg.materialize([a for a in defs.assets if hasattr(a, "keys")], resources=defs.resources, raise_on_error=False)
    assert res.success, [str(e.event_specific_data.error)[:300] for e in res.get_step_failure_events()]
    assert len(seen["connect"]) == 1                                                         # the import runs on the script's own session, as in BTEQ
    assert [s.split()[0].upper() for s, _ in seen["sql"]] == ["DATABASE", "INSERT", "INSERT"]
    sql, params = seen["sql"][1]
    assert sql == "INSERT INTO stage_t (id, name) VALUES (?, ?)" and params == [["1", "a"], ["2", None], ["3", "c"]]     # SKIP=1 header, empty field is NULL
    # an empty file: ACTIVITYCOUNT 0 is `.QUIT 4`, so the step fails as the BteqOperator did on a non-zero return code
    data.write_text("id,name\n", encoding="utf-8")
    res = dg.materialize([a for a in defs.assets if hasattr(a, "keys")], resources=defs.resources, raise_on_error=False)
    assert not res.success and "return code 4" in str(res.get_step_failure_events()[0].event_specific_data.error)


# ---- row 2: soda_check strict_outcomes ---------------------------------------------------------------------------------------------------------------------------
ATTR_CHECKS = "checks for orders:\n  - row_count > 100:\n      attributes:\n        severity: warn\n"


def test_strict_outcomes_keeps_a_failed_check_at_error_despite_a_severity_attribute():
    mod = __import__("dagster_community_components.asset_checks.soda_check.component", fromlist=["_resolve_severity"])
    err, warn = dg.AssetCheckSeverity.ERROR, dg.AssetCheckSeverity.WARN
    kw = dict(override=None, fail_on_warn=False, meta_severity="warn", outcome="fail")
    assert mod._resolve_severity(strict_outcomes=False, **kw) == warn and mod._resolve_severity(strict_outcomes=True, **kw) == err


def test_a_checks_file_with_attributes_is_accepted_and_flagged(tmp_path):
    put(tmp_path, "c.yml", ATTR_CHECKS)
    c = call(tmp_path, "c.yml")
    assert S.inspect_checks(c, [])[1] is None and c.attributes and not c.warns
    put(tmp_path, "c.yml", "checks for orders:\n  - row_count > 0:\n      attributes: high\n")
    assert "`attributes:` that is not a mapping" in S.inspect_checks(call(tmp_path, "c.yml"), [])[1]


def _soda_project(tmp_path, body):
    put(tmp_path, "c.yml", body)
    put(tmp_path, "configuration.yml", "data_source wh:\n  type: duckdb\n  path: wh.duckdb\n")
    root = tmp_path.as_posix()[2:] if tmp_path.drive else tmp_path.as_posix()      # `cd C:/...` is not absolute to the POSIX command parser; `/Users/...` is, on the same drive
    rep = _convert(tmp_path, ir_of(scan_task(tmp_path, cmd=f"cd {root} && soda scan -d wh -c configuration.yml c.yml")), "pkg_soda234")["dags"]["d1"]
    return rep, tmp_path / "pkg_soda234" / "defs" / "d1" / "components" / "defs.yaml"


def test_components_route_writes_the_component_with_strict_outcomes_for_an_attributes_block(tmp_path):
    rep, yml_path = _soda_project(tmp_path, ATTR_CHECKS)
    yml = yml_path.read_text(encoding="utf-8")
    assert "SodaCheckComponent" in yml and "strict_outcomes: true" in yml and "fail_on_warn" not in yml and "ShellCommandAssetComponent" not in yml
    assert RM.DCC_234 in rep["requirements"]


def test_a_failed_check_with_a_severity_warn_attribute_fails_the_run_like_soda_scan(tmp_path):
    """Real soda-core on DuckDB: `row_count > 100` on a 3-row table with `attributes: severity: warn`. soda scan exits 2 (the task failed); the converted component fails the run with
    strict_outcomes, and the same component without it succeeds (the WARN the attribute asks for), which is why the shell command was kept before 0.10.234."""
    pytest.importorskip("soda.scan")
    duckdb = pytest.importorskip("duckdb")
    con = duckdb.connect(str(tmp_path / "wh.duckdb"))
    con.execute("create table orders as select * from (values (1), (2), (3)) t(id)")
    con.close()
    _, yml_path = _soda_project(tmp_path, ATTR_CHECKS)

    def run():
        for m in [m for m in sys.modules if m == "pkg_soda234" or m.startswith("pkg_soda234.")]:
            del sys.modules[m]
        defs = _load(tmp_path, "pkg_soda234")
        res = defs.resolve_implicit_global_asset_job_def().execute_in_process(raise_on_error=False)
        return res, [(e.check_name, e.passed, e.severity) for e in res.get_asset_check_evaluations()]

    res, evals = run()
    assert not res.success and any(not passed and sev == dg.AssetCheckSeverity.ERROR for _, passed, sev in evals), evals
    yml_path.write_text(yml_path.read_text(encoding="utf-8").replace("strict_outcomes: true", "strict_outcomes: false"), encoding="utf-8")
    res, evals = run()
    assert res.success and any(not passed and sev == dg.AssetCheckSeverity.WARN for _, passed, sev in evals), evals
