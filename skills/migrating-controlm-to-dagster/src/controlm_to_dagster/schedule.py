"""Control-M scheduling criteria (When / DAYS / WEEKDAYS / calendars / rule-based calendars) -> CronScheduleComponent specs.

A Control-M job is *ordered* on the days its criteria select (by the New Day procedure, at the new-day time) and then
*submitted* once its time window (FromTime) opens and its conditions are met. Dagster has no order step: a schedule
fires a run at a time. The converter therefore turns the days into a cron (plus the registry's `calendar_condition`
where cron cannot say it) firing at FromTime, or at the new-day time when the job has none.

A rule cron cannot say (working days, days that move, week of month, two calendars, excluded calendars) is worked out as
dates and written as `only_on_dates`. A rule that cannot be worked out (a calendar that is not in the files, a periodic
calendar) leaves the job unscheduled with the reason: it never runs on the plain day instead.
"""

import datetime as dt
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
    skip_dates: list = field(default_factory=list)      # days an earlier schedule of the same job already covers

    def signature(self):
        return (self.cron, self.calendar_condition, tuple(self.holidays), self.end_date, tuple(self.only_on_dates), self.start_date, tuple(self.skip_dates))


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


WEEK = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]                    # date.weekday() order
XML_DAY = {"0": "SUN", "1": "MON", "2": "TUE", "3": "WED", "4": "THU", "5": "FRI", "6": "SAT"}


class CannotSchedule(Exception):
    """The order days cannot be worked out from the export (a missing calendar, a rule form with no public meaning)."""


def _tokens_of(values):
    return [str(v).upper().strip() for v in values or [] if str(v).strip()]


def _is_none(tokens):
    return bool(tokens) and all(t == "NONE" for t in tokens)


def _week_token(t):
    """XML numbers in a weekday rule (-1, >5, D1W2) -> the JSON names."""
    m = re.match(r"^([+\-<>]?)([0-6])$", t)
    if m:
        return m.group(1) + XML_DAY[m.group(2)]
    m = re.match(r"^D([0-6])W([1-6])$", t)
    return f"D{XML_DAY[m.group(1)]}W{m.group(2)}" if m else t


class _Days:
    """The days a When selects between two dates, as Control-M orders them."""

    def __init__(self, calendars, rbcs, first, last):
        self.calendars, self.rbcs, self.first, self.last, self.notes = calendars, rbcs, first, last, []
        # a margin on both sides, so a day that moves across a month or year end is still seen
        self.all = [first + dt.timedelta(days=i) for i in range(-45, (last - first).days + 46)]

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)

    def calendar(self, name):
        cal = self.calendars.get(name)
        if cal is not None and cal.dates:
            return {dt.date.fromisoformat(d) for d in cal.dates}
        if cal is not None and cal.when is not None:
            return self.of(cal.when)
        raise CannotSchedule(f"calendar {name!r} was not supplied (export it with the DEFCAL / calendars file)")

    def working(self, cal):
        if cal is not None:
            return cal
        self.note("no calendar is named, so a working day is Monday to Friday")
        return {d for d in self.all if d.weekday() < 5}

    @staticmethod
    def move(d, work, step):
        for i in range(1, 60):
            n = d + dt.timedelta(days=step * i)
            if n in work:
                return n
        return None

    @staticmethod
    def _nth(days, n):
        """n-th (1-based, negative from the end) of a sorted list, else None."""
        return days[n - 1] if 0 < n <= len(days) else (days[n] if n < 0 and -n <= len(days) else None)

    def _pick(self, tokens, cal, handler, what):
        """Shared by both halves: + adds to the calendar's days, - takes a day away from them, the rest select days."""
        picked, taken, plus = set(), set(), False
        for t in tokens:
            if t == "NONE":
                continue
            if t == "ALL":
                picked |= cal if cal is not None else set(self.all)
                continue
            neg = t.startswith("-")
            plus = plus or t.startswith("+")
            got = handler(t[1:] if t[0] in "+-" else t, t[0] if t[0] in "+-" else "")
            if got is None:
                raise CannotSchedule(f"{what} rule {t!r} (a periodic or unknown form) cannot be worked out from the export")
            (taken if neg else picked).update(got)
        if (plus or not tokens) and cal is not None:
            picked |= cal
        if taken and not picked:
            picked = set(cal) if cal is not None else set(self.all)
        return picked - taken

    def month_half(self, when, cal):
        months = {}
        for d in self.all:
            months.setdefault((d.year, d.month), []).append(d)

        def one(t, sign):
            m = re.match(r"^([<>DL]?)(\d{1,2})$", t)
            if not m:
                return None
            kind, n, out = m.group(1), int(m.group(2)), set()
            work = self.working(cal) if kind in ("<", ">", "D") or (kind == "L" and cal is not None) else None
            for days in months.values():
                if kind == "D" or (kind == "L" and cal is not None):
                    d = self._nth([x for x in days if x in work], n if kind == "D" else -n)
                elif kind == "L":
                    d = self._nth(days, -n)
                else:
                    d = next((x for x in days if x.day == n), None)
                    if d is not None and not kind and not sign and cal is not None and d not in cal:
                        d = None                    # a plain day counts only when the calendar holds it
                    if d is not None and kind and d not in work:
                        d = self.move(d, work, 1 if kind == ">" else -1)
                if d is not None:
                    out.add(d)
            return out

        # incomplete months at both ends of the margin would misplace L<n> / D<n>; they are outside first..last
        return self._pick(_tokens_of(when.month_days), cal, one, "month-day")

    def week_half(self, when, cal):
        def one(t, sign):
            m = re.match(r"^D(MON|TUE|WED|THU|FRI|SAT|SUN)W([1-6])$", t)
            if m:
                if cal is not None:
                    self.note(f"weekday rule {t}: read as the {m.group(2)}. {m.group(1)} of the month, when the calendar holds it")
                return {d for d in self.all if WEEK[d.weekday()] == m.group(1) and (d.day - 1) // 7 + 1 == int(m.group(2)) and (cal is None or d in cal)}
            m = re.match(r"^([<>]?)(MON|TUE|WED|THU|FRI|SAT|SUN)$", t)
            if m:
                out = {d for d in self.all if WEEK[d.weekday()] == m.group(2)}
                if m.group(1):
                    work = self.working(cal)
                    return {x for x in (d if d in work else self.move(d, work, 1 if m.group(1) == ">" else -1) for d in out) if x}
                return out if sign or cal is None else out & cal
            m = re.match(r"^([DL])([1-7])$", t)
            if m:
                work, weeks = self.working(cal), {}
                self.note("the week is read as starting on Monday")
                for d in self.all:
                    if d in work:
                        weeks.setdefault(d.isocalendar()[:2], []).append(d)
                got = (self._nth(w, int(m.group(2)) if m.group(1) == "D" else -int(m.group(2))) for w in weeks.values())
                return {d for d in got if d}
            return None

        return self._pick([_week_token(t) for t in _tokens_of(when.week_days)], cal, one, "weekday")

    def own(self, when):
        """The days of the job's own criteria, before start / end dates (None: it has none)."""
        if when.specific_dates:
            keep = set(_specific(when.specific_dates))
            return {d for d in self.all if (d.month, d.day) in keep}
        halves = []
        if when.month_days or when.month_days_calendar:
            halves.append(self.month_half(when, self.calendar(when.month_days_calendar) if when.month_days_calendar else None))
        if when.week_days or when.week_days_calendar:
            halves.append(self.week_half(when, self.calendar(when.week_days_calendar) if when.week_days_calendar else None))
        if not halves:
            if not when.months:
                return None
            halves = [set(self.all)]
        days = halves[0] if len(halves) == 1 else (halves[0] | halves[1] if when.days_relation == "OR" else halves[0] & halves[1])
        months = {MON[m] for m in _tokens_of(when.months) if m in MON}
        if months:
            days = {d for d in days if d.month in months}
        return self.confirm(when, days)

    def confirm(self, when, days):
        """The confirmation calendar: what happens to a selected day that is not a working day."""
        policy = str(when.confirmation_policy or "").upper()
        if not when.confirmation_calendar or "NOCONF" in policy:
            return days
        work = self.calendar(when.confirmation_calendar)
        m = re.search(r"SHIFT\s*([+-]?\d+)", policy)
        extra = int(m.group(1)) if m else 0
        name = re.sub(r"SHIFT\s*[+-]?\d+", "", policy).strip()
        step = 1 if ("NEXT" in name or ">" in name) else -1 if ("PREV" in name or "<" in name) else 0
        if not step and name and "IGNORE" not in name:
            raise CannotSchedule(f"confirmation calendar {when.confirmation_calendar!r}: exception policy {name!r} is not known")
        out = set()
        for d in days:
            if d not in work:
                d = self.move(d, work, step) if step else None
            for _ in range(abs(extra)):
                d = self.move(d, work, 1 if extra > 0 else -1) if d else None
            if d:
                out.add(d)
        return out

    def of(self, when):
        own = self.own(when)
        if when.rbc_included or when.rbc_excluded:
            names = _included(when, self.rbcs)
            union = set()
            for n in names:
                union |= self.of(_rule_calendar(n, self.rbcs, self.calendars))
            if names:
                days = union if own is None else (own & union if when.rbc_relation == "AND" else own | union)
            else:
                days = own if own is not None else set(self.all)
            for n in when.rbc_excluded:
                days = days - self.of(_rule_calendar(n, self.rbcs, self.calendars))
        else:
            days = own if own is not None else set(self.all)
        return days


def _included(when, rbcs):
    """Rule-based calendar names; `*` and USE PARENT mean every rule-based calendar of the folder."""
    names = []
    for n in when.rbc_included:
        for x in (list(rbcs) if str(n).strip().upper() in ("*", "USE PARENT") else [n]):
            if x not in names:
                names.append(x)
    return names


def _rule_calendar(name, rbcs, calendars):
    rw = rbcs.get(name)
    if rw is None and name in calendars and calendars[name].when is not None:
        rw = calendars[name].when
    if rw is None:
        raise CannotSchedule(f"rule-based calendar {name!r} is not in the export")
    return rw


def _specific(values):
    """MM/DD, MMDD or YYYYMMDD -> [(month, day)]."""
    out = []
    for v in values:
        s = re.sub(r"[^0-9]", "", str(v))
        s = s[4:] if len(s) == 8 else s
        if len(s) == 4 and 1 <= int(s[:2]) <= 12 and 1 <= int(s[2:]) <= 31:
            out.append((int(s[:2]), int(s[2:])))
    return sorted(set(out))


def _months(values):
    ms = [MON[u] for u in _tokens_of(values) if u in MON]
    return ",".join(str(m) for m in sorted(set(ms))) if ms and len(set(ms)) < 12 else "*"


def _compress(nums):
    return ",".join(str(n) for n in nums)


def _iso(v):
    return f"{v[:4]}-{v[4:6]}-{v[6:]}" if re.match(r"^\d{8}$", str(v or "")) else ""


def _midnight(day, tz):
    """Midnight of a date in the schedule's zone, with its offset (a plain date would be midnight UTC)."""
    from zoneinfo import ZoneInfo

    try:
        return dt.datetime(day.year, day.month, day.day, tzinfo=ZoneInfo(tz)).isoformat()
    except Exception:                                 # no time zone database on this machine
        return day.isoformat()


def _horizon(when, calendars, rbcs, today):
    """This year and the two after it; no further than the calendars the rule names."""
    ends = []

    def look(w, depth=0):
        for n in (w.month_days_calendar, w.week_days_calendar, w.confirmation_calendar):
            c = calendars.get(n) if n else None
            if c is not None and c.dates:
                ends.append(int(c.dates[-1][:4]))
        for n in list(_included(w, rbcs)) + list(w.rbc_excluded):
            sub = rbcs.get(n) or (calendars[n].when if n in calendars else None)
            if sub is not None and depth < 5:
                look(sub, depth + 1)

    look(when)
    last = min([today.year + 2] + ends)
    return dt.date(min(today.year, last), 1, 1), dt.date(last, 12, 31)


def _spec_days(spec, first, last):
    """The days a schedule of this module ticks on (only the cron and condition forms written here)."""
    dom, mon, dow = spec.cron.split()[2:]
    doms = None if dom == "*" else {x for p in dom.split(",") for x in range(int(p.split("-")[0]), int(p.split("-")[-1]) + 1)}
    mons = None if mon == "*" else {int(x) for x in mon.split(",")}
    out = set()
    for i in range((last - first).days + 1):
        d = first + dt.timedelta(days=i)
        nxt = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        from_end = (nxt - d).days
        cron_dow = (d.weekday() + 1) % 7
        if mons is not None and d.month not in mons:
            continue
        by_dow = None if dow == "*" else (from_end <= 7 and cron_dow == int(dow[1:]) if dow.startswith("L") else cron_dow in {int(x) for x in dow.split(",")})
        by_dom = None if doms is None else d.day in doms
        if not ((by_dom or by_dow) if by_dom is not None and by_dow is not None else by_dom is not False and by_dow is not False):
            continue
        cond = spec.calendar_condition
        if cond == "business_day" and d.weekday() > 4:
            continue
        if cond == "first_business_day" and not (d.weekday() < 5 and (d.day == 1 or (d.weekday() == 0 and d.day <= 3))):
            continue
        if cond.startswith("day_of_month:-") and from_end != int(cond.split("-")[1]):
            continue
        iso = d.isoformat()
        if (spec.only_on_dates and iso not in spec.only_on_dates) or iso in spec.skip_dates:
            continue
        out.add(iso)
    return out


def _once_a_day(res, first, last):
    """Control-M orders a job once on a day two of its rules select: a later schedule skips the days an earlier one covers."""
    if len(res.specs) < 2:
        return
    seen, keep = {}, []
    for s in res.specs:
        days = _spec_days(s, first, last)
        window = (s.start_date, s.end_date)
        before = seen.setdefault(window, set())
        both = days & before
        if days and both == days:
            continue                                    # nothing left to add
        if both:
            s.skip_dates = sorted(both)
            res.caveats.append(f"{len(both)} days up to {last.year} are selected by two rules: the schedule {s.cron!r} skips them, so the job starts once")
        before |= days
        keep.append(s)
    res.specs[:] = keep


def _plain(when):
    """Whether cron (and the registry's day conditions) can say the rule exactly."""
    if when.rbc_excluded or (when.confirmation_calendar and "NOCONF" not in str(when.confirmation_policy).upper()):
        return False
    if when.month_days_calendar and when.week_days_calendar:
        return False
    cal = when.month_days_calendar or when.week_days_calendar
    md, wd = _tokens_of(when.month_days), [_week_token(t) for t in _tokens_of(when.week_days)]
    if cal and when.days_relation == "OR" and (md or when.month_days_calendar) and (wd or when.week_days_calendar):
        return False
    if cal and any(t not in ("ALL", "NONE") and not re.match(r"^\d{1,2}$", t) for t in md):
        return False
    if any(t not in ("ALL", "NONE", "D1") and not re.match(r"^[+L]?\d{1,2}$", t) for t in md):
        return False
    return all(t in ("ALL", "NONE") or re.match(r"^(SUN|MON|TUE|WED|THU|FRI|SAT)$" if cal else r"^\+?(SUN|MON|TUE|WED|THU|FRI|SAT)$", t) for t in wd)


def specs_for(when: When, *, calendars: dict, rbcs: dict, new_day: str = "0000", label: str = "", tz: str = "UTC", today=None) -> ScheduleResult:
    today = today or dt.date.today()
    res = ScheduleResult()
    if str(when.schedule).lower() == "never":
        res.manual = "When.Schedule is Never (ordered on demand)"
        return res
    try:
        first, last = _horizon(when, calendars, rbcs, today)
        _fill(res, when, calendars, rbcs, new_day, label, first, last)
        _once_a_day(res, first, last)
        _period(res, when, tz)
    except CannotSchedule as e:
        res.specs, res.exact = [], False
        res.manual = f"{e}: not scheduled, because the days it runs are not known"
        res.caveats.append(res.manual)
    return res


def _fill(res, when, calendars, rbcs, new_day, label, first, last):
    if when.rbc_included or when.rbc_excluded:
        own = any([when.month_days, when.week_days, when.month_days_calendar, when.week_days_calendar, when.specific_dates])
        names = _included(when, rbcs)
        if not when.rbc_excluded and not (own and when.rbc_relation == "AND") and names:
            # a union: one schedule per calendar (and one for the job's own days)
            subs, missing = [], []
            for name in names:
                try:
                    subs.append((name, _rule_calendar(name, rbcs, calendars)))
                except CannotSchedule as e:
                    missing.append(str(e))
            if not subs:
                raise CannotSchedule("; ".join(missing))
            if missing:
                res.caveats.append(f"{'; '.join(missing)}: its days are not scheduled")
                res.exact = False
            if own:
                subs.append((label, When(**{**when.__dict__, "rbc_included": []})))
            for name, w in subs:
                sub = When(**{**w.__dict__, "from_time": when.from_time, "to_time": when.to_time})
                part = ScheduleResult()
                _fill(part, sub, calendars, rbcs, new_day, name, first, last)
                _period_of_calendar(part, sub)
                res.specs.extend(part.specs)
                res.caveats.extend(f"[{name}] {c}" if name else c for c in part.caveats)
                res.gate_weekdays = res.gate_weekdays or part.gate_weekdays
                res.exact = res.exact and part.exact
            if not res.specs:
                res.manual = "its rules select no day: Control-M never orders it"
            return
        return _by_dates(res, when, calendars, rbcs, new_day, label, first, last)

    if when.specific_dates:
        h, m = _clock(res, when, new_day)
        by_month = {}
        for mm, dd in _specific(when.specific_dates):
            by_month.setdefault(mm, []).append(dd)
        res.specs = [ScheduleSpec(cron=f"{m} {h} {_compress(dds)} {mm} *", label=label or "specific dates") for mm, dds in sorted(by_month.items())]
        if not res.specs:
            raise CannotSchedule(f"specific dates {when.specific_dates} could not be read")
        return

    md, wd = _tokens_of(when.month_days), [_week_token(t) for t in _tokens_of(when.week_days)]
    if md and wd and not when.days_relation:
        res.caveats.append("DaysRelation not set with both month days and weekdays: read as AND (verify against the source definition)")
    relation = when.days_relation or "AND"
    # NONE selects no day: with OR the other half decides, otherwise the job is never ordered
    m_none, w_none = _is_none(md) and not when.month_days_calendar, _is_none(wd) and not when.week_days_calendar
    if m_none or w_none:
        other = (wd or when.week_days_calendar) if m_none else (md or when.month_days_calendar)
        if relation != "OR" or not other or (m_none and w_none):
            res.manual = "its days are NONE: Control-M never orders it"
            return
        md, wd = ([] if m_none else md), ([] if w_none else wd)
    if not _plain(when):
        return _by_dates(res, when, calendars, rbcs, new_day, label, first, last)

    h, m = _clock(res, when, new_day)
    months = _months(when.months)
    run_dates = []
    cal_name = when.month_days_calendar or when.week_days_calendar
    if cal_name:
        cal = calendars.get(cal_name)
        if cal is None or (not cal.dates and cal.when is None):
            raise CannotSchedule(f"calendar {cal_name!r} was not supplied (export it with the DEFCAL / calendars file)")
        if not cal.dates:
            return _by_dates(res, when, calendars, rbcs, new_day, label, first, last)
        run_dates = list(cal.dates)
        res.caveats.append(f"calendar {cal_name!r} ({len(cal.dates)} dates, {cal.dates[0][:4]}-{cal.dates[-1][:4]}) is enforced with the schedule's "
                           "only_on_dates; extend the dates every year, as in Control-M")

    all_w = not wd or "ALL" in wd
    all_m = not md or "ALL" in md
    wds = sorted({DOW[t.lstrip("+")] for t in wd if t not in ("ALL", "NONE")})
    nums = sorted({int(t.lstrip("+")) for t in md if re.match(r"^\+?\d+$", t)})
    ends = [f"day_of_month:-{int(t[1:])}" for t in md if re.match(r"^L\d+$", t)] + (["first_business_day"] if "D1" in md else [])
    if "D1" in md:
        res.caveats.append("month-day rule 'D1' (first working day): no calendar is named, so it is the first Monday-to-Friday day of the month; add `holidays` if they count")
    dow = "*" if all_w or len(wds) == 7 else _compress(wds)

    def add(cron, cond=""):
        res.specs.append(ScheduleSpec(cron=cron, calendar_condition=cond, label=label, only_on_dates=run_dates))

    def add_end(e):
        add(f"{m} {h} {'1-7' if e == 'first_business_day' else '22-31'} {months} *", e)

    if md and wd and relation == "OR":
        if all_m or dow == "*":
            add(f"{m} {h} * {months} *")
            return
        add(f"{m} {h} {_compress(nums) if nums else '*'} {months} {dow}")      # cron's own OR of day-of-month and day-of-week
        for e in ends:
            add_end(e)
        return
    if all_m:
        add(f"{m} {h} * {months} {dow}")
        return
    if dow == "*":
        if nums:
            add(f"{m} {h} {_compress(nums)} {months} *")
        for e in ends:
            add_end(e)
        return
    # month days AND weekdays
    if wds == [1, 2, 3, 4, 5] and not ends:
        add(f"{m} {h} {_compress(nums)} {months} *", "business_day")
        return
    if len(wds) == 1 and not nums and {int(e.split("-")[1]) for e in ends if "-" in e} == set(range(1, 8)) and len(ends) == 7:
        add(f"{m} {h} * {months} L{wds[0]}")                                      # the last <weekday> of the month
        return
    if nums:
        add(f"{m} {h} {_compress(nums)} {months} *")
    for e in ends:
        add_end(e)
    res.gate_weekdays = wds
    res.caveats.append(f"month days AND weekdays {wds}: the cron holds the month days; the weekdays are enforced on the job's asset (run_window_only_on), so on other days the run starts and the asset skips")


def _clock(res, when, new_day):
    if not when.from_time:
        res.caveats.append(f"no FromTime: the schedule fires at the new-day time {new_day[:2]}:{new_day[2:]} (Control-M submits as soon as the job is ordered and its conditions are met)")
    return hhmm(when.from_time, new_day)


def _by_dates(res, when, calendars, rbcs, new_day, label, first, last):
    """The rule worked out as a list of dates."""
    h, m = _clock(res, when, new_day)
    ev = _Days(calendars, rbcs, first, last)
    days = sorted(d.isoformat() for d in ev.of(when) if first <= d <= last)
    res.caveats.extend(ev.notes)
    if not days:
        res.manual = f"its rules select no day up to {last.year}: Control-M does not order it"
        return
    res.specs.append(ScheduleSpec(cron=f"{m} {h} * * *", label=label, only_on_dates=days))
    res.caveats.append(f"its days cannot be written as a cron: they are worked out and listed in only_on_dates up to {last.isoformat()} "
                       "(convert again, or extend the list, before then)")


def _period_of_calendar(res, when):
    """A rule-based calendar with its own start / end dates keeps them as plain markers for _period."""
    for s in res.specs:
        s.start_date, s.end_date = when.start_date, when.end_date


def _period(res, when, tz):
    """StartDate / EndDate. The end date is the last day the job runs, the schedule's end_date the moment it stops: the day after."""
    for name, v in (("StartDate", when.start_date), ("EndDate", when.end_date)):
        if v and not _iso(v):
            res.caveats.append(f"{name} {v!r} is not a YYYYMMDD date: not applied; turn the schedule {'on' if name == 'StartDate' else 'off'} that day")
            res.exact = False
    out = []
    for s in res.specs:
        start, end = _iso(when.start_date) or _iso(s.start_date), _iso(when.end_date) or _iso(s.end_date)
        first_day = dt.date.fromisoformat(start) if start else None
        day_after = dt.date.fromisoformat(end) + dt.timedelta(days=1) if end else None
        if when.inactive and (first_day or day_after):
            # ActivePeriod false: it runs before StartDate and after EndDate
            if first_day:
                out.append(ScheduleSpec(**{**s.__dict__, "start_date": "", "end_date": _midnight(first_day, tz)}))
            if day_after:
                out.append(ScheduleSpec(**{**s.__dict__, "start_date": _midnight(day_after, tz), "end_date": ""}))
            continue
        s.start_date = _midnight(first_day, tz) if first_day else ""
        s.end_date = _midnight(day_after, tz) if day_after else ""
        out.append(s)
    res.specs = out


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
