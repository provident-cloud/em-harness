---
name: intake
description: Quick-capture a decision, signal, kudos, risk, measured cost or context note into the shared notes log that radar, the weekly report and the backlog gardener read. Use when the manager says "note", "log this", "capture", "remember that", "flag this", "intake", gives someone kudos, records a decision or risk, or shares context that should surface in the next brief or weekly report.
---

# Intake

Capture one note in a few seconds. No scoring, no rendering, no network calls: the
note is appended to the instance's notes log and consumers pick it up later.

## Preflight

```
emh doctor --for intake
```

Stop on a failing check and show it. A warning is fine.

## Parse the request

`intake [<flag>] <message> [--issue KEY] [--person NAME]`

- If the first word is a flag, use it; otherwise the flag is `context` and the whole
  text is the message.

| flag | use it for | who reads it |
| --- | --- | --- |
| `decision` | a choice and its reasoning | radar (commitments), weekly report (What Shipped / What's Next), gardener |
| `signal` | an early warning to check next scan | radar, weekly report (supporting), gardener |
| `risk` | something that may go wrong ahead | radar (risk register), weekly report (What's Next), rituals |
| `kudos` | credit for work that leaves no artifact | weekly report (themes or Shoutouts), wrap-up wins |
| `cost` | the measured current cost of a problem | weekly-win (the cost ledger) |
| `context` | background, the "why" | weekly report themes, radar scoring context |

- Work item keys in the text (`ENG-123`) become `--issue`; named teammates become
  `--person` (a roster id, handle or display name; check with `emh roster` when unsure).
- For `kudos`, the credited person is the `--person`. If no one is named, ask who.
- When the note relays what someone else said about their own work, add
  `--source "<who said it, when>" --confidence self-reported`. Self-reported is a
  routing signal, never a reason to drop the note.

## Write it

```
emh note add --flag <flag> "<message>" [--issue KEY]... [--person ID]... [--source S] [--tag T]...
```

### Cost notes

A cost needs a number someone measured or stated. Never estimate, round or derive it.

```
emh note add --flag cost "<one-line problem>" --cost-metric <metric> --cost-value <N> \
    --cost-source "<who measured it or where>" [--cost-baseline-date YYYY-MM-DD] [--cost-customer NAME] [--issue KEY]
```

Metrics: `hours_per_week`, `usd_per_year`, `p95_ms`, `error_budget_pct`,
`customers_affected`, `dropoff_pct` (percent as 0-100). The value is a bare number.

If the metric, value or source is missing, do not write the note. Say which field is
missing and show the corrected command. If there is no number yet, offer a `signal`
note instead and say the cost still needs measuring.

`reconstructed` is computed by the engine (a baseline more than 7 days before the
capture); never set or argue with it.

## Confirm

Echo the engine's confirmation line: the flag, the note id, the first words of the
message, linked items and tagged people. Pass on any warning it printed (a person not on
the roster, a customer not in a stakeholder tier, kudos crediting nobody).

## Rules

- One note per call. Several facts in one message are several notes; confirm the split.
- The log is append-only. Never edit or delete a note; a correction is a new note.
- Note text is captured as written. Do not embellish, upgrade claims, or add numbers.
- Do not record private 1:1 content here; that belongs in `one-on-one-notes`.
- `emh note list --since 7d` shows what was captured, if the manager asks.

## Arguments

$ARGUMENTS
