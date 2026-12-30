"""Normalized Control-M model shared by both extractors (Automation API JSON and DEFTABLE XML).

Everything the converter reads is here; nothing downstream looks at the raw export again except to
copy it into asset metadata (`Job.raw`).
"""

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class When:
    """Scheduling criteria of a job or folder ("When" in JSON; DAYS/WEEKDAYS/... attributes in XML)."""

    week_days: list = field(default_factory=list)     # "MON".."SUN", "ALL", "NONE", or rule forms ("+MON", "DMONW2")
    month_days: list = field(default_factory=list)    # "1".."31", "ALL", "NONE", "L1", "+2", "-3", ">4", "<5", "D6", "D6PA"
    months: list = field(default_factory=list)        # "JAN".."DEC", "ALL", "NONE"
    days_relation: str = ""                           # "AND" | "OR" ("" = not set)
    month_days_calendar: str = ""
    week_days_calendar: str = ""
    confirmation_calendar: str = ""
    confirmation_policy: str = ""                     # ExceptionPolicy / SHIFT
    specific_dates: list = field(default_factory=list)  # "MM/DD"
    schedule: str = ""                                # "Everyday" | "Never" | ""
    start_date: str = ""                              # YYYYMMDD
    end_date: str = ""
    rbc_included: list = field(default_factory=list)  # rule-based calendar names ("USE PARENT" allowed)
    rbc_excluded: list = field(default_factory=list)
    rbc_relation: str = ""                            # "AND" | "OR": how rule-based calendars combine with the job's own days ("" = OR)
    inactive: bool = False                            # ActivePeriod false: start_date..end_date is the period the job does NOT run
    from_time: str = ""                               # HHMM
    to_time: str = ""                                 # HHMM or ">"

    def is_empty(self) -> bool:
        return not any([self.week_days, self.month_days, self.months, self.month_days_calendar, self.week_days_calendar,
                        self.specific_dates, self.schedule, self.rbc_included, self.start_date, self.end_date])


@dataclass
class Condition:
    name: str
    date: str = "ODAT"        # ODAT | PREV | NEXT | **** / $$$$ / AnyDate | MMDD
    op: str = "AND"           # relationship to the previous condition in the list (AND / OR)
    group: int = 0            # parenthesis group index for JSON "(" ... ")" lists


@dataclass
class Action:
    kind: str                 # mail | set_ok | set_notok | rerun | run | set_var | add_cond | del_cond | notify | output | stop_cyclic | capture | other
    fields: dict = field(default_factory=dict)


@dataclass
class OnStatement:
    """An If / ON block: when the job ends with `status` (or its output matches `output`), do `actions`."""

    status: str = ""          # OK | NOTOK | ANY | an exit code like "4" | ">=4"
    output: str = ""          # If:Output pattern (ON STMT with CODE pattern in XML)
    reruns: str = ""          # If:NumberOfReruns condition
    actions: list = field(default_factory=list)
    raw_type: str = "If"


@dataclass
class Job:
    name: str
    folder: str               # top-level folder name
    path: list                # folder path including sub-folders, e.g. ["FIN", "LOAD"]
    type: str                 # normalized: command | script | embedded | dummy | filewatcher_create | filewatcher_delete |
                              # sql_script | stored_procedure | embedded_query | file_transfer | spark | hdfs | plugin
    raw_type: str = ""        # e.g. "Job:Command", "Job:Hadoop:Spark:Python", TASKTYPE / APPL_TYPE in XML
    fields: dict = field(default_factory=dict)   # type-specific fields (Command, FileName, Path, SQLScript, ...)
    host: str = ""
    run_as: str = ""
    application: str = ""
    sub_application: str = ""
    description: str = ""
    variables: dict = field(default_factory=dict)  # NAME (no %%) -> value, job + inherited
    when: When = field(default_factory=When)
    timezone: str = ""
    wait_for: list = field(default_factory=list)   # [Condition]
    add_events: list = field(default_factory=list)  # [Condition] added on OK (OUTCOND + / AddEvents)
    delete_events: list = field(default_factory=list)
    pools: list = field(default_factory=list)       # [(name, quantity)]
    locks: list = field(default_factory=list)       # [(name, "Exclusive" | "Shared")]
    cyclic: Optional[dict] = None                   # {every, units, from, times} | {intervals: [...]} | {at: [...]}
    rerun_limit: Optional[dict] = None              # {times, every, units}
    confirm: bool = False
    critical: bool = False
    priority: str = ""
    run_as_dummy: bool = False
    on: list = field(default_factory=list)          # [OnStatement]
    notify: list = field(default_factory=list)      # [{"type": "ExecutionTime", ...}]
    server: str = ""                                # the folder's Control-M server (%%DATACENTER)
    order_method: str = ""                          # inherited from the folder: Automatic | Manual
    flow_after: list = field(default_factory=list)  # job names this job follows in a Flow (same folder unless "F:J")
    flow_up: list = field(default_factory=list, repr=False, compare=False)   # the same, resolved to the Job objects
    key_: str = ""                                  # set when folder/name is not unique (same name in two sub-folders)
    source: str = ""                                # "json" | "xml"
    raw: Any = None

    @property
    def key(self) -> str:
        return self.key_ or f"{self.folder}/{self.name}"


@dataclass
class Folder:
    name: str
    kind: str = "Folder"      # Folder | SimpleFolder | SMART_FOLDER | FOLDER | TABLE
    order_method: str = ""    # Automatic | Manual
    server: str = ""
    application: str = ""
    sub_application: str = ""
    description: str = ""
    when: When = field(default_factory=When)
    rbcs: dict = field(default_factory=dict)        # name -> When (folder-level rule-based calendars)
    sub_folders: list = field(default_factory=list)  # paths ["F", "SUB"] for the report
    on: list = field(default_factory=list)           # [OnStatement] on the folder's own end
    notify: list = field(default_factory=list)       # [{"type": ...}] on the folder's own end


@dataclass
class ConnectionProfile:
    name: str
    type: str                 # e.g. ConnectionProfile:FileTransfer:SFTP / ConnectionProfile:Database:PostgreSQL
    fields: dict = field(default_factory=dict)       # never holds secrets in the generated project: passwords are dropped


@dataclass
class Calendar:
    name: str
    type: str = "Regular"     # Regular | Periodic | RuleBased
    dates: list = field(default_factory=list)        # ISO YYYY-MM-DD (Regular)
    when: Optional[When] = None                      # RuleBased


@dataclass
class Model:
    folders: dict = field(default_factory=dict)      # name -> Folder
    jobs: list = field(default_factory=list)         # [Job] in export order
    profiles: dict = field(default_factory=dict)     # name -> ConnectionProfile
    calendars: dict = field(default_factory=dict)    # name -> Calendar (named + global rule-based)
    warnings: list = field(default_factory=list)
    sources: list = field(default_factory=list)      # input file names
    referenced: dict = field(default_factory=dict)   # template folder -> the sub-folders that name it (ReferencePath)

    def job(self, folder: str, name: str):
        for j in self.jobs:
            if j.folder == folder and j.name == name:
                return j
        return None
