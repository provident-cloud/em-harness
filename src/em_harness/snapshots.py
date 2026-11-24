"""Weekly metric snapshots, saved so next week can compare against this one.

`compute()` derives a week's figures from the store; `save()` writes them to the
`weekly_snapshots` table (replacing that week's computed rows, keeping rows set
by hand with `emh snapshot set`). Collected tables only hold a rolling window, so
a week that is not saved while its data is still in the store cannot be rebuilt
exactly later; context builds report a missing prior week rather than inventing it.

Point-in-time figures (open change requests, monitors, work in progress) are
only computed for the week that contains as_of, since the store does not keep
their history.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

import duckdb

from . import dates
from .context.base import Ctx
from .scoring import flow as flowmod
from .scoring import weekly as wk

COMPUTED = "computed"
MANUAL = "manual"


def team_items_done(ctx: Ctx, start: datetime, end: datetime) -> dict[str, Any]:
    """Completed tracker items in [start, end), split into counted, excluded-label and
    external, with the shipped-earlier rule: an item whose linked merged change
    requests all merged before `start` belongs to an earlier week."""
    excluded = set(ctx.h.scoring.weekly.exclude_labels)
    items = ctx.rows(
        "SELECT key, title, labels, assignee_id, assignee_raw, completed_at, url FROM work_items "
        "WHERE state_type = 'completed' AND completed_at >= ? AND completed_at < ? ORDER BY completed_at, key",
        start, end)
    merged = ctx.rows("SELECT title, merged_at FROM code_merged") if ctx.caps.get("code_merged") else []
    counted, excluded_rows, external, earlier = [], [], [], []
    for i in items:
        linked = [m["merged_at"] for m in merged if i["key"] and i["key"].lower() in (m["title"] or "").lower()]
        if linked and max(linked) < start:
            earlier.append(i["key"])
            continue
        if excluded & set(i["labels"] or []):
            excluded_rows.append(i)
        elif i["assignee_id"] in ctx.team:
            cat, basis = wk.categorize(i["title"], i["labels"] or [], category_labels=ctx.h.scoring.weekly.category_labels,
                                       semantic_labels=ctx.h.labels)
            counted.append({**i, "category": cat, "category_basis": basis})
        else:
            external.append(i)
    return {"raw": len(items), "counted": counted, "excluded": excluded_rows, "external": external,
            "shipped_earlier": earlier}


def compute(ctx: Ctx, week: str) -> dict[str, Any]:
    start, end = dates.week_bounds(week, ctx.tz)
    out: dict[str, Any] = {"week": week, "week_of": dates.parse_week(week).isoformat()}
    current = start <= ctx.as_of < end
    if ctx.table_state("code_merged")[0]:
        prs = ctx.rows("SELECT author_id FROM code_merged WHERE merged_at >= ? AND merged_at < ?", start, end)
        mine = [p["author_id"] for p in prs if p["author_id"] in ctx.team]
        out["prs_merged"] = len(mine)
        out["prs_merged_all"] = len(prs)
        out["prs_by_author"] = {a: mine.count(a) for a in sorted(set(mine))}
    if ctx.table_state("work_items")[0]:
        done = team_items_done(ctx, start, end)
        out["items_completed"] = len(done["counted"])
        out["items_completed_raw"] = done["raw"]
        out["items_excluded_label"] = len(done["excluded"])
        out["items_external"] = len(done["external"])
        b = wk.breakdown(i["category"] for i in done["counted"])
        out["work_breakdown"] = b["counts"]
        out["customer_facing_pct"] = b["customer_facing_pct"]
        out["overhead_pct"] = b["overhead_pct"]
        f = flowmod.health(ctx.rows("SELECT * FROM work_items"), as_of=min(ctx.as_of, end), cfg=ctx.h.scoring.flow,
                           stale_queue_days=ctx.h.triage.stale_threshold_days)
        out["cycle_time_median_days"] = f["flow"]["cycle_time_median_days"]
        if current:
            out["wip_total"] = f["flow"]["wip_total"]
            out["wip_over_limit"] = f["flow"]["wip_over_limit"]
            out["stale_wip_count"] = f["flow"]["stale_wip_count"]
            out["total_backlog"] = f["queue"]["total_backlog"]
            out["flow_status"] = f["status"]
    if ctx.table_state("pages")[0]:
        p = ctx.rows(
            "SELECT count(*) AS total, count(*) FILTER (WHERE noise_reason IS NULL) AS genuine, "
            "count(*) FILTER (WHERE escalated AND noise_reason IS NULL) AS escalated "
            "FROM pages WHERE created_at >= ? AND created_at < ?", start, end)[0]
        out["pages_total"], out["pages_genuine"], out["pages_escalated"] = p["total"], p["genuine"], p["escalated"]
    if ctx.table_state("oncall_shifts")[0]:
        on = ctx.rows("SELECT DISTINCT coalesce(member_id, member_raw) AS who FROM oncall_shifts WHERE level = 1 "
                      "AND starts_at < ? AND (ends_at IS NULL OR ends_at > ?) ORDER BY who", end, start)
        out["oncall_primary"] = [r["who"] for r in on]
    if ctx.table_state("slos")[0]:
        s = ctx.rows("SELECT min(budget_remaining_pct) AS m FROM slos s WHERE ts < ? AND ts = (SELECT max(ts) FROM "
                     "slos WHERE source_id = s.source_id AND source = s.source AND ts < ?)", end, end)[0]
        out["slo_budget_min_pct"] = None if s["m"] is None else round(s["m"], 2)
    if ctx.table_state("metric_points")[0]:
        for spec in (ctx.h.sources.observability.metrics if ctx.h.sources.observability else []):
            m = ctx.rows("SELECT avg(value) AS avg, max(value) AS max FROM metric_points WHERE key = ? "
                         "AND ts >= ? AND ts < ?", spec.key, start, end)[0]
            if m["avg"] is not None:
                out[f"metric.{spec.key}.avg"] = round(m["avg"], 2)
                out[f"metric.{spec.key}.max"] = round(m["max"], 2)
    if current and ctx.table_state("code_reviews")[0]:
        r = ctx.rows(
            "SELECT count(*) AS total, count(*) FILTER (WHERE is_draft) AS drafts, "
            "count(*) FILTER (WHERE review_state = 'approved') AS approved, "
            "count(*) FILTER (WHERE review_state = 'changes_requested') AS changes_requested "
            "FROM code_reviews WHERE list_contains(?, author_id)", sorted(ctx.team))[0]
        out["open_prs_total"], out["open_prs_drafts"] = r["total"], r["drafts"]
        out["open_prs_approved"], out["open_prs_changes_requested"] = r["approved"], r["changes_requested"]
    if current and ctx.table_state("monitors")[0]:
        m = ctx.rows("SELECT count(*) FILTER (WHERE status NOT IN ('ok', 'no_data')) AS firing, "
                     "count(*) FILTER (WHERE muted_until > ?) AS muted FROM monitors", ctx.as_of)[0]
        out["monitors_firing"], out["monitors_muted"] = m["firing"], m["muted"]
    return out


def save(conn: duckdb.DuckDBPyConnection, week: str, metrics: dict[str, Any], *, now: datetime,
         source: str = COMPUTED) -> int:
    dates.parse_week(week)
    rows = []
    for key, value in metrics.items():
        if key in ("week",):
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            rows.append([week, key, float(value), None, now, source])
        else:
            rows.append([week, key, None, json.dumps(value, sort_keys=True), now, source])
    conn.execute("BEGIN")
    try:
        if source == COMPUTED:
            conn.execute("DELETE FROM weekly_snapshots WHERE week = ? AND source = ?", [week, COMPUTED])
        else:
            for r in rows:
                conn.execute("DELETE FROM weekly_snapshots WHERE week = ? AND key = ?", [week, r[1]])
        if rows:
            conn.executemany("INSERT INTO weekly_snapshots VALUES (?, ?, ?, ?, ?, ?)", rows)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(rows)


def load(conn: duckdb.DuckDBPyConnection, week: str) -> dict[str, Any] | None:
    """A saved week's figures (manual values override computed ones), or None."""
    rows = conn.execute("SELECT key, value, json, source FROM weekly_snapshots WHERE week = ? "
                        "ORDER BY CASE source WHEN 'manual' THEN 1 ELSE 0 END, key", [week]).fetchall()
    if not rows:
        return None
    out: dict[str, Any] = {"week": week}
    for key, value, js, _ in rows:
        if value is not None:
            out[key] = int(value) if float(value).is_integer() else value
        else:
            out[key] = json.loads(js) if js is not None else None
    return out


def weeks(conn: duckdb.DuckDBPyConnection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT DISTINCT week FROM weekly_snapshots ORDER BY week").fetchall()]


def previous(conn: duckdb.DuckDBPyConnection, week: str) -> dict[str, Any] | None:
    return load(conn, dates.previous_week(week))


def week_of(ts: datetime, tz: str) -> str:
    return dates.iso_week(dates.local_date(ts, tz))

