import json
from datetime import date, datetime, timedelta, timezone

import duckdb
import pytest

from em_harness import cli
from em_harness.notes import delegations as dl
from em_harness.storage import db

T0 = datetime(2026, 3, 4, 15, 0, tzinfo=timezone.utc)  # Wednesday
ROSTER = {"alice": "alice", "@bob.brown": "bob", "bob": "bob", "dana": "dana"}


@pytest.fixture
def conn():
    c = duckdb.connect(":memory:")
    db.migrate(c)
    yield c
    c.close()


def _add(conn, who="alice", **kw):
    kw.setdefault("now", T0)
    return dl.add(conn, assignee=who, action=kw.pop("action", "Draft the rollout plan"),
                  resolve=ROSTER.get, **kw)


def test_add_defaults_and_validation(conn):
    d = _add(conn, who="@bob.brown")
    assert d["id"].startswith("d-") and len(d["id"]) == 6
    assert d["assignee_id"] == "bob" and d["assignee_raw"] == "@bob.brown"
    assert d["due_date"] == date(2026, 3, 6)  # two business days
    assert _add(conn, due="next monday")["due_date"] == date(2026, 3, 9)
    with pytest.raises(dl.DelegationError, match="not on the roster"):
        _add(conn, who="zed")
    with pytest.raises(dl.DelegationError, match="needs an action"):
        _add(conn, action=" ")
    with pytest.raises(ValueError, match="cannot read"):
        _add(conn, due="whenever")


def test_ids_stay_unique(conn):
    ids = {_add(conn, action="same")["id"] for _ in range(5)}
    assert len(ids) == 5


def test_follow_up_status_buckets():
    today = date(2026, 3, 4)
    assert dl.follow_up_status(date(2026, 3, 3), today, 1) == ("overdue", -1)
    assert dl.follow_up_status(today, today, 0) == ("due_soon", 0)
    assert dl.follow_up_status(date(2026, 3, 5), today, 1) == ("due_soon", 1)
    assert dl.follow_up_status(date(2026, 3, 5), today, 0) == ("open", 1)


def test_due_orders_overdue_first(conn):
    later = _add(conn, due="2026-03-20")
    over = _add(conn, due="2026-03-02")
    soon = _add(conn, due="2026-03-04")
    rows = dl.due(conn, today=date(2026, 3, 4), due_soon_days=1, with_activity=False)
    assert [(r["id"], r["follow_up"]) for r in rows] == [
        (over["id"], "overdue"), (soon["id"], "due_soon"), (later["id"], "open")]


def test_close_delivered_on_time_and_late(conn):
    d = _add(conn, due="2026-03-05")
    on = dl.close(conn, d["id"], now=datetime(2026, 3, 5, 23, 0, tzinfo=timezone.utc))
    assert on["on_time"] is True and on["days_late"] == 0.0 and on["response_hours"] == 32.0
    d2 = _add(conn, due="2026-03-05")
    late = dl.close(conn, d2["id"], now=datetime(2026, 3, 7, 12, 0, tzinfo=timezone.utc))
    assert late["on_time"] is False and late["days_late"] == 1.5
    d3 = _add(conn, due="2026-03-05")
    dropped = dl.close(conn, d3["id"], now=T0, outcome="dropped")
    assert dropped["response_hours"] is None and dropped["on_time"] is None
    with pytest.raises(dl.DelegationError, match="already closed"):
        dl.close(conn, d3["id"], now=T0)
    with pytest.raises(dl.DelegationError, match="outcome"):
        dl.close(conn, _add(conn)["id"], now=T0, outcome="vanished")


def test_due_instant_is_end_of_local_day(conn):
    d = _add(conn, due="2026-03-05", tz="America/Chicago")
    # 02:00 UTC on the 6th is still the evening of the 5th in Chicago.
    row = dl.close(conn, d["id"], now=datetime(2026, 3, 6, 2, 0, tzinfo=timezone.utc), tz="America/Chicago")
    assert row["on_time"] is True


def test_responsiveness_uses_total_denominator(conn):
    a = _add(conn, due="2026-03-05")
    dl.close(conn, a["id"], now=T0 + timedelta(hours=10))
    b = _add(conn, due="2026-03-05")
    dl.close(conn, b["id"], now=T0, outcome="returned")
    c = _add(conn, who="bob")
    dl.close(conn, c["id"], now=T0, outcome="dropped")
    m = _add(conn, who="dana")
    dl.close(conn, m["id"], now=T0 + timedelta(hours=1))
    stats = dl.responsiveness(conn, exclude={"dana"})
    assert set(stats) == {"alice", "bob"}
    assert stats["alice"]["on_time_pct"] == 0.5 and stats["alice"]["avg_response_hours"] == 10.0
    assert stats["alice"]["flags"] == []
    assert stats["bob"]["avg_response_hours"] is None and stats["bob"]["on_time_pct"] == 0.0
    assert stats["bob"]["flags"] == ["on time 0% < 50%"]


def _insert(conn, table, **row):
    conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})", list(row.values()))


def test_activity_from_store(conn):
    d = _add(conn, issue="ENG-7")
    assert dl.activity(conn, d)["level"] == "none"
    _insert(conn, "chat_messages", source="slack", channel_key="team", user_id="alice", text="looking at ENG-7 now",
            posted_at=T0 + timedelta(hours=1), is_reply=False, is_bot=False)
    assert dl.activity(conn, d) == {"level": "acknowledged", "evidence": ["chat in team"]}
    _insert(conn, "code_reviews", source="github", repo="api", number=12, title="ENG-7: rollout flag",
            author_id="alice", updated_at=T0 + timedelta(hours=2), is_draft=False)
    assert dl.activity(conn, d)["level"] == "in_progress"
    _insert(conn, "work_items", source="linear", key="ENG-7", state="In Review", state_category="in_review",
            updated_at=T0 + timedelta(hours=3))
    act = dl.activity(conn, d)
    assert act["level"] == "completed" and act["evidence"][0] == "ENG-7 is In Review"
    # Someone else's change request naming the item does not count.
    d2 = _add(conn, who="bob", issue="ENG-7")
    assert dl.activity(conn, d2)["level"] == "completed"  # the item itself is in review
    d3 = _add(conn, who="bob", issue="ENG-8")
    assert dl.activity(conn, d3)["level"] == "none"


def test_cli_round_trip(example_home, capsys):
    base = ["--home", str(example_home), "delegate"]
    assert cli.main(base + ["add", "@bob.brown", "Write", "the", "runbook", "--due", "friday",
                            "--as-of", "2026-03-04T15:00:00Z", "--json"]) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["due_date"] == "2026-03-06"
    assert cli.main(base + ["add", "nobody", "x"]) == 1
    assert cli.main(base + ["due", "--json", "--as-of", "2026-03-09T15:00:00Z"]) == 0
    [row] = json.loads(capsys.readouterr().out)
    assert row["follow_up"] == "overdue" and row["days_left"] == -3
    assert cli.main(base + ["close", d["id"], "--as-of", "2026-03-09T15:00:00Z"]) == 0
    assert "late" in capsys.readouterr().out
    assert cli.main(base + ["stats", "--json", "--as-of", "2026-03-09T16:00:00Z"]) == 0
    assert json.loads(capsys.readouterr().out)["bob"]["late_count"] == 1
    assert cli.main(base + ["list"]) == 0
    assert "no delegations" in capsys.readouterr().out
