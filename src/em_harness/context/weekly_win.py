"""`emh context weekly-win [--week YYYY-Www]`: evidence for at most a few
exec-facing wins, or for none.

The cost ledger is the set of cost notes (`emh note add --flag cost`):
    open     not yet claimed and younger than scoring.win.ledger_expiry_days
    claimed  consumed by weekly-win (a nomination used it)
    expired  older than the expiry and never claimed

A candidate joins an open cost note to shipped work only through an explicit
link: a completed item the note names, or a merged change whose title names
that item. A shared keyword is not a join; the skill may propose a surface
match from the texts but must say so.

Pre-computed per candidate: beat 2 (the cost has a number, unit, baseline date
and source) and beat 3 (a team member shipped the joined work). Beats 1 and 4
need judgment; the context gives what they may use: a reconstructed cost can
back only a projected result, and a yearly dollar cost gets its labelled
revenue equivalent (value x savings_to_revenue_multiplier).
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from .. import dates
from ..notes import intake
from ..scoring import capacity as cap
from .base import Ctx, envelope, short

CONSUMER = "weekly-win"


def build(ctx: Ctx, week: str | None = None) -> dict[str, Any]:
    w = ctx.h.scoring.win
    week = week or dates.iso_week(ctx.today)
    _, end = dates.week_bounds(week, ctx.tz)
    as_of = min(ctx.as_of, end)
    costs = intake.query(ctx.conn, flags=["cost"], as_of=as_of)
    expiry = as_of - timedelta(days=w.ledger_expiry_days)
    ledger: dict[str, list] = {"open": [], "claimed": [], "expired": []}
    for c in costs:
        entry = intake.compact(c)
        state = "claimed" if CONSUMER in c["consumed_by"] else "expired" if c["ts"] < expiry else "open"
        ledger[state].append(entry)
    since = as_of - timedelta(days=w.lookback_days)
    team = sorted(ctx.team)
    done = ctx.rows("SELECT key, title, assignee_id, completed_at, url FROM work_items WHERE state_type = 'completed' "
                    "AND completed_at >= ? AND completed_at <= ? AND list_contains(?, assignee_id) ORDER BY completed_at, key",
                    since, as_of, team) if ctx.table_state("work_items")[0] else []
    merged = ctx.rows("SELECT repo, number, title, author_id, merged_at, url FROM code_merged WHERE merged_at >= ? "
                      "AND merged_at <= ? AND list_contains(?, author_id) ORDER BY merged_at, repo, number",
                      since, as_of, team) if ctx.table_state("code_merged")[0] else []
    candidates = []
    for c in ledger["open"]:
        keys = c.get("issues", [])
        joined_items = [d for d in done if d["key"] in keys]
        joined_changes = [m for m in merged if any(k.lower() in (m["title"] or "").lower() for k in keys)]
        shipped_at = max([d["completed_at"] for d in joined_items] + [m["merged_at"] for m in joined_changes],
                         default=None)
        reconstructed = bool(c.get("cost_reconstructed"))
        cand = {
            "note": c["id"], "problem": c["text"], "cost": {k[5:]: c.get(k) for k in (
                "cost_metric", "cost_value", "cost_unit", "cost_baseline_date", "cost_source", "cost_customer")},
            "join": {"basis": f"linked item {', '.join(keys)}" if (joined_items or joined_changes) else None,
                     "items": [{"key": d["key"], "title": short(d["title"]), "by": d["assignee_id"]} for d in joined_items],
                     "changes": [{"ref": f"{m['repo']}#{m['number']}", "title": short(m["title"]), "by": m["author_id"]}
                                 for m in joined_changes], "shipped_at": shipped_at},
            "beats": {
                "cost": {"status": "pass", "reconstructed": reconstructed},
                "change": {"status": "pass" if (joined_items or joined_changes) else "fail",
                           "reason": None if (joined_items or joined_changes) else "no explicit link to shipped work"},
                "result": {"allowed": "projected_only" if reconstructed else "measured_or_projected",
                           "measure_after": shipped_at},
                "problem": {"status": "needs_judgment", "rule": "cite a source other than the fix itself"},
            },
        }
        if c.get("cost_metric") == "usd_per_year":
            cand["projection"] = {"revenue_equivalent": c["cost_value"] * w.savings_to_revenue_multiplier,
                                  "label": f"projected: {c['cost_value']:g} USD/year x {w.savings_to_revenue_multiplier:g}"}
        candidates.append(cand)
    candidates.sort(key=lambda c: (c["beats"]["change"]["status"] != "pass",
                                   c["beats"]["result"]["allowed"] != "measured_or_projected", c["note"]))
    roadmap = None
    if ctx.table_state("work_cycles")[0] and ctx.table_state("work_items")[0]:
        cyc = ctx.rows("SELECT number, team_key FROM work_cycles WHERE is_current ORDER BY team_key LIMIT 1")
        if cyc:
            items = ctx.rows("SELECT labels, state_type FROM work_items WHERE cycle_number = ? AND team_key = ?",
                             cyc[0]["number"], cyc[0]["team_key"])
            mine = [i for i in items if cap.is_commitment(i["labels"], ctx.h.commitments)]
            roadmap = {"cycle": cyc[0]["number"], "committed": len(mine),
                       "done": sum(1 for i in mine if i["state_type"] == "completed")}
    sections = {
        "ledger": ledger,
        "candidates": candidates,
        "failures_by_beat": {"change": sum(c["beats"]["change"]["status"] == "fail" for c in candidates)},
        "shipped": {"items": [{"key": d["key"], "title": short(d["title"]), "by": d["assignee_id"],
                               "completed_at": d["completed_at"]} for d in done],
                    "changes": [{"ref": f"{m['repo']}#{m['number']}", "title": short(m["title"]), "by": m["author_id"],
                                 "merged_at": m["merged_at"]} for m in merged]},
        "roadmap_line": roadmap,
    }
    return envelope(ctx, "weekly-win", sections, week=week, max_nominations=w.max_nominations,
                    consume={"consumer": CONSUMER, "period": week, "when": "only for notes a nomination claims"})
