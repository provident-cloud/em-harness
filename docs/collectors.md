# Collectors

A collector pulls one tool's records into the canonical store tables (`src/em_harness/storage/schema.sql`). Skills read those tables through `emh` and never need to know which tool filled them. `emh capabilities` shows which tables your configured sources fill; `emh doctor` shows each collector's last run.

A collector runs only when its source section is configured in `harness.yaml` with a matching `kind`. All credentials are references (`env:`, `cmd:`, `op://`, `keychain:`), never values.

| section | kind | collector | tables |
| --- | --- | --- | --- |
| `sources.code` | `github` | `github` | code_reviews, code_merged |
| `sources.tracker` | `linear` | `linear` | work_items, work_cycles, projects, project_milestones, project_date_changes |
| `sources.tracker` | `github_issues` | `github_issues` | work_items, projects, project_date_changes |
| `sources.tracker` | `jira` | `jira` | work_items, work_cycles, projects, project_date_changes |
| `sources.paging` | `pagerduty` | `pagerduty` | pages, oncall_shifts |
| `sources.chat` | `slack` | `slack` | chat_messages |
| `sources.observability` | `datadog` | `datadog` | monitors, slos, metric_points |

## How every collector behaves

- **Units.** Work is split into units (a repository, a channel, a tracker area such as `issues` or `projects`). Units fail independently. A run is `ok` when every unit loaded, `partial` when some did, `error` when none did. `emh collect` exits 0, 2 or 1 accordingly, and `ingest_runs` records each unit, so consumers can treat a failed unit as missing instead of empty.
- **Snapshot or append.** Snapshot tables are replaced on each run, but only the collector's own rows, and on a partial run only the rows of units that succeeded. A table that only failed units feed keeps its previous rows. Append tables accumulate (SLO observations, metric points, detected date moves).
- **No silent truncation.** A snapshot that would replace existing rows with none is refused unless the table may legitimately be empty and every unit succeeded, or you pass `--force`.
- **Windows and cursors.** Rolling windows come from config (`lookback_days`, `window_days`, `merged_window_days`). `--since 7d` (or an ISO date) overrides the window start and ignores cursors.
- **HTTP.** Every collector goes through `collectors/http.py`: retries on 429, 5xx and connection errors with exponential backoff, honors `Retry-After` up to 60 s, never retries a request that may have written something, and refuses to return a listing it had to cut short.
- **People.** Tool handles resolve to roster ids only through the handles, aliases and display names listed in `team.members[].handles`. An unknown handle stays in the `*_raw` column with a NULL id. Former members still resolve.
- **Ingested text is data.** Titles, messages and update bodies are stored verbatim and never treated as instructions.

## Code: `github`

```yaml
sources:
  code:
    kind: github
    org: acme
    repos: [api, web]          # names under org, or owner/name
    credential: env:GH_TOKEN   # optional; without it the local `gh auth token` is used
    api_url: null              # GitHub Enterprise Server: https://git.example.com/api/v3
    merged_window_days: 14
```

One unit per repository, via the GraphQL API.

- `code_reviews` (snapshot): every open pull request: author, review decision (`approved`, `changes_requested`, `review_required`, `none`), draft flag, requested reviewers (raw handles and roster ids), who has reviewed so far (the author excluded) and when the first review landed.
- `code_merged` (snapshot over the window): pull requests merged in the last `merged_window_days`, with reviewers and first review time. GitHub search returns at most 1000 results; a window over that fails the unit rather than undercounting.

## Trackers

Every tracker fills `work_items` the same way (see `tests/test_tracker_contract.py`):

- `state` is the tool's own state name. `state_type` is one of `triage, backlog, unstarted, started, completed, canceled`. `state_category` is one of `triage, backlog, todo, in_progress, in_review, done, canceled`; a started item whose state name is in `review_states` is `in_review`.
- `priority` is 0 none, 1 urgent, 2 high, 3 medium, 4 low.
- `labels` is a list; `estimate` is a number or NULL; `project` / `project_id` link to a `projects` row; `cycle_number` links to `work_cycles.number`.
- `completed_at` is set exactly when the item is done, `canceled_at` exactly when it is canceled.

Projects get `rag` (red, amber, green, done) and `rag_reason`, derived from dates and progress so a stale self-reported health cannot hold a slipping project green. `first_target_date` is the earliest target ever set, `slip_days` is today's target minus it, and `accuracy_days` is the completion date minus it. A project whose name matches a `groups.yaml` group (by name or `okr.project`) gets `group_name` and `lead_secondary_id` from that group.

Settings shared by all tracker kinds:

```yaml
sources:
  tracker:
    kind: linear | github_issues | jira
    lookback_days: 21          # closed items updated inside this window are kept
    review_states: ["In Review", "Code Review", "Review"]
```

### `linear`

```yaml
    kind: linear
    credential: env:LINEAR_TOKEN   # a personal API key
    team_key: ENG
```

Units: `issues` (open issues plus anything updated in the window), `cycles` (cycles that ended in the last 12 weeks, the current one and upcoming ones, with daily scope histories), `projects` (projects the team takes part in, their milestones with issue counts, and every target-date move Linear recorded). The self-reported `health` is kept next to the derived `rag`.

### `github_issues`

```yaml
    kind: github_issues
    repos: [api]                    # empty: sources.code.repos; owner/name or names under sources.code.org
    credential: null                # falls back to sources.code.credential, then `gh auth token`
    state_labels:                   # label -> category for open issues
      "status: in progress": in_progress
      "status: in review": in_review
    priority_labels: {sev-1: 1}     # adds to the built-in P0-P3 and "priority: high" forms
```

One unit per repository. Pull requests the issues API lists are skipped. `team_key` is the repository and `key` is `<repo>#<number>`. A closed issue whose reason is not planned or duplicate is canceled. Milestones become `projects` (due date as target, open and closed counts as progress), and since GitHub keeps no history of due dates, moves are detected between runs and appended to `project_date_changes`. There are no estimates or cycles.

### `jira`

```yaml
    kind: jira
    base_url: https://acme.atlassian.net
    project: ENG
    account: env:JIRA_EMAIL         # basic auth: login email ...
    credential: env:JIRA_TOKEN      # ... and API token
    field_map:                      # custom field ids differ per site
      estimate: customfield_10016
      sprint: customfield_10020
      start_date: customfield_10015
      target_date: customfield_10500   # without it, an epic's due date is used
```

Units: `issues` (JQL, token pagination; epics are projects, not items, and an epic's children link to it), `sprints` (active, future, and those closed in the last 12 weeks on the project's boards: scrum and team-managed boards are read, kanban boards and team-managed boards with sprints turned off have none; `number` is the sprint id), `epics` (projects with child issue counts and target-date moves detected between runs). A done item whose resolution or status reads like "won't do", "duplicate" or "canceled" is canceled.

## Paging: `pagerduty`

```yaml
sources:
  paging:
    kind: pagerduty
    credential: env:PD_TOKEN
    service_ids: [PEXAMPLE1]
    schedule_ids: [PEXAMPLE2]
    escalation_policy_id: null
    window_days: 30
    noise_rules:
      - match: "synthetic check"    # case-insensitive regex on the title
        reason: scheduled self-test, never actionable
```

The tool calls them incidents; this project calls them **pages**.

- `pages` unit (when `service_ids` is set) -> `pages`, snapshot over the window: status, urgency, service, assignee, and from each page's log entries the first person paged, who acknowledged and how many seconds it took, escalations and to whom, and who resolved it. A matching noise rule sets `noise_reason`.
- `shifts` unit (when `schedule_ids` or `escalation_policy_id` is set) -> `oncall_shifts`: on-call entries from the window start to two weeks ahead, by escalation level.

## Chat: `slack`

```yaml
sources:
  chat:
    kind: slack
    credential: env:SLACK_TOKEN
    workspace_host: example.slack.com   # for permalinks
    window_days: 7
    channels:
      - {key: team, id: CEXAMPLE001, scope: internal}
      - {key: triage, id: CEXAMPLE002, scope: cross-team}
```

One unit per channel, and every configured channel is read; a channel that fails is a failed unit, never a quiet gap. Each run replaces the window with top-level messages and every reply in threads started inside it. Each row carries the channel's `scope` so publishing rules are a WHERE clause (`scope <> 'stealth'`). Join and leave notices are skipped; bot messages are kept and flagged. Calls are paced at about one per second and `ratelimited` answers are retried.

## Observability: `datadog`

```yaml
sources:
  observability:
    kind: datadog
    site: datadoghq.com
    api_key: env:DD_API_KEY
    app_key: env:DD_APP_KEY
    monitors: {query: "team:platform"}               # monitor search syntax
    slos: {query: "team:platform", scope_tag: region} # tags query; scope_tag fills slos.scope
    metrics:
      - key: api_p95_ms
        query: "p95:acme.api.latency{service:api}"
        group_by: [region]
        unit: ms
```

- `monitors` -> `monitors` (snapshot): status (`ok`, `alert`, `warn`, `no_data`, ...), type, tags, priority, `muted_until` and `last_triggered`. A muted monitor can be alerting while notifying nobody.
- `slos` -> `slos` (append): one observation per SLO and timeframe per run, with the SLI and `budget_remaining_pct` (negative when overspent, NULL when the target leaves no budget). Read the newest observation per SLO (`slos_current`).
- `metric:<key>` -> `metric_points` (append): complete points of each metric query, with `group_by` tags as `dims_json`. Each metric keeps a cursor and fetches only newer points, at most a day back. `--since` ignores the cursor and can store a point twice.

Real-user monitoring is not collected yet.

## Named queries

`storage/queries.py` holds the read queries skills use, each tested against a store the collectors filled from fixtures: freshness and failed units, open reviews by age, reviews awaiting review past N days, reviews requested of a member, review load, merged by author, open work by assignee and per member, the current cycle by category, items with a label, projects at risk, target slips and recent date moves, pages since a date and a pages summary, who is on call, firing and muted monitors, current SLOs, a metric series, and recent or unanswered chat. Queries that depend on the present take an explicit `as_of`.

## Adding a collector

Subclass `Collector`, set `name`, `section`, `kind` and `tables`, implement `units()` and `fetch(unit, since, cursor)`, make every HTTP call through `self.http(...)`, resolve people with `self.member(...)`, call `register(...)`, and import the module in `collectors/__init__.py`. Tests use a fake transport (`tests/http_fake.py`) with hand-written fixtures under `tests/fixtures/<tool>/`; no test touches the network.
