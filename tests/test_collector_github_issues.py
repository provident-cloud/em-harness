from datetime import date, datetime, timezone

from collector_kit import NOW, collector, example_raw, make_ctx, q
from http_fake import fixture
from tracker_fixtures import GITHUB_ISSUES_TRACKER, route_github_issues


def _ctx(tmp_path, now=NOW, **tracker):
    raw = example_raw()
    raw["sources"]["tracker"] = {**GITHUB_ISSUES_TRACKER, **tracker}
    return make_ctx(tmp_path, raw, now=now, secrets={"cmd:gh auth token": "gh-login-token"})


def test_issues_map_to_work_items(tmp_path):
    ctx, fake = _ctx(tmp_path)
    route_github_issues(fake)
    res = collector(ctx, "github_issues").run()
    assert res.status == "ok", res.summary()
    items = {r["key"]: r for r in q(ctx, "SELECT * FROM work_items")}
    assert sorted(items) == ["api#1", "api#2", "api#3", "api#4", "api#5"]  # the pull request is skipped
    one = items["api#1"]
    assert (one["state_category"], one["state_type"], one["priority"]) == ("in_progress", "started", 1)
    assert (one["assignee_id"], one["project"], one["team_key"]) == ("alice", "Public API v2", "api")
    assert "Bug" in one["labels"]
    assert (items["api#2"]["state_category"], items["api#2"]["priority"]) == ("in_review", 2)
    assert (items["api#3"]["state_category"], items["api#3"]["assignee_id"]) == ("done", "carol")
    assert items["api#3"]["completed_at"] == datetime(2026, 3, 5, 14, tzinfo=timezone.utc)
    assert (items["api#4"]["state_category"], items["api#4"]["canceled_at"] is not None) == ("canceled", True)
    assert (items["api#5"]["state_category"], items["api#5"]["assignee_id"]) == ("backlog", None)


def test_request_shape(tmp_path):
    ctx, fake = _ctx(tmp_path)
    route_github_issues(fake)
    collector(ctx, "github_issues").run()
    closed = [s for s in fake.calls("/issues") if s.q("state") == "closed"][0]
    assert closed.q("since") == "2026-02-17T12:00:00+00:00"
    assert closed.headers["Authorization"] == "Bearer gh-login-token"
    assert len([s for s in fake.calls("/issues") if s.q("state") == "open"]) == 2  # followed the Link header


def test_milestones_become_projects(tmp_path):
    ctx, fake = _ctx(tmp_path)
    route_github_issues(fake)
    collector(ctx, "github_issues").run()
    projects = {r["name"]: r for r in q(ctx, "SELECT * FROM projects")}
    assert set(projects) == {"Public API v2", "Winter cleanup"}  # the long-closed one is outside the window
    api = projects["Public API v2"]
    assert (api["target_date"], api["status_type"], api["team_keys"]) == (date(2026, 4, 30), "started", ["api"])
    assert (api["issues_total"], api["issues_done"], api["issues_wip"], api["issues_open"]) == (3, 1, 2, 0)
    assert api["rag"] == "green" and api["health"] is None
    assert api["group_name"] == "Public API v2"
    assert projects["Winter cleanup"]["rag"] == "done"
    item = q(ctx, "SELECT project_id FROM work_items WHERE key = 'api#1'")[0]
    assert item["project_id"] == api["source_id"]


def test_due_date_moves_are_detected_between_runs(tmp_path):
    ctx, fake = _ctx(tmp_path)
    route_github_issues(fake)
    collector(ctx, "github_issues").run()
    assert q(ctx, "SELECT count(*) AS n FROM project_date_changes")[0]["n"] == 0

    moved = fixture("github_issues/milestones.json")
    moved[0]["due_on"] = "2026-05-15T07:00:00Z"
    fake.routes.clear()
    route_github_issues(fake, milestones=moved)
    collector(ctx, "github_issues").run()
    [change] = q(ctx, "SELECT * FROM project_date_changes")
    assert (change["from_date"], change["to_date"]) == (date(2026, 4, 30), date(2026, 5, 15))
    assert change["changed_at"] == NOW
    api = q(ctx, "SELECT * FROM projects WHERE name = 'Public API v2'")[0]
    assert (api["first_target_date"], api["target_date_moves"], api["slip_days"]) == (date(2026, 4, 30), 1, 15)

    collector(ctx, "github_issues").run()  # no further move: nothing new recorded, history kept
    assert q(ctx, "SELECT count(*) AS n FROM project_date_changes")[0]["n"] == 1
    assert q(ctx, "SELECT slip_days FROM projects WHERE name = 'Public API v2'")[0]["slip_days"] == 15


def test_repos_default_to_code_repos(tmp_path):
    ctx, _ = _ctx(tmp_path, repos=[])
    assert collector(ctx, "github_issues").units() == ["api", "web", "ingest", "infra"]


def test_open_issue_never_reads_as_done(tmp_path):
    ctx, fake = _ctx(tmp_path, state_labels={"status: done": "done"})
    issues = fixture("github_issues/open_page2.json")
    issues[0]["labels"] = [{"name": "status: done"}]
    fake.add("GET", "/repos/acme/api/issues", lambda s: [] if s.q("state") == "closed" else issues)
    fake.add("GET", "/repos/acme/api/milestones", [])
    collector(ctx, "github_issues").run()
    assert q(ctx, "SELECT state_category FROM work_items")[0]["state_category"] == "todo"
