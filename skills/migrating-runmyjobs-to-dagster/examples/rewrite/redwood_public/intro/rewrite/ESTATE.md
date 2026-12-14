# Estate: how the units relate

Facts from the extracted model, so a rewrite can choose asset boundaries across units. Lines marked *inferred* are suggestions to confirm, not facts.

## Units (13)

- `ScripingIntro_CreateChainExample` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingIntro_CreateChainFromCSVExample` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingIntro_CreateDefinitionExample` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingIntro_DuplicateDefinitionExample` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingIntro_MassUpdateDefaultParameters` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingIntro_SubmitJob` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingIntro_SubmitJobAndWait` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingIntro_SubmitJobAndWaitForChildren` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingIntro_SubmitJobAndWaitWriteStatus` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingIntro_SubmitJobStandalone` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScripingIntro_SubmitJobStandaloneInTheFuture` (process_definition): 1 call(s), converter disposition **stubbed**, schedules: none, queues: System
- `ScriptingIntro_LoopOverSAPJobsTable` (chain): 4 call(s), converter disposition **stubbed**, schedules: none, queues: none
- `ScriptingIntro_LoopOverTableParameter` (chain): 1 call(s), converter disposition **stubbed**, schedules: none, queues: none

## Chains calling chains

- none
- top-level chains (nothing in the export calls them): ScriptingIntro_LoopOverSAPJobsTable, ScriptingIntro_LoopOverTableParameter

## Shared queues

- queue `System` -> pool `system`, limit not declared: units ScripingIntro_CreateChainExample, ScripingIntro_CreateChainFromCSVExample, ScripingIntro_CreateDefinitionExample, ScripingIntro_DuplicateDefinitionExample, ScripingIntro_MassUpdateDefaultParameters, ScripingIntro_SubmitJob, ScripingIntro_SubmitJobAndWait, ScripingIntro_SubmitJobAndWaitForChildren, ScripingIntro_SubmitJobAndWaitWriteStatus, ScripingIntro_SubmitJobStandalone, ScripingIntro_SubmitJobStandaloneInTheFuture


## Shared definitions and outputs

- none

## Schedules, events

- none

## Candidate asset boundaries (inferred)

- queue System is used by ScripingIntro_CreateChainExample, ScripingIntro_CreateChainFromCSVExample, ScripingIntro_CreateDefinitionExample, ScripingIntro_DuplicateDefinitionExample, ScripingIntro_MassUpdateDefaultParameters, ScripingIntro_SubmitJob, ScripingIntro_SubmitJobAndWait, ScripingIntro_SubmitJobAndWaitForChildren, ScripingIntro_SubmitJobAndWaitWriteStatus, ScripingIntro_SubmitJobStandalone, ScripingIntro_SubmitJobStandaloneInTheFuture: one pool `system` with one limit shared by all of them (not one pool per unit) *inferred*
