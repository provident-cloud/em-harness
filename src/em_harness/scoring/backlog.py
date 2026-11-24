"""Backlog scoring, completeness and triage routing.

Priority score:

    score = (impact * w_impact) * (urgency * w_urgency) * (alignment * w_alignment)
            / (effort * w_effort_divisor) * decay

    impact     1-5   max(stakeholder tier impact, blast radius) + revenue bonus, capped at 5
    urgency    1-5   5 broken in production, 4 external deadline, 3 dated stakeholder ask,
                     2 general request, 1 nice to have
    alignment  1-3   3 maps to a current goal, 2 enables goal work, 1 unaligned
    effort     1-5   1 under a day ... 5 over two weeks; an agent-ready item gets
                     `agent_ready_effort_delta` (floor 1)
    decay            multiplier from `scoring.backlog.decay` by age: the first step whose
                     max_days exceeds the age; past the last step, the last multiplier and
                     the item is flagged for an auto-close review

The factor values are judgments a skill makes from the item's text; this module
only does the arithmetic, so the same inputs always give the same score.

Routing never closes anything. It proposes: `ready`, `needs_info`, `nudge`,
`auto_close_candidate` (always marked as requiring the comments to be read live
and a human to approve), `hold`, a routed lane, or `needs_review` when nobody has
judged completeness yet.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Iterable

from ..config.schema import BacklogScoring, Lane, Stakeholders, Triage

DIMENSIONS = ("problem", "impact", "end_state", "context", "reproduction")
BLAST_RADIUS = {"all": 5, "subset": 3, "single": 1}
URGENCY = {"production": 5, "external_deadline": 4, "dated_request": 3, "request": 2, "nice_to_have": 1}
WATCH_HINTS = (("production_break", "risk", 10), ("top_tier_bug", "risk", 8), ("revenue", "strategic", 7))


class ScoreError(ValueError):
    pass


def _check(name: str, value: Any, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
        raise ScoreError(f"{name} must be {lo}-{hi}, got {value!r}")
    return value


# --------------------------------------------------------------------------- stakeholders


def stakeholder_match(text: str, stakeholders: Stakeholders) -> dict[str, Any] | None:
    """The highest-impact stakeholder named (whole word, any case) in `text`."""
    best = None
    for rank, tier in enumerate(sorted(stakeholders.tiers, key=lambda t: -t.impact), start=1):
        for name in tier.members:
            if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text or "", re.IGNORECASE):
                cand = {"name": name, "tier": tier.name, "tier_rank": rank, "impact": tier.impact}
                if best is None or cand["impact"] > best["impact"]:
                    best = cand
                break
    return best


def impact(*, tier_impact: float | None, blast_radius: str | None = None, revenue_or_data_loss: bool = False,
           default_impact: float = 1.0, bonus: int = 2) -> int:
    if blast_radius is not None and blast_radius not in BLAST_RADIUS:
        raise ScoreError(f"blast_radius must be one of {', '.join(BLAST_RADIUS)}")
    base = max(tier_impact if tier_impact is not None else default_impact,
               BLAST_RADIUS.get(blast_radius or "single", 1))
    return int(min(5, round(base) + (bonus if revenue_or_data_loss else 0)))


# --------------------------------------------------------------------------- score


def decay(age_days: int, cfg: BacklogScoring, review_after_days: int) -> tuple[float, bool]:
    """(multiplier, flagged_for_review)."""
    mult = 1.0
    for step in cfg.decay:
        if age_days < step.max_days:
            mult = step.multiplier
            break
    else:
        if cfg.decay:
            mult = cfg.decay[-1].multiplier
    return mult, age_days >= review_after_days


def priority(*, impact: int, urgency: int, alignment: int, effort: int, age_days: int, cfg: BacklogScoring,
             review_after_days: int = 84, agent_ready: bool = False,
             override: float | None = None) -> dict[str, Any]:
    _check("impact", impact, 1, 5)
    _check("urgency", urgency, 1, 5)
    _check("alignment", alignment, 1, 3)
    _check("effort", effort, 1, 5)
    if age_days < 0:
        raise ScoreError("age_days cannot be negative")
    w = {"impact": 1.0, "urgency": 1.0, "alignment": 1.0, "effort_divisor": 1.0, **cfg.weights}
    eff = max(1, effort + cfg.agent_ready_effort_delta) if agent_ready else effort
    mult, flagged = decay(age_days, cfg, review_after_days)
    computed = (impact * w["impact"]) * (urgency * w["urgency"]) * (alignment * w["alignment"]) \
        / (eff * w["effort_divisor"]) * mult
    return {
        "score": round(override if override is not None else computed, 2),
        "computed": round(computed, 2),
        "overridden": override is not None,
        "breakdown": {"impact": impact, "urgency": urgency, "alignment": alignment, "effort": eff,
                      "decay": mult},
        "flagged_for_review": flagged,
    }


def watch_reason(*, score: float, impact: int, urgency: int, classification: str | None,
                 tier_rank: int | None, threshold: float) -> dict[str, Any] | None:
    """Why an item belongs on the radar watch list, with the force and score hint
    radar starts from; the strongest reason wins."""
    hits = set()
    if urgency == 5:
        hits.add("production_break")
    if classification == "bug" and tier_rank == 1 and score >= threshold:
        hits.add("top_tier_bug")
    if impact == 5 and urgency >= 4:
        hits.add("revenue")
    for reason, force, hint in WATCH_HINTS:
        if reason in hits:
            return {"reason": reason, "force": force, "score_hint": hint}
    return None


# --------------------------------------------------------------------------- completeness


def completeness(passed: dict[str, bool], classification: str, triage: Triage) -> dict[str, Any]:
    """`ready` when every required dimension passes; `partial` (a targeted ask)
    when at least `partial_pass_min` dimensions pass; else `fail`. Dimensions are
    judged over the description and the whole comment thread."""
    unknown = set(passed) - set(DIMENSIONS)
    if unknown:
        raise ScoreError(f"unknown dimension(s): {', '.join(sorted(unknown))}")
    if classification not in triage.required_dimensions:
        raise ScoreError(f"no required dimensions for class {classification!r} "
                         f"(known: {', '.join(triage.required_dimensions)})")
    required = triage.required_dimensions[classification]
    missing = [d for d in required if not passed.get(d, False)]
    count = sum(bool(passed.get(d)) for d in DIMENSIONS)
    outcome = "ready" if not missing else ("partial" if count >= triage.partial_pass_min else "fail")
    return {"outcome": outcome, "missing_required": missing, "passed_count": count,
            "recommended_missing": [d for d in DIMENSIONS if d not in required and not passed.get(d, False)]}


# --------------------------------------------------------------------------- routing


@dataclass
class Route:
    route: str
    reasons: list[str]
    lane: str | None = None
    escalate_to: str | None = None
    requires: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"route": self.route, "reasons": self.reasons}
        if self.lane:
            out["lane"] = self.lane
        if self.escalate_to:
            out["escalate_to"] = self.escalate_to
        if self.requires:
            out["requires"] = list(self.requires)
        return out


def _days(a: date | None, b: date) -> int | None:
    return None if a is None else (b - a).days


def route(item: dict[str, Any], *, today: date, triage: Triage, labels: dict[str, str], lanes: Iterable[Lane] = (),
          completeness_outcome: str | None = None, flagged_on: date | None = None,
          active_discussion: bool = False) -> dict[str, Any]:
    """Propose what to do with one tracker item. `item` needs labels, state_type,
    assignee_id, created_at and updated_at (dates or datetimes)."""
    item_labels = set(item.get("labels") or [])
    created = _as_date(item.get("created_at"))
    updated = _as_date(item.get("updated_at")) or created
    age = _days(created, today) or 0
    for lane in lanes:
        if lane.match_label in item_labels:
            r = Route(f"lane:{lane.name}", [f"labelled {lane.match_label}"], lane=lane.name)
            if not item.get("assignee_id") and lane.escalate_after_days is not None and age > lane.escalate_after_days:
                r.reasons.append(f"unassigned for {age}d (> {lane.escalate_after_days}d)")
                r.escalate_to = lane.escalate_to
            return r.as_dict()
    needs_info = labels.get("needs_info")
    if needs_info and needs_info in item_labels:
        since = _days(flagged_on or updated, today) or 0
        if active_discussion:
            return Route("hold", [f"needs info for {since}d but the thread is active"]).as_dict()
        if since >= triage.needs_info_auto_close_days:
            return Route("auto_close_candidate",
                         [f"needs info for {since}d (>= {triage.needs_info_auto_close_days}d)"],
                         requires=("comments_read_live", "human_approval")).as_dict()
        if since >= triage.needs_info_followup_days:
            return Route("nudge", [f"needs info for {since}d (>= {triage.needs_info_followup_days}d)"]).as_dict()
        return Route("needs_info", [f"needs info for {since}d"]).as_dict()
    if item.get("state_type") == "backlog" and not item.get("assignee_id") \
            and age >= triage.auto_close_review_threshold_days \
            and (_days(updated, today) or 0) >= triage.stale_threshold_days:
        return Route("auto_close_candidate",
                     [f"in backlog {age}d, unassigned, untouched {_days(updated, today)}d"],
                     requires=("comments_read_live", "human_approval")).as_dict()
    if completeness_outcome == "ready":
        return Route("ready", ["every required dimension present"]).as_dict()
    if completeness_outcome in ("partial", "fail"):
        return Route("needs_info", [f"completeness {completeness_outcome}"]).as_dict()
    if item.get("state_type") == "triage":
        return Route("needs_review", ["completeness not judged yet"]).as_dict()
    return Route("ready" if item.get("state_type") in ("backlog", "unstarted") else "no_action",
                 [f"state {item.get('state_type')}"]).as_dict()


def _as_date(v: Any) -> date | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        # The store hands back aware datetimes in the machine's zone; normalize so
        # day counts do not depend on where the code runs.
        return (v.astimezone(timezone.utc) if v.tzinfo else v).date()
    return v


# --------------------------------------------------------------------------- plan


def plan(candidates: list[dict[str, Any]], *, capacity_weeks: float, cfg: BacklogScoring, buffer_pct: float,
         big_rock_share: float, oncall_tax_weeks: float = 0.0, carry_weeks: float = 0.0) -> dict[str, Any]:
    """Pick next-cycle work by score within capacity. Candidates need key, score,
    effort (1-5). A week is five working days. Never mutates the tracker."""
    days_per_effort = {int(k): v for k, v in cfg.effort_days.items()}
    gross = capacity_weeks
    after_tax = max(0.0, gross - oncall_tax_weeks - carry_weeks)
    buffer = round(after_tax * buffer_pct, 2)
    available_days = round((after_tax - buffer) * 5, 2)
    pool = [{**c, "effort_days": days_per_effort.get(int(c["effort"])) if c.get("effort") else None}
            for c in sorted(candidates, key=lambda c: (-c["score"], c["key"]))]
    selected: dict[str, list] = {"big_rock": None, "recommended": [], "quick_wins": [], "deprioritized": []}
    used = 0.0
    big = next((c for c in pool if (c["effort_days"] or 0) >= 5 and c["effort_days"] <= available_days * big_rock_share),
               None)
    if big:
        selected["big_rock"] = big
        used += big["effort_days"]
    for c in pool:
        if c is big:
            continue
        if c["effort_days"] is None:
            selected["deprioritized"].append({**c, "reason": "no effort estimate"})
        elif c["effort"] == 1:
            continue  # quick wins fill the gaps last
        elif used + c["effort_days"] <= available_days:
            selected["recommended"].append(c)
            used += c["effort_days"]
        else:
            selected["deprioritized"].append({**c, "reason": "over capacity"})
    for c in pool:
        if c["effort_days"] is not None and c["effort"] == 1:
            if used + c["effort_days"] <= available_days:
                selected["quick_wins"].append(c)
                used += c["effort_days"]
            else:
                selected["deprioritized"].append({**c, "reason": "over capacity"})
    selected["deprioritized"].sort(key=lambda c: (-c["score"], c["key"]))
    return {
        "capacity": {"gross_weeks": gross, "oncall_tax_weeks": oncall_tax_weeks, "carry_weeks": carry_weeks,
                     "buffer_weeks": buffer, "available_days": available_days, "committed_days": round(used, 2),
                     "unallocated_days": round(available_days - used, 2)},
        **selected,
    }
