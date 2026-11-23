"""Every tracker collector must produce the same canonical shape and meaning.

Each tracker's fixtures describe the same five items, in that tool's own format:

    1  in progress, urgent, alice, Bug, in the "Public API v2" project
    2  in review, high, bob, Feature, in the "Public API v2" project
    3  done, medium, carol, Bug
    4  canceled, low, unassigned, Tech Debt
    5  backlog, no priority, assigned to someone not on the roster

Skills read work_items and projects without knowing which tracker wrote them,
so this test is the guarantee that they can.
"""
from datetime import date
import re

import pytest

from em_harness.collectors import tracker as tk

from collector_kit import collector, example_raw, make_ctx, q
from tracker_fixtures import (GITHUB_ISSUES_TRACKER, JIRA_TRACKER, route_github_issues, route_jira,
                              route_linear)

EXPECTED = {
    1: {"state_category": "in_progress", "priority": 1, "assignee_id": "alice", "label": "Bug", "project": "Public API v2"},
    2: {"state_category": "in_review", "priority": 2, "assignee_id": "bob", "label": "Feature", "project": "Public API v2"},
    3: {"state_category": "done", "priority": 3, "assignee_id": "carol", "label": "Bug", "project": None},
    4: {"state_category": "canceled", "priority": 4, "assignee_id": None, "label": "Tech Debt", "project": None},
    5: {"state_category": "backlog", "priority": 0, "assignee_id": None, "label": None, "project": None},
}
ESTIMATES = {1: 3.0, 2: 2.0, 3: 1.0, 4: None, 5: None}
ROSTER = {"dana", "alice", "bob", "carol", "erin", "frank"}

TRACKERS = {
    # name: (tracker config or None for the example's, secrets, router, has estimates, has cycles)
    "linear": (None, {}, route_linear, True, True),
    "github_issues": (GITHUB_ISSUES_TRACKER, {"cmd:gh auth token": "t"}, route_github_issues, False, False),
    "jira": (JIRA_TRACKER, {}, route_jira, True, True),
}


@pytest.fixture(params=sorted(TRACKERS))
def collected(request, tmp_path):
    name = request.param
    tracker, secrets, route, has_estimates, has_cycles = TRACKERS[name]
    raw = example_raw()
    if tracker is not None:
        raw["sources"]["tracker"] = dict(tracker)
    ctx, fake = make_ctx(tmp_path, raw, secrets=secrets)
    route(fake)
    res = collector(ctx, name).run()
    assert res.status == "ok", res.summary()
    return name, ctx, has_estimates, has_cycles


def _number(key: str) -> int:
    return int(re.split(r"[-#]", key)[-1])


def test_items_have_the_canonical_shape(collected):
    name, ctx, _, _ = collected
    rows = q(ctx, "SELECT * FROM work_items")
    assert len(rows) == 5
    for r in rows:
        assert r["source"] == name
        for col in ("source_id", "key", "team_key", "title", "state", "url", "created_at", "updated_at"):
            assert r[col] is not None, (name, r["key"], col)
        assert r["state_type"] in tk.STATE_TYPES
        assert r["state_category"] in tk.STATE_CATEGORIES
        assert tk.CATEGORY_TO_TYPE[r["state_category"]] == r["state_type"]
        assert r["priority"] in range(5)
        assert isinstance(r["labels"], list)
        assert r["assignee_id"] is None or r["assignee_id"] in ROSTER
        assert (r["completed_at"] is not None) == (r["state_category"] == "done")
        assert (r["canceled_at"] is not None) == (r["state_category"] == "canceled")


def test_items_mean_the_same_thing(collected):
    name, ctx, has_estimates, _ = collected
    rows = {_number(r["key"]): r for r in q(ctx, "SELECT * FROM work_items")}
    assert set(rows) == set(EXPECTED)
    for n, want in EXPECTED.items():
        r = rows[n]
        got = {"state_category": r["state_category"], "priority": r["priority"],
               "assignee_id": r["assignee_id"], "project": r["project"]}
        assert got == {k: want[k] for k in got}, (name, n)
        if want["label"]:
            assert want["label"] in r["labels"], (name, n)
        assert r["estimate"] == (ESTIMATES[n] if has_estimates else None), (name, n)
    # an off-roster assignee keeps the tool's raw value and resolves to nobody
    assert rows[5]["assignee_raw"] and rows[5]["assignee_id"] is None


def test_project_links_resolve(collected):
    name, ctx, _, _ = collected
    projects = {p["source_id"]: p for p in q(ctx, "SELECT * FROM projects")}
    linked = q(ctx, "SELECT project, project_id FROM work_items WHERE project_id IS NOT NULL")
    assert linked, name
    for r in linked:
        assert r["project_id"] in projects, (name, r)
        assert projects[r["project_id"]]["name"] == r["project"]
    api = next(p for p in projects.values() if p["name"] == "Public API v2")
    assert api["target_date"] == date(2026, 4, 30)
    for p in projects.values():
        assert p["rag"] in ("red", "amber", "green", "done") and p["rag_reason"]
        assert p["status_type"] in ("backlog", "planned", "started", "paused", "completed", "canceled")
        assert p["issues_total"] >= p["issues_done"] + p["issues_wip"] + p["issues_open"]  # canceled count only in total
        assert p["first_target_date"] is not None or p["target_date"] is None


def test_cycle_links_resolve(collected):
    name, ctx, _, has_cycles = collected
    cycles = {c["number"]: c for c in q(ctx, "SELECT * FROM work_cycles")}
    numbers = {r["cycle_number"] for r in q(ctx, "SELECT cycle_number FROM work_items")} - {None}
    if not has_cycles:
        assert not cycles and not numbers
        return
    assert numbers and numbers <= set(cycles), name
    current = [c for c in cycles.values() if c["is_current"]]
    assert len(current) == 1
    in_current = q(ctx, "SELECT key FROM work_items WHERE cycle_number = ?", current[0]["number"])
    assert {_number(r["key"]) for r in in_current} == {1, 2}
