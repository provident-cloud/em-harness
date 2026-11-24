"""`emh context radar`: the daily brief's inputs, scored.

Modes:
  scan     (default) the morning brief: scored items by tier (watch-list items
           included), patterns a reader would miss, baselines, portfolio,
           commitments, live beliefs, delegations and unconsumed notes
  check    mid-day: what changed since today's recorded scan (new items, items
           gone, tier moves, anything entering or leaving the top tier), new
           pages and merged changes since then, chat traffic since then
  close    end of day: what moved since the first scan today, what to carry
           into tomorrow, predictions to resolve, delegations to close, the
           watch list with prune candidates, today's notes
  review   weekly: prediction calibration, how top-tier items fared across the
           week's scans, beliefs expiring or past expiry, delegation
           responsiveness flags and baselines
  standup  per member: in flight, done in the last 48 hours, open change
           requests, blockers. No scores.

Every mode carries `staleness`: each collector's age, when the gardener last
ran and when radar last recorded a run. `emh radar record` stores a run's
scored items; check and close diff against it.

Mechanical items get fixed force vectors (scoring/radar.py). Items that need
judgment (a chat thread, a note) are listed with no score: the skill scores
them with the same five forces and the tiers in `scoring`.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from .. import bookkeeping as bk
from .. import dates
from ..beliefs.calibration import summarize as calibrate
from ..beliefs import store as beliefstore
from ..notes import delegations as dl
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
    for w in bk.watch_list(ctx.conn):
        if w["closed"]:
            continue
        f = radar.watch_forces(w["radar_force"], w["score_hint"], ctx.h.scoring.radar)
        out.append(_item(ctx, "watch", w["key"], w["title"] or w["key"], f,
                         f"watch list ({w['added_by']}): {w['reason'] or 'no reason given'}",
                         state=w["state"], assignee=w["assignee_id"], url=w["url"], related=w["related"] or []))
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


def _chat_coverage(ctx: Ctx, since=None) -> dict[str, Any]:
    channels = ctx.h.sources.chat.channels if ctx.h.sources.chat else []
    rows = {r["channel_key"]: r for r in ctx.rows(
        "SELECT channel_key, count(*) FILTER (WHERE NOT is_bot) AS human, count(*) AS total FROM chat_messages "
        "WHERE posted_at >= ? AND posted_at <= ? GROUP BY 1", since or ctx.days_ago(1), ctx.as_of)}
    suffix = "_24h" if since is None else "_since"
    per = [{"channel": c.key, "scope": c.scope, "human" + suffix: rows.get(c.key, {}).get("human", 0),
            "total" + suffix: rows.get(c.key, {}).get("total", 0)} for c in channels]
    with_traffic = [c["channel"] for c in per if c["human" + suffix]]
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


# --------------------------------------------------------------------------- run history


def _snap(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: i.get(k) for k in ("kind", "ref", "title", "tier", "score")} for i in items]


def _diff(ctx: Ctx, before: list[dict[str, Any]], now: list[dict[str, Any]]) -> dict[str, Any]:
    """Scored items then and now, keyed by (kind, ref)."""
    top = ctx.h.scoring.radar.tiers[0].key
    b = {(i["kind"], i["ref"]): i for i in before}
    n = {(i["kind"], i["ref"]): i for i in now}
    moved = [{"kind": k[0], "ref": k[1], "title": n[k]["title"], "from": b[k]["tier"], "to": n[k]["tier"],
              "score_from": b[k]["score"], "score_to": n[k]["score"]}
             for k in n if k in b and n[k]["tier"] != b[k]["tier"]]
    return {
        "new": [n[k] for k in n if k not in b],
        "gone": [b[k] for k in b if k not in n],
        "tier_changed": moved,
        "entered_top": [n[k] for k in n if n[k]["tier"] == top and (k not in b or b[k]["tier"] != top)],
        "left_top": [b[k] for k in b if b[k]["tier"] == top and (k not in n or n[k]["tier"] != top)],
    }


def _staleness(ctx: Ctx) -> dict[str, Any]:
    fresh = ctx.freshness()
    last_triage = bk.run_last(ctx.conn, "triage", as_of=ctx.as_of)
    last_radar = bk.radar_last(ctx.conn, as_of=ctx.as_of)
    triage_day = last_triage and dates.local_date(last_triage["finished_at"], ctx.tz)
    return {
        "collectors": fresh,
        "needs_refresh": [f["source"] for f in fresh if f["status"] in ("never", "error") or f.get("stale")],
        "partial": [f["source"] for f in fresh if f["status"] == "partial"],
        "gardener": {"last_triage_run": last_triage and last_triage["finished_at"],
                     "days_since": None if triage_day is None else (ctx.today - triage_day).days,
                     "ran_today": triage_day == ctx.today,
                     "dry_run": bool(last_triage and last_triage["dry_run"])},
        "last_radar_run": last_radar and {"mode": last_radar["mode"], "ran_at": last_radar["ran_at"]},
    }


def _orchestration(ctx: Ctx, staleness: dict[str, Any]) -> dict[str, Any]:
    """Whether the scan should start a gardener triage first, and on which tier."""
    g = staleness["gardener"]
    if g["ran_today"]:
        return {"run_triage": False, "reason": "the gardener already ran today"}
    untriaged = 0
    if ctx.table_state("work_items")[0]:
        needs_info = ctx.label("needs_info")
        untriaged = sum(1 for i in common.open_items(ctx) if i["state_type"] == "triage"
                        and not (needs_info and needs_info in (i["labels"] or [])))
    return {"run_triage": True, "untriaged": untriaged, "model_tier": "light" if untriaged == 0 else "standard",
            "reason": "never ran" if g["last_triage_run"] is None else f"last ran {g['days_since']}d ago"}


def _scored(ctx: Ctx) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]],
                               list[dict[str, Any]], dict[str, Any] | None]:
    series, units = _series(ctx)
    anomalies = list(anomaly.evaluate_all(series, ctx.h.scoring.anomaly, units))
    commitments = common.commitments(ctx) if ctx.table_state("work_items")[0] else []
    delegations = common.delegations_due(ctx)
    fl = common.flow(ctx) if ctx.table_state("work_items")[0] else None
    return _items(ctx, anomalies, commitments, delegations), anomalies, commitments, delegations, fl


def current_items(ctx: Ctx) -> list[dict[str, Any]]:
    """The scored items a scan shows right now (what `emh radar record` stores)."""
    return _scored(ctx)[0]


def _since_events(ctx: Ctx, since) -> dict[str, Any]:
    out: dict[str, Any] = {"since": since}
    out["pages"] = ctx.section("pages", ["pages"], lambda: ctx.rows(
        "SELECT source_id, title, status, urgency, created_at, first_assignee FROM pages WHERE created_at > ? "
        "AND created_at <= ? AND noise_reason IS NULL ORDER BY created_at", since, ctx.as_of))
    out["merged"] = ctx.section("merged", ["code_merged"], lambda: ctx.rows(
        "SELECT repo, number, title, author_id, merged_at FROM code_merged WHERE merged_at > ? AND merged_at <= ? "
        "ORDER BY merged_at", since, ctx.as_of))
    out["chat"] = ctx.section("chat", ["chat_messages"], lambda: _chat_coverage(ctx, since))
    return out


def _check(ctx: Ctx, staleness: dict[str, Any]) -> dict[str, Any]:
    base = bk.radar_last(ctx.conn, mode="scan", local_date=ctx.today, as_of=ctx.as_of)
    since = base["ran_at"] if base else dates.start_of_day(ctx.today, ctx.tz)
    items = current_items(ctx)
    notes = common.notes(ctx, flags=NOTE_FLAGS, consumer=CONSUMER)
    changes = _diff(ctx, base["items"], _snap(items)) if base else {
        "available": False, "reason": "no scan recorded today; run the scan first (`emh radar record --mode scan`)"}
    events = _since_events(ctx, since)
    quiet = (bool(base) and not notes and not any(changes[k] for k in ("new", "gone", "tier_changed"))
             and not (events["pages"].get("items")) and not (events["chat"].get("with_new_human_traffic")))
    return {"baseline_scan": base and {"id": base["id"], "ran_at": base["ran_at"], "items": len(base["items"])},
            "notes": notes, "changes": changes, "events": events, "all_clear": quiet,
            "tiers": radar.by_tier(items, ctx.h.scoring.radar)}


def _close(ctx: Ctx) -> dict[str, Any]:
    first = bk.radar_first(ctx.conn, mode="scan", local_date=ctx.today, as_of=ctx.as_of)
    items = current_items(ctx)
    keep = {t.key for t in ctx.h.scoring.radar.tiers[:2]}
    morning = {(i["kind"], i["ref"]) for i in first["items"]} if first else set()
    preds = common.live_beliefs(ctx, "prediction")
    resolved = [p for p in beliefstore.list_(ctx.conn, "prediction", status="resolved")
                if p["resolved_at"] and p["resolved_at"] >= ctx.days_ago(30)]
    dels = common.delegations_due(ctx)
    return {
        "first_scan": first and {"id": first["id"], "ran_at": first["ran_at"], "items": len(first["items"])},
        "moved": _diff(ctx, first["items"], _snap(items)) if first else {
            "available": False, "reason": "no scan recorded today; nothing to compare against"},
        "carry": [i for i in items if i["tier"] in keep and (not first or (i["kind"], i["ref"]) in morning)],
        "predictions_to_resolve": [p for p in preds if p["resolve_by"] and p["resolve_by"] <= ctx.today],
        "predictions_open": [p for p in preds if not p["resolve_by"] or p["resolve_by"] > ctx.today],
        "calibration_30d": calibrate(resolved),
        "delegations": {"close_candidates": [d for d in dels if d["activity"]["level"] == "completed"],
                        "overdue": [d for d in dels if d["follow_up"] == "overdue"]},
        "watch_list": bk.watch_prune(ctx.conn, dry_run=True),
        "notes_today": common.notes(ctx, since=dates.start_of_day(ctx.today, ctx.tz)),
    }


def _review(ctx: Ctx, anomalies: list[dict[str, Any]], items: list[dict[str, Any]]) -> dict[str, Any]:
    start = ctx.days_ago(7)
    tiers = [t.key for t in ctx.h.scoring.radar.tiers]
    top, upper = tiers[0], set(tiers[:2])
    runs = bk.radar_runs(ctx.conn, since=start, as_of=ctx.as_of, newest_first=False)
    scans = [r for r in runs if r["mode"] == "scan"]
    now_keys = {(i["kind"], i["ref"]): i for i in items}
    seen_top: dict[tuple, dict] = {}
    low_first: set[tuple] = set()
    escalated = []
    for r in scans:
        for i in r["items"]:
            k = (i["kind"], i["ref"])
            if i["tier"] == top:
                seen_top.setdefault(k, i)
            if i["tier"] not in upper:
                low_first.add(k)
            elif k in low_first and k not in {(e["kind"], e["ref"]) for e in escalated}:
                escalated.append({"kind": k[0], "ref": k[1], "title": i["title"], "to": i["tier"]})
    preds = beliefstore.list_(ctx.conn, "prediction", status="resolved")
    week_preds = [p for p in preds if p["resolved_at"] and p["resolved_at"] >= start]
    expiring, past = [], []
    for b in beliefstore.list_(ctx.conn, include_expired=True):
        if b["status"] != "open":
            continue
        t = beliefstore.TYPES[b["type"]]
        row = {"id": b["id"], "type": b["type"], "summary": b.get(t.summary_field), "expires_at": b["expires_at"],
               "review_by": b["review_by"]}
        if b["expires_at"] is not None and b["expires_at"] <= ctx.as_of:
            past.append(row)
        elif (b["expires_at"] is not None and b["expires_at"] <= ctx.as_of + timedelta(days=7)) or \
                (b["review_by"] is not None and b["review_by"] <= ctx.today + timedelta(days=7)):
            expiring.append(row)
    c = ctx.h.delegations
    resp = dl.responsiveness(ctx.conn, since=ctx.days_ago(30), exclude={ctx.h.manager.id},
                             on_time_floor=c.flag_on_time_below, hours_ceiling=c.flag_response_hours_above)
    return {
        "window": {"from": start, "to": ctx.as_of},
        "runs": {"scans": len(scans), "days_with_scan": len({r["local_date"] for r in scans}),
                 "by_mode": {m: sum(1 for r in runs if r["mode"] == m) for m in bk.RADAR_MODES}},
        "calibration": {"week": calibrate(week_preds), "all_time": calibrate(preds)},
        "priority_accuracy": {
            "top_tier_items": len(seen_top),
            "cleared": [v for k, v in seen_top.items() if k not in now_keys],
            "still_open": [now_keys[k] for k in seen_top if k in now_keys],
            "escalated_from_lower_tiers": escalated,
        },
        "beliefs": {"expiring_or_due_for_review": expiring, "past_expiry": past},
        "delegation_flags": {who: s["flags"] for who, s in resp.items() if s["flags"]},
        "baselines": anomalies,
    }


def build(ctx: Ctx, mode: str = "scan") -> dict[str, Any]:
    if mode not in ("scan", "check", "close", "review", "standup"):
        raise ValueError("radar mode is scan, check, close, review or standup")
    if mode == "standup":
        return envelope(ctx, "radar", {"standup": ctx.section("standup", ["work_items"], lambda: _standup(ctx))},
                        mode=mode)
    staleness = _staleness(ctx)
    consume = {"consumer": CONSUMER, "period": ctx.today.isoformat()}
    if mode == "check":
        return envelope(ctx, "radar", {"staleness": staleness, **_check(ctx, staleness)}, mode=mode, consume=consume)
    if mode == "close":
        return envelope(ctx, "radar", {"staleness": staleness, **_close(ctx)}, mode=mode)
    items, anomalies, commitments, delegations, fl = _scored(ctx)
    if mode == "review":
        return envelope(ctx, "radar", {"staleness": staleness, **_review(ctx, anomalies, items)}, mode=mode,
                        week=dates.iso_week(ctx.today))
    tiers = radar.by_tier(items, ctx.h.scoring.radar)
    sections = {
        "staleness": staleness,
        "orchestration": _orchestration(ctx, staleness),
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
    return envelope(ctx, "radar", sections, mode=mode, consume=consume, week=dates.iso_week(ctx.today))
