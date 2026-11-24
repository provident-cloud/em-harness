# em-harness

An engine for an engineering manager's assistant. It collects what the team's tools already know (tickets, pull requests, chat, alerts, on-call), keeps a local store and a typed set of beliefs, and gives any agent harness a small, accurate context to write briefs, meeting agendas and weekly updates from.

**Status:** early. The instance-home split, leak guard, typed config, credential resolution, identity mapping, the DuckDB store, the collectors below, the notes log, typed beliefs, deterministic scoring and `emh context` exist. Skills are being built.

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
| `emh search index\|query\|status` | optional semantic index over notes, delegations, beliefs, weekly snapshots, briefs and reports; 1:1 notes only with `--include-private`. See [docs/search.md](docs/search.md) |

## Writes

Changes to a tracker are plans: a skill writes one, a person approves items, and `emh apply` executes only those, logging each to a `mutations` table. Items built from ingested text are approved one by one and never applied automatically; closing an issue needs a live read of its comments first. See [docs/plans.md](docs/plans.md).

## Design in one paragraph

Code in this repo, data in an instance home. Facts come from collectors into DuckDB; beliefs are typed rows with a source and an expiry instead of a free-form JSON file; scores and anomalies are computed in tested code; skills are thin and call the `emh` CLI; an MCP server is a pass-through over the same CLI. Anything that writes to an external system is a proposal a human approves.

## Quick start

```sh
pip install -e ".[dev]"
git config core.hooksPath tools/hooks   # pre-commit leak check
emh init --example                      # creates ~/.local/share/em-harness (or $EMH_HOME) with example config
emh config validate                     # edit config/harness.yaml until this is clean
emh roster
emh db init
emh collect                             # pull every configured source
emh doctor                              # config, credentials, store and freshness in one table
pytest -q
```

`emh capabilities` shows which store tables your configured sources fill, so skills can skip sections whose source you don't use.

Skills read `emh context <skill>` (radar, backlog, capacity, group-board, one-on-one, team-weekly, weekly-win, ritual) and write through `emh note`, `emh belief`, `emh delegate` and `emh backlog score`. See [docs/context.md](docs/context.md).

Add the real names and terms that must never be committed to `config/denylist.txt` in the instance home. The pre-commit hook blocks any staged line that contains one.
