"""Run every ADF template in a folder through the converter, one factory per file (or per git-integration folder), and report.

Usage: python -I tools/corpus.py <dir> [--verbose]

Per factory: load, convert, write the project, import the generated module (gate 1 and a load check), and dry-run every generated pipeline
function in-process with ADF_DRY_RUN=1. Prints totals, the reasons activities stay stubs, and every crash. Needs the dev environment
(dagster) because the generated module imports it: `uv run python tools/corpus.py <dir>`.
"""
import collections
import importlib
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

os.environ["ADF_DRY_RUN"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from adf_to_dagster.convert import convert, import_generated, write_project   # noqa: E402
from adf_to_dagster.loader import load                     # noqa: E402


def units(root: Path):
    """Each ARM template file is a factory; a folder holding pipeline/ is a git-integration factory."""
    seen = set()
    for d in sorted(root.rglob("pipeline")):
        if d.is_dir():
            seen.add(d.parent)
            yield d.parent
    for f in sorted(root.rglob("*.json")):
        if any(p in seen for p in f.parents) or f.name == "manifest.json":
            continue
        try:
            doc = json.loads(f.read_text(encoding="utf-8-sig"))
        except Exception:
            continue
        if isinstance(doc, dict) and isinstance(doc.get("resources"), list) and any("pipelines" in str(r.get("type", "")) for r in doc["resources"] if isinstance(r, dict)):
            yield f


def measure(u: Path, n: int, verbose: bool = False) -> dict:
    """Convert one factory and dry-run each pipeline. Returns {"kinds": Counter-able list of "kind:status", "records": {pipeline: record}, "stubs": [(type, why)], "crash": str}.

    A record holds the pipeline's classification (MECH/JUDG/NONE), its stub and note counts and a dry-run `outcome`:
    ok | stub (ADF-CAVEAT) | fail-activity (an unconditional Fail activity, as in ADF) | split (component assets, not run here) | UNEXPECTED.
    """
    out: dict = {"kinds": [], "records": {}, "stubs": [], "crash": ""}
    f = load(u)
    if not f.pipelines:
        out["crash"] = "no pipelines"
        return out
    res = convert(f, pkg=f"corp{n}")
    from adf_to_dagster.manifest import CLASSIFICATION
    out["kinds"] = [f"{i.kind}:{i.status}" for i in res.items]
    items = {i.source: i for i in res.items if i.kind == "pipeline"}
    for m in res.meta["pipelines"].values():
        for t, name, why in m["stubs"]:
            out["stubs"].append((t, why.split(":")[0][:90] if t != "Copy" else why[:100]))
    with tempfile.TemporaryDirectory() as d:
        write_project(res, Path(d), f"corp{n}")
        sys.path.insert(0, str(Path(d) / "src"))
        try:
            mod = import_generated(f"corp{n}", res)
        finally:
            sys.path.pop(0)
        for name, m in res.meta["pipelines"].items():
            it = items[name]
            rec = {"class": CLASSIFICATION.get(it.status, "NONE"), "stubs": len(m["stubs"]), "notes": len(it.notes), "outcome": "", "error": ""}
            if m.get("split"):
                rec["outcome"] = "split"
            else:
                try:
                    getattr(mod, f"run_{m['asset']}")({}, log=lambda s: None)
                    rec["outcome"] = "ok"
                except Exception as e:             # noqa: BLE001
                    cls = type(e).__name__
                    rec["outcome"] = {"AdfCaveat": "stub", "AdfFail": "fail-activity"}.get(cls, "UNEXPECTED")
                    if rec["outcome"] == "UNEXPECTED":
                        rec["error"] = f"{cls}: {str(e)[:200]}"
            out["records"][name] = rec
    return out


def main():
    root = Path(sys.argv[1])
    verbose = "--verbose" in sys.argv
    tot = collections.Counter()
    reasons = collections.Counter()
    crashes = []
    n = 0
    label = {"ok": "dry run ok", "stub": "dry run stub (ADF-CAVEAT)", "fail-activity": "dry run Fail activity", "UNEXPECTED": "dry run UNEXPECTED"}
    for u in units(root):
        n += 1
        try:
            r = measure(u, n, verbose)
        except Exception as e:                         # noqa: BLE001
            tot["CRASH"] += 1
            crashes.append((str(u), "", "".join(traceback.format_exception_only(type(e), e)).strip()[:300] + ("\n" + traceback.format_exc()[-600:] if verbose else "")))
            continue
        if r["crash"]:
            tot["factories without pipelines"] += 1
            continue
        tot.update(r["kinds"])
        reasons.update(r["stubs"])
        for name, rec in r["records"].items():
            tot["pipelines split" if rec["outcome"] == "split" else label[rec["outcome"]]] += 1
            if rec["outcome"] == "UNEXPECTED":
                crashes.append((str(u), name, rec["error"]))
    print(f"factories: {n}")
    for k, v in sorted(tot.items()):
        print(f"  {v:5d} {k}")
    print("\nwhy activities stay stubs (top 25)")
    for (t, why), c in reasons.most_common(25):
        print(f"  {c:4d} {t}: {why}")
    if crashes:
        print(f"\nproblems ({len(crashes)})")
        for c in crashes[:40]:
            print("  ", *c)


if __name__ == "__main__":
    main()
