"""Translate submit-frame elements into cron expressions.

Returns (cron, notes). cron is None when the element cannot be expressed in cron;
notes always explain approximations so the report can surface them.
"""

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


def max_gap_minutes(crons: list[tuple[str, str | None]], holidays: bool = False) -> int | None:
    """The longest time between two ticks of these crons together (two years from 2025-01-01, minutes), or None when a cron is not the plain
    numeric 5-field form the converter writes. A cron with a monthly calendar condition fires once a month (last day / first or last business day);
    a schedule with holidays may skip a day more (+1 day)."""
    import datetime as dt

    def nums(s: str, lo: int, hi: int) -> set[int]:
        out: set[int] = set()
        for part in s.split(","):
            step = 1
            if "/" in part:
                part, st = part.split("/")
                step = int(st)
            a, b = (lo, hi) if part in ("*", "?") else tuple(map(int, part.split("-"))) if "-" in part else (int(part), int(part))
            out.update(range(a, b + 1, step))
        return out

    times: list[dt.datetime] = []
    start = dt.date(2025, 1, 1)
    for cron, cond in crons:
        f = cron.split()
        if len(f) != 5:
            return None
        try:
            mi, hr, dom, mon = nums(f[0], 0, 59), nums(f[1], 0, 23), nums(f[2], 1, 31), nums(f[3], 1, 12)
            dow = {d % 7 for d in nums(f[4], 0, 7)}
        except ValueError:
            return None
        both = f[2] not in ("*", "?") and f[4] not in ("*", "?")
        days = [d for d in (start + dt.timedelta(i) for i in range(731)) if d.month in mon
                and ((d.day in dom or d.isoweekday() % 7 in dow) if both else (d.day in dom and d.isoweekday() % 7 in dow))]
        if cond and "month" in cond:
            by: dict[tuple[int, int], list] = {}
            for d in days:
                by.setdefault((d.year, d.month), []).append(d)
            days = [v[0] if cond.startswith("first") else v[-1] for v in by.values()]
        times += [dt.datetime(d.year, d.month, d.day, h, m) for d in days for h in hr for m in mi]
    if len(times) < 2:
        return None
    times.sort()
    return int(max(b - a for a, b in zip(times, times[1:])).total_seconds() // 60) + (1440 if holidays else 0)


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
        at_h, at_m = _hm(el["start"]) if el.get("start") else (None, None)      # RunMyJobs counts from the element's start time, not from the clock
        if unit == "minutes":
            if every >= 60 and every % 60 == 0:
                unit, every = "hours", every // 60
            else:
                if every > 60:
                    notes.append(f"every {every} minutes cannot be written as one cron")
                    return None, notes
                if 60 % every != 0:
                    notes.append(f"every {every} minutes does not divide an hour evenly; cron resets each hour")
                first = (at_m or 0) % every
                return (f"{first}-59/{every}" if first else f"*/{every}") + f" {hours} * * {days}", notes
        if unit == "hours":
            if every > 24 or (every == 24 and not el.get("start")):
                notes.append(f"every {every} hours cannot be written as one cron")
                return None, notes
            if 24 % every != 0:
                notes.append(f"every {every} hours does not divide a day evenly; cron resets each day")
            if hours == "*":
                first = (at_h or 0) % every
                hrs = "*" if every == 1 else f"*/{every}" if not first else f"{first}-23/{every}"
            else:                                    # counted from the start time, else from the moment the window opens
                lo, hi = (int(x) for x in hours.split("-"))
                first = lo + (((at_h if at_h is not None else lo) - lo) % every)
                if first > hi:
                    notes.append("no start falls inside the window")
                    return None, notes
                hrs = f"{first}-{hi}" + (f"/{every}" if every > 1 else "") if first != hi else str(first)
            return f"{at_m or 0} {hrs} * * {days}", notes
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
