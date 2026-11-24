# em-harness

An engine for an engineering manager's assistant. It collects what the team's tools already know (tickets, pull requests, chat, alerts, on-call), keeps a local store and a typed set of beliefs, and gives any agent harness a small, accurate context to write briefs, meeting agendas and weekly updates from.

**Status:** early. The instance-home split, leak guard, typed config, credential resolution, identity mapping, the DuckDB store, the collectors below, the notes log, typed beliefs, deterministic scoring, `emh context`, plans and the first agent skills exist.

## Collectors

| source | kinds | fills |
| --- | --- | --- |
| code host | GitHub | open pull requests with review state and reviewers; merged pull requests |
| tracker | Linear, GitHub Issues, Jira | work items, cycles or sprints, projects with derived red/amber/green, milestones, target-date moves |
| paging | PagerDuty | pages with acknowledgement and escalation detail; on-call shifts |
| chat | Slack | messages and thread replies from every configured channel, tagged with the channel's scope |
| observability | Datadog | monitors, SLO error budgets, configured metric series |

All three trackers produce the same canonical rows, checked by one contract test. See [docs/collectors.md](docs/collectors.md) for each collector's config keys and tables.

## Extras

| command | what it does |
| --- | --- |
| `emh board [--group G] [--by group\|owner\|rag] [--accuracy] [--format table\|md\|json]` | project board from the store: RAG, owner, % complete, original vs current target and slip, next milestone, open items; optional estimate-accuracy baseline |
| `emh backup [--to DIR] [--keep N]`, `emh backup list`, `emh backup restore <snapshot> --into <home> [--force]` | owner-only snapshots of config, store (copied under the write lock), notes and private files; warns when a path is inside a cloud-synced folder |
| `emh repo match <KEY>` / `emh worktree plan <KEY>` | which local checkout an item belongs to (repos.yaml: labels, then project, then team) and the branch name, worktree path and git command for it, printed and never run |
| `emh render brief <md> [--out PATH\|-]` | a Markdown brief as one self-contained HTML page (stdlib only; raw HTML escaped) |
| `emh backlog watch add\|remove\|list\|prune`, `emh backlog run record\|last`, `emh backlog item <KEY>` | the watch list radar scores, the gardener's run log (`last_triage_run`), one item's score and readiness |
| `emh radar record\|runs` | store what a radar run showed so check and close diff against the morning scan |
| `emh search index\|query\|status` | optional semantic index over notes, delegations, beliefs, weekly snapshots, briefs and reports; 1:1 notes only with `--include-private`. See [docs/search.md](docs/search.md) |

## Writes

Changes to a tracker are plans: a skill writes one, a person approves items, and `emh apply` executes only those, logging each to a `mutations` table. Items built from ingested text are approved one by one and never applied automatically; closing an issue needs a live read of its comments first. See [docs/plans.md](docs/plans.md).

## Skills

The `em-harness` plugin packages thin agent skills. Each one preflights with `emh doctor --for <skill>`, reads `emh context <skill>`, narrates and judges by the rules in its SKILL.md, and proposes any external write as a plan.

| skill | ask for it with | what it does |
| --- | --- | --- |
| `radar` | "morning scan", "anything new", "close out the day", "weekly review", "standup" | daily brief by tier (scan), deltas since the scan (check), what moved / what to carry / predictions to grade (close), calibration and belief expiry (review), per-person standup |
| `backlog-gardener` | "triage the backlog", "backlog health", "plan the cycle", "priority queue" | triage with completeness judgments and lifecycle proposals, health report, cycle plan, priority review |
| `capacity-review` | "capacity review", "do we have room" | groups, project board, commitment dates, load, net capacity, decisions, pull list |
| `group-board` | "group board", "which projects are red" | group status and the derived project board |
| `status-updates` | "status updates", "post project health" | drafts project updates from evidence, review in chat, posts approved items |
| `implement-issues` | "implement ENG-123" | readiness check, repo match, worktree, coding agent, verification, self-review, PR on approval |
| `doctor` | "doctor", "is my data fresh" | config, credentials, store and freshness, with fixes |
| `help` | "help" | the skills and the commands worth knowing |

Command aliases: `/morning`, `/midday`, `/eod` (radar scan, check, close), `/triage` (gardener), `/preflight` (doctor).

### Install

```sh
gh repo clone provident-cloud/em-harness ~/src/em-harness && ~/src/em-harness/scripts/bootstrap.sh
```

Installs `emh` (via uv), creates your instance home and store, sets up local semantic search (Ollama + `nomic-embed-text`; skip with `--no-search`) and the Claude Code plugin. Safe to re-run. `--dev` adds tests and git hooks; `emh self-update` upgrades; `bootstrap.sh --uninstall` removes everything except your data.

Then edit `~/.local/share/em-harness/config/harness.yaml`, run `emh config validate && emh collect`. See [docs/install.md](docs/install.md) for every step, flag and the troubleshooting notes.

## Design in one paragraph

Code in this repo, data in an instance home. Facts come from collectors into DuckDB; beliefs are typed rows with a source and an expiry instead of a free-form JSON file; scores and anomalies are computed in tested code; skills are thin and call the `emh` CLI; an MCP server is a pass-through over the same CLI. Anything that writes to an external system is a proposal a human approves.

## Quick start

After [installing](#install):

```sh
emh config validate                     # edit config/harness.yaml until this is clean
emh roster
emh collect                             # pull every configured source
emh doctor                              # install, config, credentials, store and freshness in one table
```

For development, `scripts/bootstrap.sh --dev` also enables the pre-commit leak check (`git config core.hooksPath tools/hooks`) and creates `.venv` with the `dev` and `search` extras; run the tests with `.venv/bin/python -m pytest -q`.

`emh capabilities` shows which store tables your configured sources fill, so skills can skip sections whose source you don't use.

Skills read `emh context <skill>` (radar, backlog, capacity, group-board, one-on-one, team-weekly, weekly-win, ritual) and write through `emh note`, `emh belief`, `emh delegate` and `emh backlog score`. See [docs/context.md](docs/context.md).

Add the real names and terms that must never be committed to `config/denylist.txt` in the instance home. The pre-commit hook blocks any staged line that contains one.
