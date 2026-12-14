"""Progress reporting shared by the migration skills (Airflow, ADF, StreamSets, SnapLogic, RunMyJobs).

Every update goes two ways, so a job running a skill sees it whichever it reads:
  - one line on stderr:  MIGRATION_STATUS {"skill": ..., "state": ..., "units_done": 5, "units_total": 10, "percent": 50.0, ...}
  - a JSON file, rewritten atomically, when MIGRATION_STATUS_FILE is set (or a caller passes a path).

Updates are sent at every phase change and unit finished, and re-sent every MIGRATION_STATUS_INTERVAL seconds (default 30) while a step runs, so a
long step still shows it is alive; the last update says state "done" or "failed". MIGRATION_STATUS=off silences the stderr lines (the file is still written
if one is set). Nothing here ever raises into the caller: a status write that fails is reported once on stderr and skipped.

From a shell, between commands (what an agent running a skill step by step calls):
    python migration_status.py set --skill adf --phase convert --done 5 --total 10 [--state running|done|failed] [--current X] [--message M]
    python migration_status.py show

This file is copied verbatim into each skill (tests/test_migration_status.py in the Airflow skill checks the copies match): edit the Airflow copy and copy it.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any

PREFIX = "MIGRATION_STATUS"
PHASES = ["inventory", "convert", "validate", "run", "report"]
STATES = ("running", "done", "failed")


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _env_path(path: str | os.PathLike | None) -> Path | None:
    env = os.environ.get("MIGRATION_STATUS_FILE")
    return Path(env) if env else (Path(path) if path else None)


def _read(p: Path | None) -> dict[str, Any]:
    if p is None or not p.is_file():
        return {}
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


_CURRENT: list["Status"] = []


class _Quiet:
    """What current() returns when no status is open (a script's main() called from a test or another script): every call does nothing."""

    def __getattr__(self, _name: str) -> Any:
        return lambda *a, **k: self


def current() -> "Status":
    """The innermost open Status, or a stand-in that does nothing, so code deep in a script can report without passing a Status around."""
    return _CURRENT[-1] if _CURRENT else _Quiet()  # type: ignore[return-value]


class Status:
    """`with Status("adf") as st: st.phase("convert", total=10); ...; st.advance(current="pipeline P")` — leaving the block reports done, or failed on an exception."""

    def __init__(self, skill: str, path: str | os.PathLike | None = None, heartbeat_s: float | None = None, stream: Any = None) -> None:
        self.path = _env_path(path)
        self.stream = stream
        self.lines = os.environ.get("MIGRATION_STATUS", "on").strip().lower() not in ("off", "0", "false", "no")
        try:
            self.heartbeat_s = float(os.environ.get("MIGRATION_STATUS_INTERVAL") or heartbeat_s or 30)
        except ValueError:
            self.heartbeat_s = 30.0
        prev = _read(self.path)
        now = _now()
        self.data: dict[str, Any] = {"skill": skill, "state": "running", "phase": None, "phase_index": None, "phase_total": len(PHASES),
                                     "units_total": None, "units_done": 0, "units_deferred": 0, "units_stubbed": 0, "percent": None,
                                     "current": None, "message": None, "started_at": now, "updated_at": now}
        if prev.get("skill") == skill:                                          # a later command of the same run (same file): carry its counts on
            self.data.update({k: prev[k] for k in self.data if k in prev and k not in ("state", "message", "current")})
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._warned = False

    # -- updates -------------------------------------------------------------------------------------------------------------------------------------
    def update(self, **fields: Any) -> "Status":
        with self._lock:
            for k, v in fields.items():
                if k in ("done", "total", "deferred", "stubbed"):
                    k = "units_" + k
                self.data[k] = v
            if "phase" in fields:
                ph = fields["phase"]
                self.data["phase_index"] = PHASES.index(ph) + 1 if ph in PHASES else None
            tot, done = self.data.get("units_total"), self.data.get("units_done") or 0
            self.data["percent"] = round(100.0 * min(done, tot) / tot, 1) if isinstance(tot, int) and tot > 0 else (100.0 if self.data["state"] == "done" else None)
            if "message" not in fields:
                self.data["message"] = self._message()
        self.emit()
        return self

    def phase(self, name: str, total: int | None = None, done: int | None = None, **fields: Any) -> "Status":
        f: dict[str, Any] = {"phase": name, "current": None, **fields}
        if total is not None:
            f["total"] = total
        if done is not None:
            f["done"] = done
        return self.update(**f)

    def advance(self, n: int = 1, current: str | None = None, stubbed: int = 0, deferred: int = 0) -> "Status":
        return self.update(done=(self.data.get("units_done") or 0) + n, current=current,
                           stubbed=(self.data.get("units_stubbed") or 0) + stubbed, deferred=(self.data.get("units_deferred") or 0) + deferred)

    def done(self, message: str | None = None, **fields: Any) -> "Status":
        self.data["state"] = "done"
        self._stop.set()
        return self.update(current=None, **({"message": message} if message else {}), **fields)

    def failed(self, message: str, **fields: Any) -> "Status":
        self.data["state"] = "failed"
        self._stop.set()
        return self.update(message=message[:500], **fields)

    def _message(self) -> str:
        d = self.data
        bits = [d["phase"] or "starting"]
        if isinstance(d.get("units_total"), int):
            bits.append(f"{d.get('units_done') or 0}/{d['units_total']} complete")
        if d.get("units_stubbed"):
            bits.append(f"{d['units_stubbed']} stubbed")
        if d.get("units_deferred"):
            bits.append(f"{d['units_deferred']} deferred")
        if d["state"] != "running":
            bits.append(d["state"])
        return ": ".join(bits[:2]) + ("" if len(bits) <= 2 else ", " + ", ".join(bits[2:]))

    # -- output --------------------------------------------------------------------------------------------------------------------------------------
    def emit(self) -> None:
        with self._lock:
            self.data["updated_at"] = _now()
            text = json.dumps(self.data, separators=(",", ":"), default=str)
        if self.lines:
            try:
                s = self.stream or sys.stderr
                s.write(f"{PREFIX} {text}\n")
                s.flush()
            except (OSError, ValueError):
                pass
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".status-", suffix=".json", dir=str(self.path.parent))
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(self.data, indent=1, default=str) + "\n")
                os.replace(tmp, self.path)
            except OSError as e:
                if not self._warned:
                    self._warned = True
                    try:
                        (self.stream or sys.stderr).write(f"{PREFIX}_WARNING could not write {self.path}: {e}\n")
                    except (OSError, ValueError):
                        pass

    def _beat(self) -> None:
        while not self._stop.wait(self.heartbeat_s):
            self.emit()

    def __enter__(self) -> "Status":
        _CURRENT.append(self)
        self.emit()
        if self.heartbeat_s > 0:
            self._thread = threading.Thread(target=self._beat, name="migration-status", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, et: Any, ev: Any, tb: Any) -> bool:
        if et is not None and not (et is SystemExit and ev is not None and ev.code in (0, None)):
            if self.data["state"] == "running":
                self.failed(f"{et.__name__}: {ev}" if et is not SystemExit else f"exited with status {ev.code}")
        elif self.data["state"] == "running" and not getattr(self, "_keep_running", False):
            self.done()
        self._stop.set()
        if self in _CURRENT:
            _CURRENT.remove(self)
        return False

    def keep_running(self) -> "Status":
        """For a step that is one of several in a run (the next command carries the counts on): leaving the block does not report done."""
        self._keep_running = True
        return self


def from_manifest(skill: str, units: list[dict[str, Any]], path: str | os.PathLike | None = None, phase: str = "report", **fields: Any) -> Status:
    """Report a migration manifest's unit counts (complete / deferred / stubbed out of all units), e.g. after `status advance` or `status summary`."""
    st = Status(skill, path, heartbeat_s=0)
    done = sum(1 for u in units if u.get("status") in ("complete", "deferred"))
    deferred = sum(1 for u in units if u.get("status") == "deferred")
    stubbed = sum(1 for u in units if (u.get("caveat") == "stub" or u.get("classification") == "NONE"))
    state = "done" if units and done == len(units) else "running"
    st.data["state"] = state
    st.update(phase=phase, total=len(units), done=done, deferred=deferred, stubbed=stubbed, **fields)
    return st


def run_main(skill: str, main: Any) -> int:
    """`raise SystemExit(run_main("airflow", main))` in a script's __main__ block: main() runs inside a Status, and a nonzero return reports failed."""
    with Status(skill) as st:
        rc = main()
        if rc:
            st.failed(f"exited with status {rc}")
    return rc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("set", help="update the status (merges with the current file when one is set)")
    s.add_argument("--skill", required=True)
    s.add_argument("--path", help="status file (default: $MIGRATION_STATUS_FILE)")
    s.add_argument("--state", choices=STATES)
    s.add_argument("--phase")
    s.add_argument("--done", type=int)
    s.add_argument("--total", type=int)
    s.add_argument("--deferred", type=int)
    s.add_argument("--stubbed", type=int)
    s.add_argument("--current")
    s.add_argument("--message")
    sh = sub.add_parser("show", help="print the status file")
    sh.add_argument("--path")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        p = _env_path(a.path)
        print(json.dumps(_read(p), indent=1) if p else "{}")
        return 0
    st = Status(a.skill, a.path, heartbeat_s=0)
    fields = {k: getattr(a, k) for k in ("phase", "done", "total", "deferred", "stubbed", "current", "message") if getattr(a, k) is not None}
    if a.state == "done":
        st.done(**fields)
    elif a.state == "failed":
        st.failed(fields.pop("message", "failed"), **fields)
    else:
        st.data["state"] = "running"
        st.update(**fields)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
