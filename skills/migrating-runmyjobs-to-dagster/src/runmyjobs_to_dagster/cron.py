"""Translate submit-frame elements into cron expressions.

Returns (cron, notes). cron is None when the element cannot be expressed in cron;
notes always explain approximations so the report can surface them.
"""
from __future__ import annotations

import re
from typing import Any

_DOW = {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}


def _hm(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(text).strip())
    if not m:
        raise ValueError(f"expected HH:MM, got {text!r}")
    return int(m.group(1)), int(m.group(2))


def _dow(days: list[str]) -> str:
    return ",".join(str(_DOW[d.lower()[:3]]) for d in days)


# Monthly days that cron alone cannot pin down. Each is a candidate-day cron plus the registry `cron_schedule` component's `calendar_condition`
# (dagster-community-components 0.10.189+, read and run on 0.10.226), which skips every candidate tick but the one true day. "Business day" there
# means Monday to Friday unless the schedule has `holidays` / `holiday_calendar` (0.10.227, templates PR #143): then the holidays are skipped too and
# the true day can move further from the month boundary, so the candidate days widen (_HOLIDAY_DOM). The cron must not restrict the day of week
# too: cron ORs day-of-month and day-of-week.
_CALENDAR_DAYS = {
    "last": ("28-31", "last_day_of_month"),
    "last_business_day": ("26-31", "last_business_day_of_month"),
    "first_business_day": ("1-3", "first_business_day_of_month"),
}
_HOLIDAY_DOM = {"last_business_day": "24-31", "first_business_day": "1-8"}   # 8 days hold at least 5 weekdays: up to 4 holidays in them still leave the true day
_DAY_ALIASES = {"last_day": "last", "last_day_of_month": "last", "last_workday": "last_business_day", "last_business_day_of_month": "last_business_day",
                "first_workday": "first_business_day", "first_business_day_of_month": "first_business_day"}


def calendar_condition(el: dict[str, Any]) -> str | None:
    """The `calendar_condition` a monthly element needs on top of its cron (last day, last or first business day of the month), else None."""
    if el.get("kind") != "monthly":
        return None
    day = str(el.get("day", "")).strip().lower()
    day = _DAY_ALIASES.get(day, day)
    return _CALENDAR_DAYS[day][1] if day in _CALENDAR_DAYS else None


def element_to_cron(el: dict[str, Any], holidays: bool = False) -> tuple[str | None, list[str]]:
    """`holidays`: the schedule skips holidays (cron_schedule `holidays` / `holiday_calendar`), so business-day candidates are widened."""
    kind = el.get("kind", "")
    notes: list[str] = []
    window = el.get("window")  # {start: "08:00", end: "18:00", days: [mon..fri]}

    if kind == "cron":
        return el["expression"], notes

    if kind == "interval":
        every = int(el["every"])
        unit = el.get("unit", "minutes")
        days = "*"
        hours = "*"
        if window:
            sh, _ = _hm(window["start"])
            eh, em = _hm(window["end"])
            end_h = eh if em else eh - 1
            hours = f"{sh}-{max(end_h, sh)}"
            if window.get("days"):
                days = _dow(window["days"])
            notes.append(f"time window {window['start']}-{window['end']} mapped to hour range {hours} (hour granularity)")
        if unit == "minutes":
            if 60 % every != 0:
                notes.append(f"every {every} minutes does not divide an hour evenly; cron resets each hour")
            return f"*/{every} {hours} * * {days}", notes
        if unit == "hours":
            return f"0 {'*/' + str(every) if hours == '*' else hours} * * {days}", notes
        raise ValueError(f"unknown interval unit {unit!r}")

    if kind == "daily":
        h, m = _hm(el["at"])
        return f"{m} {h} * * *", notes

    if kind == "weekly":
        h, m = _hm(el["at"])
        return f"{m} {h} * * {_dow(el['days'])}", notes

    if kind == "monthly":
        h, m = _hm(el["at"])
        day = str(el["day"]).strip().lower()
        day = _DAY_ALIASES.get(day, day)
        if day in _CALENDAR_DAYS:
            dom, cond = _CALENDAR_DAYS[day]
            if holidays and day in _HOLIDAY_DOM:
                dom = _HOLIDAY_DOM[day]
            notes.append(f"'{day.replace('_', ' ')} of the month': cron {m} {h} {dom} * * gives the candidate days and calendar_condition {cond!r} on the "
                         "schedule component keeps only the true one" + ((" (business day = Monday to Friday minus the schedule's holidays)" if holidays else
                         " (business day = Monday to Friday: no holidays are known for this frame; if its RunMyJobs calendar skips holidays, add holidays or "
                         "holiday_calendar to the schedule in the model)") if "business" in day else ""))
            return f"{m} {h} {dom} * *", notes
        return f"{m} {h} {int(day)} * *", notes

    notes.append(f"unsupported submit-frame element kind {kind!r}")
    return None, notes
