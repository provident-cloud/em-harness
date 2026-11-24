"""Meeting outcomes -> notes and delegations (`emh ritual capture`).

After a team ritual (kickoff, group sync, wrap-up) the manager approves a short
Markdown list of outcomes. This module parses it and records each outcome the
same way `emh note add` and `emh delegate add` would, so radar and the weekly
report pick them up. The format:

    ## Decisions
    - Ship the export behind a flag first (ENG-123) @alice
    ## Risks
    - Vendor API change may slip the import work @bob
    ## Kudos
    - @carol untangled the flaky deploy check
    ## Signals / ## Context
    - ...
    ## Action items
    - @bob: draft the rollout note for ENG-124, due friday
    - [ ] @alice: pair with erin on the test plan (due 2026-03-20)

Headings choose the flag; a `[flag]` prefix on a bullet overrides it (`- [risk] ...`).
`@name` tags people (roster id, handle or display name); work item keys such as
`ENG-123` are linked. An action item needs an owner (its first `@name`), may end
with `due <when>` (anything `emh delegate add --due` accepts), and becomes a
delegation; a checked `[x]` item is already done and is skipped.

Capture is all or nothing: every outcome is checked first, and one that cannot be
recorded (an action item without a known owner, an unreadable due date) stops
the capture before anything is written. The same file is never captured twice
for the same ritual unless forced.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import dates
from .home import Home
from .notes import delegations as dl
from .notes import intake

KINDS = ("kickoff", "sync", "wrapup")
NOTE_FLAGS = ("decision", "risk", "kudos", "signal", "context")
_HEADINGS = {
    "decision": "decision", "decisions": "decision",
    "risk": "risk", "risks": "risk", "slips": "risk", "blockers": "risk",
    "kudos": "kudos", "wins": "kudos", "shoutouts": "kudos", "wins and kudos": "kudos",
    "signal": "signal", "signals": "signal",
    "context": "context", "notes": "context", "background": "context",
    "action items": "action", "action item": "action", "actions": "action", "follow-ups": "action",
    "follow ups": "action", "todo": "action", "to do": "action",
}
_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*#*\s*$")
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)$")
_CHECK_RE = re.compile(r"^\[( |x|X)\]\s*")
_FLAG_RE = re.compile(r"^\[(decision|risk|kudos|signal|context|action)\]\s*", re.I)
_PERSON_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9][\w.-]*[A-Za-z0-9]|[A-Za-z0-9])")
_ISSUE_RE = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
_DUE_RE = re.compile(r"[\s,;(]+due:?\s+(?P<due>[^()]+?)\)?\s*\.?$", re.I)
_OWNER_PREFIX_RE = re.compile(r"^@[\w.-]+\s*(?::|—|-{1,2})\s*")


class CaptureError(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass
class Outcome:
    flag: str                     # one of NOTE_FLAGS, or "action"
    text: str
    line: int
    people: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    due: str | None = None
    done: bool = False

    @property
    def owner(self) -> str | None:
        return self.people[0] if self.people else None


def _heading_flag(title: str) -> str | None:
    key = re.sub(r"[^a-z0-9 -]+", " ", title.lower())
    key = " ".join(key.split())
    if key in _HEADINGS:
        return _HEADINGS[key]
    for word in key.split():
        if word in _HEADINGS:
            return _HEADINGS[word]
    return None


def parse(text: str) -> tuple[list[Outcome], list[str]]:
    """Outcomes in file order, plus warnings for bullets that belong to no section."""
    out: list[Outcome] = []
    warnings: list[str] = []
    section: str | None = None
    for n, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        if h := _HEADING_RE.match(raw):
            section = _heading_flag(h.group(1))
            continue
        b = _BULLET_RE.match(raw)
        if not b:
            if out and raw.startswith((" ", "\t")):
                out[-1].text = f"{out[-1].text} {raw.strip()}"   # continuation of the last bullet
            continue
        body = b.group(1).strip()
        done = False
        if c := _CHECK_RE.match(body):
            done = c.group(1).lower() == "x"
            body = body[c.end():]
        flag = section
        if f := _FLAG_RE.match(body):
            flag = f.group(1).lower()
            body = body[f.end():]
        if c := _CHECK_RE.match(body):
            done = done or c.group(1).lower() == "x"
            body = body[c.end():]
        if not body.strip():
            continue
        if flag is None:
            warnings.append(f"line {n}: not under a known heading and no [flag]; ignored: {body[:60]}")
            continue
        out.append(Outcome(flag=flag, text=body.strip(), line=n, done=done))
    for o in out:
        o.people = _PERSON_RE.findall(o.text)
        o.issues = list(dict.fromkeys(_ISSUE_RE.findall(o.text)))
        if o.flag == "action":
            if m := _DUE_RE.search(o.text):
                o.due = m.group("due").strip()
                o.text = o.text[:m.start()].rstrip()
            o.text = _OWNER_PREFIX_RE.sub("", o.text)
        o.text = _PERSON_RE.sub(lambda m: m.group(1), o.text).strip()
    return out, warnings


def digest(kind: str, text: str) -> str:
    norm = "\n".join(line.rstrip() for line in text.strip().splitlines())
    return hashlib.sha256(f"{kind}\n{norm}".encode()).hexdigest()[:16]


def ledger_path(home: Home) -> Path:
    return home.data / "rituals" / "captured.jsonl"


def already_captured(home: Home, key: str) -> dict[str, Any] | None:
    path = ledger_path(home)
    if not path.exists():
        return None
    for line in path.read_text().splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("digest") == key:
            return row
    return None


def check(outcomes: list[Outcome], *, lookup: Callable[[str], str | None], today) -> list[str]:
    """Problems that would stop a capture (nothing is written when there are any)."""
    problems = []
    for o in outcomes:
        if o.flag != "action" or o.done:
            continue
        if not o.owner:
            problems.append(f"line {o.line}: action item has no owner (start it with @name): {o.text[:60]}")
        elif lookup(o.owner) is None:
            problems.append(f"line {o.line}: action item owner {o.owner!r} is not on the roster")
        if o.due:
            try:
                dates.parse_due(o.due, today)
            except ValueError as e:
                problems.append(f"line {o.line}: {e}")
    return problems


def capture(home: Home, conn, text: str, *, kind: str, now: datetime, tz: str,
            lookup: Callable[[str], str | None], default_due_business_days: int = 2,
            group: str | None = None, force: bool = False, dry_run: bool = False) -> dict[str, Any]:
    if kind not in KINDS:
        raise CaptureError([f"ritual must be one of {', '.join(KINDS)}, got {kind!r}"])
    outcomes, warnings = parse(text)
    if not outcomes:
        raise CaptureError(["no outcomes found (bullets under Decisions, Risks, Kudos, Signals, Context "
                            "or Action items headings)"])
    today = dates.local_date(now, tz)
    problems = check(outcomes, lookup=lookup, today=today)
    if problems:
        raise CaptureError(problems)
    key = digest(kind + (f":{group}" if group else ""), text)
    prior = already_captured(home, key)
    if prior and not force:
        raise CaptureError([f"this outcome list was already captured at {prior.get('at')}; "
                            f"pass --force to record it again"])
    for o in outcomes:
        if o.flag == "kudos" and not o.people:
            warnings.append(f"line {o.line}: kudos without @name credits nobody")
        for p in o.people:
            if lookup(p) is None:
                warnings.append(f"line {o.line}: {p!r} is not on the roster; kept as typed")
    result: dict[str, Any] = {"ritual": kind, "group": group, "digest": key, "dry_run": dry_run,
                              "notes": [], "delegations": [], "skipped": [], "warnings": warnings}
    tags = ["ritual", f"ritual:{kind}"] + ([f"group:{group}"] if group else [])
    for o in outcomes:
        if o.flag == "action" and o.done:
            result["skipped"].append({"line": o.line, "text": o.text, "reason": "already done"})
            continue
        if dry_run:
            bucket = "delegations" if o.flag == "action" else "notes"
            result[bucket].append({"flag": o.flag, "text": o.text, "people": o.people, "issues": o.issues,
                                   "due": o.due})
            continue
        if o.flag == "action":
            d = dl.add(conn, assignee=o.owner, action=o.text, now=now, tz=tz, resolve=lookup, due=o.due,
                       default_business_days=default_due_business_days,
                       issue=o.issues[0] if o.issues else None, source=f"ritual:{kind}")
            result["delegations"].append(d)
        else:
            rec = intake.add(home, flag=o.flag, text=o.text, now=now, tz=tz, issues=o.issues, people=o.people,
                             resolve_person=lookup, tags=tags)
            result["notes"].append(rec)
    if dry_run:
        return result
    intake.sync(conn, home, tz)
    saved = _save_copy(home, text, kind=kind, group=group, day=today.isoformat())
    result["saved_to"] = str(saved)
    path = ledger_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"digest": key, "ritual": kind, "group": group, "at": now.isoformat(),
                            "notes": [n["id"] for n in result["notes"]],
                            "delegations": [d["id"] for d in result["delegations"]],
                            "copy": str(saved)}) + "\n")
    return result


def _save_copy(home: Home, text: str, *, kind: str, group: str | None, day: str) -> Path:
    """Keep the approved outcome list beside other briefs, so search can find it."""
    folder = home.data / "briefs" / "rituals"
    folder.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-z0-9]+", "-", (group or "").lower()).strip("-")
    stem = f"{day}-{kind}" + (f"-{slug}" if slug else "") + "-outcomes"
    path, n = folder / f"{stem}.md", 2
    while path.exists():
        path, n = folder / f"{stem}-{n}.md", n + 1
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return path
