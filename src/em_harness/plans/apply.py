"""Execute the approved items of a plan through a TrackerWriter.

For each item, in order:

1. Skip it when it is not selected, or was already applied (the `mutations` table
   has an ok or noop row for it, or the plan file says applied): re-applying is a
   no-op.
2. Refuse it unless plan.gate() passes: approved, unchanged since approval,
   approved by id when untrusted, nothing left to fill in, plan not expired.
3. Guardrails, which need the live tracker:
   - never post a status update to a project or initiative listed in
     `cadence.status_updates.never_post`;
   - closing or canceling an issue needs `comments_read_at` from a live comment
     read inside the plan's lifetime;
   - every precondition must hold against the issue as it is now.
4. Run it. The writer sends nothing when there is nothing to change (noop).

Outside a dry run every attempt is recorded in `mutations` and the item's status
and result are written back to the plan file as soon as it finishes, so an
interrupted apply resumes where it stopped. A dry run performs the reads, prints
each request exactly as it would be sent, and records nothing.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from ..collectors.http import GraphQLError, HttpError, PaginationLimit, TransportError
from ..trackers.protocol import IssueView, TrackerWriteError, fold
from . import plan as planmod

REQUEST_LIMIT = 4000
FAILURES = (TrackerWriteError, HttpError, TransportError, GraphQLError, PaginationLimit, ValueError)
STATUS_POSTS = ("project_update", "initiative_update")


@dataclass
class Outcome:
    item_id: str
    action: str
    target: str
    result: str          # ok | noop | error | refused | skipped | already | dry_run
    detail: str = ""
    requests: list[dict[str, Any]] = field(default_factory=list)


class Refused(Exception):
    pass


class MutationLog:
    """The `mutations` table. Opens the store only for the moment it needs it."""

    def __init__(self, db_path: Path):
        self.db_path = db_path

    def _conn(self):
        from ..storage import db
        conn = db.connect(self.db_path)
        db.migrate(conn)
        return conn

    def done(self, plan_id: str) -> set[str]:
        conn = self._conn()
        try:
            rows = conn.execute("SELECT DISTINCT item_id FROM mutations WHERE plan_id = ? AND result IN ('ok', 'noop')",
                                [plan_id]).fetchall()
        finally:
            conn.close()
        return {r[0] for r in rows}

    def record(self, *, plan_id: str, item: dict[str, Any], tracker: str | None, requests: list[dict[str, Any]],
               result: str, detail: str, ts: datetime) -> None:
        conn = self._conn()
        try:
            conn.execute("INSERT INTO mutations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         [plan_id, item["id"], item["action"], item["target"], tracker,
                          summarize(requests), result, detail[:1000],
                          (item.get("approval") or {}).get("by"), ts])
        finally:
            conn.close()


def summarize(requests: list[dict[str, Any]]) -> str:
    text = "\n".join(f"{r['method']} {r['url']} {json.dumps(r.get('json'), sort_keys=True)}" for r in requests)
    return text[:REQUEST_LIMIT]


def check_preconditions(item: dict[str, Any], issue: IssueView) -> str | None:
    for pre in item.get("preconditions") or []:
        (kind, value), = pre.items()
        values = value if isinstance(value, list) else [value]
        have = {fold(x) for x in issue.labels}
        if kind == "state_category_in" and issue.state_category not in values:
            return f"state is {issue.state_category}, expected one of {', '.join(values)}"
        if kind == "labels_include" and not all(fold(v) in have for v in values):
            return f"labels {', '.join(v for v in values if fold(v) not in have)} are no longer present"
        if kind == "labels_exclude" and any(fold(v) in have for v in values):
            return f"labels {', '.join(v for v in values if fold(v) in have)} are present now"
    return None


def _guard(plan: dict, item: dict, writer, now: datetime, never_post: set[str]) -> None:
    action, target, params = item["action"], item["target"], item["params"]
    if action in STATUS_POSTS and fold(target) in never_post:
        raise Refused(f"{target!r} is in cadence.status_updates.never_post")
    if action == "set_state":
        cat = params.get("category")
        if cat is None:
            cat = writer.state_category(target, params["state"])
        if cat in planmod.CLOSING_CATEGORIES and not planmod.comments_fresh(plan, item, now):
            raise Refused(f"closing ({cat}) needs a live comment read in this plan: "
                          f"run `emh tracker comments {target} --plan {plan['id']} --item {item['id']}`")
    if item.get("preconditions"):
        failed = check_preconditions(item, writer.get_issue(target))
        if failed:
            raise Refused(f"precondition failed: {failed}")


def apply(plan: dict[str, Any], path: Path | None, writer, *, now: datetime, dry_run: bool = False,
          only: Iterable[str] | None = None, include_unapproved: bool = False,
          never_post: Iterable[str] = (), log: MutationLog | None = None,
          clock: Callable[[], datetime] | None = None) -> list[Outcome]:
    if include_unapproved and not dry_run:
        raise planmod.PlanError("--include-unapproved is only for a dry run")
    selected = set(only or [])
    if selected:
        for i in selected:
            planmod.item(plan, i)  # unknown id -> PlanError
    never = {fold(x) for x in never_post}
    done = log.done(plan["id"]) if log and not dry_run else set()
    clock = clock or (lambda: now)
    outcomes: list[Outcome] = []
    for it in plan["items"]:
        if selected and it["id"] not in selected:
            continue
        base = dict(item_id=it["id"], action=it["action"], target=it["target"])
        if it["id"] in done or it["status"] == "applied":
            outcomes.append(Outcome(**base, result="already", detail="applied earlier; nothing sent"))
            continue
        reason = planmod.gate(plan, it, now)
        hard = planmod.expired(plan, now) or bool(it.get("needs"))
        if reason and (hard or not (dry_run and include_unapproved)):
            outcomes.append(Outcome(**base, result="skipped", detail=reason))
            continue
        start = len(writer.requests)
        try:
            _guard(plan, it, writer, now, never)
            res = writer.run(it["action"], it["target"], it["params"])
            result = ("dry_run" if res.changed else "noop") if dry_run else ("ok" if res.changed else "noop")
            detail = json.dumps(res.detail, default=str, sort_keys=True)
        except Refused as e:
            result, detail = "refused", str(e)
        except FAILURES as e:
            result, detail = "error", str(e) or type(e).__name__
        sent = writer.requests[start:]
        outcomes.append(Outcome(**base, result=result, detail=detail, requests=sent))
        if dry_run:
            continue
        at = clock()
        if log is not None:
            log.record(plan_id=plan["id"], item=it, tracker=plan.get("tracker"), requests=sent,
                       result=result, detail=detail, ts=at)
        if result in ("ok", "noop"):
            it["status"], it["applied_at"] = "applied", planmod._iso(at)
        elif result == "error":
            it["status"] = "failed"
        it["result"] = {"result": result, "detail": detail, "at": planmod._iso(at)}
        if path is not None:
            planmod.save(path, plan)
    return outcomes
