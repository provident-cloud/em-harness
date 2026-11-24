from datetime import datetime, timedelta, timezone

import duckdb
import pytest

from em_harness import cli
from em_harness.storage import db, queries

T0 = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)


@pytest.fixture
def conn():
    c = duckdb.connect(":memory:")
    db.migrate(c)
    yield c
    c.close()


def _tables(c):
    return {r[0] for r in c.execute("SELECT table_name FROM information_schema.tables").fetchall()}


def test_schema_has_every_canonical_table(conn):
    assert set(db.CANONICAL_TABLES) | {"ingest_runs", "ingest_cursors", "schema_meta"} <= _tables(conn)


def test_every_canonical_table_has_source_and_ingested_at(conn):
    for t in db.CANONICAL_TABLES:
        cols = db.table_columns(conn, t)
        assert "source" in cols and "ingested_at" in cols, t


def test_migrate_is_idempotent(conn):
    before = {t: db.table_columns(conn, t) for t in _tables(conn)}
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert db.migrate(conn) == db.SCHEMA_VERSION
    assert {t: db.table_columns(conn, t) for t in _tables(conn)} == before
    assert conn.execute("SELECT count(*) FROM schema_meta").fetchone()[0] == 1


def test_additive_migration_reaches_existing_store(tmp_path, monkeypatch):
    path = tmp_path / "s.duckdb"
    c = db.connect(path)
    db.migrate(c)
    c.close()
    monkeypatch.setattr(db, "MIGRATIONS", (("work_items", "story_points", "DOUBLE"),))
    c = db.connect(path)
    db.migrate(c)
    db.migrate(c)
    assert "story_points" in db.table_columns(c, "work_items")
    c.close()


def test_connect_retries_lock_then_succeeds(tmp_path, monkeypatch):
    sleeps, attempts = [], []
    real = duckdb.connect

    def flaky(path, read_only=False):
        attempts.append(path)
        if len(attempts) < 3:
            raise duckdb.IOException("IO Error: Could not set lock on file")
        return real(path, read_only=read_only)

    monkeypatch.setattr(db.duckdb, "connect", flaky)
    monkeypatch.setattr(db, "_sleep", sleeps.append)
    db.connect(tmp_path / "s.duckdb").close()
    assert sleeps == list(db.LOCK_BACKOFF_S[:2])


def test_connect_gives_up_with_store_locked(tmp_path, monkeypatch):
    def locked(path, read_only=False):
        raise duckdb.IOException("Could not set lock on file")

    monkeypatch.setattr(db.duckdb, "connect", locked)
    monkeypatch.setattr(db, "_sleep", lambda s: None)
    with pytest.raises(db.StoreLocked, match="another emh process"):
        db.connect(tmp_path / "s.duckdb", backoff=(0.1, 0.1))


def test_connect_reraises_other_errors(tmp_path, monkeypatch):
    def broken(path, read_only=False):
        raise duckdb.IOException("disk on fire")

    monkeypatch.setattr(db.duckdb, "connect", broken)
    with pytest.raises(duckdb.IOException, match="disk on fire"):
        db.connect(tmp_path / "s.duckdb")


def test_cursors_are_per_source_and_unit(conn):
    assert db.get_cursor(conn, "src", "a") is None
    db.set_cursor(conn, "src", "a", "1")
    db.set_cursor(conn, "src", "a", "2")
    db.set_cursor(conn, "src", "b", "9")
    assert (db.get_cursor(conn, "src", "a"), db.get_cursor(conn, "src", "b")) == ("2", "9")
    assert conn.execute("SELECT count(*) FROM ingest_cursors").fetchone()[0] == 2


def test_latest_runs_takes_newest_overall_row(conn):
    for i, status in enumerate(["ok", "error"]):
        t = T0 + timedelta(hours=i)
        db.record_run(conn, run_id=str(i), source="src", unit="repo-a", status="ok",
                      started_at=t, finished_at=t, rows=1)
        db.record_run(conn, run_id=str(i), source="src", unit="*", status=status,
                      started_at=t, finished_at=t, rows=5)
    latest = db.latest_runs(conn)
    assert list(latest) == ["src"] and latest["src"]["status"] == "error"


def test_parse_ts():
    assert db.parse_ts("2026-01-05T12:00:00Z") == T0
    assert db.parse_ts(None) is None


@pytest.mark.parametrize("name", sorted(queries.QUERIES))
def test_canonical_queries_run_on_empty_store(conn, name):
    defaults = {"since": T0, "as_of": T0, "days": 3}
    params = {n: defaults.get(n, "x") for n in queries.QUERIES[name][1]}
    rows = queries.run(conn, name, **params)
    if name == "pages_summary_since":  # an aggregate: one row of zeros
        assert rows[0]["pages"] == 0
    else:
        assert rows == []


def test_query_reports_missing_params(conn):
    with pytest.raises(TypeError, match="needs since"):
        queries.run(conn, "pages_since")


def test_slos_current_uses_newest_observation(conn):
    for i, budget in enumerate([50.0, -3.0]):
        conn.execute("INSERT INTO slos (source, source_id, ts, name, budget_remaining_pct) VALUES (?,?,?,?,?)",
                     ["dd", "s1", T0 + timedelta(hours=i), "api", budget])
    assert [r["budget_remaining_pct"] for r in queries.run(conn, "slos_current")] == [-3.0]


def test_cli_db_init_and_migrate(tmp_path, capsys):
    home = tmp_path / "h"
    assert cli.main(["--home", str(home), "db", "init"]) == 1  # no home yet
    assert cli.main(["--home", str(home), "init"]) == 0
    assert cli.main(["--home", str(home), "db", "migrate"]) == 1  # no store yet
    assert cli.main(["--home", str(home), "db", "init"]) == 0
    assert cli.main(["--home", str(home), "db", "migrate"]) == 0
    assert f"schema {db.SCHEMA_VERSION}" in capsys.readouterr().out
