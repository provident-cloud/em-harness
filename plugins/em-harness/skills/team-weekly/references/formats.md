# Team weekly: format templates

Field names refer to `emh context team-weekly --format json`. Anything a template asks
for that the context does not hold is `[DATA NEEDED: ...]` or left out with the gap named.

## digest (chat post)

Chat Markdown (`*bold*`), readable in two minutes.

1. Title: `*<team name> — Week of MM/DD*` (Monday of the week, `week_of`).
2. One or two sentences of summary.
3. Up to `max_themes` theme blocks (three is typical), 2-4 sentences each, item keys in parentheses.
4. *Work breakdown*: `X% customer-facing (feat/fix/perf), Y% overhead (chore/refactor/test)` from
   `work.breakdown`, then `feat (n): … | fix (n): … | chore (n): …`.
5. *In flight*: one or two sentences per person with open work (`in_flight.changes`).
6. *On call and pages*: who was on call (`ops.oncall_primary`), page count, notable pages.
7. *Flow and backlog*: only when `flow` is available: status, throughput this week (average),
   median cycle time, WIP (over limit), stalled work, queue size.
8. *Looking ahead*: 2-4 bullets.

When `work.low_velocity` is true and most people merged little, end with: "A lighter week than
usual. If there was an offsite, leave or a hackathon, re-run with that context."

## blog (long form)

Exactly the `##` sections in `blog_sections`, in order; themes are `###` inside What Shipped.
Budget about 2,000-3,000 words; over 3,200 must be cut before publishing. Say each fact once:
an item or change number appears in the roster or in a theme, not both.

- **The Headline** — one sentence.
- **Scoreboard** — `### By the Numbers`: `Metric | This Week | Prev Week | WoW` from
  `scoreboard` (changes merged, items completed, pages, latency or SLO figures the team
  configured, releases, rollbacks). WoW is a signed whole percent (`+12%`, `-30%`); `—` when
  unchanged, when last week is missing or zero. No arrows. For lower-is-better rows a negative
  change is good; say so in prose, not with symbols. Only rows with data; name the gaps.
  Then `### Work Breakdown`: `work.chart` as plain text (not in a code fence) and the
  customer-facing vs overhead line.
- **Team Roster** — `Person | Items | Changes | Highlights`, rows from `roster.rows` in order.
  Highlights at most ~30 words, not a repeat of a theme. Footer: external contributions and
  excluded-label items, briefly, without names in footnotes.
- **What Shipped** — up to `max_themes` `###` themes. Each leads with the strongest fact or
  outcome, names the people, and ends with `**Customer impact:**` only when a source states it.
  Then `### Also This Week` for the rest.
- **Shoutouts** — a handful of people, 2-3 sentences each, as `**Name** — ...`, about a
  different detail from their roster row or theme (a review, a catch, a scoping call). Everyone
  in `kudos` is credited here or in a theme.
- **In-Flight** — a summary paragraph first (how many open change requests, the top priorities
  for next week), then `Person | Change | Repo | Status | Item` for every row in
  `in_flight.changes` (status: Approved, Changes requested, In review, Draft), then two or three
  sentences on what is close, blocked or ramping. Outcomes without an artifact live here.
- **Operations** — `### Reliability` (`reliability`: SLO budgets, monitors firing or muted,
  notable pages, releases and rollbacks); `### On Call` (`ops`: who, page count and notable
  ones, recurring patterns as "seen N times, suggested fix"); `### Flow & Backlog` (`flow`).
- **What's Next** — at most five one-sentence items, each with an owner and a date; drop any
  without both. Nothing that already shipped.

Voice: past tense for shipped work, present for live systems, future only in What's Next.
Names, not "one of our engineers". Avoid "leverage", "synergy", "utilize". No blame framing.

## release

`## <team name> — Week of MM/DD Release Update`, then: release branch (or "none found") and who
is on call; a one-line overview; sections for included in the release, ready to roll (approved,
waiting to merge), in testing, in review, each item as `KEY — title — owner`; highlights grouped
as security, new customers, features, performance, fixes; risks and blockers (high priority,
large estimates, reverted work). Items and changes come from `work.items` and `in_flight`.

## ops

Alert noise (monitors that fired often or flapped, from `reliability` and `ops`); SLO and error
budget (budget remaining per SLO; under 90% is a warning, under 75% critical, with last week's
value when the snapshot has it); pages (count, urgency, acknowledgement times, escalations);
interrupt load per person on call; changes merged close to a page, as candidates only; and
recommended actions grouped as noise reduction, reliability, process, tech debt.
