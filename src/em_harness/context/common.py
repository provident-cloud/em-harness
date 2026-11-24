"""Building blocks several contexts share."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable

from .. import beliefs as beliefsmod
from .. import dates
from ..notes import delegations as dl
from ..notes import intake
from ..scoring import backlog as bl
from ..scoring import capacity as cap
from ..scoring import flow as flowmod
from .base import Ctx, short


def notes(ctx: Ctx, *, flags: Iterable[str] = (), consumer: str | None = None, period: str | None = None,
          since: datetime | None = None, person: str | None = None) -> list[dict[str, Any]]:
    """Notes inside notes.max_age_days, unconsumed by `consumer` (for `period` if given)."""
    rows = intake.query(ctx.conn, flags=list(flags), unconsumed_by=consumer, period=period, since=since,
                        person=person, max_age_days=ctx.h.notes.max_age_days, as_of=ctx.as_of)
    return [intake.compact(r) for r in rows]


def live_beliefs(ctx: Ctx, kind: str) -> list[dict[str, Any]]:
    keep = ("id", "status", "source", "created_at", "review_by", "expires_at", "needs_review", "overdue")
    out = []
    for r in beliefsmod.list_(ctx.conn, kind, as_of=ctx.as_of):
        t = beliefsmod.TYPES[kind]
        out.append({k: r[k] for k in keep} | {f.name: r.get(f.name) for f in t.fields})
    return sorted(out, key=lambda r: r["id"])


def time_off(ctx: Ctx) -> dict[str, str]:
    return {r["member_id"]: r["value"] for r in live_beliefs(ctx, "team_state")
            if r["aspect"] == "time_off" and r["member_id"]}


def delegations_due(ctx: Ctx) -> list[dict[str, Any]]:
    keep = ("id", "assignee_id", "action", "issue_key", "priority", "due_date", "follow_up", "days_left", "activity")
    return [{k: d[k] for k in keep} for d in
            dl.due(ctx.conn, today=ctx.today, due_soon_days=ctx.h.delegations.due_soon_days)]


def item_row(i: dict[str, Any], *extra: str) -> dict[str, Any]:
    out = {"key": i["key"], "title": short(i["title"]), "state": i["state"], "assignee": i.get("assignee_id")}
    for k in extra:
        out[k] = i.get(k)
    return out


def open_items(ctx: Ctx) -> list[dict[str, Any]]:
    return ctx.rows("SELECT * FROM work_items WHERE state_type NOT IN ('completed', 'canceled') ORDER BY key")


def commitments(ctx: Ctx) -> list[dict[str, Any]]:
    """Open tracker items with a commitment label, with dates, flags and the stakeholder named."""
    c = ctx.h.commitments
    out = []
    for i in open_items(ctx):
        if not cap.is_commitment(i["labels"], c):
            continue
        f = cap.commitment_flags(i, today=ctx.today, cfg=c)
        who = bl.stakeholder_match(i["title"], ctx.h.stakeholders)
        out.append({**item_row(i, "due_date", "url"), "state_type": i["state_type"],
                    "stakeholder": who and {"name": who["name"], "tier": who["tier"]},
                    "legacy_only": c.label not in (i["labels"] or []), **f})
    return sorted(out, key=lambda r: (cap.FLAG_ORDER.index(r["flags"][0]), r["due_date"] or ctx.today.max, r["key"]))


def commitment_suggestions(ctx: Ctx) -> list[dict[str, Any]]:
    """Urgent items naming a stakeholder but without the commitment label: ask, never label."""
    out = []
    for i in open_items(ctx):
        if i["priority"] != 1 or cap.is_commitment(i["labels"], ctx.h.commitments):
            continue
        who = bl.stakeholder_match(i["title"], ctx.h.stakeholders)
        if who:
            out.append({**item_row(i), "stakeholder": who["name"], "tier": who["tier"],
                        "has_due_date": i["due_date"] is not None, "has_estimate": i["estimate"] is not None})
    return out


def flow(ctx: Ctx) -> dict[str, Any]:
    return flowmod.health(ctx.rows("SELECT * FROM work_items"), as_of=ctx.as_of, cfg=ctx.h.scoring.flow,
                          stale_queue_days=ctx.h.triage.stale_threshold_days)


def open_changes(ctx: Ctx, authors: Iterable[str] | None = None) -> list[dict[str, Any]]:
    authors = sorted(authors if authors is not None else ctx.team)
    rows = ctx.rows("SELECT * FROM code_reviews WHERE list_contains(?, author_id) ORDER BY created_at, repo, number",
                    authors)
    return [{"repo": r["repo"], "number": r["number"], "title": short(r["title"]), "author": r["author_id"],
             "status": "draft" if r["is_draft"] else r["review_state"],
             "age_days": (ctx.as_of - r["created_at"]).days, "url": r["url"]} for r in rows]


def quarter(ctx: Ctx) -> dict[str, Any] | None:
    q = ctx.cfg.groups.quarter
    if q is None:
        return None
    total = (q.end - q.start).days
    elapsed = min(max((ctx.today - q.start).days, 0), total)
    return {"period": ctx.cfg.groups.period, "start": q.start, "end": q.end, "days_remaining": max((q.end - ctx.today).days, 0),
            "pct_elapsed": round(100 * elapsed / total) if total else None}


def business_days_between(a, b) -> int:
    """Weekdays after `a` up to and including `b`."""
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def last_activity(ctx: Ctx, member: str) -> dict[str, Any]:
    """Newest sign of work per configured source: chat, code, tracker."""
    out: dict[str, Any] = {}
    if ctx.table_state("chat_messages")[0]:
        out["chat"] = ctx.rows("SELECT max(posted_at) AS t FROM chat_messages WHERE user_id = ?", member)[0]["t"]
    if ctx.table_state("code_merged")[0] or ctx.table_state("code_reviews")[0]:
        a = ctx.rows("SELECT max(merged_at) AS t FROM code_merged WHERE author_id = ?", member)[0]["t"]
        b = ctx.rows("SELECT max(updated_at) AS t FROM code_reviews WHERE author_id = ?", member)[0]["t"]
        out["code"] = max([t for t in (a, b) if t is not None], default=None)
    if ctx.table_state("work_items")[0]:
        out["tracker"] = ctx.rows("SELECT max(updated_at) AS t FROM work_items WHERE assignee_id = ?", member)[0]["t"]
    return out


def local_day(ctx: Ctx, ts: datetime | None):
    return None if ts is None else dates.local_date(ts, ctx.tz)
