"""Control-M days -> cron + calendar_condition."""

from controlm_to_dagster.model import Calendar, When
from controlm_to_dagster.schedule import specs_for


def _crons(w, calendars=None, rbcs=None):
    r = specs_for(w, calendars=calendars or {}, rbcs=rbcs or {})
    return [(s.cron, s.calendar_condition) for s in r.specs], r


def test_weekdays_and_time():
    assert _crons(When(week_days=["MON", "WED"], from_time="0730"))[0] == [("30 7 * * 1,3", "")]


def test_month_days_last_day_and_first_working_day():
    crons, _ = _crons(When(month_days=["1", "15", "L1"], from_time="0600"))
    assert crons == [("0 6 1,15 * *", ""), ("0 6 22-31 * *", "day_of_month:-1")]
    crons, r = _crons(When(month_days=["D1"]))
    assert crons == [("0 0 1-7 * *", "first_business_day")]


def test_and_or_relations():
    assert _crons(When(week_days=["MON", "TUE", "WED", "THU", "FRI"], month_days=["ALL"], days_relation="AND"))[0] == [("0 0 * * 1,2,3,4,5", "")]
    assert _crons(When(week_days=["MON"], month_days=["ALL"], days_relation="OR"))[0] == [("0 0 * * *", "")]
    assert _crons(When(week_days=["MON", "TUE", "WED", "THU", "FRI"], month_days=["10"], days_relation="AND"))[0] == [("0 0 10 * *", "business_day")]
    assert _crons(When(week_days=["SAT"], month_days=["1"], days_relation="OR"))[0] == [("0 0 1 * 6", "")]
    crons, r = _crons(When(week_days=["SAT"], month_days=["1", "2", "3"], days_relation="AND"))
    assert crons == [("0 0 1,2,3 * *", "")] and r.gate_weekdays == [6]


def test_named_calendar_runs_only_on_its_dates():
    cal = Calendar(name="WORK", dates=["2026-01-02", "2026-01-05"])
    crons, r = _crons(When(month_days_calendar="WORK", from_time="2300"), calendars={"WORK": cal})
    assert crons == [("0 23 * * *", "")] and r.specs[0].only_on_dates == cal.dates   # cron_schedule only_on_dates (0.10.232)
    crons, r = _crons(When(month_days_calendar="MISSING"))
    assert not r.exact and any("not supplied" in c for c in r.caveats)


def test_rule_based_calendars_never_and_unknown_rules():
    rbcs = {"EOM": When(month_days=["L1"])}
    crons, _ = _crons(When(rbc_included=["EOM"], from_time="2000"), rbcs=rbcs)
    assert crons == [("0 20 22-31 * *", "day_of_month:-1")]
    _, r = _crons(When(schedule="Never"))
    assert r.manual and not r.specs
    _, r = _crons(When(month_days=["-3"]))
    # every day of the month except the 3rd: no cron says that, so the dates are written out
    assert [x.cron for x in r.specs] == ["0 0 * * *"] and "2027-01-02" in r.specs[0].only_on_dates and "2027-01-03" not in r.specs[0].only_on_dates
    crons, _ = _crons(When(specific_dates=["03/31", "06/30"], from_time="0100"))
    assert crons == [("0 1 31 3 *", ""), ("0 1 30 6 *", "")]
