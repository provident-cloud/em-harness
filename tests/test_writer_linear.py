import pytest

from em_harness import config
from em_harness.collectors.http import HttpClient
from em_harness.identity import Identity
from em_harness.collectors.linear import ENDPOINT
from em_harness.trackers.linear_writer import LinearWriter
from em_harness.trackers.protocol import TrackerWriteError

from conftest import EXAMPLES
from http_fake import FakeTransport

ISSUE = {
    "id": "uuid-eng-7", "identifier": "ENG-7", "priority": 3, "dueDate": None,
    "state": {"id": "st-todo", "name": "Todo", "type": "unstarted"},
    "team": {"id": "team-eng", "key": "ENG", "name": "Engineering"},
    "assignee": None, "project": None, "projectMilestone": None,
    "labels": {"nodes": [{"id": "lb-bug", "name": "Bug"}, {"id": "lb-ui", "name": "frontend"}]},
}
LABELS = [{"id": "lb-bug", "name": "Bug"}, {"id": "lb-ui", "name": "frontend"},
          {"id": "lb-info", "name": "needs-info"}, {"id": "lb-stale", "name": "stale"}]
STATES = [
    {"id": "st-backlog", "name": "Backlog", "type": "backlog", "position": 0},
    {"id": "st-todo", "name": "Todo", "type": "unstarted", "position": 1},
    {"id": "st-prog", "name": "In Progress", "type": "started", "position": 2},
    {"id": "st-rev", "name": "In Review", "type": "started", "position": 3},
    {"id": "st-done", "name": "Done", "type": "completed", "position": 4},
    {"id": "st-dup", "name": "Duplicate", "type": "canceled", "position": 6},
    {"id": "st-cxl", "name": "Canceled", "type": "canceled", "position": 5},
]


def op(name):
    return lambda seen: any(f"{name}{c}" in seen.json["query"] for c in "( ")


def ok(field, **extra):
    return {"data": {field: {"success": True, **extra}}}


@pytest.fixture
def lw():
    cfg = config.load(EXAMPLES)
    fake = FakeTransport()
    fake.add("POST", "/graphql", {"data": {"issue": ISSUE}}, match=op("WriterIssue"))
    fake.add("POST", "/graphql", {"data": {"issueLabels": {"nodes": LABELS, "pageInfo": {"hasNextPage": False}}}},
             match=op("WriterLabels"))
    fake.add("POST", "/graphql", {"data": {"workflowStates": {"nodes": STATES}}}, match=op("WriterStates"))
    fake.add("POST", "/graphql", ok("issueUpdate", issue={"id": "uuid-eng-7"}), match=op("WriterIssueUpdate"))

    def make(dry_run=False):
        client = HttpClient(ENDPOINT, transport=fake, sleep=lambda s: None)
        return LinearWriter(client, settings=cfg.harness.sources.tracker, identity=Identity(cfg.harness),
                            dry_run=dry_run)
    return make, fake


def updates(fake):
    return [s.json["variables"] for s in fake.seen if "WriterIssueUpdate(" in s.json["query"]]


def test_add_labels_is_a_union_with_current_labels(lw):
    make, fake = lw
    res = make().run("add_labels", "ENG-7", {"labels": ["needs-info", "bug"]})
    assert res.changed
    assert updates(fake) == [{"id": "uuid-eng-7", "input": {"labelIds": ["lb-bug", "lb-info", "lb-ui"]}}]


def test_label_noop_sends_nothing(lw):
    make, fake = lw
    w = make()
    assert not w.run("add_labels", "ENG-7", {"labels": ["Bug"]}).changed
    assert not w.run("remove_labels", "ENG-7", {"labels": ["stale"]}).changed
    assert updates(fake) == []


def test_remove_labels_keeps_unrelated(lw):
    make, fake = lw
    make().run("remove_labels", "ENG-7", {"labels": ["frontend"]})
    assert updates(fake) == [{"id": "uuid-eng-7", "input": {"labelIds": ["lb-bug"]}}]


def test_unknown_label_is_a_clear_error(lw):
    make, fake = lw
    with pytest.raises(TrackerWriteError, match="unknown label.*nope"):
        make().run("add_labels", "ENG-7", {"labels": ["nope"]})
    assert updates(fake) == []


def test_set_state_by_category_and_name(lw):
    make, fake = lw
    w = make()
    assert w.run("set_state", "ENG-7", {"category": "canceled"}).detail == {"state": "Canceled",
                                                                              "category": "canceled"}
    assert w.run("set_state", "ENG-7", {"category": "in_review"}).detail["state"] == "In Review"
    assert w.run("set_state", "ENG-7", {"state": "in progress"}).detail["state"] == "In Progress"
    assert [u["input"] for u in updates(fake)] == [{"stateId": "st-cxl"}, {"stateId": "st-rev"},
                                                   {"stateId": "st-prog"}]
    assert w.state_category("ENG-7", "Duplicate") == "canceled"


def test_set_state_already_there_is_noop_and_unknown_lists_states(lw):
    make, fake = lw
    w = make()
    assert not w.run("set_state", "ENG-7", {"state": "Todo"}).changed
    with pytest.raises(TrackerWriteError, match="available: .*Backlog"):
        w.run("set_state", "ENG-7", {"state": "Shipped"})


def test_priority_due_date_and_validation(lw):
    make, fake = lw
    w = make()
    assert not w.run("set_priority", "ENG-7", {"priority": 3}).changed
    w.run("set_priority", "ENG-7", {"priority": 1})
    w.run("set_due_date", "ENG-7", {"due_date": "2026-04-01"})
    assert [u["input"] for u in updates(fake)] == [{"priority": 1}, {"dueDate": "2026-04-01"}]
    with pytest.raises(TrackerWriteError, match="priority"):
        w.run("set_priority", "ENG-7", {"priority": 9})
    with pytest.raises(TrackerWriteError, match="YYYY-MM-DD"):
        w.run("set_due_date", "ENG-7", {"due_date": "20260401"})


def test_assignee_resolves_through_identity(lw):
    make, fake = lw
    fake.add("POST", "/graphql", {"data": {"users": {"nodes": [{"id": "user-alice"}]}}}, match=op("WriterUsers"))
    w = make()
    assert w.run("set_assignee", "ENG-7", {"assignee": "alice"}).detail == {"assignee": "alice"}
    users = [s.json["variables"] for s in fake.seen if "WriterUsers(" in s.json["query"]]
    assert users == [{"filter": {"email": {"eq": "alice@example.com"}}}]
    assert updates(fake)[-1]["input"] == {"assigneeId": "user-alice"}
    with pytest.raises(TrackerWriteError, match="not on the roster"):
        w.run("set_assignee", "ENG-7", {"assignee": "zed"})
    w.run("set_assignee", "ENG-7", {"assignee": None})  # already unassigned
    assert len(updates(fake)) == 1


def test_comment_refuses_empty_body_before_any_request(lw):
    make, fake = lw
    with pytest.raises(TrackerWriteError, match="empty comment"):
        make().run("comment", "ENG-7", {"body": "  \n"})
    assert fake.seen == []


def test_comment_request_shape(lw):
    make, fake = lw
    fake.add("POST", "/graphql", ok("commentCreate", comment={"id": "c-1"}), match=op("WriterCommentCreate"))
    res = make().run("comment", "ENG-7", {"body": "Closing as a duplicate of ENG-3."})
    assert res.detail == {"comment_id": "c-1"}
    [req] = res.requests
    assert req["method"] == "POST" and req["url"] == ENDPOINT
    assert req["json"]["variables"] == {"input": {"issueId": "uuid-eng-7", "body": "Closing as a duplicate of ENG-3."}}


def test_dry_run_reads_but_never_sends_a_mutation(lw):
    make, fake = lw
    w = make(dry_run=True)
    res = w.run("add_labels", "ENG-7", {"labels": ["stale"]})
    assert res.changed and res.requests[0]["json"]["variables"]["input"] == {"labelIds": ["lb-bug", "lb-stale", "lb-ui"]}
    res = w.run("comment", "ENG-7", {"body": "hello"})
    assert res.detail == {"comment_id": "<dry-run>"}
    assert not any("mutation" in s.json["query"] for s in fake.seen)


def test_delete_own_comment_refuses_someone_elses(lw):
    make, fake = lw
    fake.add("POST", "/graphql", {"data": {"viewer": {"id": "me"}}}, match=op("WriterViewer"))
    fake.add("POST", "/graphql", {"data": {"comment": {"id": "c-9", "user": {"id": "someone"},
                                                       "issue": {"identifier": "ENG-7"}}}},
             match=lambda s: "WriterComment(" in s.json["query"] and s.json["variables"]["id"] == "c-9")
    fake.add("POST", "/graphql", {"data": {"comment": {"id": "c-1", "user": {"id": "me"},
                                                       "issue": {"identifier": "ENG-7"}}}},
             match=lambda s: "WriterComment(" in s.json["query"] and s.json["variables"]["id"] == "c-1")
    fake.add("POST", "/graphql", ok("commentDelete"), match=op("WriterCommentDelete"))
    w = make()
    with pytest.raises(TrackerWriteError, match="not written by this account"):
        w.run("delete_own_comment", "ENG-7", {"comment_id": "c-9"})
    with pytest.raises(TrackerWriteError, match="belongs to ENG-7"):
        w.run("delete_own_comment", "ENG-8", {"comment_id": "c-1"})
    res = w.run("delete_own_comment", "ENG-7", {"comment_id": "c-1"})
    assert res.requests[0]["json"]["variables"] == {"id": "c-1"}


def test_get_comments_marks_authors_and_own(lw):
    make, fake = lw
    fake.add("POST", "/graphql", {"data": {"viewer": {"id": "me"}}}, match=op("WriterViewer"))
    fake.add("POST", "/graphql", {"data": {"issue": {"comments": {
        "pageInfo": {"hasNextPage": False},
        "nodes": [{"id": "c-1", "body": "Still happening for us.", "createdAt": "2026-03-09T10:00:00Z",
                   "user": {"id": "u-b", "email": "bob@example.com"}},
                  {"id": "c-2", "body": "Triage note", "createdAt": "2026-03-09T11:00:00Z",
                   "user": {"id": "me", "name": "Helper Bot"}}]}}}}, match=op("WriterComments"))
    got = make().get_comments("ENG-7")
    assert [(c["id"], c["author_id"], c["own"]) for c in got] == [("c-1", "bob", False), ("c-2", None, True)]


def test_set_project_scopes_to_team_and_refuses_ambiguity(lw):
    make, fake = lw
    fake.add("POST", "/graphql", {"data": {"projects": {"nodes": [
        {"id": "p-1", "name": "Search", "teams": {"nodes": [{"key": "ENG"}]}},
        {"id": "p-2", "name": "Search", "teams": {"nodes": [{"key": "OPS"}]}}]}}},
        match=lambda s: "WriterProjects(" in s.json["query"] and s.json["variables"]["name"] == "Search")
    fake.add("POST", "/graphql", {"data": {"projects": {"nodes": [
        {"id": "p-3", "name": "Billing", "teams": {"nodes": [{"key": "OPS"}]}},
        {"id": "p-4", "name": "Billing", "teams": {"nodes": [{"key": "WEB"}]}}]}}},
        match=lambda s: "WriterProjects(" in s.json["query"] and s.json["variables"]["name"] == "Billing")
    fake.add("POST", "/graphql", {"data": {"project": {"projectMilestones": {"nodes": [{"id": "m-1", "name": "Beta"}]}}}},
             match=op("WriterMilestones"))
    w = make()
    w.run("set_project", "ENG-7", {"project": "Search", "milestone": "beta"})
    assert updates(fake)[-1]["input"] == {"projectId": "p-1", "projectMilestoneId": "m-1"}
    with pytest.raises(TrackerWriteError, match="refusing to guess"):
        w.run("set_project", "ENG-7", {"project": "Billing"})
    with pytest.raises(TrackerWriteError, match="available: Beta"):
        w.run("set_project", "ENG-7", {"project": "Search", "milestone": "GA"})


def test_create_issue_resolves_every_name(lw):
    make, fake = lw
    fake.add("POST", "/graphql", {"data": {"teams": {"nodes": [{"id": "team-eng", "key": "ENG", "name": "Eng"}]}}},
             match=op("WriterTeam"))
    fake.add("POST", "/graphql", {"data": {"users": {"nodes": [{"id": "user-bob"}]}}}, match=op("WriterUsers"))
    fake.add("POST", "/graphql", ok("issueCreate", issue={"id": "x", "identifier": "ENG-99", "url": "u"}),
             match=op("WriterIssueCreate"))
    res = make().run("create_issue", "", {"title": "Flaky export", "body": "Seen twice.", "labels": ["Bug"],
                                          "priority": 2, "assignee": "bob", "state": "backlog"})
    assert res.detail == {"key": "ENG-99", "url": "u", "team": "ENG"}
    assert res.requests[0]["json"]["variables"]["input"] == {
        "teamId": "team-eng", "title": "Flaky export", "description": "Seen twice.", "priority": 2,
        "labelIds": ["lb-bug"], "assigneeId": "user-bob", "stateId": "st-backlog"}
    with pytest.raises(TrackerWriteError, match="empty issue title"):
        make().run("create_issue", "ENG", {"title": ""})


def test_project_update_posts_health_and_moves_target(lw):
    make, fake = lw
    fake.add("POST", "/graphql", {"data": {"projects": {"nodes": [
        {"id": "p-1", "name": "Search", "targetDate": "2026-04-01", "teams": {"nodes": [{"key": "ENG"}]}}]}}},
        match=op("WriterProjects"))
    fake.add("POST", "/graphql", ok("projectUpdate"), match=op("WriterProjectUpdate"))
    fake.add("POST", "/graphql", ok("projectUpdateCreate", projectUpdate={"id": "pu", "url": "pu-url"}),
             match=op("WriterProjectPost"))
    res = make().run("project_update", "Search", {"body": "Index rebuild landed.", "health": "at_risk",
                                                  "target_date": "2026-04-15"})
    assert [r["json"]["variables"] for r in res.requests] == [
        {"id": "p-1", "input": {"targetDate": "2026-04-15"}},
        {"input": {"projectId": "p-1", "body": "Index rebuild landed.", "health": "atRisk"}}]
    assert res.detail["url"] == "pu-url"
    with pytest.raises(TrackerWriteError, match="empty project update body"):
        make().run("project_update", "Search", {"body": ""})
    with pytest.raises(TrackerWriteError, match="health must be"):
        make().run("project_update", "Search", {"body": "x", "health": "purple"})


def test_initiative_update_by_url_or_name(lw):
    make, fake = lw
    fake.add("POST", "/graphql", {"data": {"initiatives": {"nodes": [{"id": "in-1", "name": "Roadmap"}]}}},
             match=op("WriterInitiatives"))
    fake.add("POST", "/graphql", ok("initiativeUpdateCreate", initiativeUpdate={"url": "iu"}),
             match=op("WriterInitiativePost"))
    w = make()
    w.run("initiative_update", "https://linear.app/acme/initiative/roadmap-0123456789ab/overview",
          {"body": "All green.", "health": "on_track"})
    w.run("initiative_update", "Roadmap", {"body": "Still green."})
    filters = [s.json["variables"]["filter"] for s in fake.seen if "WriterInitiatives(" in s.json["query"]]
    assert filters == [{"slugId": {"eq": "0123456789ab"}}, {"name": {"eqIgnoreCase": "Roadmap"}}]
    posts = [s.json["variables"]["input"] for s in fake.seen if "WriterInitiativePost(" in s.json["query"]]
    assert posts == [{"initiativeId": "in-1", "body": "All green.", "health": "onTrack"},
                     {"initiativeId": "in-1", "body": "Still green."}]


def test_writes_are_sent_once_even_on_a_5xx(lw):
    make, fake = lw
    fake.add("POST", "/graphql", (502, {"error": "bad gateway"}), match=op("WriterIssueUpdate"))
    fake.routes.insert(0, fake.routes.pop())  # ahead of the success route
    with pytest.raises(Exception, match="HTTP 502"):
        make().run("set_priority", "ENG-7", {"priority": 1})
    assert len(updates(fake)) == 1


def test_open_writer_authenticates_like_the_collector(tmp_path):
    from collector_kit import make_ctx
    from em_harness.trackers import open_writer

    ctx, _ = make_ctx(tmp_path, secrets={"env:EMH_LINEAR_TOKEN": "lin-test-key"})
    w = open_writer(ctx, dry_run=True)
    assert isinstance(w, LinearWriter) and w.dry_run
    assert w.client.headers["Authorization"] == "lin-test-key"
