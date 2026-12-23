#!/usr/bin/env python3
"""The whole measurement on your own DAGs, on your own machine, in one command: read, (optionally) execute what reading cannot decide, convert,
(optionally) run every converted DAG against stand-ins, and write a summary that is safe to share.

    python3 local_eval.py <dags folder> [--project-root <repo root>] [--out local_eval_out] [--execute] [--run]

Steps (each one's files stay in --out; nothing leaves the machine):
  1. read     static_ir.py on the DAG folder (an `ast` walk: nothing is imported or run)                         -> static_ir.json
  2. execute  --execute: the files reading left undecided are imported by airflow_ir.py --execute inside an Airflow
              container started with --network none and no credentials (Airflow 2, then Airflow 3 for files 2 could
              not import), with stand-ins for modules that are not installed                                     -> runtime_ir.json, ir.json
  3. convert  convert_ir.py --copy-local-modules (static only, and with step 2's DAGs)                            -> conv_static/, conv/
  4. run      --run: every converted DAG runs in a Dagster container with --network none against local stand-ins
              (run_converted.py: a FAKE RUN, it shows the code loads and runs, not that it matches production)   -> conv/runs.json
  5. share    share/summary.json and share/summary.md: counts, and failure reasons sorted into fixed categories.
              No DAG ids, task ids, file names, paths, SQL, code or error text. Read them before you send them.

Needs: Python 3.10+ with pyyaml, jinja2 and croniter (pip install pyyaml jinja2 croniter). --execute and --run need Docker
(Docker Desktop on macOS or Windows); images are pulled once (apache/airflow, python:3.12-slim) and, for --run, the converted
project's requirements are installed while the image builds: that is the only step with network access.
"""

import argparse
import collections
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent
AIRFLOW2, AIRFLOW3 = "apache/airflow:2.10.5", "apache/airflow:3.0.6"
DAGSTER_DOCKERFILE = """FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 && rm -rf /var/lib/apt/lists/*   # psycopg 3 without its binary wheel needs libpq
COPY converted_requirements.txt /tmp/req.txt
RUN pip install --no-cache-dir dagster pyyaml jinja2 croniter requests sqlalchemy sqlparse boto3 "moto[s3]" pandas pendulum \\
      $(grep -E '^dagster' /tmp/req.txt | tr '\\n' ' ')
RUN pip freeze > /tmp/base.txt && grep -vE '^(#|dagster)' /tmp/req.txt | grep . | while read -r r; do \\
      pip install --no-cache-dir -c /tmp/base.txt "$r" >/dev/null 2>&1 || pip install --no-cache-dir -c /tmp/base.txt "$(echo "$r" | sed -E 's/[<>=!~].*//')" >/dev/null 2>&1 \\
      || { pip install --no-cache-dir --no-deps "$(echo "$r" | sed -E 's/[<>=!~].*//')" >/dev/null 2>&1 && echo "installed with its dependencies unpinned (its pins do not resolve here): $r" && for d in $(python -c 'import importlib.metadata as m, re, sys; print(" ".join(re.split("[][ ;<>=!~(]", x)[0] for x in (m.requires(sys.argv[1]) or []) if "extra ==" not in x))' "$(echo "$r" | sed -E 's/[<>=!~].*//')"); do pip install --no-cache-dir -c /tmp/base.txt "$d" >/dev/null 2>&1 || pip install --no-cache-dir "$d" >/dev/null 2>&1 || echo "  a dependency of $r not installed: $d"; done; } \\
      || echo "not installed: $r"; done
"""


def step(msg: str) -> None:
    print(f"\n== {msg}", flush=True)


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    print("   $ " + " ".join(str(c) for c in cmd)[:300], flush=True)
    return subprocess.run([str(c) for c in cmd], **kw)


def docker_user() -> list[str]:
    return ["--user", f"{os.getuid()}:0"] if platform.system() == "Linux" else []


def need_docker() -> None:
    if not shutil.which("docker"):
        sys.exit("--execute and --run need Docker (Docker Desktop on macOS or Windows): install it, or leave both flags off for read + convert only")


def counts(ir_p: Path, report_p: Path) -> dict:
    ir_all = json.loads(ir_p.read_text(encoding="utf-8"))
    ir = {d["dag_id"]: d for d in ir_all["dags"]}
    rep = json.loads(report_p.read_text(encoding="utf-8"))["dags"] if report_p.exists() else {}
    conv = [k for k, v in rep.items() if v.get("status") == "converted" and k in ir]
    stubs = {k: sum(1 for c in rep[k].get("caveats", []) if c.get("kind") == "stub") for k in conv}
    tasks = {k: len(ir[k]["tasks"]) for k in conv}
    return {"dags_read": len(ir), "left_to_execution": len(ir_all.get("needs_execution", [])), "files_not_importable": len(ir_all.get("import_errors", {})),
            "converted": len(conv), "converted_no_stub": sum(1 for k in conv if not stubs[k]), "tasks_in_converted": sum(tasks.values()),
            "stub_tasks_in_converted": sum(stubs.values()), "runnable_tasks_in_converted": sum(tasks.values()) - sum(stubs.values())}


CATEGORIES = [   # (category, pattern over an error message): the share summary carries only these names and counts
    ("stub, failing on purpose (code the converter could not carry)", r"AIRFLOW-CAVEAT"),
    ("a file, folder or command the sandbox does not have", r"FileNotFoundError|No such file|PermissionError|command exited 12[67]|command exited 2\b"),
    ("a shell command failed", r"command exited \d+"),
    ("a library not installed in the image (or published under another name)", r"ModuleNotFoundError|ImportError"),
    ("a resource or setting the run could not build", r"resource with key|environment variable|DagsterInvalidConfig|CheckError"),
    ("the run timed out", r"TimeoutExpired|timed out"),
    ("a Python error in the converted code or the DAG's own code", r"\w+Error|\w+Exception"),
]


def categorize(msg: str, own: set[str] = frozenset()) -> str:
    m = re.search(r"No module named '([^'.]+)", msg or "")
    if m and m.group(1) in own and "AIRFLOW-CAVEAT" not in (msg or ""):
        return "a project module the converted project does not have"      # a name the repo itself defines, not a library
    return next((c for c, p in CATEGORIES if re.search(p, msg or "")), "other")


def own_modules(root: Path, src: Path) -> set[str]:
    """Top-level module names the project defines: folders and .py files in the repo (two levels down, for dags/ and src/ layouts) and the copied helpers."""
    names: set[str] = set()
    for base in [root, *[d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")], src / "pkg" / "project_modules"]:
        if base.is_dir():
            names |= {q.stem for q in base.iterdir() if (q.is_dir() and not q.name.startswith(".")) or q.suffix == ".py"}
    return names


def airflow_pass(image: str, root: Path, rel_dags: str, out: Path, name: str, stand_ins: bool, timeout_s: int) -> None:
    out.mkdir(parents=True, exist_ok=True)
    cmd = ["docker", "run", "--rm", "--network", "none", *docker_user(), "-v", f"{HERE}:/skill:ro", "-v", f"{root}:/project:ro", "-v", f"{out}:/out",
           "--entrypoint", "python", image, "/skill/airflow_ir.py", f"/project/{rel_dags}", "--pythonpath", "/project", "--out", f"/out/{name}", "--execute",
           *(["--stand-in-missing"] if stand_ins else [])]
    try:
        run(cmd, timeout=timeout_s, stdout=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        print(f"   {image} did not finish in {timeout_s} s: what it wrote is kept")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dags", type=Path, help="the DAG folder (Airflow's dags_folder)")
    ap.add_argument("--project-root", type=Path, help="the repo root, for helper modules imported from outside the DAG folder (default: the DAG folder's parent)")
    ap.add_argument("--out", type=Path, default=Path("local_eval_out"))
    ap.add_argument("--execute", action="store_true", help="import what reading could not decide, in Airflow containers with no network (needs Docker)")
    ap.add_argument("--run", action="store_true", help="run every converted DAG against stand-ins in a Dagster container with no network (needs Docker)")
    ap.add_argument("--no-stand-ins", action="store_true", help="with --execute: do not give modules that are not installed a stand-in")
    ap.add_argument("--jobs", type=int, default=4, help="with --run: DAGs run at once")
    ap.add_argument("--budget-minutes", type=float, default=90, help="with --run: stop starting new DAGs after this long")
    ap.add_argument("--timeout", type=int, default=120, help="with --run: seconds per DAG")
    a = ap.parse_args(argv)
    dags = a.dags.resolve()
    root = (a.project_root or dags.parent).resolve()
    if not dags.is_dir():
        sys.exit(f"not a folder: {dags}")
    if root not in [dags, *dags.parents]:
        sys.exit("--project-root must contain the DAG folder")
    if a.execute or a.run:
        need_docker()
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    py = sys.executable
    t0 = time.time()

    step("1. read the DAG files (nothing is imported)")
    run([py, HERE / "static_ir.py", dags, "--pythonpath", root, "--out", out / "static_ir.json"], check=True)
    ir_p = out / "static_ir.json"

    if a.execute:
        static = json.loads(ir_p.read_text(encoding="utf-8"))
        if static.get("needs_execution"):
            step(f"2. execute the {len(static['needs_execution'])} file(s) or DAG(s) reading left undecided (Airflow containers, no network, no credentials)")
            rel = dags.relative_to(root).as_posix() or "."
            af = out / "airflow"
            airflow_pass(AIRFLOW2, root, rel, af, "af2.json", not a.no_stand_ins, 3600)
            r2 = json.loads((af / "af2.json").read_text(encoding="utf-8")) if (af / "af2.json").exists() else {"dags": [], "import_errors": {}}
            r3 = {"dags": [], "import_errors": {}}
            if r2.get("import_errors"):
                airflow_pass(AIRFLOW3, root, rel, af, "af3.json", not a.no_stand_ins, 3600)
                r3 = json.loads((af / "af3.json").read_text(encoding="utf-8")) if (af / "af3.json").exists() else r3
            have = {d["dag_id"] for d in r2["dags"]}
            got3 = {d["file"] for d in r3["dags"]}
            merged = {**r2, "dags": [*r2["dags"], *[d for d in r3["dags"] if d["dag_id"] not in have]],
                      "import_errors": {**{k: v for k, v in r2.get("import_errors", {}).items() if k not in got3}, **{f"[af3] {k}": v for k, v in r3.get("import_errors", {}).items()}}}
            text = json.dumps(merged).replace('"/project/', '"' + root.as_posix().rstrip("/") + "/")   # the container's paths, as paths on this machine
            (out / "runtime_ir.json").write_text(text, encoding="utf-8")
            print(f"   {len(r2['dags'])} DAG(s) on Airflow 2, {len(merged['dags']) - len(r2['dags'])} more on Airflow 3; {len(merged['import_errors'])} file(s) still not importable")
            run([py, HERE / "static_ir.py", dags, "--pythonpath", root, "--merge-runtime", out / "runtime_ir.json", "--out", out / "ir.json"], check=True)
            ir_p = out / "ir.json"
        else:
            print("\n== 2. nothing left to execute: reading decided every DAG")

    step("3. convert")
    for src, dst in [(out / "static_ir.json", out / "conv_static"), *([(ir_p, out / "conv")] if ir_p != out / "static_ir.json" else [])]:
        shutil.rmtree(dst, ignore_errors=True)
        run([py, HERE / "convert_ir.py", src, "--out-dir", dst / "src" / "pkg" / "defs", "--report", dst / "report.json", "--copy-local-modules", "--no-smoke-import"], check=True)
    if ir_p == out / "static_ir.json":
        shutil.rmtree(out / "conv", ignore_errors=True)
        shutil.copytree(out / "conv_static", out / "conv")
    summary: dict = {"skill_commit": _commit(), "static_only": counts(out / "static_ir.json", out / "conv_static" / "report.json")}
    if ir_p != out / "static_ir.json":
        summary["with_execution"] = counts(ir_p, out / "conv" / "report.json")

    if a.run:
        step("4. run every converted DAG against stand-ins (Dagster container, no network; a FAKE RUN)")
        img = out / "img"
        img.mkdir(exist_ok=True)
        req = out / "conv" / "src" / "pkg" / "converted_requirements.txt"
        shutil.copy(req, img / "converted_requirements.txt") if req.exists() else (img / "converted_requirements.txt").write_text("", encoding="utf-8")
        (img / "Dockerfile").write_text(DAGSTER_DOCKERFILE, encoding="utf-8")
        b = run(["docker", "build", "-t", "local-eval-dagster", img], capture_output=True, text=True)
        for ln in (b.stdout + b.stderr).splitlines():
            if "not installed:" in ln:
                print("   " + ln.strip()[-200:])
        if b.returncode != 0:
            print((b.stdout + b.stderr)[-3000:])
            sys.exit("the Dagster image did not build (above): fix converted_requirements.txt or run without --run")
        shutil.copy(ir_p, out / "conv" / "ir.json")
        run(["docker", "run", "--rm", "--network", "none", *docker_user(), "-v", f"{HERE}:/skill:ro", "-v", f"{out / 'conv'}:/conv", "local-eval-dagster",
             "python", "/skill/run_converted.py", "--ir", "/conv/ir.json", "--report", "/conv/report.json", "--src", "/conv/src", "--out", "/conv/runs.json",
             "--execute", "--timeout", str(a.timeout), "--jobs", str(a.jobs), "--budget-minutes", str(a.budget_minutes)])
        rp = out / "conv" / "runs.json"
        if rp.exists():
            r = json.loads(rp.read_text(encoding="utf-8"))
            cat: collections.Counter = collections.Counter()
            own = own_modules(root, out / "conv" / "src")
            for d in r["dags"].values():
                for t in d["tasks"]:
                    if t["verdict"] == "failed":
                        cat["task: " + categorize(t.get("error", ""), own)] += 1
                if d["run_state"] != "success" and d.get("error"):
                    cat["whole run: " + categorize(d["error"], own)] += 1
            summary["run"] = {"complete": r.get("complete", True), **r["total"], "failure_categories": dict(cat.most_common())}

    step("5. share")
    sh = out / "share"
    sh.mkdir(exist_ok=True)
    summary["minutes"] = round((time.time() - t0) / 60, 1)
    (sh / "summary.json").write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")
    md = ["# Migration skill on private DAGs: counts only", "", f"Skill commit: {summary['skill_commit']}. Took {summary['minutes']} minutes.", "",
          "| Measure | Static only |" + (" With execution |" if "with_execution" in summary else ""), "|---|---|" + ("---|" if "with_execution" in summary else "")]
    for k, v in summary["static_only"].items():
        md.append(f"| {k} | {v} |" + (f" {summary['with_execution'][k]} |" if "with_execution" in summary else ""))
    if "run" in summary:
        md += ["", "**Running the converted DAGs (a FAKE RUN against stand-ins)**", "", "| Measure | Count |", "|---|---|"]
        md += [f"| {k} | {v} |" for k, v in summary["run"].items() if k != "failure_categories"]
        md += ["", "**Why tasks or runs failed (fixed categories, no names or messages)**", ""] + [f"- {n} × {c}" for c, n in summary["run"]["failure_categories"].items()]
    (sh / "summary.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(md))
    print(f"\nShareable: {sh / 'summary.md'} and summary.json (counts only; read them before sending). Everything else in {out} names your DAGs: keep it private.")
    return 0


def _commit() -> str:
    try:
        return subprocess.run(["git", "-C", str(SKILL), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10, encoding="utf-8").stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


if __name__ == "__main__":
    if os.name == "nt" and not sys.flags.utf8_mode:
        raise SystemExit(subprocess.call([sys.executable, "-X", "utf8", *sys.argv]))
    raise SystemExit(main())
