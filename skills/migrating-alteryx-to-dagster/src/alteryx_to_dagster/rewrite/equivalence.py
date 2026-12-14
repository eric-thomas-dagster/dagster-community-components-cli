"""Rewrite route, step 4: run the converter's project and the rewrite on the same sample inputs and compare them.

Compared: every output file the workflow writes (by file name), and, for each tool the rewrite says it `replaced by`
one asset, that asset against the converter's asset for the same tool. Each side runs on its own copy of the data.
The converter's result is not Alteryx's: a difference names which side to check against the spec (and, when given,
against the files Alteryx wrote, which `accept --expected` compares).
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from .accept import find_written, parse_header, run_runner, unit_dir
from .compare import compare, read_table


def _run(py, project, pkg, assets, data_dir, work):
    shutil.copytree(data_dir, work / "data")
    res, err = run_runner(py, ["run", "--src", str(project / "src"), "--pkg", pkg, "--data-dir", str(work / "data"),
                               "--dump", str(work / "dump"), "--assets", ",".join(assets)])
    return res, err


def equivalence(spec_path: Path, converter_project: Path, converter_pkg: str, rewrite_project: Path, rewrite_pkg: str,
                data_dir: Path, python: str | None = None, rewrite_python: str | None = None) -> dict:
    import sys
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    uid = spec["unit_id"]
    header = parse_header(unit_dir(rewrite_project, rewrite_pkg, uid))
    conv_assets = spec["converter"]["assets"]
    rw_assets = sorted({a for h in header.values() for a in h["assets"]})
    work = Path(tempfile.mkdtemp(prefix=f"equiv_{uid}_"))
    try:
        cres, cerr = _run(python or sys.executable, converter_project, converter_pkg, conv_assets, data_dir, work / "converter")
        rres, rerr = _run(rewrite_python or python or sys.executable, rewrite_project, rewrite_pkg, rw_assets, data_dir, work / "rewrite")
        rows = []
        for o in spec["outputs"]:
            a, b = find_written(work / "converter" / "data", o["target"]), find_written(work / "rewrite" / "data", o["target"])
            rows.append(_cmp(f"output tool {o['tool_id']} `{o['target']}`", a, b))
        for t in spec["tools"]:
            h = header.get(t["tool_id"])
            ca = list(t["converter"]["assets"].values())
            if t["converter"]["status"] in ("stub", "unsupported") and h and h["verb"] != "dropped":
                rows.append({"what": f"tool {t['tool_id']} ({t['type']})", "verdict": "not compared",
                             "detail": f"the converter stubs it; the rewrite ports it as {', '.join(h['assets'])} (check it against the spec or Alteryx's output)"})
                continue
            if not h or h["verb"] != "replaced by" or len(h["assets"]) != 1 or len(ca) != 1:
                continue
            fa = (cres or {}).get(ca[0], {}).get("file")
            fb = (rres or {}).get(h["assets"][0], {}).get("file")
            rows.append(_cmp(f"tool {t['tool_id']} ({t['type']}): `{ca[0]}` vs `{h['assets'][0]}`", Path(fa) if fa else None, Path(fb) if fb else None))
        out = {"unit_id": uid, "converter_run": "ok" if cres is not None else "failed: " + cerr[-300:],
               "rewrite_run": "ok" if rres is not None else "failed: " + rerr[-300:],
               "converter_failures": (cres or {}).get("__failures__", []), "rewrite_failures": (rres or {}).get("__failures__", []),
               "comparisons": rows,
               "summary": {v: sum(1 for r in rows if r["verdict"] == v) for v in ("equal", "equal-unordered", "differs", "not compared")}}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    spec_path.with_name(f"{uid}.equivalence.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def _cmp(what, a: Path | None, b: Path | None) -> dict:
    if a is None or b is None:
        return {"what": what, "verdict": "not compared", "detail": ("converter produced nothing" if a is None else "") + (" rewrite produced nothing" if b is None else "")}
    try:
        c = compare(read_table(a), read_table(b))
    except Exception as e:  # noqa: BLE001
        c = {"verdict": "not compared", "detail": f"not readable: {e}"}
    return {"what": what, **c}
