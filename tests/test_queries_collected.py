"""Named queries over a store the real collectors filled from fixtures."""
from datetime import datetime, timezone

import pytest

from em_harness.storage import db, queries

from collector_kit import NOW, collector, make_ctx
from http_fake import fixture
from tracker_fixtures import route_linear
from test_collector_datadog import _route as route_datadog
from test_collector_pagerduty import _route as route_pagerduty
from test_collector_slack import _route as route_slack


def _route_github(fake):
    def open_prs(seen):
        v = seen.json["variables"]
        if v["name"] != "api":
            return fixture("github/empty_open.json")
        return fixture("github/open_api_page2.json" if v["after"] else "github/open_api_page1.json")
    fake.add("POST", "/graphql", open_prs, match=lambda s: "pullRequests(" in s.json["query"])
    fake.add("POST", "/graphql", lambda s: fixture("github/merged_api.json" if "repo:acme/api " in s.json["variables"]["q"]
                                                    else "github/empty_merged.json"),
             match=lambda s: "search(" in s.json["query"])


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("q")
    for name, route in [("linear", route_linear), ("github", _route_github), ("pagerduty", route_pagerduty),
                        ("slack", route_slack), ("datadog", route_datadog)]:
        ctx, fake = make_ctx(tmp)
        route(fake)
        res = collector(ctx, name).run()
        assert res.status == "ok", res.summary()
    conn = db.connect(ctx.home.db_path, read_only=True)
    yield conn
    conn.close()


def run(conn, name, **params):
    return queries.run(conn, name, **params)


def at(day, hour=0):
    return datetime(2026, 3, day, hour, tzinfo=timezone.utc)


def test_open_work(store):
    rows = {(r["assignee"], r["state_category"]): r["items"] for r in run(store, "open_work_by_assignee")}
    assert rows == {("alice", "in_progress"): 1, ("bob", "in_review"): 1, ("Mallory Stranger", "backlog"): 1}
    assert [r["key"] for r in run(store, "open_work_for_member", member="alice")] == ["ENG-1"]
    cur = {r["state_category"]: r["items"] for r in run(store, "cycle_current_by_category")}
    assert cur == {"in_progress": 1, "in_review": 1}


def test_projects(store):
    assert [r["name"] for r in run(store, "projects_at_risk")] == ["Query Engine Migration"]
    [slip] = run(store, "project_target_slips")
    assert (slip["name"], slip["slip_days"], slip["target_date_moves"]) == ("Public API v2", 30, 2)
    moves = run(store, "project_date_moves_since", since=datetime(2026, 2, 1, tzinfo=timezone.utc))
    assert [(m["name"], m["moved_days"]) for m in moves] == [("Public API v2", 30)]


def test_reviews(store):
    [waiting] = run(store, "reviews_awaiting", as_of=NOW, days=3)
    assert (waiting["number"], waiting["author"], waiting["age_days"], waiting["unreviewed"]) == (101, "alice", 8, False)
    assert run(store, "reviews_awaiting", as_of=NOW, days=10) == []
    assert [r["number"] for r in run(store, "reviews_requested_of", member="bob")] == [101]
    assert {r["reviewer"]: r["reviews"] for r in run(store, "review_load_since", since=at(1))} == {"alice": 1, "erin": 1}


def test_pages_and_oncall(store):
    [s] = run(store, "pages_summary_since", since=at(1))
    assert (s["pages"], s["genuine"], s["escalated"], s["open"], s["median_ack_sec"]) == (3, 2, 1, 1, 570)
    assert [(r["level"], r["member"]) for r in run(store, "oncall_now", as_of=NOW)] == [(1, "alice"), (2, "erin")]


def test_observability(store):
    # "Queue depth" is muted with no end date, so it stays muted
    assert [r["name"] for r in run(store, "monitors_muted", as_of=NOW)] == ["API p95 latency high", "Queue depth"]
    assert [r["value"] for r in run(store, "metric_series", key="api_5xx", since=at(1))] == [4.0, 0.0]


def test_chat_unanswered(store):
    rows = run(store, "chat_unanswered_since", since=at(3, 12))
    assert [(r["channel_key"], r["who"]) for r in rows] == [("triage", "bob"), ("triage", "UMALLORYEX"), ("team", "bob")]
