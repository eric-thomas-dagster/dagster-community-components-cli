import subprocess

import yaml

from ssis_to_dagster.validate import execute, validate


def _rows(results, pkg):
    r = next(x for x in results if x.package.file == pkg)
    return {row.path.split("\\")[-1]: row for row in r.rows}, r


def test_coverage_on_the_samples(cookbook, wwi):
    assert cookbook["manifest"]["coverage"] == {"tasks": 27, "component": 10, "python": 15, "stub": 1, "disabled": 1}
    assert wwi["manifest"]["coverage"] == {"tasks": 15, "component": 0, "python": 15, "stub": 0, "disabled": 0}


def test_split_only_where_the_package_allows_it(cookbook, wwi):
    by = {r.package.file: r for r in cookbook["results"]}
    assert by["StgCustomers.dtsx"].split and by["Legacy2012.dtsx"].split
    assert "Execute Package" in by["LoadProducts.dtsx"].split_reason and "Execute Package" in by["ArchiveFiles.dtsx"].split_reason
    assert "event handlers" in by["ValidateFiles.dtsx"].split_reason
    assert "batchid" in by["Master.dtsx"].split_reason                    # a variable crosses top-level tasks
    w = wwi["results"][0]
    assert not w.split and "variable" in w.split_reason                 # TargetETLCutoffTime is written then read by later tasks
    assert [a["deps"] for a in by["StgCustomers.dtsx"].assets] == [[], ["stgcustomers__truncate_stgcustomer"], ["stgcustomers__copy_customers_to_staging"]]


def test_registry_components_carry_dry_run_and_env_vars_only(cookbook):
    out = cookbook["out"] / "src" / "cookbook_demo" / "defs" / "stgcustomers"
    sql = yaml.safe_load((out / "stgcustomers__merge_dimcustomer" / "defs.yaml").read_text(encoding="utf-8"))
    copy = yaml.safe_load((out / "stgcustomers__copy_customers_to_staging" / "defs.yaml").read_text(encoding="utf-8"))
    assert sql["type"] == "dagster_community_components.SqlAssetComponent"
    assert sql["attributes"]["connection_string_env_var"] == "SSIS_CONN_CMGR_DW" and len(sql["attributes"]["sql_statements"]) == 2
    assert sql["attributes"]["commit_per_statement"] is True
    assert copy["type"] == "dagster_community_components.SQLToDatabaseAssetComponent"
    a = copy["attributes"]
    assert (a["source_url_env_var"], a["destination_url_env_var"], a["source_table"], a["destination_table"]) == \
        ("SSIS_CONN_CMGR_SOURCE", "SSIS_CONN_CMGR_DW", "Customer", "StgCustomer")
    assert a["column_mapping"] == {"CustomerID": "CustomerKey", "CompanyName": "CompanyName", "City": "City"} and a["column_mapping_mode"] == "mapped_only"
    for d in (sql, copy):
        assert d["attributes"]["dry_run"] == "{{ env.SSIS_DRY_RUN == '1' }}"


def test_report_names_every_task_and_every_stub(cookbook):
    md = (cookbook["out"] / "MIGRATION.md").read_text(encoding="utf-8")
    for needle in ("| ExportSales\\Pivot Monthly Sales | DataFlow | component pivot |", "Script Task (C#) is kept as a step", "component sql_to_database_asset",
                   "| Master\\Compress Archive | ExecuteProcess | disabled |", "OnError", "Secrets dropped on load", "environments/dev.env",
                   "Lookup Category: full cache in SSIS", "PackageFormatVersion 6"):
        assert needle in md, needle
    assert "not-a-real-secret" not in md


def test_env_files_hold_names_and_non_sensitive_values_only(cookbook):
    env = (cookbook["out"] / ".env.example").read_text(encoding="utf-8")
    assert "SSIS_CONN_CMGR_DW=\n" in env and "SSIS_FTP_VENDOR_FTP_PASSWORD=\n" in env and "SSIS_PARAM_SMTPPASSWORD=\n" in env
    dev = (cookbook["out"] / "environments" / "dev.env").read_text(encoding="utf-8")
    assert "SSIS_PARAM_INBOUNDFOLDER=C:\\Data\\Dev\\Inbound" in dev and "SSIS_PARAM_SMTPPASSWORD=\n" in dev
    assert "not-a-real-secret" not in dev


def test_unsupported_components_and_expressions_become_stubs_not_guesses(cookbook):
    rows, r = _rows(cookbook["results"], "ExportSales.dtsx")
    assert rows["Pivot Monthly Sales"].became == "component pivot" and not r.stubs     # the split asset runs on the pivot component ...
    assert "Pivot" in r.code and "SsisCaveat" in r.code                                 # ... the whole-package runner still stops at it
    rows, r = _rows(cookbook["results"], "ValidateFiles.dtsx")
    assert rows["Check File Header"].became.startswith("stub") and r.stubs


def test_generated_projects_pass_dg_check_and_all_gates(cookbook, wwi, registry):
    for p, n_assets, n_stubs, n_together in ((cookbook, 18, 1, 4), (wwi, 1, 0, 0), (registry, 31, 0, 16)):
        chk = subprocess.run(["uv", "run", "--quiet", "dg", "check", "defs"], cwd=p["out"], capture_output=True, text=True, encoding="utf-8")
        assert chk.returncode == 0 and "All definitions loaded successfully" in chk.stdout + chk.stderr, chk.stderr[-2000:]
        g = validate(p["out"], p["manifest"])
        assert g.ok, (g.errors, g.failed_units)
        ex = execute(p["out"])
        assert ex.ok, (ex.problem, ex.unexpected)
        assert len(ex.ran) == n_assets and len(ex.stubs) == n_stubs
        assert len(ex.together) == n_together      # a DataFrame reader runs with the assets it loads (dry_run on all, 0.10.235)


def test_execute_process_maps_to_shell_command_asset_only_with_plain_exit_codes():
    from dagster_community_components import ShellCommandAssetComponent

    from ssis_to_dagster.convert import component_for
    from ssis_to_dagster.model import Executable
    e = Executable(ref="Package\\Zip", name="Zip", kind="ExecuteProcess",
                   props={"Executable": "C:\\Program Files\\7-Zip\\7z.exe", "Arguments": "a out.7z *.csv", "WorkingDirectory": "C:\\out", "TimeOut": "60"})
    typ, attrs, notes = component_for(None, None, e)
    assert typ == "ShellCommandAssetComponent"
    assert attrs == {"command": '"C:\\Program Files\\7-Zip\\7z.exe" a out.7z *.csv', "interpreter": "cmd", "cwd": "C:\\out", "timeout_seconds": 60}
    ShellCommandAssetComponent.model_validate({"asset_name": "zip", **attrs})       # the fields exist in the pinned registry release
    e.props["SuccessValue"] = "1"
    assert component_for(None, None, e)[0] is None
