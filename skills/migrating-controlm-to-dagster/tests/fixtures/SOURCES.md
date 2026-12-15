# Where the samples come from

All three samples were written for this skill. None is a customer export and none copies a BMC file: the
public BMC samples below carry no open-source license, so they were read to confirm key names and value
forms, and the samples here use those names with invented folders, jobs, hosts and paths.

## `json/eod_finance.json` (Automation API "jobs as code")

Key names and value forms checked against BMC's public GitHub samples (read 2026-12):

- `github.com/controlm/automation-api-quickstart` (Control-M Automation API tutorials):
  `Defaults` with `Job` and `Job:<type>` sub-objects, `Folder`, `SubFolder`, `Flow` with `Sequence`,
  `Job:Command`, `Job:Script` (`FilePath`, `FileName`), `Job:FileTransfer` with
  `ConnectionProfile:FileTransfer:SFTP` / `:Local` and `FileTransfers` (`Src`, `Dest`, `TransferOption`,
  `TransferType`), `Job:Database:SQLScript` (`SQLScript`, `ConnectionProfile`, `Autocommit`,
  `OutputSQLOutput`), `Job:Hadoop:Spark:Python` (`SparkScript`, `Arguments`), `Variables` as a list of
  one-key objects, `If` with `CompletionStatus` and a `Mail` action.
- `github.com/controlm/automation-api-community-solutions`, `8-jobs-as-code/kitchensink-with-jinja2/kitchensink.json`:
  `When` (`WeekDays`, `MonthDays` rule forms, `FromTime`, `ToTime`, `RuleBasedCalendars` with
  `Calendar:RuleBased` definitions), `Rerun` (`Every`, `Units`, `From`, `Times`), `RerunLimit`,
  `Confirm`, `Resource:Semaphore` (`Quantity`), `Resource:Mutex` (`MutexType`), `WaitForEvents` /
  `AddEvents` (`Event`, `OrderDate` incl. `PreviousOrderDate`), `Job:FileWatcher:Create` (`Path`,
  `SearchInterval`, `TimeLimit`, `MinimumSize`), `Job:EmbeddedScript` (`Script`, `FileName`),
  `Action:SetToOK`, `Run` (`Folder`, `Job`), `Notify:DoesNotEnd`.

The `FIN_SAP` folder and `SAP_PRD` profile follow BMC's public `github.com/controlm/ctm-vscode-extension` snippets
(`snippets/ctm.json.job.types.code-snippets`: `Job:SAP:R3:CREATE` with `Steps` / `ProgramName` / `VariantName`,
`Job:SAP:R3:COPY` with `JobCount` / `JobCountSpecificName`, `Job:SAP:BW:ProcessChain` with `Id` / `RerunOption`;
`snippets/ctm.json.connection.profiles.code-snippets`: `ConnectionProfile:SAP` with `ApplicationServerLogon`,
`SapClient`, `User`) and `github.com/controlm/ctm-python-client` `src/aapi/job.py` (the `JobCount` values). Read 2026-12.

`Job:ApplicationIntegrator:AI BusinessObjects` stands for any application-integrator job type (the name
follows the `Job:ApplicationIntegrator:<plug-in>` pattern in the quickstart's AI examples).

## `xml/deftable_ops.xml` (DEFTABLE export)

BMC's utilities guide (docs.bmc.com) refuses automated fetches and no public DEFTABLE sample was found on
GitHub, so the element and attribute names (`DEFTABLE`, `SMART_FOLDER`, `SUB_FOLDER`, `JOB` with `JOBNAME`,
`TASKTYPE`, `CMDLINE`, `MEMLIB`, `MEMNAME`, `NODEID`, `RUN_AS`, `TIMEFROM`, `TIMETO`, `DAYS`, `WEEKDAYS`,
`DAYSCAL`, `DAYS_AND_OR`, `CONFIRM`, `CYCLIC`, `INTERVAL`, `MAXRERUN`; children `VARIABLE`, `INCOND`,
`OUTCOND` with `SIGN`, `QUANTITATIVE`, `CONTROL`, `ON` / `DOACTION` / `DOMAIL` / `DOFORCEJOB`, `SHOUT`,
`RULE_BASED_CALENDAR(S)`) follow the documented `defjob` / exportdeffolder vocabulary as commonly
seen in exports, and are **unverified against a real export**. The extractor names every attribute or
element it does not know in the report's warnings, so a real export shows at once what it missed.

## `xml/calendars.xml` (DEFCAL export)

Two regular calendars for 2026-2027 with invented US-style holidays, in the DEFCAL form
`<CALENDAR NAME><YEAR NAME DAYS="YN..."/>` (one character per day of the year, Y = included). Same caveat
as the DEFTABLE sample.

## `runnable/local_flow.json`

A small JSON export whose commands, paths, database (SQLite) and transfer profiles are local, so the
tests can run the generated project for real. `__WORK__` is replaced by a temporary directory.
