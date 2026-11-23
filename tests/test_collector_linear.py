from datetime import date, datetime, timezone

from collector_kit import collector, make_ctx, q
from tracker_fixtures import route_linear


def _run(tmp_path, **kw):
    ctx, fake = make_ctx(tmp_path)
    route_linear(fake, **kw)
    return ctx, fake, collector(ctx, "linear").run()


def test_issues(tmp_path):
    ctx, fake, res = _run(tmp_path)
    assert res.status == "ok", res.summary()
    items = {r["key"]: r for r in q(ctx, "SELECT * FROM work_items")}
    assert list(sorted(items)) == ["ENG-1", "ENG-2", "ENG-3", "ENG-4", "ENG-5"]
    one = items["ENG-1"]
    assert (one["state"], one["state_type"], one["state_category"]) == ("In Progress", "started", "in_progress")
    assert (one["priority"], one["estimate"], one["assignee_id"], one["labels"]) == (1, 3.0, "alice", ["Bug"])
    assert (one["project"], one["project_id"], one["cycle_number"]) == ("Public API v2", "proj-api-v2", 7)
    assert one["due_date"] == date(2026, 3, 20) and one["team_key"] == "ENG"
    assert items["ENG-2"]["state_category"] == "in_review" and items["ENG-2"]["parent_key"] == "ENG-1"
    assert items["ENG-2"]["assignee_id"] == "bob"
    assert items["ENG-3"]["state_category"] == "done" and items["ENG-3"]["assignee_id"] == "carol"
    assert items["ENG-4"]["state_category"] == "canceled" and items["ENG-4"]["assignee_id"] is None
    five = items["ENG-5"]
    assert (five["assignee_raw"], five["assignee_id"], five["labels"]) == ("Mallory Stranger", None, [])


def test_issue_filter_uses_team_key_and_lookback(tmp_path):
    ctx, fake, _ = _run(tmp_path)
    issue_calls = [s for s in fake.seen if "query Issues" in s.json["query"]]
    assert len(issue_calls) == 2  # two pages
    flt = issue_calls[0].json["variables"]["filter"]
    assert flt["team"] == {"key": {"eq": "ENG"}}
    assert flt["or"][1] == {"updatedAt": {"gte": "2026-02-17T12:00:00+00:00"}}  # 21 days before NOW
    assert issue_calls[0].headers["Authorization"] == "test-token"


def test_cycles(tmp_path):
    ctx, _, _ = _run(tmp_path)
    cycles = {r["number"]: r for r in q(ctx, "SELECT * FROM work_cycles")}
    assert [n for n, r in cycles.items() if r["is_current"]] == [7]
    assert cycles[7]["scope_history"] == "[6, 7]" and cycles[7]["team_key"] == "ENG"


def test_projects_rag_dates_and_groups(tmp_path):
    ctx, _, _ = _run(tmp_path)
    projects = {r["source_id"]: r for r in q(ctx, "SELECT * FROM projects")}
    assert set(projects) == {"proj-api-v2", "proj-qe"}  # the other team's project is skipped
    api = projects["proj-api-v2"]
    assert (api["health"], api["rag"]) == ("on_track", "green")
    assert (api["first_target_date"], api["target_date"]) == (date(2026, 3, 31), date(2026, 4, 30))
    assert (api["target_date_moves"], api["slip_days"], api["accuracy_days"]) == (2, 30, None)
    assert (api["lead_id"], api["group_name"]) == ("carol", "Public API v2")
    assert (api["issues_total"], api["issues_done"], api["issues_wip"], api["issues_open"]) == (4, 1, 2, 1)
    assert api["last_update_body"] == "Beta endpoints are in review."
    qe = projects["proj-qe"]
    # a stale self-report of "on track" does not hold an overdue project green
    assert (qe["rag"], qe["rag_reason"]) == ("red", "9d past target at 60%")
    assert (qe["group_name"], qe["lead_secondary_id"], qe["lead_id"]) == ("Query Engine Migration", "bob", "alice")
    assert (qe["issues_total"], qe["issues_done"]) == (4, 2)  # the overflow page replaced the first
    assert (qe["first_target_date"], qe["slip_days"]) == (date(2026, 3, 1), 0)
    assert sorted(qe["team_keys"]) == ["DATA", "ENG"]

    ms = {r["name"]: r for r in q(ctx, "SELECT * FROM project_milestones")}
    assert (ms["Beta"]["issues_total"], ms["Beta"]["issues_done"], ms["Beta"]["issues_wip"]) == (2, 1, 1)
    assert (ms["GA"]["issues_open"], ms["GA"]["target_date"]) == (1, date(2026, 4, 30))

    moves = q(ctx, "SELECT * FROM project_date_changes ORDER BY changed_at")
    assert [(m["from_date"], m["to_date"]) for m in moves] == [(None, date(2026, 3, 31)),
                                                              (date(2026, 3, 31), date(2026, 4, 30))]
    assert moves[1]["changed_at"] == datetime(2026, 2, 20, 15, tzinfo=timezone.utc)


def test_projects_failure_keeps_previous_and_is_partial(tmp_path):
    ctx, fake, res = _run(tmp_path)
    assert res.status == "ok"
    fake.routes.clear()
    route_linear(fake, history_error=(500, {"errors": "boom"}))
    res = collector(ctx, "linear").run()
    assert res.status == "partial"
    assert {u.unit: u.status for u in res.units} == {"issues": "ok", "cycles": "ok", "projects": "error"}
    assert len(q(ctx, "SELECT * FROM projects")) == 2
    assert len(q(ctx, "SELECT * FROM project_date_changes")) == 2


def test_unknown_team_key_fails_cycles(tmp_path):
    ctx, fake = make_ctx(tmp_path)
    route_linear(fake)
    fake.routes.insert(0, type(fake.routes[0])("POST", "/graphql", {"data": {"teams": {"nodes": []}}},
                                               match=lambda s: "query Cycles" in s.json["query"]))
    res = collector(ctx, "linear").run()
    assert res.status == "partial"
    assert "no team with key 'ENG'" in [u for u in res.units if u.unit == "cycles"][0].error
