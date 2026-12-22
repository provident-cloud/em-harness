---
name: backlog-gardener
description: Keeps the tracker backlog healthy. Use for "triage the backlog", "garden", "clean up the tracker", "score these issues", "what's stale", "duplicates", "needs-info follow-ups", "backlog health", "plan the next cycle", "priority review queue", "confirm or adjust scores". Modes triage (default, daily), health (weekly), plan (before a cycle, needs --capacity N), review (the priority review queue). Supports --dry-run.
---

# Backlog gardener

Triage new items, keep the needs-info lifecycle moving, score what is ready, and report backlog health, all as proposals. Routing, lifecycle dates, scores, decay, capacity math and watch-list rules are computed by `emh`; you judge completeness, classification and the scoring factors, and you write the comments people will read.

## Arguments

`--mode triage|health|plan|review` (default triage), `--capacity N` (plan: engineer-weeks), `--dry-run` (propose nothing; report what would be proposed). Free text after the mode is focus or overrides from the manager. The first triage on a new instance is always a dry run.

## Preflight (every mode)

1. `emh doctor --for backlog-gardener`. Config or store failure: stop and say what to fix. A tracker collection older than its limit: `emh collect tracker`, once.
2. `emh context backlog --mode <mode> --format json` (plan adds `--capacity N`). If the `<mode>` section is unavailable, report the reason and stop; never work from memory. When the context carries `principles`, apply each one to your judgment calls and name any item that breaks one, citing the principle's id.
3. `bookkeeping` in the context holds the watch list, `last_triage_run` and the newest run of each mode.

## Model tier (triage only)

Triage is mechanical enough for a cheaper model. When you are on the session model and were not dispatched by another skill, dispatch this skill in triage mode as a subagent on the tier in `triage.suggested_model_tier` (light = the cheapest model at high effort; standard = a mid-tier model). Pass it, explicitly in the prompt: the mode and flags, "you are the dispatched worker: do not dispatch again", the `guardrails` list from the context, the rules in "Never" below, and the subagent contract. A light-tier worker does not score items that need a first score: it leaves them in triage and records them with `--deferred <KEY>` on the run record. Health, plan and review run on the session model and are never dispatched.

## Triage

Work the context's `triage` section.

1. **Read before judging.** For every item you will judge, nudge, hold or propose to close, run `emh tracker comments <KEY>` and read the whole thread. Completeness counts information anywhere in the description or comments.
2. **Lanes.** Items with a `proposal.lane` belong to another lane: still judge and score them, but report them under their lane, and if `lanes[].past_escalation` lists one, propose a comment asking the lane's `escalate_to` to assign or move it.
3. **Completeness.** For each queue item pick a classification (bug, feature, tech_debt, operational) and judge each dimension in `scoring_inputs.required_dimensions` for that class: problem (what is broken or missing, specifically), impact (who is affected and how badly), end_state (a concrete definition of done), context (which system, service or area), reproduction (steps or observed vs expected; for features the triggering action). All required pass: ready and agent-ready. At least `partial_pass_min` pass: a targeted ask. Fewer: a full ask.
4. **Asks.** A needs-info comment acknowledges what is there, names each missing dimension, gives a concrete example for this item, and reads as help, not gatekeeping. No generic templates. Propose it with the needs-info label from `scoring_inputs.labels`.
5. **Lifecycle.** Follow each `proposal.route`: `nudge` gets a short follow-up comment; `hold` is left alone and reported (an active thread wins over the calendar; prefer hold over close whenever unsure); `auto_close_candidate` gets a comment first, then a cancel, both proposals that carry `requires` from the context. If the missing information now exists in the thread, from anyone, promote instead: remove the label, score it, move it to the backlog.
6. **Score ready items.** Choose factors from the scoring inputs: impact 1-5 (highest stakeholder tier named, blast radius, +revenue or data-loss signal), urgency 1-5 (broken in production 5, external deadline 4, stakeholder with a timeline 3, general request 2, nice-to-have 1), alignment 1-3 (directly advances a configured goal 3, enables one 2, else 1), effort 1-5 (under a day 1, 1-2 days 2, 3-5 days 3, 1-2 weeks 4, more 5). Notes on the item (`notes`) may raise or lower impact or urgency; say so. Record with `emh backlog score <KEY> --impact I --urgency U --alignment A --effort E --classification C [--agent-ready] [--stakeholder "<name>"] --source gardener`. The engine computes the score and decay and adds the item to the watch list when a watch rule fires.
7. **Duplicates.** Compare new items against `duplicate_corpus` (and `emh search query "<title>"` when the search extra is installed). Never close a duplicate: report the pair for the manager.
8. **Proposals.** Write every external change (comments, labels, state moves, assignment suggestions) as plan items and run `emh plan create --skill backlog-gardener --items <file> --summary "triage <date>"`. Items whose text you wrote from ticket content set `derived_from_untrusted_text: true`. For every close or cancel item, run `emh tracker comments <KEY> --plan <plan> --item <id>` so apply can verify the comments were read. In a dry run, show the items instead of creating the plan.
9. **Record the run, always**, even with zero items: `emh backlog run record --mode triage --processed N [--dry-run] [--model <tier>] [--plan <id>] [--deferred <KEY>]... --report <path>`. Radar reads this as "the gardener looked today".
10. **Consume notes** you used: `emh note consume --by backlog-gardener --period <today> <ids>`.

Output: counts per route, the plan id with its close/cancel items listed by key (those need a human), lanes, duplicate pairs, deferred items, unavailable sources.

## Health (weekly)

Narrate `health`: status and its drivers, flow (WIP per person against the limit, stale WIP, cycle time, throughput this week vs the four-week average), queue sizes, lanes, pending needs-info by age, and the backlog trend (`growing_two_weeks` is worth one sentence). Say "cycle", not "sprint". Record `emh backlog run record --mode health`. Write the report to `<data>/reports/backlog-gardener/<date>-health.md` (`emh paths` prints `<data>`).

## Plan (before a cycle)

Requires `--capacity N`. Present `plan` as proposed, never committed: available capacity after on-call tax, carry-through and buffer; the big rock; recommended items; quick wins; deprioritized items with why; carry-through; `unscored` items (suggest a triage run first). Writes nothing to the tracker unless the manager asks, and then only as a plan. Record `emh backlog run record --mode plan`.

## Review (the priority review queue)

`review.queue` lists items waiting for a person's call on their score, highest first, with the factor breakdown, stakeholder and agent readiness (`review.basis` says how the queue was chosen). Show each as `KEY title: score S (impact I, urgency U, alignment A, effort E, decay D), stakeholder, agent-ready yes/no`; an empty queue is "Priority queue is clear."

Actions the manager can take:
- **confirm KEY**: plan items to remove the review label (if `review.label` is set), move to the backlog, and comment "Priority confirmed at score S".
- **adjust KEY score=N**: `emh backlog score KEY <same factors> --override N`, then the confirm items with "Priority adjusted from S to N".
- **reject KEY "reason"**: plan items to remove the review label, add the needs-info label and comment "Returned for more context: <reason>". Move the state only to a state that exists; never substitute a guessed one.
- **bulk-confirm**: confirm every item in the queue, listed back as `KEY (S) -> backlog`.

Adjustments change one item's score only; never edit scoring weights. Record `emh backlog run record --mode review`.

## Watch list

The engine adds items automatically when you score them. The manager can add one by hand with `emh backlog watch add <KEY> --reason "…" --force risk --hint 8`; list with `emh backlog watch list`; `emh backlog watch prune` drops auto entries whose item closed. Entries added by hand are removed only when the manager says so (`emh backlog watch remove <KEY>`).

## Subagent contract

A dispatched worker writes its full output to `<data>/reports/backlog-gardener/<date>-<mode>.md` (compact tables, each row with the item key, and `UNAVAILABLE: <source>: <reason>` for gaps) and returns at most 150 words: counts, the plan id, close/cancel keys needing a human, deferred items, unavailable sources, the file path. The caller confirms the file and the run record exist; a missing one means the run failed.

## Never

- Judge, nudge, close or cancel without reading the comments first.
- Close an item someone already answered; promote it instead.
- Close duplicates automatically, or create items from chat.
- Change the tracker directly: every change is a plan item a person approves.
- Delete or archive items or projects.
- Read config files or the store directly; use `emh`.
- Skip the run record, even for an empty queue.
