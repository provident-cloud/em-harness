---
name: delegate
description: Hand a specific action to a team member with a due date and track whether it was done. Use when the manager says "delegate", "assign to", "have alice do", "ask bob to", "X needs to", "I need X to", or asks "what's outstanding", "what did I delegate", "who owes me what", or wants to close or review delegations.
---

# Delegate

Track asks the manager hands to people: capture, follow up, close, and review
responsiveness. Everything goes through `emh delegate`; the store holds the state.

## Preflight

```
emh doctor --for delegate
```

A failing check stops the skill. A tracker or code-host warning only means activity
detection is thinner; say so in the status view.

## Modes

| request | mode |
| --- | --- |
| `delegate <person> <action> [--issue KEY] [--due WHEN] [--priority high\|normal\|low]` | capture |
| `delegate status [<person>] [--overdue]`, "what's outstanding" | status |
| `delegate close <id> [--outcome ...] [--note ...]` | close |
| `delegate review`, "how responsive is the team" | review |

## Capture

1. Resolve the person against the roster (`emh roster`). Ambiguous or unknown: list the
   candidates and ask; never guess.
2. If an issue is linked, check it is ready to hand over. `emh context backlog --format json`
   lists items the gardener found incomplete under `triage.needs_info`. When the issue is
   there, or the manager's description lacks a problem statement, impact, desired end state,
   system context or reproduction, show which and offer: improve the issue first, delegate
   anyway, or delegate "clarify scope on KEY" instead. Wait for the answer.
3. Record it:

```
emh delegate add <person> "<action>" [--due friday|next monday|tomorrow|eod|3d|2bd|YYYY-MM-DD] \
    [--issue KEY] [--priority high|normal|low]
```

   Without `--due` the configured default (a couple of business days) applies.
4. Optional, with approval only: a comment on the linked issue telling the person about the ask.
   Write it as a plan, never directly:

```
emh plan create --skill delegate --items items.json
```

   with one `comment` item (`target` the issue, `params.body` the ask and due date,
   `provenance.derived_from_untrusted_text: false`). Show it with `emh plan show`; the
   manager approves and runs `emh apply`.
5. Confirm with the engine's line: id, person, action, due date.

## Status

```
emh delegate due [--person ID] [--overdue] --json
```

Group as OVERDUE, DUE TODAY, ON TRACK (the engine's order). For each, show the action,
due date (days overdue or remaining) and the detected activity: none, acknowledged
(a comment), in progress (branch, change request or commit), completed (linked item in
review or done, an auto-close candidate). End with
`N open | N overdue | N due today | N on track`.

Suggest a nudge only for overdue items with no activity. Never send one; offer the
wording for the manager to send.

## Close

```
emh delegate close <id> --outcome delivered|returned|dropped|superseded [--note "..."]
```

Use `--auto` only when the linked item reached review or done. Report the response
time and lateness the engine prints.

## Review

```
emh delegate stats --days 30 --json
```

Show per person: closed count, on-time share, average response. Flag a person below the
configured on-time floor or above the response ceiling as coaching data for a private 1:1,
not as a public call-out. Undelivered asks never count as fast responses.

## Rules

- Names come from the roster. Never invent a person or an id.
- Writes to the tracker are plans only, approved by a person.
- Delegation detail is the manager's working data: do not copy it into shared posts.

## Arguments

$ARGUMENTS
