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
* Variables with no run-time equivalent (%%AVG_TIME, %%COMPSTAT, other functions) are reported; in a shell command they
  become a loud `CTM-CAVEAT` failure.
"""

import re

SYSTEM = {
    "ODATE": "{ds:%y%m%d}", "$ODATE": "{ds_nodash}", "OYEAR": "{ds:%y}", "$OYEAR": "{ds:%Y}", "OMONTH": "{ds:%m}",
    "ODAY": "{ds:%d}", "OWDAY": "{ds:%w}", "OJULDAY": "{ds:%j}",
    # current-date variables: the same tick date in Dagster (Control-M: the date the job actually runs)
    "DATE": "{ts:%y%m%d}", "$DATE": "{ts:%Y%m%d}", "YEAR": "{ts:%y}", "$YEAR": "{ts:%Y}", "MONTH": "{ts:%m}",
    "DAY": "{ts:%d}", "WDAY": "{ts:%w}", "TIME": "{ts:%H%M%S}", "JULDAY": "{ts:%j}", "MONNAM": "{ts:%b}",
    "RDATE": "{ts:%y%m%d}", "$RDATE": "{ts:%Y%m%d}",
    "ORDERID": "{run_id}",
    "RUNCOUNT": "{try_number}", "RERUN_OCCUR": "{retry_number}", "TOTAL_RERUN_OCCUR": "{retry_number}",
}
COUNTERS = {"RUNCOUNT", "RERUN_OCCUR", "TOTAL_RERUN_OCCUR"}
CURRENT_DATE_VARS = {"DATE", "$DATE", "YEAR", "$YEAR", "MONTH", "DAY", "WDAY", "TIME", "JULDAY", "MONNAM", "RDATE", "$RDATE"}
NO_EQUIVALENT = {"SUBSTR", "COMPSTAT", "DATACENTER", "AVG_TIME", "SD_TIME", "NODEID", "CYCLIC", "OWNER",
                 "BLANK", "TIMEZONE", "GROUP_ORDID", "NEXT", "PREV", "$NEXT", "$PREV", "CALCDATE"}

VAR_RE = re.compile(r"%%(\\\\[A-Za-z0-9_#@$]+\\[A-Za-z0-9_#@$]+|\\[A-Za-z0-9_#@$]+|\$?[A-Za-z_][A-Za-z0-9_#@]*)")
SUBSTR_RE = re.compile(r"%%SUBSTR\s+(%%\$?[A-Za-z_][A-Za-z0-9_#@]*|[^\s%]+)\s+(\d+)\s+(\d+)", re.I)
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


DOT = "\x01"                            # the concatenation dot of `%%A.txt`, kept apart until the variables are filled in


def _join_dots(s):
    """`%%A.txt`: the dot after a variable name only joins it to the text; `%%A..txt` keeps one dot; `%%.` is nothing."""
    s = s.replace("%%.", DOT)
    return VAR_RE.sub(lambda m: m.group(0) + (DOT if s[m.end():m.end() + 1] == "." else ""), s).replace(DOT + ".", DOT)


def _fill(s, job):
    for _ in range(10):                       # user variables may refer to each other
        s2 = VAR_RE.sub(lambda m: _join_dots(str(job.variables[m.group(1)])) if m.group(1) in job.variables else m.group(0), s)
        if s2 == s:
            break
        s = s2
    return s


def expand_user(text, job):
    """Fill in the variables the job (or its folders) defines, for names such as conditions."""
    s = str(text or "")
    if "%%" not in s:
        return s
    s = _fill(_join_dots(s), job)
    return s.replace(DOT, "%%." if "%%" in s else "")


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
    s = _join_dots(s)
    s = _fill(s, job)
    s = CALC_RE.sub(calc, s)              # a user variable may hold a date expression

    def substr(mt):
        """%%SUBSTR <value> <start> <length>: cut fixed text now; for a date, pick the parts of its format."""
        value, start, size = VAR_RE.sub(system, mt.group(1)), int(mt.group(2)) - 1, int(mt.group(3))
        if not re.search(r"%%|\{", value) and start >= 0:
            return value[start:start + size]
        tok = re.match(r"^\{(ds_nodash|ds|ts)(?::([^}]*))?\}$", value)
        parts = re.findall(r"%.", {"ds_nodash": "%Y%m%d"}.get(tok.group(1), tok.group(2) or "")) if tok else []
        width, cells = {"%Y": 4, "%j": 3, "%w": 1}, []
        for p in parts:
            cells += [("%y", 2), ("%y", 1)] if p == "%y" else [(p, i) for i in range(width.get(p, 2), 0, -1)]
        cut, out = cells[start:start + size], ""
        while cut:                                   # whole parts only; the last two digits of a year are %y
            p, left = cut[0]
            whole = width.get(p, 2)
            if left == whole and len(cut) >= whole:
                out, cut = out + p, cut[whole:]
            elif p == "%Y" and left == 2 and len(cut) >= 2:
                out, cut = out + "%y", cut[2:]
            else:
                out = ""
                break
        if out:
            r.template = True
            return "{" + ("ts" if tok.group(1) == "ts" else "ds") + ":" + out + "}"
        return "%%SUBSTR"                            # the pass over the variables reports it

    def system(mt):
        name = mt.group(1)
        upper = name.upper()
        if upper in ("JOBNAME", "$JOBNAME"):
            return job.name
        if upper in ("APPLIC", "APPL"):
            return job.application
        if upper in ("GROUP", "APPLGROUP", "SUBAPPLIC"):
            return job.sub_application
        if upper in ("SCHEDTAB", "SCHEDTABLE", "FOLDER"):
            return job.folder
        if upper == "NODEID" and job.host:
            return job.host
        if upper == "OWNER" and job.run_as:
            return job.run_as
        if upper == "DATACENTER" and getattr(job, "server", ""):
            return job.server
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

    s = SUBSTR_RE.sub(substr, s)
    r.text = VAR_RE.sub(system, s).replace(DOT, "")
    return r
