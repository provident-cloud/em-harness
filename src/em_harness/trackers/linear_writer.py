"""TrackerWriter for Linear (GraphQL API). Supports every operation.

Issues are addressed by their key (`ENG-123`); Linear's `issue(id:)` accepts the
key, so one read returns the internal id, team, state, labels and links that the
write then needs. Project health is not a field in Linear: it travels on a project
update post (`projectUpdateCreate`), and initiative health on an initiative update
post. Project names are not unique across a workspace, so a name is narrowed to
the issue's (or the configured) team and refused when still ambiguous.
"""
from __future__ import annotations

import re
from typing import Any

from ..collectors import tracker as tk
from ..collectors.http import GraphQLError, graphql_pages
from .protocol import (BaseWriter, IssueView, TrackerWriteError, canonical_health, check_labels,
                       check_priority, fold, parse_day, pick_one, require_text)

TO_LINEAR_HEALTH = {"on_track": "onTrack", "at_risk": "atRisk", "off_track": "offTrack"}
_SLUG_RE = re.compile(r"([0-9a-f]{12})(?:[/?#]|$)")

ISSUE_QUERY = """
query WriterIssue($id: String!) {
  issue(id: $id) {
    id identifier priority dueDate
    state { id name type }
    team { id key name }
    assignee { id name displayName email }
    project { id name }
    projectMilestone { id name }
    labels(first: 250) { nodes { id name } }
  }
}
"""

LABELS_QUERY = """
query WriterLabels($teamId: ID!, $after: String) {
  issueLabels(filter: {or: [{team: {id: {eq: $teamId}}}, {team: {null: true}}]}, first: 250, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes { id name }
  }
}
"""

STATES_QUERY = """
query WriterStates($teamId: ID!) {
  workflowStates(filter: {team: {id: {eq: $teamId}}}, first: 100) { nodes { id name type position } }
}
"""

TEAM_QUERY = """
query WriterTeam($key: String!) {
  teams(filter: {key: {eq: $key}}, first: 2) { nodes { id key name } }
}
"""

USERS_QUERY = """
query WriterUsers($filter: UserFilter) {
  users(filter: $filter, first: 5) { nodes { id name displayName email } }
}
"""

COMMENTS_QUERY = """
query WriterComments($id: String!, $after: String) {
  issue(id: $id) {
    comments(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { id body createdAt user { id name displayName email } }
    }
  }
}
"""

VIEWER_QUERY = "query WriterViewer { viewer { id } }"

COMMENT_QUERY = """
query WriterComment($id: String!) {
  comment(id: $id) { id user { id } issue { identifier } }
}
"""

PROJECTS_QUERY = """
query WriterProjects($name: String!) {
  projects(filter: {name: {eqIgnoreCase: $name}}, first: 10) {
    nodes { id name targetDate teams(first: 10) { nodes { key } } }
  }
}
"""

MILESTONES_QUERY = """
query WriterMilestones($id: String!) {
  project(id: $id) { projectMilestones(first: 100) { nodes { id name } } }
}
"""

INITIATIVES_QUERY = """
query WriterInitiatives($filter: InitiativeFilter) {
  initiatives(filter: $filter, first: 2) { nodes { id name } }
}
"""

COMMENT_CREATE = """
mutation WriterCommentCreate($input: CommentCreateInput!) {
  commentCreate(input: $input) { success comment { id } }
}
"""

COMMENT_DELETE = """
mutation WriterCommentDelete($id: String!) {
  commentDelete(id: $id) { success }
}
"""

ISSUE_UPDATE = """
mutation WriterIssueUpdate($id: String!, $input: IssueUpdateInput!) {
  issueUpdate(id: $id, input: $input) { success issue { id identifier } }
}
"""

ISSUE_CREATE = """
mutation WriterIssueCreate($input: IssueCreateInput!) {
  issueCreate(input: $input) { success issue { id identifier url } }
}
"""

PROJECT_FIELDS_UPDATE = """
mutation WriterProjectUpdate($id: String!, $input: ProjectUpdateInput!) {
  projectUpdate(id: $id, input: $input) { success }
}
"""

PROJECT_POST = """
mutation WriterProjectPost($input: ProjectUpdateCreateInput!) {
  projectUpdateCreate(input: $input) { success projectUpdate { id url } }
}
"""

INITIATIVE_POST = """
mutation WriterInitiativePost($input: InitiativeUpdateCreateInput!) {
  initiativeUpdateCreate(input: $input) { success initiativeUpdate { id url } }
}
"""


class LinearWriter(BaseWriter):
    kind = "linear"

    # ---------------------------------------------------------------- plumbing

    def _q(self, query: str, variables: dict[str, Any] | None = None) -> dict:
        try:
            return self.client.graphql(query, variables)
        except GraphQLError as e:
            raise TrackerWriteError(str(e)) from None

    def _m(self, query: str, variables: dict[str, Any], field: str, fake: dict) -> dict:
        body = self._mutate("POST", "", json={"query": query.strip(), "variables": variables},
                            fake={"data": {field: {"success": True, **fake}}})
        body = body or {}
        if body.get("errors"):
            raise TrackerWriteError(f"Linear refused {field}: {str(body['errors'])[:300]}")
        result = (body.get("data") or {}).get(field) or {}
        if not result.get("success"):
            raise TrackerWriteError(f"Linear did not report success for {field}")
        return result

    def _issue(self, key: str) -> dict:
        issue = self._q(ISSUE_QUERY, {"id": key}).get("issue")
        if not issue:
            raise TrackerWriteError(f"no Linear issue {key!r}")
        return issue

    def _update(self, issue: dict, patch: dict[str, Any]) -> None:
        self._m(ISSUE_UPDATE, {"id": issue["id"], "input": patch}, "issueUpdate", {"issue": None})

    def _labels(self, team_id: str) -> list[dict]:
        return graphql_pages(self.client, LABELS_QUERY, {"teamId": team_id},
                             lambda d: d.get("issueLabels"), what="labels")

    def _label_ids(self, names: list[str], team_id: str) -> list[str]:
        available = self._labels(team_id)
        by_name: dict[str, list[str]] = {}
        for lbl in available:
            by_name.setdefault(fold(lbl["name"]), []).append(lbl["id"])
        out, missing = [], []
        for n in names:
            ids = by_name.get(fold(n))
            if not ids:
                missing.append(n)
            elif len(ids) > 1:
                raise TrackerWriteError(f"{len(ids)} labels named {n!r} are visible to this team; refusing to guess")
            else:
                out.append(ids[0])
        if missing:
            raise TrackerWriteError(f"unknown label(s) {', '.join(missing)} (checked team and workspace labels)")
        return out

    def _states(self, team_id: str) -> list[dict]:
        return (self._q(STATES_QUERY, {"teamId": team_id}).get("workflowStates") or {}).get("nodes") or []

    def _category(self, st: dict) -> str | None:
        return tk.category(st.get("type"), st.get("name"), self.settings.review_states)

    def _pick_state(self, states: list[dict], *, category: str | None, state: str | None) -> dict:
        names = [s["name"] for s in states]
        if state is not None:
            return pick_one([s for s in states if fold(s["name"]) == fold(state)], "workflow state", state, names)
        if category not in tk.CATEGORY_TO_TYPE:
            raise TrackerWriteError(f"unknown state category {category!r} ({', '.join(tk.STATE_CATEGORIES)})")
        hits = [s for s in states if self._category(s) == category]
        if not hits:
            raise TrackerWriteError(f"no workflow state in category {category!r}; available: {', '.join(names)}")
        return min(hits, key=lambda s: (s.get("position") is None, s.get("position") or 0, s["name"]))

    def _user_id(self, raw: str) -> str:
        person = self.person(raw)
        handle = person.handles.email or person.handles.tracker
        if handle and "@" in handle:
            flt = {"email": {"eq": handle}}
        else:
            name = handle or person.display
            flt = {"or": [{"displayName": {"eqIgnoreCase": name}}, {"name": {"eqIgnoreCase": name}}]}
        nodes = (self._q(USERS_QUERY, {"filter": flt}).get("users") or {}).get("nodes") or []
        if len(nodes) != 1:
            what = "no Linear user" if not nodes else f"{len(nodes)} Linear users"
            raise TrackerWriteError(f"{what} for {person.id} (by {handle or person.display}); set handles.email "
                                    f"or handles.tracker to their Linear login")
        return nodes[0]["id"]

    def _team(self, key: str) -> dict:
        nodes = (self._q(TEAM_QUERY, {"key": key.strip()}).get("teams") or {}).get("nodes") or []
        if not nodes:
            raise TrackerWriteError(f"no Linear team with key {key!r}")
        return nodes[0]

    def _project(self, name: str, team_key: str | None) -> dict:
        wanted = require_text(name, "project name").strip()
        nodes = (self._q(PROJECTS_QUERY, {"name": wanted}).get("projects") or {}).get("nodes") or []
        if not nodes:
            raise TrackerWriteError(f"no Linear project named {wanted!r}")
        scoped = [p for p in nodes
                  if team_key and any(t.get("key") == team_key for t in (p.get("teams") or {}).get("nodes") or [])]
        candidates = scoped or nodes
        if len(candidates) > 1:
            raise TrackerWriteError(f"{len(candidates)} projects named {wanted!r}"
                                    f"{' in team ' + team_key if scoped else ''}; refusing to guess")
        return candidates[0]

    def _milestone(self, project: dict, name: str) -> dict:
        data = self._q(MILESTONES_QUERY, {"id": project["id"]}).get("project") or {}
        nodes = (data.get("projectMilestones") or {}).get("nodes") or []
        return pick_one([m for m in nodes if fold(m["name"]) == fold(name)],
                        f"milestone on project {project['name']!r}", name, [m["name"] for m in nodes])

    def _initiative(self, ref: str) -> dict:
        ref = require_text(ref, "initiative").strip()
        m = _SLUG_RE.search(ref.rsplit("/initiative/", 1)[-1]) if ("/" in ref or len(ref) == 12) else None
        flt = {"slugId": {"eq": m.group(1)}} if m else {"name": {"eqIgnoreCase": ref}}
        nodes = (self._q(INITIATIVES_QUERY, {"filter": flt}).get("initiatives") or {}).get("nodes") or []
        if not nodes:
            raise TrackerWriteError(f"no Linear initiative matches {ref!r}")
        if len(nodes) > 1:
            raise TrackerWriteError(f"{ref!r} matches more than one initiative; use its URL")
        return nodes[0]

    # ---------------------------------------------------------------- reads

    def get_issue(self, target: str) -> IssueView:
        i = self._issue(target)
        a = i.get("assignee") or {}
        return IssueView(key=i["identifier"], state=(i.get("state") or {}).get("name"),
                         state_category=self._category(i.get("state") or {}),
                         labels=[n["name"] for n in (i.get("labels") or {}).get("nodes") or []],
                         assignee_raw=a.get("email") or a.get("displayName") or a.get("name"),
                         priority=i.get("priority"))

    def get_comments(self, target: str) -> list[dict[str, Any]]:
        def conn(data: dict) -> dict:
            if not data.get("issue"):
                raise TrackerWriteError(f"no Linear issue {target!r}")
            return data["issue"].get("comments")
        nodes = graphql_pages(self.client, COMMENTS_QUERY, {"id": target}, conn, what="comments")
        me = (self._q(VIEWER_QUERY).get("viewer") or {}).get("id")
        out = []
        for n in nodes:
            u = n.get("user") or {}
            raw = u.get("email") or u.get("displayName") or u.get("name")
            out.append({"id": n["id"], "author_raw": raw,
                        "author_id": self.identity.resolve(raw, "linear") if raw else None,
                        "body": n.get("body") or "", "created_at": n.get("createdAt"),
                        "own": bool(me) and u.get("id") == me})
        return out

    def state_category(self, target: str, state: str) -> str | None:
        issue = self._issue(target)
        return self._category(self._pick_state(self._states(issue["team"]["id"]), category=None, state=state))

    # ---------------------------------------------------------------- writes

    def comment(self, target: str, *, body: str) -> dict:
        require_text(body, "comment body")
        issue = self._issue(target)
        r = self._m(COMMENT_CREATE, {"input": {"issueId": issue["id"], "body": body}}, "commentCreate",
                    {"comment": {"id": "<dry-run>"}})
        return {"comment_id": (r.get("comment") or {}).get("id")}

    def delete_own_comment(self, target: str, *, comment_id: str) -> dict:
        cid = require_text(comment_id, "comment id").strip()
        c = self._q(COMMENT_QUERY, {"id": cid}).get("comment")
        if not c:
            raise TrackerWriteError(f"no Linear comment {cid!r}")
        on = (c.get("issue") or {}).get("identifier")
        if fold(on) != fold(target):
            raise TrackerWriteError(f"comment {cid} belongs to {on}, not {target}")
        me = (self._q(VIEWER_QUERY).get("viewer") or {}).get("id")
        if not me or (c.get("user") or {}).get("id") != me:
            raise TrackerWriteError(f"comment {cid} was not written by this account; refusing to delete it")
        self._m(COMMENT_DELETE, {"id": cid}, "commentDelete", {})
        return {"deleted": cid}

    def _relabel(self, target: str, labels: list[str], add: bool) -> dict:
        names = check_labels(labels)
        issue = self._issue(target)
        current = {n["id"] for n in (issue.get("labels") or {}).get("nodes") or []}
        named = set(self._label_ids(names, issue["team"]["id"]))
        wanted = current | named if add else current - named
        if wanted != current:
            self._update(issue, {"labelIds": sorted(wanted)})
        return {"labels": names, "changed": wanted != current}

    def add_labels(self, target: str, *, labels: list[str]) -> dict:
        return self._relabel(target, labels, True)

    def remove_labels(self, target: str, *, labels: list[str]) -> dict:
        return self._relabel(target, labels, False)

    def set_state(self, target: str, *, category: str | None = None, state: str | None = None) -> dict:
        issue = self._issue(target)
        chosen = self._pick_state(self._states(issue["team"]["id"]), category=category, state=state)
        if (issue.get("state") or {}).get("id") != chosen["id"]:
            self._update(issue, {"stateId": chosen["id"]})
        return {"state": chosen["name"], "category": self._category(chosen)}

    def set_priority(self, target: str, *, priority: int) -> dict:
        check_priority(priority)
        issue = self._issue(target)
        if issue.get("priority") != priority:
            self._update(issue, {"priority": priority})
        return {"priority": priority}

    def set_assignee(self, target: str, *, assignee: str | None) -> dict:
        clear = assignee is None or fold(assignee) in {"", "none", "null", "-", "unassigned"}
        issue = self._issue(target)
        user_id = None if clear else self._user_id(assignee)
        if (issue.get("assignee") or {}).get("id") != user_id:
            self._update(issue, {"assigneeId": user_id})
        return {"assignee": None if clear else self.identity.lookup(assignee)}

    def set_due_date(self, target: str, *, due_date: str | None) -> dict:
        value = parse_day(due_date, "due_date")
        issue = self._issue(target)
        if issue.get("dueDate") != value:
            self._update(issue, {"dueDate": value})
        return {"due_date": value}

    def set_project(self, target: str, *, project: str | None, milestone: str | None = None) -> dict:
        clear = project is None or fold(project) in {"", "none", "null", "-"}
        if clear and milestone:
            raise TrackerWriteError("a milestone needs a project")
        issue = self._issue(target)
        proj = None if clear else self._project(project, issue["team"]["key"])
        patch: dict[str, Any] = {"projectId": proj["id"] if proj else None}
        ms = self._milestone(proj, milestone) if milestone else None
        if ms:
            patch["projectMilestoneId"] = ms["id"]
        same = (issue.get("project") or {}).get("id") == patch["projectId"] and (
            not ms or (issue.get("projectMilestone") or {}).get("id") == ms["id"])
        if not same:
            self._update(issue, patch)
        return {"project": proj["name"] if proj else None, "milestone": ms["name"] if ms else None}

    def create_issue(self, target: str, *, title: str, body: str | None = None, labels: list[str] | None = None,
                     priority: int | None = None, assignee: str | None = None, state: str | None = None,
                     project: str | None = None, milestone: str | None = None,
                     due_date: str | None = None) -> dict:
        require_text(title, "issue title")
        if milestone and not project:
            raise TrackerWriteError("a milestone needs a project")
        if priority is not None:
            check_priority(priority)
        due = parse_day(due_date, "due_date") if due_date is not None else None
        team = self._team(target or self.settings.team_key or "")
        data: dict[str, Any] = {"teamId": team["id"], "title": title.strip()}
        if body:
            data["description"] = body
        if priority is not None:
            data["priority"] = priority
        if labels:
            data["labelIds"] = self._label_ids(check_labels(labels), team["id"])
        if assignee:
            data["assigneeId"] = self._user_id(assignee)
        if state:
            as_cat = state if state in tk.STATE_CATEGORIES else None
            data["stateId"] = self._pick_state(self._states(team["id"]), category=as_cat,
                                               state=None if as_cat else state)["id"]
        if project:
            proj = self._project(project, team["key"])
            data["projectId"] = proj["id"]
            if milestone:
                data["projectMilestoneId"] = self._milestone(proj, milestone)["id"]
        if due:
            data["dueDate"] = due
        r = self._m(ISSUE_CREATE, {"input": data}, "issueCreate",
                    {"issue": {"identifier": "<dry-run>", "url": None}})
        issue = r.get("issue") or {}
        return {"key": issue.get("identifier"), "url": issue.get("url"), "team": team["key"]}

    def project_update(self, target: str, *, body: str, health: str | None = None,
                       target_date: str | None = None) -> dict:
        require_text(body, "project update body")
        h = canonical_health(health)
        when = parse_day(target_date, "target_date") if target_date is not None else None
        proj = self._project(target, self.settings.team_key)
        out: dict[str, Any] = {"project": proj["name"], "health": h}
        if when and proj.get("targetDate") != when:
            self._m(PROJECT_FIELDS_UPDATE, {"id": proj["id"], "input": {"targetDate": when}}, "projectUpdate", {})
            out["target_date"] = when
        post: dict[str, Any] = {"projectId": proj["id"], "body": body}
        if h:
            post["health"] = TO_LINEAR_HEALTH[h]
        r = self._m(PROJECT_POST, {"input": post}, "projectUpdateCreate", {"projectUpdate": {"url": None}})
        out["url"] = (r.get("projectUpdate") or {}).get("url")
        return out

    def initiative_update(self, target: str, *, body: str, health: str | None = None) -> dict:
        require_text(body, "initiative update body")
        h = canonical_health(health)
        ini = self._initiative(target)
        post: dict[str, Any] = {"initiativeId": ini["id"], "body": body}
        if h:
            post["health"] = TO_LINEAR_HEALTH[h]
        r = self._m(INITIATIVE_POST, {"input": post}, "initiativeUpdateCreate",
                    {"initiativeUpdate": {"url": None}})
        return {"initiative": ini["name"], "health": h, "url": (r.get("initiativeUpdate") or {}).get("url")}
