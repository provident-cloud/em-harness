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
