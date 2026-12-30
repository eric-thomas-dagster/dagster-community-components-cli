# Reading a Control-M export

How to read the two export formats as text, to write the spec. Never run anything from the export. XML attribute names are as documented for `exportdeffolder`; check them against the user's files.

## Contents

- [Automation API JSON](#automation-api-json)
- [Shared folders (ReferencePath)](#shared-folders-referencepath)
- [XML DEFTABLE](#xml-deftable)
- [Calendars (DEFCAL and Calendar objects)](#calendars-defcal-and-calendar-objects)
- [Inventory commands](#inventory-commands)
- [Reading a live Control-M](#reading-a-live-control-m)

## Automation API JSON

From `ctm deploy jobs::get` or a jobs-as-code repository. The top level is a dict of objects keyed by name:

```json
{
  "Defaults": {"ControlmServer": "ctm-prod", "Host": "agent-01", "RunAs": "finops", "Application": "FINANCE",
               "TimeZone": "EST", "Variables": [{"DATA_ROOT": "/data/fin"}],
               "Job": {"If": {"Type": "If", "CompletionStatus": "NOTOK", "MailOps": {"Type": "Mail", "To": "oncall@example.com"}}}},
  "WAREHOUSE_DB": {"Type": "ConnectionProfile:Database:PostgreSQL", "Host": "dwh.example.com", "Port": "5432", "User": "etl", "DatabaseName": "dwh"},
  "FIN_EOD": {
    "Type": "Folder", "SubApplication": "EOD", "When": {...},
    "LoadGL": {"Type": "Job:Command", "Command": "...", "RerunLimit": {"Times": "2", "Units": "Minutes", "Every": "5"},
               "GLSlots": {"Type": "Resource:Semaphore", "Quantity": "1"}},
    "INTRADAY": {"Type": "SubFolder", "PollPrices": {"Type": "Job:Command", ...}},
    "Flow": {"Type": "Flow", "Sequence": ["WaitForGLExtract", "LoadGL", "AggregateDaily"]}
  }
}
```

Reading rules:

- **Objects by `Type`.** `Folder`, `SimpleFolder` (top level), `SubFolder` (nested), `Job:<type>`, `ConnectionProfile:<kind>`, `Calendar:<kind>`, `Resource:*`, `Flow`, `If`, `Notify:*`, `WaitForEvents`, `AddEvents`, `DeleteEvents`. A key inside a job whose value has a `Type` is an attached object (a resource, an `If`, an event list); its key name is just a label (`GLSlots`, `IfWarn`), except for resources, whose key is the resource name.
- **Defaults merge.** `Defaults` keys apply to every folder and job unless they set their own; `Defaults.Job` applies to every job (including its `If` actions); `Defaults.Job:<type>` to every job of that type; `Defaults.Variables` and folder `Variables` are visible to every job below.
- **Inheritance.** A job inherits Host, RunAs, Application, SubApplication, ControlmServer, TimeZone, When and resources from its sub-folder, then folder, then Defaults.
- **Escapes.** `Script` text in `Job:EmbeddedScript` uses `\n` for newlines (sometimes `\\n` in exported files): restore real lines.
- **Strings everywhere.** Numbers and times are strings (`"0800"`, `"2"`, `"1KB"`); booleans may be `true` or `"Y"`.
- **Events.** `{"Event": "NAME", "OrderDate": "ODAT"}` (default ODAT); `"OR"`, `"AND"`, `"("`, `")"` entries in the list are operators.
- **If actions.** An `If` has `CompletionStatus` (`OK`, `NOTOK`, an exit code, `ANY`, `Even`, `Odd`, `>3`), and one or more action objects: `Mail`, `Action:SetToOK`, `Action:SetToNotOK`, `Action:Rerun`, `Run` / `Action:Run`, `Event:Add`, `Event:Delete`, `Action:Set`, `Action:Notify`. `If:Output` has `Code` (a pattern). Newer files spell the same things `If:CompletionStatus` and `Action:Mail`.

## Shared folders (ReferencePath)

```json
"REPORTS": {"Type": "Folder", "OrderMethod": "Manual", "Variables": [{"outdir": "/data/reports"}],
  "SALES": {"Type": "SubFolder", "ReferencePath": "REPORT_TEMPLATE", "Variables": [{"repname": "sales"}]},
  "STOCK": {"Type": "SubFolder", "ReferencePath": "REPORT_TEMPLATE", "Variables": [{"repname": "stock"}]}},
"REPORT_TEMPLATE": {"Type": "Folder", "Build": {"Type": "Job:Command", "Command": "report.sh %%repname %%outdir"}}
```

`ReferencePath` names a folder whose jobs the sub-folder runs. Here `REPORTS` has two jobs, `SALES/Build` (`report.sh sales /data/reports`) and `STOCK/Build` (`report.sh stock /data/reports`).

- Copy the referenced folder's jobs, `Flow`, conditions, `If` actions and resources into each sub-folder, then convert the copies like any other job: assets `reports_sales__build` and `reports_stock__build`, each with its own deps and events.
- Variables, innermost first: the job's, the sub-folder's, the parent folder's, then the referenced folder's own as defaults. Substitute per copy: a value such as `%%repname` differs in each.
- What the sub-folder itself sets (`eventsToAdd`, `eventsToWaitFor`, `When`, `RunAs`, `Host`) belongs to that sub-folder only. Its waits go on the first jobs of its copy, its adds on the last ones.
- A condition name that holds a variable (`%%repname._DONE`) is a different condition in each copy. One with a fixed name is shared: every copy adds the same one, so check who waits for it.
- A referenced folder that is only a template gets no assets and no schedule: header line `<TEMPLATE>: used by <folders> through ReferencePath`. When it is also ordered by itself (`OrderMethod` is not `Manual` and it has a `When`), ask before you leave it out.
- A referenced folder may itself hold sub-folders with a `ReferencePath`: expand those first.
- `ReferencePath` pointing at a folder that is not in the files: finding; the sub-folder's jobs are unknown.

`OrderMethod` absent means Automatic: the folder is ordered on the days in its `When`. `Manual` ignores `When`.

## XML DEFTABLE

From `exportdeffolder` or the Planning domain. Structure:

```xml
<DEFTABLE>
  <FOLDER DATACENTER="ctm-prod" FOLDER_NAME="OPS_DAILY" FOLDER_ORDER_METHOD="SYSTEM">   <!-- or SMART_FOLDER / TABLE -->
    <JOB JOBNAME="ops_load" TASKTYPE="Job" MEMLIB="/opt/ops/bin" MEMNAME="load_feed.sh" NODEID="ops-agent" RUN_AS="opsbatch"
         APPLICATION="OPS" SUB_APPLICATION="DAILY" TIMEFROM="0100" WEEKDAYS="1,2,3,4,5" MAXRERUN="3" ...>
      <VARIABLE NAME="%%PARM1" VALUE="%%$ODATE" />
      <INCOND NAME="feed_ready" ODATE="ODAT" AND_OR="A" />
      <OUTCOND NAME="load_done" ODATE="ODAT" SIGN="+" />
      <QUANTITATIVE NAME="DB_CONN" QUANT="2" />
      <CONTROL NAME="ops_index_lock" TYPE="E" />
      <ON STMT="*" CODE="NOTOK"><DOMAIL DEST="ops@example.com" SUBJECT="..." /></ON>
      <SHOUT WHEN="LATETIME" TIME="0800" DEST="ECS" MESSAGE="..." />
    </JOB>
    <SUB_FOLDER ...> ... </SUB_FOLDER>
  </FOLDER>
</DEFTABLE>
```

| Attribute / child | Meaning | JSON equivalent |
|---|---|---|
| `TASKTYPE` `Command` (+ `CMDLINE`), `Job` (+ `MEMLIB` / `MEMNAME`), `Dummy`, `Embedded Script` | job type | `Job:Command`, `Job:Script`, `Job:Dummy`, `Job:EmbeddedScript` |
| `APPL_TYPE` other than `OS` (SAP, Informatica, ...) | a plug-in job | `Job:SAP:*`, `Job:...` |
| `CMDLINE` starting with `ctmfw` | a file watcher | `Job:FileWatcher:*` |
| `NODEID` (older: `HOST`), `RUN_AS` | host, Run-As | `Host`, `RunAs` |
| `TIMEFROM`, `TIMETO` | time window; on a folder: for every job without its own | `FromTime`, `ToTime` |
| `DAYS`, `WEEKDAYS` (0-6, 0 = Sunday), `DAYSCAL`, `WEEKSCAL`, `DAYS_AND_OR`, `JAN` .. `DEC` (`1` = active), `DATE`, `ACTIVE_FROM`, `ACTIVE_TILL`, `CONFCAL` + `SHIFT` + `SHIFTNUM` | When | `MonthDays`, `WeekDays`, `MonthDaysCalendar`, `WeekDaysCalendar`, `DaysRelation`, `Months`, `SpecificDates`, `StartDate`, `EndDate`, `ConfirmationCalendars` (`Calendar`, `ExceptionPolicy`, `ShiftBy`) |
| `RULE_BASED_CALENDARS NAME` (`*` = all of the parent's), `RULE_BASED_CALENDAR` (the definition, in the folder), `RULE_BASED_CALENDAR_RELATIONSHIP` | rule-based calendars | `RuleBasedCalendars` |
| `CONFIRM="1"` | needs confirmation | `Confirm: true` |
| `CYCLIC="1"`, `INTERVAL` (`010M`), `CYCLIC_TYPE`, `CYCLIC_TIMES_SEQUENCE` | cyclic | `Rerun` / `RerunIntervals` / `RerunSpecificTimes` |
| `MAXRERUN` (non-cyclic) | the most automatic reruns; nothing reruns without a rerun action | `RerunLimit.Times` |
| `FOLDER_ORDER_METHOD` `SYSTEM` (ordered at New Day) or empty (manual) | ordering | `OrderMethod` |
| `VARIABLE NAME VALUE` | AutoEdit variables (`%%PARMn` for script arguments) | `Variables` |
| `INCOND NAME ODATE AND_OR` | in-condition (`A` and / `O` or) | `WaitForEvents` |
| `OUTCOND NAME ODATE SIGN` | `+` add / `-` delete | `AddEvents` / `DeleteEvents` |
| `QUANTITATIVE NAME QUANT` | quantitative resource | `Resource:Semaphore` |
| `CONTROL NAME TYPE` | control resource (`E` exclusive, `S` shared) | `Resource:Mutex` |
| `ON STMT CODE` (`OK`, `NOTOK`, `COMPSTAT=n`, a pattern) + `DOMAIL`, `DOACTION ACTION="OK"\|"NOTOK"\|"RERUN"`, `DOCOND`, `DOFORCEJOB`, `DOSHOUT`, `DOAUTOEDIT` | On-Do actions | `If` / `If:Output` |
| `DOMAIL DEST`, `CC_DEST` (or `CC`), `SUBJECT`, `MESSAGE`, `ATTACH_SYSOUT` | mail fields | `To`, `CC`, `Subject`, `Message`, `AttachOutput` |
| `ADJUST_COND="Y"` | a wait for a job that is not ordered that day is dropped, so the waiter still runs: with a waiter ordered on more days than its upstream, ask, and declare it (the rule waits for the upstream) | - |
| `MAXWAIT` | days a job stays active after its order day | `DaysKeepActive` |
| `SHIFT`, `SHIFTNUM` without a `CONFCAL` | exports write them on every job (`IGNOREJOB`, `+00`): no effect | - |
| `AUTOARCH`, `SYSDB`, `MAXDAYS`, `MAXRUNS` | output archive settings: no counterpart, header line | - |
| `CALENDAR` on a folder or job | a calendar name: treat it like `DAYSCAL`, and as a finding when the calendar is not in the files | - |
| `SHOUT WHEN="LATETIME" TIME`, `WHEN="OK"\|"NOTOK"` | notifications | `Notify:*` |

### Spellings that differ between files

Real exports come from many versions and tools. Read these as the same thing, and list any other spelling as a finding:

| Meaning | Spellings |
|---|---|
| yes / no attributes (`CYCLIC`, `CONFIRM`, `CRITICAL`) | `1` / `0`, `Y` / `N` |
| AND / OR | `A` / `O`, `AND` / `OR` |
| variables | `VARIABLE`, `AUTOEDIT`, `AUTOEDIT2`; `%%NAME` |
| ended OK in `ON CODE` | `OK`, `ENDEDOK`, `0`, `COMPSTAT=0` |
| exit code n in `ON CODE` | `COMPSTAT=n`, `n`; also comparisons (`COMPSTAT>4`) |
| ended NOTOK in `DOACTION` | `NOTOK`, `SETERROR` (no effect on a job that already failed) |
| interval | `00015M`, `00002H`, `00001D`, `00:05` (HH:MM) |
| interval type (`CYCLIC_TYPE`) | `C`, `Interval`; `S` / `IntervalSequence` |
| interval counted from (`IND_CYCLIC`) | `S` / `START`, `E` / `END` |
| quantitative resource | `QUANTITATIVE NAME QUANT`, `RESOURCE NAME QUANTITY` |
| `WEEKDAYS="ALL"` | every day |
| `OUTCOND SIGN` | `+` / `ADD`, `-` / `DEL` |
| end of the time window | `TIMETO`, `TIMEUNTIL` |
| variable as one attribute | `NAME="%%A" VALUE="b"`, `AUTOEDIT EXP="%%A=b"` |
| On-Do action | `DOACTION ACTION="X"`, `DO ACTION="X"` |
| who orders the folder | `FOLDER_ORDER_METHOD`, `TABLE_USERDAILY`: `SYSTEM` or a user daily's name (ask when that user daily runs); empty = manual |
| run-time shout | `SHOUT WHEN="EXECTIME" TIME=">180"`: running longer than 180 minutes |

### Plug-in jobs in XML

Plug-in jobs keep their fields in variables. Read the prefix:

| `APPL_TYPE` | Variables | Convert as |
|---|---|---|
| `FILE_TRANS` | `%%FTP-LHOST` / `%%FTP-RHOST` (the two hosts), `%%FTP-ACCOUNT` (connection profile), `%%FTP-LPATH1`, `%%FTP-RPATH1`, `%%FTP-UPLOAD1` (`1` = local to remote, `0` = remote to local), `%%FTP-TYPE1` (`I` binary, `A` text), then `...2` for the next pair | `Job:FileTransfer` |
| `DATABASE` | `%%DB-ACCOUNT` (connection profile), `%%DB-EXEC_TYPE`, the query, or the script (`%%DB-SCRPT_NAME`, with `%%DB-SCRPT_PARMS-P001-VARIABLE` / `-VALUE` pairs), or the procedure (`%%DB-STP_*`) | `Job:Database:*` |
| `FileWatch` | `%%FileWatch-*`: path, mode, interval, time limit | `Job:FileWatcher:*` |

Text split over several numbered variables is one text: join the pieces in order. Some exports write the length before the text (`0021Backup has completed`): drop the number. List any `%%<PREFIX>-` name you do not recognize as a finding.

`TASKTYPE="Job"` can carry both `MEMLIB` / `MEMNAME` and a `CMDLINE`: Control-M runs the script file for `Job` and the command line for `Command`. When both are there and differ (arguments only in `CMDLINE`), that is a finding: ask which one runs.

## Calendars (DEFCAL and Calendar objects)

DEFCAL XML (the calendars export):

```xml
<DEFCAL><CALENDAR NAME="FIN_HOLIDAYS" TYPE="Regular">
  <YEAR NAME="2026" DAYS="YNNNNNN..." DESCRIPTION="..." />
</CALENDAR></DEFCAL>
```

`DAYS` is one character per day of the year from 1 January (`Y` = a day of the calendar, `N` = not): position 1 is Jan 1, position 32 is Feb 1. Turn it into ISO dates for `only_on_dates` / `holidays` (count carefully; leap years have 366 positions). JSON: `"Type": "Calendar:Regular"` with `IncludedDates: ["20260101", ...]`, or `"Type": "Calendar:RuleBased"` with its own `When`.

A named calendar a job uses but the files do not contain is a finding: ask for the DEFCAL export, never guess dates.

## Inventory commands

```bash
python -c "import json,sys; d=json.load(open(sys.argv[1], encoding='utf-8')); [print(k, v.get('Type')) for k, v in d.items() if isinstance(v, dict)]" export.json
grep -o '"Type": *"Job:[^"]*"' export.json | sort | uniq -c                    # job types (JSON)
grep -o 'TASKTYPE="[^"]*"' deftable.xml | sort | uniq -c                         # job types (XML)
grep -o 'APPL_TYPE="[^"]*"' deftable.xml | sort | uniq -c                        # plug-ins (XML)
grep -o '"Event": *"[^"]*"' export.json | sort | uniq -c                         # conditions (JSON)
grep -o -E '<(INCOND|OUTCOND) NAME="[^"]*"' deftable.xml | sort | uniq -c       # conditions (XML)
grep -o -E '%%[$\\]?[A-Za-z_][A-Za-z0-9_]*' export.json deftable.xml | sort | uniq -c   # variables
```

For each condition, list adders and waiters across all files; a condition with waiters and no adder is external.

## Reading a live Control-M

If the user has the Automation API and wants it used, use **read calls only**: `ctm deploy jobs::get -s "ctm=<server>&folder=<name>"` (definitions as JSON), `ctm run resources::get` (resource maximums), `ctm deploy connectionprofiles:<kind>::get` (profile names and types; ignore any secret field), `ctm config server:...::get`. Never call anything that orders, runs, reruns, holds, frees, kills, sets to OK, deletes or deploys. The credentials are the user's own environment; never write them into the project.
