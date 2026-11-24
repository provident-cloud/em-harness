"""`emh context backlog --mode triage|health|plan|review [--capacity N]` and score storage.

triage  the triage queue with routing proposals, the needs-info lifecycle,
        stale-backlog close candidates, routed lanes, unconsumed notes per item
        and the scoring inputs. The skill judges completeness and the factor
        values; `emh backlog score` turns its factors into a stored score.
health  flow health, queue metrics, lanes and the backlog-size trend.
plan    scored candidates selected within capacity (scoring/backlog.plan).
review  the priority review queue: items waiting for a person to confirm,
        adjust or reject their computed score, with the factor breakdown.

Every mode also carries `bookkeeping`: the watch list with each item's
current state, `last_triage_run` and the newest run of every mode.

Nothing here closes, labels or moves an item. Close candidates carry
`requires: [comments_read_live, human_approval]`.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import duckdb

from .. import bookkeeping as bk
from .. import dates, snapshots
from ..config.schema import Harness
from ..scoring import backlog as bl
from . import common
from .base import Ctx, envelope, short

CONSUMER = "backlog-gardener"
NOTE_FLAGS = ("context", "signal", "decision")


def save_score(conn: duckdb.DuckDBPyConnection, h: Harness, *, key: str, impact: int, urgency: int, alignment: int,
               effort: int, created_at: datetime | None, now: datetime, agent_ready: bool = False,
               classification: str | None = None, stakeholder: str | None = None, override: float | None = None,
               source: str = "manual") -> dict[str, Any]:
    age = max(0, (now - created_at).days) if created_at else 0
    s = bl.priority(impact=impact, urgency=urgency, alignment=alignment, effort=effort, age_days=age,
                    cfg=h.scoring.backlog, review_after_days=h.triage.auto_close_review_threshold_days,
                    agent_ready=agent_ready, override=override)
    first = conn.execute("SELECT first_scored_at FROM backlog_scores WHERE key = ?", [key]).fetchone()
    row = {"key": key, "impact": impact, "urgency": urgency, "alignment": alignment, "effort": effort,
           "agent_ready": agent_ready, "classification": classification, "stakeholder": stakeholder, "age_days": age,
           "decay": s["breakdown"]["decay"], "computed": s["computed"], "override": override, "score": s["score"],
           "flagged_for_review": s["flagged_for_review"], "first_scored_at": first[0] if first else now,
           "scored_at": now, "source": source}
    conn.execute("DELETE FROM backlog_scores WHERE key = ?", [key])
    conn.execute(f"INSERT INTO backlog_scores ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                 list(row.values()))
    return {**row, "breakdown": s["breakdown"]}


def _scores(ctx: Ctx) -> dict[str, dict[str, Any]]:
    return {r["key"]: r for r in ctx.rows("SELECT * FROM backlog_scores")}


def _lanes(ctx: Ctx, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for lane in ctx.h.routing.lanes:
        mine = [i for i in items if lane.match_label in (i["labels"] or [])]
        ages = [(ctx.as_of - i["created_at"]).days for i in mine if i["created_at"]]
        past = [i["key"] for i in mine if not i["assignee_id"] and lane.escalate_after_days is not None
                and (ctx.as_of - i["created_at"]).days > lane.escalate_after_days]
        out.append({"lane": lane.name, "label": lane.match_label, "notify": lane.notify,
                    "escalate_to": lane.escalate_to, "total": len(mine),
                    "unassigned": sum(1 for i in mine if not i["assignee_id"]),
                    "stale": sum(1 for i in mine if i["updated_at"] and
                                 (ctx.as_of - i["updated_at"]).days > ctx.h.triage.stale_threshold_days),
                    "avg_age_days": round(sum(ages) / len(ages), 1) if ages else None,
                    "past_escalation": past})
    return out


def _route(ctx: Ctx, i: dict[str, Any]) -> dict[str, Any]:
    return bl.route(i, today=ctx.today, triage=ctx.h.triage, labels=ctx.h.labels, lanes=ctx.h.routing.lanes)


def _triage(ctx: Ctx) -> dict[str, Any]:
    items = common.open_items(ctx)
    needs_info = ctx.label("needs_info")
    scores = _scores(ctx)
    notes = common.notes(ctx, flags=NOTE_FLAGS, consumer=CONSUMER)
    queue, lifecycle, stale = [], [], []
    for i in items:
        r = _route(ctx, i)
        who = bl.stakeholder_match(i["title"], ctx.h.stakeholders)
        row = {**common.item_row(i, "priority", "labels", "url"), "age_days": (ctx.as_of - i["created_at"]).days,
               "stakeholder": who and {"name": who["name"], "tier": who["tier"], "impact": who["impact"]},
               "proposal": r, "score": scores.get(i["key"], {}).get("score"),
               "notes": [n for n in notes if i["key"] in n.get("issues", [])]}
        if i["state_type"] == "triage":
            queue.append(row)
        elif needs_info and needs_info in (i["labels"] or []):
            lifecycle.append(row)
        elif r["route"] == "auto_close_candidate":
            stale.append(row)
    untriaged = sum(1 for q in queue if not (needs_info and needs_info in (q["labels"] or [])))
    goals = [{"group": g.name, "project": g.okr.project, "north_star": g.okr.north_star}
             for g in ctx.cfg.groups.groups if g.okr]
    corpus = [{"key": i["key"], "title": short(i["title"], 70)} for i in items if i["state_type"] != "triage"]
    return {
        "queue": queue,
        "needs_info": lifecycle + [q for q in queue if q["proposal"]["route"] in ("needs_info", "nudge",
                                                                                   "auto_close_candidate", "hold")],
        "stale_backlog": stale,
        "lanes": _lanes(ctx, items),
        "duplicate_corpus": corpus,
        "work_needing_first_score": untriaged,
        "suggested_model_tier": "light" if untriaged == 0 else "standard",
        "scoring_inputs": {"weights": ctx.h.scoring.backlog.weights,
                           "decay": [{"max_days": d.max_days, "multiplier": d.multiplier}
                                     for d in ctx.h.scoring.backlog.decay],
                           "stakeholder_tiers": [{"name": t.name, "impact": t.impact, "members": t.members}
                                                 for t in ctx.h.stakeholders.tiers],
                           "goals": goals, "labels": ctx.h.labels,
                           "required_dimensions": ctx.h.triage.required_dimensions},
    }


def _health(ctx: Ctx) -> dict[str, Any]:
    fl = common.flow(ctx)
    trend = []
    for w in range(4, 0, -1):
        week = dates.iso_week(ctx.today - timedelta(days=7 * w))
        snap = snapshots.load(ctx.conn, week) or {}
        trend.append({"week": week, "total_backlog": snap.get("total_backlog")})
    known = [t["total_backlog"] for t in trend if t["total_backlog"] is not None] + [fl["queue"]["total_backlog"]]
    growing = len(known) >= 3 and all(b > a for a, b in zip(known[-3:], known[-2:]))
    pending = [i for i in common.open_items(ctx) if ctx.label("needs_info") in (i["labels"] or [])]
    return {**fl, "lanes": _lanes(ctx, common.open_items(ctx)),
            "pending_needs_info": [{"key": i["key"], "age_days": (ctx.as_of - i["updated_at"]).days} for i in pending],
            "backlog_trend": trend, "growing_two_weeks": growing}


def _plan(ctx: Ctx, capacity: float | None) -> dict[str, Any]:
    if capacity is None:
        return {"error": "plan mode needs --capacity N (engineer-weeks)"}
    scores = _scores(ctx)
    needs_info = ctx.label("needs_info")
    cands, unscored, carry = [], [], []
    for i in common.open_items(ctx):
        if i["state_type"] == "started":
            s = scores.get(i["key"])
            carry.append({"key": i["key"], "assignee": i["assignee_id"],
                          "effort": s and s["effort"]})
            continue
        if i["state_type"] not in ("backlog", "unstarted") or (needs_info and needs_info in (i["labels"] or [])):
            continue
        s = scores.get(i["key"])
        if s is None:
            unscored.append(i["key"])
        else:
            cands.append({"key": i["key"], "title": short(i["title"]), "score": s["score"], "effort": s["effort"],
                          "project": i["project"], "agent_ready": s["agent_ready"]})
    days = {int(k): v for k, v in ctx.h.scoring.backlog.effort_days.items()}
    carry_weeks = round(sum(days.get(c["effort"], 0) for c in carry if c["effort"]) / 5, 2)
    horizon = ctx.as_of + timedelta(days=7 * ctx.h.scoring.capacity.horizon_weeks)
    oncall = []
    if ctx.table_state("oncall_shifts")[0]:
        oncall = ctx.rows("SELECT coalesce(member_id, member_raw) AS member, starts_at, ends_at FROM oncall_shifts "
                          "WHERE level = 1 AND starts_at < ? AND (ends_at IS NULL OR ends_at > ?) "
                          "ORDER BY starts_at, member", horizon, ctx.as_of)
    tax = ctx.h.scoring.capacity.oncall_tax_weeks * len(oncall)
    out = bl.plan(cands, capacity_weeks=capacity, cfg=ctx.h.scoring.backlog,
                  buffer_pct=ctx.h.scoring.capacity.interrupt_buffer_pct,
                  big_rock_share=ctx.h.scoring.capacity.big_rock_share, oncall_tax_weeks=tax, carry_weeks=carry_weeks)
    cycle = ctx.rows("SELECT number, starts_at, ends_at FROM work_cycles WHERE starts_at > ? ORDER BY starts_at LIMIT 1",
                     ctx.as_of) if ctx.table_state("work_cycles")[0] else []
    return {**out, "next_cycle": cycle[0] if cycle else None, "oncall": oncall, "carry_through": carry,
            "unscored": unscored}


def _review(ctx: Ctx) -> dict[str, Any]:
    """Items waiting for a person's call on their score. With a `needs_priority`
    label role configured, the items carrying it; otherwise every open item whose
    score was computed by a skill (source other than manual) with no override."""
    label = ctx.label("needs_priority")
    scores = _scores(ctx)
    queue = []
    for i in common.open_items(ctx):
        s = scores.get(i["key"])
        if label:
            if label not in (i["labels"] or []):
                continue
        elif s is None or s["source"] == "manual" or s["override"] is not None \
                or i["state_type"] not in ("backlog", "unstarted", "triage"):
            continue
        who = bl.stakeholder_match(i["title"], ctx.h.stakeholders)
        queue.append({**common.item_row(i, "labels", "url"), "age_days": (ctx.as_of - i["created_at"]).days,
                      "score": s and s["score"], "computed": s and s["computed"], "override": s and s["override"],
                      "breakdown": s and {k: s[k] for k in ("impact", "urgency", "alignment", "effort", "decay")},
                      "classification": s and s["classification"],
                      "agent_ready": bool(s and s["agent_ready"]) or (ctx.label("agent_ready") in (i["labels"] or [])),
                      "stakeholder": who and {"name": who["name"], "tier": who["tier"]}})
    queue.sort(key=lambda q: (-(q["score"] or -1), q["key"]))
    return {"basis": f"label {label}" if label else "skill-scored, no override", "label": label,
            "count": len(queue), "queue": queue,
            "actions": {"confirm": "keep the score; remove the review label; move to the backlog",
                        "adjust": "emh backlog score KEY ... --override N, then as confirm",
                        "reject": "back to needs-info with the reason as a comment"}}


def _bookkeeping(ctx: Ctx) -> dict[str, Any]:
    runs = bk.last_runs(ctx.conn, as_of=ctx.as_of)
    last = runs["triage"]
    return {"watch_list": [{k: w[k] for k in ("key", "title", "reason", "radar_force", "score_hint", "added_by",
                                              "state", "closed", "prune")} for w in bk.watch_list(ctx.conn)],
            "last_triage_run": last and {"id": last["id"], "finished_at": last["finished_at"],
                                         "local_date": dates.local_date(last["finished_at"], ctx.tz),
                                         "dry_run": last["dry_run"], "status": last["status"]},
            "ran_today": bool(last and dates.local_date(last["finished_at"], ctx.tz) == ctx.today),
            "last_runs": {m: r and {"id": r["id"], "finished_at": r["finished_at"], "status": r["status"]}
                          for m, r in runs.items()}}


def build(ctx: Ctx, mode: str = "triage", capacity: float | None = None) -> dict[str, Any]:
    if mode not in ("triage", "health", "plan", "review"):
        raise ValueError("backlog mode is triage, health, plan or review")
    builders = {"triage": lambda: _triage(ctx), "health": lambda: _health(ctx), "plan": lambda: _plan(ctx, capacity),
                "review": lambda: _review(ctx)}
    sections = {mode: ctx.section(mode, ["work_items"], builders[mode]), "bookkeeping": _bookkeeping(ctx)}
    extra: dict[str, Any] = {"mode": mode}
    if mode == "triage":
        extra["consume"] = {"consumer": CONSUMER, "period": ctx.today.isoformat()}
        extra["guardrails"] = ["close and cancel are proposals: read the comments live and get approval",
                               "never auto-close a duplicate; surface the pair",
                               "prefer hold over close while a thread is active"]
    if mode == "plan":
        extra["capacity_weeks"] = capacity
    return envelope(ctx, "backlog", sections, **extra)
