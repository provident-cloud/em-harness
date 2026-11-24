"""Watch list, gardener run log and radar run log."""
import io
import json
from contextlib import redirect_stdout
from datetime import date, datetime, timedelta, timezone

import pytest

import context_seed as seed
from em_harness import bookkeeping as bk
from em_harness import cli
from em_harness.storage import db

NOW = datetime(2026, 3, 11, 15, 0, tzinfo=timezone.utc)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "s.duckdb")
    db.migrate(c)
    yield c
    c.close()


def _item(conn, key, category, title="Something"):
    conn.execute("INSERT INTO work_items (source, source_id, key, title, state, state_category, updated_at) "
                 "VALUES ('t', ?, ?, ?, ?, ?, ?)", [key.lower(), key, title, category.title(), category, NOW])


def test_manual_entry_stays_manual_when_auto_readds(conn):
    bk.watch_add(conn, "ENG-1", now=NOW, added_by="manual", reason="asked to watch")
    row = bk.watch_add(conn, "ENG-1", now=NOW + timedelta(hours=1), added_by="auto", reason="production_break",
                       score_hint=10)
    assert row["added_by"] == "manual" and row["score_hint"] == 10 and not row["created"]
    assert row["added_at"] == NOW


def test_auto_removal_refuses_manual_entries(conn):
    bk.watch_add(conn, "ENG-1", now=NOW)
    with pytest.raises(bk.BookkeepingError, match="by hand"):
        bk.watch_remove(conn, "ENG-1", by="auto")
    bk.watch_remove(conn, "ENG-1")
    assert bk.watch_get(conn, "ENG-1") is None
    with pytest.raises(bk.BookkeepingError):
        bk.watch_remove(conn, "ENG-1")


def test_prune_drops_closed_auto_entries_only(conn):
    for key, cat in (("ENG-1", "done"), ("ENG-2", "done"), ("ENG-3", "in_progress")):
        _item(conn, key, cat)
    bk.watch_add(conn, "ENG-1", now=NOW, added_by="auto")
    bk.watch_add(conn, "ENG-2", now=NOW, added_by="manual")
    bk.watch_add(conn, "ENG-3", now=NOW, added_by="auto")
    dry = bk.watch_prune(conn, dry_run=True)
    assert dry["removed"] == ["ENG-1"] and bk.watch_get(conn, "ENG-1") is not None
    out = bk.watch_prune(conn)
    assert out == {"removed": ["ENG-1"], "kept_manual_closed": ["ENG-2"], "active": 1, "checked": 3,
                   "dry_run": False}
    assert [r["key"] for r in bk.watch_list(conn)] == ["ENG-2", "ENG-3"]
    assert bk.watch_list(conn)[0]["title"] == "Something"


def test_run_log_last_and_validation(conn):
    assert bk.run_last(conn) is None
    bk.run_record(conn, mode="triage", now=NOW - timedelta(days=1), processed=4)
    second = bk.run_record(conn, mode="triage", now=NOW, dry_run=True, deferred=["ENG-9"])
    bk.run_record(conn, mode="health", now=NOW + timedelta(hours=1))
    assert bk.run_last(conn)["id"] == second["id"]
    assert bk.run_last(conn, include_dry_run=False)["processed"] == 4
    assert bk.run_last(conn, as_of=NOW - timedelta(hours=1))["processed"] == 4
    assert bk.last_runs(conn)["health"] is not None
    with pytest.raises(bk.BookkeepingError):
        bk.run_record(conn, mode="nope", now=NOW)
    again = bk.run_record(conn, mode="triage", now=NOW)
    assert again["id"] == second["id"] + "-2"


def test_radar_runs_first_and_last(conn):
    items = [{"kind": "review", "ref": "api#1", "title": "x", "tier": "act_now", "score": 10, "why": "dropped"}]
    bk.radar_record(conn, mode="scan", items=items, now=NOW - timedelta(hours=5), local_date=date(2026, 3, 11))
    bk.radar_record(conn, mode="scan", items=[], now=NOW - timedelta(hours=1), local_date=date(2026, 3, 11))
    first = bk.radar_first(conn, mode="scan", local_date=date(2026, 3, 11), as_of=NOW)
    assert first["items"] == [{k: items[0][k] for k in ("kind", "ref", "title", "tier", "score")}]
    assert bk.radar_last(conn, as_of=NOW)["items"] == []
    with pytest.raises(bk.BookkeepingError):
        bk.radar_record(conn, mode="standup", items=[], now=NOW, local_date=date(2026, 3, 11))


def _run(home, *args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(["--home", str(home), *args])
    return rc, buf.getvalue()


@pytest.fixture
def seeded(tmp_path):
    with redirect_stdout(io.StringIO()):
        return seed.build(tmp_path)


def test_score_auto_adds_to_watch_list(seeded):
    rc, out = _run(seeded.root, "backlog", "score", "ENG-112", "--impact", "3", "--urgency", "5", "--alignment", "1",
                   "--effort", "2", "--json", "--as-of", seed.AS_OF.isoformat())
    assert rc == 0 and json.loads(out)["watch"]["reason"] == "production_break"
    rc, out = _run(seeded.root, "backlog", "watch", "list", "--json")
    rows = json.loads(out)
    assert [(r["key"], r["added_by"], r["score_hint"]) for r in rows] == [("ENG-112", "auto", 10)]


def test_backlog_cli_run_and_item(seeded):
    assert _run(seeded.root, "backlog", "run", "last")[1].startswith("no triage run")
    rc, _ = _run(seeded.root, "backlog", "run", "record", "--processed", "0", "--as-of", seed.AS_OF.isoformat())
    assert rc == 0
    rc, out = _run(seeded.root, "backlog", "run", "last", "--json")
    assert json.loads(out)["processed"] == 0
    rc, out = _run(seeded.root, "backlog", "item", "ENG-106", "--json")
    doc = json.loads(out)
    assert rc == 0 and doc["item"]["key"] == "ENG-106" and doc["score"] is None and doc["agent_ready"] is False
    assert _run(seeded.root, "backlog", "item", "ENG-999")[0] == 1
    assert _run(seeded.root, "backlog", "watch", "remove", "ENG-999")[0] == 1


def test_radar_check_reports_new_items_since_scan(seeded):
    scan_at = (seed.AS_OF - timedelta(minutes=30)).isoformat()
    assert _run(seeded.root, "radar", "record", "--as-of", scan_at)[0] == 0
    rc, out = _run(seeded.root, "context", "radar", "--mode", "check", "--format", "json",
                   "--as-of", seed.AS_OF.isoformat())
    doc = json.loads(out)
    assert rc == 0 and doc["changes"]["new"] == [] and doc["changes"]["gone"] == []
    _run(seeded.root, "backlog", "watch", "add", "ENG-108", "--hint", "12", "--force", "risk")
    doc = json.loads(_run(seeded.root, "context", "radar", "--mode", "check", "--format", "json",
                          "--as-of", seed.AS_OF.isoformat())[1])
    assert [(i["ref"], i["tier"]) for i in doc["changes"]["entered_top"]] == [("ENG-108", "act_now")]
    rc, out = _run(seeded.root, "radar", "runs", "--json")
    assert [r["mode"] for r in json.loads(out)] == ["scan"]


def test_radar_check_without_scan_says_so(seeded):
    doc = json.loads(_run(seeded.root, "context", "radar", "--mode", "check", "--format", "json",
                          "--as-of", seed.AS_OF.isoformat())[1])
    assert doc["changes"]["available"] is False and doc["baseline_scan"] is None
    assert doc["staleness"]["gardener"]["last_triage_run"] is None


def test_radar_scan_orchestrates_triage_when_gardener_is_stale(seeded):
    doc = json.loads(_run(seeded.root, "context", "radar", "--format", "json", "--as-of", seed.AS_OF.isoformat())[1])
    assert doc["orchestration"]["run_triage"] is True
    assert doc["orchestration"]["model_tier"] in ("light", "standard")
    assert _run(seeded.root, "context", "radar", "--mode", "bogus")[0] == 1
