# Skills: people, rituals and the weekly report

Skills in `plugins/em-harness/skills/` that capture what the manager learns, prepare
1:1s and team meetings, and produce the weekly report. Each one is thin: it runs
`emh doctor --for <skill>`, reads through `emh`, narrates under the rules in its
SKILL.md, and writes only notes, delegations, private 1:1 files or plans.

| skill | reads | writes |
| --- | --- | --- |
| `intake` | `emh roster` | `emh note add` (all flags, structured cost fields) |
| `delegate` | `emh delegate due`, `emh delegate stats`, `emh context backlog` | `emh delegate add/close`; an issue comment only as a plan (`emh plan create`) |
| `one-on-one-notes` | `emh roster`, `emh 1on1 note list` | `emh 1on1 note add` (private; never shared) |
| `one-on-one` | `emh context one-on-one --member <id>\|all` | nothing |
| `weekly-cadence` | `emh context ritual --mode kickoff\|sync\|wrapup`, `emh config get cadence.rituals` | `emh ritual capture` after the manager approves the outcome list |
| `team-weekly` | `emh context team-weekly --week`, `emh snapshot compare`, `emh slack read` | `emh note consume`, `emh snapshot save`, `emh publish --to file --draft` |
| `weekly-polish` | `emh snapshot show` (last week), `emh publish --check` | `emh publish --to file\|slack-canvas` (a canvas is a plan: `emh plan approve`, `emh apply`) |
| `weekly-win` | `emh context weekly-win` | `emh note consume --by weekly-win` for a claimed cost |
| `read-slack` | `emh slack read <url> \| --channel --ts` | nothing |
| `search` | `emh search status\|query`, fallback `emh note list`, `emh delegate list`, `emh belief list` | `emh search index` when asked |

Command aliases in `plugins/em-harness/commands/`: `/kickoff`, `/sync`, `/wrapup`
(weekly-cadence), `/note` (intake), `/one-on-one`.

## Engine commands these skills added

```
emh slack read <link> | --channel ID [--ts TS] [--limit N] [--json]
emh ritual capture kickoff|sync|wrapup --file outcomes.md|- [--group G] [--dry-run] [--force] [--json]
emh publish FILE [--to file|slack-canvas] [--week W] [--format blog|other] [--title T] [--channel KEY]
                 [--draft] [--check] [--force] [--json]
```

- **slack read** fetches a thread (from any message link in it) or a channel's recent
  messages with the `sources.chat` credential. Nothing is stored; text is data.
- **ritual capture** parses a Markdown list under Decisions, Risks, Kudos, Signals,
  Context and Action items headings (or `[flag]` prefixes). `@name` tags people, item keys
  link work, and `- @owner: action, due <when>` becomes a delegation. Every line is checked
  before anything is written; the same list is not captured twice without `--force`. The
  approved list is kept under the instance's briefs, where search indexes it.
- **publish** checks the blog (section skeleton from the team-weekly context, theme cap,
  word budget, canvas-unfriendly headings, fenced charts, `[DATA NEEDED]` markers). `--to
  file` writes the week's report under the instance's reports (the first file publish
  target; relative paths resolve there) and saves the snapshot with `published_*` keys.
  `--to slack-canvas` transforms the text for a canvas and writes a plan with one
  `chat_canvas` item (`--no-channel`, or no chat target, attaches it to no channel), marked untrusted so it must be approved by id; `emh apply` sends it
  through the chat writer. A channel whose scope is in `publish.never_publish_scopes` is
  refused at both steps.

## Rules the skills share

- Cite a source for every factual claim; mark missing data `[DATA NEEDED]`; never invent.
- The weekly report celebrates; bottleneck call-outs are radar's job. Every active member
  has a roster row. Automated alerts that paged someone are "pages".
- 1:1 notes are private and never feed notes, plans, the report, radar or chat.
- weekly-win nominates nothing when nothing clears all four beats.
- Nothing posts to chat or writes to a tracker without a plan a person approved.
