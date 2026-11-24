"""Delegated actions: who owes the manager what, by when, and whether it moved.

A delegation names one roster member, one action and a due date. Follow-up
status compares the due date with today's local date:

    overdue    due date has passed
    due_soon   due today or within `delegations.due_soon_days`
    open       due later

Activity is read from the store, never asked of anyone: the linked work item
reaching review or done means `completed` (a close candidate), a change request
by the assignee naming the item means `in_progress`, the item changing or the
assignee mentioning it in chat after the hand-off means `acknowledged`.

Closing records an outcome. Only delivered work gets a response time and an
on-time verdict; an undelivered delegation never counts as fast.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta
from typing import Any, Callable

import duckdb

from .. import dates

PRIORITIES = ("high", "normal", "low")
OUTCOMES = ("delivered", "returned", "dropped", "superseded")
STATUS_ORDER = {"overdue": 0, "due_soon": 1, "open": 2}


class DelegationError(ValueError):
    pass


def _rows(cur) -> list[dict[str, Any]]:
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _new_id(conn: duckdb.DuckDBPyConnection, seed: str) -> str:
    taken = {r[0] for r in conn.execute("SELECT id FROM delegations").fetchall()}
    salt = 0
    while True:
        cand = "d-" + hashlib.sha1(f"{seed}|{salt}".encode()).hexdigest()[:4]
        if cand not in taken:
            return cand
        salt += 1


def add(conn: duckdb.DuckDBPyConnection, *, assignee: str, action: str, now: datetime, tz: str = "UTC",
        resolve: Callable[[str], str | None], due: str | date | None = None, default_business_days: int = 2,
        issue: str | None = None, priority: str = "normal", source: str = "manual") -> dict[str, Any]:
    member = resolve(assignee)
    if member is None:
        raise DelegationError(f"{assignee!r} is not on the roster")
    action = (action or "").strip()
    if not action:
        raise DelegationError("a delegation needs an action")
    if priority not in PRIORITIES:
        raise DelegationError(f"priority must be one of {', '.join(PRIORITIES)}")
    today = dates.local_date(now, tz)
    if due is None:
        due_date = dates.add_business_days(today, default_business_days)
    elif isinstance(due, date):
        due_date = due
    else:
        due_date = dates.parse_due(due, today)
    row = {
        "id": _new_id(conn, f"{member}|{action}|{now.isoformat()}"), "assignee_id": member,
        "assignee_raw": assignee, "action": action, "issue_key": issue, "priority": priority,
        "created_at": now, "due_date": due_date, "status": "open", "source": source,
    }
    cols = list(row)
    conn.execute(f"INSERT INTO delegations ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                 [row[c] for c in cols])
    return get(conn, row["id"])


def get(conn: duckdb.DuckDBPyConnection, delegation_id: str) -> dict[str, Any]:
    rows = _rows(conn.execute("SELECT * FROM delegations WHERE id = ?", [delegation_id]))
    if not rows:
        raise DelegationError(f"no delegation {delegation_id}")
    return rows[0]


def list_(conn: duckdb.DuckDBPyConnection, *, status: str | None = "open",
          assignee: str | None = None) -> list[dict[str, Any]]:
    where, params = [], []
    if status:
        where.append("status = ?")
        params.append(status)
    if assignee:
        where.append("assignee_id = ?")
        params.append(assignee)
    sql = "SELECT * FROM delegations" + (f" WHERE {' AND '.join(where)}" if where else "")
    return _rows(conn.execute(sql + " ORDER BY due_date, created_at, id", params))


def close(conn: duckdb.DuckDBPyConnection, delegation_id: str, *, now: datetime, tz: str = "UTC",
          outcome: str = "delivered", note: str | None = None, closed_by: str = "manual") -> dict[str, Any]:
    if outcome not in OUTCOMES:
        raise DelegationError(f"outcome must be one of {', '.join(OUTCOMES)}")
    d = get(conn, delegation_id)
    if d["status"] != "open":
        raise DelegationError(f"{delegation_id} is already closed")
    response = on_time = late = None
    if outcome == "delivered":
        response = round((now - d["created_at"]).total_seconds() / 3600, 2)
        due_end = dates.start_of_day(d["due_date"] + timedelta(days=1), tz)  # end of the due date, local
        on_time = now < due_end
        late = 0.0 if on_time else round((now - due_end).total_seconds() / 86400, 2)
    conn.execute(
        "UPDATE delegations SET status = 'closed', closed_at = ?, closed_by = ?, outcome = ?, close_note = ?, "
        "response_hours = ?, on_time = ?, days_late = ? WHERE id = ?",
        [now, closed_by, outcome, note, response, on_time, late, delegation_id],
    )
    return get(conn, delegation_id)


def follow_up_status(due_date: date, today: date, due_soon_days: int) -> tuple[str, int]:
    days_left = (due_date - today).days
    if days_left < 0:
        return "overdue", days_left
    if days_left <= due_soon_days:
        return "due_soon", days_left
    return "open", days_left


def activity(conn: duckdb.DuckDBPyConnection, d: dict[str, Any]) -> dict[str, Any]:
    """What the store shows the assignee did about it since the hand-off."""
    key, who, since = d["issue_key"], d["assignee_id"], d["created_at"]
    out: dict[str, Any] = {"level": "none", "evidence": []}
    if not key:
        return out
    item = _rows(conn.execute(
        "SELECT key, state, state_category, assignee_id, updated_at FROM work_items WHERE key = ? "
        "ORDER BY updated_at DESC LIMIT 1", [key]))
    pattern = f"%{key}%"
    prs = _rows(conn.execute(
        "SELECT repo, number, url, 'open' AS kind, updated_at AS seen_at FROM code_reviews "
        "WHERE author_id = ? AND title ILIKE ? AND updated_at >= ? "
        "UNION ALL SELECT repo, number, url, 'merged', merged_at FROM code_merged "
        "WHERE author_id = ? AND title ILIKE ? AND merged_at >= ? ORDER BY seen_at", [who, pattern, since, who, pattern, since]))
    chat = _rows(conn.execute(
        "SELECT channel_key, permalink, posted_at FROM chat_messages WHERE user_id = ? AND text ILIKE ? "
        "AND posted_at >= ? ORDER BY posted_at", [who, pattern, since]))
    if item and item[0]["state_category"] in ("in_review", "done"):
        out["level"] = "completed"
        out["evidence"].append(f"{key} is {item[0]['state']}")
    elif prs:
        out["level"] = "in_progress"
    elif chat or (item and item[0]["updated_at"] and item[0]["updated_at"] > since):
        out["level"] = "acknowledged"
    out["evidence"] += [f"{p['kind']} change {p['repo']}#{p['number']}" for p in prs]
    out["evidence"] += [f"chat in {c['channel_key']}" for c in chat]
    if item and out["level"] == "acknowledged" and not chat:
        out["evidence"].append(f"{key} updated")
    return out


def due(conn: duckdb.DuckDBPyConnection, *, today: date, due_soon_days: int = 1,
        assignee: str | None = None, with_activity: bool = True) -> list[dict[str, Any]]:
    """Open delegations with follow-up status, overdue first, then due soon, then open."""
    out = []
    for d in list_(conn, status="open", assignee=assignee):
        status, days_left = follow_up_status(d["due_date"], today, due_soon_days)
        row = {**d, "follow_up": status, "days_left": days_left}
        if with_activity:
            row["activity"] = activity(conn, d)
        out.append(row)
    out.sort(key=lambda r: (STATUS_ORDER[r["follow_up"]], r["due_date"], r["created_at"]))
    return out


def responsiveness(conn: duckdb.DuckDBPyConnection, *, since: datetime | None = None, exclude: set[str] = frozenset(),
                   on_time_floor: float = 0.5, hours_ceiling: float = 48.0) -> dict[str, dict[str, Any]]:
    """Per assignee over closed delegations. on_time_pct divides by every closed
    delegation, not only delivered ones; avg_response_hours is over delivered only
    and None when nothing was delivered."""
    sql, params = "SELECT * FROM delegations WHERE status = 'closed'", []
    if since is not None:
        sql += " AND closed_at >= ?"
        params.append(since)
    stats: dict[str, dict[str, Any]] = {}
    for d in _rows(conn.execute(sql + " ORDER BY closed_at", params)):
        who = d["assignee_id"]
        if who in exclude:
            continue
        s = stats.setdefault(who, {"total": 0, **{f"{o}_count": 0 for o in OUTCOMES}, "on_time_count": 0,
                                   "late_count": 0, "_hours": [], "ids": []})
        s["total"] += 1
        s[f"{d['outcome']}_count"] += 1
        s["ids"].append(d["id"])
        if d["outcome"] == "delivered":
            s["on_time_count" if d["on_time"] else "late_count"] += 1
            s["_hours"].append(d["response_hours"])
    for s in stats.values():
        hours = s.pop("_hours")
        s["on_time_pct"] = round(s["on_time_count"] / s["total"], 3)
        s["completion_pct"] = round(s["delivered_count"] / s["total"], 3)
        s["avg_response_hours"] = round(sum(hours) / len(hours), 1) if hours else None
        s["flags"] = ([f"on time {s['on_time_pct']:.0%} < {on_time_floor:.0%}"] if s["on_time_pct"] < on_time_floor else []) + \
            ([f"avg response {s['avg_response_hours']}h > {hours_ceiling:g}h"]
             if s["avg_response_hours"] is not None and s["avg_response_hours"] > hours_ceiling else [])
    return stats
