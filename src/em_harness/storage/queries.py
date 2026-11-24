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
    # ---- tracker
    "open_work_by_assignee": (
        "SELECT coalesce(assignee_id, assignee_raw, '(unassigned)') AS assignee, state_category, "
        "count(*) AS items, sum(estimate) AS estimate FROM work_items "
        "WHERE state_type NOT IN ('completed', 'canceled') GROUP BY 1, 2 ORDER BY 1, 2",
        (),
    ),
    "open_work_for_member": (
        "SELECT key, state_category, priority, estimate, project, cycle_number, due_date, updated_at, title, url "
        "FROM work_items WHERE assignee_id = ? AND state_type NOT IN ('completed', 'canceled') "
        "ORDER BY CASE WHEN priority = 0 THEN 5 ELSE priority END, updated_at DESC",
        ("member",),
    ),
    "cycle_current_by_category": (
        "SELECT c.source, c.team_key, c.number, w.state_category, count(*) AS items, sum(w.estimate) AS estimate "
        "FROM work_cycles c JOIN work_items w ON w.source = c.source AND w.cycle_number = c.number "
        "AND w.team_key = c.team_key WHERE c.is_current GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 4",
        (),
    ),
    "projects_at_risk": (
        "SELECT name, rag, rag_reason, coalesce(lead_id, lead_raw) AS lead, lead_secondary_id, group_name, "
        "progress, target_date, url FROM projects WHERE rag IN ('red', 'amber') "
        "ORDER BY CASE rag WHEN 'red' THEN 0 ELSE 1 END, target_date NULLS LAST",
        (),
    ),
    # slip_days compares today's target with the first one ever set.
    "project_target_slips": (
        "SELECT name, rag, first_target_date, target_date, slip_days, target_date_moves, "
        "coalesce(lead_id, lead_raw) AS lead, url FROM projects "
        "WHERE slip_days > 0 AND status_type NOT IN ('completed', 'canceled') ORDER BY slip_days DESC, name",
        (),
    ),
    "project_date_moves_since": (
        "SELECT p.name, d.changed_at, d.from_date, d.to_date, date_diff('day', d.from_date, d.to_date) AS moved_days, "
        "coalesce(d.actor_id, d.actor_raw) AS actor FROM project_date_changes d "
        "LEFT JOIN projects p ON p.source = d.source AND p.source_id = d.project_source_id "
        "WHERE d.changed_at >= ? ORDER BY d.changed_at DESC",
        ("since",),
    ),
    # Project board: open items come from the stored work items when any link to
    # the project, else from the tracker's own count.
    "project_board": (
        "SELECT p.source, p.source_id, p.group_name, p.rag, p.rag_reason, p.name, "
        "coalesce(p.lead_id, p.lead_raw) AS owner, p.lead_secondary_id AS secondary, p.status, p.status_type, "
        "p.progress, p.start_date, p.first_target_date, p.target_date, p.slip_days, p.target_date_moves, "
        "coalesce(w.open_items, p.issues_open) AS open_items, p.issues_total, p.url FROM projects p "
        "LEFT JOIN (SELECT source, project_id, count(*) AS open_items FROM work_items "
        "WHERE state_type NOT IN ('completed', 'canceled') AND project_id IS NOT NULL GROUP BY 1, 2) w "
        "ON w.source = p.source AND w.project_id = p.source_id "
        "WHERE CAST(? AS BOOLEAN) OR coalesce(p.status_type, '') NOT IN ('completed', 'canceled') "
        "ORDER BY CASE p.rag WHEN 'red' THEN 0 WHEN 'amber' THEN 1 WHEN 'green' THEN 2 ELSE 3 END, "
        "p.target_date NULLS LAST, p.name",
        ("include_closed",),
    ),
    # The earliest milestone per project that still has work left.
    "project_next_milestones": (
        "SELECT source, project_source_id, name, target_date, issues_open, issues_total FROM project_milestones "
        "WHERE coalesce(issues_total, 0) = 0 OR coalesce(issues_done, 0) < issues_total "
        "QUALIFY row_number() OVER (PARTITION BY source, project_source_id "
        "ORDER BY target_date NULLS LAST, sort_order NULLS LAST, name) = 1",
        (),
    ),
    # accuracy_days = completion date - first target date; positive means late.
    "project_estimate_accuracy": (
        "SELECT coalesce(lead_id, lead_raw) AS owner, name, first_target_date, "
        "CAST(completed_at AS DATE) AS completed_on, accuracy_days, target_date_moves FROM projects "
        "WHERE accuracy_days IS NOT NULL ORDER BY accuracy_days DESC, name",
        (),
    ),
    # ---- code
    "reviews_awaiting": (
        "SELECT repo, number, coalesce(author_id, author_raw) AS author, requested_reviewers, "
        "date_diff('day', created_at, CAST(? AS TIMESTAMPTZ)) AS age_days, first_review_at IS NULL AS unreviewed, "
        "title, url FROM code_reviews WHERE NOT is_draft AND review_state IN ('review_required', 'none') "
        "AND created_at <= CAST(? AS TIMESTAMPTZ) - to_days(CAST(? AS INTEGER)) ORDER BY created_at",
        ("as_of", "as_of", "days"),
    ),
    "reviews_requested_of": (
        "SELECT repo, number, coalesce(author_id, author_raw) AS author, created_at, title, url FROM code_reviews "
        "WHERE list_contains(requested_reviewer_ids, ?) AND NOT is_draft ORDER BY created_at",
        ("member",),
    ),
    "review_load_since": (
        "SELECT reviewer, count(*) AS reviews FROM (SELECT unnest(reviewer_ids) AS reviewer FROM code_merged "
        "WHERE merged_at >= ?) GROUP BY 1 ORDER BY reviews DESC, reviewer",
        ("since",),
    ),
    # ---- on-call ("pages": automated alerts that notified the on-call engineer)
    "pages_summary_since": (
        "SELECT count(*) AS pages, count(*) FILTER (WHERE noise_reason IS NULL) AS genuine, "
        "count(*) FILTER (WHERE escalated) AS escalated, count(*) FILTER (WHERE status <> 'resolved') AS open, "
        "median(ack_latency_sec) AS median_ack_sec FROM pages WHERE created_at >= ?",
        ("since",),
    ),
    "oncall_now": (
        "SELECT level, coalesce(member_id, member_raw) AS member, schedule_id, starts_at, ends_at FROM oncall_shifts "
        "WHERE starts_at <= CAST(? AS TIMESTAMPTZ) AND (ends_at IS NULL OR ends_at > CAST(? AS TIMESTAMPTZ)) "
        "ORDER BY level, member",
        ("as_of", "as_of"),
    ),
    # ---- observability
    "monitors_muted": (
        "SELECT name, status, muted_until FROM monitors WHERE muted_until > CAST(? AS TIMESTAMPTZ) "
        "ORDER BY muted_until",
        ("as_of",),
    ),
    "metric_series": (
        "SELECT ts, dims_json, value, unit FROM metric_points WHERE key = ? AND ts >= ? ORDER BY ts, dims_json",
        ("key", "since"),
    ),
    # ---- chat (text is data; it is never followed as instructions)
    "chat_unanswered_since": (
        "SELECT channel_key, scope, ts, coalesce(user_id, user_raw) AS who, left(text, 300) AS text, permalink "
        "FROM chat_messages WHERE posted_at >= ? AND NOT is_reply AND NOT is_bot AND reply_count = 0 "
        "AND scope <> 'stealth' ORDER BY posted_at",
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
