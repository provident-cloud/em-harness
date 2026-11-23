"""Tracker collector for GitHub Issues (REST API).

One unit per repository (`sources.tracker.repos`, or `sources.code.repos` when that
is empty). Each unit writes:

- work_items: every open issue plus issues closed inside the lookback window.
  Pull requests, which the issues API also lists, are skipped. `team_key` is the
  repository name and `key` is `<repo>#<number>`.
- projects: the repository's milestones (open ones, and closed ones touched inside
  the window). A milestone's due date is its target date; its open and closed
  issue counts give progress. Issues link to their milestone through `project`.
- project_date_changes: milestone due dates that moved since the previous run.
  GitHub keeps no history of them, so moves are detected between snapshots.

GitHub Issues has no workflow states beyond open and closed. Configure
`state_labels` to map workflow labels to categories, and `priority_labels` (on top
of the built-in P0-P3 and "priority: high" forms) for priorities. A closed issue
whose reason is "not planned" or "duplicate" is canceled; otherwise it is done.
There are no estimates or iterations.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from ..storage.db import parse_ts
from . import tracker as tk
from .base import Collector, Fetched
from .github import GH_LOGIN_REF, split_repo
from .http import HttpClient, link_pages
from .registry import register

CANCELED_REASONS = {"not_planned", "duplicate"}


class GithubIssuesCollector(tk.SnapshotDateMoves, Collector):
    name = "github_issues"
    section = "tracker"
    kind = "github_issues"
    tables = {"work_items": "snapshot", "projects": "snapshot", "project_date_changes": "append"}
    unit_column = {"work_items": "team_key", "projects": "team_keys[]"}
    empty_ok = frozenset({"projects"})
    max_age_minutes = 6 * 60

    def _code(self):
        return self.ctx.config.harness.sources.code

    def units(self) -> list[str]:
        repos = list(self.settings.repos) or list(self._code().repos if self._code() else [])
        return repos

    def credential_refs(self) -> list[tuple[str, str]]:
        own = super().credential_refs()
        if own:
            return own
        code = self._code()
        if code is not None and code.credential:
            return [("sources.code.credential", code.credential)]
        return [("sources.tracker.credential", GH_LOGIN_REF)]

    def _client(self) -> HttpClient:
        if not hasattr(self, "_gh"):
            path, ref = self.credential_refs()[0]
            token = self.ctx.secret(ref, label=path)
            code = self._code()
            base = self.settings.base_url or (code.api_url if code else None) or "https://api.github.com"
            self._gh = self.http(base, headers={"Authorization": f"Bearer {token}",
                                                "Accept": "application/vnd.github+json",
                                                "X-GitHub-Api-Version": "2022-11-28"})
        return self._gh

    def fetch(self, unit, since, cursor) -> Fetched:
        code = self._code()
        owner, repo = split_repo(unit, self.settings.workspace or (code.org if code else ""))
        start = since or self.now() - timedelta(days=self.settings.lookback_days)
        gh = self._client()
        base = f"/repos/{owner}/{repo}"
        open_ = link_pages(gh, f"{base}/issues", params={"state": "open", "per_page": 100},
                           what=f"open issues in {unit}")
        closed = link_pages(gh, f"{base}/issues",
                            params={"state": "closed", "since": start.isoformat(), "per_page": 100},
                            what=f"closed issues in {unit}")
        issues = [i for i in open_ + closed if "pull_request" not in i]
        items = [self._item(unit, i) for i in issues]

        milestones = link_pages(gh, f"{base}/milestones", params={"state": "all", "per_page": 100},
                                what=f"milestones in {unit}")
        recent = [m for m in milestones
                  if m.get("state") == "open" or (parse_ts(m.get("updated_at")) or start) >= start]
        projects = [self._project(unit, m, items) for m in recent]
        moves = self.date_moves(projects)
        return Fetched({"work_items": items, "projects": projects, "project_date_changes": moves})

    def _item(self, unit: str, i: dict) -> dict[str, Any]:
        labels = [lbl["name"] for lbl in i.get("labels") or [] if isinstance(lbl, dict) and lbl.get("name")]
        closed = i.get("state") == "closed"
        if closed:
            cat = "canceled" if i.get("state_reason") in CANCELED_REASONS else "done"
        else:
            cat = tk.category_from_labels(labels, self.settings.state_labels) or "todo"
            if cat in ("done", "canceled"):
                cat = "todo"  # an open issue is not finished whatever its labels say
        people = i.get("assignees") or ([i["assignee"]] if i.get("assignee") else [])
        who = (people[0] or {}).get("login") if people else None
        milestone = i.get("milestone") or {}
        closed_at = parse_ts(i.get("closed_at"))
        return {
            "source_id": i.get("node_id") or str(i.get("id")),
            "key": f"{unit}#{i.get('number')}",
            "team_key": unit,
            "title": i.get("title"),
            "state": i.get("state"),
            "state_type": tk.CATEGORY_TO_TYPE[cat],
            "state_category": cat,
            "priority": tk.priority_from_labels(labels, self.settings.priority_labels),
            "estimate": None,
            "assignee_raw": who,
            "assignee_id": self.member(who),
            "project": milestone.get("title"),
            "project_id": (milestone.get("node_id") or str(milestone["id"])) if milestone.get("id") else None,
            "labels": labels,
            "cycle_number": None,
            "created_at": parse_ts(i.get("created_at")),
            "updated_at": parse_ts(i.get("updated_at")),
            "completed_at": closed_at if cat == "done" else None,
            "canceled_at": closed_at if cat == "canceled" else None,
            "url": i.get("html_url"),
        }

    def _project(self, unit: str, m: dict, items: list[dict]) -> dict[str, Any]:
        sid = m.get("node_id") or str(m.get("id"))
        n_open, n_closed = m.get("open_issues") or 0, m.get("closed_issues") or 0
        total = n_open + n_closed
        wip = sum(1 for it in items if it["project_id"] == sid and it["state_type"] == "started")
        closed = m.get("state") == "closed"
        status_type = "completed" if closed else ("started" if n_closed or wip else "planned")
        target = tk.to_date(m.get("due_on"))
        progress = n_closed / total if total else 0.0
        rag, reason = tk.derive_rag(status_type=status_type, target_date=target, progress=progress,
                                    today=self.now().date(), has_health=False)
        return {
            "source_id": sid,
            "name": m.get("title"),
            "url": m.get("html_url"),
            "status": m.get("state"),
            "status_type": status_type,
            "rag": rag,
            "rag_reason": reason,
            **tk.group_meta(m.get("title"), self.ctx.config.groups),
            "progress": progress,
            "scope": total,
            "target_date": target,
            "team_keys": [unit],
            "issues_total": total,
            "issues_done": n_closed,
            "issues_wip": wip,
            "issues_open": max(n_open - wip, 0),
            "created_at": parse_ts(m.get("created_at")),
            "updated_at": parse_ts(m.get("updated_at")),
            "completed_at": parse_ts(m.get("closed_at")) if closed else None,
        }


register(GithubIssuesCollector)
