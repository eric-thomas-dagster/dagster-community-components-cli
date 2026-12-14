"""Control-M AutoEdit variables (%%NAME) -> text the registry components can run.

* User variables defined on the job, its folders or the Defaults are substituted at conversion time (recursively).
* Order-date system variables become the registry's run-time `template_vars` tokens (`{ds:%y%m%d}` ...). In an
  unpartitioned project the logical date is the schedule tick (in the schedule's time zone): the ODATE of a run
  started by the schedule on the day it is ordered, but NOT for a manual run or a run that crosses midnight
  (Control-M keeps the ODATE; Dagster takes "now"). The report says so on every job that uses one.
* Global (%%\\NAME) and pool (%%\\\\POOL\\NAME) variables, and user variables nothing in the export defines, are read
  at run time from an environment variable `CTM_VAR_<NAME>`; in a shell command the reference is
  `${CTM_VAR_<NAME>:?...}`, so an unset variable fails the step loudly instead of running with an empty value.
* %%$CALCDATE %%$ODATE ±N becomes `{ds_nodash:±Nd}` (%%$DATE base: `{ts:±Nd:%Y%m%d}`); %%RUNCOUNT becomes `{try_number}` (1-based attempt of the step in the
  run) and %%RERUN_OCCUR / %%TOTAL_RERUN_OCCUR `{retry_number}` (registry >= 0.10.232). Control-M counts runs of the order,
  manual reruns included; Dagster counts attempts of the step in one run (noted on the job).
* Variables with no run-time equivalent (%%AVG_TIME, %%NODEID, other functions) are reported; in a shell command they
  become a loud `CTM-CAVEAT` failure.
"""

import re

SYSTEM = {
    "ODATE": "{ds:%y%m%d}", "$ODATE": "{ds_nodash}", "OYEAR": "{ds:%y}", "$OYEAR": "{ds:%Y}", "OMONTH": "{ds:%m}",
    "ODAY": "{ds:%d}", "OWDAY": "{ds:%w}", "OJULDAY": "{ds:%j}",
    # current-date variables: the same tick date in Dagster (Control-M: the date the job actually runs)
    "DATE": "{ts:%y%m%d}", "$DATE": "{ts:%Y%m%d}", "YEAR": "{ts:%y}", "$YEAR": "{ts:%Y}", "MONTH": "{ts:%m}",
    "DAY": "{ts:%d}", "WDAY": "{ts:%w}", "TIME": "{ts:%H%M%S}", "JULDAY": "{ts:%j}",
    "RDATE": "{ts:%y%m%d}", "$RDATE": "{ts:%Y%m%d}",
    "ORDERID": "{run_id}",
    "RUNCOUNT": "{try_number}", "RERUN_OCCUR": "{retry_number}", "TOTAL_RERUN_OCCUR": "{retry_number}",
}
COUNTERS = {"RUNCOUNT", "RERUN_OCCUR", "TOTAL_RERUN_OCCUR"}
CURRENT_DATE_VARS = {"DATE", "$DATE", "YEAR", "$YEAR", "MONTH", "DAY", "WDAY", "TIME", "JULDAY", "RDATE", "$RDATE"}
NO_EQUIVALENT = {"AVG_TIME", "SD_TIME", "NODEID", "CYCLIC", "OWNER",
                 "BLANK", "TIMEZONE", "GROUP_ORDID", "NEXT", "PREV", "$NEXT", "$PREV", "CALCDATE"}

VAR_RE = re.compile(r"%%(\\\\[A-Za-z0-9_#@$]+\\[A-Za-z0-9_#@$]+|\\[A-Za-z0-9_#@$]+|\$?[A-Za-z_][A-Za-z0-9_#@]*)")
CALC_RE = re.compile(r"%%\$CALCDATE\s+%%\$(ODATE|DATE)\s+([+-]?\d+)")


def env_name(name: str) -> str:
    return "CTM_VAR_" + re.sub(r"[^A-Za-z0-9]", "_", name.strip("\\")).upper()


class Rendered:
    def __init__(self):
        self.text = ""
        self.template = False          # uses run-time {tokens}: needs template_vars: true
        self.env = {}                  # CTM_VAR_* env vars the text reads at run time -> source variable
        self.unresolved = []           # names with no equivalent
        self.notes = []
        self.odate = False


def render(text: str, job, *, shell: bool) -> Rendered:
    r = Rendered()
    if text is None:
        r.text = ""
        return r
    s = str(text)

    def calc(mt):
        n = int(mt.group(2))
        r.template = True
        if mt.group(1) == "DATE":
            r.notes.append("%%$DATE is the run date in Control-M; here it is the schedule tick (or now)")
            return "{ts:%+dd:%%Y%%m%%d}" % n
        r.odate = True
        if n == -1:
            return "{prev_ds_nodash}"
        if n == 1:
            return "{next_ds_nodash}"
        return "{ds_nodash:%+dd}" % n

    s = CALC_RE.sub(calc, s)
    for _ in range(10):                       # user variables may refer to each other
        changed = False

        def user(mt):
            nonlocal changed
            name = mt.group(1)
            if name in job.variables:
                changed = True
                return job.variables[name]
            return mt.group(0)

        s2 = VAR_RE.sub(user, s)
        if s2 == s:
            break
        s = s2
        if not changed:
            break
    s = s.replace("%%.", "")

    def system(mt):
        name = mt.group(1)
        upper = name.upper()
        if upper in ("JOBNAME", "$JOBNAME"):
            return job.name
        if upper in ("APPLIC", "APPL"):
            return job.application
        if upper in ("GROUP", "APPLGROUP", "SUBAPPLIC"):
            return job.sub_application
        if upper in SYSTEM:
            r.template = True
            if upper in COUNTERS:
                r.notes.append(f"%%{name} counts attempts of this step in one Dagster run (retry policy); Control-M counts runs of the order, manual reruns included")
            elif upper in CURRENT_DATE_VARS:
                r.notes.append(f"%%{name} is the run date in Control-M; here it is the schedule tick (or now)")
            elif upper != "ORDERID":
                r.odate = True
            return SYSTEM[upper]
        if re.match(r"^PARM\d+$", upper):
            r.unresolved.append(f"%%{name}")
            return mt.group(0)
        if name.startswith("\\") or (upper not in NO_EQUIVALENT and upper.lstrip("$") not in NO_EQUIVALENT):
            ev = env_name(name.split("\\")[-1] if name.startswith("\\") else name)
            r.env[ev] = name
            if shell:
                return "${" + ev + ":?CTM-CAVEAT: set " + ev + " (Control-M variable %%" + name + ")}"
            r.unresolved.append(f"%%{name}")
            return mt.group(0)
        r.unresolved.append(f"%%{name}")
        return mt.group(0)

    s = VAR_RE.sub(system, s)
    r.text = s
    return r
