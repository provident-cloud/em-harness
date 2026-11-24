---
name: weekly-polish
description: Editorial polish and publication of the weekly team blog drafted by team-weekly - verify week-over-week numbers against last week's snapshot, apply the editorial rules, check structure, then publish to a file or plan a chat canvas for approval. Use for "polish the blog", "tighten this up", "re-edit the weekly", "fix the shoutouts", "publish the weekly", or "push it to a canvas".
---

# Weekly polish

The last two steps of the weekly blog: polish, then publish. Polish edits prose and
structure under explicit rules; it never adds facts. Publish never posts on its own.

## Arguments

| argument | does |
| --- | --- |
| none or `polish` | polish this week's draft |
| `polish --file <path>` | polish that file instead |
| `publish [--to file\|slack-canvas]` | publish the polished text |
| free text | editorial feedback to apply ("tighten the shoutouts", "lead with the export work") |

## Preflight

```
emh doctor --for weekly-polish
```

Needed for publishing to a canvas: a chat source with a credential. For file publishing
only the config and store must pass.

## Polish

1. Read `references/editorial-rules.md` in full before the first edit.
2. Load the draft: the file the manager names, else this week's draft saved by
   team-weekly (`emh publish ... --draft` printed its path).
3. **Week-over-week check first.** Read last week's figures:
   `emh snapshot show --week <previous week> --json`. Recompute every WoW figure in the
   draft from this week's and last week's numbers and fix any mismatch. If last week's
   snapshot holds `published_file`, that is the post as published; use it to check claims
   of continuity. If no snapshot exists, add `<!-- WoW figures unverified: no snapshot for
   <week> -->` at the top and say so.
4. Apply the structural, sourcing, prose and format rules from the reference.
5. Run the mechanical checks:

```
emh publish <polished.md> --check
```

   Errors (section skeleton, theme cap, hard word limit) must be fixed. Warnings are
   fixed when the rule says so; `[DATA NEEDED]` markers stay only if the manager accepts
   the gap.
6. Walk the quality checklist at the end of the reference. Every box passes or the
   failure is shown to the manager.
7. Write the polished text to a new file beside the draft and show it, with a short list
   of what changed and why (cuts by section, numbers corrected, claims removed for lack
   of a source).

### Re-edits

Apply the new feedback with the same rules, overwrite the polished file, and show the
changed passages. Do not re-read last week again unless a number is in question.

## Publish

Read `references/publish.md`, then, after the manager says to publish:

```
emh publish <polished.md> --to file --week <W>
```

or, for a chat canvas:

```
emh publish <polished.md> --to slack-canvas --week <W> [--channel KEY] [--title "..."]
```

The canvas route writes a plan with one item. Show it with `emh plan show <plan>`; it
is marked untrusted (it carries text drawn from ingested sources), so it must be approved
by id: `emh plan approve <plan> --items i1`, then `emh apply <plan>` (or
`emh apply <plan> --dry-run` to see the exact request first). Both routes save the week's
snapshot with where the post went, which next week's polish reads.

Announcing the post in a channel is a separate, manager-directed step; never post it here.

## Rules

- Never invent a number, a customer impact or a rationale. A claim that survives only
  because it sounds right is cut.
- Never remove a roster row or empty a highlight cell.
- No bottleneck or blame framing; the blog celebrates the team's work.

## Arguments

$ARGUMENTS
