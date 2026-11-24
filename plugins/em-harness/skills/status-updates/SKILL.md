---
name: status-updates
description: The weekly project status ritual. Use for "status updates", "project updates", "health updates", "post project health", "weekly project status", "roll up the initiative", "update the tracker projects". Drafts one update per project the manager owns, shows every draft for review, and posts only approved updates through a plan.
---

# Status updates

Drafts the week's project updates for the tracker, plus an initiative rollup when one is configured. Which projects get an update and their health are decided by `emh status-updates draft`; you write the bodies from evidence, the manager reviews them, and `emh apply` posts only what was approved.

## Steps

1. **Preflight.** `emh doctor --for status-updates`. Config or store failure: stop. Then `emh collect tracker` so dates and progress are current. Never draft from a source whose latest run failed.
2. **Draft the plan.** `emh status-updates draft --json`. It returns a plan with one `project_update` item per project to post (decision `post` or `wrap-up`), each with `evidence` (target, first target, slip, progress, item counts, last update) and `rag_now` (the health recomputed today, and whether it was derived or stored); an `initiative_update` rollup when configured; and a `decisions` table for every project (skipped ones say why). Every body is in `needs`.
3. **Gather evidence** for each project since the last update:
   - the item's `evidence`;
   - notes: `emh note list --since 7d` (read the whole note, not just the matching line);
   - chat and work: `emh context ritual --mode wrapup --format json` and, when installed, `emh search query "<project name>"`;
   - anything the manager pastes or links. Read linked threads in full before calling something unresolved.
4. **Write each body** to a file, then `emh plan edit <plan> --item <id> --set body=@<file>`:

```
**<Health in plain words, and the one reason why.>** <what it waits on, if anything>
**This week:** - ...
**Open changes:** - #N (<item key>, what it is): <review state>, <age>
**Next:** ...
```

   - Every date comes from the evidence, never from older update text or memory. A moved date reads "(moved from X)".
   - Name things instead of counting them; every number has a source.
   - When one project's milestone is the same work as another's, say so in both.
   - Self-reported work can be stated as done; outcomes and numbers need an artifact.
   - Status for stakeholders: no call-outs of individuals. A review backlog is a fact about a change, not a person.
5. **Health.** Keep the computed health unless the manager decides otherwise. At risk: the target will not hold, or the work is blocked. Off track: nothing has moved for weeks, or milestones are missed with no recovery plan. Never flip a health on your own; a date the manager confirms can turn at risk back to on track (`emh plan edit <plan> --item <id> --set health=on_track`). An item with `health` in `needs` waits for the manager's call.
6. **Review gate.** Show in chat: a table of each project's health last week vs this week with the reason, any proposed date changes, and the full text of every draft. Ask only about real judgment calls (re-dates, off track, marking complete). Apply what the manager says and show changed sections again. Keep their deliberate choices for the week; do not re-propose them.
7. **Rollup.** Fill the `initiative_update` body from the project updates in the plan: one line per project with its health, worst first.
8. **Approve and post, only on "post".** The items are marked as built from ingested text, so each is approved by id: `emh plan approve <plan> --items <ids>`. Then `emh apply <plan> --dry-run`, show what would be sent, and on confirmation `emh apply <plan>`. Then `emh collect tracker` so the store reads the new health.
9. **Close out.** Report what was posted (count, health changes), skipped projects and why, and anything left for the manager.

## Rules

- No post without an explicit "post"; approving one batch does not approve the next.
- Never post on another team's project, mark a project complete, re-lead it or re-date it unless the manager asks; those are plan items they approve.
- A correction after posting is a new update, never a deletion.
- Projects in `never_post` are skipped, and apply refuses them too.
- Never read config files or the store directly; use `emh`.
