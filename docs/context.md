# Contexts, notes and beliefs

Skills never query the store. They call `emh context <skill>` and narrate from the document it returns, and they record what they learn through `emh note`, `emh belief`, `emh delegate` and `emh backlog score`. Golden examples of every context live in `tests/fixtures/golden/`; read them next to this page.

## Every context

```
emh context <skill> [--mode M] [--week YYYY-Www] [--member ID|all] [--group NAME] [--capacity N]
                    [--format md|json] [--as-of ISO]
```

`--format json` is the contract; `md` is a mechanical rendering of it. Every document starts with:

| key | meaning |
| --- | --- |
| `skill`, `version` | which context, and its shape version (1) |
| `as_of`, `today` | the instant it was computed for (UTC) and the team's local date then |
| `freshness` | per enabled collector: `status` (ok, partial, error, never), `age_minutes`, `stale`, `failed_units` |
| `unavailable` | `[{section, reason}]` for every section that could not be built |
| `principles` | when configured, the team's working rules that apply to this context: `[{id, title, rule, why}]` (see below) |
| `consume` | when present, `{consumer, period}` to pass to `emh note consume` for the notes the skill used |

A section that cannot be built is `{"available": false, "reason": "..."}`: its table has no configured source, the source was never collected, or its latest run failed. Say so; never fill it in. A section built from a partial run carries `partial: ["collector:unit", ...]`; those units' rows are missing, not empty. Dates are ISO strings; instants are UTC with a `Z`.

Principles come from `principles:` in `harness.yaml`: a list of `{id, title, rule, why, applies_to}`. `applies_to` names the contexts that carry the rule (`radar`, `backlog`, `capacity`, `group-board`, `one-on-one`, `team-weekly`, `weekly-win`, `ritual`); leave it empty for all of them. The key is absent when no principle applies. Skills apply each rule to their judgment calls and name items that break one; the Markdown view prints rules in full.

Notes, beliefs and delegations are included where the skill reads them. Notes are those within `notes.max_age_days` that the context's consumer has not consumed; expired or closed beliefs are left out.

## Per skill

| skill | modes / args | top-level sections |
| --- | --- | --- |
| `radar` | `--mode scan` (default) | `staleness`, `orchestration {run_triage, model_tier, reason}`, `tiers` (list of `{key, label, min_score, items}`; each item `{kind, ref, title, why, forces, score, tier, tier_label, dominant, ...}`), `patterns`, `baselines`, `portfolio`, `commitments {active, suggestions}`, `beliefs {risks, commitments, predictions_to_grade, team_state}`, `delegations`, `notes`, `chat {channels, with_new_human_traffic, coverage_line}` |
| `radar` | `--mode check` | `staleness`, `baseline_scan`, `notes`, `changes {new, gone, tier_changed, entered_top, left_top}` (vs today's recorded scan, else unavailable), `events {since, pages, merged, chat}`, `all_clear`, `tiers` |
| `radar` | `--mode close` | `staleness`, `first_scan`, `moved` (diff vs the first scan today), `carry` (top two tiers), `predictions_to_resolve`, `predictions_open`, `calibration_30d`, `delegations {close_candidates, overdue}`, `watch_list` (prune preview), `notes_today` |
| `radar` | `--mode review` | `staleness`, `window`, `runs`, `calibration {week, all_time}`, `priority_accuracy {top_tier_items, cleared, still_open, escalated_from_lower_tiers}`, `beliefs {expiring_or_due_for_review, past_expiry}`, `delegation_flags`, `baselines` |
| `radar` | `--mode standup` | `standup {members: [{member, in_flight, done_48h, open_changes, blockers}], away}` |
| `backlog` | `--mode triage` (default) | `triage {queue, needs_info, stale_backlog, lanes, duplicate_corpus, work_needing_first_score, suggested_model_tier, scoring_inputs}`, `guardrails` |
| `backlog` | `--mode health` | `health {status, drivers, flow, queue, lanes, pending_needs_info, backlog_trend, growing_two_weeks}` |
| `backlog` | `--mode plan --capacity N` | `plan {capacity, big_rock, recommended, quick_wins, deprioritized, carry_through, oncall, unscored, next_cycle}` |
| `backlog` | `--mode review` | `review {basis, label, count, queue, actions}`: items carrying `labels.needs_priority`, or (unset) skill-scored items with no override |
| `capacity` | | `group_board`, `rag_board {rows, single_threaded, accuracy, date_moves, empty_reason}`, `commitments`, `in_flight`, `capacity {weeks, committed_in_progress_weeks, time_off_not_subtracted}`, `decision_queue`, `pull_list`, `watch` (stale in-progress), `watch_list`, `cycle` |
| `group-board` | | `group_board`, `rag_board` |
| `one-on-one` | `--member ID` | `card {throughput, merged, done, in_flight, open_changes, concerns, highlights, question_seeds, last_one_on_one, tracker_join_ok}` |
| `one-on-one` | `--member all` | `sweep: [{member, status, throughput, wip, concerns, concern_count, highlights, last_one_on_one}]` |
| `team-weekly` | `--week` | `this_week`, `prev_week`, `scoreboard`, `work {items, breakdown, chart, excluded_by_label, external, shipped_in_an_earlier_week, low_velocity}`, `merged`, `roster {rows, quiet}`, `in_flight`, `ops`, `reliability`, `flow`, `notes`, `kudos`, `formats`, `blog_sections`, `max_themes` |
| `weekly-win` | `--week` | `ledger {open, claimed, expired}`, `candidates [{note, problem, cost, join, beats, projection?}]`, `failures_by_beat`, `shipped`, `roadmap_line`, `max_nominations` |
| `ritual` | `--mode kickoff` | `kickoff {last_week, groups, dependency_candidates, priorities, scope}` |
| `ritual` | `--mode sync --group G` | `sync {group, members, blockers, discovery, questions, bugs}` |
| `ritual` | `--mode wrapup` | `wrapup {groups, next_week_scope, wins, status_update_nudge}` |

Every `backlog` mode also carries `bookkeeping {watch_list, last_triage_run, ran_today, last_runs}`.

What is computed and what is left to judgment:

- **radar**: mechanical items (delegations, commitments, promises, red/amber projects, reviews waiting on the manager, firing monitors, overspent SLOs, anomalies) arrive scored with the five forces. Notes and chat threads arrive unscored; score them with the same forces and the tiers in `scoring.radar`.
- **backlog**: routing is a proposal. `auto_close_candidate` always carries `requires: [comments_read_live, human_approval]`. The skill judges completeness dimensions and factor values, then records them with `emh backlog score`; plan mode reads only scored items.
- **one-on-one**: concerns are strictly past their thresholds and carry the evidence a question needs; `question_seeds` are in priority order and the skill words them. `last_one_on_one` holds only open action items and themes.
- **team-weekly**: `prev_week` comes from the saved snapshot; if it was never saved the section says so. Run `emh snapshot save` at the end of each week.
- **weekly-win**: beats 2 and 3 are computed; beats 1 and 4 need judgment within `beats.result.allowed`.
- **ritual**: notes are read, never consumed. Dependency and slip lists are candidates for the room to confirm.

## Notes

```
emh note add [--flag decision|signal|kudos|risk|cost|context] TEXT [--issue KEY]... [--person ID]...
             [--source S] [--confidence self-reported] [--tag T]...
             [--cost-metric M --cost-value N --cost-source S [--cost-baseline-date D] [--cost-customer C]]
emh note list [--since 7d] [--flag F]... [--unconsumed-by CONSUMER [--period P]] [--issue KEY] [--person ID] [--json]
emh note consume --by CONSUMER [--period P] ID...
emh note delete ID... [--json]
```

Notes are appended to `<home>/data/notes/YYYY-MM-DD.jsonl` (the capture date in `cadence.timezone`) and never edited; `emh note delete` is the one exception, removing a note captured by mistake along with its consumption records (run `emh search index` afterwards to drop it from search). Consumption is appended to `consumed.jsonl` beside them. Cost metrics: `hours_per_week`, `usd_per_year`, `p95_ms`, `error_budget_pct`, `customers_affected`, `dropoff_pct` (percentages 0-100). `reconstructed` is computed: the baseline is more than 7 days older than the capture.

## Beliefs

```
emh belief add risk|commitment|prediction|baseline|team_state [--<field> V]... [--source S] [--review-by D] [--expires 30d|ISO]
emh belief list [TYPE] [--status S] [--all] [--json]
emh belief resolve ID STATUS [--outcome true|false] [--note TEXT]
emh belief expire [ID...]          # without ids: every belief whose expiry has passed
emh belief calibration [--json]    # Brier score, hit rate and probability bins for resolved predictions
```

A new baseline for the same key, or a new team-state row for the same member and aspect, supersedes the old one.

## Skill bookkeeping

```
emh backlog watch add KEY [--reason R] [--force risk] [--hint 0-15] [--related K]... [--note N]
emh backlog watch remove KEY [--auto]   # --auto (an automatic removal) refuses entries added by hand
emh backlog watch list|prune [--dry-run]  # prune drops auto entries whose item is done or canceled
emh backlog run record --mode triage|health|plan|review [--status ok|partial|error] [--dry-run] [--model M]
                       [--processed N] [--deferred KEY]... [--plan ID] [--report PATH] [--summary S]
emh backlog run last [--mode M|any]
emh backlog item KEY                    # store row, score, watch entry, agent_ready and its basis
emh radar record [--mode scan|check|close|review] [--brief PATH]   # stores the scored items shown now
emh radar runs [--mode M]
```

`emh backlog score` adds an item to the watch list (`added_by: auto`) when a rule in `scoring/backlog.watch_reason` fires: urgency 5 (production break, hint 10), a top-tier stakeholder's bug at or above `watch_score_threshold` (hint 8), impact 5 with urgency 4+ (hint 7). Radar scores open watch-list items with `scoring/radar.watch_forces`. The gardener records every run, empty ones too; radar's `staleness.gardener` and `orchestration` read the newest triage run.

## Delegations, 1:1 notes, snapshots

```
emh delegate add PERSON ACTION... [--due friday|next monday|3d|2bd|ISO] [--issue KEY] [--priority high|normal|low]
emh delegate due [--person ID] [--overdue] [--json]       # overdue, due_soon, open, with detected activity
emh delegate close ID [--outcome delivered|returned|dropped|superseded] [--note T] [--auto]
emh delegate list|stats

emh 1on1 note add MEMBER --file F|--stdin [--summary summary.json] [--date D]
emh 1on1 note list MEMBER          # dates and counts only
emh 1on1 note latest MEMBER --json # open action items and themes only

emh snapshot save [--week W]       # this week's figures, for next week's comparison
emh snapshot show|compare [--week W]
emh snapshot set --week W KEY JSON # a figure no collector provides; kept across re-saves
```

1:1 files live under `<home>/private/one-on-one/<member>/` (directories 0700, files 0600) and are never loaded into the store.
