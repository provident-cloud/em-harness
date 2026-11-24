"""DuckDB connection, schema migration and provenance helpers.

DuckDB allows one writer per file and a second writer fails at once rather than
waiting. Collectors keep the lock short (see collectors/base.py); `connect()`
retries with backoff to absorb the overlap that is left, for example a scheduled
collect landing on top of an interactive one.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from importlib import resources
from pathlib import Path
from typing import Any, Iterable

import duckdb

SCHEMA_VERSION = 3
ALL_UNITS = "*"
LOCK_BACKOFF_S = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0)

# Additive migrations: (table, column, type). schema.sql's CREATE TABLE IF NOT EXISTS
# never changes a table that already exists, so a column added after a store was
# created is listed here as well. Add only; never drop or retype.
MIGRATIONS: tuple[tuple[str, str, str], ...] = (
    # schema 2: review detail on change requests
    ("code_reviews", "requested_reviewer_ids", "VARCHAR[]"),
    ("code_reviews", "reviewed_by", "VARCHAR[]"),
    ("code_reviews", "reviewer_ids", "VARCHAR[]"),
    ("code_reviews", "first_review_at", "TIMESTAMPTZ"),
    ("code_merged", "reviewed_by", "VARCHAR[]"),
    ("code_merged", "reviewer_ids", "VARCHAR[]"),
    ("code_merged", "first_review_at", "TIMESTAMPTZ"),
    # schema 2: a tracker-neutral workflow category
    ("work_items", "state_category", "VARCHAR"),
    ("metric_points", "unit", "VARCHAR"),
)

CANONICAL_TABLES = (
    "work_items", "work_cycles", "projects", "project_milestones", "project_date_changes",
    "code_reviews", "code_merged", "pages", "oncall_shifts", "monitors", "slos",
    "metric_points", "chat_messages",
)

_sleep = time.sleep  # test seam


class StoreLocked(RuntimeError):
    pass


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_ts(value: str | None) -> datetime | None:
    """ISO-8601 (including a trailing 'Z') -> aware UTC datetime, or None."""
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _is_lock_error(exc: Exception) -> bool:
    return "could not set lock" in str(exc).lower()


def connect(path: Path, *, read_only: bool = False,
            backoff: Iterable[float] = LOCK_BACKOFF_S) -> duckdb.DuckDBPyConnection:
    """Open the store, retrying while another process holds the write lock."""
    backoff = tuple(backoff)
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    last: Exception | None = None
    for pause in (0.0, *backoff):
        if pause:
            _sleep(pause)
        try:
            return duckdb.connect(str(path), read_only=read_only)
        except Exception as e:  # duckdb raises IOException; the message is the stable part
            if not _is_lock_error(e):
                raise
            last = e
    raise StoreLocked(
        f"store stayed locked for {sum(backoff):.0f}s; another emh process is probably "
        f"collecting. Last error: {last}"
    )


def schema_sql() -> str:
    return (resources.files("em_harness") / "storage" / "schema.sql").read_text()


def migrate(conn: duckdb.DuckDBPyConnection) -> int:
    """Apply schema.sql and the additive migrations. Idempotent. Returns the version."""
    conn.execute(schema_sql())
    for table, column, coltype in MIGRATIONS:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {coltype}")
    current = conn.execute("SELECT max(version) FROM schema_meta").fetchone()[0]
    if current is None or current < SCHEMA_VERSION:
        conn.execute("INSERT INTO schema_meta VALUES (?, ?)", [SCHEMA_VERSION, utcnow()])
    return SCHEMA_VERSION


def schema_version(conn: duckdb.DuckDBPyConnection) -> int | None:
    try:
        return conn.execute("SELECT max(version) FROM schema_meta").fetchone()[0]
    except duckdb.CatalogException:
        return None


def table_columns(conn: duckdb.DuckDBPyConnection, table: str) -> list[str]:
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position",
        [table],
    ).fetchall()
    return [r[0] for r in rows]


def record_run(conn: duckdb.DuckDBPyConnection, *, run_id: str, source: str, unit: str, status: str,
               started_at: datetime, finished_at: datetime, rows: int,
               error: str | None = None, detail: str | None = None) -> None:
    conn.execute(
        "INSERT INTO ingest_runs (run_id, source, unit, status, started_at, finished_at, rows, error, detail) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [run_id, source, unit, status, started_at, finished_at, rows, error, detail],
    )


def get_cursor(conn: duckdb.DuckDBPyConnection, source: str, unit: str = ALL_UNITS) -> str | None:
    row = conn.execute(
        "SELECT value FROM ingest_cursors WHERE source = ? AND unit = ?", [source, unit]
    ).fetchone()
    return row[0] if row else None


def set_cursor(conn: duckdb.DuckDBPyConnection, source: str, unit: str, value: str) -> None:
    conn.execute("DELETE FROM ingest_cursors WHERE source = ? AND unit = ?", [source, unit])
    conn.execute("INSERT INTO ingest_cursors VALUES (?, ?, ?, ?)", [source, unit, value, utcnow()])


def latest_runs(conn: duckdb.DuckDBPyConnection) -> dict[str, dict[str, Any]]:
    cur = conn.execute("SELECT source, status, rows, error, finished_at, age_minutes FROM latest_runs")
    cols = [d[0] for d in cur.description]
    return {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
