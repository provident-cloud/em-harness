"""`emh context ritual --mode kickoff|sync|wrapup [--group NAME]`: meeting briefs.

kickoff  last week shipped and still open; per group committed work, work in
         flight and could-slip flags; candidates for cross-group dependencies;
         priorities; items in scoping.
sync     one group (required): blockers, stalled change requests, discovery
         notes, open questions, bugs that block committed work vs backlog bugs.
wrapup   per group shipped and not shipped, next week's scoping work, wins, and
         goal projects whose status update is stale.

Notes are read, never consumed: meetings are not where a note is used up.
Dependency and slip lists are candidates for the room to confirm, not facts.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from .. import dates
from ..scoring import capacity as cap
from . import common
from .base import Ctx, envelope, short

MODES = ("kickoff", "sync", "wrapup")


def _since(ctx: Ctx, mode: str):
    monday = dates.week_monday(ctx.today)
    start = monday - timedelta(days=3) if mode == "kickoff" else monday  # kickoff: since last Friday
    return dates.start_of_day(start, ctx.tz)


def _age(ctx: Ctx, ts) -> int | None:
    return None if ts is None else (ctx.as_of - ts).days


def _started(ctx: Ctx, members) -> list[dict[str, Any]]:
    rows = ctx.rows("SELECT * FROM work_items WHERE state_type = 'started' AND list_contains(?, assignee_id)",
                    sorted(members))
    out = [{**common.item_row(i), "age_days": _age(ctx, i["started_at"] or i["created_at"])} for i in rows]
    return sorted(out, key=lambda r: (-(r["age_days"] or 0), r["key"]))


def _committed(ctx: Ctx, members) -> list[dict[str, Any]]:
    return [c for c in common.commitments(ctx) if c["assignee"] in members]


def _scope(ctx: Ctx) -> list[dict[str, Any]]:
    r = ctx.h.scoring.rituals
    out = []
    for i in common.open_items(ctx):
        state = (i["state"] or "").lower()
        labels = [x.lower() for x in i["labels"] or []]
        if any(s in state for s in r.scope_states) or any(s in x for s in r.scope_labels for x in labels):
            out.append({**common.item_row(i, "due_date")})
    return sorted(out, key=lambda x: (x["due_date"] is None, x["due_date"] or ctx.today, x["key"]))


def _group(ctx: Ctx, name: str | None):
    if name is None:
        return None
    for g in ctx.cfg.groups.groups:
        if name.lower() in g.name.lower():
            return g
    raise ValueError(f"no group matches {name!r} (groups: {', '.join(g.name for g in ctx.cfg.groups.groups) or 'none'})")


def _kickoff(ctx: Ctx, since) -> dict[str, Any]:
    week_ago = ctx.days_ago(7)
    s = ctx.h.scoring.rituals
    risks = common.notes(ctx, flags=["risk"], since=dates.start_of_day(dates.week_monday(ctx.today), ctx.tz))
    groups = []
    for g in ctx.cfg.groups.groups:
        committed = _committed(ctx, g.members)
        slip = []
        for c in committed:
            started = next((r for r in _started(ctx, g.members) if r["key"] == c["key"]), None)
            if started and (started["age_days"] or 0) > s.could_slip_age_days:
                slip.append({"key": c["key"], "why": f"in progress {started['age_days']}d"})
            if c["assignee"] and any(c["assignee"] in n.get("person_ids", []) for n in risks):
                slip.append({"key": c["key"], "why": f"risk noted for {c['assignee']} this week"})
        groups.append({"group": g.name, "primary": g.leads.primary, "secondary": g.leads.secondary,
                       "goal_status": g.okr.status if g.okr else None,
                       "committed": [{k: c[k] for k in ("key", "title", "assignee", "state", "flags")} for c in committed],
                       "in_flight": _started(ctx, g.members), "could_slip": slip})
    merged = ctx.rows("SELECT repo, number, title, author_id, merged_at FROM code_merged WHERE merged_at >= ? AND "
                      "list_contains(?, author_id) ORDER BY merged_at DESC", week_ago, sorted(ctx.team)) \
        if ctx.table_state("code_merged")[0] else []
    done = ctx.rows("SELECT * FROM work_items WHERE state_type = 'completed' AND completed_at >= ? AND "
                    "list_contains(?, assignee_id) ORDER BY completed_at DESC", week_ago, sorted(ctx.team))
    needs_priority = ctx.label("needs_priority")
    items = common.open_items(ctx)
    scope = _scope(ctx)
    week_end = dates.week_monday(ctx.today) + timedelta(days=6)
    return {
        "last_week": {
            "shipped_changes": [{"ref": f"{m['repo']}#{m['number']}", "title": short(m["title"], 60),
                                 "by": m["author_id"], "days_ago": _age(ctx, m["merged_at"])} for m in merged],
            "shipped_items": [common.item_row(i) for i in done],
            "still_open_items": _started(ctx, ctx.team),
            "still_open_changes": sorted(common.open_changes(ctx), key=lambda c: -c["age_days"])
            if ctx.table_state("code_reviews")[0] else [],
        },
        "groups": groups,
        "dependency_candidates": common.notes(ctx, flags=["decision", "risk"], since=since),
        "priorities": {
            "wip": sum(1 for i in items if i["state_type"] == "started"),
            "commitments": len(common.commitments(ctx)),
            "unrouted_commitments": [c["key"] for c in common.commitments(ctx) if not c["assignee"]],
            "needs_priority": [i["key"] for i in items if needs_priority and needs_priority in (i["labels"] or [])],
            "new_asks": common.notes(ctx, flags=["decision", "context"], since=since),
        },
        "scope": {"items": scope, "due_this_week": [x["key"] for x in scope if x["due_date"] and x["due_date"] <= week_end]},
    }


def _sync(ctx: Ctx, g, since) -> dict[str, Any]:
    members = set(g.members)
    s = ctx.h.scoring.rituals
    started = ctx.rows("SELECT * FROM work_items WHERE state_type = 'started' AND list_contains(?, assignee_id) "
                       "ORDER BY key", sorted(members))
    stalled = [c for c in common.open_changes(ctx, members) if c["status"] in ("review_required", "none")
               and c["age_days"] > s.change_stall_days] if ctx.table_state("code_reviews")[0] else []
    tagged = lambda flags: [n for n in common.notes(ctx, flags=flags, since=since)  # noqa: E731
                            if members & set(n.get("person_ids", []))]
    committed = {c["key"] for c in common.commitments(ctx)}
    committed_projects = {i["project"] for i in common.open_items(ctx) if i["key"] in committed and i["project"]}
    bugs = [i for i in common.open_items(ctx) if i["assignee_id"] in members
            and any("bug" in x.lower() for x in i["labels"] or [])]
    blocks = [i for i in bugs if i["key"] in committed or (i["project"] and i["project"] in committed_projects)]
    return {
        "group": g.name, "members": sorted(members),
        "blockers": {"blocked_items": [common.item_row(i) for i in started if "block" in (i["state"] or "").lower()],
                     "stalled_changes": sorted(stalled, key=lambda c: -c["age_days"]),
                     "risk_notes": tagged(["risk"])},
        "discovery": tagged(["signal", "risk"]),
        "questions": tagged(["context"]),
        "bugs": {"blocks_committed": [common.item_row(i) for i in blocks],
                 "backlog_candidates": [common.item_row(i) for i in bugs if i not in blocks]},
    }


def _wrapup(ctx: Ctx, since) -> dict[str, Any]:
    groups = []
    for g in ctx.cfg.groups.groups:
        merged = ctx.rows("SELECT repo, number, title, author_id FROM code_merged WHERE merged_at >= ? AND "
                          "list_contains(?, author_id) ORDER BY merged_at", since, sorted(g.members)) \
            if ctx.table_state("code_merged")[0] else []
        done = ctx.rows("SELECT * FROM work_items WHERE completed_at >= ? AND list_contains(?, assignee_id) "
                        "ORDER BY completed_at", since, sorted(g.members))
        groups.append({"group": g.name,
                       "shipped": [{"ref": f"{m['repo']}#{m['number']}", "title": short(m["title"]), "by": m["author_id"]}
                                   for m in merged] + [common.item_row(i) for i in done],
                       "not_shipped": [{k: c[k] for k in ("key", "title", "assignee", "state")}
                                       for c in _committed(ctx, g.members) if c["state_type"] in ("started", "unstarted")]})
    nxt = dates.week_monday(ctx.today) + timedelta(days=7)
    scope = [x for x in _scope(ctx) if x["due_date"] and nxt <= x["due_date"] <= nxt + timedelta(days=6)]
    stale_days = ctx.h.scoring.rituals.project_update_stale_days
    nudge = []
    if ctx.table_state("projects")[0]:
        for p in ctx.rows("SELECT name, lead_id, url, health_updated_at FROM projects WHERE group_name IS NOT NULL "
                          "AND status_type NOT IN ('completed', 'canceled')"):
            age = _age(ctx, p["health_updated_at"])
            if age is None or age > stale_days:
                nudge.append({"project": p["name"], "lead": p["lead_id"], "days_since_update": age, "url": p["url"]})
    nudge.sort(key=lambda n: (n["days_since_update"] is not None, -(n["days_since_update"] or 0), n["project"]))
    return {"groups": groups, "next_week_scope": scope,
            "wins": {"kudos": common.notes(ctx, flags=["kudos"], since=since)},
            "status_update_nudge": nudge}


def build(ctx: Ctx, mode: str = "kickoff", group: str | None = None) -> dict[str, Any]:
    if mode not in MODES:
        raise ValueError(f"ritual mode is one of {', '.join(MODES)}")
    since = _since(ctx, mode)
    if mode == "sync":
        g = _group(ctx, group)
        if g is None:
            raise ValueError("sync needs --group (a groups.yaml group name or part of one)")
        body = ctx.section("sync", ["work_items"], lambda: _sync(ctx, g, since))
    elif mode == "kickoff":
        body = ctx.section("kickoff", ["work_items"], lambda: _kickoff(ctx, since))
    else:
        body = ctx.section("wrapup", ["work_items"], lambda: _wrapup(ctx, since))
    note = None if ctx.cfg.groups.groups else f"No groups configured for {ctx.cfg.groups.period or 'this period'}"
    return envelope(ctx, "ritual", {mode: body}, mode=mode, since=since, groups_note=note, consume=None)
