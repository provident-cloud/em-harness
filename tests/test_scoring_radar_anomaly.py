import math
from datetime import datetime, timedelta, timezone

import pytest

from em_harness.config.schema import AnomalyKey, AnomalyScoring, Force, PriorityTier, RadarScoring
from em_harness.scoring import anomaly, radar

CFG = RadarScoring()


@pytest.mark.parametrize("forces, total, tier", [
    ({}, 0, "noted"),
    ({"risk": 1, "decay": 1}, 2, "noted"),
    ({"risk": 2, "decay": 1}, 3, "maintain"),
    ({"risk": 3, "decay": 2, "leverage": 1}, 6, "strategic"),
    ({"risk": 3, "decay": 3, "leverage": 2, "strategic": 2}, 10, "act_now"),
    ({k: 3 for k in ("strategic", "risk", "leverage", "decay", "surprise")}, 15, "act_now"),
])
def test_score_tiers_at_boundaries(forces, total, tier):
    out = radar.score(forces, CFG)
    assert out["score"] == total and out["tier"] == tier


def test_weights_and_dominant_tie_goes_to_config_order():
    cfg = RadarScoring(forces=[Force(key="strategic", weight=2.0), Force(key="risk"), Force(key="leverage"),
                               Force(key="decay"), Force(key="surprise")])
    out = radar.score({"strategic": 1, "risk": 2}, cfg)
    assert out["score"] == 4 and out["dominant"] == "strategic"  # 2.0 vs 2.0: first listed wins
    assert radar.score({}, cfg)["dominant"] is None


def test_force_validation():
    with pytest.raises(radar.ForceError, match="unknown force"):
        radar.score({"vibes": 1}, CFG)
    with pytest.raises(radar.ForceError, match="0-3"):
        radar.score({"risk": 4}, CFG)
    with pytest.raises(radar.ForceError, match="0-3"):
        radar.score({"risk": 1.5}, CFG)


def test_custom_tiers_lowest_tier_catches_all():
    cfg = RadarScoring(tiers=[PriorityTier(key="hot", label="Hot", min_score=5),
                              PriorityTier(key="warm", label="Warm", min_score=2)])
    assert radar.score({"risk": 1}, cfg)["tier"] == "warm"


def test_rank_is_stable_on_ties_and_by_tier():
    items = [{"ref": "b", "score": 6, "tier": "strategic"}, {"ref": "a", "score": 6, "tier": "strategic"},
             {"ref": "c", "score": 11, "tier": "act_now"}]
    assert [i["ref"] for i in radar.rank(items)] == ["c", "a", "b"]
    grouped = radar.by_tier(items, CFG)
    assert [i["ref"] for i in grouped["strategic"]] == ["a", "b"] and grouped["noted"] == []


def test_delegation_forces():
    assert radar.score(radar.delegation_forces("overdue", -2, "none"), CFG)["tier"] == "act_now"
    assert radar.score(radar.delegation_forces("due_soon", 0, "none"), CFG)["tier"] == "strategic"
    assert radar.score(radar.delegation_forces("due_soon", 0, "in_progress"), CFG)["tier"] == "noted"
    assert radar.delegation_forces("open", 5, "in_progress") is None
    assert radar.delegation_forces("due_soon", 1, "acknowledged") is None


def test_commitment_and_watch_and_anomaly_forces():
    assert radar.score(radar.commitment_forces(["overdue"]), CFG)["tier"] == "act_now"
    assert radar.score(radar.commitment_forces(["start_soon"]), CFG)["tier"] == "strategic"
    assert radar.commitment_forces(["on_track"]) is None
    w = radar.watch_forces("risk", 10, CFG)
    assert radar.score(w, CFG)["score"] == 10 and w["risk"] == 3
    assert radar.watch_forces("strategic", 1, CFG) == {"strategic": 2}
    with pytest.raises(radar.ForceError):
        radar.watch_forces("vibes", 3, CFG)
    assert radar.anomaly_forces(3.1, 1.5)["surprise"] == 3
    assert radar.anomaly_forces(1.6, 1.5)["surprise"] == 1


# --------------------------------------------------------------------------- anomaly


def test_baseline_methods():
    b = anomaly.baseline([2, 4, 4, 4, 5, 5, 7, 9], "mean_std", 4)
    assert b["center"] == 5.0 and b["spread"] == round(2.138089935299395, 4) and b["n"] == 8
    m = anomaly.baseline([1, 2, 3, 4, 100], "median_mad", 4)
    assert m["center"] == 3 and m["spread"] == round(1.4826 * 1, 4)
    assert anomaly.baseline([1, 2, 3], "mean_std", 4) is None
    assert anomaly.baseline([], "mean_std", 0) is None
    with pytest.raises(ValueError):
        anomaly.baseline([1, 2, 3, 4], "mode", 4)


def test_check_directions_and_flat_history():
    base = {"method": "mean_std", "center": 10.0, "spread": 2.0, "n": 6}
    hi = anomaly.check(14, base, threshold=1.5, key="pages_7d")
    assert hi["anomalous"] and hi["status"] == "high" and hi["deviation"] == 2.0
    assert "past the 1.5 threshold" in hi["explanation"]
    assert not anomaly.check(6, base, threshold=1.5, direction="up")["anomalous"]
    assert anomaly.check(6, base, threshold=1.5, direction="down")["status"] == "low"
    assert anomaly.check(12, base, threshold=1.5)["status"] == "normal"
    flat = {"method": "mean_std", "center": 0.0, "spread": 0.0, "n": 5}
    f = anomaly.check(1, flat, threshold=1.5)
    assert f["anomalous"] and f["deviation"] is None and "flat history" in f["explanation"]
    assert not anomaly.check(0, flat, threshold=1.5)["anomalous"]
    none = anomaly.check(5, None, threshold=1.5, key="k")
    assert none["status"] == "no_baseline" and not none["anomalous"]


def test_drift():
    assert anomaly.drift([5, 1, 2, 3, 4], 3)
    assert not anomaly.drift([1, 2, 2, 3], 3)
    assert not anomaly.drift([1, 2], 3)


def test_evaluate_excludes_current_value_and_uses_key_overrides():
    cfg = AnomalyScoring(window=4, min_samples=4, keys={"latency": AnomalyKey(direction="up", threshold=2.0)})
    series = [100, 9, 10, 11, 10, 30]  # window is the 4 before the last: 9, 10, 11, 10
    out = anomaly.evaluate("latency", series, cfg, unit="ms")
    assert out["baseline"]["n"] == 4 and out["anomalous"] and out["value"] == 30
    assert "ms" in out["explanation"]
    down = anomaly.evaluate("latency", [9, 10, 11, 10, 1], cfg)
    assert not down["anomalous"]  # only rises are watched for this key
    assert anomaly.evaluate("x", [], cfg)["status"] == "no_data"
    assert anomaly.evaluate("x", [1, 2], cfg)["status"] == "no_baseline"
    rows = anomaly.evaluate_all({"b": [1, 1, 1, 1, 1], "a": [2, 2, 2, 2, 9]}, cfg)
    assert [r["key"] for r in rows] == ["a", "b"] and rows[0]["anomalous"] and not rows[1]["anomalous"]


def test_weekly_counts():
    t0 = datetime(2026, 3, 2, tzinfo=timezone.utc)
    starts = [t0, t0 + timedelta(days=7), t0 + timedelta(days=14)]
    stamps = [t0 - timedelta(days=1), t0, t0 + timedelta(days=8), t0 + timedelta(days=30)]
    assert anomaly.weekly_counts(stamps, starts) == [1, 1, 1]
    assert math.isclose(sum(anomaly.weekly_counts([], starts)), 0)
