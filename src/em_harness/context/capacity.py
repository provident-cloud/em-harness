"""`emh context capacity` and `emh context group-board`.

group-board: each groups.yaml group with its leads, goal, derived status and the
stakeholder commitments routed to it by assignee; the project status board
(derived RAG, first target next to the current one, slip, landing forecast);
and the estimate-accuracy baseline from completed projects.

capacity: all of that plus the commitment board, work in flight per member,
net capacity per week, the decision queue and a pull list sized to capacity.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from .. import bookkeeping as bk
from ..scoring import capacity as cap
from . import common
from .base import Ctx, envelope, short

DECISION_ORDER = {"start_now": 0, "overdue": 0, "unassigned": 1, "no_estimate": 2, "no_deadline": 2, "stale": 3}
PROMPTS = {"start_now": "must start now: due {due}, still {state}", "overdue": "past due {due}",
           "unassigned": "no owner (due {due})", "no_estimate": "no size: must-start-by cannot be computed",
           "no_deadline": "commitment with no due date", "stale": "in progress with no update in {days}d"}


def _group_board(ctx: Ctx, commitments: list[dict[str, Any]]) -> dict[str, Any]:
    groups = ctx.cfg.groups.groups
    projects = ctx.rows("SELECT * FROM projects ORDER BY name") if ctx.table_state("projects")[0] else []
    rows, routed = [], set()
    for g in groups:
        mine = [c for c in commitments if c["assignee"] in g.members and not c["legacy_only"]]
        others = [x.name for x in groups if x is not g]
        for c in mine:
            routed.add(c["key"])
        rows.append({
            "group": g.name, "standing": g.standing, "primary": g.leads.primary, "secondary": g.leads.secondary,
            "members": g.members, "goal_project": g.okr.project if g.okr else None,
            "goal_status": g.okr.status if g.okr else None, **{"status": cap.group_rag(g.name, projects)},
            "commitments": [{"key": c["key"], "title": c["title"], "assignee": c["assignee"],
                             "also_in": [o for o in others if c["assignee"] in
                                         next(x for x in groups if x.name == o).members]} for c in mine],
        })
    return {"period": ctx.cfg.groups.period, "groups": rows,
            "unrouted": [c["key"] for c in commitments if c["key"] not in routed and not c["legacy_only"]],
            "needs_commitment_label": [c["key"] for c in commitments if c["legacy_only"]],
            "note": None if groups else f"No groups configured for {ctx.cfg.groups.period or 'this period'}"}


def _rag_board(ctx: Ctx) -> dict[str, Any]:
    secondary = {g.name: g.leads.secondary for g in ctx.cfg.groups.groups}
    allp = ctx.rows("SELECT * FROM projects ORDER BY name")
    acc = cap.accuracy(allp)
    active = [p for p in allp if p["status_type"] not in ("completed", "canceled")]
    board = [p for p in active if p["group_name"]]
    order = {"red": 0, "amber": 1, "green": 2}
    row = lambda p: {"rag": p["rag"], "project": p["name"], "lead": p["lead_id"],  # noqa: E731
                     "secondary": secondary.get(p["group_name"]), "pct": round(100 * (p["progress"] or 0)),
                     "first_target": p["first_target_date"], "target": p["target_date"], "slip_days": p["slip_days"],
                     "open_items": p["issues_open"], "reason": p["rag_reason"],
                     "median_case_landing": cap.landing(p["target_date"], acc["median_days_late"]), "url": p["url"]}
    rows = [row(p) for p in sorted(board, key=lambda p: (order.get(p["rag"], 3), p["target_date"] or ctx.today.max))]
    moves = ctx.rows("SELECT p.name, d.changed_at, d.from_date, d.to_date, d.actor_id FROM project_date_changes d "
                     "JOIN projects p ON p.source = d.source AND p.source_id = d.project_source_id "
                     "WHERE p.status_type NOT IN ('completed', 'canceled') ORDER BY d.changed_at DESC LIMIT 15")
    return {
        "rows": rows,
        "empty_reason": None if rows or not active else
        "no active project matches a group name or goal project in groups.yaml (names must match exactly)",
        "single_threaded": [r["project"] for r in rows if r["secondary"] is None],
        "accuracy": acc,
        "date_moves": [{"project": m["name"], "moved_on": m["changed_at"], "from": m["from_date"], "to": m["to_date"],
                        "days": None if m["from_date"] is None else (m["to_date"] - m["from_date"]).days,
                        "by": m["actor_id"]} for m in moves],
    }


def _in_flight(ctx: Ctx, weeks: int) -> tuple[list[dict[str, Any]], dict[str, int], dict[str, list[int]]]:
    excluded = set(ctx.h.scoring.capacity.excluded_members)
    wip = {r["who"]: r["n"] for r in ctx.rows(
        "SELECT assignee_id AS who, count(*) AS n FROM work_items WHERE state_type = 'started' GROUP BY 1")}
    oncall: dict[str, list[int]] = {}
    if ctx.table_state("oncall_shifts")[0]:
        for w in range(weeks):
            a, b = ctx.as_of + timedelta(days=7 * w), ctx.as_of + timedelta(days=7 * (w + 1))
            for r in ctx.rows("SELECT DISTINCT member_id FROM oncall_shifts WHERE level = 1 AND starts_at < ? "
                              "AND (ends_at IS NULL OR ends_at > ?)", b, a):
                oncall.setdefault(r["member_id"], []).append(w)
    away = common.time_off(ctx)
    limit = ctx.h.scoring.flow.wip_limit
    rows = []
    for m in ctx.members:
        items = ctx.rows("SELECT key, title FROM work_items WHERE assignee_id = ? AND state_type = 'started' "
                         "ORDER BY updated_at DESC, key", m)
        rows.append({"member": m, "wip": wip.get(m, 0), "load": cap.load_label(wip.get(m, 0), limit),
                     "oncall_weeks": oncall.get(m, []), "time_off": away.get(m), "excluded": m in excluded,
                     "items": [f"{i['key']} {short(i['title'], 35)}" for i in items]})
    return rows, wip, oncall


def _decisions(ctx: Ctx, commitments: list[dict[str, Any]], stale_keys: set[str]) -> list[dict[str, Any]]:
    out = []
    for c in commitments:
        kinds = [f for f in c["flags"] if f in DECISION_ORDER]
        if c["key"] in stale_keys:
            kinds.append("stale")
        for k in kinds:
            if k == "start_now" and c["state_type"] == "started":
                continue
            days = None
            if k == "stale":
                days = ctx.h.scoring.flow.stale_wip_days
            out.append({"kind": k, "key": c["key"], "title": c["title"], "stakeholder": c["stakeholder"],
                        "due_date": c["due_date"], "prompt": PROMPTS[k].format(due=c["due_date"] or "none",
                                                                              state=c["state"], days=days)})
    out.sort(key=lambda d: (DECISION_ORDER[d["kind"]], d["due_date"] or ctx.today.max, d["key"]))
    return out[: ctx.h.scoring.capacity.decision_queue_max]


def _pull_list(ctx: Ctx, decided: set[str], wip: dict[str, int], net: float) -> dict[str, Any]:
    if net <= 0:
        return {"items": [], "empty_reason": "the team is at or over capacity; resolve the decision queue first"}
    c = ctx.h.commitments
    scores = {r["key"]: r for r in ctx.rows("SELECT key, score FROM backlog_scores")}
    cands = [i for i in common.open_items(ctx) if i["state_type"] in ("backlog", "unstarted")
             and i["key"] not in decided and (cap.is_commitment(i["labels"], c) or 1 <= (i["priority"] or 0) <= 2)]
    cands.sort(key=lambda i: (not cap.is_commitment(i["labels"], c), i["priority"] or 5,
                              -(i["updated_at"].timestamp() if i["updated_at"] else 0), i["key"]))
    owners = sorted((m for m in ctx.members if m not in ctx.h.scoring.capacity.excluded_members),
                    key=lambda m: (wip.get(m, 0), m))
    items, used = [], 0.0
    for n, i in enumerate(cands[: ctx.h.scoring.capacity.pull_list_max]):
        size, weeks = cap.size_weeks(i["labels"], i["estimate"], c)
        if weeks is not None and used + weeks > net:
            continue
        used += weeks or 0
        owner = owners[n % len(owners)] if owners else None
        items.append({**common.item_row(i, "priority"), "size": size, "weeks": weeks,
                      "score": scores.get(i["key"], {}).get("score"), "suggested_owner": owner,
                      "owner_wip": wip.get(owner, 0) if owner else None})
    return {"items": items, "weeks_used": round(used, 2), "empty_reason": None if items else "no candidates"}


def build_group_board(ctx: Ctx) -> dict[str, Any]:
    commitments = common.commitments(ctx) if ctx.table_state("work_items")[0] else []
    sections = {
        "group_board": ctx.section("group_board", ["work_items"], lambda: _group_board(ctx, commitments)),
        "rag_board": ctx.section("rag_board", ["projects"], lambda: _rag_board(ctx)),
    }
    return envelope(ctx, "group-board", sections, period=ctx.cfg.groups.period)


def build(ctx: Ctx) -> dict[str, Any]:
    if not ctx.table_state("work_items")[0]:
        reason = ctx.table_state("work_items")[1]
        return envelope(ctx, "capacity", {"capacity": {"available": False, "reason": reason}})
    weeks = ctx.h.scoring.capacity.horizon_weeks
    commitments = common.commitments(ctx)
    fl = common.flow(ctx)
    stale = {s["key"] for s in fl["flow"]["stale_wip"]}
    people, wip, oncall = _in_flight(ctx, weeks)
    cap_rows = cap.weekly_capacity(engineers=ctx.members, wip=wip, oncall_weeks=oncall, weeks=weeks,
                                   cfg=ctx.h.scoring.capacity)
    decisions = _decisions(ctx, commitments, stale)
    committed_wip = sum(c["weeks"] or 0 for c in commitments if c["state_type"] == "started")
    cycle = ctx.rows("SELECT number, ends_at FROM work_cycles WHERE is_current") if ctx.table_state("work_cycles")[0] else []
    sections = {
        "group_board": _group_board(ctx, commitments),
        "rag_board": ctx.section("rag_board", ["projects"], lambda: _rag_board(ctx)),
        "commitments": commitments,
        "in_flight": people,
        "capacity": {"weeks": cap_rows, "committed_in_progress_weeks": committed_wip,
                     "time_off_not_subtracted": sorted(p["member"] for p in people if p["time_off"])},
        "decision_queue": decisions,
        "pull_list": _pull_list(ctx, {d["key"] for d in decisions}, wip, cap_rows[0]["net"] if cap_rows else 0),
        "watch": [{"key": s["key"], "why": f"in progress, untouched {s['stale_days']}d"} for s in fl["flow"]["stale_wip"]],
        "watch_list": [{k: w[k] for k in ("key", "title", "reason", "added_by", "state", "closed")}
                       for w in bk.watch_list(ctx.conn)],
    }
    return envelope(ctx, "capacity", sections, period=ctx.cfg.groups.period,
                    cycle=cycle[0] if cycle else None)
