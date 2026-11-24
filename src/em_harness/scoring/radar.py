"""Five-force scoring for radar items.

Each item is scored 0-3 on every configured force (strategic, risk, leverage,
decay, surprise by default): 0 none, 1 low, 2 medium, 3 high.

    score = sum(weight_f * force_f)

The tier is the first configured tier, in descending min_score order, whose
min_score the score reaches (act_now >= 10, strategic >= 6, maintain >= 3,
noted below that, by default). The dominant force is the largest weighted
contribution; ties go to the force listed first in config.

Some items arrive with fixed force vectors because the rule is mechanical
(an overdue delegation nobody touched, a commitment past its date). Those live
here too, so radar and any other consumer score them the same way.
"""
from __future__ import annotations

from typing import Any, Iterable

from ..config.schema import RadarScoring

FORCE_MAX = 3


class ForceError(ValueError):
    pass


def score(forces: dict[str, int], cfg: RadarScoring) -> dict[str, Any]:
    known = [f.key for f in cfg.forces]
    unknown = set(forces) - set(known)
    if unknown:
        raise ForceError(f"unknown force(s): {', '.join(sorted(unknown))} (known: {', '.join(known)})")
    vector = {}
    for k in known:
        v = forces.get(k, 0)
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= FORCE_MAX:
            raise ForceError(f"force {k} must be an integer 0-{FORCE_MAX}, got {v!r}")
        vector[k] = v
    weights = {f.key: f.weight for f in cfg.forces}
    contributions = {k: weights[k] * v for k, v in vector.items()}
    total = round(sum(contributions.values()), 2)
    tier = next((t for t in cfg.tiers if total >= t.min_score), cfg.tiers[-1])
    top = max(contributions.values()) if contributions else 0
    dominant = next((k for k in known if contributions[k] == top), None) if top > 0 else None
    return {"forces": vector, "score": total, "tier": tier.key, "tier_label": tier.label, "dominant": dominant}


def rank(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Highest score first; ties by the stated `ref` so output is stable."""
    return sorted(items, key=lambda i: (-i["score"], str(i.get("ref", ""))))


def by_tier(items: Iterable[dict[str, Any]], cfg: RadarScoring) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {t.key: [] for t in cfg.tiers}
    for i in rank(items):
        out[i["tier"]].append(i)
    return out


# --------------------------------------------------------------------------- fixed vectors


def delegation_forces(follow_up: str, days_left: int, activity: str) -> dict[str, int] | None:
    """Overdue and untouched is urgent; due now and untouched is strategic;
    due now with activity is low; later with activity is not an item."""
    moving = activity != "none"
    if follow_up == "overdue":
        return {"risk": 2, "decay": 2, "leverage": 1} if moving else {"risk": 3, "decay": 3, "leverage": 2, "strategic": 2}
    if follow_up == "due_soon":
        if days_left <= 0:
            return {"risk": 1, "decay": 1} if moving else {"risk": 2, "decay": 2, "leverage": 1, "strategic": 1}
        return None if moving else {"risk": 1, "decay": 2}
    return None


def commitment_forces(flags: list[str]) -> dict[str, int] | None:
    """Forces for a stakeholder commitment from its flags (scoring/capacity.py)."""
    if "overdue" in flags or "start_now" in flags:
        return {"strategic": 3, "risk": 3, "decay": 3, "leverage": 1}
    if "start_soon" in flags:
        return {"strategic": 3, "risk": 2, "decay": 2}
    if {"unassigned", "no_deadline", "no_estimate"} & set(flags):
        return {"strategic": 2, "risk": 2, "decay": 1}
    return None


def watch_forces(force: str, hint: int, cfg: RadarScoring) -> dict[str, int]:
    """Spread a watch-list score hint across forces: the named force first (2-3),
    the remainder over decay then risk then strategic, never past 3 each."""
    vector = {f.key: 0 for f in cfg.forces}
    if force not in vector:
        raise ForceError(f"unknown force {force!r}")
    left = max(0, int(hint))
    vector[force] = min(FORCE_MAX, max(2, left))
    left -= vector[force]
    for k in ("decay", "risk", "strategic", "leverage", "surprise"):
        if left <= 0:
            break
        if k in vector and k != force:
            add = min(FORCE_MAX - vector[k], left)
            vector[k] += add
            left -= add
    return {k: v for k, v in vector.items() if v}


def anomaly_forces(severity: float, threshold: float) -> dict[str, int]:
    """Surprise from how far past the anomaly threshold a value sits."""
    ratio = abs(severity) / threshold if threshold else 0
    surprise = 3 if ratio >= 2 else 2 if ratio >= 1.33 else 1
    return {"surprise": surprise, "risk": 1}
