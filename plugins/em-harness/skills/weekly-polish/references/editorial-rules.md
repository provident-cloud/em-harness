# Editorial rules for the weekly blog

Read in full before any polish pass. The rules exist because the failure modes are
predictable: invented impact, numbers nobody checked, and quiet people edited out.

## 1. Week-over-week check (always first)

For every figure with a previous-week value (changes merged, items completed, pages,
latency, SLO budget, backlog size, throughput):

1. Take last week's value from the snapshot (`emh snapshot show --week <prev> --json`).
2. Recompute the change: absolute delta `this - prev`, percent `(this - prev) / prev x 100`
   rounded to a whole percent, signed. `—` when last week is missing, zero or unchanged.
3. Fix any mismatch silently in the text.

Typical errors: a flipped sign, a boundary day counted twice, a stale number from an
earlier draft, a percentage against the wrong base.

## 2. Structure

- **Footnotes carry methodology, not names.** "Three engineers" or "external
  contributors", never a list of people.
- **Shipped vs next.** What Shipped holds only work merged, deployed or live by the
  reporting date. Anything that happened this week but sits in What's Next moves up.
- **Shoutouts.** Two or three sentences each, naming the person and one specific
  contribution. A shoutout that repeats a theme or roster highlight is rewritten onto a
  different detail of that person's week (a review, a catch, a scoping decision). It is
  cut only when no such detail exists in the notes or artifacts. Before cutting one, check
  when that person was last recognised in a published post (`emh search query "<name>
  shoutout"` when the search extra is installed); a dedup rule that keeps removing the
  same person is a systematic omission.
- **Roster.** Every active member keeps a row. A quiet row is valid. Highlights stay under
  ~30 words and do not restate a theme. Polish never removes a row or empties a cell.
- **Per-person cut check.** If one person's word count drops by more than 40% while the
  whole document drops by less, restore it and cut elsewhere.
- **In-Flight** opens with a summary paragraph before its table.

## 3. Sourcing

Every customer-impact claim and every count traces to a named source: a person who said
it, a note, a tracker item or a measurement. If the source cannot be named, cut the claim.

- A **Customer impact** line restates a problem a customer or user actually raised, or an
  outcome someone stated. It never starts from the change and reasons outward to who
  might benefit. A theme without a sourced impact gets no impact line.
- **Counts are checked against the thing counted** (items against the list, changes
  against the store, people against the roster). If a sentence says "four" and lists six,
  fix it.
- **Credit the person who did the work**, not whoever opened the change request; check
  notes for leave or handovers before trusting an author field.

### Work without an artifact

Scoping, design pushback, technical direction, reviews, unblocking another team and
vendor escalation are work, and they leave no change request.

- Never delete a sentence only because it has no linked artifact.
- Check the verb: an act verb (scoped, argued for, reviewed, redirected) is fine; a result
  verb (fixed, unblocked, improved) needs evidence. If it overclaims, downgrade the verb.
- Strip hedges that discount one person's work in public ("reportedly", "according to
  them", "self-reported").

## 4. Prose

- **Show, don't tell.** Remove editorializing ("an unusually clean week", "really
  impressive", "crushing it"); let the facts carry it.
- **Tense.** Present for live systems, past for completed work, future only in What's Next.
- **Lead with impact.** Open a theme with its strongest fact, not the process.
- **Publication tone.** Replace chat slang with plain words ("fire drill" → "urgent
  escalation", "sanity check" → "validation").
- **Progress framing.** Describe what was built, never who was late or blocking.
- **Brevity.** Collapse noun stacks, cut filler ("in order to", "it is worth noting"),
  prefer active voice.
- **Terms.** "Pages" for automated alerts that paged someone. Use the team's own words
  from config for iterations and labels. Avoid "leverage", "synergy", "utilize".

## 5. Format

- Headings no deeper than `###`; no `# Title` line (a canvas sets its own title).
- Tables have a `|---|` separator row and short cells.
- Bar charts are plain text with block characters, not inside a code fence.
- Bold for scoreboard values; em dashes for asides.

## 6. Too long

Over the hard limit, cut in this order until under it: repeated facts (keep the first
mention), process narration inside themes, Also This Week detail, Operations prose that
restates the tables, What's Next beyond five items. Never cut roster rows, a person's only
mention, or sourced impact lines.

## 7. Quality checklist

- [ ] Every WoW figure recomputed against last week's snapshot (or the gap is marked)
- [ ] Every customer-impact claim and count traces to a named source
- [ ] No theme carries an invented impact line
- [ ] Work credited to whoever did it
- [ ] No names in scoreboard footnotes
- [ ] What Shipped holds only shipped work; nothing from this week left in What's Next
- [ ] Shoutouts are 2-3 sentences and do not repeat themes or roster highlights
- [ ] Every active member has a roster row; nobody lost a disproportionate share of words
- [ ] In-Flight starts with a summary paragraph
- [ ] Tense correct; no editorializing, slang, hedges or blame framing
- [ ] `emh publish <file> --check` shows no errors
