from datetime import datetime, timezone

import pytest

from em_harness.collectors.pagerduty import escalation

from collector_kit import collector, example_raw, make_ctx, q
from http_fake import fixture


def _route(fake, log_error=None):
    fake.add("GET", "/incidents", lambda s: fixture(
        "pagerduty/incidents_page2.json" if s.q("offset") != "0" else "pagerduty/incidents_page1.json"))
    def logs(seen):
        num = seen.path.split("/")[2][-3:]
        if log_error is not None and num == "043":
            return log_error
        return fixture(f"pagerduty/log_entries_{num}.json")
    fake.add("GET", "/log_entries", logs)
    fake.add("GET", "/oncalls", fixture("pagerduty/oncalls.json"))


@pytest.fixture
def run(tmp_path):
    def go(raw=None, **route):
        ctx, fake = make_ctx(tmp_path, raw)
        _route(fake, **route)
        return ctx, fake, collector(ctx, "pagerduty").run()
    return go


def test_pages_with_escalation_and_noise(run):
    ctx, fake, res = run()
    assert res.status == "ok", res.summary()
    pages = {p["number"]: p for p in q(ctx, "SELECT * FROM pages")}
    assert sorted(pages) == [41, 42, 43]
    p41 = pages[41]
    assert (p41["assignee_id"], p41["first_assignee"], p41["ack_by"], p41["ack_latency_sec"]) == \
        ("alice", "Alice Anders", "Bob Brown", 17 * 60)
    assert (p41["escalated"], p41["escalation_count"], p41["escalated_to"]) == (True, 1, ["Bob Brown"])
    assert (p41["resolved_by"], p41["service"], p41["noise_reason"]) == ("Bob Brown", "Acme API", None)
    p42 = pages[42]
    assert p42["noise_reason"] == "scheduled self-test, never actionable"  # example config noise rule
    assert p42["resolved_at"] == datetime(2026, 3, 9, 10, 5, tzinfo=timezone.utc)  # from the log
    assert (p42["escalated"], p42["assignee_id"]) == (False, None)
    p43 = pages[43]
    assert (p43["status"], p43["assignee_raw"], p43["assignee_id"], p43["acked_at"]) == \
        ("triggered", "Outside Responder", None, None)


def test_request_shape(run):
    ctx, fake, _ = run()
    first = fake.calls("/incidents")[0]
    assert first.query["statuses[]"] == ["triggered", "acknowledged", "resolved"]
    assert first.query["service_ids[]"] == ["PEXAMPLE1"]
    assert first.q("since") == "2026-02-08T12:00:00+00:00"  # 30-day window
    assert first.headers["Authorization"] == "Token token=test-token"
    assert [s.q("offset") for s in fake.calls("/incidents")] == ["0", "2"]  # advances by items received


def test_shifts(run):
    ctx, fake, _ = run()
    shifts = q(ctx, "SELECT * FROM oncall_shifts ORDER BY starts_at, level")
    assert [(s["member_id"], s["level"], s["schedule_id"]) for s in shifts] == \
        [("alice", 1, "PEXAMPLE2"), ("erin", 2, None), ("bob", 1, "PEXAMPLE2")]  # duplicate collapsed
    assert shifts[1]["ends_at"] is None
    call = fake.calls("/oncalls")[0]
    assert call.query["schedule_ids[]"] == ["PEXAMPLE2"]
    assert call.q("until") == "2026-03-24T12:00:00+00:00"


def test_failed_log_fetch_fails_pages_unit_only(run):
    ctx, fake, res = run()
    fake.routes.clear()
    _route(fake, log_error=(500, {"error": "boom"}))
    res = collector(ctx, "pagerduty").run()
    assert res.status == "partial"
    assert {u.unit: u.status for u in res.units} == {"pages": "error", "shifts": "ok"}
    assert len(q(ctx, "SELECT * FROM pages")) == 3  # previous snapshot kept


def test_units_follow_config(tmp_path):
    raw = example_raw()
    raw["sources"]["paging"]["schedule_ids"] = []
    ctx, _ = make_ctx(tmp_path, raw)
    assert collector(ctx, "pagerduty").units() == ["pages"]


def test_escalation_with_no_entries():
    out = escalation([], None)
    assert out["first_assignee"] is None and out["escalated_to"] == [] and out["escalated"] is False
