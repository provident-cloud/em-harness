"""`emh context radar`: the daily brief's inputs, scored.

Modes:
  scan     (default) scored items by tier, patterns a reader would miss, baselines,
           portfolio, commitments, live beliefs, delegations and unconsumed notes
  standup  per member: in flight, done in the last 48 hours, open change
           requests, blockers. No scores.

Mechanical items get fixed force vectors (scoring/radar.py). Items that need
judgment (a chat thread, a note) are listed with no score: the skill scores
them with the same five forces and the tiers in `scoring`.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from .. import dates
from ..scoring import anomaly, radar
from . import common
from .base import Ctx, envelope, short

CONSUMER = "radar"
NOTE_FLAGS = ("signal", "risk", "decision")


def _item(ctx: Ctx, kind: str, ref: str, title: str, forces: dict[str, int], why: str, **extra: Any) -> dict[str, Any]:
    s = radar.score(forces, ctx.h.scoring.radar)
    return {"kind": kind, "ref": ref, "title": short(title), "why": why, **s, **extra}


def _items(ctx: Ctx, anomalies: list[dict[str, Any]], commitments: list[dict[str, Any]],
           delegations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    p = ctx.h.scoring.patterns
    out = []
    for d in delegations:
        f = radar.delegation_forces(d["follow_up"], d["days_left"], d["activity"]["level"])
        if f:
            out.append(_item(ctx, "delegation", d["id"], f"{d['assignee_id']}: {d['action']}", f,
                             f"{d['follow_up']} ({d['days_left']:+d}d), activity {d['activity']['level']}"))
    for c in commitments:
        f = radar.commitment_forces(c["flags"])
        if f:
            out.append(_item(ctx, "commitment", c["key"], c["title"], f, ", ".join(c["flags"]),
                             assignee=c["assignee"], must_start_by=c["must_start_by"]))
    for b in common.live_beliefs(ctx, "commitment"):
        if b["overdue"]:
            out.append(_item(ctx, "promise", b["id"], b["title"], radar.commitment_forces(["overdue"]),
                             f"promised to {b['stakeholder']} by {b['due_date']}", owner=b["owner_id"]))
    if ctx.table_state("projects")[0]:
        for pr in ctx.rows("SELECT * FROM projects WHERE rag IN ('red', 'amber') ORDER BY name"):
            f = {"strategic": 3, "risk": 2, "decay": 2} if pr["rag"] == "red" else {"strategic": 2, "risk": 1}
            out.append(_item(ctx, "project", pr["name"], pr["name"], f, f"{pr['rag']}: {pr['rag_reason']}",
                             lead=pr["lead_id"], url=pr["url"]))
    if ctx.table_state("code_reviews")[0]:
        cutoff = ctx.as_of - timedelta(hours=p.review_wait_hours)
        for r in ctx.rows("SELECT * FROM code_reviews WHERE list_contains(requested_reviewer_ids, ?) AND NOT is_draft "
                          "AND created_at <= ? ORDER BY created_at", ctx.h.manager.id, cutoff):
            hours = int((ctx.as_of - r["created_at"]).total_seconds() // 3600)
            out.append(_item(ctx, "review", f"{r['repo']}#{r['number']}", r["title"],
                             {"leverage": 3, "decay": 2, "strategic": 1},
                             f"your review requested {hours}h ago", author=r["author_id"], url=r["url"]))
    if ctx.table_state("monitors")[0]:
        for m in ctx.rows("SELECT * FROM monitors WHERE status IN ('alert', 'warn') ORDER BY name"):
            out.append(_item(ctx, "monitor", m["name"], m["name"],
                             {"risk": 2 if m["status"] == "alert" else 1, "decay": 1}, f"monitor {m['status']}"))
    if ctx.table_state("slos")[0]:
        for s in ctx.rows("SELECT * FROM slos s WHERE ts = (SELECT max(ts) FROM slos WHERE source_id = s.source_id "
                          "AND source = s.source) AND budget_remaining_pct < 0 ORDER BY name"):
            out.append(_item(ctx, "slo", s["name"], s["name"], {"risk": 3, "decay": 2, "surprise": 1},
                             f"error budget overspent ({s['budget_remaining_pct']:.1f}% left)"))
    t = ctx.h.scoring.anomaly.threshold
    for a in anomalies:
        if a["anomalous"]:
            out.append(_item(ctx, "anomaly", a["key"], a["key"], radar.anomaly_forces(a["deviation"] or 2 * t, t),
                             a["explanation"]))
    return radar.rank(out)


def _series(ctx: Ctx) -> tuple[dict[str, list[float]], dict[str, str]]:
    """Daily averages per configured metric (last window+1 days) and weekly genuine
    page counts (last window+1 weeks), oldest first."""
    cfg = ctx.h.scoring.anomaly
    series: dict[str, list[float]] = {}
    units: dict[str, str] = {}
    if ctx.table_state("metric_points")[0] and ctx.h.sources.observability:
        for spec in ctx.h.sources.observability.metrics:
            rows = ctx.rows("SELECT date_trunc('day', ts) AS d, avg(value) AS v FROM metric_points WHERE key = ? "
                            "AND ts <= ? GROUP BY 1 ORDER BY 1", spec.key, ctx.as_of)
            if rows:
                series[spec.key] = [round(r["v"], 2) for r in rows][-(cfg.window + 1):]
                units[spec.key] = spec.unit or ""
    if ctx.table_state("pages")[0]:
        n = cfg.window + 1
        starts = [ctx.as_of - timedelta(days=7 * (n - i)) for i in range(n)]
        stamps = [r["created_at"] for r in ctx.rows(
            "SELECT created_at FROM pages WHERE noise_reason IS NULL AND created_at > ? AND created_at <= ?",
            starts[0], ctx.as_of)]
        series["pages_7d"] = anomaly.weekly_counts(stamps, starts)
        units["pages_7d"] = "pages"
    return series, units


def _patterns(ctx: Ctx, fl: dict[str, Any] | None) -> list[dict[str, Any]]:
    p = ctx.h.scoring.patterns
    out = []
    away = common.time_off(ctx)
    for m in ctx.members:
        if m in away:
            continue
        last = common.last_activity(ctx, m)
        if len(last) < 2:
            continue
        idle = {src: (None if t is None else common.business_days_between(common.local_day(ctx, t), ctx.today))
                for src, t in last.items()}
        if all(v is None or v > p.silent_working_days for v in idle.values()):
            out.append({"pattern": "quiet_member", "member": m, "sources": len(last),
                        "working_days_idle": idle, "confidence": "high" if len(last) >= 2 else "low"})
    if ctx.table_state("code_reviews")[0]:
        for r in ctx.rows("SELECT * FROM code_reviews WHERE NOT is_draft AND created_at <= ? AND list_contains(?, "
                          "author_id) ORDER BY created_at", ctx.days_ago(p.stale_change_days), sorted(ctx.team)):
            out.append({"pattern": "stale_change", "ref": f"{r['repo']}#{r['number']}", "author": r["author_id"],
                        "age_days": (ctx.as_of - r["created_at"]).days, "status": r["review_state"]})
    if ctx.table_state("pages")[0]:
        for r in ctx.rows("SELECT first_assignee, count(*) AS n, list(DISTINCT e ORDER BY e) AS escalated_to "
                          "FROM (SELECT first_assignee, unnest(coalesce(escalated_to, [NULL])) AS e FROM pages "
                          "WHERE escalated AND noise_reason IS NULL AND created_at >= ?) GROUP BY 1 ORDER BY 1",
                          ctx.days_ago(7)):
            if r["n"] >= p.escalations_per_primary:
                out.append({"pattern": "escalation_gap", "member": r["first_assignee"], "escalated_pages_7d": r["n"],
                            "escalated_to": [e for e in r["escalated_to"] if e]})
    if ctx.table_state("monitors")[0]:
        m = ctx.rows("SELECT count(*) FILTER (WHERE status NOT IN ('ok', 'no_data')) AS firing, "
                     "count(*) FILTER (WHERE muted_until > ?) AS muted FROM monitors", ctx.as_of)[0]
        expiring = [r["name"] for r in ctx.rows(
            "SELECT name FROM monitors WHERE muted_until > ? AND muted_until <= ? ORDER BY name",
            ctx.as_of, ctx.as_of + timedelta(hours=p.mute_expiry_hours))]
        long_muted = [r["name"] for r in ctx.rows(
            "SELECT name FROM monitors WHERE muted_until > ? ORDER BY name", ctx.as_of + timedelta(days=30))]
        out.append({"pattern": "monitor_mutes", "firing": m["firing"], "muted": m["muted"],
                    "mute_expiring": expiring, "muted_over_30d": long_muted})
    if ctx.table_state("projects")[0]:
        for r in ctx.rows("SELECT p.name, d.from_date, d.to_date, d.changed_at, d.actor_id FROM project_date_changes d "
                          "JOIN projects p ON p.source = d.source AND p.source_id = d.project_source_id "
                          "WHERE d.changed_at >= ? AND d.from_date IS NOT NULL ORDER BY d.changed_at", ctx.days_ago(7)):
            out.append({"pattern": "target_moved", "project": r["name"], "from": r["from_date"], "to": r["to_date"],
                        "days": (r["to_date"] - r["from_date"]).days, "by": r["actor_id"]})
    if ctx.table_state("chat_messages")[0]:
        for r in ctx.rows("SELECT channel_key, coalesce(user_id, user_raw) AS who, text, permalink, posted_at "
                          "FROM chat_messages WHERE posted_at >= ? AND NOT is_reply AND NOT is_bot AND reply_count = 0 "
                          "AND scope <> 'stealth' AND (user_id IS NULL OR user_id <> ?) ORDER BY posted_at",
                          ctx.days_ago(1), ctx.h.manager.id):
            out.append({"pattern": "unanswered_thread", "channel": r["channel_key"], "who": r["who"],
                        "text": short(r["text"], 120), "permalink": r["permalink"]})
    if fl is not None and fl["status"] != "healthy":
        out.append({"pattern": "flow", "status": fl["status"], "drivers": fl["drivers"],
                    "stale_wip": [s["key"] for s in fl["flow"]["stale_wip"]]})
    window = ctx.as_of + timedelta(days=p.commitment_window_days)
    due_soon = [c for c in common.live_beliefs(ctx, "commitment")
                if c["due_date"] and ctx.today <= c["due_date"] <= window.date()]
    if due_soon:
        out.append({"pattern": "commitments_due_soon", "count": len(due_soon), "ids": [c["id"] for c in due_soon]})
    return out


def _chat_coverage(ctx: Ctx) -> dict[str, Any]:
    channels = ctx.h.sources.chat.channels if ctx.h.sources.chat else []
    rows = {r["channel_key"]: r for r in ctx.rows(
        "SELECT channel_key, count(*) FILTER (WHERE NOT is_bot) AS human, count(*) AS total FROM chat_messages "
        "WHERE posted_at >= ? GROUP BY 1", ctx.days_ago(1))}
    per = [{"channel": c.key, "scope": c.scope, "human_24h": rows.get(c.key, {}).get("human", 0),
            "total_24h": rows.get(c.key, {}).get("total", 0)} for c in channels]
    with_traffic = [c["channel"] for c in per if c["human_24h"]]
    return {"channels": per, "with_new_human_traffic": with_traffic,
            "coverage_line": f"Chat: {len(with_traffic)}/{len(with_traffic)} channels with new traffic"}


def _portfolio(ctx: Ctx) -> dict[str, Any]:
    groups = {g.name for g in ctx.cfg.groups.groups}
    rows = ctx.rows("SELECT * FROM projects WHERE status_type NOT IN ('completed', 'canceled')")
    order = {"red": 1, "amber": 2, "green": 3}
    proj = lambda p: {"name": p["name"], "lead": p["lead_id"], "secondary": p["lead_secondary_id"],  # noqa: E731
                      "rag": p["rag"], "reason": p["rag_reason"], "pct": round(100 * (p["progress"] or 0)),
                      "target": p["target_date"], "first_target": p["first_target_date"], "slip_days": p["slip_days"]}
    key = lambda p: (order.get(p["rag"], 4), p["progress"] or 0, p["name"])  # noqa: E731
    roadmap = [proj(p) for p in sorted((p for p in rows if p["group_name"] in groups), key=key)]
    other = [proj(p) for p in sorted((p for p in rows if p["group_name"] not in groups and p["target_date"]), key=key)][:5]
    return {"quarter": common.quarter(ctx), "roadmap": roadmap, "other_in_flight": other}


def _standup(ctx: Ctx) -> dict[str, Any]:
    away = common.time_off(ctx)
    people = []
    for m in ctx.members:
        if m in away:
            continue
        wip = ctx.rows("SELECT * FROM work_items WHERE assignee_id = ? AND state_category IN "
                       "('todo', 'in_progress', 'in_review') ORDER BY updated_at DESC, key LIMIT 10", m)
        done = ctx.rows("SELECT * FROM work_items WHERE assignee_id = ? AND completed_at >= ? ORDER BY completed_at, key",
                        m, ctx.days_ago(2))
        changes = common.open_changes(ctx, [m]) if ctx.table_state("code_reviews")[0] else []
        blockers = [{"key": i["key"], "why": f"state {i['state']}"} for i in wip
                    if "block" in (i["state"] or "").lower() or "blocked" in [x.lower() for x in i["labels"] or []]]
        blockers += [{"key": i["key"], "why": f"no update for {common.business_days_between(common.local_day(ctx, i['updated_at']), ctx.today)} working days"}
                     for i in wip if i["state_category"] == "in_progress" and i["updated_at"]
                     and common.business_days_between(common.local_day(ctx, i["updated_at"]), ctx.today) > 3]
        blockers += [{"key": f"{c['repo']}#{c['number']}", "why": f"open {c['age_days']}d without review"}
                     for c in changes if c["status"] in ("review_required", "none") and c["age_days"] >= 2]
        people.append({"member": m, "in_flight": [common.item_row(i) for i in wip],
                       "done_48h": [common.item_row(i) for i in done], "open_changes": changes, "blockers": blockers})
    return {"members": people, "away": [{"member": k, "note": v} for k, v in sorted(away.items())]}


def build(ctx: Ctx, mode: str = "scan") -> dict[str, Any]:
    if mode == "standup":
        return envelope(ctx, "radar", {"standup": ctx.section("standup", ["work_items"], lambda: _standup(ctx))},
                        mode=mode)
    series, units = _series(ctx)
    anomalies = [a for a in anomaly.evaluate_all(series, ctx.h.scoring.anomaly, units)]
    commitments = common.commitments(ctx) if ctx.table_state("work_items")[0] else []
    delegations = common.delegations_due(ctx)
    fl = common.flow(ctx) if ctx.table_state("work_items")[0] else None
    items = _items(ctx, anomalies, commitments, delegations)
    tiers = radar.by_tier(items, ctx.h.scoring.radar)
    sections = {
        "tiers": [{"key": t.key, "label": t.label, "min_score": t.min_score, "items": tiers[t.key]}
                  for t in ctx.h.scoring.radar.tiers],
        "patterns": _patterns(ctx, fl),
        "baselines": anomalies,
        "portfolio": ctx.section("portfolio", ["projects"], lambda: _portfolio(ctx)),
        "commitments": ctx.section("commitments", ["work_items"], lambda: {
            "active": commitments, "suggestions": common.commitment_suggestions(ctx)}),
        "beliefs": {
            "risks": common.live_beliefs(ctx, "risk"),
            "commitments": common.live_beliefs(ctx, "commitment"),
            "predictions_to_grade": [p for p in common.live_beliefs(ctx, "prediction")
                                     if p["resolve_by"] and p["resolve_by"] <= ctx.today],
            "team_state": common.live_beliefs(ctx, "team_state"),
        },
        "delegations": delegations,
        "notes": common.notes(ctx, flags=NOTE_FLAGS, consumer=CONSUMER),
        "chat": ctx.section("chat", ["chat_messages"], lambda: _chat_coverage(ctx)),
    }
    return envelope(ctx, "radar", sections, mode=mode, consume={"consumer": CONSUMER,
                                                                 "period": ctx.today.isoformat()},
                    week=dates.iso_week(ctx.today))
