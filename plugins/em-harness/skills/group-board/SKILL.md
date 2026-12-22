---
name: group-board
description: The group board and project status board. Use for "group board", "project board", "RAG board", "how are the groups doing", "which projects are red", "are we on track for the quarter", "project status", "estimate accuracy". Shows each configured group's leads, status and routed commitments, then every project's derived red/amber/green, owner, % complete, first vs current target with slip, open items and the estimate-accuracy baseline.
---

# Group board

A quick, read-only view of the groups and their projects. Everything on it is computed by `emh`; you present it and point at what deserves a conversation.

## Steps

1. `emh doctor --for group-board`. Config or store failure: stop and say what to fix. A stale tracker: `emh collect tracker` once.
2. `emh context group-board --format json`. For a quick table instead, `emh board --by group --accuracy` (or `--by owner`, `--by rag`, `--group <name>`). When the context carries `principles`, apply each one to your judgment calls and name any item that breaks one, citing the principle's id.
3. Present:

```
# Group board: <period>
## Groups      one row per group: group, primary, secondary, status (rag: reason), commitments routed to it
               unrouted commitments; commitments that only carry a legacy label
## Projects    RAG, project, lead, secondary, %, first target, current target, slip (days), open items,
               median-case landing; worst first
               Accuracy: median N days late across n completed projects (on time or early: x, late: y)
               Single-threaded: projects with no secondary
## Date moves  recent target changes: project, from, to, days, who
```

4. Then at most three observations, each tied to a row: a red project with no recent date move, a group that is amber only because no project matched it, a project whose median-case landing falls past the period's end.

## Rules

- RAG is the derived value from dates, progress and reported health; never replace it with a self-report or a guess.
- A group with no matched project is amber with that reason, never green by default.
- `rag_board.empty_reason` explains an empty board (usually names in groups.yaml that do not match the tracker exactly); say it, do not fuzzy-match.
- A vacant secondary stays vacant.
- Unavailable sections are reported with their reason, never filled in.
- Read-only: this skill proposes no writes. Changes to groups belong in groups.yaml, which the manager edits.
- Never read config files or the store directly; use `emh`.
