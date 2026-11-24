from datetime import date, datetime, timedelta, timezone

import pytest

from em_harness.config.schema import CapacityScoring, Commitments, FlowScoring
from em_harness.scoring import capacity as cap
from em_harness.scoring import flow

TODAY = date(2026, 3, 10)
COMMIT = Commitments(label="committed", legacy_labels=["promise"], estimate_buffer_weeks=1, warn_horizon_weeks=2,
                     estimate_to_weeks={"S": 1, "M": 2, "L": 3, "3": 2})


def test_size_weeks_label_wins_then_numeric():
    assert cap.size_weeks(["committed", "M"], 3, COMMIT) == ("M", 2)
    assert cap.size_weeks([], 3.0, COMMIT) == ("3", 2)
    assert cap.size_weeks([], 5, COMMIT) == (None, None)
    assert cap.size_weeks(None, None, COMMIT) == (None, None)


def test_must_start_by():
    assert cap.must_start_by(date(2026, 4, 10), 2, 1) == date(2026, 3, 20)
    assert cap.must_start_by(None, 2, 1) is None
    assert cap.must_start_by(date(2026, 4, 10), None, 1) is None


def _c(**kw):
    return {"labels": ["committed", "M"], "estimate": None, "state_type": "unstarted", "assignee_id": "alice",
            "due_date": date(2026, 4, 30), **kw}


@pytest.mark.parametrize("item, flags", [
    (_c(), ["on_track"]),
    (_c(due_date=date(2026, 3, 30)), ["start_now"]),                       # msb 9 Mar
    (_c(due_date=date(2026, 3, 30), state_type="started"), ["on_track"]),
    (_c(due_date=date(2026, 4, 10)), ["start_soon"]),                       # msb 20 Mar, inside 2 weeks
    (_c(due_date=date(2026, 3, 1), state_type="started"), ["overdue"]),
    (_c(due_date=None), ["no_deadline"]),
    (_c(labels=["committed"], assignee_id=None), ["unassigned", "no_estimate"]),
    (_c(due_date=date(2026, 3, 1), assignee_id=None), ["overdue", "start_now", "unassigned"]),
])
def test_commitment_flags(item, flags):
    out = cap.commitment_flags(item, today=TODAY, cfg=COMMIT)
    assert out["flags"] == flags
    assert out["severity"] == cap.SEVERITY[flags[0]]


def test_must_start_today_is_start_now():
    out = cap.commitment_flags(_c(due_date=date(2026, 4, 2)), today=date(2026, 3, 12), cfg=COMMIT)
    assert out["must_start_by"] == date(2026, 3, 12) and out["flags"] == ["start_now"]


def test_is_commitment():
    assert cap.is_commitment(["promise"], COMMIT) and not cap.is_commitment(["Bug"], COMMIT)
    assert not cap.is_commitment(["x"], Commitments())


def test_group_rag_worst_wins_and_unmatched_is_amber():
    projects = [
        {"name": "B", "group_name": "G", "rag": "green", "rag_reason": "ok", "target_date": date(2026, 5, 1)},
        {"name": "A", "group_name": "G", "rag": "red", "rag_reason": "late", "target_date": date(2026, 3, 1)},
        {"name": "C", "group_name": "G", "rag": "done", "rag_reason": "done"},
    ]
    out = cap.group_rag("G", projects)
    assert out == {"rag": "red", "reason": "A: late", "projects": ["A", "B"]}
    assert cap.group_rag("Other", projects)["rag"] == "amber"


def test_accuracy_median_mean_and_landing():
    ps = [{"name": n, "completed_at": TODAY, "accuracy_days": d} for n, d in (("a", -2), ("b", 0), ("c", 10), ("d", 40))]
    ps.append({"name": "open", "completed_at": None, "accuracy_days": None})
    out = cap.accuracy(ps)
    assert (out["n"], out["median_days_late"], out["mean_days_late"]) == (4, 5.0, 12.0)
    assert (out["on_time_or_early"], out["late"]) == (2, 2)
    assert [d["project"] for d in out["detail"]] == ["d", "c", "b", "a"]
    empty = cap.accuracy([])
    assert empty["median_days_late"] is None and empty["n"] == 0
    assert cap.landing(date(2026, 4, 1), 5.0) == date(2026, 4, 6)
    assert cap.landing(None, 5.0) is None and cap.landing(date(2026, 4, 1), None) is None


def test_weekly_capacity():
    cfg = CapacityScoring(excluded_members=["erin"])
    rows = cap.weekly_capacity(engineers=["alice", "bob", "carol", "erin"], wip={"alice": 4, "bob": 1},
                               oncall_weeks={"bob": [0]}, time_off_weeks={"carol": [0, 0.4]}, weeks=2, cfg=cfg)
    assert rows[0] == {"week": 0, "gross": 3.0, "oncall_tax": 0.5, "oncall": ["bob"], "over_wip": 1.0,
                       "over_wip_members": ["alice"], "time_off": 0, "net": 1.5, "over_capacity": False}
    assert rows[1]["net"] == 1.6 and rows[1]["oncall"] == []
    none = cap.weekly_capacity(engineers=[], wip={}, oncall_weeks={}, weeks=1, cfg=cfg)
    assert none[0]["over_capacity"] is True
    assert cap.load_label(2, 3) == "available" and cap.load_label(3, 3) == "at_limit" and cap.load_label(5, 3) == "over_limit"


# --------------------------------------------------------------------------- flow

AS_OF = datetime(2026, 3, 10, 12, tzinfo=timezone.utc)


def _i(key, state_type, **kw):
    d = lambda n: AS_OF - timedelta(days=n)  # noqa: E731
    base = {"key": key, "state_type": state_type, "labels": [], "assignee_id": "alice", "title": key,
            "created_at": d(kw.pop("age", 3)), "updated_at": d(kw.pop("idle", 0))}
    if "done" in kw:
        base["completed_at"] = d(kw.pop("done"))
        base["started_at"] = d(kw.pop("took") + (AS_OF - base["completed_at"]).days)
    return {**base, **kw}


def test_flow_empty_is_healthy():
    out = flow.health([], as_of=AS_OF, cfg=FlowScoring())
    assert out["status"] == "healthy" and out["flow"]["cycle_time_median_days"] is None
    assert out["queue"]["runway_weeks"] is None and out["flow"]["throughput_weekly"] == [0, 0, 0, 0]


def test_flow_watch_and_critical():
    items = [_i(f"ENG-{n}", "started") for n in range(4)]            # alice has 4 > 3
    items.append(_i("ENG-9", "started", assignee_id="bob", idle=8))   # stale
    items.append(_i("ENG-10", "completed", done=2, took=3))
    items.append(_i("ENG-11", "completed", done=9, took=9))
    items.append(_i("ENG-12", "backlog", age=40, idle=30, assignee_id=None))
    items.append(_i("ENG-13", "backlog", age=1, labels=["frontend"]))
    out = flow.health(items, as_of=AS_OF, cfg=FlowScoring(exclude_labels=["frontend"]))
    f = out["flow"]
    assert out["status"] == "watch"
    assert f["wip_per_person"] == {"alice": 4, "bob": 1} and f["over_limit_people"] == ["alice"]
    assert f["stale_wip"][0]["key"] == "ENG-9" and f["stale_wip"][0]["stale_days"] == 8
    assert f["cycle_time_median_days"] == 6.0 and f["throughput_weekly"] == [1, 1, 0, 0]
    assert f["throughput_avg"] == 0.5
    q = out["queue"]
    assert q["total_backlog"] == 1 and q["stale_count"] == 1 and q["unassigned_count"] == 1
    assert q["age_distribution"] == {"0-7d": 0, "7-14d": 0, "14-28d": 0, "28-56d": 1, "56d+": 0}
    assert q["runway_weeks"] == 2.0 and out["lane_items"] == 1
    slow = items + [_i("ENG-20", "completed", done=1, took=30), _i("ENG-21", "completed", done=1, took=30)]
    assert flow.health(slow, as_of=AS_OF, cfg=FlowScoring())["status"] == "critical"


def test_flow_boundaries():
    exactly = [_i("ENG-1", "started", idle=7)]
    assert flow.health(exactly, as_of=AS_OF, cfg=FlowScoring())["flow"]["stale_wip_count"] == 1
    three = [_i(f"ENG-{n}", "started") for n in range(3)]
    assert flow.health(three, as_of=AS_OF, cfg=FlowScoring())["status"] == "healthy"


def test_project_rag_recomputes_then_falls_back_to_stored():
    from datetime import date as _d

    from em_harness.scoring.capacity import project_rag
    row = {"status_type": "started", "target_date": _d(2026, 3, 1), "progress": 0.2, "rag": "green",
           "rag_reason": "stale"}
    assert project_rag(row, _d(2026, 3, 10), has_health=False) == {
        "rag": "red", "reason": "9d past target at 20%", "basis": "derived"}
    assert project_rag({**row, "status_type": None}, _d(2026, 3, 10), has_health=False) == {
        "rag": "green", "reason": "stale", "basis": "stored"}
    assert project_rag({"status_type": None, "rag": None}, _d(2026, 3, 10), has_health=True) is None
