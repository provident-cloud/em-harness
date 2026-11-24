"""`emh context team-weekly [--week YYYY-Www]`: the weekly report's inputs.

This week's figures are computed fresh; last week's come from the saved
snapshot (`emh snapshot save`). When last week was never saved the comparison
says so instead of rebuilding it from a store that may no longer hold it.

Roster: every active member gets a row (a quiet week is still a row); the
manager gets one only with activity. Former members and people outside the
roster never get one; their completed items are listed as external.

In flight: every open change request by the team, whatever its age, with the
work item its title names.
"""
from __future__ import annotations

import re
from typing import Any

from .. import dates, snapshots
from ..scoring import weekly as wk
from . import common
from .base import Ctx, envelope, short

CONSUMER = "team-weekly"
NOTE_FLAGS = ("decision", "signal", "kudos", "risk", "context")
FORMATS = ("digest", "blog", "release", "ops")
BLOG_SECTIONS = ("The Headline", "Scoreboard", "Team Roster", "What Shipped", "Shoutouts", "In-Flight",
                 "Operations", "What's Next")


def _key_in(title: str | None, team_key: str | None) -> str | None:
    if not title or not team_key:
        return None
    m = re.search(rf"\b{re.escape(team_key)}-\d+\b", title)
    return m.group(0) if m else None


def build(ctx: Ctx, week: str | None = None) -> dict[str, Any]:
    week = week or dates.iso_week(ctx.today)
    start, end = dates.week_bounds(week, ctx.tz)
    prev_week = dates.previous_week(week)
    this = snapshots.compute(ctx, week)
    prev = snapshots.load(ctx.conn, prev_week)
    team_key = ctx.h.sources.tracker.team_key if ctx.h.sources.tracker else None
    notes = common.notes(ctx, flags=NOTE_FLAGS, consumer=CONSUMER, period=week, since=start)
    notes = [n for n in notes if n["ts"] < end]

    def work() -> dict[str, Any]:
        done = snapshots.team_items_done(ctx, start, end)
        b = wk.breakdown(i["category"] for i in done["counted"])
        return {
            "items": [{"key": i["key"], "title": short(i["title"]), "assignee": i["assignee_id"],
                       "category": i["category"], "basis": i["category_basis"], "url": i["url"]} for i in done["counted"]],
            "breakdown": b, "chart": wk.bar_chart(b["counts"]),
            "excluded_by_label": [{"key": i["key"], "title": short(i["title"]), "assignee": i["assignee_id"]}
                                  for i in done["excluded"]],
            "external": [{"key": i["key"], "title": short(i["title"]), "who": i["assignee_id"] or i["assignee_raw"]}
                         for i in done["external"]],
            "shipped_in_an_earlier_week": done["shipped_earlier"],
            "low_velocity": b["total"] < ctx.h.scoring.weekly.low_velocity_items,
        }

    def merged() -> list[dict[str, Any]]:
        return [{"repo": r["repo"], "number": r["number"], "title": short(r["title"]), "author": r["author_id"],
                 "item": _key_in(r["title"], team_key), "merged_at": r["merged_at"]}
                for r in ctx.rows("SELECT * FROM code_merged WHERE merged_at >= ? AND merged_at < ? AND "
                                  "list_contains(?, author_id) ORDER BY merged_at, repo, number", start, end,
                                  sorted(ctx.team))]

    def roster() -> dict[str, Any]:
        rows = []
        done = snapshots.team_items_done(ctx, start, end)["counted"] if ctx.table_state("work_items")[0] else []
        merged_rows = merged() if ctx.table_state("code_merged")[0] else []
        changes = common.open_changes(ctx) if ctx.table_state("code_reviews")[0] else []
        for m in [*ctx.members, ctx.h.manager.id]:
            row = {"member": m, "items_done": sum(1 for i in done if i["assignee_id"] == m),
                   "changes_merged": sum(1 for r in merged_rows if r["author"] == m),
                   "changes_open": sum(1 for c in changes if c["author"] == m),
                   "notes": [n["id"] for n in notes if m in n.get("person_ids", [])]}
            row["active"] = bool(row["items_done"] or row["changes_merged"] or row["changes_open"] or row["notes"])
            if m == ctx.h.manager.id and not row["active"]:
                continue
            rows.append(row)
        return {"rows": wk.roster_order(rows), "quiet": [r["member"] for r in rows if not r["active"]]}

    def in_flight() -> dict[str, Any]:
        changes = common.open_changes(ctx)
        for c in changes:
            c["item"] = _key_in(c["title"], team_key)
        return {"total": len(changes), "changes": changes}

    def ops() -> dict[str, Any]:
        pages = ctx.rows("SELECT number, title, urgency, first_assignee, escalated, escalated_to, ack_latency_sec, "
                         "noise_reason, created_at FROM pages WHERE created_at >= ? AND created_at < ? "
                         "ORDER BY created_at", start, end)
        return {"pages": [p for p in pages if p["noise_reason"] is None],
                "noise_pages": len([p for p in pages if p["noise_reason"]]),
                "oncall_primary": this.get("oncall_primary")}

    def reliability() -> dict[str, Any]:
        slos = ctx.rows("SELECT name, scope, timeframe, target_pct, sli_value, budget_remaining_pct FROM slos s "
                        "WHERE ts < ? AND ts = (SELECT max(ts) FROM slos WHERE source_id = s.source_id AND "
                        "source = s.source AND ts < ?) ORDER BY budget_remaining_pct, name", end, end)
        firing = ctx.rows("SELECT name, status, muted_until FROM monitors WHERE status NOT IN ('ok', 'no_data') "
                          "ORDER BY name")
        muted = ctx.rows("SELECT name, muted_until FROM monitors WHERE muted_until > ? ORDER BY name", ctx.as_of)
        return {"slos": slos, "monitors_firing": firing, "monitors_muted": muted}

    fl = common.flow(ctx) if ctx.table_state("work_items")[0] else None
    sections = {
        "this_week": this,
        "prev_week": prev if prev is not None else {"available": False, "reason":
                                                    f"no saved snapshot for {prev_week}; save weekly with "
                                                    f"`emh snapshot save` so next week can compare"},
        "scoreboard": wk.compare(this, prev or {}),
        "work": ctx.section("work", ["work_items"], work),
        "merged": ctx.section("merged", ["code_merged"], merged),
        "roster": roster(),
        "in_flight": ctx.section("in_flight", ["code_reviews"], in_flight),
        "ops": ctx.section("ops", ["pages"], ops),
        "reliability": ctx.section("reliability", ["slos", "monitors"], reliability),
        "flow": {"available": False, "reason": ctx.table_state("work_items")[1]} if fl is None else
        {"status": fl["status"], "drivers": fl["drivers"], **{k: fl["flow"][k] for k in (
            "throughput_1wk", "throughput_avg", "cycle_time_median_days", "wip_total", "wip_over_limit",
            "stale_wip_count")}, "total_backlog": fl["queue"]["total_backlog"],
         "stale_in_queue": fl["queue"]["stale_count"]},
        "notes": notes,
        "kudos": sorted({p for n in notes if n["flag"] == "kudos" for p in n.get("person_ids", [])}),
    }
    return envelope(ctx, "team-weekly", sections, week=week, week_of=dates.parse_week(week), prev_week=prev_week,
                    formats=list(FORMATS), blog_sections=list(BLOG_SECTIONS),
                    max_themes=ctx.h.scoring.weekly.max_themes, consume={"consumer": CONSUMER, "period": week})
