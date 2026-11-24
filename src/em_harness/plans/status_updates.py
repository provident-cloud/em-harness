"""Draft the weekly project status updates as a plan.

`emh status-updates draft` reads the collected `projects` table and decides, for
each project, whether the manager posts an update this cycle (see DECISIONS). A
project that gets one becomes a `project_update` item whose health is derived
from the project's red/amber/green (dates and progress, so a stale self-report
cannot hold a slipping project green); when there is no derived value the health
is left in `needs` for the skill to decide. The body is always left in `needs`:
the skill drafts it from the evidence on the item and the collected notes and
chat, and fills it with `emh plan edit`. When `cadence.status_updates.rollup`
names an initiative, one `initiative_update` item rolls the projects up, with
the worst project health.

Every item is marked derived from untrusted text, because its body will be
written from ingested text: each one is approved by id after a person has read
it. Nothing posts until `emh apply`.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from .. import dates
from ..scoring.capacity import project_rag
from ..trackers.protocol import fold
from . import plan as planmod

SKILL = "status-updates"
DECISIONS = {
    "post": "draft an update",
    "wrap-up": "all work is done; draft a closing update and suggest completing the project",
    "paused": "paused with no update history; ask whether to re-date it or clear the target",
    "not-started": "not started and never updated; mention it in the rollup only",
    "other-team": "led by someone off the roster; that lead posts it",
    "bucket": "no target date and no update history; a holding project, skipped",
    "closed": "completed or canceled; skipped",
    "never": "listed in never_post; skipped",
}
POSTING = ("post", "wrap-up")
RAG_HEALTH = {"green": "on_track", "amber": "at_risk", "red": "off_track", "done": "on_track"}
SEVERITY = {"on_track": 0, "at_risk": 1, "off_track": 2}
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
EVIDENCE = ("url", "status", "status_type", "rag", "rag_reason", "health", "health_updated_at", "lead_id",
            "lead_raw", "group_name", "progress", "target_date", "first_target_date", "slip_days",
            "issues_total", "issues_done", "issues_wip", "issues_open", "last_update_at", "last_update_body")


class StatusUpdateError(ValueError):
    pass


def decide(row: dict[str, Any], *, also_post: set[str], never_post: set[str]) -> str:
    name = fold(row.get("name"))
    updated = row.get("last_update_at") is not None
    status = row.get("status_type")
    if name in never_post:
        return "never"
    if status in ("completed", "canceled"):
        return "closed"
    if row.get("lead_id") is None and name not in also_post:
        return "other-team"
    if row.get("target_date") is None and not updated:
        return "bucket"
    if not updated and status == "paused":
        return "paused"
    if not updated and status in ("backlog", "planned"):
        return "not-started"
    if (row.get("progress") or 0) >= 1:
        return "wrap-up"
    return "post"


def next_due(today: date, day: str) -> date:
    return today + timedelta(days=(WEEKDAYS.index(day) - today.weekday()) % 7)


def _rows(conn, source: str | None) -> list[dict[str, Any]]:
    sql = "SELECT * FROM projects" + (" WHERE source = ?" if source else "") + " ORDER BY name"
    cur = conn.execute(sql, [source] if source else [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _evidence(row: dict[str, Any]) -> dict[str, Any]:
    out = {k: row.get(k) for k in EVIDENCE if row.get(k) is not None}
    if out.get("last_update_body"):
        out["last_update_body"] = out["last_update_body"][:2000]
    return out


def draft(conn, cfg, *, now: datetime, ttl: timedelta = planmod.DEFAULT_TTL) -> dict[str, Any]:
    h = cfg.harness
    su = h.cadence.status_updates
    if su is None:
        raise StatusUpdateError("cadence.status_updates is not configured")
    tracker = h.sources.tracker
    also = {fold(x) for x in su.also_post}
    never = {fold(x) for x in su.never_post}
    rows = _rows(conn, tracker.kind if tracker else None)
    if not rows:
        raise StatusUpdateError("no projects in the store; run `emh collect tracker` first")
    today = dates.local_date(now, h.cadence.timezone)
    has_health = any(r.get("health") is not None for r in rows)
    items: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    rollup: list[dict[str, Any]] = []
    for row in rows:
        d = decide(row, also_post=also, never_post=never)
        decisions.append({"project": row["name"], "decision": d, "meaning": DECISIONS[d]})
        if d in ("never", "closed", "other-team", "bucket"):
            continue
        rag = project_rag(row, today, has_health=has_health)
        health = RAG_HEALTH.get((rag or {}).get("rag") or "")
        rollup.append({"project": row["name"], "decision": d, "health": health,
                       "target_date": row.get("target_date"), "progress": row.get("progress")})
        if d not in POSTING:
            continue
        params: dict[str, Any] = {}
        needs = ["body"]
        if health:
            params["health"] = health
        else:
            needs.append("health")
        reason = f"{rag['basis']} {rag['rag']}: {rag['reason']}" if rag else "no derived health"
        items.append({
            "action": "project_update", "target": row["name"], "params": params, "needs": needs,
            "rationale": f"{DECISIONS[d]} ({reason})",
            "provenance": {"skill": SKILL, "derived_from_untrusted_text": True,
                           "basis": "health from collected dates and progress; body drafted from collected text"},
            "evidence": {**_evidence(row), **({"rag_now": rag} if rag else {})},
        })
    if su.rollup:
        healths = [r["health"] for r in rollup if r["decision"] in POSTING]
        params, needs = {}, ["body"]
        if healths and all(healths):
            params["health"] = max(healths, key=SEVERITY.__getitem__)
        else:
            needs.append("health")
        items.append({
            "action": "initiative_update", "target": su.rollup, "params": params, "needs": needs,
            "rationale": "roll the project updates up into the initiative (health: the worst project)",
            "provenance": {"skill": SKILL, "derived_from_untrusted_text": True,
                           "basis": "body drafted from the project updates in this plan"},
            "evidence": {"projects": rollup},
        })
    return planmod.new_plan(
        SKILL, items, now=now, ttl=ttl, tracker=tracker.kind if tracker else None,
        summary=f"{sum(i['action'] == 'project_update' for i in items)} project update(s)"
                f"{' + initiative rollup' if su.rollup else ''}",
        context={"due": next_due(today, su.due_day).isoformat(), "view": su.view, "decisions": decisions})
