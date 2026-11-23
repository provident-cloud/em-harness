from datetime import date, datetime, timezone

import pytest

from em_harness.collectors import tracker as tk

TODAY = date(2026, 3, 10)


@pytest.mark.parametrize("stype,name,expected", [
    ("started", "In Progress", "in_progress"),
    ("started", "in review", "in_review"),
    ("unstarted", "Todo", "todo"),
    ("triage", "Triage", "triage"),
    ("completed", "Done", "done"),
    ("canceled", "Duplicate", "canceled"),
    (None, "Whatever", None),
])
def test_category(stype, name, expected):
    assert tk.category(stype, name, ["In Review"]) == expected


def test_priorities():
    assert [tk.priority_from_name(n) for n in ("Highest", "high", "Medium", "Lowest", "", None, "odd")] == [1, 2, 3, 4, 0, 0, 0]
    assert tk.priority_from_labels(["Bug", "P2", "priority: high"]) == 2
    assert tk.priority_from_labels(["sev-a"], {"SEV-A": 1}) == 1
    assert tk.priority_from_labels(["Bug"]) == 0


def test_category_from_labels_takes_furthest_along():
    m = {"status: in progress": "in_progress", "status: in review": "in_review"}
    assert tk.category_from_labels(["Status: In Progress", "status: in review"], m) == "in_review"
    assert tk.category_from_labels(["Bug"], m) is None


def test_health_names():
    assert [tk.health(v) for v in ("onTrack", "atRisk", "offTrack", "at risk", None)] == \
        ["on_track", "at_risk", "off_track", "at_risk", None]


def rag(**kw):
    base = dict(status_type="started", target_date=date(2026, 5, 1), progress=0.5, today=TODAY,
                health="on_track", health_updated_at=datetime(2026, 3, 8, tzinfo=timezone.utc))
    return tk.derive_rag(**{**base, **kw})


def test_derive_rag_rules():
    assert rag() == ("green", "50% with 52d to target")
    assert rag(status_type="completed")[0] == "done"
    assert rag(health="off_track")[0] == "red"
    assert rag(target_date=date(2026, 3, 1)) == ("red", "9d past target at 50%")
    assert rag(target_date=date(2026, 3, 1), progress=0.95)[0] == "amber"
    assert rag(health="at_risk")[0] == "amber"
    assert rag(target_date=date(2026, 3, 20), progress=0.5) == ("amber", "target in 10d at 50%")
    assert rag(target_date=None) == ("amber", "no target date set")
    assert rag(health=None) == ("amber", "no health ever reported")
    assert rag(health_updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc))[0] == "amber"
    # trackers without a health field are judged on dates and progress only
    assert rag(health=None, health_updated_at=None, has_health=False)[0] == "green"


def test_date_history_and_apply_dates():
    t = lambda d: datetime(2026, 1, d, tzinfo=timezone.utc)
    changes = [{"changed_at": t(20), "from_date": date(2026, 3, 1), "to_date": date(2026, 3, 15)},
               {"changed_at": t(5), "from_date": None, "to_date": date(2026, 3, 1)}]
    assert tk.date_history(changes, date(2026, 3, 15)) == (date(2026, 3, 1), 2)
    assert tk.date_history([], date(2026, 4, 1)) == (date(2026, 4, 1), 0)
    row = tk.apply_dates({"target_date": date(2026, 3, 15),
                          "completed_at": datetime(2026, 3, 20, tzinfo=timezone.utc)}, changes)
    assert (row["first_target_date"], row["slip_days"], row["accuracy_days"]) == (date(2026, 3, 1), 14, 19)


def test_group_meta(example_config):
    assert tk.group_meta("query engine migration", example_config.groups) == \
        {"group_name": "Query Engine Migration", "lead_secondary_id": "bob"}
    assert tk.group_meta("Unrelated", example_config.groups) == {"group_name": None, "lead_secondary_id": None}
    assert tk.group_meta(None, example_config.groups)["group_name"] is None
