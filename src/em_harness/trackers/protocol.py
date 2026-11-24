"""The write side of a tracker: one interface for Linear, Jira and GitHub Issues.

Writers are only ever driven by `emh apply` (approved plan items) and by
`emh tracker comments` (a live read). Each operation takes the target first
(an issue key such as `ENG-123`, a project, an initiative, or for `create_issue`
the team / repository / project to file into) and keyword params matching the
plan item's `params`.

Guardrails every writer keeps:

- Nothing deletes an issue or a project. Closing is a state change. The one delete
  is `delete_own_comment`, which refuses a comment the authenticated user did not
  write.
- Label changes are merges: add is a union with the current labels and remove a
  difference, so labels the plan does not name are never dropped.
- Empty comment, update and issue bodies are refused before any request.
- Names (labels, states, projects, milestones, people) resolve to ids with an
  error that lists what exists when they do not, and an ambiguous name is refused
  rather than guessed.
- A write that would change nothing sends nothing.
- In dry-run mode reads still happen, so ids resolve, and every mutating request
  is recorded exactly as it would be sent, but not sent.

An operation a tracker's API cannot express raises NotSupported.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..collectors.http import HttpClient
from ..collectors.tracker import HEALTH
from ..config.schema import Person
from ..identity import Identity

PRIORITIES = (0, 1, 2, 3, 4)  # none, urgent, high, medium, low
HEALTH_VALUES = ("on_track", "at_risk", "off_track")
CLEAR = frozenset({"", "none", "null", "-", "unassigned"})


class TrackerWriteError(RuntimeError):
    pass


class NotSupported(TrackerWriteError):
    pass


@dataclass
class WriteResult:
    changed: bool
    detail: dict[str, Any] = field(default_factory=dict)
    requests: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class IssueView:
    key: str
    state: str | None
    state_category: str | None
    labels: list[str]
    assignee_raw: str | None
    priority: int | None = None


class TrackerWriter(Protocol):
    kind: str
    dry_run: bool
    requests: list[dict[str, Any]]

    def get_issue(self, target: str) -> IssueView: ...
    def get_comments(self, target: str) -> list[dict[str, Any]]: ...
    def state_category(self, target: str, state: str) -> str | None: ...
    def comment(self, target: str, *, body: str) -> dict: ...
    def delete_own_comment(self, target: str, *, comment_id: str) -> dict: ...
    def add_labels(self, target: str, *, labels: list[str]) -> dict: ...
    def remove_labels(self, target: str, *, labels: list[str]) -> dict: ...
    def set_state(self, target: str, *, category: str | None = None, state: str | None = None) -> dict: ...
    def set_priority(self, target: str, *, priority: int) -> dict: ...
    def set_assignee(self, target: str, *, assignee: str | None) -> dict: ...
    def set_due_date(self, target: str, *, due_date: str | None) -> dict: ...
    def set_project(self, target: str, *, project: str | None, milestone: str | None = None) -> dict: ...
    def create_issue(self, target: str, *, title: str, **params: Any) -> dict: ...
    def project_update(self, target: str, *, body: str, health: str | None = None,
                       target_date: str | None = None) -> dict: ...
    def initiative_update(self, target: str, *, body: str, health: str | None = None) -> dict: ...
    def run(self, action: str, target: str, params: dict[str, Any]) -> WriteResult: ...


# ------------------------------------------------------------------ validation


def require_text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TrackerWriteError(f"refusing an empty {what}; nothing was sent")
    return value


def check_priority(value: Any) -> int:
    if isinstance(value, bool) or value not in PRIORITIES:
        raise TrackerWriteError(f"priority must be 0 (none) to 4 (low), got {value!r}")
    return value


def parse_day(value: Any, what: str = "date") -> str | None:
    """YYYY-MM-DD, or None for one of the clear words."""
    if value is None or (isinstance(value, str) and value.strip().lower() in CLEAR):
        return None
    text = str(value).strip()
    try:
        if len(text) != 10:
            raise ValueError
        dt.date.fromisoformat(text)
    except ValueError:
        raise TrackerWriteError(f"{what} must be YYYY-MM-DD or none, got {value!r}") from None
    return text


def canonical_health(value: Any) -> str | None:
    if value is None:
        return None
    key = str(value).strip().replace("-", "_").replace(" ", "_")
    out = HEALTH.get(key) or HEALTH.get(key.lower())
    if out is None:
        raise TrackerWriteError(f"health must be one of {', '.join(HEALTH_VALUES)}, got {value!r}")
    return out


def check_labels(labels: Any) -> list[str]:
    if isinstance(labels, str):
        labels = [labels]
    if not isinstance(labels, list) or not labels or not all(isinstance(x, str) and x.strip() for x in labels):
        raise TrackerWriteError(f"labels must be a non-empty list of names, got {labels!r}")
    return [x.strip() for x in labels]


def pick_one(candidates: list[dict], what: str, wanted: str, available: list[str]) -> dict:
    if not candidates:
        listing = ", ".join(sorted(available)) or "(none)"
        raise TrackerWriteError(f"no {what} named {wanted!r}; available: {listing}")
    if len(candidates) > 1:
        raise TrackerWriteError(f"{len(candidates)} {what}s match {wanted!r}; refusing to guess")
    return candidates[0]


def fold(text: str | None) -> str:
    return (text or "").strip().casefold()


# ------------------------------------------------------------------ base


class BaseWriter:
    """Shared plumbing. Subclasses override the operations their API supports."""
    kind = ""

    def __init__(self, client: HttpClient, *, settings: Any, identity: Identity, dry_run: bool = False):
        self.client = client
        self.settings = settings
        self.identity = identity
        self.dry_run = dry_run
        self.requests: list[dict[str, Any]] = []

    def _mutate(self, method: str, path: str, *, json: Any = None, fake: Any = None) -> Any:
        """Send one mutating request, or record it without sending in dry-run mode.
        Writes are never retried: a 5xx does not prove the write did not land."""
        self.requests.append({"method": method, "url": self.client.url(path), "json": json})
        if self.dry_run:
            return fake
        return self.client.request(method, path, json=json, retry=False).json()

    def _unsupported(self, action: str) -> NotSupported:
        return NotSupported(f"{self.kind} does not support {action}")

    def person(self, raw: str) -> Person:
        pid = self.identity.lookup(raw)
        person = self.identity.person(pid) if pid else None
        if person is None:
            raise TrackerWriteError(f"{raw!r} is not on the roster (use a roster id, handle or display name)")
        return person

    def run(self, action: str, target: str, params: dict[str, Any]) -> WriteResult:
        fn = getattr(self, action, None)
        if fn is None or action.startswith("_") or action in ("run", "person"):
            raise TrackerWriteError(f"unknown action {action!r}")
        start = len(self.requests)
        detail = fn(target, **params) or {}
        sent = self.requests[start:]
        return WriteResult(changed=bool(sent), detail=detail, requests=sent)

    # Default: not supported. Subclasses override what their API can do.
    def get_issue(self, target: str) -> IssueView:
        raise self._unsupported("get_issue")

    def get_comments(self, target: str) -> list[dict[str, Any]]:
        raise self._unsupported("get_comments")

    def state_category(self, target: str, state: str) -> str | None:
        raise self._unsupported("set_state by name")

    def comment(self, target: str, *, body: str) -> dict:
        raise self._unsupported("comment")

    def delete_own_comment(self, target: str, *, comment_id: str) -> dict:
        raise self._unsupported("delete_own_comment")

    def add_labels(self, target: str, *, labels: list[str]) -> dict:
        raise self._unsupported("add_labels")

    def remove_labels(self, target: str, *, labels: list[str]) -> dict:
        raise self._unsupported("remove_labels")

    def set_state(self, target: str, *, category: str | None = None, state: str | None = None) -> dict:
        raise self._unsupported("set_state")

    def set_priority(self, target: str, *, priority: int) -> dict:
        raise self._unsupported("set_priority")

    def set_assignee(self, target: str, *, assignee: str | None) -> dict:
        raise self._unsupported("set_assignee")

    def set_due_date(self, target: str, *, due_date: str | None) -> dict:
        raise self._unsupported("set_due_date")

    def set_project(self, target: str, *, project: str | None, milestone: str | None = None) -> dict:
        raise self._unsupported("set_project")

    def create_issue(self, target: str, *, title: str, **params: Any) -> dict:
        raise self._unsupported("create_issue")

    def project_update(self, target: str, *, body: str, health: str | None = None,
                       target_date: str | None = None) -> dict:
        raise self._unsupported("project_update")

    def initiative_update(self, target: str, *, body: str, health: str | None = None) -> dict:
        raise self._unsupported("initiative_update")
