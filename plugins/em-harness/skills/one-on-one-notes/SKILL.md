---
name: one-on-one-notes
description: Privately capture 1:1 meeting notes or a transcript for one team member, with a structured summary (action items, themes, growth, concerns, wins, quotes) kept beside the verbatim text. Use when the manager says "log 1:1", "1:1 notes", "capture my 1:1 with alice", "save this transcript", or pastes a meeting transcript for a team member. Never posted, never fed to shared outputs.
---

# One-on-one notes

Private capture. The text and summary go to the instance's private 1:1 area and
nowhere else. The only thing any other skill ever sees is the latest summary's open
action items and themes, through `emh 1on1 note latest` in 1:1 prep.

## Preflight

```
emh doctor --for one-on-one-notes
```

## Inputs

`one-on-one-notes <name> [file]`

- No name: show the roster (`emh roster`, members only) and the usage line, then stop.
- Resolve the name to one roster id. No match or several: show the roster and stop.
- The text is the pasted transcript or notes, or the file the manager names. If the
  manager gives a link to a meeting-notes service, ask for the raw text instead; do not
  fetch it.

## Summarize

Write a summary JSON from the text alone. Every item must be grounded in something said;
leave a list empty rather than infer.

```json
{
  "action_items": [{"owner": "<roster id or manager id>", "text": "<next action>", "done": false}],
  "themes": ["<substantive topic, one line>"],
  "growth": {"strengths": ["..."], "development": ["..."]},
  "concerns": ["<blocker, frustration, morale, trajectory>"],
  "wins": ["..."],
  "quotes": ["\"verbatim\" or (paraphrase) clearly marked"]
}
```

- Action items need a clear owner and a next action. Manager-side items go to the
  manager's id, the engineer's to theirs; skip vague intentions.
- Themes: the 3-7 substantive topics, not small talk.
- Quotes are verbatim, or labelled as paraphrase.

Show the summary to the manager and apply corrections before saving.

## Save

Write the text and the summary to temporary files outside any repository, then:

```
emh 1on1 note add <member> --file <transcript.txt> --summary <summary.json> [--date YYYY-MM-DD]
```

A second session on the same day is kept as its own file. Delete the temporary copies
afterwards.

## Confirm

Report counts only, never content: the date saved, action items (how many for the
manager, how many for the engineer), themes, and the source (pasted or a file name).
`emh 1on1 note list <member>` shows past sessions by date and count.

## Privacy rules

- 1:1 content never goes into notes (`emh note add`), delegations, beliefs, plans, chat,
  the tracker, the weekly report, radar or any shared output. A manager-owned action item
  that should be tracked is the manager's call to delegate separately.
- Do not quote 1:1 content back outside this session's private conversation.
- Nothing here is indexed for search unless the manager runs the index with
  `--include-private` on purpose.

## Arguments

$ARGUMENTS
