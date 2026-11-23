"""A scriptable collector for framework tests. No network, no real tool."""
from __future__ import annotations

from datetime import datetime, timezone

from em_harness.collectors import Collector, Fetched

T0 = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)


def review(repo: str, number: int, author: str = "alice-a") -> dict:
    return {"source_id": f"{repo}#{number}", "repo": repo, "number": number, "title": f"change {number}",
            "author_raw": author, "review_state": "review_required", "is_draft": False,
            "requested_reviewers": ["bobbrown"], "created_at": T0, "url": f"https://example.com/{repo}/{number}"}


class FakeCode(Collector):
    """Serves sources.code (kind github). One unit per configured repo.

    `plan` maps a repo to a list of review rows, or to an exception to raise.
    Repos missing from the plan return no rows.
    """
    name = "fake_code"
    section = "code"
    kind = "github"
    tables = {"code_reviews": "snapshot", "metric_points": "append"}
    unit_column = {"code_reviews": "repo"}

    plan: dict = {}
    seen: list = []
    on_fetch = None

    def units(self):
        return list(self.settings.repos)

    def fetch(self, unit, since, cursor):
        type(self).seen.append((unit, since, cursor))
        if type(self).on_fetch:
            type(self).on_fetch()
        step = type(self).plan.get(unit, [])
        if isinstance(step, BaseException):
            raise step
        for r in step:
            r["author_id"] = self.member(r.get("author_raw"))
        points = [{"key": "open_reviews", "ts": T0, "dims_json": {"repo": unit}, "value": float(len(step))}]
        return Fetched({"code_reviews": step, "metric_points": points}, cursor=f"cur-{unit}")


class FakeTracker(Collector):
    """Serves sources.tracker (kind linear) with a single unit; pages may be empty."""
    name = "fake_tracker"
    section = "tracker"
    kind = "linear"
    tables = {"work_items": "snapshot"}
    empty_ok = frozenset({"work_items"})
    max_age_minutes = 60

    rows: list = []

    def fetch(self, unit, since, cursor):
        return Fetched({"work_items": list(type(self).rows)})


class FakeSplit(Collector):
    """Units feed different tables: unit `items` -> work_items, unit `cycles` -> work_cycles,
    unit `projects` -> projects (rows tagged with team keys in a list column)."""
    name = "fake_split"
    section = "observability"
    kind = "datadog"
    tables = {"work_items": "snapshot", "work_cycles": "snapshot", "projects": "snapshot"}
    unit_column = {"projects": "team_keys[]"}

    plan: dict = {}
    previous: list = []

    def units(self):
        return list(type(self).plan) or ["items"]

    def read_previous(self, conn):
        type(self).previous.append(conn.execute("SELECT count(*) FROM work_items").fetchone()[0])

    def fetch(self, unit, since, cursor):
        step = type(self).plan.get(unit)
        if isinstance(step, BaseException):
            raise step
        table = {"items": "work_items", "cycles": "work_cycles"}.get(unit, "projects")
        return Fetched({table: list(step or [])})
