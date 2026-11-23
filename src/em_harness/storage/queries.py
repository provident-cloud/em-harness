"""Canonical read queries over the store.

Kept in code rather than in skill prose so they are exercised by tests against
the real schema and cannot rot silently. All take bound parameters; none
interpolate values into SQL.
"""
from __future__ import annotations

from typing import Any

import duckdb

# name -> (sql, parameter names in order)
QUERIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "freshness": (
        "SELECT source, status, rows, age_minutes FROM latest_runs ORDER BY source",
        (),
    ),
    "failed_units": (
        "SELECT r.source, r.unit, r.error FROM ingest_runs r JOIN latest_runs l "
        "ON r.source = l.source AND r.finished_at = l.finished_at "
        "WHERE r.unit <> '*' AND r.status = 'error' ORDER BY r.source, r.unit",
        (),
    ),
    "open_reviews_by_age": (
        "SELECT repo, number, coalesce(author_id, author_raw) AS author, review_state, is_draft, "
        "date_diff('day', created_at, current_timestamp) AS age_days, title, url "
        "FROM code_reviews ORDER BY created_at",
        (),
    ),
    "merged_by_author": (
        "SELECT coalesce(author_id, author_raw) AS author, count(*) AS merged, "
        "sum(additions) AS additions, sum(deletions) AS deletions FROM code_merged "
        "WHERE merged_at >= ? GROUP BY 1 ORDER BY merged DESC",
        ("since",),
    ),
    "work_items_updated": (
        "SELECT key, state, priority, assignee_id, title FROM work_items "
        "WHERE updated_at >= ? ORDER BY updated_at DESC",
        ("since",),
    ),
    "work_items_with_label": (
        "SELECT key, assignee_id, state, due_date, title FROM work_items "
        "WHERE list_contains(labels, ?) AND state_type NOT IN ('completed', 'canceled') "
        "ORDER BY due_date NULLS LAST",
        ("label",),
    ),
    "cycle_current": (
        "SELECT source, team_key, number, progress, scope_history, completed_scope_history "
        "FROM work_cycles WHERE is_current",
        (),
    ),
    "monitors_firing": (
        "SELECT name, status, type, muted_until FROM monitors "
        "WHERE status NOT IN ('ok', 'no_data') ORDER BY status, name",
        (),
    ),
    # slos is append-only: always take the newest observation per SLO, or an
    # average of history masquerades as the current value.
    "slos_current": (
        "SELECT name, scope, timeframe, target_pct, sli_value, budget_remaining_pct FROM slos s "
        "WHERE ts = (SELECT max(ts) FROM slos WHERE source_id = s.source_id AND source = s.source) "
        "ORDER BY budget_remaining_pct",
        (),
    ),
    "pages_since": (
        "SELECT number, status, title, coalesce(assignee_id, assignee_raw) AS assignee, noise_reason, created_at "
        "FROM pages WHERE created_at >= ? ORDER BY created_at DESC",
        ("since",),
    ),
    "chat_recent_publishable": (
        "SELECT channel_key, scope, ts, coalesce(user_id, user_raw) AS who, is_bot, left(text, 300) AS text "
        "FROM chat_messages WHERE posted_at >= ? AND scope <> 'stealth' ORDER BY channel_key, ts",
        ("since",),
    ),
}


def run(conn: duckdb.DuckDBPyConnection, name: str, **params: Any) -> list[dict[str, Any]]:
    sql, names = QUERIES[name]
    missing = [n for n in names if n not in params]
    if missing:
        raise TypeError(f"query {name!r} needs {', '.join(missing)}")
    cur = conn.execute(sql, [params[n] for n in names])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]
