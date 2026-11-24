"""What skills remember between runs: the watch list, gardener runs and radar runs.

These rows describe the harness's own work, not the team's, so they live in
their own tables and never leave the store.

watch_list    items radar keeps scoring until they close. `auto` entries come
              from a watch rule when an item is scored and are pruned once the
              item is done or canceled; `manual` entries are removed only by an
              explicit `remove`, never by a prune or an automatic removal.
triage_runs   one row per backlog-gardener run. The newest triage row is
              `last_triage_run`; a run with zero items still counts, because
              other skills read it as "the gardener looked today".
radar_runs    one row per recorded radar run with the scored items it showed,
              so a mid-day check or the end-of-day close can diff against the
              morning scan.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from typing import Any, Iterable

import duckdb

ADDED_BY = ("auto", "manual")
RUN_MODES = ("triage", "health", "plan", "review")
RUN_STATUS = ("ok", "partial", "error")
RADAR_MODES = ("scan", "check", "close", "review")
CLOSED = ("done", "canceled")


class BookkeepingError(ValueError):
    pass


def _rows(cur: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _insert(conn: duckdb.DuckDBPyConnection, table: str, row: dict[str, Any]) -> None:
    conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' for _ in row)})",
                 list(row.values()))


def _run_id(conn: duckdb.DuckDBPyConnection, table: str, mode: str, now: datetime) -> str:
    base = f"{mode}-{now.strftime('%Y%m%dT%H%M%SZ')}"
    taken = {r[0] for r in conn.execute(f"SELECT id FROM {table} WHERE id LIKE ?", [base + "%"]).fetchall()}
    rid, n = base, 1
    while rid in taken:
        n += 1
        rid = f"{base}-{n}"
    return rid


# --------------------------------------------------------------------------- watch list


def watch_get(conn: duckdb.DuckDBPyConnection, key: str) -> dict[str, Any] | None:
    rows = _rows(conn.execute("SELECT * FROM watch_list WHERE key = ?", [key]))
    return rows[0] if rows else None


def watch_add(conn: duckdb.DuckDBPyConnection, key: str, *, now: datetime, added_by: str = "manual",
              title: str | None = None, reason: str | None = None, radar_force: str = "risk",
              score_hint: int = 6, related: Iterable[str] = (), note: str | None = None) -> dict[str, Any]:
    """Add or update an entry. A manual entry never turns into an auto one: an
    automatic re-add refreshes its hint and reason but keeps it manual."""
    if added_by not in ADDED_BY:
        raise BookkeepingError(f"added_by is {' or '.join(ADDED_BY)}")
    if not 0 <= int(score_hint) <= 15:
        raise BookkeepingError("score_hint is 0-15")
    old = watch_get(conn, key)
    row = {"key": key, "title": title if title is not None else (old or {}).get("title"),
           "reason": reason or (old or {}).get("reason") or ("manual" if added_by == "manual" else None),
           "radar_force": radar_force, "score_hint": int(score_hint),
           "added_by": "manual" if added_by == "manual" or (old and old["added_by"] == "manual") else "auto",
           "related": sorted(set(related) | set((old or {}).get("related") or [])),
           "note": note if note is not None else (old or {}).get("note"),
           "added_at": old["added_at"] if old else now, "updated_at": now}
    conn.execute("DELETE FROM watch_list WHERE key = ?", [key])
    _insert(conn, "watch_list", row)
    return {**row, "created": old is None}


def watch_remove(conn: duckdb.DuckDBPyConnection, key: str, *, by: str = "manual") -> dict[str, Any]:
    """Remove one entry. An automatic removal (`by="auto"`) refuses manual entries."""
    old = watch_get(conn, key)
    if old is None:
        raise BookkeepingError(f"{key} is not on the watch list")
    if by == "auto" and old["added_by"] == "manual":
        raise BookkeepingError(f"{key} was added by hand; only a manual remove takes it off")
    conn.execute("DELETE FROM watch_list WHERE key = ?", [key])
    return old


def watch_list(conn: duckdb.DuckDBPyConnection) -> list[dict[str, Any]]:
    """Entries with the item's current state from the store (None when the item
    was never collected). `closed` means the item is done or canceled."""
    rows = _rows(conn.execute(
        "SELECT w.* REPLACE (coalesce(w.title, i.title) AS title), i.state, i.state_category, i.assignee_id, i.url FROM watch_list w "
        "LEFT JOIN (SELECT * FROM work_items QUALIFY row_number() OVER (PARTITION BY key ORDER BY updated_at DESC) = 1) i "
        "ON i.key = w.key ORDER BY w.score_hint DESC, w.key"))
    for r in rows:
        r["closed"] = r["state_category"] in CLOSED
        r["prune"] = r["closed"] and r["added_by"] == "auto"
    return rows


def watch_prune(conn: duckdb.DuckDBPyConnection, *, dry_run: bool = False) -> dict[str, Any]:
    """Drop auto entries whose item closed. Closed manual entries are reported, kept."""
    rows = watch_list(conn)
    removed = [r["key"] for r in rows if r["prune"]]
    if not dry_run:
        for k in removed:
            conn.execute("DELETE FROM watch_list WHERE key = ?", [k])
    return {"removed": removed, "kept_manual_closed": [r["key"] for r in rows if r["closed"] and not r["prune"]],
            "active": sum(1 for r in rows if not r["closed"]), "checked": len(rows), "dry_run": dry_run}


# --------------------------------------------------------------------------- gardener runs


def run_record(conn: duckdb.DuckDBPyConnection, *, mode: str, now: datetime, status: str = "ok",
               dry_run: bool = False, model: str | None = None, processed: int = 0,
               deferred: Iterable[str] = (), plan_id: str | None = None, report_path: str | None = None,
               summary: str | None = None, started_at: datetime | None = None) -> dict[str, Any]:
    if mode not in RUN_MODES:
        raise BookkeepingError(f"mode is one of {', '.join(RUN_MODES)}")
    if status not in RUN_STATUS:
        raise BookkeepingError(f"status is one of {', '.join(RUN_STATUS)}")
    if processed < 0:
        raise BookkeepingError("processed cannot be negative")
    row = {"id": _run_id(conn, "triage_runs", mode, now), "mode": mode, "status": status, "dry_run": dry_run,
           "model": model, "processed": processed, "deferred": list(deferred), "plan_id": plan_id,
           "report_path": report_path, "summary": summary, "started_at": started_at or now, "finished_at": now}
    _insert(conn, "triage_runs", row)
    return row


def run_last(conn: duckdb.DuckDBPyConnection, mode: str | None = "triage", *,
             as_of: datetime | None = None, include_dry_run: bool = True) -> dict[str, Any] | None:
    sql, params = "SELECT * FROM triage_runs WHERE 1 = 1", []
    if mode:
        sql += " AND mode = ?"
        params.append(mode)
    if as_of is not None:
        sql += " AND finished_at <= ?"
        params.append(as_of)
    if not include_dry_run:
        sql += " AND NOT dry_run"
    rows = _rows(conn.execute(sql + " ORDER BY finished_at DESC, id DESC LIMIT 1", params))
    return rows[0] if rows else None


def last_runs(conn: duckdb.DuckDBPyConnection, *, as_of: datetime | None = None) -> dict[str, Any]:
    return {m: run_last(conn, m, as_of=as_of) for m in RUN_MODES}


# --------------------------------------------------------------------------- radar runs


def radar_record(conn: duckdb.DuckDBPyConnection, *, mode: str, items: list[dict[str, Any]], now: datetime,
                 local_date: date, brief_path: str | None = None) -> dict[str, Any]:
    if mode not in RADAR_MODES:
        raise BookkeepingError(f"mode is one of {', '.join(RADAR_MODES)}")
    keep = ("kind", "ref", "title", "tier", "score")
    snap = [{k: i.get(k) for k in keep} for i in items]
    row = {"id": _run_id(conn, "radar_runs", mode, now), "mode": mode, "local_date": local_date,
           "items": json.dumps(snap), "brief_path": brief_path, "ran_at": now}
    _insert(conn, "radar_runs", row)
    return {**row, "items": snap}


def _radar_row(r: dict[str, Any]) -> dict[str, Any]:
    return {**r, "items": json.loads(r["items"] or "[]")}


def radar_runs(conn: duckdb.DuckDBPyConnection, *, mode: str | None = None, since: datetime | None = None,
               as_of: datetime | None = None, local_date: date | None = None,
               newest_first: bool = True) -> list[dict[str, Any]]:
    sql, params = "SELECT * FROM radar_runs WHERE 1 = 1", []
    for col, op, val in (("mode", "=", mode), ("ran_at", ">=", since), ("ran_at", "<=", as_of),
                         ("local_date", "=", local_date)):
        if val is not None:
            sql += f" AND {col} {op} ?"
            params.append(val)
    order = "DESC" if newest_first else "ASC"
    return [_radar_row(r) for r in _rows(conn.execute(sql + f" ORDER BY ran_at {order}, id {order}", params))]


def radar_first(conn: duckdb.DuckDBPyConnection, *, mode: str, local_date: date,
                as_of: datetime) -> dict[str, Any] | None:
    rows = radar_runs(conn, mode=mode, local_date=local_date, as_of=as_of, newest_first=False)
    return rows[0] if rows else None


def radar_last(conn: duckdb.DuckDBPyConnection, *, mode: str | None = None, as_of: datetime,
               local_date: date | None = None) -> dict[str, Any] | None:
    rows = radar_runs(conn, mode=mode, as_of=as_of, local_date=local_date)
    return rows[0] if rows else None
