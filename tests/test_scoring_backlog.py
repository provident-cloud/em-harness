from datetime import date, datetime, timezone

import pytest

from em_harness.config.schema import BacklogScoring, DecayStep, Lane, StakeholderTier, Stakeholders, Triage
from em_harness.scoring import backlog as bl

TODAY = date(2026, 3, 10)
CFG = BacklogScoring(decay=[DecayStep(max_days=14, multiplier=1.0), DecayStep(max_days=28, multiplier=0.9),
                            DecayStep(max_days=56, multiplier=0.7), DecayStep(max_days=84, multiplier=0.5)])
LABELS = {"needs_info": "needs-info"}
TRIAGE = Triage()


def test_formula_is_pinned():
    out = bl.priority(impact=5, urgency=4, alignment=2, effort=3, age_days=0,
                      cfg=BacklogScoring(weights={"impact": 1, "urgency": 1, "alignment": 1, "effort_divisor": 1}))
    assert out["score"] == 13.33 and not out["flagged_for_review"]


def test_weights_apply_per_factor_and_default_alignment_weight():
    out = bl.priority(impact=5, urgency=4, alignment=2, effort=3, age_days=0, cfg=CFG)
    assert out["score"] == round(5 * 4 * (2 * 0.8) / 3, 2)


@pytest.mark.parametrize("age, mult, flagged", [(0, 1.0, False), (13, 1.0, False), (14, 0.9, False),
                                                (55, 0.7, False), (56, 0.5, False), (83, 0.5, False),
                                                (84, 0.5, True), (400, 0.5, True)])
def test_decay_steps(age, mult, flagged):
    assert bl.decay(age, CFG, 84) == (mult, flagged)


def test_no_decay_steps_means_no_decay():
    assert bl.decay(500, BacklogScoring(), 84) == (1.0, True)


def test_agent_ready_lowers_effort_with_floor_and_override_wins():
    a = bl.priority(impact=3, urgency=3, alignment=1, effort=1, age_days=0, cfg=CFG, agent_ready=True)
    assert a["breakdown"]["effort"] == 1
    b = bl.priority(impact=3, urgency=3, alignment=1, effort=3, age_days=0, cfg=CFG, agent_ready=True)
    assert b["breakdown"]["effort"] == 2
    o = bl.priority(impact=3, urgency=3, alignment=1, effort=3, age_days=0, cfg=CFG, override=1.5)
    assert o["score"] == 1.5 and o["overridden"] and o["computed"] == 2.4  # alignment weight 0.8


@pytest.mark.parametrize("field, value", [("impact", 0), ("impact", 6), ("urgency", None), ("alignment", 4),
                                          ("effort", True)])
def test_factor_ranges(field, value):
    kw = dict(impact=3, urgency=3, alignment=2, effort=2, age_days=0, cfg=CFG)
    kw[field] = value
    with pytest.raises(bl.ScoreError, match=field):
        bl.priority(**kw)
    with pytest.raises(bl.ScoreError, match="negative"):
        bl.priority(**{**kw, field: 3 if field != "alignment" else 2, "age_days": -1})


def test_stakeholder_match_and_impact():
    sh = Stakeholders(tiers=[StakeholderTier(name="t2", impact=3, members=["Hooli"]),
                             StakeholderTier(name="t1", impact=5, members=["Globex"])])
    assert bl.stakeholder_match("Export broken for hooli and Globex", sh)["name"] == "Globex"
    assert bl.stakeholder_match("Globexian rename", sh) is None
    m = bl.stakeholder_match("hooli asks", sh)
    assert (m["tier"], m["tier_rank"]) == ("t2", 2)
    assert bl.impact(tier_impact=3, blast_radius="all") == 5
    assert bl.impact(tier_impact=None, default_impact=1) == 1
    assert bl.impact(tier_impact=3, revenue_or_data_loss=True) == 5
    with pytest.raises(bl.ScoreError):
        bl.impact(tier_impact=1, blast_radius="planet")


def test_watch_reason_strongest_wins():
    assert bl.watch_reason(score=9, impact=5, urgency=5, classification="bug", tier_rank=1, threshold=5) == \
        {"reason": "production_break", "force": "risk", "score_hint": 10}
    assert bl.watch_reason(score=6, impact=3, urgency=3, classification="bug", tier_rank=1, threshold=5)["score_hint"] == 8
    assert bl.watch_reason(score=4, impact=3, urgency=3, classification="bug", tier_rank=1, threshold=5) is None
    assert bl.watch_reason(score=4, impact=5, urgency=4, classification="feature", tier_rank=None,
                           threshold=5)["reason"] == "revenue"


def test_completeness_outcomes():
    all5 = dict.fromkeys(bl.DIMENSIONS, True)
    assert bl.completeness(all5, "bug", TRIAGE)["outcome"] == "ready"
    near = {**all5, "reproduction": False}
    assert bl.completeness(near, "bug", TRIAGE) == {"outcome": "partial", "missing_required": ["reproduction"],
                                                    "passed_count": 4, "recommended_missing": []}
    assert bl.completeness(near, "feature", TRIAGE)["outcome"] == "ready"
    feat = bl.completeness(near, "feature", TRIAGE)
    assert feat["recommended_missing"] == ["reproduction"]
    assert bl.completeness({"problem": True}, "tech_debt", TRIAGE)["outcome"] == "fail"
    assert bl.completeness({}, "operational", TRIAGE)["missing_required"] == ["problem", "end_state", "context"]
    with pytest.raises(bl.ScoreError, match="unknown dimension"):
        bl.completeness({"vibes": True}, "bug", TRIAGE)
    with pytest.raises(bl.ScoreError, match="no required dimensions"):
        bl.completeness({}, "epic", TRIAGE)


def _item(**kw):
    base = {"labels": [], "state_type": "triage", "assignee_id": None,
            "created_at": datetime(2026, 3, 1, tzinfo=timezone.utc), "updated_at": datetime(2026, 3, 1, tzinfo=timezone.utc)}
    return {**base, **kw}


def test_route_lane_and_escalation():
    lane = Lane(name="frontend", match_label="frontend", escalate_after_days=7, escalate_to="carol")
    r = bl.route(_item(labels=["frontend"]), today=TODAY, triage=TRIAGE, labels=LABELS, lanes=[lane])
    assert r["route"] == "lane:frontend" and r["escalate_to"] == "carol"
    r = bl.route(_item(labels=["frontend"], assignee_id="bob"), today=TODAY, triage=TRIAGE, labels=LABELS, lanes=[lane])
    assert "escalate_to" not in r


@pytest.mark.parametrize("flagged, active, expected", [
    (date(2026, 3, 9), False, "needs_info"), (date(2026, 3, 3), False, "nudge"),
    (date(2026, 2, 24), False, "auto_close_candidate"), (date(2026, 2, 1), True, "hold")])
def test_route_needs_info_lifecycle(flagged, active, expected):
    r = bl.route(_item(labels=["needs-info"]), today=TODAY, triage=TRIAGE, labels=LABELS,
                 flagged_on=flagged, active_discussion=active)
    assert r["route"] == expected
    if expected == "auto_close_candidate":
        assert r["requires"] == ["comments_read_live", "human_approval"]


def test_route_stale_backlog_and_completeness():
    old = _item(state_type="backlog", created_at=date(2025, 11, 1), updated_at=date(2026, 1, 1))
    assert bl.route(old, today=TODAY, triage=TRIAGE, labels=LABELS)["route"] == "auto_close_candidate"
    touched = {**old, "updated_at": date(2026, 3, 1)}
    assert bl.route(touched, today=TODAY, triage=TRIAGE, labels=LABELS)["route"] == "ready"
    assert bl.route(_item(), today=TODAY, triage=TRIAGE, labels=LABELS)["route"] == "needs_review"
    assert bl.route(_item(), today=TODAY, triage=TRIAGE, labels=LABELS, completeness_outcome="partial")["route"] == "needs_info"
    assert bl.route(_item(), today=TODAY, triage=TRIAGE, labels=LABELS, completeness_outcome="ready")["route"] == "ready"
    assert bl.route(_item(state_type="started"), today=TODAY, triage=TRIAGE, labels=LABELS)["route"] == "no_action"


def test_plan_big_rock_fill_quick_wins_and_ties():
    cands = [
        {"key": "ENG-1", "score": 9.0, "effort": 4},   # 7.5d big rock
        {"key": "ENG-2", "score": 8.0, "effort": 3},   # 4d
        {"key": "ENG-3", "score": 8.0, "effort": 3},   # tie broken by key
        {"key": "ENG-4", "score": 7.0, "effort": 5},   # 15d, will not fit
        {"key": "ENG-5", "score": 2.0, "effort": 1},   # quick win
        {"key": "ENG-6", "score": 1.0, "effort": None},
    ]
    out = bl.plan(cands, capacity_weeks=4, cfg=CFG, buffer_pct=0.2, big_rock_share=0.5)
    assert out["capacity"]["available_days"] == 16.0
    assert out["big_rock"]["key"] == "ENG-1"
    assert [c["key"] for c in out["recommended"]] == ["ENG-2", "ENG-3"]   # 7.5 + 4 + 4 = 15.5
    assert [c["key"] for c in out["quick_wins"]] == ["ENG-5"]               # + 0.5 fills it exactly
    assert [(c["key"], c["reason"]) for c in out["deprioritized"]] == [
        ("ENG-4", "over capacity"), ("ENG-6", "no effort estimate")]
    assert out["capacity"]["unallocated_days"] == 0
    assert "effort_days" not in cands[0]


def test_plan_empty_and_zero_capacity():
    out = bl.plan([], capacity_weeks=0, cfg=CFG, buffer_pct=0.2, big_rock_share=0.5)
    assert out["big_rock"] is None and out["capacity"]["available_days"] == 0
    out = bl.plan([{"key": "ENG-1", "score": 1, "effort": 2}], capacity_weeks=1, cfg=CFG, buffer_pct=0.2,
                  big_rock_share=0.5, oncall_tax_weeks=1)
    assert out["deprioritized"][0]["reason"] == "over capacity"
