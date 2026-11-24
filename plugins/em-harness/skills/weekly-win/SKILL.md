---
name: weekly-win
description: Nominate at most one exec-facing engineering win for the week, with an auditable four-beat dossier (problem, measured cost, the change that shipped, the result), or report that nothing cleared the bar. Use for "weekly win", "what's our win this week", "exec win", "nominate a win", or "show the cost ledger".
---

# Weekly win

Selection is the job; the output is an evidence dossier, not prose. Most weeks nothing
clears the bar, and saying so is the correct result. Never relax the bar after a run of
empty weeks.

## Arguments

| argument | does |
| --- | --- |
| none | evaluate this week and nominate at most `max_nominations` (target one) |
| `--week YYYY-Www` | evaluate a past week |
| `--ledger` | show the cost ledger only: open, claimed, expired |
| `--all` | show every candidate with its per-beat status |

## Preflight

```
emh doctor --for weekly-win
```

A failed tracker or code-host collector stops the run: a thin week and a broken
collector look the same. Say which source failed and stop.

## Gather

```
emh context weekly-win [--week <W>] --format json
```

- `ledger.open` are cost notes not yet claimed. A cost is recorded with the intake skill
  (`emh note add --flag cost ...`); this skill never creates or edits one.
- `candidates` join an open cost to shipped work through an explicit link only (`join.basis`).
  You may propose a surface match from the texts (same route, query, system), but label it
  as your proposal and quote both texts. A shared generic word is not a join.

## The four beats

All four must pass, each with a cited source. No partial credit.

| beat | passes when | fails when |
| --- | --- | --- |
| 1 Problem | a named pain for users or the team, cited to a source other than the fix itself | the only evidence is the fix's own ticket |
| 2 Cost | number, unit, baseline date and source, set before the fix (`beats.cost`, computed) | missing any of those, or derived from the fix |
| 3 Change | a team member's merged change or completed item, joined explicitly (`beats.change`, computed) | off-roster, cross-team, or a keyword-only join |
| 4 Result | measured or projected, in the same unit as beat 2, labelled as such | unit mismatch, or "measured" without a post-change measurement |

- A cost with `reconstructed: true` can back only a PROJECTED result.
- Measured means a post-change value from the store, dated after the change shipped, in
  the same unit. Projected shows its model and inputs. A yearly dollar cost may show the
  context's labelled revenue equivalent; never call it revenue.
- Beat 4 also carries the roadmap line from `roadmap_line`: "Committed work for the
  current cycle still lands: X of Y complete."
- Ranking when more than one clears: measured over projected, then user-facing over
  team-internal cost, then higher stakeholder tier.

## Output

**A nomination** (per winner):
- Name and `Result type: MEASURED` or `PROJECTED`.
- Join basis, quoted.
- One literal sentence per beat with its value and source (beat 2 adds baseline date and
  "reconstructed" when it is), then an evidence table `Beat | Value | Source | Date`.
- **Weak points**, always present; "none" only after looking.

**No winner** (the normal case):
- `NO CANDIDATE CLEARED THE BAR — week of <date>`
- The closest candidate with all four beats as pass / fail / partial, each with its
  citation or what is missing. Never soften a fail.
- The failure counts from `failures_by_beat`.
- The capture command that would fill the gap, for example
  `emh note add --flag cost "<problem>" --cost-metric hours_per_week --cost-value <N> --cost-source "<who measured it>"`.

## Record

Only after the manager accepts a nomination, mark its cost note claimed:

```
emh note consume --by weekly-win --period <W> <cost note id>
```

That moves it from open to claimed, so it is never nominated twice. Nothing is written
for a week without a winner.

## Rules

- Read-only apart from the claim above: no tracker writes, no chat posts.
- Never invent or round a number, never promote projected to measured, never cite the
  fix as evidence of the problem.
- Cross-team work is never credited to this team.

## Arguments

$ARGUMENTS
