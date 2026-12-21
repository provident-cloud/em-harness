# Plans: proposed writes

Nothing in em-harness changes an external system on its own. A skill that wants a
change (label a stale issue, close a duplicate, post a project update) writes a
**plan**; a person reads and approves it; `emh apply` executes what was approved.

```
skill ──> plan file ──> emh plan show ──> emh plan approve ──> emh apply [--dry-run]
          <home>/data/plans/<timestamp>-<skill>.json                │
                                                                    └─> mutations table
```

## Commands

```
emh plan create --skill <s> --items FILE|-   # write a plan from a JSON list of items
emh plan list
emh plan show <plan> [--json]                # <plan> is a path or a plan id
emh plan edit <plan> --item i2 --set body=@draft.md --set health=at_risk
emh plan approve <plan> [--items i1 i3] [--by alice]
emh apply <plan> [--dry-run] [--items ...] [--include-unapproved (dry run only)]
emh tracker comments ENG-123 [--plan <plan> --item i3] [--json]
emh status-updates draft [--ttl 7d] [--json]
```

## Plan file

```json
{
  "schema_version": 1,
  "id": "20260310T120000Z-gardener",
  "skill": "gardener",
  "tracker": "linear",
  "created_at": "2026-03-10T12:00:00Z",
  "expires_at": "2026-03-17T12:00:00Z",
  "summary": "stale sweep",
  "context": {},
  "items": [{
    "id": "i1",
    "action": "set_state",
    "target": "ENG-123",
    "params": {"category": "canceled"},
    "rationale": "no activity in 90 days",
    "provenance": {"skill": "gardener", "derived_from_untrusted_text": false},
    "preconditions": [{"state_category_in": ["backlog", "triage"]}],
    "needs": [],
    "evidence": null,
    "comments_read_at": null,
    "approval": null,
    "status": "proposed",
    "applied_at": null,
    "result": null
  }]
}
```

| action | target | params (required, *optional*) |
| --- | --- | --- |
| `comment` | issue | `body` |
| `delete_own_comment` | issue | `comment_id` |
| `add_labels` / `remove_labels` | issue | `labels` |
| `set_state` | issue | one of `category` (triage, backlog, todo, in_progress, in_review, done, canceled) or `state` (a name) |
| `set_priority` | issue | `priority` (0 none, 1 urgent .. 4 low) |
| `set_assignee` | issue | `assignee` (roster id or handle; null unassigns) |
| `set_due_date` | issue | `due_date` (YYYY-MM-DD or null) |
| `set_project` | issue | `project` (null clears), *`milestone`* |
| `create_issue` | team, repository or project key | `title`, *`body labels priority assignee state project milestone due_date`* |
| `project_update` | project name | `body`, *`health target_date`* |
| `initiative_update` | initiative name or URL | `body`, *`health`* |
| `chat_canvas` | chat channel key, or `no-channel` | `title`, `body` (Markdown; written by `emh publish --to slack-canvas`, sent by the chat writer) |
| `chat_message` | chat channel key | `text` (Slack mrkdwn, at most 40,000 characters), *`thread_ts`* (reply in that thread); sent by the chat writer, never retried, refused for a channel whose scope is in `publish.never_publish_scopes` |

Preconditions are checked against the live issue just before the write:
`state_category_in`, `labels_include`, `labels_exclude`.

## Rules

- **Approval.** Only approved items run. An approval records who, when, and a digest
  of the item's action, target, params and preconditions; an item edited after
  approval is refused until approved again. `emh plan edit` withdraws approval.
- **Untrusted items.** An item built from ingested text (ticket, chat or document
  text) has `derived_from_untrusted_text: true`, and an item that does not say is
  treated the same way. A blanket `emh plan approve` skips them; each must be named
  with `--items` after a person has read it. Nothing applies them automatically.
- **Needs.** An item with unfilled `needs` cannot be approved.
- **Expiry.** A plan expires (default 7 days, `--ttl`). Expired plans are neither
  approved nor applied.
- **Closing.** A `set_state` that closes or cancels (by category, or by a state name
  in that category) is refused unless the item's comments were read live inside
  the plan's lifetime: `emh tracker comments <ID> --plan <plan> --item <id>`.
- **never_post.** A status update to a project or initiative listed in
  `cadence.status_updates.never_post` is refused at apply time too.
- **Idempotency.** Every attempt is a row in the `mutations` table (plan, item,
  action, target, request, result, approver, time). An item with an `ok` or `noop`
  row, or marked applied in the file, is never sent again.
- **Dry run.** `--dry-run` performs the reads (so ids resolve), prints every write
  request exactly as it would be sent, and records nothing.

## Writers

`emh apply` drives the writer for `sources.tracker`, authenticated the same way
as its collector.

| operation | Linear | Jira | GitHub Issues |
| --- | --- | --- | --- |
| comments: read, post, delete own | yes | yes | yes |
| labels (merged, never dropped) | yes | yes | yes (must exist) |
| state | by category or name | through transitions | close / reopen + `state_labels` |
| priority | yes | default scheme | through priority labels |
| assignee (via roster handles) | email / tracker handle | user search | `handles.github` |
| due date | yes | yes | not supported |
| project / milestone | project + milestone | parent epic | repository milestone |
| create issue | yes | yes | yes |
| project / initiative update | yes | not supported | not supported |

Writers never delete an issue or a project, refuse empty bodies, resolve names to
ids with an error that lists what exists, refuse ambiguous names, send nothing
when nothing would change, and never retry a write.

## Status updates

`emh status-updates draft` reads the collected `projects` table and
`cadence.status_updates` and decides per project: `post`, `wrap-up`, `paused`,
`not-started`, `other-team` (lead not on the roster and not in `also_post`),
`bucket`, `closed`, `never`. Projects to post get a `project_update` item whose
health comes from the red/amber/green recomputed as of the draft day from dates,
progress and any self-reported health (`scoring/capacity.project_rag`; green
on_track, amber at_risk, red off_track), falls back to the value stored at ingest
when the project has no status, or is left in `needs`; `evidence.rag_now` says
which; the body is always in `needs`. With `rollup` set,
an `initiative_update` item carries the worst project health. The skill drafts each
body from the item's `evidence`, fills it with `emh plan edit`, shows the person
every draft, and approves each by id once they agree.
