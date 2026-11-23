"""Code collector for GitHub: open pull requests and recently merged ones.

One unit per configured repository, so an unreachable repository leaves its
previous rows in place and the run is recorded as partial.

- `code_reviews`: every open pull request, with the review decision, draft flag,
  who is requested, who has reviewed so far and when the first review landed.
- `code_merged`: pull requests merged inside the rolling window
  (`merged_window_days`, or `--since`), with who reviewed them.

Uses the GraphQL API so one request returns a page of pull requests with their
reviews. With no `credential` configured it uses the token of the local `gh` login.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from ..storage.db import parse_ts
from .base import Collector, Fetched
from .http import HttpClient, graphql_pages
from .registry import register

SEARCH_CAP = 1000  # GitHub search returns at most this many results per query
GH_LOGIN_REF = "cmd:gh auth token"
REVIEWED_STATES = {"APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED"}
DECISIONS = {"APPROVED": "approved", "CHANGES_REQUESTED": "changes_requested",
             "REVIEW_REQUIRED": "review_required"}

_PR_FIELDS = """
  id number title url additions deletions createdAt
  author { login }
  reviews(first: 50) { nodes { state submittedAt author { login } } }
"""

OPEN_QUERY = """
query OpenPullRequests($owner: String!, $name: String!, $after: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, first: 50, after: $after, orderBy: {field: CREATED_AT, direction: DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        %s
        updatedAt isDraft reviewDecision
        reviewRequests(first: 20) {
          nodes { requestedReviewer { __typename ... on User { login } ... on Team { slug } ... on Mannequin { login } } }
        }
      }
    }
  }
}
""" % _PR_FIELDS

MERGED_QUERY = """
query MergedPullRequests($q: String!, $after: String) {
  search(query: $q, type: ISSUE, first: 50, after: $after) {
    issueCount
    pageInfo { hasNextPage endCursor }
    nodes { ... on PullRequest { %s mergedAt } }
  }
}
""" % _PR_FIELDS


def graphql_endpoint(api_url: str | None) -> str:
    """GraphQL URL for github.com or an Enterprise Server REST base (…/api/v3)."""
    base = (api_url or "https://api.github.com").rstrip("/")
    if base.endswith("/api/v3"):
        return base[: -len("/v3")] + "/graphql"
    return base + "/graphql"


def split_repo(entry: str, default_owner: str) -> tuple[str, str]:
    owner, sep, name = entry.partition("/")
    return (owner, name) if sep else (default_owner, entry)


def login(node: dict | None) -> str | None:
    return (node or {}).get("login") or (node or {}).get("slug") or None


class GithubCollector(Collector):
    name = "github"
    section = "code"
    kind = "github"
    tables = {"code_reviews": "snapshot", "code_merged": "snapshot"}
    unit_column = {"code_reviews": "repo", "code_merged": "repo"}
    empty_ok = frozenset({"code_reviews", "code_merged"})
    max_age_minutes = 6 * 60

    def units(self) -> list[str]:
        return list(self.settings.repos)

    def credential_refs(self) -> list[tuple[str, str]]:
        refs = super().credential_refs()
        return refs or [(f"sources.{self.section}.credential", GH_LOGIN_REF)]

    def _client(self) -> HttpClient:
        if not hasattr(self, "_gh"):
            path, ref = self.credential_refs()[0]
            token = self.ctx.secret(ref, label=path)
            self._gh = self.http(graphql_endpoint(self.settings.api_url),
                                 headers={"Authorization": f"bearer {token}"})
        return self._gh

    def fetch(self, unit, since, cursor) -> Fetched:
        owner, name = split_repo(unit, self.settings.org)
        gh = self._client()
        open_prs = graphql_pages(gh, OPEN_QUERY, {"owner": owner, "name": name},
                                 lambda d: (d.get("repository") or {}).get("pullRequests"),
                                 what=f"open pull requests in {unit}")
        start = since or self.now() - timedelta(days=self.settings.merged_window_days)
        q = f"repo:{owner}/{name} is:pr is:merged merged:>={start.date().isoformat()}"
        count: dict[str, int] = {}

        def merged_conn(data: dict) -> dict:
            conn = data.get("search") or {}
            count["n"] = conn.get("issueCount") or 0
            return conn

        merged = graphql_pages(gh, MERGED_QUERY, {"q": q}, merged_conn, what=f"merged pull requests in {unit}")
        if count.get("n", 0) > SEARCH_CAP:
            raise RuntimeError(f"{count['n']} merged pull requests in the window exceed the search cap "
                               f"of {SEARCH_CAP}; shorten merged_window_days")
        return Fetched({
            "code_reviews": [self._open_row(unit, pr) for pr in open_prs if pr],
            "code_merged": [self._merged_row(unit, pr) for pr in merged if pr],
        })

    def _reviews(self, pr: dict) -> dict[str, Any]:
        author = login(pr.get("author"))
        by: list[str] = []
        first = None
        for r in (pr.get("reviews") or {}).get("nodes") or []:
            who = login(r.get("author"))
            if r.get("state") not in REVIEWED_STATES or not who or who == author:
                continue
            if who not in by:
                by.append(who)
            at = parse_ts(r.get("submittedAt"))
            if at and (first is None or at < first):
                first = at
        ids = [m for m in (self.member(w) for w in by) if m]
        return {"reviewed_by": by, "reviewer_ids": ids, "first_review_at": first}

    def _base(self, unit: str, pr: dict) -> dict[str, Any]:
        author = login(pr.get("author"))
        return {
            "source_id": pr.get("id"),
            "repo": unit,
            "number": pr.get("number"),
            "title": pr.get("title"),
            "author_raw": author,
            "author_id": self.member(author),
            "additions": pr.get("additions"),
            "deletions": pr.get("deletions"),
            "created_at": parse_ts(pr.get("createdAt")),
            "url": pr.get("url"),
            **self._reviews(pr),
        }

    def _open_row(self, unit: str, pr: dict) -> dict[str, Any]:
        requested = [login(n.get("requestedReviewer"))
                     for n in (pr.get("reviewRequests") or {}).get("nodes") or []]
        requested = [r for r in requested if r]
        return {
            **self._base(unit, pr),
            "review_state": DECISIONS.get(pr.get("reviewDecision") or "", "none"),
            "is_draft": bool(pr.get("isDraft")),
            "requested_reviewers": requested,
            "requested_reviewer_ids": [m for m in (self.member(r) for r in requested) if m],
            "updated_at": parse_ts(pr.get("updatedAt")),
        }

    def _merged_row(self, unit: str, pr: dict) -> dict[str, Any]:
        return {**self._base(unit, pr), "merged_at": parse_ts(pr.get("mergedAt"))}


register(GithubCollector)
