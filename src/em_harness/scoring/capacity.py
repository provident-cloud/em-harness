"""Commitments, group status and capacity.

Commitment date math:

    weeks          commitments.estimate_to_weeks[size], where size is a label on the
                   item (e.g. M) or the item's numeric estimate written as text
    must_start_by  due_date - (weeks + estimate_buffer_weeks) * 7 days
                   None without a due date or without a size; never guessed

Flags, most severe first: overdue, start_now (must-start passed and not
started), unassigned, no_deadline, no_estimate, start_soon (must-start inside
warn_horizon_weeks), else on_track.

Group RAG: a groups.yaml group's tracker projects (matched by the collector's
group_name) carry a derived rag; the group takes its worst. A group with no
matched project is amber with that reason, never green by default.

Project RAG (`project_rag`) is recomputed as of the day it is asked for, from
the project's dates, progress and self-reported health, with the same rules the
collector applies at ingest (collectors/tracker.derive_rag); a project row with
no status falls back to the RAG stored at ingest.

Estimate accuracy uses completed projects only: accuracy_days is completion
minus the first target ever set (positive is late). The median is the headline
because one very late project distorts the mean.

Capacity per week: gross = active engineers (minus excluded); minus on-call
tax per on-call engineer-week, an over-WIP penalty per engineer at or past the
WIP threshold, and time off.
"""
from __future__ import annotations

import statistics
from datetime import date, timedelta
from typing import Any, Iterable

from ..collectors.tracker import derive_rag
from ..config.schema import CapacityScoring, Commitments

RAG_ORDER = {"red": 0, "amber": 1, "green": 2, "done": 3}
FLAG_ORDER = ("overdue", "start_now", "unassigned", "no_deadline", "no_estimate", "start_soon", "on_track")
SEVERITY = {"overdue": "red", "start_now": "red", "unassigned": "amber", "no_deadline": "amber",
            "no_estimate": "amber", "start_soon": "amber", "on_track": "green"}
STARTED = ("started", "completed")


def size_weeks(labels: Iterable[str], estimate: float | None, cfg: Commitments) -> tuple[str | None, float | None]:
    """(size, weeks). A size label wins over the numeric estimate."""
    table = cfg.estimate_to_weeks
    for label in labels or []:
        if label in table:
            return label, table[label]
    if estimate is not None:
        key = f"{estimate:g}"
        if key in table:
            return key, table[key]
    return None, None


def must_start_by(due: date | None, weeks: float | None, buffer_weeks: float) -> date | None:
    if due is None or weeks is None:
        return None
    return due - timedelta(days=round((weeks + buffer_weeks) * 7))


def commitment_flags(item: dict[str, Any], *, today: date, cfg: Commitments) -> dict[str, Any]:
    """Size, must-start-by and flags for one open commitment."""
    size, weeks = size_weeks(item.get("labels") or [], item.get("estimate"), cfg)
    due = item.get("due_date")
    msb = must_start_by(due, weeks, cfg.estimate_buffer_weeks)
    started = item.get("state_type") in STARTED
    flags = []
    if due is not None and due < today:
        flags.append("overdue")
    if msb is not None and msb <= today and not started:
        flags.append("start_now")
    if not item.get("assignee_id"):
        flags.append("unassigned")
    if due is None:
        flags.append("no_deadline")
    if weeks is None:
        flags.append("no_estimate")
    if msb is not None and not started and today < msb <= today + timedelta(days=round(cfg.warn_horizon_weeks * 7)):
        flags.append("start_soon")
    if not flags:
        flags.append("on_track")
    flags.sort(key=FLAG_ORDER.index)
    return {"size": size, "weeks": weeks, "must_start_by": msb,
            "days_until_due": None if due is None else (due - today).days,
            "flags": flags, "severity": SEVERITY[flags[0]]}


def is_commitment(labels: Iterable[str], cfg: Commitments) -> bool:
    names = {cfg.label, *cfg.legacy_labels} - {None}
    return bool(names & set(labels or []))


def group_rag(group_name: str, projects: list[dict[str, Any]]) -> dict[str, Any]:
    mine = [p for p in projects if p.get("group_name") == group_name and p.get("rag") != "done"]
    if not mine:
        return {"rag": "amber", "reason": "no active tracker project matched this group", "projects": []}
    worst = min(mine, key=lambda p: (RAG_ORDER.get(p["rag"], 1), p.get("target_date") or date.max))
    return {"rag": worst["rag"], "reason": f"{worst['name']}: {worst.get('rag_reason')}",
            "projects": [p["name"] for p in sorted(mine, key=lambda p: p["name"])]}


def project_rag(row: dict[str, Any], today: date, *, has_health: bool) -> dict[str, Any] | None:
    """{rag, reason, basis}: `derived` as of today, else `stored` from ingest, else None."""
    if row.get("status_type") is not None:
        rag, reason = derive_rag(status_type=row["status_type"], target_date=row.get("target_date"),
                                 progress=row.get("progress"), today=today, health=row.get("health"),
                                 health_updated_at=row.get("health_updated_at"), has_health=has_health)
        return {"rag": rag, "reason": reason, "basis": "derived"}
    if row.get("rag"):
        return {"rag": row["rag"], "reason": row.get("rag_reason"), "basis": "stored"}
    return None


def accuracy(projects: Iterable[dict[str, Any]]) -> dict[str, Any]:
    done = [p for p in projects if p.get("completed_at") is not None and p.get("accuracy_days") is not None]
    days = [p["accuracy_days"] for p in done]
    out: dict[str, Any] = {"n": len(days), "median_days_late": None, "mean_days_late": None,
                           "on_time_or_early": sum(d <= 0 for d in days), "late": sum(d > 0 for d in days),
                           "detail": sorted(({"project": p["name"], "lead": p.get("lead"),
                                              "first_target": p.get("first_target_date"),
                                              "completed": p["completed_at"], "days_late": p["accuracy_days"],
                                              "date_moves": p.get("target_date_moves")} for p in done),
                                            key=lambda r: (-r["days_late"], r["project"]))}
    if days:
        out["median_days_late"] = round(statistics.median(days), 1)
        out["mean_days_late"] = round(statistics.fmean(days), 1)
    return out


def landing(target: date | None, median_days_late: float | None) -> date | None:
    """Where a project lands if it slips like the median completed one."""
    if target is None or median_days_late is None:
        return None
    return target + timedelta(days=round(median_days_late))


def load_label(wip: int, limit: int) -> str:
    return "available" if wip < limit else "at_limit" if wip == limit else "over_limit"


def _fraction(values: list[float], week: int) -> float:
    return values[week] if week < len(values) else 0.0


def weekly_capacity(*, engineers: list[str], wip: dict[str, int], oncall_weeks: dict[str, list[int]],
                    time_off_weeks: dict[str, list[float]] | None = None, weeks: int,
                    cfg: CapacityScoring) -> list[dict[str, Any]]:
    """One row per week (0 = this week). oncall_weeks: member -> week indexes on call.
    time_off_weeks: member -> fraction of each week away (index aligned)."""
    time_off_weeks = time_off_weeks or {}
    active = [e for e in engineers if e not in cfg.excluded_members]
    over = [e for e in active if wip.get(e, 0) >= cfg.over_wip_threshold]
    rows = []
    for w in range(weeks):
        oncall = [e for e in active if w in oncall_weeks.get(e, [])]
        away = sum(_fraction(time_off_weeks.get(e) or [], w) for e in active)
        gross = float(len(active))
        tax = cfg.oncall_tax_weeks * len(oncall)
        penalty = cfg.over_wip_penalty_weeks * len(over)
        net = round(gross - tax - penalty - away, 2)
        rows.append({"week": w, "gross": gross, "oncall_tax": tax, "oncall": oncall, "over_wip": penalty,
                     "over_wip_members": over, "time_off": round(away, 2), "net": net,
                     "over_capacity": net <= 0})
    return rows
