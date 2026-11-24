import json
from datetime import date, datetime, timedelta, timezone

import duckdb
import pytest

from em_harness import beliefs, cli
from em_harness.storage import db

T0 = datetime(2026, 3, 2, 9, tzinfo=timezone.utc)


@pytest.fixture
def conn():
    c = duckdb.connect(":memory:")
    db.migrate(c)
    yield c
    c.close()


def roster(raw):
    return {"alice": "alice", "@bob.brown": "bob"}.get(raw)


def test_add_assigns_prefixed_ids_and_defaults(conn):
    a = beliefs.add(conn, "risk", {"title": "Cache warmup may not finish before launch"}, now=T0)
    b = beliefs.add(conn, "risk", {"title": "Second", "severity": "high"}, now=T0)
    assert (a["id"], b["id"]) == ("risk-1", "risk-2")
    assert a["status"] == "open" and a["severity"] == "medium" and a["source"] == "manual"
    assert a["created_at"] == T0


def test_add_validates_fields(conn):
    with pytest.raises(beliefs.BeliefError, match="needs title"):
        beliefs.add(conn, "risk", {}, now=T0)
    with pytest.raises(beliefs.BeliefError, match="severity"):
        beliefs.add(conn, "risk", {"title": "x", "severity": "huge"}, now=T0)
    with pytest.raises(beliefs.BeliefError, match="no field"):
        beliefs.add(conn, "risk", {"title": "x", "colour": "red"}, now=T0)
    with pytest.raises(beliefs.BeliefError, match="between 0 and 1"):
        beliefs.add(conn, "prediction", {"statement": "x", "probability": 1.5}, now=T0)
    with pytest.raises(beliefs.BeliefError, match="unknown belief type"):
        beliefs.add(conn, "hunch", {}, now=T0)
    with pytest.raises(beliefs.BeliefError, match="source"):
        beliefs.add(conn, "risk", {"title": "x"}, source="", now=T0)


def test_member_fields_resolve_through_roster(conn):
    row = beliefs.add(conn, "commitment", {"title": "Ship export", "owner_id": "@bob.brown",
                                           "due_date": "2026-03-20"}, now=T0, resolve_member=roster)
    assert row["owner_id"] == "bob" and row["due_date"] == date(2026, 3, 20)
    with pytest.raises(beliefs.BeliefError, match="not on the roster"):
        beliefs.add(conn, "risk", {"title": "x", "owner_id": "stranger"}, now=T0, resolve_member=roster)


def test_list_excludes_expired_and_closed_by_default(conn):
    beliefs.add(conn, "risk", {"title": "expires soon"}, now=T0, expires_at=T0 + timedelta(days=1))
    beliefs.add(conn, "risk", {"title": "open"}, now=T0)
    closed = beliefs.add(conn, "risk", {"title": "closed"}, now=T0)
    beliefs.resolve(conn, closed["id"], "mitigated", now=T0)
    later = T0 + timedelta(days=2)
    assert [r["title"] for r in beliefs.list_(conn, "risk", as_of=later)] == ["open"]
    everything = beliefs.list_(conn, "risk", as_of=later, include_expired=True)
    assert {r["title"]: r["live"] for r in everything} == {"expires soon": False, "open": True, "closed": False}
    assert [r["title"] for r in beliefs.list_(conn, "risk", as_of=later, status="mitigated")] == ["closed"]


def test_review_and_overdue_flags(conn):
    beliefs.add(conn, "commitment", {"title": "late", "due_date": "2026-03-01"}, now=T0, review_by="2026-03-02")
    beliefs.add(conn, "prediction", {"statement": "on time", "probability": 0.7, "resolve_by": "2026-04-01"}, now=T0)
    rows = {r["type"]: r for r in beliefs.list_(conn, as_of=T0)}
    assert rows["commitment"]["needs_review"] and rows["commitment"]["overdue"]
    assert not rows["prediction"]["needs_review"] and not rows["prediction"]["overdue"]


def test_resolve_rules(conn):
    p = beliefs.add(conn, "prediction", {"statement": "x", "probability": 0.8}, now=T0)
    with pytest.raises(beliefs.BeliefError, match="--outcome"):
        beliefs.resolve(conn, p["id"], "resolved")
    with pytest.raises(beliefs.BeliefError, match="resolves as"):
        beliefs.resolve(conn, p["id"], "kept", outcome=True)
    row = beliefs.resolve(conn, p["id"], "resolved", outcome=False, now=T0)
    assert row["outcome"] is False and row["status"] == "resolved"
    with pytest.raises(beliefs.BeliefError, match="already"):
        beliefs.resolve(conn, p["id"], "resolved", outcome=True)
    r = beliefs.add(conn, "risk", {"title": "x"}, now=T0)
    with pytest.raises(beliefs.BeliefError, match="predictions only"):
        beliefs.resolve(conn, r["id"], "closed", outcome=True)
    with pytest.raises(beliefs.BeliefError, match="not a belief id"):
        beliefs.get(conn, "nope-1")


def test_expire_sweep_and_explicit(conn):
    a = beliefs.add(conn, "team_state", {"aspect": "time_off", "value": "out", "member_id": "alice"},
                    now=T0, expires_at=T0 + timedelta(days=5))
    b = beliefs.add(conn, "risk", {"title": "keep"}, now=T0)
    assert beliefs.expire(conn, as_of=T0 + timedelta(days=1)) == []
    assert beliefs.expire(conn, as_of=T0 + timedelta(days=5)) == [a["id"]]
    assert beliefs.get(conn, a["id"])["status"] == "expired"
    assert beliefs.expire(conn, [b["id"]], as_of=T0) == [b["id"]]
    with pytest.raises(beliefs.BeliefError, match="not open"):
        beliefs.expire(conn, [b["id"]])


def test_new_baseline_or_state_supersedes_previous(conn):
    old = beliefs.add(conn, "baseline", {"key": "pages_per_week", "center": 3, "spread": 1}, now=T0)
    new = beliefs.add(conn, "baseline", {"key": "pages_per_week", "center": 4, "spread": 1}, now=T0)
    other = beliefs.add(conn, "baseline", {"key": "api_p95_ms", "center": 200}, now=T0)
    assert beliefs.get(conn, old["id"])["status"] == "superseded"
    assert {r["id"] for r in beliefs.list_(conn, "baseline", as_of=T0)} == {new["id"], other["id"]}
    s1 = beliefs.add(conn, "team_state", {"aspect": "focus", "value": "a", "member_id": "alice"}, now=T0)
    beliefs.add(conn, "team_state", {"aspect": "focus", "value": "team-wide"}, now=T0)
    s3 = beliefs.add(conn, "team_state", {"aspect": "focus", "value": "b", "member_id": "alice"}, now=T0)
    live = beliefs.list_(conn, "team_state", as_of=T0)
    assert {r["value"] for r in live} == {"team-wide", "b"}
    assert beliefs.get(conn, s1["id"])["resolution"] == f"superseded by {s3['id']}"


def test_calibration_empty_and_bins():
    assert beliefs.calibration([])["brier"] is None
    preds = [
        {"status": "resolved", "probability": 0.9, "outcome": True},
        {"status": "resolved", "probability": 0.9, "outcome": False},
        {"status": "resolved", "probability": 0.1, "outcome": False},
        {"status": "resolved", "probability": 1.0, "outcome": True},
        {"status": "open", "probability": 0.5, "outcome": None},
    ]
    s = beliefs.calibration(preds)
    assert s["resolved"] == 4
    assert s["brier"] == round((0.01 + 0.81 + 0.01 + 0.0) / 4, 4)
    assert s["hit_rate"] == 0.5 and s["overconfidence"] == round(0.725 - 0.5, 4)
    top = s["bins"][-1]
    assert top["range"] == [0.8, 1.0] and top["n"] == 3  # 1.0 lands in the last bin
    assert s["bins"][0] == {"range": [0.0, 0.2], "n": 1, "mean_probability": 0.1, "observed_rate": 0.0}


def test_cli_round_trip(example_home, capsys):
    base = ["--home", str(example_home), "belief"]
    assert cli.main(base + ["add", "risk", "--title", "Vendor API deprecation", "--severity", "high",
                            "--owner", "@bob.brown", "--expires", "30d"]) == 0
    assert cli.main(base + ["add", "prediction", "--statement", "Export ships this cycle",
                            "--probability", "0.7"]) == 0
    assert cli.main(base + ["add", "risk", "--title", "x", "--owner", "nobody"]) == 1
    capsys.readouterr()
    assert cli.main(base + ["list", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {r["id"] for r in rows} == {"risk-1", "pred-1"}
    assert next(r for r in rows if r["id"] == "risk-1")["owner_id"] == "bob"
    assert cli.main(base + ["resolve", "pred-1", "resolved", "--outcome", "true"]) == 0
    assert cli.main(base + ["resolve", "pred-1", "resolved", "--outcome", "true"]) == 1
    capsys.readouterr()
    assert cli.main(base + ["calibration", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["resolved"] == 1
    assert cli.main(base + ["expire", "risk-1"]) == 0
    assert cli.main(base + ["list"]) == 0
    assert "no beliefs" in capsys.readouterr().out
