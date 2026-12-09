"""The input envelope of a rewrite prompt: hashes of what a worker was given (spec, spec text, converter report entry, source files), written by `rewrite_prompt.py` and checked by `accept_rewrite.py`.

Kept in its own module so a worker kit can carry it with the gates. The idea (hash-binding a worker result to its inputs) is from Databricks flowx (Apache-2.0); this is our own implementation."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical(obj: object) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def envelope(spec: dict, spec_md: str, converter_project: dict | None = None, source_files: dict[str, str] | None = None) -> dict:
    """What a worker was given, as hashes: the spec (JSON and text), the converter's report entry (when a converter project is given) and the original source file(s) the spec names.
    `accept_rewrite.py` re-computes them from the files it is run against and refuses a rewrite whose inputs changed after the prompt was written (a worker edited the spec, or the report or the
    source moved on): the result is then not bound to what the worker was shown. The idea (hash-binding a worker's result to its inputs) is from Databricks flowx's gap-resolution contract
    (Apache-2.0); this envelope is our own and binds a whole-DAG rewrite, not a leaf replacement."""
    env = {"version": 1, "dag_id": spec["dag_id"], "spec_sha256": sha256_text(canonical(spec)), "spec_md_sha256": sha256_text(spec_md),
           "converter_report_sha256": sha256_text(canonical({k: converter_project[k] for k in sorted(converter_project)})) if converter_project else None,
           "source_sha256": dict(sorted((source_files or {}).items()))}
    env["envelope_sha256"] = sha256_text(canonical({k: v for k, v in env.items()}))
    return env


def source_hashes(spec: dict, roots: list[Path]) -> dict[str, str]:
    """sha256 of the DAG's source file(s) the spec names, looked up under `roots`; a file not found is left out (the envelope then does not bind it)."""
    names = [n for n in ([spec.get("source_file")] + list((spec.get("source_files") or [])) + [spec.get("file")]) if isinstance(n, str)]
    out: dict[str, str] = {}
    for n in names:
        for r in roots:
            f = Path(r) / n
            if f.is_file():
                out[n] = hashlib.sha256(f.read_bytes()).hexdigest()
                break
    return out
