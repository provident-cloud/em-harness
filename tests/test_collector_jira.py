import base64
from datetime import date

from collector_kit import NOW, collector, example_raw, make_ctx, q
from http_fake import Route, fixture
from tracker_fixtures import JIRA_TRACKER, route_jira

SECRETS = {"env:EXAMPLE_JIRA_TOKEN": "api-token", "env:EXAMPLE_JIRA_EMAIL": "dana@example.com"}


def _ctx(tmp_path, **tracker):
    raw = example_raw()
    raw["sources"]["tracker"] = {**JIRA_TRACKER, **tracker}
    return make_ctx(tmp_path, raw, secrets=SECRETS)


def test_issues(tmp_path):
    ctx, fake = _ctx(tmp_path)
    route_jira(fake)
    res = collector(ctx, "jira").run()
    assert res.status == "ok", res.summary()
    items = {r["key"]: r for r in q(ctx, "SELECT * FROM work_items")}
    assert sorted(items) == ["ENG-1", "ENG-2", "ENG-3", "ENG-4", "ENG-5"]  # the epic is a project, not an item
    one = items["ENG-1"]
    assert (one["state_category"], one["priority"], one["estimate"], one["assignee_id"]) == ("in_progress", 1, 3.0, "alice")
    assert (one["project"], one["project_id"], one["parent_key"], one["cycle_number"]) == \
        ("Public API v2", "10100", "ENG-100", 7)
    assert one["url"] == "https://acme.atlassian.net/browse/ENG-1"
    two = items["ENG-2"]
    assert (two["state_category"], two["assignee_id"], two["cycle_number"]) == ("in_review", "bob", 7)
    assert (items["ENG-3"]["state_category"], items["ENG-3"]["completed_at"] is not None) == ("done", True)
    assert (items["ENG-4"]["state_type"], items["ENG-4"]["state_category"]) == ("canceled", "canceled")
    five = items["ENG-5"]
    assert (five["state_type"], five["state_category"], five["priority"], five["assignee_id"]) == \
        ("backlog", "backlog", 0, None)


def test_request_shape(tmp_path):
    ctx, fake = _ctx(tmp_path)
    route_jira(fake)
    collector(ctx, "jira").run()
    first = fake.calls("/search/jql")[0]
    assert first.json["jql"] == ('project = "ENG" AND (statusCategory != Done OR updated >= "2026-02-17") '
                                 'ORDER BY updated DESC')
    assert "customfield_10016" in first.json["fields"]
    assert first.headers["Authorization"] == "Basic " + base64.b64encode(b"dana@example.com:api-token").decode()
    assert [s.json.get("nextPageToken") for s in fake.calls("/search/jql") if "Epic" not in s.json["jql"]
            and not s.json["jql"].startswith("parent")] == [None, "token-page-2"]


def test_sprints(tmp_path):
    ctx, fake = _ctx(tmp_path)
    route_jira(fake)
    collector(ctx, "jira").run()
    cycles = {r["number"]: r for r in q(ctx, "SELECT * FROM work_cycles")}
    assert sorted(cycles) == [6, 7, 8]  # the long-closed sprint is outside the history window
    assert [n for n, c in cycles.items() if c["is_current"]] == [7]
    assert fake.calls("/rest/agile/1.0/board")[0].q("projectKeyOrId") == "ENG"



def _boards(fake, *boards):
    """Route the board list ahead of route_jira's single scrum board (first match wins)."""
    values = [{"id": i, "name": f"board {i}", "type": t} for i, t in boards]
    fake.routes.insert(0, Route("GET", "/rest/agile/1.0/board",
                                {"startAt": 0, "maxResults": 50, "isLast": True, "values": values}))


def test_sprints_on_team_managed_boards(tmp_path):
    ctx, fake = _ctx(tmp_path)
    route_jira(fake)
    _boards(fake, (1, "scrum"), (2, "simple"), (3, "simple"), (4, "kanban"))
    fake.add("GET", "/rest/agile/1.0/board/2/sprint", {"startAt": 0, "isLast": True, "values": [
        {"id": 20, "name": "Team Sprint 3", "state": "active",
         "startDate": "2026-03-02T00:00:00.000Z", "endDate": "2026-03-16T00:00:00.000Z"}]})
    fake.add("GET", "/rest/agile/1.0/board/3/sprint",
             (400, {"errorMessages": ["The board does not support sprints"]}))
    res = collector(ctx, "jira").run()
    assert res.status == "ok", res.summary()
    cycles = {r["number"]: r for r in q(ctx, "SELECT * FROM work_cycles")}
    assert sorted(cycles) == [6, 7, 8, 20]  # board 3 has sprints turned off: none, and no failure
    assert cycles[20]["is_current"] and cycles[20]["name"] == "Team Sprint 3"
    assert fake.calls("/rest/agile/1.0/board")[0].q("type") is None
    assert not fake.calls("/rest/agile/1.0/board/4/sprint")  # kanban boards are never asked


def test_sprint_error_on_scrum_board_is_partial(tmp_path):
    ctx, fake = _ctx(tmp_path)
    route_jira(fake)
    fake.routes.insert(0, Route("GET", "/rest/agile/1.0/board/1/sprint", (400, {"errorMessages": ["bad"]})))
    res = collector(ctx, "jira").run()
    assert res.status == "partial", res.summary()

def test_epics_become_projects(tmp_path):
    ctx, fake = _ctx(tmp_path)
    route_jira(fake)
    collector(ctx, "jira").run()
    projects = {r["name"]: r for r in q(ctx, "SELECT * FROM projects")}
    api = projects["Public API v2"]
    assert (api["source_id"], api["status_type"], api["lead_id"], api["target_date"]) == \
        ("10100", "started", "carol", date(2026, 4, 30))
    assert (api["issues_total"], api["issues_done"], api["issues_wip"]) == (3, 1, 2)
    assert api["rag"] == "green"
    qe = projects["Query Engine Migration"]
    assert (qe["rag"], qe["group_name"], qe["lead_secondary_id"]) == ("red", "Query Engine Migration", "bob")
    children = [s for s in fake.calls("/search/jql") if s.json["jql"].startswith("parent in")]
    assert children[0].json["jql"] == 'parent in ("ENG-100", "ENG-101")'


def test_target_field_and_date_moves(tmp_path):
    ctx, fake = _ctx(tmp_path, field_map={"target_date": "customfield_10500"})
    epics = fixture("jira/epics.json")
    epics["issues"][0]["fields"]["customfield_10500"] = "2026-05-10"
    route_jira(fake, epics=epics)
    collector(ctx, "jira").run()
    assert q(ctx, "SELECT target_date FROM projects WHERE source_id = '10100'")[0]["target_date"] == date(2026, 5, 10)
    epics["issues"][0]["fields"]["customfield_10500"] = "2026-06-01"
    collector(ctx, "jira").run()
    [move] = q(ctx, "SELECT * FROM project_date_changes")
    assert (move["project_source_id"], move["from_date"], move["to_date"], move["changed_at"]) == \
        ("10100", date(2026, 5, 10), date(2026, 6, 1), NOW)


def test_jira_needs_account_and_token(tmp_path):
    from em_harness import config
    raw = example_raw()
    raw["sources"]["tracker"] = {k: v for k, v in JIRA_TRACKER.items() if k not in ("account", "credential")}
    raw["sources"]["tracker"]["field_map"] = {"points": "customfield_1"}
    from conftest import write_harness
    write_harness(tmp_path, raw)
    errors, _ = config.validate(tmp_path / "config")
    assert "harness.yaml: sources.tracker.account: required for kind 'jira'" in errors
    assert "harness.yaml: sources.tracker.credential: required for kind 'jira'" in errors
    assert any("field_map.points: unknown field" in e for e in errors)
