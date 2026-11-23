# em-harness

An engine for an engineering manager's assistant. It collects what the team's tools already know (tickets, pull requests, chat, alerts, on-call), keeps a local store and a typed set of beliefs, and gives any agent harness a small, accurate context to write briefs, meeting agendas and weekly updates from.

**Status:** early. The instance-home split and the leak guard exist; collectors, the belief store and skills are being built.

## Design in one paragraph

Code in this repo, data in an instance home. Facts come from collectors into DuckDB; beliefs are typed rows with a source and an expiry instead of a free-form JSON file; scores and anomalies are computed in tested code; skills are thin and call the `emh` CLI; an MCP server is a pass-through over the same CLI. Anything that writes to an external system is a proposal a human approves.

## Quick start

```sh
pip install -e ".[dev]"
git config core.hooksPath tools/hooks   # pre-commit leak check
emh init                                # creates ~/.local/share/em-harness (or $EMH_HOME)
emh paths
pytest -q
```

Add the real names and terms that must never be committed to `config/denylist.txt` in the instance home. The pre-commit hook blocks any staged line that contains one.
