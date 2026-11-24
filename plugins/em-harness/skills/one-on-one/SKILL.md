---
name: one-on-one
description: 1:1 prep card for one engineer (throughput, earned highlights, work in flight, specific concerns with conversation openers, suggested questions, open items from the last private 1:1), or a brief sweep of the whole team with "all". Use for "1:1 prep", "one on one", "prep for alice", "what do I talk to bob about", "how is carol doing", or "team sweep".
---

# One-on-one prep

Frank, specific, for the manager's eyes only. Every concern and question cites an id,
a repository and a day count from the context; nothing is padded.

## Preflight

```
emh doctor --for one-on-one
```

If a collector is stale or failed, put that warning at the very top of the card (which
source, how old, the error) and continue. Offer `emh collect` first if the manager wants
fresh data.

## Inputs

- No argument: show `emh roster` and ask who.
- A name: resolve it to a roster id, then
  `emh context one-on-one --member <id> --format json`.
- `all`: `emh context one-on-one --member all --format json`.

## Single card

Header: `1:1 prep — <display> (<role>)`, the date, and the window (`card.throughput.window_days`).

0. **Since last 1:1** — only when `card.last_one_on_one` is present: its date and days
   ago, the open action items verbatim, the themes to revisit. When absent, omit the
   section without comment. The transcript and the rest of the private notes are never
   in the context and are never quoted.
1. **Throughput** — merged change requests (repo, number, title, date, size) and items
   done. When both are empty, say so plainly and make it the first question.
2. **Highlights** — only the ones in `card.highlights` (cross-stack work, large changes,
   fixes, high WIP). Never invent one; "steady output" is not a highlight. Omit when empty.
3. **In flight** — `card.in_flight` with state and idle days, and `card.open_changes`
   with status and age.
4. **Concerns** — each list in `card.concerns` that is non-empty, with its rows and an
   opener question that names the id, repo and day count, for example:
   - changes requested: "Review asked for changes on #N in <repo> N days ago. What's the plan?"
   - stale draft: "#N has been a draft for N days. Still alive, or close it?"
   - ancient change: "#N has been open N days. Merge, close or rebase?"
   - false WIP: "<KEY> has been in progress N days with no movement. Being worked, or blocked?"
   - stale ready: "<KEY> has waited N days to release. Deploy window, or a blocker?"
   No concerns: "No concerns — clean 1:1."
5. **Suggested questions** — 3 to 5, in the order of `card.question_seeds` (open action
   items first, then concerns, then zero throughput, high WIP, cross-stack, large change,
   or one genuine check-in when everything is clean). Each cites its data.

If `card.tracker_join_ok` is false, the tracker sections are unverified: say the member's
tracker handle may be missing from the config instead of reporting zero work.

## Sweep (`all`)

One block per member in roster order, with a status marker:

| status | marker | meaning |
| --- | --- | --- |
| `concern_no_output` | red | concerns and nothing shipped in the window |
| `concern` | amber | concerns, some output |
| `clean` | green | no concerns, some output |
| `quiet` | none | nothing shipped, no concerns: a soft check-in |

Each block: throughput (changes, repos, items done), WIP, a large-change highlight if
present, concerns on one line with ids, and "last 1:1: <date>, N open items" or "no notes".
End with a table: member, changes, items done, WIP, flags. The manager is not in the sweep.

## Rules

- Names come from the roster. Never name-match people outside it.
- An empty section is a finding to check, not proof of no work.
- This card is private. Do not post it, save it to shared notes, or feed it to the weekly
  report or radar.
- Use the team's configured vocabulary (`emh config get cadence`), e.g. its word for an iteration.

## Arguments

$ARGUMENTS
