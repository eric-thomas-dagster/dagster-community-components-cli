# Estate: how the units relate

Facts from the extracted model, so a rewrite can choose asset boundaries across units. Lines marked *inferred* are suggestions to confirm, not facts.

## Units (9)

- `Audit_UserLastLoginTimes` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingPartTwo_ResilientProcess` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingPartTwo_ResilientProcessAutodiscover` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingPartTwo_ResilientProcessAutodiscoverWait` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingPartTwo_ResilientProcessAutodiscoverWaitKillChildren` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingPartTwo_ResilientProcessTrack` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingPartTwo_TemporaryCountedLock` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingPartTwo_TemporaryLock` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScriptingPartTwo_HandleFiles` (process_definition): 1 call(s), converter disposition **degraded**, schedules: none, queues: none

## Chains calling chains

- none
- top-level chains (nothing in the export calls them): none

## Shared queues

- queue `System` -> pool `system`, limit not declared: units Audit_UserLastLoginTimes, ScripingPartTwo_ResilientProcess, ScripingPartTwo_ResilientProcessAutodiscover, ScripingPartTwo_ResilientProcessAutodiscoverWait, ScripingPartTwo_ResilientProcessAutodiscoverWaitKillChildren, ScripingPartTwo_ResilientProcessTrack, ScripingPartTwo_TemporaryCountedLock, ScripingPartTwo_TemporaryLock


## Shared definitions and outputs

- none

## Schedules, events

- event `ScriptingPartTwo_FileEvent` is waited for by ScriptingPartTwo_HandleFiles; the export does not show what raises it

## Candidate asset boundaries (inferred)

- queue System is used by Audit_UserLastLoginTimes, ScripingPartTwo_ResilientProcess, ScripingPartTwo_ResilientProcessAutodiscover, ScripingPartTwo_ResilientProcessAutodiscoverWait, ScripingPartTwo_ResilientProcessAutodiscoverWaitKillChildren, ScripingPartTwo_ResilientProcessTrack, ScripingPartTwo_TemporaryCountedLock, ScripingPartTwo_TemporaryLock: one pool `system` with one limit shared by all of them (not one pool per unit) *inferred*
- event ScriptingPartTwo_FileEvent gates ScriptingPartTwo_HandleFiles; the export does not show what raises it *inferred*
