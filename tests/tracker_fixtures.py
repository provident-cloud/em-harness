"""Fake-API routes for the tracker collectors, shared by their tests and the contract test."""
from __future__ import annotations

from http_fake import FakeTransport, fixture


def route_linear(fake: FakeTransport, *, history_error=None) -> None:
    def gql(seen):
        query, v = seen.json["query"], seen.json["variables"]
        if "query Issues" in query:
            return fixture("linear/issues_page2.json" if v.get("after") else "linear/issues_page1.json")
        if "query Cycles" in query:
            return fixture("linear/cycles.json")
        if "query Projects" in query:
            return fixture("linear/projects.json")
        if "query ProjectIssues" in query:
            return fixture("linear/project_qe_issues.json")
        if "query ProjectHistory" in query:
            if history_error is not None and v["id"] == "proj-qe":
                return history_error
            return fixture("linear/history_api_v2.json" if v["id"] == "proj-api-v2" else "linear/history_empty.json")
        raise AssertionError(f"unexpected Linear query: {query[:60]}")
    fake.add("POST", "/graphql", gql)


GITHUB_ISSUES_TRACKER = {
    "kind": "github_issues",
    "repos": ["api"],
    "state_labels": {"status: backlog": "backlog", "status: in progress": "in_progress",
                     "status: in review": "in_review"},
}


def route_github_issues(fake: FakeTransport, *, milestones=None) -> None:
    def issues(seen):
        if seen.q("state") == "closed":
            return fixture("github_issues/closed.json")
        if seen.q("page") == "2":
            return fixture("github_issues/open_page2.json")
        return (200, fixture("github_issues/open_page1.json"),
                {"Link": '<https://api.github.com/repos/acme/api/issues?state=open&per_page=100&page=2>; rel="next"'})
    fake.add("GET", "/repos/acme/api/issues", issues)
    fake.add("GET", "/repos/acme/api/milestones", milestones or fixture("github_issues/milestones.json"))
