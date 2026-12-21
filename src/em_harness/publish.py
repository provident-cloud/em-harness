"""Publishing the weekly report: deterministic checks, the chat-canvas transform,
and the writer `emh apply` uses for approved chat items (canvas or message).

`emh publish` never posts. `--to file` writes the report into the instance home;
`--to slack-canvas` writes a plan with one `chat_canvas` item that a person reads,
approves by id and applies. Either way the week's snapshot is saved, with where
and how it was published, so next week's comparison and polish read it back.

Checks are mechanical and cheap: the blog's `##` sections against the configured
skeleton, the theme cap, the word budget, headings a canvas cannot show, a title
line the canvas sets separately, bar charts inside code fences, and `[DATA NEEDED]`
markers still in the text. Editorial judgment stays with the skill.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from . import dates
from .collectors.http import HttpClient
from .trackers.protocol import TrackerWriteError, WriteResult, require_text

CHAT_ACTIONS = frozenset({"chat_canvas", "chat_message"})
NO_CHANNEL = "no-channel"   # chat_canvas target for a canvas attached to no channel
CHAT_TEXT_MAX = 40000   # chat.postMessage truncates longer text
CHAT_API = "https://slack.com/api"
WORDS_MIN, WORDS_MAX, WORDS_HARD = 1500, 3000, 3200
DATA_NEEDED = "[DATA NEEDED]"
_FENCE_RE = re.compile(r"^```[^\n]*\n(.*?)^```\s*$", re.M | re.S)
_BAR = "█"
_QUOTES = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})


@dataclass
class Finding:
    level: str      # error | warn
    message: str


def words(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9][\w'’.-]*", text))


def _is_chart(block: str) -> bool:
    lines = [ln for ln in block.splitlines() if ln.strip()]
    return bool(lines) and all(_BAR in ln or ln.rstrip().endswith(":") for ln in lines) and any(_BAR in ln for ln in lines)


def check(text: str, *, sections: Iterable[str] | None = None, max_themes: int | None = None,
          words_min: int = WORDS_MIN, words_max: int = WORDS_MAX, words_hard: int = WORDS_HARD) -> list[Finding]:
    """Mechanical problems with a report. `sections` (the blog skeleton) turns on the
    section, theme and word-budget checks."""
    out: list[Finding] = []
    lines = text.splitlines()
    first = next((ln for ln in lines if ln.strip()), "")
    if re.match(r"^#\s", first):
        out.append(Finding("warn", "starts with a '# ' title line; the canvas title is set separately"))
    deep = [ln for ln in lines if re.match(r"^#{4,}\s", ln)]
    if deep:
        out.append(Finding("warn", f"{len(deep)} heading(s) deeper than ###, which a canvas shows as plain text"))
    if any(_is_chart(m.group(1)) for m in _FENCE_RE.finditer(text)):
        out.append(Finding("warn", "a bar chart sits inside a code fence; leave it as plain text"))
    gaps = text.count(DATA_NEEDED)
    if gaps:
        out.append(Finding("warn", f"{gaps} {DATA_NEEDED} marker(s) remain; publish only if the gaps are acknowledged"))
    if sections is None:
        return out
    want = list(sections)
    found = [ln[3:].strip() for ln in lines if ln.startswith("## ")]
    if found != want:
        missing = [s for s in want if s not in found]
        extra = [s for s in found if s not in want]
        detail = []
        if missing:
            detail.append(f"missing {', '.join(missing)}")
        if extra:
            detail.append(f"unexpected {', '.join(extra)}")
        if not detail:
            detail.append("out of order")
        out.append(Finding("error", f"## sections must be {len(want)} in order ({' / '.join(want)}): "
                                    + "; ".join(detail)))
    if max_themes is not None and "What Shipped" in found:
        themes = _themes(lines, "What Shipped")
        if len(themes) > max_themes:
            out.append(Finding("error", f"What Shipped has {len(themes)} themes; the cap is {max_themes} "
                                        f"(fold the rest into 'Also This Week')"))
    n = words(text)
    if n > words_hard:
        out.append(Finding("error", f"{n} words is over the {words_hard}-word limit; cut before publishing"))
    elif n > words_max:
        out.append(Finding("warn", f"{n} words is over the {words_max}-word budget"))
    elif n < words_min:
        out.append(Finding("warn", f"{n} words; under {words_min} usually means a section is thin or missing"))
    return out


def _themes(lines: list[str], section: str) -> list[str]:
    inside, themes = False, []
    for ln in lines:
        if ln.startswith("## "):
            inside = ln[3:].strip() == section
        elif inside and ln.startswith("### "):
            name = ln[4:].strip()
            if name.lower() != "also this week":
                themes.append(name)
    return themes


def canvas_markdown(text: str) -> str:
    """The subset of Markdown a chat canvas renders: no title line (the canvas has
    its own), headings no deeper than ###, straight quotes, bar charts unfenced."""
    text = text.translate(_QUOTES)
    lines = text.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    if lines and re.match(r"^#\s", lines[0]):
        lines.pop(0)
        while lines and not lines[0].strip():
            lines.pop(0)
    lines = [re.sub(r"^#{4,}\s", "### ", ln) for ln in lines]
    body = "\n".join(lines)
    body = _FENCE_RE.sub(lambda m: m.group(1).rstrip("\n") if _is_chart(m.group(1)) else m.group(0), body)
    return body.rstrip() + "\n"


def default_title(team_name: str, week: str) -> str:
    return f"{team_name} — Week of {dates.parse_week(week):%m/%d}"


def output_dir(home, cfg) -> Path:
    """Where published files go: the first `publish.targets` entry of kind file
    (relative paths resolve under <home>/data/reports), else <home>/data/reports/weekly."""
    base = home.data / "reports"
    target = next((t for t in cfg.harness.publish.targets if t.kind == "file" and t.path), None)
    if target is None:
        return base / "weekly"
    p = Path(target.path).expanduser()
    return p if p.is_absolute() else base / p


def chat_target(cfg, key: str | None) -> Any:
    """The configured channel a canvas goes to: `key`, else the first chat publish target."""
    chat = cfg.harness.sources.chat
    if chat is None:
        raise ValueError("no sources.chat is configured")
    if key is None:
        t = next((t for t in cfg.harness.publish.targets if t.kind == "chat" and t.channel_key), None)
        if t is None:
            raise ValueError("no channel given, and no publish target of kind chat")
        key = t.channel_key
    channel = chat.channel(key)
    if channel is None:
        raise ValueError(f"no chat channel with key {key!r} (have: {', '.join(c.key for c in chat.channels)})")
    if channel.scope in cfg.harness.publish.never_publish_scopes:
        raise ValueError(f"channel {key!r} has scope {channel.scope!r}, which publish.never_publish_scopes forbids")
    return channel


def canvas_channel(cfg, key: str | None) -> Any:
    """Like `chat_target`, but a canvas may have no channel: None when `key` is NO_CHANNEL,
    or when no key is given and there is no chat publish target."""
    if cfg.harness.sources.chat is None:
        raise ValueError("no sources.chat is configured")
    if key == NO_CHANNEL:
        return None
    if key is None and not any(t.kind == "chat" and t.channel_key for t in cfg.harness.publish.targets):
        return None
    return chat_target(cfg, key)


# ------------------------------------------------------------------ apply side


class ChatWriter:
    """Sends approved chat plan items: `chat_canvas` creates a canvas, `chat_message`
    posts a message (optionally into a thread). Never retried."""
    kind = "slack"

    def __init__(self, client: HttpClient, *, cfg, dry_run: bool = False):
        self.client = client
        self.cfg = cfg
        self.dry_run = dry_run
        self.requests: list[dict[str, Any]] = []

    def run(self, action: str, target: str, params: dict[str, Any]) -> WriteResult:
        if action not in CHAT_ACTIONS:
            raise TrackerWriteError(f"the chat writer does not handle {action!r}")
        try:
            resolve = canvas_channel if action == "chat_canvas" else chat_target
            channel = resolve(self.cfg, target)
        except ValueError as e:
            raise TrackerWriteError(str(e)) from None
        if action == "chat_canvas":
            path, result_key = "/canvases.create", "canvas_id"
            payload: dict[str, Any] = {
                "title": require_text(params.get("title"), "canvas title"),
                "document_content": {"type": "markdown", "markdown": require_text(params.get("body"), "canvas body")}}
            if channel is not None:
                payload["channel_id"] = channel.id
        else:
            text = require_text(params.get("text"), "message text")
            if len(text) > CHAT_TEXT_MAX:
                raise TrackerWriteError(f"message text is {len(text)} characters; the limit is {CHAT_TEXT_MAX}")
            path, result_key = "/chat.postMessage", "ts"
            payload = {"channel": channel.id, "text": text, "mrkdwn": True,
                       "unfurl_links": False, "unfurl_media": False}
            if params.get("thread_ts"):
                payload["thread_ts"] = str(params["thread_ts"])
        start = len(self.requests)
        self.requests.append({"method": "POST", "url": self.client.url(path), "json": payload})
        detail: dict[str, Any] = {"channel": target}
        if not self.dry_run:
            body = self.client.request("POST", path, json=payload, retry=False).json() or {}
            if not body.get("ok"):
                raise TrackerWriteError(f"{path.lstrip('/')}: {body.get('error') or 'unknown error'}")
            detail[result_key] = body.get(result_key)
        return WriteResult(changed=True, detail=detail, requests=self.requests[start:])


CanvasWriter = ChatWriter   # the name before chat_message existed


class RoutingWriter:
    """One writer for `emh apply`: chat actions go to the chat writer, the rest to
    the tracker writer. Both append to one request list, in the order sent."""

    def __init__(self, tracker, chat):
        self.tracker, self.chat = tracker, chat
        self.requests: list[dict[str, Any]] = []
        for w in (tracker, chat):
            if w is not None:
                self.requests.extend(w.requests)
                w.requests = self.requests

    def _for(self, action: str):
        w = self.chat if action in CHAT_ACTIONS else self.tracker
        if w is None:
            raise TrackerWriteError(f"no writer is configured for {action!r}")
        return w

    def run(self, action: str, target: str, params: dict[str, Any]) -> WriteResult:
        return self._for(action).run(action, target, params)

    def __getattr__(self, name: str):   # get_issue, get_comments, state_category: tracker reads
        tracker = self.__dict__.get("tracker")
        if tracker is None:
            raise TrackerWriteError(f"no tracker writer for {name}")
        return getattr(tracker, name)
