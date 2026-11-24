"""Jira and GitHub Issues writers against a fake transport: request shapes and guardrails."""
import pytest

from em_harness import config
from em_harness.collectors.http import HttpClient
from em_harness.config.schema import TrackerSource
from em_harness.identity import Identity
from em_harness.trackers.github_issues_writer import GithubIssuesWriter
from em_harness.trackers.jira_writer import JiraWriter, adf
from em_harness.trackers.protocol import NotSupported, TrackerWriteError

from conftest import EXAMPLES
from http_fake import FakeTransport

JIRA = "https://acme.example.com"
API = "/rest/api/3"


@pytest.fixture
def identity():
    return Identity(config.load(EXAMPLES).harness)


# ------------------------------------------------------------------ jira


def jira_issue(**fields):
    base = {"status": {"name": "To Do", "statusCategory": {"key": "new"}}, "labels": ["backend"],
            "assignee": None, "priority": {"name": "Medium"}, "duedate": None, "parent": None}
    return {"key": "ENG-5", "fields": {**base, **fields}}


TRANSITIONS = {"transitions": [
    {"id": "11", "name": "Start", "to": {"id": "3", "name": "In Progress", "statusCategory": {"key": "indeterminate"}}},
    {"id": "21", "name": "Review", "to": {"id": "4", "name": "In Review", "statusCategory": {"key": "indeterminate"}}},
    {"id": "31", "name": "Finish", "to": {"id": "5", "name": "Done", "statusCategory": {"key": "done"}}},
    {"id": "41", "name": "Drop", "to": {"id": "6", "name": "Won't Do", "statusCategory": {"key": "done"}}},
]}


@pytest.fixture
def jw(identity):
    fake = FakeTransport()
    fake.add("GET", f"{API}/issue/ENG-5", jira_issue())
    fake.add("GET", f"{API}/issue/ENG-5/transitions", TRANSITIONS)
    fake.add("PUT", f"{API}/issue/ENG-5", (204, b""))
    fake.add("POST", f"{API}/issue/ENG-5/transitions", (204, b""))
    settings = TrackerSource(kind="jira", base_url=JIRA, project="ENG", credential="env:X", account="env:Y")

    def make(dry_run=False):
        return JiraWriter(HttpClient(JIRA, transport=fake, sleep=lambda s: None), settings=settings,
                          identity=identity, dry_run=dry_run)
    return make, fake


def writes(fake):
    return [(s.method, s.path, s.json) for s in fake.seen if s.method != "GET"]


def test_jira_labels_use_add_and_remove_ops(jw):
    make, fake = jw
    w = make()
    assert w.run("add_labels", "ENG-5", {"labels": ["needs-info", "Backend"]}).changed
    assert not w.run("remove_labels", "ENG-5", {"labels": ["stale"]}).changed
    w.run("remove_labels", "ENG-5", {"labels": ["backend"]})
    assert writes(fake) == [
        ("PUT", f"{API}/issue/ENG-5", {"update": {"labels": [{"add": "needs-info"}]}}),
        ("PUT", f"{API}/issue/ENG-5", {"update": {"labels": [{"remove": "backend"}]}})]


def test_jira_set_state_through_transitions(jw):
    make, fake = jw
    w = make()
    assert w.run("set_state", "ENG-5", {"category": "canceled"}).detail == {"state": "Won't Do",
                                                                              "category": "canceled"}
    w.run("set_state", "ENG-5", {"category": "in_review"})
    w.run("set_state", "ENG-5", {"state": "done"})
    assert [j for _, _, j in writes(fake)] == [{"transition": {"id": "41"}}, {"transition": {"id": "21"}},
                                               {"transition": {"id": "31"}}]
    assert w.state_category("ENG-5", "Won't Do") == "canceled"
    assert not w.run("set_state", "ENG-5", {"category": "todo"}).changed
    with pytest.raises(TrackerWriteError, match="reachable statuses"):
        w.run("set_state", "ENG-5", {"category": "backlog"})


def test_jira_comment_is_adf_and_refuses_empty(jw):
    make, fake = jw
    fake.add("POST", f"{API}/issue/ENG-5/comment", {"id": "10001"})
    with pytest.raises(TrackerWriteError, match="empty"):
        make().run("comment", "ENG-5", {"body": ""})
    res = make().run("comment", "ENG-5", {"body": "First.\n\nSecond."})
    assert res.detail == {"comment_id": "10001"}
    assert res.requests[0]["json"] == {"body": adf("First.\n\nSecond.")}
    assert len(adf("First.\n\nSecond.")["content"]) == 2


def test_jira_priority_assignee_due_and_parent(jw):
    make, fake = jw
    fake.add("GET", f"{API}/user/search", [{"accountId": "acc-carol"}])
    fake.add("PUT", f"{API}/issue/ENG-5/assignee", (204, b""))
    fake.add("GET", f"{API}/issue/ENG-1", {"key": "ENG-1"})
    w = make()
    assert not w.run("set_priority", "ENG-5", {"priority": 3}).changed
    w.run("set_priority", "ENG-5", {"priority": 1})
    w.run("set_assignee", "ENG-5", {"assignee": "carol"})
    w.run("set_due_date", "ENG-5", {"due_date": "2026-05-01"})
    w.run("set_project", "ENG-5", {"project": "ENG-1"})
    assert writes(fake) == [
        ("PUT", f"{API}/issue/ENG-5", {"fields": {"priority": {"name": "Highest"}}}),
        ("PUT", f"{API}/issue/ENG-5/assignee", {"accountId": "acc-carol"}),
        ("PUT", f"{API}/issue/ENG-5", {"fields": {"duedate": "2026-05-01"}}),
        ("PUT", f"{API}/issue/ENG-5", {"fields": {"parent": {"key": "ENG-1"}}})]
    assert [s.q("query") for s in fake.calls("/user/search")] == ["carol@example.com"]
    with pytest.raises(TrackerWriteError, match="no 'no priority'"):
        w.run("set_priority", "ENG-5", {"priority": 0})


def test_jira_has_no_status_posts(jw):
    make, _ = jw
    with pytest.raises(NotSupported):
        make().run("project_update", "Search", {"body": "x"})
    with pytest.raises(NotSupported):
        make().run("initiative_update", "Roadmap", {"body": "x"})


def test_jira_delete_own_comment_only(jw):
    make, fake = jw
    fake.add("GET", f"{API}/myself", {"accountId": "acc-me"})
    fake.add("GET", f"{API}/issue/ENG-5/comment/7", {"id": "7", "author": {"accountId": "acc-other"}})
    fake.add("GET", f"{API}/issue/ENG-5/comment/8", {"id": "8", "author": {"accountId": "acc-me"}})
    fake.add("DELETE", f"{API}/issue/ENG-5/comment/8", (204, b""))
    with pytest.raises(TrackerWriteError, match="not written by this account"):
        make().run("delete_own_comment", "ENG-5", {"comment_id": "7"})
    make().run("delete_own_comment", "ENG-5", {"comment_id": "8"})
    assert writes(fake) == [("DELETE", f"{API}/issue/ENG-5/comment/8", None)]


def test_jira_get_comments_pages_and_flattens(jw):
    make, fake = jw
    fake.add("GET", f"{API}/myself", {"accountId": "acc-me"})
    page = lambda seen: {  # noqa: E731
        "startAt": int(seen.q("startAt")), "total": 2,
        "comments": [{"id": "1", "created": "2026-03-01T10:00:00.000+0000",
                      "author": {"accountId": "acc-a", "emailAddress": "alice@example.com"},
                      "body": adf("Repro attached.")}] if seen.q("startAt") == "0" else
                    [{"id": "2", "created": "2026-03-02T10:00:00.000+0000",
                      "author": {"accountId": "acc-me", "displayName": "Bot"}, "body": adf("ok")}]}
    fake.add("GET", f"{API}/issue/ENG-5/comment", page)
    got = make().get_comments("ENG-5")
    assert [(c["id"], c["author_id"], c["body"], c["own"]) for c in got] == [
        ("1", "alice", "Repro attached.", False), ("2", None, "ok", True)]


# ------------------------------------------------------------------ github issues


def gh_issue(**kw):
    base = {"number": 12, "state": "open", "state_reason": None, "assignees": [], "milestone": None,
            "labels": [{"name": "bug"}, {"name": "status: doing"}, {"name": "P2"}]}
    return {**base, **kw}


@pytest.fixture
def gw(identity):
    fake = FakeTransport()
    fake.add("GET", "/repos/acme/api/issues/12", gh_issue())
    fake.add("GET", "/repos/acme/api/labels", [{"name": n} for n in
                                              ("bug", "needs-info", "status: doing", "status: review", "P0", "P2")])
    fake.add("PATCH", "/repos/acme/api/issues/12", {})
    fake.add("POST", "/repos/acme/api/issues/12/labels", [])
    fake.add("DELETE", "/repos/acme/api/issues/12/labels/P2", [])
    fake.add("DELETE", "/repos/acme/api/issues/12/labels/status%3A%20doing", [])
    settings = TrackerSource(kind="github_issues", repos=["api"],
                             state_labels={"status: doing": "in_progress", "status: review": "in_review"})

    def make(dry_run=False):
        return GithubIssuesWriter(HttpClient("https://api.github.com", transport=fake, sleep=lambda s: None),
                                  settings=settings, identity=identity, dry_run=dry_run, default_owner="acme")
    return make, fake


def test_github_labels_must_exist_and_merge(gw):
    make, fake = gw
    w = make()
    with pytest.raises(TrackerWriteError, match="do not exist"):
        w.run("add_labels", "api#12", {"labels": ["brand-new"]})
    w.run("add_labels", "api#12", {"labels": ["Needs-Info", "bug"]})
    w.run("remove_labels", "api#12", {"labels": ["p2", "missing"]})
    assert writes(fake) == [("POST", "/repos/acme/api/issues/12/labels", {"labels": ["needs-info"]}),
                            ("DELETE", "/repos/acme/api/issues/12/labels/P2", None)]


def test_github_close_and_label_states(gw):
    make, fake = gw
    w = make()
    w.run("set_state", "api#12", {"category": "canceled"})
    w.run("set_state", "acme/api#12", {"category": "in_review"})
    assert writes(fake) == [
        ("PATCH", "/repos/acme/api/issues/12", {"state": "closed", "state_reason": "not_planned"}),
        ("POST", "/repos/acme/api/issues/12/labels", {"labels": ["status: review"]}),
        ("DELETE", "/repos/acme/api/issues/12/labels/status%3A%20doing", None)]
    assert w.state_category("api#12", "closed") == "done"
    with pytest.raises(TrackerWriteError, match="no state label"):
        w.run("set_state", "api#12", {"category": "backlog"})


def test_github_priority_assignee_and_unsupported(gw):
    make, fake = gw
    w = make()
    w.run("set_priority", "api#12", {"priority": 1})
    w.run("set_assignee", "api#12", {"assignee": "bob"})
    assert writes(fake) == [("POST", "/repos/acme/api/issues/12/labels", {"labels": ["P0"]}),
                            ("DELETE", "/repos/acme/api/issues/12/labels/P2", None),
                            ("PATCH", "/repos/acme/api/issues/12", {"assignees": ["bobbrown"]})]
    with pytest.raises(NotSupported):
        w.run("set_due_date", "api#12", {"due_date": "2026-05-01"})
    with pytest.raises(TrackerWriteError, match="repo>#<number"):
        w.run("comment", "api-12", {"body": "x"})


def test_github_dry_run_records_without_sending(gw):
    make, fake = gw
    res = make(dry_run=True).run("comment", "api#12", {"body": "Looks fixed by the last deploy."})
    assert res.requests == [{"method": "POST", "url": "https://api.github.com/repos/acme/api/issues/12/comments",
                             "json": {"body": "Looks fixed by the last deploy."}}]
    assert writes(fake) == []


def test_github_delete_own_comment_only(gw):
    make, fake = gw
    fake.add("GET", "/user", {"login": "helper-bot"})
    fake.add("GET", "/repos/acme/api/issues/comments/5",
             {"id": 5, "user": {"login": "alice-a"}, "issue_url": "https://api.github.com/repos/acme/api/issues/12"})
    fake.add("GET", "/repos/acme/api/issues/comments/6",
             {"id": 6, "user": {"login": "helper-bot"}, "issue_url": "https://api.github.com/repos/acme/api/issues/12"})
    fake.add("DELETE", "/repos/acme/api/issues/comments/6", (204, b""))
    with pytest.raises(TrackerWriteError, match="not written by this account"):
        make().run("delete_own_comment", "api#12", {"comment_id": "5"})
    with pytest.raises(TrackerWriteError, match="does not belong"):
        make().run("delete_own_comment", "api#13", {"comment_id": "6"})
    make().run("delete_own_comment", "api#12", {"comment_id": "6"})
    assert writes(fake) == [("DELETE", "/repos/acme/api/issues/comments/6", None)]


def test_open_writer_for_github_issues_uses_the_code_owner(tmp_path):
    from collector_kit import example_raw, make_ctx
    from em_harness.trackers import open_writer

    raw = example_raw()
    raw["sources"]["tracker"] = {"kind": "github_issues", "repos": ["api"]}
    ctx, _ = make_ctx(tmp_path, raw)
    w = open_writer(ctx)
    assert isinstance(w, GithubIssuesWriter) and w.default_owner == "acme"
    assert w.client.headers["Authorization"] == "Bearer test-token"
