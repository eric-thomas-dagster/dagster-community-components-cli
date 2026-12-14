"""Rewrites of four RunMyJobs units from Redwood Software's public exports (tests/fixtures/redwood_public, Apache-2.0), one folder per unit, written from each
unit's spec and prompt (examples/rewrite/redwood_public/{intro,part2}/rewrite/) following reference/rewrite-patterns/.

Boundaries: each unit is its own job. The RunMyJobs built-in System_Sleep, which three of the scripts submit, is the work of each unit, so each unit has its own
sleep step rather than one shared asset (the sleeps are not the same data product). Queue System, used by three units, is one pool `system`."""
