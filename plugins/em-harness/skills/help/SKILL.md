---
name: help
description: Quick reference for the em-harness skills and the `emh` CLI. Use for "help", "what can you do", "what skills do I have", "what commands are there", "how do I run", "remind me how", "where does my data live", or questions about command syntax.
---

# Help

Show the manager what they can ask for, and the few commands worth knowing. Keep it short; answer a specific question with the one relevant row instead of the whole page.

## Steps

1. If the question is about one skill or command, answer that only (the skill's own SKILL.md, or `emh <command> --help`).
2. Otherwise print the two tables below, then `emh paths` output (where the instance lives) and one line from `emh doctor` ("all ok" or the count of problems).
3. List the skills actually installed by reading the plugin's skills folder; rows below whose skill is missing are left out.

## Skills

| skill | ask for it with | what you get |
| --- | --- | --- |
| radar | "morning scan", "anything new", "close out the day", "weekly review", "standup" | the daily brief by tier, mid-day deltas, end-of-day carry list and prediction grading, weekly calibration |
| backlog-gardener | "triage the backlog", "backlog health", "plan the cycle with 6 weeks", "priority queue" | triage proposals, health report, cycle plan, priority review |
| capacity-review | "capacity review", "do we have room" | groups, projects, commitments, load, net capacity, decisions, pull list |
| group-board | "group board", "which projects are red" | group status and the project board with slip and accuracy |
| status-updates | "status updates", "post project health" | drafted project updates, reviewed in chat, posted on approval |
| implement-issues | "implement ENG-123", "what's agent-ready" | readiness check, worktree, coding agent, verification, PR on approval |
| doctor | "doctor", "is my data fresh" | config, credentials, store and freshness checks with fixes |
| help | "help" | this page |

Other skills in the plugin (team digests, 1:1 prep, meeting rituals, note capture, delegation) appear here when installed.

## Commands worth knowing

| command | what it does |
| --- | --- |
| `emh doctor [--for <skill>]` | is everything fit to run |
| `emh collect [<source>...]` | refresh the store from the configured tools |
| `emh context <skill> [--mode M]` | the computed inputs a skill reads |
| `emh note add --flag decision\|signal\|kudos\|risk\|cost\|context "…"` | capture something for radar, digests and the gardener |
| `emh delegate add <person> "<action>" --due friday` | track a hand-off; `emh delegate due` shows follow-ups |
| `emh belief add risk\|commitment\|prediction …` | record what you believe, with an expiry |
| `emh backlog watch list` | items radar keeps watching |
| `emh board --by group` | project board as a table |
| `emh plan list` / `emh plan show <plan>` | proposed writes waiting for approval |
| `emh plan approve <plan> --items i1 i2` then `emh apply <plan> [--dry-run]` | approve and execute proposed writes |
| `emh search query "…"` | semantic search over notes and reports (optional extra) |
| `emh backup` | snapshot the instance home |

## How it fits together

Collectors fill a local store from the team's tools; `emh context` computes what each skill needs; skills narrate and judge; anything that changes an external system is a plan a person approves before `emh apply` runs it. All team data lives in the instance home, never in the plugin.
