"""Tracker collector for Linear (GraphQL API).

Three units, each feeding its own tables, so one failing leaves the others' rows
current and the run partial:

- `issues`   -> work_items: every open issue of the configured team, plus anything
                updated inside the lookback window (so recent closes count).
- `cycles`   -> work_cycles: cycles that ended inside the last 12 weeks, the current
                one and any upcoming, with their daily scope histories.
- `projects` -> projects, project_milestones, project_date_changes: projects the
                team takes part in, their milestones with issue counts, and every
                target-date move Linear has recorded (from which the original target
                date, slip and estimate accuracy are derived).

The request asks only for the fields the store keeps; issue descriptions are not
collected. Authentication uses a personal API key sent as the Authorization value
(an OAuth token configured with a leading "Bearer " is sent as-is).
"""
from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from ..storage.db import parse_ts
from . import tracker as tk
from .base import Collector, Fetched
from .http import HttpClient, graphql_pages
from .registry import register

ENDPOINT = "https://api.linear.app/graphql"
CYCLE_HISTORY_DAYS = 84
PROJECT_PAGE = 20  # projects with nested issues; larger pages exceed the query-complexity budget

ISSUES_QUERY = """
query Issues($filter: IssueFilter, $after: String) {
  issues(filter: $filter, first: 100, after: $after, orderBy: updatedAt) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id identifier title priority estimate dueDate url
      createdAt updatedAt startedAt completedAt canceledAt slaBreachesAt
      state { name type }
      team { key }
      assignee { name displayName email }
      project { id name }
      cycle { number }
      parent { identifier }
      labels { nodes { name } }
    }
  }
}
"""

CYCLES_QUERY = """
query Cycles($key: String!, $filter: CycleFilter) {
  teams(filter: {key: {eq: $key}}) {
    nodes {
      key
      cycles(first: 50, filter: $filter) {
        nodes { id number name startsAt endsAt progress scopeHistory completedScopeHistory }
      }
    }
  }
}
"""

PROJECTS_QUERY = """
query Projects($after: String) {
  projects(first: %d, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id name url progress scope health healthUpdatedAt
      status { name type }
      startDate targetDate startedAt completedAt canceledAt createdAt updatedAt
      lead { name displayName email }
      teams(first: 10) { nodes { key } }
      issues(first: 100) {
        pageInfo { hasNextPage endCursor }
        nodes { state { type } projectMilestone { id } }
      }
      projectMilestones(first: 50) { nodes { id name sortOrder targetDate } }
      lastUpdate { body createdAt }
    }
  }
}
""" % PROJECT_PAGE

PROJECT_ISSUES_QUERY = """
query ProjectIssues($id: String!, $after: String) {
  project(id: $id) {
    issues(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { state { type } projectMilestone { id } }
    }
  }
}
"""

HISTORY_QUERY = """
query ProjectHistory($id: String!, $after: String) {
  project(id: $id) {
    history(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { createdAt entries }
    }
  }
}
"""


def _names(conn: dict | None) -> list[str]:
    return [n["name"] for n in (conn or {}).get("nodes") or [] if n.get("name")]


class LinearCollector(Collector):
    name = "linear"
    section = "tracker"
    kind = "linear"
    tables = {
        "work_items": "snapshot",
        "work_cycles": "snapshot",
        "projects": "snapshot",
        "project_milestones": "snapshot",
        "project_date_changes": "snapshot",
    }
    empty_ok = frozenset({"work_cycles", "project_milestones", "project_date_changes"})
    max_age_minutes = 6 * 60

    def units(self) -> list[str]:
        return ["issues", "cycles", "projects"]

    def _client(self) -> HttpClient:
        if not hasattr(self, "_gql"):
            token = self.secret("credential")
            self._gql = self.http(ENDPOINT, headers={"Authorization": token})
        return self._gql

    def fetch(self, unit, since, cursor) -> Fetched:
        return {"issues": self._issues, "cycles": self._cycles, "projects": self._projects}[unit](since)

    # ---------------------------------------------------------------- issues

    def _issues(self, since) -> Fetched:
        start = since or self.now() - timedelta(days=self.settings.lookback_days)
        flt = {
            "team": {"key": {"eq": self.settings.team_key}},
            "or": [{"state": {"type": {"nin": list(tk.CLOSED_TYPES)}}},
                   {"updatedAt": {"gte": start.isoformat()}}],
        }
        nodes = graphql_pages(self._client(), ISSUES_QUERY, {"filter": flt}, lambda d: d.get("issues"),
                              what="issues")
        return Fetched({"work_items": [self._item(n) for n in nodes]})

    def _item(self, n: dict) -> dict[str, Any]:
        state = n.get("state") or {}
        who = n.get("assignee") or {}
        raw = who.get("name") or who.get("displayName")
        project = n.get("project") or {}
        return {
            "source_id": n.get("id"),
            "key": n.get("identifier"),
            "team_key": (n.get("team") or {}).get("key") or self.settings.team_key,
            "title": n.get("title"),
            "state": state.get("name"),
            "state_type": state.get("type"),
            "state_category": tk.category(state.get("type"), state.get("name"), self.settings.review_states),
            "priority": n.get("priority") or 0,
            "estimate": n.get("estimate"),
            "assignee_raw": raw,
            "assignee_email": who.get("email"),
            "assignee_id": self.member(who.get("email"), raw, who.get("displayName")) if who else None,
            "project": project.get("name"),
            "project_id": project.get("id"),
            "parent_key": (n.get("parent") or {}).get("identifier"),
            "labels": _names(n.get("labels")),
            "cycle_number": (n.get("cycle") or {}).get("number"),
            "due_date": tk.to_date(n.get("dueDate")),
            "sla_breaches_at": parse_ts(n.get("slaBreachesAt")),
            "created_at": parse_ts(n.get("createdAt")),
            "updated_at": parse_ts(n.get("updatedAt")),
            "started_at": parse_ts(n.get("startedAt")),
            "completed_at": parse_ts(n.get("completedAt")),
            "canceled_at": parse_ts(n.get("canceledAt")),
            "url": n.get("url"),
        }

    # ---------------------------------------------------------------- cycles

    def _cycles(self, since) -> Fetched:
        now = self.now()
        start = min(since or now, now - timedelta(days=CYCLE_HISTORY_DAYS))
        data = self._client().graphql(CYCLES_QUERY, {"key": self.settings.team_key,
                                                     "filter": {"endsAt": {"gte": start.isoformat()}}})
        teams = (data.get("teams") or {}).get("nodes") or []
        if not teams:
            raise RuntimeError(f"no team with key {self.settings.team_key!r} is visible to this credential")
        rows = []
        for c in (teams[0].get("cycles") or {}).get("nodes") or []:
            starts, ends = parse_ts(c.get("startsAt")), parse_ts(c.get("endsAt"))
            rows.append({
                "source_id": c.get("id"),
                "team_key": teams[0].get("key"),
                "number": c.get("number"),
                "name": c.get("name"),
                "starts_at": starts,
                "ends_at": ends,
                "progress": c.get("progress"),
                "scope_history": json.dumps(c.get("scopeHistory") or []),
                "completed_scope_history": json.dumps(c.get("completedScopeHistory") or []),
                "is_current": bool(starts and ends and starts <= now <= ends),
            })
        return Fetched({"work_cycles": rows})

    # ---------------------------------------------------------------- projects

    def _projects(self, since) -> Fetched:
        gql = self._client()
        key = self.settings.team_key
        # Projects cannot be filtered by team key server-side, so page them all and keep
        # the ones the team takes part in.
        nodes = graphql_pages(gql, PROJECTS_QUERY, {}, lambda d: d.get("projects"), what="projects")
        mine = [p for p in nodes if key in [t.get("key") for t in (p.get("teams") or {}).get("nodes") or []]]

        projects, milestones, changes = [], [], []
        today = self.now().date()
        for p in mine:
            issues = (p.get("issues") or {}).get("nodes") or []
            if ((p.get("issues") or {}).get("pageInfo") or {}).get("hasNextPage"):
                issues = graphql_pages(gql, PROJECT_ISSUES_QUERY, {"id": p["id"]},
                                       lambda d: (d.get("project") or {}).get("issues"),
                                       what=f"issues of project {p.get('name')!r}")
            moves = self._date_moves(p) if (p.get("targetDate") or p.get("completedAt")) else []
            changes += moves
            projects.append(self._project(p, issues, moves, today))
            milestones += self._milestones(p, issues)
        return Fetched({"projects": projects, "project_milestones": milestones,
                        "project_date_changes": changes})

    def _date_moves(self, p: dict) -> list[dict[str, Any]]:
        history = graphql_pages(self._client(), HISTORY_QUERY, {"id": p["id"]},
                                lambda d: (d.get("project") or {}).get("history"),
                                what=f"history of project {p.get('name')!r}")
        out = []
        for h in history:
            entries = h.get("entries") or []
            for e in [entries] if isinstance(entries, dict) else entries:
                if not isinstance(e, dict) or e.get("type") != "targetDate":
                    continue
                actor = e.get("actorId")
                out.append({
                    "project_source_id": p["id"],
                    "changed_at": parse_ts(h.get("createdAt")),
                    "from_date": tk.to_date(e.get("from")),
                    "to_date": tk.to_date(e.get("to")),
                    "actor_raw": actor,
                    "actor_id": self.member(actor),
                })
        return out

    def _project(self, p: dict, issues: list[dict], moves: list[dict], today) -> dict[str, Any]:
        status = p.get("status") or {}
        lead = p.get("lead") or {}
        lead_raw = lead.get("name") or lead.get("displayName")
        health = tk.health(p.get("health"))
        health_at = parse_ts(p.get("healthUpdatedAt"))
        target = tk.to_date(p.get("targetDate"))
        rag, reason = tk.derive_rag(status_type=status.get("type"), target_date=target,
                                    progress=p.get("progress"), today=today,
                                    health=health, health_updated_at=health_at)
        update = p.get("lastUpdate") or {}
        row = {
            "source_id": p["id"],
            "name": p.get("name"),
            "url": p.get("url"),
            "status": status.get("name"),
            "status_type": status.get("type"),
            "health": health,
            "health_updated_at": health_at,
            "rag": rag,
            "rag_reason": reason,
            "lead_raw": lead_raw,
            "lead_id": self.member(lead.get("email"), lead_raw, lead.get("displayName")) if lead else None,
            **tk.group_meta(p.get("name"), self.ctx.config.groups),
            "progress": p.get("progress"),
            "scope": p.get("scope"),
            "start_date": tk.to_date(p.get("startDate")),
            "target_date": target,
            "team_keys": [t["key"] for t in (p.get("teams") or {}).get("nodes") or [] if t.get("key")],
            **tk.issue_counts((i.get("state") or {}).get("type") for i in issues),
            "last_update_body": update.get("body") or None,
            "last_update_at": parse_ts(update.get("createdAt")),
            "created_at": parse_ts(p.get("createdAt")),
            "updated_at": parse_ts(p.get("updatedAt")),
            "started_at": parse_ts(p.get("startedAt")),
            "completed_at": parse_ts(p.get("completedAt")),
            "canceled_at": parse_ts(p.get("canceledAt")),
        }
        return tk.apply_dates(row, moves)

    def _milestones(self, p: dict, issues: list[dict]) -> list[dict[str, Any]]:
        by_ms: dict[str, list[str | None]] = {}
        for i in issues:
            ms = (i.get("projectMilestone") or {}).get("id")
            if ms:
                by_ms.setdefault(ms, []).append((i.get("state") or {}).get("type"))
        return [{
            "source_id": m["id"],
            "project_source_id": p["id"],
            "name": m.get("name"),
            "sort_order": m.get("sortOrder"),
            "target_date": tk.to_date(m.get("targetDate")),
            **tk.issue_counts(by_ms.get(m["id"], [])),
        } for m in (p.get("projectMilestones") or {}).get("nodes") or []]


register(LinearCollector)
