"""Rewrite route, step 3: the acceptance gates for one rewritten workflow. Results go to `<spec dir>/<unit>.gates.json`.

A gate that cannot run fails, except `outputs_match_alteryx`, which runs only when the files Alteryx wrote are given
(`--expected`) and otherwise says plainly that behaviour was not compared with Alteryx.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

from .compare import compare, read_table

RUNNER = Path(__file__).with_name("runner.py")
HEADER = re.compile(r"^\s*[-*]?\s*(?:tool\s+)?(?P<id>\d+(?:\.\d+)*)(?:\s*\([^)]*\))?\s*:\s*(?P<verb>replaced by|folded into|merged into|dropped)\b(?P<rest>.*)$", re.I)
SECRET = re.compile(r"(?i)(\b(pwd|password|passwd|secret|token|api_?key|access_?key)\s*[=:]\s*['\"]?[^\s'\";,)]{4,}|__EncPwd\d*__\S+|://[^/\s:@'\"]+:[^@\s'\"]+@)")
STUB = re.compile(r"ALTERYX-CAVEAT|raise\s+NotImplementedError")


def unit_dir(project: Path, pkg: str, unit_id: str) -> list[Path]:
    """The unit's files: src/<pkg>/defs/<unit_id>/ and/or src/<pkg>/defs/<unit_id>.py."""
    base = project / "src" / pkg / "defs"
    out = []
    if (base / unit_id).is_dir():
        out += [p for p in (base / unit_id).rglob("*") if p.is_file() and p.suffix in (".py", ".yaml", ".yml", ".sql")]
    if (base / f"{unit_id}.py").is_file():
        out.append(base / f"{unit_id}.py")
    return out


def parse_header(files: list[Path]) -> dict[str, dict]:
    """tool id -> {verb, assets, line} from the docstrings of the unit's modules."""
    found = {}
    for f in files:
        if f.suffix != ".py":
            continue
        try:
            doc = ast.get_docstring(ast.parse(f.read_text(encoding="utf-8"))) or ""
        except SyntaxError:
            continue
        for line in doc.splitlines():
            m = HEADER.match(line)
            if not m:
                continue
            rest = re.split(r"[(;]", m.group("rest"), 1)[0]
            found[m.group("id")] = {"verb": m.group("verb").lower(), "assets": re.findall(r"`([^`]+)`", rest), "line": line.strip(), "file": f.name}
    return found


def _python_bin(python: str | None) -> str:
    return python or sys.executable


def run_runner(python: str, args: list[str], timeout=1800) -> tuple[dict | None, str]:
    p = subprocess.run([python, str(RUNNER), *args], capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
    for line in p.stdout.splitlines()[::-1]:
        if line.startswith("RUNNER_JSON "):
            return json.loads(line[len("RUNNER_JSON "):]), p.stderr[-2000:]
    return None, (p.stderr or p.stdout)[-2000:]


def _dg_check(project: Path, python: str) -> tuple[str, str]:
    exe = Path(python).parent
    dg = next((str(c) for c in (exe / "dg.exe", exe / "dg", exe / "Scripts" / "dg.exe") if c.exists()), None) or shutil.which("dg")
    if not dg:
        return "FAIL", "dg not found next to the project's Python or on PATH: `definitions_load` cannot run"
    p = subprocess.run([dg, "check", "defs"], cwd=project, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    lines = [ln.strip() for ln in (p.stdout + p.stderr).splitlines() if ln.strip()]
    key = [ln for ln in lines if "successfully" in ln or "rror" in ln][-3:]
    return ("pass" if p.returncode == 0 else "FAIL"), " / ".join(key or lines[-3:])[:600]


def ancestors(graph: dict[str, list[str]], key: str) -> set[str]:
    seen, stack = set(), list(graph.get(key, []))
    while stack:
        k = stack.pop()
        if k not in seen:
            seen.add(k)
            stack += graph.get(k, [])
    return seen


def find_written(root: Path, target: str) -> Path | None:
    """The file a run wrote for an output target (by file name; a .yxdb target is accepted as .parquet, the converter's form)."""
    name = re.split(r"[\\/]", target or "")[-1].split("|||")[0]
    if not name:
        return None
    stems = {name.lower()}
    if name.lower().endswith(".yxdb"):
        stems.add(name[:-5].lower() + ".parquet")
    hits = [p for p in root.rglob("*") if p.is_file() and p.name.lower() in stems]
    return max(hits, key=lambda p: p.stat().st_mtime) if hits else None


def accept(spec_path: Path, project: Path, pkg: str, data_dir: Path | None = None, expected: Path | None = None,
           python: str | None = None) -> dict:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    uid = spec["unit_id"]
    py = _python_bin(python)
    gates: dict[str, dict] = {}
    files = unit_dir(project, pkg, uid)
    header = parse_header(files)

    st, d = _dg_check(project, py)
    gates["definitions_load"] = {"result": st, "detail": d}

    missing = [t for t in spec["accounting"] if t not in header]
    gates["completeness"] = {"result": "pass" if files and not missing else "FAIL",
                             "detail": (f"{len(spec['accounting']) - len(missing)} of {len(spec['accounting'])} tools accounted for"
                                        + (f"; missing: {', '.join(missing[:30])}" if missing else "")) if files else
                             f"no files under src/{pkg}/defs/{uid}/ or src/{pkg}/defs/{uid}.py"}

    listed, err = run_runner(py, ["list", "--src", str(project / "src"), "--pkg", pkg])
    if listed is None:
        gates["matches_spec"] = {"result": "FAIL", "detail": "definitions could not be listed: " + err[-400:]}
        graph = {}
    else:
        graph = listed["assets"]
        known = set(graph) | set(listed["sensors"])
        problems = []
        for tid, h in header.items():
            if h["verb"] != "dropped":
                if not h["assets"]:
                    problems.append(f"tool {tid}: no asset named after '{h['verb']}'")
                problems += [f"tool {tid}: `{a}` is not a defined asset or sensor" for a in h["assets"] if a not in known]
        for o in spec["outputs"] + spec.get("results", []):
            h = header.get(o["tool_id"])
            if h and h["verb"] == "dropped":
                problems.append(f"tool {o['tool_id']} ({o['type']}) is an output or a result and is dropped: every output and result must be kept")
        kept = skipped = 0
        for a, b in spec["order_pairs"]:
            ha, hb = header.get(a), header.get(b)
            if not ha or not hb or ha["verb"] == "dropped" or hb["verb"] == "dropped":
                skipped += 1
                continue
            ka = [x for x in ha["assets"] if x in graph]
            kb = [x for x in hb["assets"] if x in graph]
            if not ka or not kb:
                skipped += 1  # mapped to a sensor, or a missing asset already reported
                continue
            if any(x == y or x in ancestors(graph, y) for x in ka for y in kb):
                kept += 1
            else:
                problems.append(f"order {a}->{b}: `{kb[0]}` does not depend on `{ka[0]}`")
        gates["matches_spec"] = {"result": "FAIL" if problems else "pass",
                                 "detail": f"{kept} order pairs kept, {skipped} not compared (dropped tool or sensor)" + ("; " + "; ".join(problems[:20]) if problems else "")}

    stubs = [f"{f.name}: {m.group(0)}" for f in files for m in STUB.finditer(f.read_text(encoding="utf-8", errors="replace"))]
    gates["no_stub_left"] = {"result": "FAIL" if stubs else "pass", "detail": "; ".join(stubs[:10]) or "no ALTERYX-CAVEAT stub"}

    secrets = [f"{f.name}: {m.group(0)[:12]}..." for f in files for m in SECRET.finditer(f.read_text(encoding="utf-8", errors="replace"))
               if "os.environ" not in m.group(0) and "env" not in m.group(0).lower()]
    gates["no_secret_values"] = {"result": "FAIL" if secrets else "pass", "detail": "; ".join(secrets[:5]) or "pattern scan found none (not a proof)"}

    unit_assets = sorted({a for h in header.values() for a in h["assets"] if a in graph})
    work, res = None, None
    if data_dir is None:
        gates["materializes"] = {"result": "FAIL", "detail": "no --data-dir: the sample inputs are needed to materialize the unit"}
    elif not unit_assets:
        gates["materializes"] = {"result": "FAIL", "detail": "no asset of the unit is named in the header"}
    else:
        work = Path(tempfile.mkdtemp(prefix=f"accept_{uid}_"))
        shutil.copytree(data_dir, work / "data")
        res, err = run_runner(py, ["run", "--src", str(project / "src"), "--pkg", pkg, "--data-dir", str(work / "data"),
                                   "--dump", str(work / "dump"), "--assets", ",".join(unit_assets)])
        if res is None:
            gates["materializes"] = {"result": "FAIL", "detail": "the run did not complete: " + err[-400:]}
        else:
            bad = {k: v for k, v in res.items() if k != "__failures__" and v.get("status") != "ok"}
            fails = res.get("__failures__", [])
            gates["materializes"] = {"result": "FAIL" if bad or fails else "pass",
                                     "detail": f"{len(unit_assets) - len(bad)} of {len(unit_assets)} assets materialized"
                                     + ("; " + "; ".join(f"{x['step']}: {x['error'][0][:160]}" for x in fails[:8]) if fails else "")}

    answers = spec.get("saved_answers") or []
    if not answers:
        gates["matches_saved_answer"] = {"result": "not run", "detail": "the workflow holds no saved answer (a Text Input nothing but a Browse reads)"}
    elif work is None or res is None:
        gates["matches_saved_answer"] = {"result": "FAIL", "detail": "the unit did not materialize, so the saved answers cannot be compared"}
    else:
        lines, ok = [], True
        for a in answers:
            own = set((header.get(a["tool_id"]) or {}).get("assets", []))
            exp = pd.DataFrame(a["rows"], columns=a["fields"])
            want = [c.lower() for c in a["fields"]]
            hit, tried = None, []
            for key, v in res.items():
                if key == "__failures__" or key in own or not str(v.get("file", "")).endswith(".parquet"):
                    continue
                got = pd.read_parquet(v["file"])
                cmap = {str(c).lower(): c for c in got.columns}
                if not all(c in cmap for c in want):
                    continue
                got = got[[cmap[c] for c in want]]
                got.columns = a["fields"]
                c = compare(exp, got)
                if c["verdict"] != "differs":
                    hit = key
                    break
                tried.append(f"`{key}` ({c['detail'][:160]})")
            pos = None
            if hit is None:  # saved answers are often retyped with other headers: same column count, same rows, by position
                for key, v in res.items():
                    if key == "__failures__" or key in own or not str(v.get("file", "")).endswith(".parquet"):
                        continue
                    got = pd.read_parquet(v["file"])
                    if len(got.columns) == len(a["fields"]):
                        got.columns = a["fields"]
                        if compare(exp, got)["verdict"] != "differs":
                            pos = key
                            break
            ok = ok and (hit is not None or pos is not None)
            lines.append(f"tool {a['tool_id']}: " + (f"equals `{hit}`" if hit else f"equals `{pos}` by position (the answer's headers differ)" if pos else
                         ("no asset has its fields " + ", ".join(a["fields"]) if not tried else "differs from " + "; ".join(tried[:3]))))
        gates["matches_saved_answer"] = {"result": "pass" if ok else "FAIL", "detail": "; ".join(lines)}

    if expected is None:
        gates["outputs_match_alteryx"] = {"result": "not run", "detail": "no --expected folder of files Alteryx wrote: behaviour is not compared with Alteryx"}
    elif work is None or gates["materializes"]["result"] != "pass":
        gates["outputs_match_alteryx"] = {"result": "FAIL", "detail": "the unit did not materialize, so its outputs cannot be compared"}
    else:
        lines, ok = [], True
        for o in spec["outputs"]:
            exp = find_written(expected, o["target"])
            got = find_written(work / "data", o["target"])
            if exp is None:
                lines.append(f"tool {o['tool_id']}: no expected file for `{o['target']}` (not compared)")
                continue
            if got is None:
                ok = False
                lines.append(f"tool {o['tool_id']}: the rewrite wrote no `{exp.name}`")
                continue
            try:
                c = compare(read_table(exp), read_table(got))
            except Exception as e:  # noqa: BLE001
                ok, c = False, {"verdict": "differs", "detail": f"not readable: {e}"}
            ok = ok and c["verdict"] != "differs"
            lines.append(f"tool {o['tool_id']} `{exp.name}`: {c['verdict']} ({c['detail']})")
        gates["outputs_match_alteryx"] = {"result": "pass" if ok else "FAIL", "detail": "; ".join(lines) or "the workflow writes no output"}

    if work is not None:
        shutil.rmtree(work, ignore_errors=True)
    required = [k for k, g in gates.items() if g["result"] != "not run"]
    accepted = all(gates[k]["result"] == "pass" for k in required)
    out = {"unit": spec["unit"], "unit_id": uid, "route": "rewrite", "accepted": accepted, "project": str(project), "package": pkg,
           "gates": gates, "header": header}
    spec_path.with_name(f"{uid}.gates.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out
