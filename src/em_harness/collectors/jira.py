"""Tracker collector for Jira Cloud (REST API v3 and the Agile API).

Three units, each feeding its own tables:

- `issues`  -> work_items: open issues of the configured project plus anything
               updated inside the lookback window, found with JQL. Epics are not
               work items; they are projects. A child of an epic links to it
               through `project` / `project_id`.
- `sprints` -> work_cycles: sprints of the project's scrum and team-managed boards that are active,
               upcoming, or ended inside the last 12 weeks. `number` is the sprint
               id, which is what work_items.cycle_number holds.
- `epics`   -> projects and project_date_changes: the project's epics with child
               issue counts, a dates-and-progress RAG, and target-date moves
               detected between snapshots.

Authentication is HTTP basic with the account email (`account`) and an API token
(`credential`), both credential references. Story points, sprint, start and
target dates are custom fields that differ per site; name them in `field_map`.
Without a target-date field an epic's due date is used.
"""
from __future__ import annotations

import base64
from datetime import timedelta
from typing import Any

from ..storage.db import parse_ts
from . import tracker as tk
from .base import Collector, Fetched
from .http import HttpClient, HttpError, paginate
from .registry import register

CYCLE_HISTORY_DAYS = 84
PARENT_CHUNK = 50
CANCELED_WORDS = {"won't do", "won't fix", "wont do", "wont fix", "duplicate", "cannot reproduce",
                  "canceled", "cancelled", "declined", "abandoned", "obsolete", "rejected"}
BASE_FIELDS = ["summary", "status", "priority", "assignee", "labels", "created", "updated",
               "resolutiondate", "resolution", "duedate", "parent", "issuetype", "statuscategorychangedate"]


def jql_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


class JiraCollector(tk.SnapshotDateMoves, Collector):
    name = "jira"
    section = "tracker"
    kind = "jira"
    tables = {"work_items": "snapshot", "work_cycles": "snapshot", "projects": "snapshot",
              "project_date_changes": "append"}
    empty_ok = frozenset({"work_cycles", "projects"})
    max_age_minutes = 6 * 60

    def units(self) -> list[str]:
        return ["issues", "sprints", "epics"]

    def _client(self) -> HttpClient:
        if not hasattr(self, "_jira"):
            pair = f"{self.secret('account')}:{self.secret('credential')}".encode()
            self._jira = self.http(self.settings.base_url.rstrip("/"),
                                   headers={"Authorization": "Basic " + base64.b64encode(pair).decode()})
        return self._jira

    def _field(self, key: str) -> str | None:
        return self.settings.field_map.get(key)

    def fetch(self, unit, since, cursor) -> Fetched:
        return {"issues": self._issues, "sprints": self._sprints, "epics": self._epics}[unit](since)

    def _search(self, jql: str, fields: list[str]) -> list[dict]:
        def page(token):
            body = {"jql": jql, "fields": fields, "maxResults": 100}
            if token:
                body["nextPageToken"] = token
            data = self._client().post("/rest/api/3/search/jql", json=body) or {}
            nxt = None if data.get("isLast", True) else data.get("nextPageToken")
            return data.get("issues") or [], nxt
        return paginate(page, what="issues")

    def _scope_jql(self, since, extra: str) -> str:
        start = since or self.now() - timedelta(days=self.settings.lookback_days)
        return (f"project = {jql_quote(self.settings.project)} AND {extra}"
                f"(statusCategory != Done OR updated >= {jql_quote(start.date().isoformat())}) ORDER BY updated DESC")

    # ---------------------------------------------------------------- state

    def _state(self, fields: dict) -> tuple[str | None, str | None, str | None]:
        """(state name, state_type, state_category)."""
        status = fields.get("status") or {}
        name = status.get("name")
        cat_key = (status.get("statusCategory") or {}).get("key")
        resolution = ((fields.get("resolution") or {}).get("name") or "").casefold()
        if cat_key == "done":
            stype = "canceled" if (resolution in CANCELED_WORDS or (name or "").casefold() in CANCELED_WORDS) \
                else "completed"
        elif cat_key == "indeterminate":
            stype = "started"
        elif cat_key == "new":
            stype = "backlog" if (name or "").casefold() == "backlog" else "unstarted"
        else:
            stype = None
        return name, stype, tk.category(stype, name, self.settings.review_states)

    def _closed_at(self, fields: dict, stype: str | None):
        at = parse_ts(fields.get("resolutiondate")) or parse_ts(fields.get("statuscategorychangedate"))
        return (at if stype == "completed" else None), (at if stype == "canceled" else None)

    # ---------------------------------------------------------------- issues

    def _issues(self, since) -> Fetched:
        fields = BASE_FIELDS + [f for f in (self._field("estimate"), self._field("sprint")) if f]
        raw = self._search(self._scope_jql(since, ""), fields)
        items = [self._item(i) for i in raw
                 if ((i.get("fields") or {}).get("issuetype") or {}).get("hierarchyLevel", 0) < 1]
        return Fetched({"work_items": items})

    def _sprint_id(self, value: Any) -> int | None:
        sprints = [s for s in value if isinstance(s, dict)] if isinstance(value, list) else []
        if not sprints:
            return None
        active = [s for s in sprints if s.get("state") == "active"]
        return (active or sprints)[-1].get("id")

    def _item(self, i: dict) -> dict[str, Any]:
        f = i.get("fields") or {}
        name, stype, cat = self._state(f)
        who = f.get("assignee") or {}
        parent = f.get("parent") or {}
        parent_is_epic = ((parent.get("fields") or {}).get("issuetype") or {}).get("hierarchyLevel") == 1
        done_at, canceled_at = self._closed_at(f, stype)
        estimate = f.get(self._field("estimate")) if self._field("estimate") else None
        return {
            "source_id": i.get("id"),
            "key": i.get("key"),
            "team_key": self.settings.project,
            "title": f.get("summary"),
            "state": name,
            "state_type": stype,
            "state_category": cat,
            "priority": tk.priority_from_name((f.get("priority") or {}).get("name")),
            "estimate": float(estimate) if isinstance(estimate, (int, float)) else None,
            "assignee_raw": who.get("displayName"),
            "assignee_email": who.get("emailAddress"),
            "assignee_id": self.member(who.get("emailAddress"), who.get("displayName"), who.get("accountId"))
            if who else None,
            "project": (parent.get("fields") or {}).get("summary") if parent_is_epic else None,
            "project_id": parent.get("id") if parent_is_epic else None,
            "parent_key": parent.get("key"),
            "labels": list(f.get("labels") or []),
            "cycle_number": self._sprint_id(f.get(self._field("sprint"))) if self._field("sprint") else None,
            "due_date": tk.to_date(f.get("duedate")),
            "created_at": parse_ts(f.get("created")),
            "updated_at": parse_ts(f.get("updated")),
            "started_at": parse_ts(f.get("statuscategorychangedate")) if stype == "started" else None,
            "completed_at": done_at,
            "canceled_at": canceled_at,
            "url": f"{self.settings.base_url.rstrip('/')}/browse/{i.get('key')}",
        }

    # ---------------------------------------------------------------- sprints

    def _paged_values(self, path: str, params: dict, what: str) -> list[dict]:
        def page(start):
            data = self._client().get(path, params={**params, "startAt": start or 0, "maxResults": 50}) or {}
            values = data.get("values") or []
            done = data.get("isLast", True) or not values
            return values, None if done else (start or 0) + len(values)
        return paginate(page, what=what)

    def _sprints(self, since) -> Fetched:
        # Company-managed boards with sprints are type "scrum"; team-managed boards are
        # type "simple" whether or not their sprints feature is on. Kanban boards never
        # have sprints.
        boards = [b for b in self._paged_values("/rest/agile/1.0/board",
                                                {"projectKeyOrId": self.settings.project}, "boards")
                  if b.get("type") != "kanban"]
        now = self.now()
        horizon = min(since or now, now - timedelta(days=CYCLE_HISTORY_DAYS))
        seen: dict[Any, dict] = {}
        for b in boards:
            try:
                sprints = self._paged_values(f"/rest/agile/1.0/board/{b['id']}/sprint",
                                             {"state": "active,closed,future"}, f"sprints of board {b['id']}")
            except HttpError as e:
                # A team-managed board with sprints turned off answers 400 "does not
                # support sprints": it has none, which is not a failure. Anything else is.
                if b.get("type") == "simple" and e.status == 400:
                    continue
                raise
            for s in sprints:
                ended = parse_ts(s.get("completeDate")) or parse_ts(s.get("endDate"))
                if s.get("state") == "closed" and (ended is None or ended < horizon):
                    continue
                seen.setdefault(s.get("id"), s)
        rows = [{
            "source_id": str(s.get("id")),
            "team_key": self.settings.project,
            "number": s.get("id"),
            "name": s.get("name"),
            "starts_at": parse_ts(s.get("startDate")),
            "ends_at": parse_ts(s.get("endDate")),
            "is_current": s.get("state") == "active",
        } for s in seen.values()]
        return Fetched({"work_cycles": rows})

    # ---------------------------------------------------------------- epics

    def _epics(self, since) -> Fetched:
        fields = BASE_FIELDS + [f for f in (self._field("start_date"), self._field("target_date")) if f]
        epics = self._search(self._scope_jql(since, "issuetype = Epic AND "), fields)
        children: dict[str, list[str | None]] = {}
        keys = [e["key"] for e in epics]
        for n in range(0, len(keys), PARENT_CHUNK):
            chunk = ", ".join(jql_quote(k) for k in keys[n:n + PARENT_CHUNK])
            for c in self._search(f"parent in ({chunk})", ["status", "resolution", "parent"]):
                cf = c.get("fields") or {}
                children.setdefault((cf.get("parent") or {}).get("key"), []).append(self._state(cf)[1])
        projects = [self._project(e, children.get(e["key"], [])) for e in epics]
        return Fetched({"projects": projects, "project_date_changes": self.date_moves(projects)})

    def _project(self, e: dict, child_types: list[str | None]) -> dict[str, Any]:
        f = e.get("fields") or {}
        name, stype, _ = self._state(f)
        status_type = {"unstarted": "planned"}.get(stype or "", stype)
        counts = tk.issue_counts(child_types)
        progress = counts["issues_done"] / counts["issues_total"] if counts["issues_total"] else 0.0
        target_key = self._field("target_date")
        target = tk.to_date(f.get(target_key) if target_key else None) or tk.to_date(f.get("duedate"))
        start_key = self._field("start_date")
        rag, reason = tk.derive_rag(status_type=status_type, target_date=target, progress=progress,
                                    today=self.now().date(), has_health=False)
        who = f.get("assignee") or {}
        done_at, canceled_at = self._closed_at(f, stype)
        return {
            "source_id": e.get("id"),
            "name": f.get("summary"),
            "url": f"{self.settings.base_url.rstrip('/')}/browse/{e.get('key')}",
            "status": name,
            "status_type": status_type,
            "rag": rag,
            "rag_reason": reason,
            "lead_raw": who.get("displayName"),
            "lead_id": self.member(who.get("emailAddress"), who.get("displayName"), who.get("accountId"))
            if who else None,
            **tk.group_meta(f.get("summary"), self.ctx.config.groups),
            "progress": progress,
            "scope": counts["issues_total"],
            "start_date": tk.to_date(f.get(start_key)) if start_key else None,
            "target_date": target,
            "team_keys": [self.settings.project],
            **counts,
            "created_at": parse_ts(f.get("created")),
            "updated_at": parse_ts(f.get("updated")),
            "started_at": parse_ts(f.get("statuscategorychangedate")) if stype == "started" else None,
            "completed_at": done_at,
            "canceled_at": canceled_at,
        }


register(JiraCollector)
