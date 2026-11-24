"""TrackerWriter for GitHub Issues (REST API).

Issues are addressed as `<repo>#<number>` (the collector's key) or
`<owner>/<repo>#<number>`; the owner defaults to `sources.tracker.workspace` or
`sources.code.org`.

GitHub has only open and closed. `set_state` closes as completed (done) or not
planned (canceled); open categories are expressed through the configured
`state_labels`, and reopen a closed issue. Priority is a label too, found through
`priority_labels` and the built-in P0-P3 / "priority: high" forms. Labels must
already exist in the repository: adding an unknown name would silently create a
new label. The repository milestone stands in for a project. There are no due
dates, milestones under milestones, or project and initiative health posts;
those raise NotSupported.
"""
from __future__ import annotations

import urllib.parse
from typing import Any

from ..collectors import tracker as tk
from ..collectors.github import split_repo
from ..collectors.http import link_pages
from .protocol import (BaseWriter, IssueView, TrackerWriteError, check_labels, check_priority, fold,
                       pick_one, require_text)


class GithubIssuesWriter(BaseWriter):
    kind = "github_issues"

    def __init__(self, *args: Any, default_owner: str = "", **kw: Any):
        super().__init__(*args, **kw)
        self.default_owner = default_owner
        self._repo_labels: dict[str, list[str]] = {}

    # ---------------------------------------------------------------- plumbing

    def _split(self, target: str) -> tuple[str, int]:
        repo, sep, num = (target or "").strip().rpartition("#")
        if not sep or not repo or not num.isdigit():
            raise TrackerWriteError(f"expected <repo>#<number>, got {target!r}")
        return self._base(repo), int(num)

    def _base(self, repo: str) -> str:
        owner, name = split_repo(repo.strip(), self.default_owner)
        if not owner or not name:
            raise TrackerWriteError(f"cannot tell the owner of {repo!r}; write owner/name or set "
                                    f"sources.tracker.workspace")
        return f"/repos/{owner}/{name}"

    def _issue(self, target: str) -> tuple[str, int, dict]:
        base, n = self._split(target)
        return base, n, self.client.get(f"{base}/issues/{n}") or {}

    def _labels_of(self, issue: dict) -> list[str]:
        return [lbl["name"] for lbl in issue.get("labels") or [] if isinstance(lbl, dict) and lbl.get("name")]

    def _repo_label_names(self, base: str) -> list[str]:
        if base not in self._repo_labels:
            rows = link_pages(self.client, f"{base}/labels", params={"per_page": 100}, what="labels")
            self._repo_labels[base] = [r["name"] for r in rows if r.get("name")]
        return self._repo_labels[base]

    def _existing(self, base: str, names: list[str]) -> list[str]:
        """Repository label names (in the repository's spelling) for `names`."""
        have = {fold(n): n for n in self._repo_label_names(base)}
        missing = [n for n in names if fold(n) not in have]
        if missing:
            raise TrackerWriteError(f"label(s) {', '.join(missing)} do not exist in {base.split('/', 2)[-1]}; "
                                    f"create them first (adding would silently create a new label)")
        return [have[fold(n)] for n in names]

    def _category(self, issue: dict) -> str:
        if issue.get("state") == "closed":
            return "canceled" if issue.get("state_reason") in ("not_planned", "duplicate") else "done"
        cat = tk.category_from_labels(self._labels_of(issue), self.settings.state_labels) or "todo"
        return "todo" if cat in ("done", "canceled") else cat

    def _priority_table(self) -> dict[str, int]:
        return {**tk.DEFAULT_PRIORITY_LABELS, **{fold(k): v for k, v in self.settings.priority_labels.items()}}

    def _login(self, raw: str) -> str:
        person = self.person(raw)
        if not person.handles.github:
            raise TrackerWriteError(f"{person.id} has no handles.github; cannot assign on GitHub")
        return person.handles.github

    def _me(self) -> str | None:
        return (self.client.get("/user") or {}).get("login")

    def _edit_labels(self, base: str, n: int, add: list[str], remove: list[str]) -> None:
        if add:
            self._mutate("POST", f"{base}/issues/{n}/labels", json={"labels": add})
        for name in remove:
            self._mutate("DELETE", f"{base}/issues/{n}/labels/{urllib.parse.quote(name, safe='')}")

    # ---------------------------------------------------------------- reads

    def get_issue(self, target: str) -> IssueView:
        _, _, i = self._issue(target)
        people = i.get("assignees") or []
        labels = self._labels_of(i)
        return IssueView(key=target, state=i.get("state"), state_category=self._category(i), labels=labels,
                         assignee_raw=(people[0] or {}).get("login") if people else None,
                         priority=tk.priority_from_labels(labels, self.settings.priority_labels))

    def get_comments(self, target: str) -> list[dict[str, Any]]:
        base, n = self._split(target)
        rows = link_pages(self.client, f"{base}/issues/{n}/comments", params={"per_page": 100}, what="comments")
        me = self._me()
        out = []
        for c in rows:
            login = (c.get("user") or {}).get("login")
            out.append({"id": str(c.get("id")), "author_raw": login,
                        "author_id": self.identity.resolve(login, "github_issues") if login else None,
                        "body": c.get("body") or "", "created_at": c.get("created_at"),
                        "own": bool(me) and login == me})
        return out

    def _category_for_name(self, state: str) -> str:
        if fold(state) == "open":
            return "todo"
        if fold(state) == "closed":
            return "done"
        for label, cat in self.settings.state_labels.items():
            if fold(label) == fold(state):
                return cat
        raise TrackerWriteError(f"no state {state!r}: use open, closed, or one of the configured "
                                f"state_labels ({', '.join(self.settings.state_labels) or 'none'})")

    def state_category(self, target: str, state: str) -> str | None:
        return self._category_for_name(state)

    # ---------------------------------------------------------------- writes

    def comment(self, target: str, *, body: str) -> dict:
        require_text(body, "comment body")
        base, n = self._split(target)
        r = self._mutate("POST", f"{base}/issues/{n}/comments", json={"body": body}, fake={"id": "<dry-run>"}) or {}
        return {"comment_id": str(r.get("id")) if r.get("id") is not None else None}

    def delete_own_comment(self, target: str, *, comment_id: str) -> dict:
        cid = require_text(str(comment_id), "comment id").strip()
        base, n = self._split(target)
        c = self.client.get(f"{base}/issues/comments/{cid}") or {}
        if not (c.get("issue_url") or "").endswith(f"/issues/{n}"):
            raise TrackerWriteError(f"comment {cid} does not belong to {target}")
        me = self._me()
        if not me or (c.get("user") or {}).get("login") != me:
            raise TrackerWriteError(f"comment {cid} was not written by this account; refusing to delete it")
        self._mutate("DELETE", f"{base}/issues/comments/{cid}")
        return {"deleted": cid}

    def add_labels(self, target: str, *, labels: list[str]) -> dict:
        names = check_labels(labels)
        base, n, issue = self._issue(target)
        have = {fold(x) for x in self._labels_of(issue)}
        add = [x for x in self._existing(base, names) if fold(x) not in have]
        self._edit_labels(base, n, add, [])
        return {"labels": names, "changed": bool(add)}

    def remove_labels(self, target: str, *, labels: list[str]) -> dict:
        names = check_labels(labels)
        base, n, issue = self._issue(target)
        wanted = {fold(x) for x in names}
        remove = [x for x in self._labels_of(issue) if fold(x) in wanted]
        self._edit_labels(base, n, [], remove)
        return {"labels": names, "changed": bool(remove)}

    def set_state(self, target: str, *, category: str | None = None, state: str | None = None) -> dict:
        cat = self._category_for_name(state) if state is not None else category
        if cat not in tk.CATEGORY_TO_TYPE:
            raise TrackerWriteError(f"unknown state category {cat!r} ({', '.join(tk.STATE_CATEGORIES)})")
        base, n, issue = self._issue(target)
        if cat in ("done", "canceled"):
            reason = "completed" if cat == "done" else "not_planned"
            if self._category(issue) != cat:
                self._mutate("PATCH", f"{base}/issues/{n}", json={"state": "closed", "state_reason": reason})
            return {"state": "closed", "category": cat}
        state_labels = {fold(k): k for k in self.settings.state_labels}
        mapped = [k for k, v in self.settings.state_labels.items() if v == cat]
        if state is not None and fold(state) in state_labels:
            mapped = [state_labels[fold(state)]]
        if len(mapped) > 1:
            raise TrackerWriteError(f"several state labels mean {cat!r} ({', '.join(mapped)}); name the state")
        if not mapped and cat != "todo":
            raise TrackerWriteError(f"no state label means {cat!r}; configure sources.tracker.state_labels")
        current = self._labels_of(issue)
        add = [x for x in self._existing(base, mapped) if fold(x) not in {fold(c) for c in current}]
        remove = [x for x in current if fold(x) in state_labels and fold(x) not in {fold(m) for m in mapped}]
        if issue.get("state") == "closed":
            self._mutate("PATCH", f"{base}/issues/{n}", json={"state": "open"})
        self._edit_labels(base, n, add, remove)
        return {"state": "open", "category": cat, "label": mapped[0] if mapped else None}

    def set_priority(self, target: str, *, priority: int) -> dict:
        check_priority(priority)
        base, n, issue = self._issue(target)
        table = self._priority_table()
        current = self._labels_of(issue)
        label = None
        if priority:
            configured = {fold(k) for k in self.settings.priority_labels}
            hits = [x for x in self._repo_label_names(base) if table.get(fold(x)) == priority]
            if not hits:
                raise TrackerWriteError(f"no label in this repository means priority {priority}; "
                                        f"add one or map it in sources.tracker.priority_labels")
            label = sorted(hits, key=lambda x: (fold(x) not in configured, fold(x)))[0]
        add = [label] if label and fold(label) not in {fold(c) for c in current} else []
        remove = [x for x in current if table.get(fold(x)) and (label is None or fold(x) != fold(label))]
        self._edit_labels(base, n, add, remove)
        return {"priority": priority, "label": label}

    def set_assignee(self, target: str, *, assignee: str | None) -> dict:
        clear = assignee is None or fold(assignee) in {"", "none", "null", "-", "unassigned"}
        logins = [] if clear else [self._login(assignee)]
        base, n, issue = self._issue(target)
        current = [(a or {}).get("login") for a in issue.get("assignees") or []]
        if [fold(x) for x in current] != [fold(x) for x in logins]:
            self._mutate("PATCH", f"{base}/issues/{n}", json={"assignees": logins})
        return {"assignee": None if clear else self.identity.lookup(assignee)}

    def _milestone(self, base: str, title: str) -> dict:
        rows = link_pages(self.client, f"{base}/milestones", params={"state": "all", "per_page": 100},
                          what="milestones")
        return pick_one([m for m in rows if fold(m.get("title")) == fold(title)], "milestone", title,
                        [m.get("title") or "" for m in rows])

    def set_project(self, target: str, *, project: str | None, milestone: str | None = None) -> dict:
        if milestone:
            raise self._unsupported("a milestone inside a milestone")
        clear = project is None or fold(project) in {"", "none", "null", "-"}
        base, n, issue = self._issue(target)
        ms = None if clear else self._milestone(base, project)
        number = ms["number"] if ms else None
        if ((issue.get("milestone") or {}).get("number")) != number:
            self._mutate("PATCH", f"{base}/issues/{n}", json={"milestone": number})
        return {"project": ms.get("title") if ms else None}

    def create_issue(self, target: str, *, title: str, body: str | None = None, labels: list[str] | None = None,
                     priority: int | None = None, assignee: str | None = None, state: str | None = None,
                     project: str | None = None, milestone: str | None = None,
                     due_date: str | None = None) -> dict:
        require_text(title, "issue title")
        for name, value in (("state", state), ("milestone", milestone), ("due_date", due_date)):
            if value:
                raise self._unsupported(f"{name} at creation")
        if not target:
            raise TrackerWriteError("create_issue needs the repository as its target")
        base = self._base(target)
        data: dict[str, Any] = {"title": title.strip()}
        if body:
            data["body"] = body
        names = self._existing(base, check_labels(labels)) if labels else []
        if priority:
            check_priority(priority)
            table = self._priority_table()
            hits = [x for x in self._repo_label_names(base) if table.get(fold(x)) == priority]
            if not hits:
                raise TrackerWriteError(f"no label in this repository means priority {priority}")
            names.append(sorted(hits, key=fold)[0])
        if names:
            data["labels"] = names
        if assignee:
            data["assignees"] = [self._login(assignee)]
        if project:
            data["milestone"] = self._milestone(base, project)["number"]
        r = self._mutate("POST", f"{base}/issues", json=data, fake={"number": "<dry-run>", "html_url": None}) or {}
        return {"key": f"{target}#{r.get('number')}", "url": r.get("html_url")}
