"""Which RedwoodScript patterns a script uses, so the rewrite prompt can point at the worked Dagster shape for each (`reference/rewrite-patterns/`).

Detection is by the RunMyJobs API calls in the source (`jcsSession.waitForJob`, `jcsJobContext.loopOverNextJobChainStep`, ...), read from Redwood Software's
public exports (`tests/fixtures/redwood_public`, Apache-2.0): 25 RedwoodScript sources (22 definitions, 3 inline chain scripts), every one of which matches a pattern below (`plain` when it calls no RunMyJobs API beyond output). A script is
matched, not understood: the spec lists the evidence (the API names found) so the rewrite reads the source with the right pattern in mind.
"""
from __future__ import annotations

import re

CATALOG = "reference/rewrite-patterns"

# (pattern id, catalog file, what it is, regexes; any match counts)
PATTERNS: list[tuple[str, str, str, list[str]]] = [
    ("submit_and_wait", "submit-and-wait.md", "submits another definition and waits for it (the submitted job is upstream work of this one)",
     [r"\bwaitForJob\s*\("]),
    ("submit", "submit.md", "submits another definition without waiting (fire and forget, on a queue, or at a future time)",
     [r"\bgetJobDefinitionByName\s*\([^)]*\)[\s\S]*?\.prepare\s*\("]),
    ("wait_for_children", "wait-for-children.md", "waits for the jobs it submitted (children) and may kill them when it fails",
     [r"\bwaitForAllChildren\b", r"\bsetCompletionStrategy\b", r"\bwaitForAllChildJobs\w*", r"\bgetNumChildJobs\b", r"\bkillJobWithParent\b"]),
    ("output_parameters", "output-parameters.md", "passes values between jobs through job parameters (an output parameter, or a submitted job's parameter read back)",
     [r"\bsetJobOutputParameter\b", r"\bsetOutValue\w*", r"\bgetOutValue\w*"]),
    ("lock", "locks.md", "holds a job lock (one or N at a time) around work",
     [r"\bcreateJobLock\b", r"\bgetJobLockByName\b", r"\bJobLock\b"]),
    ("table_loop", "table-loop.md", "loops the next chain step over the rows of a Table",
     [r"\bloopOverNextJobChainStep\b", r"\bgetTableByName\b"]),
    ("repository_admin", "repository-admin.md", "edits RunMyJobs's own repository (creates or updates definitions, chains, queues, process servers, promotion settings)",
     [r"\bcreateJobDefinition\b", r"\bcreateJobChain\b", r"\bcreateScript\b", r"\bcreateSchedulerSession\b",
      r"executeObjectQuery\s*\(\s*(?:JobDefinition\w*|Queue|ProcessServer|JobChain)\b", r"\b\w+\.(?:hold|release)\s*\(\s*\)", r"\bsetDefault(?:Value|Expression)\w*", r"\.duplicate\s*\(\s*\)"]),
    ("job_history", "job-history.md", "reads RunMyJobs's job history or schedule (a report or forecast over past or planned jobs)",
     [r"executeObjectQuery\s*\(\s*Job\b", r"\bgetJobByJobId\b", r"\bgetChildJobs\b"]),
]

_SUBMITTED = re.compile(r"""getJobDefinitionByName\s*\(\s*(?:[\w.]+\s*,\s*)?["']([^"']+)["']\s*\)""")


def detect(source: str) -> list[dict]:
    """[{pattern, catalog, what, evidence}] for every pattern the source matches, in catalog order."""
    out = []
    for pid, fname, what, rxs in PATTERNS:
        ev = sorted({m.group(0).split("(")[0].strip()[:60] for rx in rxs for m in re.finditer(rx, source or "")})
        if ev:
            out.append({"pattern": pid, "catalog": f"{CATALOG}/{fname}", "what": what, "evidence": ev})
    ids = {p["pattern"] for p in out}
    if "submit_and_wait" in ids:                  # a wait implies the submit: keep the more specific one
        out = [p for p in out if p["pattern"] != "submit"]
    if not out and (source or "").strip():
        out.append({"pattern": "plain", "catalog": f"{CATALOG}/README.md", "what": "no RunMyJobs API beyond output and parameters: plain logic, ported as Python",
                    "evidence": sorted(set(re.findall(r"\bjcs(?:Out|OutLog|Err)\b", source)))})
    return out


def submitted(source: str) -> list[str]:
    """Definition names the script looks up by literal name (the jobs it submits or reads)."""
    return sorted(set(_SUBMITTED.findall(source or "")))
