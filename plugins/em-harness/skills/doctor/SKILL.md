---
name: doctor
description: Preflight for the harness. Use for "doctor", "preflight", "check my setup", "are my tools working", "why is radar empty", "is the data fresh", "check connections", or before a workflow when a source seems broken. Checks config, credentials, the store and every collector's freshness, optionally narrowed to what one skill needs.
---

# Doctor

Answers "can I trust the next brief?" in one table. The checks are code in `emh doctor`; you run it, explain failures in plain words, and propose the smallest fix.

## Steps

1. Run `emh doctor --json`, or `emh doctor --for <skill> --json` when the manager names a skill (radar, backlog-gardener, capacity-review, group-board, status-updates, implement-issues, team-weekly, one-on-one, weekly-cadence, weekly-win).
2. Present one table: check, status (ok, warn, fail, skip), detail. Lead with failures.
3. For each problem, the fix:

| check | status | fix |
| --- | --- | --- |
| config | fail | `emh config validate` lists every problem with file and key; the manager edits the file |
| credential | fail | a locked password manager or an unset variable: ask the manager to unlock or sign in, then rerun. Never ask for the secret itself, never write one into config |
| store | fail | `emh db init` (missing) or `emh db migrate` (behind) |
| collect `<source>` | warn, never collected | `emh collect <source>` |
| collect `<source>` | warn, stale | `emh collect <source>` |
| collect `<source>` | warn, partial | `emh collect <source>`; if the same units keep failing, check access to them; consumers treat them as missing |
| collect `<source>` | fail | read the error; usually credentials or a renamed unit in config |
| source | warn, not configured | expected when the manager does not use that tool; skills skip those sections |

4. Offer to run the safe fixes (`emh db migrate`, `emh collect …`). Retry a failing connection once; if it still fails, report it and stop rather than looping or working around it.
5. Optional extras: `emh capabilities` shows which tables the configured sources fill; `emh search status` checks the optional search index; `emh paths` shows where the instance home is.

## Rules

- A critical source that fails (the tracker, for most skills) is reported immediately; do not continue a dependent workflow as if it were fine.
- Never print credential values, and never read config files or the store directly; use `emh`.
- Doctor is read-only apart from the fixes the manager agrees to.
