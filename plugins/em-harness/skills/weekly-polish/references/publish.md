# Publishing the weekly blog

`emh publish` is the only publishing path. It checks the text, writes it where the
config says, saves the week's snapshot, and for a chat canvas writes a plan instead of
posting.

## Targets

| `--to` | what happens | where |
| --- | --- | --- |
| `file` | the text is written as the week's published report | the first `publish.targets` entry of kind `file` (relative paths under the instance's reports folder), else the default reports folder |
| `slack-canvas` | the text is transformed for a canvas and put in a plan item `chat_canvas` | channel `--channel KEY`, else the first `publish.targets` entry of kind `chat`, else no channel; `--no-channel` forces none |

A channel whose scope is listed in `publish.never_publish_scopes` is refused at publish
time and again at apply time.

## Canvas transform (done by the engine)

- the leading `# Title` line is dropped; the canvas gets `--title`, default
  `<team name> — Week of MM/DD` (Monday of the week)
- headings deeper than `###` become `###`
- curly quotes become straight quotes
- bar charts inside code fences are unfenced; real code stays fenced

Everything else (tables with `|---|`, bold, italics, links, `---` dividers, lists) is kept.
Avoid checkboxes in a canvas; readers can toggle them.

## Steps

1. `emh publish <polished.md> --check` shows no errors.
2. The manager says to publish, and which target.
3. Run `emh publish <polished.md> --to <target> --week <W>`.
4. For a canvas: `emh plan show <plan>`; the manager reads the body; approve the item by
   id (`emh plan approve <plan> --items i1`); optionally `emh apply <plan> --dry-run`; then
   `emh apply <plan>`. A plan expires after its time to live; publish again if it does.
5. Report the path or the canvas result and that the snapshot was saved.

When the canvas cannot be created (no chat credential, an API error), the file copy of the
canvas text that publish wrote is the handoff: give the manager its path and the title to
use when creating the canvas by hand.

## Length

The budget is about 2,000-3,000 words. Over 3,200 is an error the check reports; cut using
the order in `editorial-rules.md` and check again. Under 1,500 usually means a thin or
missing section: compare against the skeleton.

## After publishing

The snapshot keys `published_via`, `published_file`, `published_title` and
`published_words` record the post. When a canvas is applied later, the manager may mark it
with `emh snapshot set --week <W> published true`. Announcing the post in a channel is a
separate request from the manager; never do it as part of publishing.
