import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("verdict_snapshot", ROOT / "tools" / "verdict_snapshot.py")
vs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vs)


def test_snapshot_roundtrip_and_regression_detection(tmp_path):
    snap = tmp_path / "s.json"
    fixtures = ROOT / "tests" / "fixtures"
    assert vs.main(["save", str(fixtures), "--out", str(snap)]) == 0
    assert vs.main(["check", str(fixtures), "--snapshot", str(snap)]) == 0
    d = json.loads(snap.read_text(encoding="utf-8"))
    key = next(k for k, v in d["entries"].items() if v.get("native-with-todo", 0) > 0)
    d["entries"][key]["native-with-todo"] += 1             # pretend the snapshot had one more converted snap than the converter now delivers
    snap.write_text(json.dumps(d), encoding="utf-8")
    assert vs.main(["check", str(fixtures), "--snapshot", str(snap)]) == 1


def test_committed_snapshot_is_keyed_by_hash_not_name():
    d = json.loads((ROOT / "reference" / "verdict-snapshot.json").read_text(encoding="utf-8"))
    assert all(len(k) == 12 and all(c in "0123456789abcdef" for c in k) for k in d["entries"])
    assert d["total"]["pipelines"] == 226          # the 2026-12-14 corpus (docs/corpus.md)
