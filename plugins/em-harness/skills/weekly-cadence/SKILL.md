---
name: weekly-cadence
description: Facilitation briefs for the team's recurring meetings (weekly kickoff, per-group sync, end-of-week wrap-up), pre-filled from the store so meeting time goes to decisions, plus post-meeting capture of decisions, risks, kudos and action items. Use for "weekly kickoff", "kickoff brief", "group sync", "team sync", "wrap-up", "run my Monday/Wednesday/Friday meeting", "prep for the sync", or "capture the meeting outcomes".
---

# Weekly cadence

Three briefs and one capture step. The briefs only read; the capture writes notes and
delegations after the manager approves the list.

## Arguments

`weekly-cadence <kickoff|sync|wrapup> [--group NAME] [--capture] [--post]`

No mode: list the three (with the times in `emh config get cadence.rituals`) and the
`--capture` / `--post` hints, then stop. `sync` needs a group; `emh config get groups`
lists them when the manager does not say which.

## Preflight

```
emh doctor --for weekly-cadence
```

A failing check stops the brief. For a stale or partial collector, say which section is
affected at the top of the brief.

## Build the brief

```
emh context ritual --mode kickoff|sync|wrapup [--group NAME] --format json
```

Notes appear in the context but are never consumed here. Every list of dependencies,
slips and new asks is a candidate for the room to confirm, never a fact. A section the
context marks unavailable is shown as unavailable with its reason. When the context
carries `principles`, apply each one to your judgment calls and name any item that
breaks one, citing the principle's id.

### Kickoff (whole team)

1. **Last week: shipped / still open** — `kickoff.last_week`: shipped changes and items
   (who, what, type), still-open items and changes by age. Prompt: "read aloud, no discussion".
2. **Per group** — for each of `kickoff.groups`: heading with group, primary and secondary
   owner and goal status; committed work (item, owner, state, a slip flag with its age from
   `could_slip`); work in flight; a blank external-dependency checklist.
3. **Cross-group dependencies** — table `Who needs it | From whom | What | By when | Scheduled?`
   seeded from `kickoff.dependency_candidates`.
4. **Priorities** — WIP and commitment counts, unrouted commitments, the needs-priority
   queue, new asks. Prompt: "anything new displaces something".
5. **Scope status** — `kickoff.scope.items` sorted by due date, with the subset due this week.

### Sync (one group)

1. **Blockers only** — blocked items, stalled change requests, risk notes for the group.
2. **Discovery check** — `sync.discovery` notes as prompts: "What did the spec not say?"
3. **Questions** — `sync.questions`, then blank lines for product and budget asks.
4. **Bug routing** — `sync.bugs.blocks_committed` vs `sync.bugs.backlog_candidates`.

### Wrap-up (whole team)

1. **Shipped / not shipped per group** — `wrapup.groups`. Prompt: "acknowledge without defense".
2. **What slipped and why** — table `Item | Owner | Why`, with why one of dependency,
   scope grew, capacity, blocked; filled in the room.
3. **Next week's dependencies** — table `Who needs it | From whom | What | Request by`.
4. **Scope handoff** — `wrapup.next_week_scope`: owner, spec, walkthrough scheduled?
5. **Wins and kudos** — `wrapup.wins` by name.
6. **Status update nudge** — for `wrapup.status_update_nudge` projects (lead, days since the
   last update or "none yet"). Drafting the updates is the `status-updates` skill's job.

Time-box each section in the heading using the ritual's configured duration. Keep titles
short; the brief is read in five minutes.

## `--post`: agenda draft

At most 15 lines: meeting name and date, a numbered agenda with time boxes, and "Blockers
to flag before we start? Reply in the thread." Show it and stop: the manager posts it, or
asks for changes. Nothing is sent from here.

## `--capture`: after the meeting

1. Take the outcomes from the manager's words (or ask; "none" ends it). Sort each into a
   Markdown list under `## Decisions`, `## Risks`, `## Kudos`, `## Signals`, `## Context`,
   `## Action items`:
   - priority change, scope in or out, confirmed commitment → Decisions
   - slip, forward dependency, blocker ahead → Risks
   - a named win or callout → Kudos (with `@name`)
   - background, the "why" → Context
   - who will do what by when → Action items, as `- @owner: action, due <when>`
   Tag people with `@id` and include item keys (`ENG-123`).
2. Show the list and wait for approval. Apply "drop N" / "edit N ..." until the manager
   says to log it. Never write without that.
3. Check, then record:

```
emh ritual capture <kickoff|sync|wrapup> --file outcomes.md [--group NAME] --dry-run
emh ritual capture <kickoff|sync|wrapup> --file outcomes.md [--group NAME]
```

   Every line is checked first; an action item without a known owner or with an
   unreadable due date stops the capture with nothing written. Fix and rerun. The same
   list is not captured twice.
4. Confirm the counts and say the notes surface in the next radar scan and this week's report.

## Rules

- Briefs are private working documents; only the approved capture crosses into shared notes.
- No bottleneck or blame framing in anything meant for the room: people drive work.
- Never post to chat or write to the tracker from this skill.

## Arguments

$ARGUMENTS
