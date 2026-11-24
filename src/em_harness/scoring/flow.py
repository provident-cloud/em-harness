"""Backlog flow health from tracker items.

Flow metrics (team-owned items only; items carrying a `flow.exclude_labels`
label belong to a routed lane and are reported separately):

    wip_per_person     started items per assignee
    wip_over_limit     people with more than wip_limit started items
    stale_wip          started items not updated for stale_wip_days or more
    cycle_time_median  median days started -> completed, over the window
    throughput         completed per week over the window (most recent week first)

Status, critical first:
    critical  wip_over_limit >= critical_over_limit, stale_wip >= critical_stale_wip,
              or median cycle time > cycle_time_critical_days
    watch     any person over the limit, any stale WIP, or median cycle time > target
    healthy   otherwise. No completions means no cycle time, which breaches nothing.

Queue metrics are informational: backlog size, entered and closed in the last
7 days, the age distribution of open items, stale and unassigned counts, and
runway (backlog / average weekly throughput).
"""
from __future__ import annotations

import statistics
from datetime import datetime, timedelta
from typing import Any, Iterable

from ..config.schema import FlowScoring

OPEN_QUEUE = ("triage", "backlog", "unstarted")


def _age_label(lo: int, hi: int | None) -> str:
    return f"{lo}-{hi}d" if hi is not None else f"{lo}d+"


def health(items: Iterable[dict[str, Any]], *, as_of: datetime, cfg: FlowScoring,
           stale_queue_days: int = 28) -> dict[str, Any]:
    excluded = set(cfg.exclude_labels)
    team = [i for i in items if not (excluded & set(i.get("labels") or []))]
    lanes = len([i for i in items if excluded & set(i.get("labels") or [])])
    started = [i for i in team if i.get("state_type") == "started"]
    wip: dict[str, int] = {}
    for i in started:
        who = i.get("assignee_id") or "(unassigned)"
        wip[who] = wip.get(who, 0) + 1
    stale = sorted(({"key": i["key"], "assignee": i.get("assignee_id"),
                     "stale_days": (as_of - i["updated_at"]).days, "title": i.get("title")}
                    for i in started if i.get("updated_at") and (as_of - i["updated_at"]).days >= cfg.stale_wip_days),
                   key=lambda r: (-r["stale_days"], r["key"]))
    window_start = as_of - timedelta(days=cfg.window_days)
    done = [i for i in team if i.get("state_type") == "completed" and i.get("completed_at")
            and window_start <= i["completed_at"] <= as_of]
    cycle = [(i["completed_at"] - i["started_at"]).total_seconds() / 86400 for i in done if i.get("started_at")]
    median_ct = round(statistics.median(cycle), 1) if cycle else None
    weeks = max(1, cfg.window_days // 7)
    weekly = [sum(1 for i in done if as_of - timedelta(days=7 * (w + 1)) < i["completed_at"] <= as_of - timedelta(days=7 * w))
              for w in range(weeks)]
    over = sorted(p for p, n in wip.items() if p != "(unassigned)" and n > cfg.wip_limit)

    drivers = []
    status = "healthy"
    crit = []
    if len(over) >= cfg.critical_over_limit:
        crit.append(f"{len(over)} people over the WIP limit")
    if len(stale) >= cfg.critical_stale_wip:
        crit.append(f"{len(stale)} stale in-progress items")
    if median_ct is not None and median_ct > cfg.cycle_time_critical_days:
        crit.append(f"median cycle time {median_ct}d > {cfg.cycle_time_critical_days:g}d")
    if crit:
        status, drivers = "critical", crit
    else:
        if over:
            drivers.append(f"{len(over)} people over the WIP limit")
        if stale:
            drivers.append(f"{len(stale)} stale in-progress items")
        if median_ct is not None and median_ct > cfg.cycle_time_target_days:
            drivers.append(f"median cycle time {median_ct}d > {cfg.cycle_time_target_days:g}d")
        if drivers:
            status = "watch"

    queue = [i for i in team if i.get("state_type") in OPEN_QUEUE]
    bounds = [0, *cfg.age_buckets]
    ages = {(_age_label(lo, hi)): 0 for lo, hi in zip(bounds, [*cfg.age_buckets, None])}
    for i in queue:
        age = (as_of - i["created_at"]).days if i.get("created_at") else 0
        for lo, hi in zip(bounds, [*cfg.age_buckets, None]):
            if age >= lo and (hi is None or age < hi):
                ages[_age_label(lo, hi)] += 1
                break
    week_ago = as_of - timedelta(days=7)
    avg = round(sum(weekly) / weeks, 2)
    return {
        "status": status,
        "drivers": drivers,
        "flow": {
            "wip_per_person": dict(sorted(wip.items())),
            "wip_total": len(started),
            "wip_limit": cfg.wip_limit,
            "wip_over_limit": len(over),
            "over_limit_people": over,
            "stale_wip_count": len(stale),
            "stale_wip": stale,
            "cycle_time_median_days": median_ct,
            "cycle_time_samples": len(cycle),
            "throughput_weekly": weekly,
            "throughput_1wk": weekly[0],
            "throughput_avg": avg,
        },
        "queue": {
            "total_backlog": len(queue),
            "entered_7d": sum(1 for i in team if i.get("created_at") and i["created_at"] > week_ago),
            "closed_7d": sum(1 for i in team if (i.get("completed_at") and week_ago < i["completed_at"] <= as_of)
                             or (i.get("canceled_at") and week_ago < i["canceled_at"] <= as_of)),
            "age_distribution": ages,
            "stale_count": sum(1 for i in queue if i.get("updated_at")
                               and (as_of - i["updated_at"]).days > stale_queue_days),
            "unassigned_count": sum(1 for i in queue if not i.get("assignee_id")),
            "runway_weeks": round(len(queue) / avg, 1) if avg else None,
        },
        "lane_items": lanes,
    }
