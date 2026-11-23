"""Normalization every tracker collector shares, so `work_items` and `projects` mean
the same thing whether the rows came from Linear, GitHub Issues or Jira.

State. Each item keeps the tool's own state name in `state` and gets two
normalized columns:

    state_type      triage | backlog | unstarted | started | completed | canceled
    state_category  triage | backlog | todo | in_progress | in_review | done | canceled

`state_category` is the finer one: an item in a started state whose name is one
of the configured `review_states` is `in_review`.

Priority is 0 none, 1 urgent, 2 high, 3 medium, 4 low, whatever the tool calls it.

Projects get a derived red/amber/green (`derive_rag`) from dates and progress, so
a stale self-reported health cannot hold a slipping project green, and their
original target date is recovered from the recorded date moves.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable

STATE_TYPES = ("triage", "backlog", "unstarted", "started", "completed", "canceled")
STATE_CATEGORIES = ("triage", "backlog", "todo", "in_progress", "in_review", "done", "canceled")
CLOSED_TYPES = ("completed", "canceled")

_TYPE_TO_CATEGORY = {"triage": "triage", "backlog": "backlog", "unstarted": "todo", "started": "in_progress",
                     "completed": "done", "canceled": "canceled"}
CATEGORY_TO_TYPE = {"triage": "triage", "backlog": "backlog", "todo": "unstarted", "in_progress": "started",
                    "in_review": "started", "done": "completed", "canceled": "canceled"}

# Priority words used by common trackers and label schemes -> 1 urgent .. 4 low.
PRIORITY_WORDS = {
    "urgent": 1, "highest": 1, "critical": 1, "blocker": 1,
    "high": 2, "major": 2,
    "medium": 3, "normal": 3,
    "low": 4, "lowest": 4, "minor": 4, "trivial": 4,
}
DEFAULT_PRIORITY_LABELS = {
    "p0": 1, "p1": 2, "p2": 3, "p3": 4, "p4": 4,
    **{f"priority: {w}": n for w, n in PRIORITY_WORDS.items()},
    **{f"priority/{w}": n for w, n in PRIORITY_WORDS.items()},
}

STALE_HEALTH_DAYS = 14   # a self-reported health older than this no longer counts
AMBER_HORIZON_DAYS = 14  # a target this close with most work left is a risk
HEALTH = {"ontrack": "on_track", "on_track": "on_track", "atrisk": "at_risk", "at_risk": "at_risk",
          "offtrack": "off_track", "off_track": "off_track"}


def _fold(text: str | None) -> str:
    return (text or "").strip().casefold()


def category(state_type: str | None, state_name: str | None, review_states: Iterable[str] = ()) -> str | None:
    if state_type == "started" and _fold(state_name) in {_fold(r) for r in review_states}:
        return "in_review"
    return _TYPE_TO_CATEGORY.get(state_type or "")


def priority_from_name(name: str | None) -> int:
    return PRIORITY_WORDS.get(_fold(name), 0)


def priority_from_labels(labels: Iterable[str], overrides: dict[str, int] | None = None) -> int:
    """The most urgent priority any label maps to; 0 when none does."""
    table = {**DEFAULT_PRIORITY_LABELS, **{_fold(k): v for k, v in (overrides or {}).items()}}
    found = [table[_fold(lbl)] for lbl in labels if table.get(_fold(lbl))]
    return min(found) if found else 0


def category_from_labels(labels: Iterable[str], mapping: dict[str, str]) -> str | None:
    """The furthest-along workflow category any label maps to (for label-driven workflows)."""
    folded = {_fold(k): v for k, v in mapping.items()}
    hits = [folded[_fold(lbl)] for lbl in labels if _fold(lbl) in folded]
    return max(hits, key=STATE_CATEGORIES.index) if hits else None


def health(value: str | None) -> str | None:
    return HEALTH.get(_fold(value).replace(" ", "")) if value else None


def issue_counts(state_types: Iterable[str | None]) -> dict[str, int]:
    types = list(state_types)
    return {
        "issues_total": len(types),
        "issues_done": sum(t == "completed" for t in types),
        "issues_wip": sum(t == "started" for t in types),
        "issues_open": sum(t in ("triage", "backlog", "unstarted") for t in types),
    }


def to_date(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def derive_rag(*, status_type: str | None, target_date: date | None, progress: float | None, today: date,
               health: str | None = None, health_updated_at: datetime | None = None,
               has_health: bool = True) -> tuple[str, str]:
    """(red | amber | green | done, reason) from the project's dates and progress.

    Dates and progress override a self-report: an overdue project with real work
    left is red even if its lead says on track. Trackers without a health field
    pass has_health=False and are judged on dates and progress alone.
    """
    if status_type in CLOSED_TYPES:
        return "done", f"status {status_type}"
    pct = progress or 0.0
    overdue = target_date is not None and target_date < today
    if has_health and health == "off_track":
        return "red", "lead reported off track"
    if overdue and pct < 0.9:
        return "red", f"{(today - target_date).days}d past target at {round(pct * 100)}%"
    if has_health and health == "at_risk":
        return "amber", "lead reported at risk"
    if overdue:
        return "amber", f"{(today - target_date).days}d past target but {round(pct * 100)}% complete"
    if target_date is not None and (target_date - today).days <= AMBER_HORIZON_DAYS and pct < 0.75:
        return "amber", f"target in {(target_date - today).days}d at {round(pct * 100)}%"
    if target_date is None:
        return "amber", "no target date set"
    if has_health:
        if health is None:
            return "amber", "no health ever reported"
        if health_updated_at is None or (today - health_updated_at.date()).days > STALE_HEALTH_DAYS:
            return "amber", f"health not updated in over {STALE_HEALTH_DAYS}d"
    return "green", f"{round(pct * 100)}% with {(target_date - today).days}d to target"


def date_history(changes: list[dict[str, Any]], current: date | None) -> tuple[date | None, int]:
    """(first target date ever set, number of recorded moves) for one project.

    The earliest change's `from_date` is the date in place before anything moved;
    when the earliest change was the first assignment it has no `from_date`, and
    its `to_date` is the original. No changes at all: the current date is the original.
    """
    dated = [c for c in changes if c.get("changed_at") is not None]
    if not dated:
        return current, len(changes)
    first = min(dated, key=lambda c: c["changed_at"])
    return to_date(first.get("from_date")) or to_date(first.get("to_date")) or current, len(changes)


def apply_dates(row: dict[str, Any], changes: list[dict[str, Any]]) -> dict[str, Any]:
    """Fill first_target_date, target_date_moves, slip_days and accuracy_days."""
    target = row.get("target_date")
    first, moves = date_history(changes, target)
    row["first_target_date"] = first
    row["target_date_moves"] = moves
    row["slip_days"] = (target - first).days if target and first else None
    done = row.get("completed_at")
    row["accuracy_days"] = (done.date() - first).days if done and first else None
    return row


def group_meta(project_name: str | None, groups: Any) -> dict[str, Any]:
    """group_name and lead_secondary_id from groups.yaml, matched on the group name
    or its okr.project, ignoring case. Trackers model one lead; the second comes from here."""
    name = _fold(project_name)
    for g in getattr(groups, "groups", None) or []:
        names = {_fold(g.name), _fold(g.okr.project if g.okr else None)} - {""}
        if name and name in names:
            return {"group_name": g.name, "lead_secondary_id": g.leads.secondary}
    return {"group_name": None, "lead_secondary_id": None}


class SnapshotDateMoves:
    """Target-date moves for trackers that keep no history of them.

    Mixed into a collector that writes `projects` (snapshot) and
    `project_date_changes` (append): `read_previous` loads each project's last
    stored target date and recorded moves, and `date_moves` compares the fresh
    snapshot with them, returning one change row per project whose target moved.
    A project seen for the first time records nothing; its current date is its
    original date until it moves.
    """

    def read_previous(self, conn) -> None:
        self._prev_targets = {sid: t for sid, t in conn.execute(
            "SELECT source_id, target_date FROM projects WHERE source = ?", [self.name]).fetchall()}
        self._prev_changes: dict[str, list[dict[str, Any]]] = {}
        for pid, at, frm, to in conn.execute(
                "SELECT project_source_id, changed_at, from_date, to_date FROM project_date_changes "
                "WHERE source = ?", [self.name]).fetchall():
            self._prev_changes.setdefault(pid, []).append({"changed_at": at, "from_date": frm, "to_date": to})

    def date_moves(self, projects: list[dict[str, Any]]) -> list[dict[str, Any]]:
        prev_targets = getattr(self, "_prev_targets", {})
        prev_changes = getattr(self, "_prev_changes", {})
        now = self.now()
        new: list[dict[str, Any]] = []
        for p in projects:
            pid, target = p["source_id"], p.get("target_date")
            history = list(prev_changes.get(pid, []))
            if pid in prev_targets and prev_targets[pid] != target:
                change = {"project_source_id": pid, "changed_at": now,
                          "from_date": prev_targets[pid], "to_date": target}
                new.append(change)
                history.append(change)
            apply_dates(p, history)
        return new
