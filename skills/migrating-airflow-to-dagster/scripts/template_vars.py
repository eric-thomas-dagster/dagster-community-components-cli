"""Airflow templates as the registry's `template_vars: true` tokens (dagster-community-components 0.10.227, templates PR #151).

With `template_vars: true`, `sql_asset`, `shell_command_asset`, `task_chain_asset`, `email_send_asset` and `trigger_job_asset` replace single-brace `{name}` tokens with run-time values
when the run starts: `{ds}`, `{ds_nodash}`, `{ts}`, `{ts_nodash}`, `{data_interval_start}`, `{data_interval_end}`, `{prev_ds}`, `{next_ds}` (and `_nodash` forms), `{run_id}` and the
`{partition_*}` names. Only those names are replaced; `${name}` is never touched.

The converter must never write Airflow's double-brace `{{ ds }}` into component YAML: Dagster renders every component string through Jinja when the YAML loads, so an untouched Airflow
template silently becomes `''` at load time, not at run time. `rewrite` turns each `{{ <name> }}` into `{<name>}` when <name> is one the caller allows here, and returns None for any other
template (an expression such as `{{ logical_date.strftime("%H") }}`, a filter, `{% ... %}`, a comment, or a name not allowed), so the task stays a Python step that renders it with the
run's Airflow context. `yaml_jinja_leaks` is the converter's last check on every YAML document it writes: anything that still holds `{{`, `{%` or `{#`, other than Dagster's own
`{{ env.NAME }}`, is refused.

Values (read in the 0.10.227 wheel, `_run_template_vars`): a partitioned run takes the logical date from the start of the partition's time window; an unpartitioned run takes it from its
schedule tick (the `dagster/scheduled_execution_time` tag), else the current UTC time, with data_interval_start == data_interval_end. `prev_ds` / `next_ds` are calendar days around ds.
"""
from __future__ import annotations

import re
from typing import Any

# Airflow template names the registry substitutes with the same meaning (calendar-day prev/next; the caller narrows the set to what is exact for one DAG).
ALL_NAMES = frozenset({"ds", "ds_nodash", "ts", "ts_nodash", "logical_date", "data_interval_start", "data_interval_end", "prev_ds", "next_ds", "prev_ds_nodash", "next_ds_nodash"})
# 0.10.228 (templates PR #157): a strftime format after a colon on a date/time name, `{logical_date:%H}`, is Airflow's `{{ logical_date.strftime("%H") }}`. Only names that are datetimes in
# Airflow's context take `.strftime` there (ds and ts are strings).
STRFTIME_NAMES = frozenset({"logical_date", "data_interval_start", "data_interval_end"})
ALIASES = {"execution_date": "logical_date"}               # Airflow 2's deprecated name for logical_date (same value, same str())
# Every name the registry would replace in a `template_vars: true` string: a literal `{name}` already in the Airflow text would be substituted too, so such text is not rewritten.
REGISTRY_TOKENS = ALL_NAMES | {"run_id", "partition_key", "partition_date", "partition_start", "partition_end"}

_DOUBLE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
_STRF = re.compile(r"""\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\.strftime\(\s*(['"])([^'"{}\n]+)\2\s*\)\s*\}\}""")
_ANY_JINJA = re.compile(r"\{\{|\{%|\{#")
_SINGLE = re.compile(r"(?<!\$)\{([A-Za-z_][A-Za-z0-9_]*)(?::[^{}\n]+)?\}")
_ENV = re.compile(r"\{\{\s*env\.[A-Za-z_][A-Za-z0-9_]*\s*\}\}")


def _clashes(s: str) -> bool:
    """True when the text, outside its `{{ ... }}` templates, already holds a single-brace `{name}` the registry would substitute (`{{ts}}` itself contains `{ts}`)."""
    return any(m.group(1) in REGISTRY_TOKENS or m.group(1).startswith("partition_") for m in _SINGLE.finditer(re.sub(r"\{\{.*?\}\}", "", s)))


def has_template(value: Any) -> bool:
    if isinstance(value, str):
        return bool(_ANY_JINJA.search(value))
    if isinstance(value, dict):
        return any(has_template(v) for v in value.values()) or any(has_template(k) for k in value)
    if isinstance(value, (list, tuple)):
        return any(has_template(v) for v in value)
    return False


def rewrite(value: Any, allowed: set[str] | frozenset[str]) -> tuple[Any, set[str]] | None:
    """(value with every `{{ name }}` written `{name}`, the names used), or None when some template in it is not one of `allowed`, or when the text already holds a single-brace
    `{name}` the registry would substitute. Strings inside dicts and lists are rewritten; keys must be plain."""
    used: set[str] = set()

    def one(v: Any) -> Any:
        if isinstance(v, str):
            if not _ANY_JINJA.search(v):
                if _clashes(v):
                    raise ValueError(v)
                return v
            if _clashes(v):
                raise ValueError(v)

            def sub(m: re.Match) -> str:
                n = ALIASES.get(m.group(1), m.group(1))
                if n not in allowed:
                    raise ValueError(m.group(0))
                used.add(n)
                return "{" + n + "}"

            def strf(m: re.Match) -> str:                        # 0.10.228: `{{ logical_date.strftime("%H") }}` -> `{logical_date:%H}`
                n = ALIASES.get(m.group(1), m.group(1))
                if n not in STRFTIME_NAMES or n not in allowed:
                    raise ValueError(m.group(0))
                used.add(n)
                return "{" + n + ":" + m.group(3) + "}"

            out = _DOUBLE.sub(sub, _STRF.sub(strf, v))
            if _ANY_JINJA.search(out):
                raise ValueError(out)
            return out
        if isinstance(v, dict):
            if any(isinstance(k, str) and (_ANY_JINJA.search(k) or _clashes(k)) for k in v):
                raise ValueError("key")
            return {k: one(x) for k, x in v.items()}
        if isinstance(v, list):
            return [one(x) for x in v]
        if isinstance(v, tuple):
            return tuple(one(x) for x in v)
        return v

    try:
        return one(value), used
    except ValueError:
        return None


def names_in(value: Any) -> list[str]:
    """The template expressions in a value, for a report line (`ds`, `logical_date.strftime("%H")`, `{%`)."""
    out: list[str] = []
    for s in _strings(value):
        for m in re.finditer(r"\{\{(.*?)\}\}|\{%|\{#", s, re.S):
            out.append((m.group(1) or "").strip() if m.group(0).startswith("{{") else m.group(0))
    return sorted(dict.fromkeys(out))


def _strings(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, dict):
        return [s for x in v.values() for s in _strings(x)]
    if isinstance(v, (list, tuple)):
        return [s for x in v for s in _strings(x)]
    return []


def yaml_jinja_leaks(text: str) -> list[str]:
    """Template markers in generated YAML that Dagster would render at load time (Dagster's own `{{ env.NAME }}` excepted). Empty when the document is safe."""
    return [m.group(0) for m in re.finditer(r"\{\{.*?\}\}|\{%|\{#|\{\{", _ENV.sub("", text), re.S)]


def allowed_names(schedule: str | None, schedule_kind: str | None, partitioned: bool) -> frozenset[str]:
    """The Airflow names that may become tokens in one DAG. Partitioned (the ds daily partition plan): ds and ds_nodash, which are the partition's day exactly; the times of day differ
    (the partition window starts at midnight, Airflow's interval at the cron's time), so ts and data_interval_* stay steps. Unpartitioned: every name, with prev_ds / next_ds only on a
    daily schedule (Airflow's are the previous / next run's ds; the registry's are calendar days)."""
    if partitioned:
        return frozenset({"ds", "ds_nodash"})
    daily = bool(schedule) and bool(re.fullmatch(r"\s*\d{1,2}\s+\d{1,2}\s+\*\s+\*\s+\*\s*", {"@daily": "0 0 * * *", "@midnight": "0 0 * * *"}.get(str(schedule).strip(), str(schedule))))
    return ALL_NAMES if daily or not schedule else ALL_NAMES - {"prev_ds", "next_ds", "prev_ds_nodash", "next_ds_nodash"}


def unpartitioned_caveat(names: set[str], schedule: str | None, schedule_kind: str | None, interval_tags: bool = False) -> str:
    """What an unpartitioned `template_vars` run means for the Airflow names it replaced (said once per DAG in the report)."""
    shown = ", ".join(f"`{{{{ {n} }}}}`" for n in sorted(names))
    base = (f"components output: {shown} are written as `template_vars: true` tokens (`{{name}}`; Dagster would render `{{{{ }}}}` itself when the YAML loads). This DAG is not partitioned, "
            "so a scheduled run takes them from its schedule tick (the dagster/scheduled_execution_time tag), with data_interval_start equal to data_interval_end")
    if not schedule:
        return base + "; it has no schedule, so every run takes the current UTC time, as Airflow's manual run does"
    if schedule_kind == "cron_data_interval" and interval_tags:
        return (f"components output: {shown} are written as `template_vars: true` tokens (`{{name}}`). This DAG is not partitioned; its schedule tags each run with "
                f"`template_vars/interval_cron` ({schedule}), so ds, ts and data_interval_start are the previous tick and data_interval_end is this tick: Airflow 2's data interval "
                "(registry 0.10.232). A run started by hand takes the interval that ended before the current time; a run started by trigger_job_asset has no schedule tags and takes the current UTC time")
    if schedule_kind == "cron_data_interval":
        return (base + f": NOT Airflow 2's data interval. Under the data-interval timetable Airflow's ds, ts and data_interval_start are the START of the interval that just ended, "
                f"one schedule period ({schedule}) before the tick; here they are the tick itself (data_interval_end is the tick in both). Check every query that filters on ds: it now reads the "
                "interval that starts at the tick. A run started by hand or by trigger_job_asset takes the current UTC time, as Airflow's manual run does. A daily partition (ds as the key) "
                "would be exact; the report's ds_partition_reason says why this DAG has none")
    return (base + ": the same as Airflow's trigger timetable, where ds is the tick's date. A run started by hand or by trigger_job_asset takes the current UTC time, as Airflow's manual run does")
