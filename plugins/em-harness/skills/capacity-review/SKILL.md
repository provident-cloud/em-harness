---
name: capacity-review
description: Weekly capacity review for the manager and their product partner. Use for "capacity review", "do we have room for this", "what can we take on", "commitment board", "who is overloaded", "decision queue", "pull list", "are our commitments on track". Shows group status, the project board, commitment dates, load per person, net capacity per week, decisions needed and what to pull next. Pass --groups for the group board only, --post to draft a team-channel summary.
---

# Capacity review

One page that answers: are our commitments safe, how much room do we have, and what needs a decision. Dates, must-start-by, RAG, accuracy, capacity and the decision queue are computed by `emh`; you narrate, order the conversation and word the decisions.

## Arguments

- none: the full review.
- `--groups`: only the group board and project board (use the group-board skill).
- `--post`: after the review, draft a short summary for the team channel.

## Steps

1. `emh doctor --for capacity-review`. Config or store failure: stop. A stale tracker: `emh collect tracker` once; the projects feed is checked on its own, fresh items do not mean fresh projects.
2. `emh context capacity --format json`. Any section with `available: false` is reported as unavailable with its reason and dropped; never fill it in. When the context carries `principles`, apply each one to your judgment calls and name any item that breaks one, citing the principle's id.
3. Write the review in this order:

```
# Capacity review: <date>   (prepared for the manager and product; cycle <n>, closes <date>; net capacity this week / next)
## Groups           group_board: each group, primary and secondary lead, status (rag + reason), routed commitments
## Projects         rag_board.rows: RAG, project, lead, secondary, %, first target, current target, slip, median-case landing
                    accuracy baseline: median days late over n completed projects; single-threaded projects
## Commitments      commitments: key, stakeholder, title, owner, due, must-start-by, size, state, flags (worst first)
## In flight        in_flight per person: load label, items; excluded members in a footer
## Capacity         capacity.weeks: gross, on-call tax, over-WIP penalty, time off, net; over_capacity weeks called out
## Decisions        decision_queue (at most 8, as given): one line each, a question someone can answer
## Pull list        pull_list: item, stakeholder, title, score, size, suggested owner (a suggestion only)
## Watch            watch_list (radar's list) and watch (stale in-progress items)
Unavailable: <section: reason>
```

4. Save it to `<data>/reports/capacity-review/<date>.md` (`emh paths` prints `<data>`) whether or not it is posted.

## Judgment rules

- A must-start-by date that the context leaves empty is "cannot be computed" with the reason (no size, no due date). Never estimate one.
- Health is the derived RAG from the context, never a project's self-reported status.
- Show the first target next to the current target; slip is a fact, not a judgment.
- Accuracy covers completed projects only; never impute it for work in flight.
- A vacant secondary lead stays vacant on the page; do not fill it with a guess.
- Group and project names match exactly; never fuzzy-match a goal project or widen a group silently. `rag_board.empty_reason` explains an empty board.
- `capacity.time_off_not_subtracted`, when present, lists people whose time off is not in the numbers; say so.
- Members excluded from capacity are never flagged, counted or credited.
- Say "cycle", not "sprint".

## Post (only with --post)

Draft at most 8 lines: projects as `R red · A amber · G green` with the accuracy baseline, commitments as `N active | N on track | N need action`, net capacity this week, the top decisions (at most 5, one line each), the pull list, and the path to the full review. Show it and ask "Post this to the team channel?". Posting happens only after an explicit yes, through the manager's chat tool; you never post on your own.

## Writes

Assignments, labels and dates that come out of the conversation are plan items: `emh plan create --skill capacity-review --items <file>`, then `emh plan show`. The manager approves; `emh apply` runs it.

## Never

- Present data from a source whose latest run failed.
- Fabricate a must-start-by, a RAG or an accuracy figure.
- Hardcode groups; they come from groups.yaml through the context.
- Read config files or the store directly; use `emh`.
