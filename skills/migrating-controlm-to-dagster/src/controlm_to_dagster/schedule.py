"""Control-M scheduling criteria (When / DAYS / WEEKDAYS / calendars / rule-based calendars) -> CronScheduleComponent specs.

A Control-M job is *ordered* on the days its criteria select (by the New Day procedure, at the new-day time) and then
*submitted* once its time window (FromTime) opens and its conditions are met. Dagster has no order step: a schedule
fires a run at a time. The converter therefore turns the days into a cron (plus the registry's `calendar_condition`
where cron cannot say it) firing at FromTime, or at the new-day time when the job has none.

Every rule cron cannot express exactly is returned as a caveat, never dropped.
"""

import re
from dataclasses import dataclass, field

from .model import When

DOW = {"SUN": 0, "MON": 1, "TUE": 2, "WED": 3, "THU": 4, "FRI": 5, "SAT": 6}
MON = {m: i + 1 for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}

# Control-M time-zone codes (from the server's time zone table) -> IANA. Unknown codes are a caveat.
TZ_MAP = {
    "GMT": "Etc/GMT", "UTC": "UTC", "WET": "Europe/Lisbon", "CET": "Europe/Paris", "MET": "Europe/Paris",
    "EET": "Europe/Helsinki", "EST": "America/New_York", "EDT": "America/New_York", "CST": "America/Chicago",
    "CDT": "America/Chicago", "MST": "America/Denver", "MDT": "America/Denver", "PST": "America/Los_Angeles",
    "PDT": "America/Los_Angeles", "JST": "Asia/Tokyo", "IST": "Asia/Kolkata", "HKT": "Asia/Hong_Kong",
    "SGT": "Asia/Singapore", "AEST": "Australia/Sydney", "BST": "Europe/London",
}


@dataclass
class ScheduleSpec:
    cron: str
    calendar_condition: str = ""
    holidays: list = field(default_factory=list)
    end_date: str = ""
    label: str = ""
    only_on_dates: list = field(default_factory=list)   # a named calendar's run dates (cron_schedule only_on_dates, 0.10.232)
    start_date: str = ""

    def signature(self):
        return (self.cron, self.calendar_condition, tuple(self.holidays), self.end_date, tuple(self.only_on_dates), self.start_date)


@dataclass
class ScheduleResult:
    specs: list = field(default_factory=list)       # [ScheduleSpec]; empty + manual -> run on demand
    manual: str = ""                                 # reason the job has no schedule
    caveats: list = field(default_factory=list)
    gate_weekdays: list = field(default_factory=list)  # AND-ed weekdays the cron could not hold: enforced on the asset
    exact: bool = True

    def signature(self):
        return tuple(s.signature() for s in self.specs) + (tuple(self.gate_weekdays),)


def hhmm(v: str, default: str = "0000"):
    s = re.sub(r"[^0-9]", "", str(v or "")) or default
    s = s.zfill(4)[:4]
    return int(s[:2]) % 24, int(s[2:]) % 60


def iana(code: str, default_tz: str):
    if not code:
        return default_tz, None
    if "/" in code or code == "UTC":
        return code, None
    if code.upper() in TZ_MAP:
        return TZ_MAP[code.upper()], None
    return default_tz, f"Control-M time zone {code!r} is not in the converter's table: the schedule uses {default_tz}"


def _weekdays(values, caveats):
    days, rule = [], False
    for v in values:
        u = str(v).upper().strip()
        if u in ("ALL",):
            return list(range(7)), False
        if u in ("NONE", ""):
            continue
        m = re.match(r"^([+\-<>]?)(SUN|MON|TUE|WED|THU|FRI|SAT)$", u)
        if m:
            sign, d = m.group(1), DOW[m.group(2)]
            if sign == "-":
                caveats.append(f"weekday rule {v!r} (exclude {m.group(2)} from the calendar) is not enforced")
                rule = True
                continue
            if sign in ("<", ">"):
                caveats.append(f"weekday rule {v!r} (shift to the previous/next working day) runs on {m.group(2)} itself")
                rule = True
            days.append(d)
            continue
        caveats.append(f"weekday rule {v!r} (week-of-month or periodic form) is not enforced")
        rule = True
    return sorted(set(days)), rule


def _monthdays(values, caveats):
    """-> (plain day numbers, ['day_of_month:-1', ...], every_day, rule_lossy)"""
    nums, ends, lossy = [], [], False
    for v in values:
        u = str(v).upper().strip()
        if u == "ALL":
            return [], [], True, False
        if u in ("NONE", ""):
            continue
        if re.match(r"^\d{1,2}$", u):
            nums.append(int(u))
        elif re.match(r"^L\d{1,2}$", u):
            ends.append(f"day_of_month:-{int(u[1:])}")
        elif re.match(r"^\+\d{1,2}$", u):
            nums.append(int(u[1:]))
        elif re.match(r"^D(\d{1,2})$", u) and int(u[1:]) == 1:
            ends.append("first_business_day")
            caveats.append(f"month-day rule {v!r} (1st working day of the calendar) uses the registry's first business day (Mon-Fri; a named calendar is checked as well, with only_on_dates)")
        else:
            caveats.append(f"month-day rule {v!r} (calendar-relative: D<n>, -<n>, ><n>, <<n> or a periodic form) is not enforced")
            lossy = True
    return sorted(set(nums)), ends, False, lossy


def _months(values, caveats):
    ms = []
    for v in values:
        u = str(v).upper()
        if u == "ALL":
            return "*"
        if u in MON:
            ms.append(MON[u])
    return ",".join(str(m) for m in sorted(ms)) if ms else "*"


def _compress(nums):
    return ",".join(str(n) for n in nums)


def specs_for(when: When, *, calendars: dict, rbcs: dict, new_day: str = "0000", label: str = "") -> ScheduleResult:
    res = ScheduleResult()
    if str(when.schedule).lower() == "never":
        res.manual = "When.Schedule is Never (ordered on demand)"
        return res
    if when.rbc_included:
        for name in when.rbc_included:
            rw = rbcs.get(name)
            if rw is None and name in calendars and calendars[name].when is not None:
                rw = calendars[name].when
            if rw is None:
                res.caveats.append(f"rule-based calendar {name!r} is not in the export: its days are not enforced (scheduled daily)")
                res.exact = False
                rw = When(month_days=["ALL"])
            sub = When(**rw.__dict__)
            sub.from_time, sub.to_time = when.from_time, when.to_time
            sub.rbc_included = []
            r = specs_for(sub, calendars=calendars, rbcs=rbcs, new_day=new_day, label=name)
            res.specs.extend(r.specs)
            res.caveats.extend(f"[{name}] {c}" for c in r.caveats)
            res.gate_weekdays = res.gate_weekdays or r.gate_weekdays
            res.exact = res.exact and r.exact
        if when.rbc_excluded:
            res.caveats.append(f"excluded rule-based calendars {when.rbc_excluded} are not enforced")
            res.exact = False
        return res

    h, m = hhmm(when.from_time, new_day)
    if not when.from_time:
        res.caveats.append(f"no FromTime: the schedule fires at the new-day time {new_day[:2]}:{new_day[2:]} (Control-M submits as soon as the job is ordered and its conditions are met)")
    months = _months(when.months, res.caveats)
    end = ""
    if when.end_date and re.match(r"^\d{8}$", when.end_date):
        end = f"{when.end_date[:4]}-{when.end_date[4:6]}-{when.end_date[6:]}"
    start = ""
    if when.start_date and re.match(r"^\d{8}$", when.start_date):
        start = f"{when.start_date[:4]}-{when.start_date[4:6]}-{when.start_date[6:]}"
    elif when.start_date:
        res.caveats.append(f"StartDate {when.start_date!r} is not a YYYYMMDD date: not applied; turn the schedule on that day")
        res.exact = False
    if when.confirmation_calendar:
        res.caveats.append(f"confirmation calendar {when.confirmation_calendar!r} ({when.confirmation_policy or 'shift policy'}) is not enforced")
        res.exact = False

    if when.specific_dates:
        by_month = {}
        for d in when.specific_dates:
            mm, dd = (d.split("/") + [""])[:2]
            if mm.isdigit() and dd.isdigit():
                by_month.setdefault(int(mm), []).append(int(dd))
        for mm, dds in sorted(by_month.items()):
            res.specs.append(ScheduleSpec(cron=f"{m} {h} {_compress(sorted(dds))} {mm} *", end_date=end, label=label or "specific dates", start_date=start))
        return res

    wds, wrule = _weekdays(when.week_days, res.caveats)
    nums, ends, every_day, mlossy = _monthdays(when.month_days, res.caveats)
    res.exact = res.exact and not wrule and not mlossy
    has_w = bool(when.week_days) and any(str(x).upper() not in ("NONE", "") for x in when.week_days)
    has_m = bool(when.month_days) and any(str(x).upper() not in ("NONE", "") for x in when.month_days)
    cal_name = when.month_days_calendar or when.week_days_calendar
    run_dates = []
    if when.month_days_calendar and when.week_days_calendar and when.month_days_calendar != when.week_days_calendar:
        res.caveats.append(f"two calendars ({when.month_days_calendar}, {when.week_days_calendar}): only {when.month_days_calendar} is enforced")
        res.exact = False
    if cal_name:
        cal = calendars.get(cal_name)
        if cal is None or not cal.dates:
            res.caveats.append(f"calendar {cal_name!r} was not supplied (export it with the DEFCAL / calendars file): its days are not enforced")
            res.exact = False
        else:
            run_dates = list(cal.dates)
            res.caveats.append(f"calendar {cal_name!r} ({len(cal.dates)} dates, {cal.dates[0][:4]}-{cal.dates[-1][:4]}) is enforced with the schedule's "
                               "only_on_dates; extend the dates every year, as in Control-M")

    dow = "*" if (not has_w or len(wds) == 7) else _compress(wds)
    if not has_w and not has_m:                       # no days: every day (of the calendar, when one is named)
        every_day = True
    relation = when.days_relation or "AND"
    if has_w and has_m and not when.days_relation:
        res.caveats.append("DaysRelation not set with both month days and weekdays: read as AND (verify against the source definition)")

    def add(cron, cond=""):
        # a calendar condition (e.g. first working day) and a named calendar both apply: only_on_dates combines with it
        res.specs.append(ScheduleSpec(cron=cron, calendar_condition=cond, end_date=end, label=label,
                                      only_on_dates=run_dates, start_date=start))

    if every_day or (not has_m and has_w):
        if every_day and has_m and has_w and relation == "OR":
            dow = "*"                                          # every month day OR some weekdays = every day
        add(f"{m} {h} * {months} {dow}")
        return res
    if has_m and not has_w:
        if nums:
            add(f"{m} {h} {_compress(nums)} {months} *")
        for e in ends:
            add(f"{m} {h} {'1-7' if e == 'first_business_day' else '22-31'} {months} *", e)
        if not nums and not ends:
            res.manual = "no day the converter can schedule (only calendar-relative month-day rules)"
        return res
    # both month days and weekdays
    if relation == "OR":
        if nums:
            add(f"{m} {h} {_compress(nums)} {months} {dow}")      # cron's own OR of day-of-month and day-of-week
        else:
            add(f"{m} {h} * {months} {dow}")
        for e in ends:
            add(f"{m} {h} 22-31 {months} *", e)
        return res
    # AND
    if wds == [1, 2, 3, 4, 5] and not ends:
        add(f"{m} {h} {_compress(nums) or '*'} {months} *", "business_day")
        return res
    for spec_days in ([_compress(nums)] if nums else []):
        add(f"{m} {h} {spec_days} {months} *")
    for e in ends:
        add(f"{m} {h} 22-31 {months} *", e)
    res.gate_weekdays = wds
    res.caveats.append(f"month days AND weekdays {wds}: the cron holds the month days; the weekdays are enforced on the job's asset (run_window_only_on), so on other days the run starts and the asset skips")
    return res


def cron_gap_hours(cron: str) -> float:
    """Longest gap between two ticks of a simple cron, in hours (for freshness defaults)."""
    parts = cron.split()
    if len(parts) != 5:
        return 24.0
    dom, dow = parts[2], parts[4]
    if dom == "*" and dow == "*":
        return 24.0
    if dom == "*" and dow != "*":
        days = sorted({int(x) for x in re.split(r"[,]", dow) if x.isdigit()}) or [0]
        gaps = [(days[(i + 1) % len(days)] - d) % 7 or 7 for i, d in enumerate(days)]
        return 24.0 * max(gaps)
    return 24.0 * 31
