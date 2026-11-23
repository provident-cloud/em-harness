from datetime import datetime, timezone

import pytest

from em_harness.collectors.github import graphql_endpoint, split_repo

from collector_kit import collector, example_raw, make_ctx, q
from http_fake import fixture


def _setup(tmp_path, repos=("api", "web"), credential=None):
    raw = example_raw()
    raw["sources"]["code"]["repos"] = list(repos)
    if credential:
        raw["sources"]["code"]["credential"] = credential
    ctx, fake = make_ctx(tmp_path, raw, secrets={"cmd:gh auth token": "gh-login-token"})
    return ctx, fake


def _route(fake, api_web=None):
    """api has two pages of open PRs and two merged; web has none unless given."""
    def open_prs(seen):
        v = seen.json["variables"]
        if v["name"] == "web":
            return api_web or fixture("github/empty_open.json")
        return fixture("github/open_api_page2.json" if v["after"] else "github/open_api_page1.json")

    def merged(seen):
        if "repo:acme/web " in seen.json["variables"]["q"]:
            return fixture("github/empty_merged.json")
        return fixture("github/merged_api.json")

    fake.add("POST", "/graphql", open_prs, match=lambda s: "pullRequests(" in s.json["query"])
    fake.add("POST", "/graphql", merged, match=lambda s: "search(" in s.json["query"])


def test_open_and_merged_rows(tmp_path):
    ctx, fake = _setup(tmp_path)
    _route(fake)
    res = collector(ctx, "github").run()
    assert res.status == "ok", res.summary()
    rows = {r["number"]: r for r in q(ctx, "SELECT * FROM code_reviews")}
    assert set(rows) == {101, 102, 103}
    pr = rows[101]
    assert (pr["repo"], pr["author_id"], pr["author_raw"]) == ("api", "alice", "alice-a")
    assert pr["review_state"] == "review_required" and pr["is_draft"] is False
    assert pr["requested_reviewers"] == ["bobbrown", "platform-reviewers"]
    assert pr["requested_reviewer_ids"] == ["bob"]
    # the author's own comment and a pending review do not count as reviews
    assert pr["reviewed_by"] == ["outsider-dev"] and pr["reviewer_ids"] == []
    assert pr["first_review_at"] == datetime(2026, 3, 4, 9, 30, tzinfo=timezone.utc)
    assert rows[102]["review_state"] == "none" and rows[102]["is_draft"] is True
    assert rows[103]["author_id"] is None and rows[103]["review_state"] == "approved"

    merged = {r["number"]: r for r in q(ctx, "SELECT * FROM code_merged")}
    assert merged[90]["reviewer_ids"] == ["alice", "erin"]
    assert merged[90]["first_review_at"] == datetime(2026, 3, 2, 11, tzinfo=timezone.utc)
    assert merged[91]["author_id"] == "frank"  # former members still resolve


def test_merged_window_and_auth(tmp_path):
    ctx, fake = _setup(tmp_path)
    _route(fake)
    collector(ctx, "github").run()
    searches = [s.json["variables"]["q"] for s in fake.seen if "search(" in s.json["query"]]
    assert "repo:acme/api is:pr is:merged merged:>=2026-02-24" in searches  # 14 days before NOW
    assert all(s.headers["Authorization"] == "bearer gh-login-token" for s in fake.seen)
    collector(ctx, "github").run(since=datetime(2026, 3, 1, tzinfo=timezone.utc))
    assert any("merged:>=2026-03-01" in s.json["variables"]["q"] for s in fake.seen if "search(" in s.json["query"])


def test_configured_credential_wins_over_gh_login(tmp_path):
    ctx, fake = _setup(tmp_path, credential="env:EXAMPLE_GH_TOKEN")
    c = collector(ctx, "github")
    assert c.credential_refs() == [("sources.code.credential", "env:EXAMPLE_GH_TOKEN")]
    _route(fake)
    c.run()
    assert fake.seen[0].headers["Authorization"] == "bearer test-token"


def test_failed_repo_keeps_its_rows_and_is_partial(tmp_path):
    ctx, fake = _setup(tmp_path)
    web_pr = fixture("github/open_api_page2.json")
    _route(fake, api_web=web_pr)
    assert collector(ctx, "github").run().status == "ok"
    before = {(r["repo"], r["number"]) for r in q(ctx, "SELECT repo, number FROM code_reviews")}
    assert ("web", 102) in before

    fake.routes.clear()
    _route(fake, api_web=(404, {"message": "Not Found"}))
    res = collector(ctx, "github").run()
    assert res.status == "partial"
    after = {(r["repo"], r["number"]) for r in q(ctx, "SELECT repo, number FROM code_reviews")}
    assert after == before
    assert q(ctx, "SELECT status FROM ingest_runs WHERE source='github' AND unit='web' ORDER BY finished_at DESC LIMIT 1")[0]["status"] == "error"


def test_search_cap_fails_the_unit(tmp_path):
    ctx, fake = _setup(tmp_path, repos=("api",))
    over = fixture("github/merged_api.json")
    over["data"]["search"]["issueCount"] = 1500
    fake.add("POST", "/graphql", fixture("github/empty_open.json"), match=lambda s: "pullRequests(" in s.json["query"])
    fake.add("POST", "/graphql", over, match=lambda s: "search(" in s.json["query"])
    res = collector(ctx, "github").run()
    assert res.status == "error" and "search cap" in res.units[0].error


@pytest.mark.parametrize("api_url,expected", [
    (None, "https://api.github.com/graphql"),
    ("https://git.example.com/api/v3", "https://git.example.com/api/graphql"),
])
def test_graphql_endpoint(api_url, expected):
    assert graphql_endpoint(api_url) == expected


def test_split_repo():
    assert split_repo("api", "acme") == ("acme", "api")
    assert split_repo("other/tools", "acme") == ("other", "tools")
