"""TrackerWriter for Jira Cloud (REST API v3).

Supported: comments (read, post, delete own), labels, state changes through the
issue's available transitions, priority, assignee, due date, the parent epic (the
collector treats epics as projects, so `set_project` sets the parent) and issue
creation. Jira has no project or initiative health posts and no milestones under
an epic, so those raise NotSupported.

Priority maps 1..4 onto Jira's default scheme (Highest, High, Medium, Low).
Comments are sent as Atlassian document format, one paragraph per
blank-line-separated block.
"""
from __future__ import annotations

import re
from typing import Any

from ..collectors import tracker as tk
from ..collectors.jira import CANCELED_WORDS, jql_quote
from ..collectors.http import paginate
from .protocol import (BaseWriter, IssueView, TrackerWriteError, check_labels, check_priority, fold,
                       parse_day, pick_one, require_text)

DEFAULT_PRIORITY_NAMES = {1: "Highest", 2: "High", 3: "Medium", 4: "Low"}
_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]*-\d+$")
API = "/rest/api/3"


def adf(text: str) -> dict[str, Any]:
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    return {"type": "doc", "version": 1,
            "content": [{"type": "paragraph", "content": [{"type": "text", "text": b}]} for b in blocks]}


def adf_text(node: Any) -> str:
    if isinstance(node, str):
        return node
    if not isinstance(node, dict):
        return ""
    if node.get("type") == "text":
        return node.get("text") or ""
    parts = [adf_text(c) for c in node.get("content") or []]
    sep = "\n\n" if node.get("type") == "doc" else ""
    return sep.join(p for p in parts if p) if sep else "".join(parts)


class JiraWriter(BaseWriter):
    kind = "jira"

    def _get(self, path: str, params: dict | None = None) -> Any:
        return self.client.get(path, params=params)

    def _issue(self, key: str, fields: str = "status,labels,assignee,priority,duedate,parent,resolution") -> dict:
        return self._get(f"{API}/issue/{key}", {"fields": fields}) or {}

    def _cat(self, name: str | None, cat_key: str | None) -> str | None:
        if cat_key == "done":
            stype = "canceled" if fold(name) in CANCELED_WORDS else "completed"
        elif cat_key == "indeterminate":
            stype = "started"
        elif cat_key == "new":
            stype = "backlog" if fold(name) == "backlog" else "unstarted"
        else:
            return None
        return tk.category(stype, name, self.settings.review_states)

    def _account(self, raw: str) -> str:
        person = self.person(raw)
        query = person.handles.email or person.handles.tracker or person.display
        users = self._get(f"{API}/user/search", {"query": query}) or []
        if len(users) != 1:
            what = "no Jira user" if not users else f"{len(users)} Jira users"
            raise TrackerWriteError(f"{what} for {person.id} (searched {query!r}); set handles.email")
        return users[0]["accountId"]

    def _me(self) -> str | None:
        return (self._get(f"{API}/myself") or {}).get("accountId")

    # ---------------------------------------------------------------- reads

    def get_issue(self, target: str) -> IssueView:
        f = self._issue(target).get("fields") or {}
        st = f.get("status") or {}
        who = f.get("assignee") or {}
        prio = (f.get("priority") or {}).get("name")
        return IssueView(key=target, state=st.get("name"),
                         state_category=self._cat(st.get("name"), (st.get("statusCategory") or {}).get("key")),
                         labels=list(f.get("labels") or []),
                         assignee_raw=who.get("emailAddress") or who.get("displayName"),
                         priority=tk.priority_from_name(prio) if prio else 0)

    def get_comments(self, target: str) -> list[dict[str, Any]]:
        def page(start):
            data = self._get(f"{API}/issue/{target}/comment", {"startAt": start or 0, "maxResults": 100}) or {}
            got = data.get("comments") or []
            nxt = (data.get("startAt") or 0) + len(got)
            return got, nxt if got and nxt < (data.get("total") or 0) else None
        me = self._me()
        out = []
        for c in paginate(page, what="comments"):
            a = c.get("author") or {}
            raw = a.get("emailAddress") or a.get("displayName")
            out.append({"id": str(c.get("id")), "author_raw": raw,
                        "author_id": self.identity.resolve(raw, "jira") if raw else None,
                        "body": adf_text(c.get("body")), "created_at": c.get("created"),
                        "own": bool(me) and a.get("accountId") == me})
        return out

    def _transitions(self, key: str) -> list[dict]:
        return (self._get(f"{API}/issue/{key}/transitions") or {}).get("transitions") or []

    def state_category(self, target: str, state: str) -> str | None:
        t = self._pick_transition(self._transitions(target), category=None, state=state)
        to = t.get("to") or {}
        return self._cat(to.get("name"), (to.get("statusCategory") or {}).get("key"))

    def _pick_transition(self, transitions: list[dict], *, category: str | None, state: str | None) -> dict:
        names = sorted({(t.get("to") or {}).get("name") or t.get("name") for t in transitions})
        if state is not None:
            hits = [t for t in transitions if fold((t.get("to") or {}).get("name")) == fold(state)]
            hits = hits or [t for t in transitions if fold(t.get("name")) == fold(state)]
            return pick_one(hits, "transition to status", state, names)
        if category not in tk.CATEGORY_TO_TYPE:
            raise TrackerWriteError(f"unknown state category {category!r} ({', '.join(tk.STATE_CATEGORIES)})")
        hits = [t for t in transitions
                if self._cat((t.get("to") or {}).get("name"),
                             ((t.get("to") or {}).get("statusCategory") or {}).get("key")) == category]
        if not hits:
            raise TrackerWriteError(f"no available transition into category {category!r}; "
                                    f"reachable statuses: {', '.join(n for n in names if n) or '(none)'}")
        by_status = {(t.get("to") or {}).get("id") for t in hits}
        if len(by_status) > 1:
            raise TrackerWriteError(f"several statuses are in category {category!r} "
                                    f"({', '.join(sorted({(t.get('to') or {}).get('name') for t in hits}))}); "
                                    f"name the state instead")
        return hits[0]

    # ---------------------------------------------------------------- writes

    def comment(self, target: str, *, body: str) -> dict:
        require_text(body, "comment body")
        r = self._mutate("POST", f"{API}/issue/{target}/comment", json={"body": adf(body)},
                         fake={"id": "<dry-run>"}) or {}
        return {"comment_id": str(r.get("id")) if r.get("id") is not None else None}

    def delete_own_comment(self, target: str, *, comment_id: str) -> dict:
        cid = require_text(comment_id, "comment id").strip()
        c = self._get(f"{API}/issue/{target}/comment/{cid}") or {}
        me = self._me()
        if not me or (c.get("author") or {}).get("accountId") != me:
            raise TrackerWriteError(f"comment {cid} was not written by this account; refusing to delete it")
        self._mutate("DELETE", f"{API}/issue/{target}/comment/{cid}")
        return {"deleted": cid}

    def _relabel(self, target: str, labels: list[str], add: bool) -> dict:
        names = check_labels(labels)
        current = {fold(x) for x in (self._issue(target, "labels").get("fields") or {}).get("labels") or []}
        ops = [{"add": n} for n in names if fold(n) not in current] if add else \
              [{"remove": n} for n in names if fold(n) in current]
        if ops:
            self._mutate("PUT", f"{API}/issue/{target}", json={"update": {"labels": ops}})
        return {"labels": names, "changed": bool(ops)}

    def add_labels(self, target: str, *, labels: list[str]) -> dict:
        return self._relabel(target, labels, True)

    def remove_labels(self, target: str, *, labels: list[str]) -> dict:
        return self._relabel(target, labels, False)

    def set_state(self, target: str, *, category: str | None = None, state: str | None = None) -> dict:
        current = self.get_issue(target)
        if (state is not None and fold(current.state) == fold(state)) or \
                (state is None and current.state_category == category):
            return {"state": current.state, "category": current.state_category}
        t = self._pick_transition(self._transitions(target), category=category, state=state)
        self._mutate("POST", f"{API}/issue/{target}/transitions", json={"transition": {"id": t["id"]}})
        to = t.get("to") or {}
        return {"state": to.get("name"), "category": self._cat(to.get("name"),
                                                               (to.get("statusCategory") or {}).get("key"))}

    def set_priority(self, target: str, *, priority: int) -> dict:
        check_priority(priority)
        if priority == 0:
            raise TrackerWriteError("Jira has no 'no priority'; choose 1 (urgent) to 4 (low)")
        name = DEFAULT_PRIORITY_NAMES[priority]
        current = ((self._issue(target, "priority").get("fields") or {}).get("priority") or {}).get("name")
        if fold(current) != fold(name):
            self._mutate("PUT", f"{API}/issue/{target}", json={"fields": {"priority": {"name": name}}})
        return {"priority": priority, "name": name}

    def set_assignee(self, target: str, *, assignee: str | None) -> dict:
        clear = assignee is None or fold(assignee) in {"", "none", "null", "-", "unassigned"}
        account = None if clear else self._account(assignee)
        current = ((self._issue(target, "assignee").get("fields") or {}).get("assignee") or {}).get("accountId")
        if current != account:
            self._mutate("PUT", f"{API}/issue/{target}/assignee", json={"accountId": account})
        return {"assignee": None if clear else self.identity.lookup(assignee)}

    def set_due_date(self, target: str, *, due_date: str | None) -> dict:
        value = parse_day(due_date, "due_date")
        current = (self._issue(target, "duedate").get("fields") or {}).get("duedate")
        if current != value:
            self._mutate("PUT", f"{API}/issue/{target}", json={"fields": {"duedate": value}})
        return {"due_date": value}

    def _epic_key(self, ref: str) -> str:
        ref = ref.strip()
        if _KEY_RE.match(ref):
            return ref
        jql = f"project = {jql_quote(self.settings.project)} AND issuetype = Epic AND summary ~ {jql_quote(ref)}"
        data = self.client.post(f"{API}/search/jql", json={"jql": jql, "fields": ["summary"], "maxResults": 50}) or {}
        hits = [i for i in data.get("issues") or [] if fold((i.get("fields") or {}).get("summary")) == fold(ref)]
        names = [(i.get("fields") or {}).get("summary") or "" for i in data.get("issues") or []]
        return pick_one(hits, "epic", ref, names)["key"]

    def set_project(self, target: str, *, project: str | None, milestone: str | None = None) -> dict:
        if milestone:
            raise self._unsupported("milestones under an epic")
        clear = project is None or fold(project) in {"", "none", "null", "-"}
        epic = None if clear else self._epic_key(project)
        current = ((self._issue(target, "parent").get("fields") or {}).get("parent") or {}).get("key")
        if current != epic:
            self._mutate("PUT", f"{API}/issue/{target}",
                         json={"fields": {"parent": {"key": epic} if epic else None}})
        return {"project": epic}

    def create_issue(self, target: str, *, title: str, body: str | None = None, labels: list[str] | None = None,
                     priority: int | None = None, assignee: str | None = None, state: str | None = None,
                     project: str | None = None, milestone: str | None = None,
                     due_date: str | None = None) -> dict:
        require_text(title, "issue title")
        if state:
            raise self._unsupported("choosing a state at creation (create, then set_state)")
        if milestone:
            raise self._unsupported("milestones under an epic")
        f: dict[str, Any] = {"project": {"key": target or self.settings.project}, "summary": title.strip(),
                             "issuetype": {"name": "Task"}}
        if body:
            f["description"] = adf(body)
        if labels:
            f["labels"] = check_labels(labels)
        if priority:
            f["priority"] = {"name": DEFAULT_PRIORITY_NAMES[check_priority(priority)]}
        if assignee:
            f["assignee"] = {"accountId": self._account(assignee)}
        if project:
            f["parent"] = {"key": self._epic_key(project)}
        if due_date:
            f["duedate"] = parse_day(due_date, "due_date")
        r = self._mutate("POST", f"{API}/issue", json={"fields": f}, fake={"key": "<dry-run>"}) or {}
        return {"key": r.get("key")}
